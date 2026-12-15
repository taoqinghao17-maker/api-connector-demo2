import json
import math
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from connector_demo.sdk.messages import cursor_value, validate_record, validate_record_set, validate_schema


_SQL_TYPES = {
    "STRING": "TEXT",
    "INTEGER": "INTEGER",
    "DOUBLE": "REAL",
    "BOOLEAN": "INTEGER",
    "JSON": "TEXT",
}


def _quote_identifier(identifier: str) -> str:
    if not isinstance(identifier, str) or not identifier or "\x00" in identifier:
        raise ValueError("SQL identifiers must be nonempty strings without NUL characters")
    return '"' + identifier.replace('"', '""') + '"'


def _validate_json(value: Any) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("JSON values cannot contain NaN or infinity")
        return
    if isinstance(value, list):
        for item in value:
            _validate_json(item)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON object keys must be strings")
            _validate_json(item)
        return
    raise ValueError(f"Unsupported JSON value type: {type(value).__name__}")


class SQLiteDestination:
    """Write complete rows, committing bounded batches and explicit checkpoints."""

    def __init__(
        self,
        path: str | Path,
        tables: list[dict],
        selected_tables: list[str],
        batch_size: int = 100,
    ) -> None:
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size <= 0:
            raise ValueError("batch_size must be a positive integer")
        validated_tables = validate_schema(tables)
        self._tables = {table["table"]: table for table in validated_tables}
        if not isinstance(selected_tables, list) or not selected_tables:
            raise ValueError("selected_tables must be a nonempty list")
        if any(not isinstance(name, str) for name in selected_tables):
            raise ValueError("selected_tables must contain table names")
        if len(set(selected_tables)) != len(selected_tables):
            raise ValueError("selected_tables must not contain duplicates")
        unknown = set(selected_tables).difference(self._tables)
        if unknown:
            raise ValueError(f"Unknown selected tables: {sorted(unknown)}")
        selected_tables = list(selected_tables)
        for table_name in selected_tables:
            parent = self._tables[table_name].get("parent")
            if parent and parent not in selected_tables:
                if parent not in self._tables:
                    raise ValueError(f"Unknown parent table: {parent}")
                selected_tables.append(parent)
        if len({name.casefold() for name in self._tables}) != len(self._tables):
            raise ValueError("SQLite table names must be unique ignoring case")
        for table in validated_tables:
            _quote_identifier(table["table"])
            if table["table"].lower().startswith("sqlite_"):
                raise ValueError("Table names beginning with sqlite_ are reserved")
            columns = table["columns"]
            if len({name.casefold() for name in columns}) != len(columns):
                raise ValueError("SQLite column names must be unique ignoring case")
            for column in columns:
                _quote_identifier(column)
        self._selected = set(selected_tables)
        self._batch_size = batch_size
        self._pending_records = 0
        self.records_written = 0
        self.records_processed = 0
        self._staged_records = 0
        self._pending_staged = 0
        self._closed = False
        self._finished = False
        self._statements: dict[str, str] = {}
        self._insert_statements: dict[str, str] = {}
        self._staging: dict[str, str] = {}
        self._write_targets: dict[str, str] = {}
        database_path = str(path)
        if database_path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(database_path, timeout=30)
        self._connection.execute("PRAGMA busy_timeout = 30000")
        try:
            self._connection.execute("BEGIN")
            for table_name in selected_tables:
                self._prepare_table(self._tables[table_name])
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            self._connection.close()
            self._closed = True
            raise

    def _prepare_table(self, table: dict) -> None:
        table_name = table["table"]
        columns = table["columns"]
        primary_key = table["primary_key"]
        quoted_table = "main." + _quote_identifier(table_name)
        existing = self._connection.execute(
            "SELECT type FROM sqlite_master WHERE name = ? COLLATE NOCASE",
            (table_name,),
        ).fetchone()
        if existing:
            if existing[0] != "table":
                raise ValueError(f"Target {table_name!r} exists but is not a table")
            actual = self._connection.execute(
                f"PRAGMA main.table_info({_quote_identifier(table_name)})"
            ).fetchall()
            expected_types = {name: _SQL_TYPES[kind] for name, kind in columns.items()}
            actual_types = {row[1]: row[2].upper() for row in actual}
            actual_primary = [row[1] for row in sorted(actual, key=lambda item: item[5]) if row[5]]
            nullable_primary = any(row[1] in primary_key and not row[3] for row in actual)
            if actual_types != expected_types or actual_primary != primary_key or nullable_primary:
                raise ValueError(f"Existing target schema or primary key differs for {table_name!r}")
        definitions = [
            f"{_quote_identifier(name)} {_SQL_TYPES[kind]}"
            + (" NOT NULL" if name in primary_key else "")
            for name, kind in columns.items()
        ]
        if primary_key:
            definitions.append(
                "PRIMARY KEY (" + ", ".join(_quote_identifier(name) for name in primary_key) + ")"
            )
        if not existing:
            self._connection.execute(f"CREATE TABLE {quoted_table} ({', '.join(definitions)})")
        if table.get("sync_type", "incremental") == "full_refresh":
            staging_name = "snapshot_" + uuid.uuid4().hex
            self._staging[table_name] = staging_name
            self._connection.execute(
                f"CREATE TEMP TABLE {_quote_identifier(staging_name)} ({', '.join(definitions)})"
            )
            quoted_table = "temp." + _quote_identifier(staging_name)
        self._write_targets[table_name] = quoted_table
        quoted_columns = ", ".join(_quote_identifier(name) for name in columns)
        placeholders = ", ".join("?" for _ in columns)
        conflict_columns = ", ".join(_quote_identifier(name) for name in primary_key)
        updates = [
            f"{_quote_identifier(name)} = excluded.{_quote_identifier(name)}"
            for name in columns
            if name not in primary_key
        ]
        conflict_action = "DO UPDATE SET " + ", ".join(updates) if updates else "DO NOTHING"
        self._statements[table_name] = f"INSERT INTO {quoted_table} ({quoted_columns}) VALUES ({placeholders})"
        self._insert_statements[table_name] = self._statements[table_name]
        if primary_key:
            self._statements[table_name] += f" ON CONFLICT ({conflict_columns}) {conflict_action}"

    @staticmethod
    def _convert_value(column: str, kind: str, value: Any) -> Any:
        if value is None:
            return None
        if kind == "STRING" and isinstance(value, str):
            return value
        if kind == "INTEGER" and type(value) is int and -(2**63) <= value < 2**63:
            return value
        if kind == "DOUBLE" and type(value) in (int, float):
            try:
                converted = float(value)
            except (ValueError, OverflowError):
                raise ValueError(f"Column {column!r} requires a finite DOUBLE") from None
            if math.isfinite(converted):
                return converted
        if kind == "BOOLEAN" and type(value) is bool:
            return int(value)
        if kind == "JSON":
            _validate_json(value)
            return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
        raise ValueError(f"Column {column!r} requires {kind}, received {type(value).__name__}")

    def _ensure_writable(self) -> None:
        if self._closed:
            raise RuntimeError("Destination is closed")
        if self._finished:
            raise RuntimeError("Destination has already completed")

    def _row_values(self, table: str, data: dict) -> list:
        if table not in self._selected:
            raise ValueError(f"Table {table!r} is not selected")
        if not isinstance(data, dict):
            raise ValueError("Record data must be a dictionary")
        definition = self._tables[table]
        validate_record(definition, data)
        unknown = set(data).difference(definition["columns"])
        if unknown:
            raise ValueError(f"Unknown columns for {table!r}: {sorted(unknown, key=str)}")
        for column in definition["primary_key"]:
            if data.get(column) is None:
                raise ValueError(f"Primary key {column!r} cannot be missing or null")
        return [
            self._convert_value(column, kind, data.get(column))
            for column, kind in definition["columns"].items()
        ]

    def _accept_version(self, table, values):
        definition = self._tables[table]
        version = definition.get("version_field")
        if not version:
            return True
        # Compare in the same transaction as the write, including child replacement.
        # Equal versions are re-applied, so a corrected snapshot can be replayed.
        if not self._connection.in_transaction:
            self._connection.execute("BEGIN IMMEDIATE")
        columns = list(definition["columns"])
        keys = definition["primary_key"]
        where = " AND ".join(f"{_quote_identifier(field)} = ?" for field in keys)
        stored = self._connection.execute(
            f"SELECT {_quote_identifier(version)} FROM {self._write_targets[table]} WHERE {where}",
            [values[columns.index(field)] for field in keys],
        ).fetchone()
        if stored is None or stored[0] is None:
            return True
        kind = "TIMESTAMP" if definition["columns"][version] == "STRING" else "NUMERIC"
        return cursor_value(values[columns.index(version)], kind) >= cursor_value(stored[0], kind)

    def _track(self, table, count):
        self.records_processed += count
        self._pending_records += count
        if table in self._staging:
            self._pending_staged += count
        if self._pending_records >= self._batch_size:
            self.commit()

    def upsert(self, table: str, data: dict) -> None:
        self._ensure_writable()
        values = self._row_values(table, data)
        if self._tables[table].get("parent"):
            raise ValueError("Child tables must be written as part of a RECORD_SET")
        if any(self._tables[name].get("parent") == table for name in self._selected):
            raise ValueError("Selected parent and child tables require a RECORD_SET")
        definition = self._tables[table]
        if definition.get("output_mode") != "AS_JSON" and (
            definition.get("table_role") == "MAIN"
            or any(child.get("parent") == table for child in self._tables.values())
        ):
            raise ValueError("Split master tables must be written as a RECORD_SET")
        if not self._accept_version(table, values):
            self.records_processed += 1
            return
        self._connection.execute(self._statements[table], values)
        self._track(table, 1)

    def write_record_set(self, message: dict) -> None:
        self._ensure_writable()
        validate_record_set(message, self._tables, self._selected)
        table_name = message["table"]
        parent_values = self._row_values(table_name, message["data"])
        child_operations = []
        record_count = 1
        for child_name, collection in message["children"].items():
            definition = self._tables[child_name]
            rows = [self._row_values(child_name, record) for record in collection["records"]]
            primary_key = definition["primary_key"]
            if primary_key:
                indexes = [list(definition["columns"]).index(column) for column in primary_key]
                keys = [tuple(row[index] for index in indexes) for row in rows]
                if len(set(keys)) != len(keys):
                    raise ValueError(f"Duplicate child primary keys in {child_name!r}")
            parent_columns = list(definition["parent_key"])
            predicate = " AND ".join(f"{_quote_identifier(column)} = ?" for column in parent_columns)
            arguments = [
                self._convert_value(column, definition["columns"][column], collection["parent_values"][column])
                for column in parent_columns
            ]
            child_operations.append((child_name, predicate, arguments, rows))
            record_count += len(rows)
        if not self._accept_version(table_name, parent_values):
            self.records_processed += record_count
            return
        if not self._connection.in_transaction:
            self._connection.execute("BEGIN")
        self._connection.execute("SAVEPOINT record_set")
        try:
            self._connection.execute(self._statements[table_name], parent_values)
            for child_name, predicate, arguments, rows in child_operations:
                self._connection.execute(
                    f"DELETE FROM {self._write_targets[child_name]} WHERE {predicate}", arguments
                )
                self._connection.executemany(self._insert_statements[child_name], rows)
            self._connection.execute("RELEASE SAVEPOINT record_set")
        except Exception:
            self._connection.execute("ROLLBACK TO SAVEPOINT record_set")
            self._connection.execute("RELEASE SAVEPOINT record_set")
            raise
        self._track(table_name, record_count)

    def commit(self) -> None:
        if self._closed:
            raise RuntimeError("Destination is closed")
        self._connection.commit()
        self.records_written += self._pending_records - self._pending_staged
        self._staged_records += self._pending_staged
        self._pending_records = self._pending_staged = 0

    @property
    def has_full_refresh(self) -> bool:
        return bool(self._staging)

    def finish(self) -> None:
        if self._closed:
            raise RuntimeError("Destination is closed")
        if self._finished:
            raise RuntimeError("Destination has already completed")
        try:
            if not self._connection.in_transaction:
                self._connection.execute("BEGIN")
            for table_name, staging_name in self._staging.items():
                target = "main." + _quote_identifier(table_name)
                staging = "temp." + _quote_identifier(staging_name)
                columns = ", ".join(
                    _quote_identifier(name) for name in self._tables[table_name]["columns"]
                )
                self._connection.execute(f"DELETE FROM {target}")
                self._connection.execute(
                    f"INSERT INTO {target} ({columns}) SELECT {columns} FROM {staging}"
                )
            self.commit()
            self.records_written += self._staged_records
            self._staged_records = 0
            self._finished = True
        except Exception:
            self.rollback()
            raise

    def rollback(self) -> None:
        if not self._closed:
            self._connection.rollback()
            self._pending_records = self._pending_staged = 0

    def close(self) -> None:
        if not self._closed:
            self.rollback()
            self._connection.close()
            self._closed = True
