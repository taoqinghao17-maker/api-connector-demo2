"""Read-only local API that accepts AES-256-GCM encrypted query parameters."""

import argparse
import base64
import binascii
import hmac
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


API_TOKEN = "demo-encrypted-api-token"
ENCRYPTION_KEY = bytes(range(32))
AAD = b"orders-query-v1"
QUERY_PATH = "/" + "v1/orders/query"
ORDERS = [
    {"order_id": "E1001", "customer_name": "示例客户甲", "amount": 128.5, "status": "paid", "updated_at": "2026-12-01T08:00:00Z"},
    {"order_id": "E1002", "customer_name": "示例客户乙", "amount": 260.0, "status": "pending", "updated_at": "2026-12-01T09:00:00Z"},
    {"order_id": "E1003", "customer_name": "示例客户丙", "amount": 89.9, "status": "shipped", "updated_at": "2026-12-01T10:00:00Z"},
    {"order_id": "E1004", "customer_name": "示例客户丁", "amount": 399.0, "status": "paid", "updated_at": "2026-12-01T11:00:00Z"},
    {"order_id": "E1005", "customer_name": "示例客户戊", "amount": 56.8, "status": "shipped", "updated_at": "2026-12-01T12:00:00Z"},
]
API_DOCUMENTATION = {
    "service": "encrypted-orders-api",
    "purpose": "Local read-only synthetic orders for testing encrypted request parameters",
    "query": {"method": "POST", "path": QUERY_PATH, "content_type": "application/json"},
    "authentication": {"header": "Authorization", "format": "Bearer <api_token>"},
    "connection_parameters": {
        "api_token": {"type": "secret", "required": True, "label": "认证 Token"},
        "encryption_key": {"type": "secret", "required": True, "label": "AES 加密密钥（Base64）"},
    },
    "encryption": {
        "algorithm": "AES-256-GCM",
        "key": "Standard Base64 decoded into exactly 32 bytes; do not use the Base64 text as the key bytes",
        "nonce": "Generate a fresh random 12-byte nonce for every request, then encode with standard Base64",
        "aad_utf8": "orders-query-v1",
        "plaintext": "Serialize the complete query object as JSON and encode it as UTF-8",
        "ciphertext": "AESGCM.encrypt(nonce, plaintext, aad) returns ciphertext followed by a 16-byte authentication tag; encode the entire result with standard Base64",
        "request_body": {"nonce": "Base64 of the nonce", "ciphertext": "Base64 of ciphertext plus tag"},
        "plaintext_request_rejected": True,
    },
    "decrypted_query": {
        "example": {"page_num": 1, "page_size": 2, "status": "all"},
        "required_fields": ["page_num", "page_size", "status"],
        "page_num": "Integer 1..10000, starting from 1",
        "page_size": "Integer 1 or 2; keep constant during pagination",
        "status": "One of all, pending, paid, shipped; keep constant during pagination",
        "unknown_fields": "Rejected",
    },
    "response": {
        "format": {"code": 0, "rows": [ORDERS[0]], "pagination": {"page_num": 1, "page_size": 2, "total": 5, "has_more": True}},
        "fields": {"order_id": "STRING, non-null unique ID", "customer_name": "STRING", "amount": "DOUBLE", "status": "STRING", "updated_at": "STRING"},
        "pagination": "Read rows on every page, increment page_num while has_more is true; rebuild and encrypt the query with a new nonce for each page. Stop when has_more is false.",
        "test_expectation": "status=all and page_size=2 returns 2, 2, 1 rows on pages 1, 2, 3, with total=5",
        "mode": "Full refresh only; updated_at is not an incremental filter for this API",
        "encryption": "The response is ordinary unencrypted JSON",
    },
    "errors": {
        "400": "Malformed or plaintext envelope, invalid Base64 or nonce, invalid decrypted JSON or query parameters",
        "401": "Missing or invalid API token",
        "404": "Unknown endpoint",
        "405": "Unsupported method",
        "422": "AES-GCM authentication failed: wrong key, AAD, nonce, ciphertext or tag",
    },
    "python_dependency": "cryptography.hazmat.primitives.ciphers.aead.AESGCM",
    "data": "Five fixed synthetic orders; no business write or administration API",
}


class RequestError(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def reject_constant(value):
    raise ValueError("Non-finite JSON numbers are not supported")


def unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Duplicate JSON field")
        result[name] = value
    return result


def decode_json(value):
    return json.loads(value, object_pairs_hook=unique_object, parse_constant=reject_constant)


class EncryptedOrdersServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, request_log=None):
        self.request_log = Path(request_log) if request_log else None
        self.log_lock = threading.Lock()
        self.encrypted_requests = 0
        if self.request_log:
            self.request_log.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(address, EncryptedOrdersHandler)


class EncryptedOrdersHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *arguments):
        return

    def send_json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def record_result(self, status, *, encrypted=False, page_num=None, rows_returned=None):
        event = {"at": datetime.now(timezone.utc).isoformat(), "method": self.command,
                 "path": urlsplit(self.path).path, "http_status": status, "encrypted": encrypted}
        if page_num is not None:
            event.update(page_num=page_num, rows_returned=rows_returned)
        with self.server.log_lock:
            if encrypted:
                self.server.encrypted_requests += 1
            if self.server.request_log:
                with self.server.request_log.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(event, ensure_ascii=False) + "\n")

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/health":
            with self.server.log_lock:
                count = self.server.encrypted_requests
            self.send_json(200, {"status": "ok", "service": "encrypted-orders-api", "record_count": len(ORDERS), "encrypted_requests": count})
        elif path in {"/", "/docs"}:
            self.send_json(200, API_DOCUMENTATION)
        elif path == QUERY_PATH:
            self.send_json(405, {"code": 405, "error": "Use POST for this read-only query"})
        else:
            self.send_json(404, {"code": 404, "error": "Unknown endpoint"})

    def read_query(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536 or self.headers.get_content_type() != "application/json":
                raise ValueError()
            envelope = decode_json(self.rfile.read(length))
            if not isinstance(envelope, dict) or set(envelope) != {"nonce", "ciphertext"}:
                raise ValueError()
            if any(not isinstance(envelope[name], str) for name in ("nonce", "ciphertext")):
                raise ValueError()
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
            if len(nonce) != 12 or len(ciphertext) < 16:
                raise ValueError()
        except (ValueError, TypeError, binascii.Error, UnicodeDecodeError):
            raise RequestError(400, "Send only Base64 nonce and ciphertext in a JSON envelope; nonce must decode to 12 bytes") from None
        try:
            plaintext = AESGCM(ENCRYPTION_KEY).decrypt(nonce, ciphertext, AAD)
        except InvalidTag:
            raise RequestError(422, "AES-GCM authentication failed; check key, AAD, nonce, ciphertext and tag") from None
        try:
            query = decode_json(plaintext)
            if not isinstance(query, dict) or set(query) != {"page_num", "page_size", "status"}:
                raise ValueError()
            if type(query["page_num"]) is not int or not 1 <= query["page_num"] <= 10000:
                raise ValueError()
            if type(query["page_size"]) is not int or not 1 <= query["page_size"] <= 2:
                raise ValueError()
            if not isinstance(query["status"], str) or query["status"] not in {"all", "pending", "paid", "shipped"}:
                raise ValueError()
            return query
        except (ValueError, TypeError, UnicodeDecodeError):
            raise RequestError(400, "Decrypted query must contain page_num (1..10000), page_size (1..2), and status (all/pending/paid/shipped)") from None

    def do_POST(self):
        try:
            path = urlsplit(self.path).path
            if path in {"/", "/health", "/docs"}:
                raise RequestError(405, "Use GET for this endpoint")
            if path != QUERY_PATH:
                raise RequestError(404, "Unknown endpoint")
            authorization = self.headers.get("Authorization", "").encode("utf-8")
            if not hmac.compare_digest(authorization, ("Bearer " + API_TOKEN).encode("utf-8")):
                raise RequestError(401, "Provide a valid Bearer token")
            query = self.read_query()
            filtered = [order for order in ORDERS if query["status"] == "all" or order["status"] == query["status"]]
            offset = (query["page_num"] - 1) * query["page_size"]
            rows = filtered[offset:offset + query["page_size"]]
            self.record_result(200, encrypted=True, page_num=query["page_num"], rows_returned=len(rows))
            self.send_json(200, {"code": 0, "rows": rows, "pagination": {
                "page_num": query["page_num"], "page_size": query["page_size"],
                "total": len(filtered), "has_more": offset + len(rows) < len(filtered),
            }})
        except RequestError as error:
            self.record_result(error.status)
            self.send_json(error.status, {"code": error.status, "error": str(error)})

    def do_PUT(self):
        self.send_json(405, {"code": 405, "error": "Only the documented GET and POST endpoints are supported"})

    do_DELETE = do_PUT
    do_PATCH = do_PUT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8793)
    parser.add_argument("--request-log", type=Path)
    arguments = parser.parse_args()
    server = EncryptedOrdersServer(("127.0.0.1", arguments.port), arguments.request_log)
    print("Encrypted orders API: http://127.0.0.1:" + str(server.server_address[1]), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
