import argparse
import base64
import hashlib
import hmac
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit


API_TOKEN = "demo-ai-acceptance-token"
ROOT = Path(__file__).resolve().parents[1]
INITIAL_SHIPMENTS = [
    {
        "shipment_id": "S1001", "warehouse_id": "W1",
        "changed_at": "2026-12-01T08:00:00Z", "status": "packing",
        "lines": [
            {"line_id": "L1", "sku": "MOUSE-001", "quantity": 2},
            {"line_id": "L2", "sku": "KEYBOARD-002", "quantity": 1},
        ],
    },
    {
        "shipment_id": "S1002", "warehouse_id": "W1",
        "changed_at": "2026-12-01T09:00:00Z", "status": "shipped",
        "lines": [{"line_id": "L1", "sku": "STAND-003", "quantity": 1}],
    },
    {
        "shipment_id": "S1003", "warehouse_id": "W1",
        "changed_at": "2026-12-01T12:00:00Z", "status": "cancelled", "lines": [],
    },
    {
        "shipment_id": "S1004", "warehouse_id": "W2",
        "changed_at": "2026-12-01T11:00:00Z", "status": "packing",
        "lines": [
            {"line_id": "L1", "sku": "CABLE-004", "quantity": 3},
            {"line_id": "L2", "sku": "HUB-005", "quantity": 1},
            {"line_id": "L3", "sku": "CHARGER-006", "quantity": 2},
        ],
    },
]


def parse_timestamp(value):
    if not isinstance(value, str):
        raise ValueError("changed_since must be a timezone-aware ISO 8601 string or null")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("changed_since must include a timezone")
    return parsed.astimezone(timezone.utc)


def reject_json_constant(value):
    raise ValueError("Invalid JSON constant: " + value)


