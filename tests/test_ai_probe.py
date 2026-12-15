import json
import importlib.util
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from connector_demo.runtime.ai_probe import normalize_origins, run_probe


class ProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.requests = []
        cls.other_requests = []

        class OtherHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                cls.other_requests.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{}')

            def log_message(self, *args):
                pass

        cls.other_server = ThreadingHTTPServer(("127.0.0.1", 0), OtherHandler)
        cls.other_origin = "http://127.0.0.1:" + str(cls.other_server.server_port)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                cls.requests.append((self.path, self.headers.get("Authorization")))
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", cls.other_origin + "/unwanted")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": [{"id": 1, "title": "Test"}]}).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                cls.requests.append((self.path, body))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"data": body}).encode())

            def log_message(self, *args):
                pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.origin = "http://127.0.0.1:" + str(cls.server.server_port)
        for server in (cls.server, cls.other_server):
            threading.Thread(target=server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for server in (cls.server, cls.other_server):
            server.shutdown()
            server.server_close()

    def probe(self, code, config=None, **kwargs):
        return run_probe(code, config or {}, allowed_origins=[self.origin], **kwargs)

    def test_real_authenticated_http_get_and_json_parsing(self):
        token = "synthetic-probe-auth-value"
        result = self.probe("""
import json
from urllib.request import Request, urlopen
req = Request(%r + '/records', headers={'Authorization': 'Bearer ' + config['api_token']})
with urlopen(req, timeout=2) as resp:
    print(resp.status, json.loads(resp.read())['data'][0]['title'])
""" % self.origin, {"api_token": token})
        self.assertEqual(result["status"], "succeeded", result)
        self.assertIn("200 Test", result["stdout"])
        self.assertIn(("/records", "Bearer " + token), self.requests)
        self.assertNotIn(token, json.dumps(result))

    def test_post_body_and_standard_library_parsing(self):
        result = self.probe("""
import json
from urllib.request import Request, urlopen
request = Request(%r + '/query', data=json.dumps({'page': 1}).encode(),
                  headers={'Content-Type': 'application/json'}, method='POST')
with urlopen(request, timeout=2) as response:
    print(json.loads(response.read())['data']['page'])
import csv, io
import xml.etree.ElementTree as ET
print(next(csv.DictReader(io.StringIO('id,name\\n1,example\\n')))['name'])
print(ET.fromstring('<root><id>2</id></root>').findtext('id'))
""" % self.origin)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["stdout"], "1\nexample\n2\n")

    @unittest.skipUnless(importlib.util.find_spec("requests"), "requests is not installed")
    def test_third_party_http_library_uses_pinned_network(self):
        result = self.probe("import requests\nresponse = requests.get(%r + '/records', timeout=2)\n"
                            "response.raise_for_status()\nprint(response.json()['data'][0]['title'])"
                            % self.origin)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["stdout"], "Test\n")

    def test_different_origin_and_redirect_are_blocked_before_destination(self):
        previous = len(self.other_requests)
        for url in (self.other_origin + "/direct", self.origin + "/redirect"):
            with self.subTest(url=url):
                result = self.probe("from urllib.request import urlopen\nurlopen(%r, timeout=2)" % url)
                self.assertEqual(result["status"], "failed", result)
                self.assertIn("not authorized", result["stderr"])
        self.assertEqual(len(self.other_requests), previous)

    def test_raw_socket_to_non_api_destination_is_blocked(self):
        result = self.probe("import socket\nsocket.create_connection(('127.0.0.1', %d), timeout=2)"
                            % self.other_server.server_port)
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("not authorized", result["stderr"])

    def test_external_file_reads_and_writes_are_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private.txt"
            path.write_text("do-not-disclose-me")
            for code in ("print(open(%r).read())" % str(path),
                         "open(%r, 'w').write('changed')" % str(path)):
                result = self.probe(code)
                self.assertEqual(result["status"], "failed", result)
                self.assertIn("File access", result["stderr"])
                self.assertNotIn("do-not-disclose-me", json.dumps(result))
            self.assertEqual(path.read_text(), "do-not-disclose-me")

    def test_temporary_workspace_files_are_allowed(self):
        result = self.probe("from pathlib import Path\np = Path('sample.csv')\np.write_text('id\\n1')\nprint(p.read_text())")
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["stdout"], "id\n1\n")

    def test_process_execution_and_native_modules_are_blocked(self):
        for code in ("import subprocess", "import ctypes", "import os\nos.system('echo should-not-run')"):
            result = self.probe(code)
            self.assertEqual(result["status"], "failed", result)
            self.assertIn("disabled", result["stderr"])

    def test_parent_environment_is_not_exposed(self):
        with patch.dict(os.environ, {"CONNECTOR_PROBE_TEST_SECRET": "parent-only-value"}):
            result = self.probe("import os\nprint(os.environ.get('CONNECTOR_PROBE_TEST_SECRET', 'absent'))")
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["stdout"], "absent\n")

    def test_configuration_and_encoded_secrets_are_redacted(self):
        token = "synthetic token/+value"
        result = self.probe("""
import base64
from urllib.parse import quote
print(config['api_token'])
print(quote(config['api_token'], safe=''))
print(base64.b64encode(config['api_token'].encode()).decode())
raise RuntimeError(config['api_token'])
""", {"api_token": token})
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result["stdout"].count("[REDACTED]"), 3)
        self.assertNotIn(token, json.dumps(result))
        self.assertIn("[REDACTED]", result["stderr"])

    def test_timeout_terminates_worker(self):
        started = time.monotonic()
        result = self.probe("import time\ntime.sleep(60)", timeout_seconds=0.3)
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("timed out", result["error"])
        self.assertLess(time.monotonic() - started, 3)

    def test_cancel_terminates_worker(self):
        cancel = threading.Event()
        timer = threading.Timer(0.3, cancel.set)
        timer.start()
        try:
            result = self.probe("import time\ntime.sleep(60)", cancel_event=cancel)
        finally:
            timer.cancel()
        self.assertEqual(result["status"], "failed", result)
        self.assertTrue(result["cancelled"])

    def test_output_is_bounded_and_worker_stopped(self):
        result = self.probe("while True:\n    print('x' * 4096)")
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("output exceeded", result["error"])
        self.assertLessEqual(len(result["stdout"].encode()) + len(result["stderr"].encode()), 32768)

    def test_no_origins_can_still_parse_sample_without_network(self):
        result = run_probe("import json\nprint(json.loads('{\"ok\": true}')[\"ok\"])", {}, allowed_origins=[])
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["stdout"], "True\n")

    def test_origins_require_exact_http_origin(self):
        self.assertEqual(normalize_origins(["https://EXAMPLE.com:443/", "http://localhost:1234"]),
                         ["http://localhost:1234", "https://example.com"])
        for origins in (["file:///tmp"], ["https://example.com/api"], ["http://user:password@example.com"],
                        ["https://example.com/?token=secret"], ["http://example.com:99999"]):
            with self.subTest(origins=origins), self.assertRaises(ValueError):
                normalize_origins(origins)


if __name__ == "__main__":
    unittest.main()
