import base64
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from connector_demo.web.server import create_server
from scripts.build_vendor_sdk_example import build_wheel


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class WebDependencyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="web-dependencies-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.server = create_server(project_root=PROJECT_ROOT, workspace=self.directory, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, path, payload=None, expected=200):
        headers = {"Content-Type": "application/json", "X-Connector-Demo": "local-ui"}
        request = Request(self.base_url + path, headers=headers,
                          data=None if payload is None else json.dumps(payload).encode("utf-8"))
        try:
            with urlopen(request, timeout=60) as response:
                self.assertEqual(response.status, expected)
                return json.load(response)
        except HTTPError as error:
            with error:
                body = json.load(error)
                self.assertEqual(error.code, expected, body)
                return body

    def test_uploaded_vendor_sdk_is_used_by_discovery_and_sync_and_retained_for_history(self):
        wheel = build_wheel(self.directory / "packages")
        code = (PROJECT_ROOT / "examples/vendor_sdk_connector.py").read_text(encoding="utf-8")
        source = self.request("/api/sources", {
            "name": "厂商 SDK HTTP 项目", "code": code,
            "configuration": {"api_token": "demo-token"}, "selected_tables": ["projects"],
        })
        endpoint = "/api/sources/" + source["id"]
        self.assertIsNone(source["dependencies"])
        failed = self.request(endpoint + "/debug", {})["debug"]
        self.assertEqual(failed["status"], "failed")
        self.assertIn("vendor_project_sdk", failed["error"])
        self.request(endpoint + "/publish", {}, expected=400)

        installed = self.request(endpoint + "/dependencies", {
            "uploads": [{"filename": wheel.name, "content_base64": base64.b64encode(wheel.read_bytes()).decode()}],
        })
        manifest = installed["dependencies"]
        self.assertNotEqual(installed["revision"], source["revision"])
        self.assertEqual(installed["tables"], [])
        self.assertNotIn("python_executable", manifest)
        self.assertNotIn("path", manifest["packages"][0])
        self.assertEqual(manifest["packages"][0]["filename"], wheel.name)
        self.assertTrue(any(item["name"].replace("_", "-") == "vendor-project-sdk"
                            and item["version"] == "1.0.0" for item in manifest["installed"]))
        debugged = self.request(endpoint + "/debug", {})
        self.assertEqual(debugged["debug"]["status"], "succeeded", debugged["debug"].get("error"))
        self.assertEqual(debugged["debug"]["tables"][0]["table"], "projects")
        self.assertEqual(debugged["debug"]["tables"][0]["records_read"], 3)
        self.assertFalse(list(self.directory.rglob("target-*.db")))
        discovered = self.request(endpoint + "/publish", {})
        table = self.request("/api/sync-tables", {
            "name": "SDK 项目表", "source_id": source["id"], "source_table": "projects",
        })
        started = self.request("/api/sync-tables/" + table["id"] + "/run", {})
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            result = self.request("/api/catalog/runs/" + started["id"])
            if result["status"] != "running":
                break
            time.sleep(0.03)
        self.assertEqual(result["status"], "succeeded", result.get("error"))
        self.assertEqual(self.request("/api/sync-tables/" + table["id"] + "/data")["count"], 3)
        snapshot = self.directory / "catalog/tables" / table["id"] / "runs" / started["id"] / "dependencies.json"
        frozen = json.loads(snapshot.read_text(encoding="utf-8"))
        self.assertEqual(frozen["id"], manifest["id"])
        interpreter = Path(frozen["python_executable"])
        self.assertTrue(interpreter.is_file())

        previous = self.request(endpoint)
        failed = self.request(endpoint + "/dependencies", {
            "uploads": [{"filename": "broken_sdk-1.0.0-py3-none-any.whl",
                         "content_base64": base64.b64encode(b"not a wheel").decode()}],
        }, expected=400)
        self.assertIn("log", failed)
        unchanged = self.request(endpoint)
        self.assertEqual(unchanged["revision"], previous["revision"])
        self.assertEqual(unchanged["dependencies"]["id"], manifest["id"])
        self.assertEqual(unchanged["tables"], previous["tables"])
        self.assertEqual(self.request(endpoint + "/debug", {})["debug"]["status"], "succeeded")

        removed = self.request(endpoint + "/dependencies", {"remove": [wheel.name]})
        self.assertIsNone(removed["dependencies"])
        self.assertNotEqual(removed["revision"], previous["revision"])
        self.assertEqual(removed["tables"], discovered["tables"])
        self.assertEqual(removed["published"]["revision"], discovered["published"]["revision"])
        self.assertIsNone(removed["debug"])
        self.request(endpoint + "/publish", {}, expected=400)
        self.assertTrue(interpreter.is_file())
        self.assertEqual(json.loads(snapshot.read_text(encoding="utf-8"))["id"], manifest["id"])
        self.assertEqual(self.request("/api/catalog/runs/" + started["id"])["status"], "succeeded")

    def test_dependency_build_blocks_changes_only_for_its_own_source(self):
        source = self.request("/api/catalog")["sources"][0]
        endpoint = "/api/sources/" + source["id"]
        entered = threading.Event()
        release = threading.Event()
        failures = []

        def build(*args, **kwargs):
            entered.set()
            if not release.wait(timeout=10):
                raise RuntimeError("Test build did not finish")
            return None

        def install():
            try:
                self.request(endpoint + "/dependencies", {"remove": []})
            except Exception as error:
                failures.append(error)

        with patch("connector_demo.web.catalog.DependencyManager.build", side_effect=build):
            thread = threading.Thread(target=install)
            thread.start()
            try:
                self.assertTrue(entered.wait(timeout=5))
                self.assertTrue(self.request(endpoint)["busy"])
                self.request(endpoint, {"name": "不能保存"}, expected=409)
                self.request(endpoint + "/discover", {}, expected=409)
                self.request(endpoint + "/dependencies", {"uploads": []}, expected=409)
                table = self.request("/api/catalog")["sync_tables"][0]
                self.request("/api/sync-tables/" + table["id"] + "/run", {}, expected=409)
                other = self.request("/api/sources", {"name": "另一个连接器"})
                self.assertIsNone(other["dependencies"])
            finally:
                release.set()
                thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(failures, [])
        self.assertFalse(self.request(endpoint)["busy"])


if __name__ == "__main__":
    unittest.main()
