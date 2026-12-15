import inspect

from .messages import ProtocolError, cursor_value, json_snapshot, validate_schema


def validate_cursor_value(value, incremental, label="Cursor"):
    return cursor_value(value, incremental["cursor_type"], label)


def callback_identity(callback):
    if inspect.ismethod(callback):
        return id(callback.__self__), id(callback.__func__)
    return id(callback)


def compile_catalog(tables):
    definitions = [table.definition() for table in tables]
    if not definitions:
        raise ProtocolError("Source must declare at least one Table")
    objects = {table.name: table for table in tables}
    if len(objects) != len(tables):
        raise ProtocolError("Duplicate table name")
    children = {}
    for table in tables:
        if table.parent is None:
            continue
        if table.parent not in objects or table.parent == table.name:
            raise ProtocolError(f"Invalid parent for {table.name}: {table.parent}")
        parent = objects[table.parent]
        if parent.parent is not None:
            raise ProtocolError("Only one level of master-detail tables is supported")
        if table.read is not None and callback_identity(table.read) != callback_identity(parent.read):
            raise ProtocolError(f"Child table {table.name} must inherit its parent's read function")
        if table.sync_type is not None and table.sync_type != parent.sync_type:
            raise ProtocolError(f"Child table {table.name} must inherit its parent's sync_type")
        if table.incremental is not None:
            raise ProtocolError(f"Configure incremental settings on parent {parent.name}, not child {table.name}")
        if (not isinstance(table.parent_key, dict) or not table.parent_key
                or any(not isinstance(field, str) or not isinstance(parent_field, str)
                       for field, parent_field in table.parent_key.items())):
            raise ProtocolError(f"Child table {table.name} requires parent_key mapping child fields to parent fields")
        children.setdefault(parent.name, []).append(table)
    for parent_name, nested in children.items():
        for child in nested:
            if (not isinstance(child.array_path, list) or not child.array_path
                    or any(not isinstance(part, str) or not part for part in child.array_path)):
                raise ProtocolError(f"Child table {child.name} requires a nonempty array_path of field names")
        paths = [tuple(child.array_path or []) for child in nested]
        if len(paths) != len(set(paths)):
            raise ProtocolError(f"Child array paths must be unique under {parent_name}")
        if any(first != second and first == second[:len(first)] for first in paths for second in paths):
            raise ProtocolError(f"Child array paths cannot overlap under {parent_name}")
    for table, definition in zip(tables, definitions):
        root = objects[table.parent] if table.parent is not None else table
        if table.parent is not None:
            definition["sync_type"] = root.sync_type
            definition["read"] = getattr(root.read, "__qualname__", type(root.read).__qualname__)
        role = "SUB" if table.parent is not None else "MAIN" if table.name in children else "NORMAL"
        definition.update(
            table_role=role, root_table=root.name,
            state_mode="cursor" if root.incremental is not None else "custom_state" if root.sync_type == "incremental" else "none",
            write_mode="replace_children" if role == "SUB" else "snapshot" if root.sync_type == "full_refresh" else "upsert" if table.primary_key else "append",
            field_roles={field: "NORMAL" for field in definition["columns"]},
            warnings=[],
            output_mode="AS_SUBTABLE",
        )
        if role == "SUB":
            for field in table.primary_key:
                definition["field_roles"][field] = "SUB_TABLE_KEY"
            for field in (table.parent_key or {}):
                definition["field_roles"][field] = "MAIN_TABLE_KEY"
            definition["incremental"] = json_snapshot(root.incremental)
        elif role == "MAIN":
            for field in table.primary_key:
                definition["field_roles"][field] = "MAIN_TABLE_KEY"
            definition["json_columns"] = dict(definition["columns"])
            for child in children[table.name]:
                if not isinstance(child.array_path, list) or not child.array_path:
                    raise ProtocolError(f"Child table {child.name} requires an array_path list")
                field = child.array_path[0]
                if len(child.array_path) == 1 and field in definition["columns"]:
                    raise ProtocolError(f"Master schema {table.name} must omit split array field {field}; AS_JSON adds it automatically")
                if field in definition["columns"] and definition["columns"][field] != "JSON":
                    raise ProtocolError(f"Nested array field {table.name}.{field} must have JSON type")
                definition["json_columns"][field] = "JSON"
            definition["nested_children"] = [child.name for child in children[table.name]]
        if definition["write_mode"] == "append" and table.allow_replay:
            definition["warnings"].append("无主键增量仅追加：失败重试和边界重读可能产生重复记录。")
        if definition["state_mode"] == "custom_state":
            definition["warnings"].append("旧版自定义断点：未声明标准增量游标，初始位置和进度由读取代码管理。")
    return validate_schema(definitions)


def resolve_catalog(tables, output_modes=None):
    modes = json_snapshot({} if output_modes is None else output_modes)
    if not isinstance(modes, dict) or any(not isinstance(mode, str) or mode not in {"AS_JSON", "AS_SUBTABLE"}
                                          for mode in modes.values()):
        raise ProtocolError("output_modes must map root table names to AS_JSON or AS_SUBTABLE")
    canonical = validate_schema(tables)
    roots = {table["table"] for table in canonical if table.get("table_role") == "MAIN"}
    if not set(modes) <= roots:
        raise ProtocolError("output_modes can only configure declared master tables")
    result = []
    for table in canonical:
        root = table.get("root_table", table["table"])
        mode = modes.get(root, "AS_SUBTABLE")
        if table.get("parent") and mode == "AS_JSON":
            continue
        if table.get("table_role") == "MAIN":
            table["output_mode"] = mode
            if mode == "AS_JSON":
                table["columns"] = dict(table["json_columns"])
                for field in table["columns"]:
                    table["field_roles"].setdefault(field, "NORMAL")
        result.append(table)
    return validate_schema(result)


def validate_initial_positions(tables, initial_positions=None):
    positions = json_snapshot({} if initial_positions is None else initial_positions)
    if not isinstance(positions, dict):
        raise ProtocolError("initial_positions must map root table names to cursor values")
    definitions = tables if isinstance(tables, dict) else {table["table"]: table for table in tables}
    for name, value in positions.items():
        definition = definitions.get(name)
        if not definition or definition.get("parent") or not definition.get("incremental"):
            raise ProtocolError(f"Initial position requires a root table with a declared cursor: {name}")
        validate_cursor_value(value, definition["incremental"], f"Initial position for {name}")
    return positions


def expand_selection(tables, selected_tables):
    definitions = tables if isinstance(tables, dict) else {table["table"]: table for table in tables}
    if not isinstance(selected_tables, (list, tuple, set, frozenset)) or not selected_tables:
        raise ProtocolError("Select at least one source table")
    if any(not isinstance(name, str) or name not in definitions for name in selected_tables):
        raise ProtocolError("Selected tables must be declared source tables")
    if len(set(selected_tables)) != len(selected_tables):
        raise ProtocolError("Selected tables must not contain duplicates")
    selected = set(selected_tables)
    for name in tuple(selected):
        parent = definitions[name].get("parent")
        if parent:
            selected.add(parent)
    return [name for name in definitions if name in selected]
