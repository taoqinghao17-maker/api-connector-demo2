import inspect
import json
import logging
import sys
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from threading import RLock
from datetime import datetime, timezone

from connector_demo.sdk import ReadContext
from connector_demo.sdk.catalog import callback_identity, expand_selection, validate_initial_positions
from connector_demo.sdk.messages import ProtocolError, json_snapshot, message_record_count


class _SampleComplete(BaseException):
    """Private control signal: don't let a connector's except Exception retry it."""


@contextmanager
def sampled_output(emit, names, limit, sampled):
    if limit is None:
        yield emit
        return
    seen, used = set(), 0

    def forward(message):
        nonlocal used
        count = message_record_count(message)
        if count and used + count > limit:
            missing = set(names) - seen
            if missing:
                raise ProtocolError(f"Debug sample limit reached before validating {sorted(missing)}; "
                                    "split the read or narrow the test range")
            raise _SampleComplete()
        if count:
            seen.add(message["table"])
            seen.update(message.get("children", {}))
            used += count
        emit(message)

    try:
        yield forward
    except _SampleComplete:
        sampled.update(names)


@contextmanager
def _managed_resource(resource):
    value = resource.__enter__()
    try:
        yield value
    except BaseException:
        resource.__exit__(*sys.exc_info())
        raise
    else:
        resource.__exit__(None, None, None)


class _Resources(Mapping):
    """Create a shared client on first use; close only resources we opened."""

    def __init__(self, factories, config, stack):
        self.factories = dict(factories)
        self.config = config
        self.stack = stack
        self.created = {}
        self.lock = RLock()
        self.active = True

    def __iter__(self):
        return iter(self.factories)

    def __len__(self):
        return len(self.factories)

    def __contains__(self, key):
        return key in self.factories

    def __getitem__(self, name):
        with self.lock:
            if not self.active:
                raise RuntimeError("Resource scope is no longer active")
            if name in self.created:
                return self.created[name]
            resource = self.factories[name](json_snapshot(self.config))
            if inspect.isawaitable(resource) or inspect.isgenerator(resource):
                if hasattr(resource, "close"):
                    resource.close()
                raise TypeError(f"Resource {name!r} must be an object or synchronous context manager")
            if hasattr(resource, "__enter__") and hasattr(resource, "__exit__"):
                resource = self.stack.enter_context(_managed_resource(resource))
            elif callable(getattr(resource, "close", None)):
                self.stack.callback(resource.close)
            self.created[name] = resource
            return resource

    def close(self):
        with self.lock:
            self.active = False


def execute_source(source, configuration, selected_tables, state, emit, initial_positions=None, output_modes=None,
                   *, sample_limit=None, sampled=None):
    sampled = set() if sampled is None else sampled
    started_at = datetime.now(timezone.utc)
    config = source.configuration(configuration)
    catalog = source.schema(output_modes=output_modes)
    definitions = {definition["table"]: definition for definition in catalog}
    initial_positions = validate_initial_positions(definitions, initial_positions)
    objects = {table.name: table for table in source.tables}
    progress = json_snapshot(state)
    if not isinstance(progress, dict):
        raise ProtocolError("Source state must be an object")
    if progress and set(progress) != {"_read_states"}:
        raise ProtocolError("Saved state uses the previous Connector format; reset state or use a new sync_id")
    read_states = progress.setdefault("_read_states", {})
    if not isinstance(read_states, dict) or any(not isinstance(value, dict) for value in read_states.values()):
        raise ProtocolError("Saved _read_states must contain state objects")
    groups = {}
    for table in source.tables:
        if table.name not in definitions:
            continue
        root = objects[table.parent] if table.parent else table
        callback = root.read
        identity = callback_identity(callback)
        group = groups.setdefault(identity, {"read": callback, "tables": []})
        group["tables"].append(table)
    selected = frozenset(expand_selection(definitions, selected_tables))
    selected_groups = [group for group in groups.values() if any(t.name in selected for t in group["tables"])]
    if sample_limit is not None:
        sample_limit //= len(selected_groups)
        if sample_limit < 1:
            raise ProtocolError("Debug sample limit must cover all selected readers")
    logger = logging.getLogger("connector_demo.source")
    from connector_demo.sdk.http import HttpRuntime
    http_runtime = HttpRuntime()
    with ExitStack() as stack:
        resources = _Resources(source.resources, config, stack)
        stack.callback(resources.close)
        for group in selected_groups:
            selected_group = [table for table in group["tables"] if table.name in selected]
            state_key = json.dumps({
                "tables": sorted(table.name for table in group["tables"]),
                "selected": sorted(table.name for table in selected_group),
            }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

            def checkpoint(candidate, key=state_key):
                read_states[key] = candidate
                emit({"type": "CHECKPOINT", "state": json_snapshot(progress)})

            names = [table.name for table in selected_group]
            with sampled_output(emit, names, sample_limit, sampled) as output:
                context = ReadContext(
                    config=config, tables=selected_group, resources=resources,
                    state=read_states.get(state_key, {}), emit=output, checkpoint=checkpoint,
                    logger=logger, catalog=catalog, all_tables=source.tables,
                    initial_positions=initial_positions,
                    started_at=started_at,
                )
                context._http_runtime = http_runtime
                try:
                    logger.info("Reading selected tables: %s", ", ".join(sorted(context.selected_tables)))
                    result = group["read"](context)
                    if result is not None:
                        if hasattr(result, "close"):
                            result.close()
                        raise ValueError("read(ctx) must return None; output records with ctx.emit()")
                finally:
                    context.close()
