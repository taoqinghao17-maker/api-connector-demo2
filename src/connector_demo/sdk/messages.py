import json
import math
from datetime import datetime
from typing import Any


class ProtocolError(ValueError):
    pass


_COLUMN_TYPES = {"STRING", "INTEGER", "DOUBLE", "BOOLEAN", "JSON"}


def _nonempty_string(value: Any, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ProtocolError(f"{label} must be a nonempty string")


def _validate_json(value: Any, ancestors: set[int] | None = None) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ProtocolError("JSON values cannot contain NaN or infinity")
        return
    if not isinstance(value, (dict, list)):
        raise ProtocolError(f"Unsupported JSON value: {type(value).__name__}")
    ancestors = ancestors if ancestors is not None else set()
    identity = id(value)
    if identity in ancestors:
        raise ProtocolError("JSON values cannot contain circular references")
    ancestors.add(identity)
    try:
        if isinstance(value, dict):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise ProtocolError("JSON object keys must be strings")
                _validate_json(item, ancestors)
        else:
            for item in value:
                _validate_json(item, ancestors)
    finally:
        ancestors.remove(identity)


def json_snapshot(value: Any) -> Any:
    try:
        _validate_json(value)
        return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (RecursionError, OverflowError) as error:
        raise ProtocolError("JSON value is too deeply nested") from error


def validate_schema(tables: Any) -> list[dict]:
    if not isinstance(tables, list) or not tables:
        raise ProtocolError("Schema must be a nonempty list of table definitions")
    snapshot = json_snapshot(tables)
    names = set()
    for table in snapshot:
        if not isinstance(table, dict):
            raise ProtocolError("Each table definition must be an object")
        name = table.get("table")
        _nonempty_string(name, "Table name")
        if name in names:
            raise ProtocolError(f"Duplicate table name: {name}")
        names.add(name)
        columns = table.get("columns")
        if not isinstance(columns, dict) or not columns:
            raise ProtocolError(f"Table {name} requires a nonempty columns object")
        for column, column_type in columns.items():
            _nonempty_string(column, "Column name")
            if not isinstance(column_type, str) or column_type not in _COLUMN_TYPES:
                raise ProtocolError(f"Unsupported type for {name}.{column}: {column_type}")
        primary_key = table.get("primary_key")
        if not isinstance(primary_key, list):
            raise ProtocolError(f"Table {name} requires a primary_key list")
        for column in primary_key:
            _nonempty_string(column, "Primary key column")
            if column not in columns:
                raise ProtocolError(f"Primary key {name}.{column} is not in columns")
        if len(set(primary_key)) != len(primary_key):
            raise ProtocolError(f"Table {name} has duplicate primary key columns")
        if "sync_type" in table and table["sync_type"] not in {"full_refresh", "incremental"}:
            raise ProtocolError(f"Unsupported sync_type for {name}")
        if type(table.get("allow_replay", False)) is not bool:
            raise ProtocolError("allow_replay must be boolean")
        if table.get("sync_type") == "incremental" and not table.get("parent") and not primary_key and not table.get("allow_replay"):
            raise ProtocolError(f"Incremental table {name} requires a stable primary key; "
                                "set allow_replay=True only if duplicate appends on retries are acceptable")
        version = table.get("version_field")
        if version is not None:
            if (not isinstance(version, str) or columns.get(version) not in {"INTEGER", "DOUBLE", "STRING"}
                    or not primary_key or table.get("parent") or version in primary_key):
                raise ProtocolError(f"Table {name} version_field requires a numeric or timestamp column outside a stable root primary key")
        partition = table.get("partition_key")
        if partition is not None and (not isinstance(partition, str) or columns.get(partition) not in {"INTEGER", "STRING"}
                                      or table.get("parent") or not table.get("incremental")):
            raise ProtocolError(f"Table {name} partition_key requires a string/integer column and a root incremental cursor")
        if "read" in table:
            _nonempty_string(table["read"], "Read function name")
        if table.get("incremental") is not None and table.get("parent") is None:
            validate_incremental(table["incremental"], columns, name)
    definitions = {table["table"]: table for table in snapshot}
    for table in snapshot:
        parent = table.get("parent")
        if parent is None:
            continue
        _nonempty_string(parent, "Parent table")
        if parent not in definitions or parent == table["table"]:
            raise ProtocolError(f"Invalid parent for {table['table']}: {parent}")
        root = definitions[parent]
        if root.get("parent") is not None:
            raise ProtocolError("Only one level of master-detail tables is supported")
        if not root["primary_key"]:
            raise ProtocolError(f"Master table {parent} requires a stable primary key")
        path = table.get("array_path")
        if not isinstance(path, list) or not path or any(not isinstance(part, str) or not part for part in path):
            raise ProtocolError(f"Child table {table['table']} requires an array_path list")
        mapping = table.get("parent_key")
        if (not isinstance(mapping, dict) or not mapping
                or any(not isinstance(field, str) or not isinstance(parent_field, str) for field, parent_field in mapping.items())
                or set(mapping.values()) != set(root["primary_key"])):
            raise ProtocolError(f"Child table {table['table']} must map all parent primary-key fields")
        for child_field, parent_field in mapping.items():
            if child_field not in table["columns"] or parent_field not in root["columns"]:
                raise ProtocolError(f"Unknown parent-key field for {table['table']}")
            if table["columns"][child_field] != root["columns"][parent_field]:
                raise ProtocolError(f"Parent-key types differ for {table['table']}.{child_field}")
        if table.get("collection_mode") != "replace":
            raise ProtocolError("Child collection_mode must be replace")
        if table.get("sync_type") != root.get("sync_type"):
            raise ProtocolError(f"Child table {table['table']} must inherit its parent's sync_type")
    return snapshot


def cursor_value(value, cursor_type, label="Cursor"):
    if cursor_type == "NUMERIC":
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ProtocolError(f"{label} requires a finite number")
        return value
    if cursor_type == "TIMESTAMP":
        if not isinstance(value, str):
            raise ProtocolError(f"{label} requires an ISO timestamp with timezone")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("timezone is required")
            return parsed
        except ValueError as error:
            raise ProtocolError(f"{label} requires an ISO timestamp with timezone") from error
    raise ProtocolError(f"Unsupported cursor_type: {cursor_type}")


def validate_incremental(incremental, columns, name):
    if not isinstance(incremental, dict):
        raise ProtocolError(f"Table {name} incremental must be an object")
    field = incremental.get("cursor_field")
    if not isinstance(field, str) or field not in columns:
        raise ProtocolError(f"Table {name} requires an existing incremental.cursor_field")
    kind = incremental.get("cursor_type")
    expected = {"NUMERIC": {"INTEGER", "DOUBLE"}, "TIMESTAMP": {"STRING"}}
    if not isinstance(kind, str) or kind not in expected or columns[field] not in expected[kind]:
        raise ProtocolError(f"Table {name} cursor_type does not match {field}")
    if "start_position" not in incremental:
        raise ProtocolError(f"Table {name} requires incremental.start_position")
    cursor_value(incremental["start_position"], kind, f"Table {name} start_position")


def validate_record(definition, record):
    name = definition["table"]
    if not isinstance(record, dict):
        raise ProtocolError(f"Record for {name} must be an object")
    unknown = set(record).difference(definition["columns"])
    if unknown:
        raise ProtocolError(f"Unknown columns for {name!r}: {sorted(unknown, key=str)}")
    if any(record.get(field) is None for field in definition["primary_key"]):
        raise ProtocolError(f"Primary key for {name!r} cannot be missing or null")
    for field, kind in definition["columns"].items():
        value = record.get(field)
        if value is None:
            continue
        matches = (
            (kind == "STRING" and isinstance(value, str))
            or (kind == "INTEGER" and type(value) is int and -(2**63) <= value < 2**63)
            or (kind == "DOUBLE" and type(value) in (int, float) and math.isfinite(value))
            or (kind == "BOOLEAN" and type(value) is bool)
            or kind == "JSON"
        )
        if not matches:
            raise ProtocolError(f"Column {name}.{field} requires {kind}")
    version = definition.get("version_field")
    if version is not None:
        kind = "TIMESTAMP" if definition["columns"][version] == "STRING" else "NUMERIC"
        cursor_value(record.get(version), kind, f"Record version {name}.{version}")
    partition = definition.get("partition_key")
    if partition is not None and record.get(partition) in (None, ""):
        raise ProtocolError(f"Partition key {name}.{partition} must be present and nonempty")
    incremental = definition.get("incremental")
    if incremental and not definition.get("parent"):
        field = incremental["cursor_field"]
        cursor_value(record.get(field), incremental["cursor_type"], f"Record cursor {name}.{field}")


def validate_record_set(message, tables, selected_tables=None):
    validate_message(message)
    if message["type"] != "RECORD_SET":
        raise ProtocolError("Expected a RECORD_SET message")
    definitions = tables if isinstance(tables, dict) else {table["table"]: table for table in tables}
    selected = set(definitions if selected_tables is None else selected_tables)
    name = message["table"]
    if name not in selected or name not in definitions or definitions[name].get("parent"):
        raise ProtocolError(f"Unselected or invalid master table: {name}")
    expected = {child_name: child for child_name, child in definitions.items()
                if child.get("parent") == name and child_name in selected}
    if set(message["children"]) != set(expected):
        raise ProtocolError(f"RECORD_SET must include all selected child collections of {name}")
    validate_record(definitions[name], message["data"])
    for child_name, child in expected.items():
        collection = message["children"][child_name]
        parent_values = {field: message["data"].get(parent_field)
                         for field, parent_field in child["parent_key"].items()}
        if any(value is None for value in parent_values.values()) or collection["parent_values"] != parent_values:
            raise ProtocolError(f"Incorrect parent_values for {child_name}")
        seen = set()
        for record in collection["records"]:
            validate_record(child, record)
            if any(record.get(field) != value for field, value in parent_values.items()):
                raise ProtocolError(f"Parent-key mismatch in {child_name}")
            if child["primary_key"]:
                identity = json.dumps([record[field] for field in child["primary_key"]], sort_keys=True)
                if identity in seen:
                    raise ProtocolError(f"Duplicate child primary key in {child_name}")
                seen.add(identity)
    return message


def message_record_count(message):
    if message.get("type") == "UPSERT":
        return 1
    if message.get("type") == "RECORD_SET":
        return 1 + sum(len(collection["records"]) for collection in message["children"].values())
    return 0


def _validate_checkpoint_id(value: Any) -> None:
    if isinstance(value, str) and value.strip():
        return
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return
    raise ProtocolError("checkpoint_id must be a nonempty string or nonnegative integer")


def validate_message(message: Any) -> dict:
    if not isinstance(message, dict):
        raise ProtocolError("Protocol messages must be objects")
    _validate_json(message)
    message_type = message.get("type")
    if message_type == "SCHEMA":
        validate_schema(message.get("tables"))
    elif message_type == "UPSERT":
        _nonempty_string(message.get("table"), "UPSERT table")
        if not isinstance(message.get("data"), dict):
            raise ProtocolError("UPSERT data must be an object")
    elif message_type == "RECORD_SET":
        _nonempty_string(message.get("table"), "RECORD_SET table")
        if not isinstance(message.get("data"), dict) or not isinstance(message.get("children"), dict):
            raise ProtocolError("RECORD_SET requires data and children objects")
        for name, collection in message["children"].items():
            _nonempty_string(name, "Child table")
            if not isinstance(collection, dict) or not isinstance(collection.get("parent_values"), dict):
                raise ProtocolError("Child collection requires parent_values")
            if not isinstance(collection.get("records"), list) or any(not isinstance(record, dict) for record in collection["records"]):
                raise ProtocolError("Child collection records must be a list of objects")
    elif message_type == "CHECKPOINT":
        if not isinstance(message.get("state"), dict):
            raise ProtocolError("CHECKPOINT state must be an object")
        if "checkpoint_id" in message:
            _validate_checkpoint_id(message["checkpoint_id"])
    elif message_type == "PROGRESS":
        if type(message.get("records")) is not int or message["records"] < 0:
            raise ProtocolError("PROGRESS requires a nonnegative committed record count")
    elif message_type == "ACK":
        _validate_checkpoint_id(message.get("checkpoint_id"))
        if "records" in message:
            count = message["records"]
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                raise ProtocolError("ACK records must be a nonnegative integer")
    elif message_type == "COMPLETE":
        pass
    elif message_type == "ERROR":
        _nonempty_string(message.get("message"), "ERROR message")
    else:
        raise ProtocolError(f"Unknown protocol message type: {message_type}")
    return message


def encode_message(message: dict) -> str:
    try:
        validate_message(message)
        return json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (RecursionError, OverflowError) as error:
        raise ProtocolError("Protocol message is too deeply nested") from error


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError(f"Duplicate JSON object key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ProtocolError(f"Invalid JSON constant: {value}")


def decode_message(line: str) -> dict:
    if not isinstance(line, str):
        raise ProtocolError("Protocol input must be a JSON string")
    try:
        message = json.loads(
            line,
            parse_constant=_reject_constant,
            object_pairs_hook=_reject_duplicate_keys,
        )
        return validate_message(message)
    except (json.JSONDecodeError, RecursionError, OverflowError) as error:
        raise ProtocolError(f"Invalid protocol JSON: {error}") from error
