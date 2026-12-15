import argparse
import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
API_TOKEN = "demo-ai-acceptance-token"
DIFF_LIMIT = 10
DEFINITIONS = {
    "warehouses": {
        "table": "warehouses", "primary_key": ["warehouse_id"],
        "columns": {"warehouse_id": "TEXT", "name": "TEXT"},
    },
    "split_shipments": {
        "table": "shipments", "primary_key": ["shipment_id"],
        "columns": {"shipment_id": "TEXT", "warehouse_id": "TEXT", "changed_at": "TEXT", "status": "TEXT"},
    },
    "split_shipment_lines": {
        "table": "shipment_lines", "primary_key": ["shipment_id", "line_id"],
        "columns": {"shipment_id": "TEXT", "line_id": "TEXT", "sku": "TEXT", "quantity": "INTEGER"},
    },
    "json_shipments": {
        "table": "shipments", "primary_key": ["shipment_id"],
        "columns": {"shipment_id": "TEXT", "warehouse_id": "TEXT", "changed_at": "TEXT", "status": "TEXT", "lines": "TEXT"},
    },
}


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def rows_digest(rows):
    serialized = sorted(canonical_json(row) for row in rows)
    return hashlib.sha256(canonical_json(serialized).encode("utf-8")).hexdigest()


def bounded(value):
    if isinstance(value, str) and len(value) > 500:
        return value[:500] + "..."
    if isinstance(value, list):
        return [bounded(item) for item in value[:DIFF_LIMIT]]
    if isinstance(value, dict):
        return {key: bounded(item) for key, item in value.items()}
    return value


def expected_records(snapshot):
    shipments = snapshot["shipments"]
    return {
        "warehouses": snapshot["warehouses"],
        "split_shipments": [{key: value for key, value in shipment.items() if key != "lines"} for shipment in shipments],
        "split_shipment_lines": [
            {**line, "shipment_id": shipment["shipment_id"]}
            for shipment in shipments for line in shipment["lines"]
        ],
        "json_shipments": shipments,
    }


def instance_kind(table):
    name = table.get("source_table")
    mode = table.get("subtable_mode", "AS_SUBTABLE")
    if name == "warehouses":
        return "warehouses"
    if name == "shipments" and mode in {"AS_JSON", "AS_SUBTABLE"}:
        return "json_shipments" if mode == "AS_JSON" else "split_shipments"
    if name == "shipment_lines" and mode == "AS_SUBTABLE":
        return "split_shipment_lines"
    raise ValueError(f"Unexpected source table or subtable mode: {name!r}, {mode!r}")


def index_rows(rows, primary_key):
    indexed = {}
    duplicates = []
    for row in rows:
        key = tuple(row[column] for column in primary_key)
        if key in indexed:
            duplicates.append(list(key))
        indexed[key] = row
    return indexed, duplicates


def compare_table(connection, definition, expected):
    table_name = definition["table"]
    quoted = '"' + table_name.replace('"', '""') + '"'
    metadata = connection.execute(f"PRAGMA main.table_info({quoted})").fetchall()
    if not metadata:
        return {"ok": False, "errors": [f"Missing physical table: {table_name}"], "expected_count": len(expected)}
    columns = {row[1]: row[2].upper() for row in metadata}
    primary_key = [row[1] for row in sorted(metadata, key=lambda row: row[5]) if row[5]]
    errors = []
    if columns != definition["columns"]:
        errors.append({"schema_mismatch": {"expected": definition["columns"], "actual": columns}})
    if primary_key != definition["primary_key"]:
        errors.append({"primary_key_mismatch": {"expected": definition["primary_key"], "actual": primary_key}})
    if any(not row[3] for row in metadata if row[1] in definition["primary_key"]):
        errors.append("Primary key columns must be NOT NULL")
    actual = [dict(row) for row in connection.execute(f"SELECT * FROM main.{quoted}")]
    for row in actual:
        if "lines" in row and isinstance(row["lines"], str):
            try:
                row["lines"] = json.loads(row["lines"])
            except ValueError:
                errors.append({"invalid_json": {"shipment_id": row.get("shipment_id"), "lines": bounded(row["lines"])}})
    result = {
        "expected_count": len(expected), "actual_count": len(actual),
        "expected_sha256": rows_digest(expected), "actual_sha256": rows_digest(actual),
        "schema": columns, "primary_key": primary_key,
    }
    if not set(definition["primary_key"]).issubset(columns):
        result.update(ok=False, errors=errors)
        return result
    expected_index, expected_duplicates = index_rows(expected, definition["primary_key"])
    actual_index, actual_duplicates = index_rows(actual, definition["primary_key"])
    if expected_duplicates:
        errors.append({"duplicate_source_keys": expected_duplicates[:DIFF_LIMIT]})
    if actual_duplicates:
        errors.append({"duplicate_target_keys": actual_duplicates[:DIFF_LIMIT]})
    missing = sorted(set(expected_index) - set(actual_index), key=repr)
    extra = sorted(set(actual_index) - set(expected_index), key=repr)
    changed = sorted(
        (key for key in expected_index.keys() & actual_index.keys() if expected_index[key] != actual_index[key]),
        key=repr,
    )
    if missing:
        errors.append({"missing_count": len(missing), "missing_rows": bounded([expected_index[key] for key in missing[:DIFF_LIMIT]])})
    if extra:
        errors.append({"extra_count": len(extra), "extra_rows": bounded([actual_index[key] for key in extra[:DIFF_LIMIT]])})
    if changed:
        errors.append({"changed_count": len(changed), "changed_rows": bounded([
            {"key": list(key), "expected": expected_index[key], "actual": actual_index[key]} for key in changed[:DIFF_LIMIT]
        ])})
    result.update(ok=not errors, errors=errors)
    return result


