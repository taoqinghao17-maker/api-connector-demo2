import inspect
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from .messages import ProtocolError, json_snapshot, validate_incremental, validate_record, validate_schema


def validate_callback(callback, label):
    if not callable(callback):
        raise TypeError(f"{label} must be callable")
    target = callback if inspect.isfunction(callback) or inspect.ismethod(callback) else callback.__call__
    if any(check(target) for check in (
        inspect.iscoroutinefunction, inspect.isasyncgenfunction, inspect.isgeneratorfunction
    )):
        raise TypeError(f"{label} must be a synchronous ordinary function")


_JSON_TYPES = {
    "string": "STRING", "integer": "INTEGER", "number": "DOUBLE",
    "boolean": "BOOLEAN", "object": "JSON", "array": "JSON",
}


def _column_type(definition):
    if not isinstance(definition, dict):
        raise ProtocolError("Each JSON Schema property must be an object")
    kinds = definition.get("type")
    if isinstance(kinds, list):
        kinds = [kind for kind in kinds if kind != "null"]
        if len(kinds) != 1:
            raise ProtocolError("JSON Schema properties require one concrete type, optionally null")
        kinds = kinds[0]
    if not isinstance(kinds, str) or kinds not in _JSON_TYPES:
        raise ProtocolError(f"Unsupported JSON Schema property type: {kinds!r}")
    return _JSON_TYPES[kinds]


def _validate_value(value, definition, path):
    kinds = definition.get("type")
    kinds = kinds if isinstance(kinds, list) else [kinds]
    matches = (
        (value is None and "null" in kinds)
        or (isinstance(value, str) and "string" in kinds)
        or (type(value) is bool and "boolean" in kinds)
        or (type(value) is int and "integer" in kinds)
        or (type(value) in (int, float) and "number" in kinds)
        or (isinstance(value, dict) and "object" in kinds)
        or (isinstance(value, list) and "array" in kinds)
    )
    if not matches:
        raise ProtocolError(f"{path} does not match declared type {kinds}")
    if isinstance(value, dict):
        properties = definition.get("properties", {})
        missing = set(definition.get("required", [])).difference(value)
        if missing:
            raise ProtocolError(f"{path} is missing required fields: {sorted(missing)}")
        unknown = set(value).difference(properties)
        if definition.get("additionalProperties") is False and unknown:
            raise ProtocolError(f"{path} has undeclared fields: {sorted(unknown)}")
        for field, field_definition in properties.items():
            if field in value:
                _validate_value(value[field], field_definition, f"{path}.{field}")
    if isinstance(value, list) and "items" in definition:
        for item in value:
            _validate_value(item, definition["items"], f"{path}[]")
    if isinstance(value, str) and definition.get("format") == "date-time":
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("timezone is required")
        except ValueError as error:
            raise ProtocolError(f"{path} requires an ISO date-time with timezone") from error


@dataclass(frozen=True)
class Table:
    name: str
    schema: dict
    primary_key: list[str]
    sync_type: str | None = None
    read: Callable | None = None
    incremental: dict | None = None
    parent: str | None = None
    array_path: list[str] | None = None
    parent_key: dict[str, str] | None = None
    collection_mode: str = "replace"
    sync_mode: str | None = None
    cursor_field: str | None = None
    start_position: object = None
    cursor_type: str | None = None
    version_field: str | None = None
    allow_replay: bool = False
    partition_key: str | None = None

    def __post_init__(self):
        if self.sync_mode is not None:
            if self.sync_type is not None and self.sync_type != self.sync_mode:
                raise ProtocolError("sync_mode and sync_type must agree")
            object.__setattr__(self, "sync_type", self.sync_mode)
        if self.read is not None or (self.parent is None and self.sync_mode is None):
            validate_callback(self.read, f"Table {self.name!r} read")
        if self.sync_type not in {"full_refresh", "incremental"} and not (self.parent is not None and self.sync_type is None):
            raise ProtocolError("sync_type must be full_refresh or incremental")
        if self.parent is not None and (not isinstance(self.parent, str) or not self.parent.strip()):
            raise ProtocolError("parent must be a nonempty table name")
        snapshot = json_snapshot(self.schema)
        if not isinstance(snapshot, dict) or not snapshot:
            raise ProtocolError("Table schema must be a nonempty object")
        if "properties" not in snapshot:
            snapshot = {key: "STRING" if value == "DATETIME" else value for key, value in snapshot.items()}
        if snapshot.get("type") == "object" and isinstance(snapshot.get("properties"), dict):
            columns = {name: _column_type(definition) for name, definition in snapshot["properties"].items()}
        else:
            columns = snapshot
        validate_schema([{"table": self.name, "columns": columns, "primary_key": self.primary_key}])
        if self.cursor_field is not None and self.incremental is None:
            kind = self.cursor_type or ("NUMERIC" if columns.get(self.cursor_field) in {"INTEGER", "DOUBLE"} else "TIMESTAMP")
            start = self.start_position if self.start_position is not None else (0 if kind == "NUMERIC" else "1970-01-01T00:00:00Z")
            object.__setattr__(self, "incremental", {"cursor_field": self.cursor_field, "cursor_type": kind, "start_position": start})
        if self.incremental is not None:
            if self.sync_type == "full_refresh":
                raise ProtocolError(f"Full-refresh table {self.name} cannot declare incremental settings")
            validate_incremental(self.incremental, columns, self.name)
        object.__setattr__(self, "schema", snapshot)
        object.__setattr__(self, "primary_key", list(self.primary_key))
        object.__setattr__(self, "incremental", json_snapshot(self.incremental))
        object.__setattr__(self, "array_path", json_snapshot(self.array_path))
        object.__setattr__(self, "parent_key", json_snapshot(self.parent_key))

    def definition(self):
        if self.schema.get("type") == "object" and "properties" in self.schema:
            columns = {name: _column_type(definition) for name, definition in self.schema["properties"].items()}
        else:
            columns = self.schema
        definition = {
            "table": self.name, "columns": columns, "primary_key": self.primary_key,
            "incremental": self.incremental,
            "parent": self.parent, "array_path": self.array_path,
            "parent_key": self.parent_key, "collection_mode": self.collection_mode,
        }
        if self.version_field is not None:
            definition["version_field"] = self.version_field
        if self.allow_replay:
            definition["allow_replay"] = self.allow_replay
        if self.partition_key is not None:
            definition["partition_key"] = self.partition_key
        if self.sync_type is not None:
            definition["sync_type"] = self.sync_type
        if self.read is not None:
            definition["read"] = getattr(self.read, "__qualname__", type(self.read).__qualname__)
            owner = getattr(self.read, "__self__", None)
            if getattr(owner, "_is_http_reader", False):
                definition["read"] = f"{type(owner).__name__}.build_request/parse_response"
                definition["reader"] = owner.name
                definition["parent_reader"] = owner.parent.name if owner.parent else None
        return json_snapshot(definition)

    def validate_record(self, record):
        validate_record(self.definition(), record)
        if self.schema.get("type") == "object" and "properties" in self.schema:
            _validate_value(record, self.schema, self.name)
