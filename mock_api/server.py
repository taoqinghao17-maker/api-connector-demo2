import argparse
import hmac
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit


class DemoAPIHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *arguments):
        return

    def _send(self, status, body):
        encoded = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _orders(self, parameters):
        try:
            page = parameters.get("page", 1)
            page_size = parameters.get("per_page", 2)
            if type(page) is not int or type(page_size) is not int or page < 1 or not 1 <= page_size <= 1000:
                raise ValueError("Invalid pagination")
            payload = json.loads(self.server.data_file.read_text(encoding="utf-8"))
            records = payload.get("orders")
            if records is None:
                records = json.loads(Path(__file__).with_name("orders.json").read_text(encoding="utf-8"))
            updated_since = parameters.get("updated_since")
            if updated_since:
                records = [record for record in records if record["updated_at"] >= updated_since]
            records = sorted(records, key=lambda record: (record["updated_at"], record["id"]))
            start = (page - 1) * page_size
            end = start + page_size
            self._send(200, {"data": records[start:end], "next_page": page + 1 if end < len(records) else None})
        except (OSError, ValueError, KeyError, TypeError):
            self._send(400, {"error": "Invalid order request or fixture"})

    def do_POST(self):
        parsed = urlsplit(self.path)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536:
                raise ValueError()
            parameters = json.loads(self.rfile.read(length))
            if not isinstance(parameters, dict):
                raise ValueError()
        except (ValueError, UnicodeDecodeError):
            self._send(400, {"error": "A JSON request body is required"})
            return
        if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer demo-token"):
            self._send(401, {"error": "Unauthorized"})
            return
        if parsed.path != "/orders/search":
            self._send(404, {"error": "Not found"})
            return
        self.server.request_log.append({"method": "POST", "path": parsed.path, "body": parameters})
        self._orders(parameters)

    def do_GET(self):
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query)
        self.server.request_log.append({"path": parsed.path, "query": query})
        if parsed.path == "/health":
            self._send(200, {"status": "ok"})
            return
        authorization = self.headers.get("Authorization", "")
        if not hmac.compare_digest(authorization, "Bearer demo-token"):
            self._send(401, {"error": "Unauthorized"})
            return
        try:
            page = int(query.get("page", ["1"])[0])
            page_size = int(query.get("per_page", ["2"])[0])
            if page < 1 or page_size < 1 or page_size > 1000:
                raise ValueError()
        except ValueError:
            self._send(400, {"error": "page and per_page must be positive integers; per_page <= 1000"})
            return
        try:
            payload = json.loads(self.server.data_file.read_text(encoding="utf-8"))
            if parsed.path == "/projects":
                records = payload["projects"]
            else:
                segments = parsed.path.strip("/").split("/")
                if len(segments) != 3 or segments[0] != "projects" or segments[2] != "tasks":
                    self._send(404, {"error": "Not found"})
                    return
                project_id = unquote(segments[1])
                if self.server.fail_project == project_id and self.server.fail_page == page:
                    self._send(503, {"error": "Injected temporary API failure"})
                    return
                records = [record for record in payload["tasks"] if record["project_id"] == project_id]
            updated_since = query.get("updated_since", [None])[0]
            if updated_since:
                records = [record for record in records if record["updated_at"] >= updated_since]
            records = sorted(records, key=lambda record: (record["updated_at"], record["id"]))
        except (OSError, ValueError, KeyError, TypeError):
            self._send(500, {"error": "Invalid local fixture data"})
            return
        start = (page - 1) * page_size
        end = start + page_size
        next_page = page + 1 if end < len(records) else None
        self._send(200, {"data": records[start:end], "next_page": next_page})


def create_server(host="127.0.0.1", port=0, data_file=None, fail_project=None, fail_page=None):
    if fail_page is not None and (isinstance(fail_page, bool) or not isinstance(fail_page, int) or fail_page < 1):
        raise ValueError("fail_page must be a positive integer")
    server = ThreadingHTTPServer((host, port), DemoAPIHandler)
    server.daemon_threads = True
    server.data_file = Path(data_file) if data_file else Path(__file__).with_name("data.json")
    server.fail_project = fail_project
    server.fail_page = fail_page
    server.request_log = []
    return server


def main():
    parser = argparse.ArgumentParser(description="Run the local paginated project API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--data-file", type=Path)
    parser.add_argument("--fail-project")
    parser.add_argument("--fail-page", type=int)
    arguments = parser.parse_args()
    server = create_server(
        host=arguments.host,
        port=arguments.port,
        data_file=arguments.data_file,
        fail_project=arguments.fail_project,
        fail_page=arguments.fail_page,
    )
    print(f"Demo API listening on http://{arguments.host}:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
