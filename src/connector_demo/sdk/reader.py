"""Airbyte-style parent records/slices with explicit multi-table output."""
import inspect
import json
from copy import deepcopy

from .catalog import validate_cursor_value
from .errors import ReaderError
from .http import BoundHttpClient, HttpRuntime, RequestSpec
from .messages import ProtocolError, json_snapshot


class CursorState:
    def __init__(self, ctx):
        self.ctx = ctx

    @staticmethod
    def _partition(definition, value):
        field = definition.get("partition_key")
        if not field:
            if value is not None:
                raise ProtocolError(f"No partition_key declared for {definition['table']}")
            return None
        kind = definition["columns"][field]
        if (kind == "STRING" and (not isinstance(value, str) or not value)) or (kind == "INTEGER" and type(value) is not int):
            raise ProtocolError(f"Pass a nonempty {kind} partition for {definition['table']}.{field}")
        return str(value)

    def cursor(self, table, *, partition=None):
        self.ctx._ensure_active()
        if table not in self.ctx._declared:
            raise ProtocolError(f"Reader {self.ctx.reader.name} does not own table {table}")
        if self.ctx.dependency:
            return None
        definition = self.ctx._definitions.get(table)
        if not definition or not definition.get("incremental") or definition.get("parent"):
            raise ProtocolError(f"No root incremental cursor declared for {table}")
        saved = self.ctx._initial.get("tables", {}).get(table, {})
        key = self._partition(definition, partition)
        start = self.ctx._base._initial_positions.get(table, definition["incremental"]["start_position"])
        # A table-wide maximum is only a display summary. An unseen partition,
        # including one migrated from a legacy checkpoint, starts independently.
        value = saved.get("cursor", start) if key is None else saved.get("partitions", {}).get(key, start)
        validate_cursor_value(value, definition["incremental"])
        return json_snapshot(value)

    def snapshot(self):
        self.ctx._ensure_active()
        return json_snapshot(self.ctx._initial)


class ReaderContext:
    def __init__(self, base, reader, *, dependency=False, runtime=None):
        self._base, self.reader, self.dependency = base, reader, dependency
        self.config, self.resources, self.log = base.config, base.resources, base.log
        self.started_at = base.started_at
        self.selected_tables = frozenset() if dependency else base.selected_tables
        self._definitions = base._catalog
        self._declared = {table.name for table in reader.tables}
        self._initial = {} if dependency else json_snapshot(base.state)
        self._candidate = deepcopy(self._initial)
        self._dirty = False
        self._runtime = runtime or getattr(base, "_http_runtime", None) or HttpRuntime()
        self.http = BoundHttpClient(self._runtime, self)
        self.state = CursorState(self)

    def _ensure_active(self):
        self._base._ensure_active()

    @property
    def cursor(self):
        roots = [name for name in self._declared if name in self.selected_tables
                 and self._definitions[name].get("incremental") and not self._definitions[name].get("parent")]
        if len(roots) != 1:
            raise ProtocolError("Use ctx.state.cursor(table_name) when a Reader has multiple incremental roots")
        return self.state.cursor(roots[0])

    def _next_cursor(self, table, record):
        definition = self._definitions[table]
        settings = definition.get("incremental")
        if not settings or definition.get("parent"):
            return
        value = record.get(settings["cursor_field"])
        comparable = validate_cursor_value(value, settings, f"{table} cursor")
        partition = record.get(definition["partition_key"]) if definition.get("partition_key") else None
        key = self.state._partition(definition, partition)
        start = self.state.cursor(table, partition=partition)
        saved = self._candidate.get("tables", {}).get(table, {})
        previous = saved.get("cursor", start) if key is None else saved.get("partitions", {}).get(key, start)
        if comparable >= validate_cursor_value(previous, settings):
            return key, json_snapshot(value), comparable

    def emit(self, *, table, record):
        self._ensure_active()
        if table not in self._declared:
            raise ProtocolError(f"Reader {self.reader.name} cannot emit another Reader's table: {table}")
        if self.dependency or table not in self.selected_tables:
            return
        if not isinstance(record, dict):
            raise ProtocolError("Emitted record must be an object")
        # Validate the cursor before any record reaches the writer. Only accept
        # its candidate after schema validation and output have also succeeded.
        cursor = self._next_cursor(table, record)
        definition = self._definitions[table]
        if definition.get("table_role") == "MAIN":
            self._base.emit_nested(table=table, record=record)
        else:
            self._base.emit(table=table, record=record)
        if cursor is not None:
            key, value, comparable = cursor
            progress = self._candidate.setdefault("tables", {}).setdefault(table, {})
            if key is not None:
                progress.setdefault("partitions", {})[key] = value
            if "cursor" not in progress or comparable >= validate_cursor_value(progress["cursor"], definition["incremental"]):
                progress["cursor"] = value
            self._dirty = True

    def emit_nested(self, *, table, record):
        return self.emit(table=table, record=record)

    def commit_candidate(self):
        if self._dirty and not self.dependency:
            self._base._checkpoint(json_snapshot(self._candidate))