class RequestError(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class WarehouseStore:
    def __init__(self, database):
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        with self.connect() as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS metadata (name TEXT PRIMARY KEY, value INTEGER NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS warehouses (warehouse_id TEXT PRIMARY KEY, name TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS shipments (shipment_id TEXT PRIMARY KEY, warehouse_id TEXT NOT NULL, changed_at TEXT NOT NULL, status TEXT NOT NULL, lines TEXT NOT NULL)")
            connection.execute("INSERT OR IGNORE INTO metadata VALUES ('fault_enabled', 0)")
            if connection.execute("SELECT value FROM metadata WHERE name='stage'").fetchone() is None:
                connection.execute("INSERT INTO metadata VALUES ('stage', 0)")
                connection.executemany("INSERT INTO warehouses VALUES (?, ?)", [("W1", "上海仓库"), ("W2", "杭州仓库")])
                for shipment in INITIAL_SHIPMENTS:
                    self.save_shipment(connection, shipment)

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.database, timeout=15)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def save_shipment(connection, shipment):
        connection.execute(
            "INSERT INTO shipments VALUES (?, ?, ?, ?, ?) ON CONFLICT(shipment_id) DO UPDATE SET warehouse_id=excluded.warehouse_id, changed_at=excluded.changed_at, status=excluded.status, lines=excluded.lines",
            (shipment["shipment_id"], shipment["warehouse_id"], shipment["changed_at"], shipment["status"], json.dumps(shipment["lines"], ensure_ascii=False, allow_nan=False)),
        )

    def warehouses(self):
        with self.lock, self.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT warehouse_id, name FROM warehouses ORDER BY warehouse_id")]

    def snapshot(self):
        with self.lock, self.connect() as connection:
            stage = connection.execute("SELECT value FROM metadata WHERE name='stage'").fetchone()[0]
            fault_enabled = bool(connection.execute("SELECT value FROM metadata WHERE name='fault_enabled'").fetchone()[0])
            warehouses = [dict(row) for row in connection.execute("SELECT warehouse_id, name FROM warehouses ORDER BY warehouse_id")]
            shipments = []
            for row in connection.execute("SELECT * FROM shipments ORDER BY changed_at, shipment_id"):
                record = dict(row)
                record["lines"] = json.loads(record["lines"])
                shipments.append(record)
            return {"stage": stage, "fault_enabled": fault_enabled, "warehouses": warehouses, "shipments": shipments}

    def set_fault(self, enabled):
        with self.lock, self.connect() as connection:
            connection.execute("UPDATE metadata SET value=? WHERE name='fault_enabled'", (int(enabled),))
        return self.snapshot()

    def advance(self):
        with self.lock, self.connect() as connection:
            stage = connection.execute("SELECT value FROM metadata WHERE name='stage'").fetchone()[0]
            if stage >= 2:
                raise RequestError(409, "Both documented change batches have already been applied")
            current = dict(connection.execute("SELECT * FROM shipments WHERE shipment_id='S1001'").fetchone())
            current["lines"] = json.loads(current["lines"])
            if stage == 0:
                current.update(status="shipped", changed_at="2026-12-02T10:01:00Z", lines=current["lines"][:1])
                self.save_shipment(connection, {
                    "shipment_id": "S1005", "warehouse_id": "W2", "changed_at": "2026-12-02T09:01:00Z", "status": "created",
                    "lines": [
                        {"line_id": "L1", "sku": "DISPLAY-007", "quantity": 1},
                        {"line_id": "L2", "sku": "ARM-008", "quantity": 2},
                    ],
                })
            else:
                current.update(status="cancelled", changed_at="2026-12-02T11:02:00Z", lines=[])
            self.save_shipment(connection, current)
            connection.execute("UPDATE metadata SET value=? WHERE name='stage'", (stage + 1,))
        return self.snapshot()


class WarehouseServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, database, request_log):
        self.store = WarehouseStore(database)
        self.request_log = Path(request_log) if request_log else None
        self.log_lock = threading.Lock()
        self.cursor_key = hashlib.sha256(b"local-warehouse-acceptance-cursor-v1").digest()
        if self.request_log:
            self.request_log.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(address, WarehouseHandler)

    def encode_cursor(self, payload):
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(self.cursor_key, raw, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(signature + raw).decode("ascii").rstrip("=")

    def decode_cursor(self, token):
        if not isinstance(token, str) or len(token) > 4096:
            raise RequestError(400, "page_cursor must be an opaque cursor returned by this API")
        try:
            data = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
            signature, raw = data[:32], data[32:]
            if not hmac.compare_digest(signature, hmac.new(self.cursor_key, raw, hashlib.sha256).digest()):
                raise ValueError()
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError()
            return payload
        except (ValueError, UnicodeDecodeError) as error:
            raise RequestError(400, "Invalid page_cursor; pass the returned value unchanged") from error


class WarehouseHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *arguments):
        return

    def send_json(self, status, payload):
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def record_request(self, body=None):
        if not self.server.request_log:
            return
        record = {"at": datetime.now(timezone.utc).isoformat(), "method": self.command, "path": urlsplit(self.path).path}
        if body is not None:
            record["body"] = body
        with self.server.log_lock, self.server.request_log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")

    def authenticate(self):
        if not hmac.compare_digest(self.headers.get("Authorization", "").encode("utf-8"), ("Bearer " + API_TOKEN).encode("utf-8")):
            raise RequestError(401, "Provide a valid Bearer token")

    def read_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536:
                raise ValueError()
            if self.headers.get_content_type() != "application/json":
                raise ValueError()
            body = json.loads(self.rfile.read(length), parse_constant=reject_json_constant)
            if not isinstance(body, dict):
                raise ValueError()
            return body
        except (ValueError, UnicodeDecodeError) as error:
            raise RequestError(400, "A JSON object body with Content-Type application/json is required") from error

    def do_GET(self):
        self.record_request()
        try:
            path = urlsplit(self.path).path
            if path == "/health":
                self.send_json(200, {"status": "ok", "service": "warehouse-api"})
                return
            self.authenticate()
            if path == "/v1/warehouses":
                self.send_json(200, {"warehouses": self.server.store.warehouses()})
            elif path == "/admin/snapshot":
                self.send_json(200, self.server.store.snapshot())
            else:
                raise RequestError(404, "Unknown endpoint")
        except RequestError as error:
            self.send_json(error.status, {"error": str(error)})

    def do_POST(self):
        try:
            body = self.read_body()
            self.record_request(body)
            self.authenticate()
            path = urlsplit(self.path).path
            if path == "/admin/fault":
                if set(body) != {"enabled"} or type(body["enabled"]) is not bool:
                    raise RequestError(400, "The fault request body must contain a boolean enabled field")
                self.send_json(200, self.server.store.set_fault(body["enabled"]))
                return
            if path == "/admin/advance":
                if body:
                    raise RequestError(400, "The advance request body must be {}")
                self.send_json(200, self.server.store.advance())
                return
            segments = [unquote(segment) for segment in path.strip("/").split("/")]
            if len(segments) != 5 or segments[0:2] != ["v1", "warehouses"] or segments[3:] != ["shipments", "query"]:
                raise RequestError(404, "Unknown endpoint")
            self.query_shipments(segments[2], body)
        except RequestError as error:
            self.send_json(error.status, {"error": str(error)})

    def query_shipments(self, warehouse_id, body):
        if set(body) - {"changed_since", "page_cursor", "page_size"}:
            raise RequestError(400, "Unsupported request field")
        changed_since = body.get("changed_since")
        try:
            start = parse_timestamp(changed_since) if changed_since is not None else None
        except ValueError as error:
            raise RequestError(400, str(error)) from error
        page_size = body.get("page_size", 2)
        if type(page_size) is not int or not 1 <= page_size <= 2:
            raise RequestError(400, "page_size must be an integer from 1 to 2")
        snapshot = self.server.store.snapshot()
        if warehouse_id not in {warehouse["warehouse_id"] for warehouse in snapshot["warehouses"]}:
            raise RequestError(404, "Unknown warehouse")
        if warehouse_id == "W2" and snapshot["fault_enabled"]:
            raise RequestError(503, "Warehouse W2 is temporarily unavailable; retry this request later")
        scope = {"warehouse_id": warehouse_id, "changed_since": changed_since, "page_size": page_size, "stage": snapshot["stage"]}
        offset = 0
        if body.get("page_cursor") is not None:
            cursor = self.server.decode_cursor(body["page_cursor"])
            if cursor.get("stage") != snapshot["stage"]:
                raise RequestError(409, "Source changed between pages; restart from the last confirmed changed_since")
            if any(cursor.get(key) != value for key, value in scope.items()):
                raise RequestError(400, "The cursor belongs to a different request; keep warehouse and request parameters unchanged")
            offset = cursor.get("offset")
            if type(offset) is not int or offset <= 0:
                raise RequestError(400, "Invalid cursor position")
        records = [shipment for shipment in snapshot["shipments"] if shipment["warehouse_id"] == warehouse_id and (start is None or parse_timestamp(shipment["changed_at"]) >= start)]
        rows = records[offset:offset + page_size]
        next_offset = offset + len(rows)
        next_cursor = self.server.encode_cursor({**scope, "offset": next_offset}) if next_offset < len(records) else None
        self.send_json(200, {"rows": rows, "pagination": {"next_cursor": next_cursor}})


def main():
    parser = argparse.ArgumentParser(description="Persistent warehouse API for AI connector acceptance")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--database", type=Path, default=ROOT / ".local/ai-acceptance/api.db")
    parser.add_argument("--request-log", type=Path, default=ROOT / ".local/ai-acceptance/requests.jsonl")
    options = parser.parse_args()
    server = WarehouseServer((options.host, options.port), options.database, options.request_log)
    print(json.dumps({"url": f"http://{options.host}:{server.server_port}", "database": str(options.database), "request_log": str(options.request_log)}, ensure_ascii=False), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