def verify(source_id, snapshot, catalog_root):
    catalog_path = catalog_root / "sync_tables.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    if not isinstance(catalog, list):
        raise ValueError("sync_tables.json must contain a list")
    tables = [table for table in catalog if table.get("source_id") == source_id]
    expected = expected_records(snapshot)
    report = {"source_id": source_id, "source_stage": snapshot["stage"], "source_fault_enabled": snapshot["fault_enabled"], "errors": [], "groups": []}
    groups = defaultdict(list)
    kinds = Counter()
    for table in tables:
        try:
            kind = instance_kind(table)
            kinds[kind] += 1
            owner = table.get("execution_group_id", table["id"])
            revision = table["revision"]
            if not isinstance(owner, str) or not isinstance(revision, str) or any(
                value in {"", ".", ".."} or "/" in value or "\\" in value for value in (owner, revision)
            ):
                raise ValueError("Invalid physical destination owner or revision")
            groups[(owner, revision)].append((table, kind))
        except (KeyError, ValueError) as error:
            report["errors"].append({"instance_id": table.get("id"), "error": str(error)})
    missing_kinds = sorted(set(DEFINITIONS) - set(kinds))
    if missing_kinds:
        report["errors"].append({"missing_required_instances": missing_kinds})
    report["instance_counts"] = dict(kinds)
    for (owner, revision), instances in sorted(groups.items()):
        database = catalog_root / "tables" / owner / f"target-{revision}.db"
        group_report = {"owner": owner, "revision": revision, "database": str(database), "errors": [], "instances": []}
        group_kinds = Counter(kind for _, kind in instances)
        allowed = (
            {"split_shipments", "split_shipment_lines"} if set(group_kinds) & {"split_shipments", "split_shipment_lines"}
            else {"json_shipments"} if "json_shipments" in group_kinds else {"warehouses"}
        )
        if set(group_kinds) != allowed or any(count != 1 for count in group_kinds.values()):
            group_report["errors"].append({"invalid_execution_group": {"expected": sorted(allowed), "actual": dict(group_kinds)}})
        if not database.is_file():
            group_report["errors"].append("Destination database does not exist; initial sync is incomplete")
        else:
            try:
                connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
                connection.row_factory = sqlite3.Row
                try:
                    connection.execute("PRAGMA query_only = ON")
                    physical_tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
                    expected_tables = {DEFINITIONS[kind]["table"] for kind in allowed}
                    if physical_tables != expected_tables:
                        group_report["errors"].append({"physical_tables_mismatch": {"expected": sorted(expected_tables), "actual": sorted(physical_tables)}})
                    for table, kind in instances:
                        result = compare_table(connection, DEFINITIONS[kind], expected[kind])
                        group_report["instances"].append({"id": table["id"], "name": table.get("name"), "kind": kind, **result})
                finally:
                    connection.close()
            except (sqlite3.Error, ValueError, TypeError) as error:
                group_report["errors"].append({"verification_error": str(error)})
        group_report["ok"] = not group_report["errors"] and len(group_report["instances"]) == len(instances) and all(instance["ok"] for instance in group_report["instances"])
        report["groups"].append(group_report)
    report["ok"] = not report["errors"] and bool(report["groups"]) and all(group["ok"] for group in report["groups"])
    return report


def main():
    parser = argparse.ArgumentParser(description="Read-only, independent verification of AI acceptance SQLite outputs")
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--api-url", default="http://127.0.0.1:8791")
    parser.add_argument("--phase", default="verification")
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    try:
        request = Request(options.api_url.rstrip("/") + "/admin/snapshot", headers={"Authorization": "Bearer " + API_TOKEN})
        with urlopen(request, timeout=15) as response:
            snapshot = json.load(response)
        report = verify(options.source_id, snapshot, ROOT / ".local/web/catalog")
    except Exception as error:
        report = {"ok": False, "source_id": options.source_id, "errors": [{"verification_error": str(error)}]}
    report.update(phase=options.phase, verified_at=datetime.now(timezone.utc).isoformat())
    encoded = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    if options.output:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
