from dataclasses import replace

from .catalog import compile_catalog, resolve_catalog
from .messages import ProtocolError, json_snapshot
from .table import Table, validate_callback


class Source:
    def __init__(self, *, name, tables=None, readers=None, parameters=None, resources=None):
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Source name must be a nonempty string")
        self.readers = tuple(readers or ())
        if readers is not None:
            from .reader import HttpReader
            if tables is not None:
                raise TypeError("Use Source(readers=[...]); do not repeat tables on Source")
            if not isinstance(readers, (list, tuple)) or any(not isinstance(reader, HttpReader) for reader in readers):
                raise TypeError("Source readers must contain HttpReader instances")
            if len({id(reader) for reader in readers}) != len(readers):
                raise ProtocolError("A Reader instance must only be registered once")
            names = [reader.name for reader in readers]
            if any(not isinstance(value, str) or not value.strip() for value in names) or len(set(names)) != len(names):
                raise ProtocolError("Reader names must be nonempty and unique")
            for reader in readers:
                HttpReader._validate_definition(reader)
            registered = {id(reader) for reader in readers}
            for reader in readers:
                seen = set()
                current = reader
                while current is not None:
                    if not isinstance(current, HttpReader) or id(current) not in registered:
                        raise ProtocolError("Register every parent Reader in Source.readers")
                    if id(current) in seen:
                        raise ProtocolError("Reader parent references contain a cycle")
                    seen.add(id(current))
                    current = current.parent
            tables = []
            for reader in readers:
                for table in reader.tables:
                    if not isinstance(table, Table):
                        raise TypeError("Reader.tables must contain Table objects")
                    if table.read is not None:
                        raise ProtocolError("Reader-owned Table must not declare read; the SDK binds it")
                    if table.parent is None and table.sync_type == "incremental" and table.incremental is None:
                        raise ProtocolError("HttpReader incremental tables must declare cursor_field and an initial position")
                    tables.append(replace(table, read=reader._run if table.parent is None else None))
            owners = {table.name: reader for reader in readers for table in reader.tables}
            for reader in readers:
                for table in reader.tables:
                    if table.parent and owners.get(table.parent) is not reader:
                        raise ProtocolError("Master and nested child tables must belong to the same Reader")
        if not isinstance(tables, (list, tuple)) or any(not isinstance(table, Table) for table in tables):
            raise TypeError("Source tables must contain Table objects")
        self.name = name
        self.tables = tuple(tables)
        self.parameters = json_snapshot(parameters if parameters is not None else {})
        if not isinstance(self.parameters, dict):
            raise TypeError("parameters must be an object")
        for key, definition in self.parameters.items():
            if not key.strip() or not isinstance(definition, dict):
                raise ProtocolError("Each parameter requires a nonempty name and an object definition")
            if definition.get("type", "string") not in {"string", "secret", "integer", "boolean"}:
                raise ProtocolError(f"Unsupported parameter type: {key}")
            if "required" in definition and type(definition["required"]) is not bool:
                raise ProtocolError(f"Parameter {key!r} required must be boolean")
        self.resources = dict(resources or {})
        for key, factory in self.resources.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("Resource names must be nonempty strings")
            validate_callback(factory, f"Resource {key!r}")
        if self.tables:
            self.schema()

    def schema(self, configuration=None, output_modes=None):
        if not self.tables:
            raise ProtocolError("Source must declare at least one Table")
        return resolve_catalog(compile_catalog(self.tables), output_modes)

    def configuration(self, values):
        config = json_snapshot(values)
        if not isinstance(config, dict):
            raise ProtocolError("Configuration must be an object")
        for key, definition in self.parameters.items():
            if key not in config and "default" in definition:
                config[key] = json_snapshot(definition["default"])
            value = config.get(key)
            if value is None or value == "":
                if definition.get("required"):
                    raise ProtocolError(f"Missing required connection parameter: {key}")
                continue
            kind = definition.get("type", "string")
            expected = {"string": str, "secret": str, "integer": int, "boolean": bool}[kind]
            if type(value) is not expected:
                raise ProtocolError(f"Connection parameter {key!r} requires {kind}")
        return config
