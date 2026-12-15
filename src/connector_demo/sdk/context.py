from types import MappingProxyType
from datetime import datetime, timezone

from .catalog import validate_cursor_value
from .messages import ProtocolError, json_snapshot, validate_record, validate_record_set


def _remove_array(record, path, columns):
    container = record
    ancestors = []
    for part in path[:-1]:
        if not isinstance(container, dict) or part not in container:
            return
        ancestors.append((container, part))
        container = container[part]
    if not isinstance(container, dict) or path[-1] not in container:
        return
    del container[path[-1]]
    if path[0] not in columns:
        for parent, part in reversed(ancestors):
            if parent[part] == {}:
                del parent[part]
            else:
                break


class ReadContext:
    def __init__(self, *, config, tables, resources, state, emit, checkpoint, logger,
                 catalog=None, all_tables=None, initial_positions=None, started_at=None):
        self.started_at = started_at if started_at is not None else datetime.now(timezone.utc)
        self.config = json_snapshot(config)
        self.state = json_snapshot(state)
        self._cursor_state = json_snapshot(state)
        self.selected_tables = frozenset(table.name for table in tables)
        self.resources = MappingProxyType(resources)
        self.log = logger
        self._tables = {table.name: table for table in tables}
        self._all_tables = {table.name: table for table in (all_tables or tables)}
        self._catalog = {definition["table"]: definition for definition in catalog} if catalog else {
            table.name: table.definition() for table in tables
        }
        self._initial_positions = json_snapshot(initial_positions or {})
        self._emit = emit
        self._checkpoint = checkpoint
        self._active = True

    def _ensure_active(self):
        if not self._active:
            raise RuntimeError("ReadContext is no longer active")

    def emit(self, *, table, record):
        self._ensure_active()
        if table not in self._tables:
            raise ProtocolError(f"Cannot emit an unselected table: {table}")
        if self._catalog[table].get("table_role") == "MAIN" and self._catalog[table].get("output_mode") == "AS_JSON":
            return self.emit_nested(table=table, record=record)
        if self._catalog[table].get("parent") or self._catalog[table].get("table_role") == "MAIN":
            raise ProtocolError(f"Use ctx.emit_nested() for master-detail table {table}")
        snapshot = json_snapshot(record)
        self._tables[table].validate_record(snapshot)
        self._emit({"type": "UPSERT", "table": table, "data": snapshot})

    def emit_nested(self, *, table, record):
        self._ensure_active()
        if table not in self._tables or self._catalog[table].get("parent"):
            raise ProtocolError(f"Cannot emit an unselected or child table: {table}")
        parent_record = json_snapshot(record)
        if not isinstance(parent_record, dict):
            raise ProtocolError("Nested record must be an object")
        if self._catalog[table].get("output_mode") == "AS_JSON":
            validate_record(self._catalog[table], parent_record)
            stripped = json_snapshot(parent_record)
            for child in self._all_tables.values():
                if child.parent != table:
                    continue
                container = stripped
                for part in child.array_path[:-1]:
                    container = container.get(part) if isinstance(container, dict) else None
                records = container.get(child.array_path[-1]) if isinstance(container, dict) else None
                if not isinstance(records, list):
                    raise ProtocolError(f"{child.name}: array_path {'.'.join(child.array_path)} must contain an array")
                for item in records:
                    if not isinstance(item, dict):
                        raise ProtocolError(f"{child.name} items must be objects")
                    output = dict(item)
                    for field, parent_field in child.parent_key.items():
                        value = parent_record.get(parent_field)
                        if field in output and (output[field] != value or type(output[field]) is not type(value)):
                            raise ProtocolError(f"{child.name}.{field} conflicts with the parent key")
                        output[field] = value
                    child.validate_record(output)
                _remove_array(stripped, child.array_path, self._tables[table].definition()["columns"])
            self._tables[table].validate_record(stripped)
            self._emit({"type": "UPSERT", "table": table, "data": parent_record})
            return
        children = {}
        for name, definition in self._catalog.items():
            if definition.get("parent") != table:
                continue
            container = parent_record
            path = definition["array_path"]
            for part in path[:-1]:
                container = container.get(part) if isinstance(container, dict) else None
            present = isinstance(container, dict) and path[-1] in container
            if name in self.selected_tables:
                records = container[path[-1]] if present else None
                if not isinstance(records, list):
                    raise ProtocolError(f"{name}: array_path {'.'.join(path)} must contain a complete array; missing/null is not empty")
                parent_values = {field: record.get(parent_field)
                                 for field, parent_field in definition["parent_key"].items()}
                normalized = []
                for item in records:
                    if not isinstance(item, dict):
                        raise ProtocolError(f"{name} items must be objects")
                    output = dict(item)
                    for field, value in parent_values.items():
                        if field in output and (output[field] != value or type(output[field]) is not type(value)):
                            raise ProtocolError(f"{name}.{field} conflicts with the parent key")
                        output[field] = value
                    self._tables[name].validate_record(output)
                    normalized.append(output)
                children[name] = {"parent_values": parent_values, "records": normalized}
            if present:
                _remove_array(parent_record, path, self._tables[table].definition()["columns"])
        self._tables[table].validate_record(parent_record)
        message = {"type": "RECORD_SET", "table": table, "data": parent_record, "children": children,
                   "raw_data": json_snapshot(record)}
        validate_record_set(message, self._catalog, self.selected_tables)
        self._emit(message)

    def _cursor_definition(self, table=None):
        self._ensure_active()
        roots = [definition for name, definition in self._catalog.items()
                 if name in self.selected_tables and not definition.get("parent") and definition.get("incremental")]
        if table is not None:
            for root in roots:
                if root["table"] == table:
                    return root
            raise ProtocolError(f"No selected root incremental cursor declared for {table}")
        if len(roots) != 1:
            raise ProtocolError("ctx.cursor requires exactly one selected root with a declared incremental cursor; use ctx.cursor_for(table)")
        return roots[0]

    @property
    def cursor(self):
        return self.cursor_for(self._cursor_definition()["table"])

    def cursor_for(self, table):
        definition = self._cursor_definition(table)
        incremental = definition["incremental"]
        fallback = self._initial_positions.get(table, incremental["start_position"])
        saved = self._cursor_state.get("tables", {}).get(table, {})
        value = saved.get("cursor", self._cursor_state.get("cursor", fallback))
        validate_cursor_value(value, incremental)
        return json_snapshot(value)

    def checkpoint_cursor(self, value, *, table=None):
        definition = self._cursor_definition(table)
        name = definition["table"]
        incremental = definition["incremental"]
        if validate_cursor_value(value, incremental) < validate_cursor_value(self.cursor_for(name), incremental):
            raise ProtocolError("Incremental cursor must not move backwards")
        if table is None and "tables" not in self._cursor_state:
            self.checkpoint({**self.state, "cursor": value})
            return
        snapshot = {**self.state, "tables": json_snapshot(self._cursor_state.get("tables", {}))}
        snapshot.pop("cursor", None)
        snapshot["tables"][name] = {"cursor": value}
        self.checkpoint(snapshot)

    def checkpoint(self, state):
        self._ensure_active()
        if not isinstance(state, dict):
            raise ProtocolError("Checkpoint state must be an object")
        if not any(self._catalog[name].get("sync_type") == "incremental" for name in self._tables):
            raise ProtocolError("Full-refresh reads do not use incremental checkpoints")
        snapshot = json_snapshot(state)
        declared = {name: definition["incremental"] for name, definition in self._catalog.items()
                    if name in self.selected_tables and not definition.get("parent") and definition.get("incremental")}
        if declared:
            if len(declared) == 1 and "cursor" in snapshot and "tables" not in snapshot:
                candidates = {next(iter(declared)): {"cursor": snapshot["cursor"]}}
            else:
                candidates = snapshot.get("tables")
                if (not isinstance(candidates, dict) or not candidates or "cursor" in snapshot
                        or not set(candidates) <= set(declared)
                        or not set(self._cursor_state.get("tables", {})) <= set(candidates)):
                    raise ProtocolError("Declared incremental reads must checkpoint a cursor; use ctx.checkpoint_cursor(value, table=...)")
            for name, candidate in candidates.items():
                if not isinstance(candidate, dict) or "cursor" not in candidate:
                    raise ProtocolError(f"Missing cursor for {name}")
                incremental = declared[name]
                if validate_cursor_value(candidate["cursor"], incremental) < validate_cursor_value(self.cursor_for(name), incremental):
                    raise ProtocolError("Incremental cursor must not move backwards")
        self._checkpoint(snapshot)
        self.state = json_snapshot(snapshot)
        self._cursor_state = json_snapshot(snapshot)

    def close(self):
        self._active = False