class HttpReader:
    _is_http_reader = True
    name = None
    tables = ()
    url_base = ""
    use_cache = False
    max_pages = 10000
    max_slices = 10000

    def __init__(self, *, parent=None):
        self.parent = parent
        self.name = self.name or type(self).__name__
        if not isinstance(self.tables, (list, tuple)):
            raise ProtocolError("Reader.tables must be a list or tuple of Table objects")
        self.tables = tuple(self.tables)

    def _validate_definition(self):
        """Check the methods the scheduler will actually invoke, before HTTP."""
        for name, count in (("build_request", 3), ("parse_response", 3),
                            ("next_page_token", 3), ("stream_slices", 1)):
            method = getattr(self, name, None)
            if not callable(method):
                raise ProtocolError(f"Reader {self.name}: {name} must be callable")
            if name in {"build_request", "parse_response"} and getattr(method, "__func__", None) is getattr(HttpReader, name):
                raise ProtocolError(f"Reader {self.name}: implement {name}")
            target = method if inspect.isroutine(method) else method.__call__
            if inspect.iscoroutinefunction(target) or inspect.isasyncgenfunction(target):
                raise ProtocolError(f"Reader {self.name}: {name} must be synchronous")
            if name in {"build_request", "next_page_token"} and inspect.isgeneratorfunction(target):
                raise ProtocolError(f"Reader {self.name}: {name} must return a value, not yield")
            try:
                signature = inspect.signature(method)
            except (TypeError, ValueError):
                continue  # Some extension callables have no inspectable signature.
            try:
                signature.bind(*([None] * count))
            except TypeError as error:
                raise ProtocolError(f"Reader {self.name}: incompatible {name} signature: {error}") from error
        for name in ("max_pages", "max_slices"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 1:
                raise ProtocolError(f"Reader {self.name}: {name} must be a positive integer")
        if type(self.use_cache) is not bool:
            raise ProtocolError(f"Reader {self.name}: use_cache must be boolean")
        if not isinstance(self.url_base, str):
            raise ProtocolError(f"Reader {self.name}: url_base must be a string")

    def build_request(self, ctx, stream_slice, next_page_token=None):
        raise NotImplementedError("Implement build_request(ctx, stream_slice, next_page_token)")

    def parse_response(self, ctx, response, stream_slice):
        raise NotImplementedError("Implement parse_response(ctx, response, stream_slice)")

    def next_page_token(self, ctx, response, stream_slice):
        return None

    def stream_slices(self, ctx):
        if self.parent is None:
            yield {}
        else:
            for record in self.parent.read_only_records(ctx):
                yield {"parent": record}

    def read_only_records(self, ctx):
        child = ReaderContext(ctx._base, self, dependency=True, runtime=ctx._runtime)
        yield from self._records(child)

    def _records(self, ctx):
        try:
            slices = iter(self.stream_slices(ctx))
        except Exception as error:
            raise ReaderError(self.name, "slices", error, slice_index=1) from error
        try:
            index = 0
            while True:
                try:
                    stream_slice = next(slices)
                except StopIteration:
                    break
                except Exception as error:
                    raise ReaderError(self.name, "slices", error, slice_index=index + 1) from error
                try:
                    if index >= self.max_slices:
                        raise ProtocolError("Reader exceeded max_slices")
                    stream_slice = json_snapshot(stream_slice)
                    if not isinstance(stream_slice, dict):
                        raise ProtocolError("Each stream_slice must be an object")
                except Exception as error:
                    raise ReaderError(self.name, "slices", error, slice_index=index + 1) from error
                ctx.log.info("[%s] %s slice %s", self.name, "dependency" if ctx.dependency else "read", index + 1)
                token, seen = None, set()
                for page in range(self.max_pages):
                    try:
                        request = self.build_request(ctx, stream_slice, token)
                        if not isinstance(request, RequestSpec):
                            raise ProtocolError("build_request() must return RequestSpec")
                        response = ctx.http.send(request, use_cache=self.use_cache)
                    except Exception as error:
                        raise ReaderError(self.name, "request", error, slice_index=index + 1, page=page + 1) from error
                    try:
                        result = self.parse_response(ctx, response, stream_slice)
                        if result is not None:
                            if inspect.isawaitable(result) or isinstance(result, (dict, str, bytes)):
                                raise ProtocolError("Use yield object for dependency records; do not return an object/string or coroutine")
                            try:
                                for record in result:
                                    snapshot = json_snapshot(record)
                                    if not isinstance(snapshot, dict):
                                        raise ProtocolError("Each yielded dependency record must be a JSON object")
                                    yield snapshot
                            finally:
                                close = getattr(result, "close", None)
                                if close:
                                    close()
                    except Exception as error:
                        raise ReaderError(self.name, "parse", error, slice_index=index + 1, page=page + 1) from error
                    try:
                        token = self.next_page_token(ctx, response, stream_slice)
                        if token is None:
                            break
                        fingerprint = json.dumps(json_snapshot(token), sort_keys=True, ensure_ascii=False)
                        if fingerprint in seen:
                            raise ProtocolError("Repeated next_page_token; pagination did not advance")
                        seen.add(fingerprint)
                    except Exception as error:
                        raise ReaderError(self.name, "pagination", error, slice_index=index + 1, page=page + 1) from error
                else:
                    error = ProtocolError(f"Reader {self.name} exceeded max_pages")
                    raise ReaderError(self.name, "pagination", error, slice_index=index + 1, page=self.max_pages) from error
                index += 1
        finally:
            close = getattr(slices, "close", None)
            if close:
                close()

    def _run(self, base):
        ctx = ReaderContext(base, self)
        for _ in self._records(ctx):
            pass
        ctx.commit_candidate()
