import copy
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from connector_demo.web.server import create_server


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class WebDebugTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="connector-web-debug-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.server = create_server(project_root=PROJECT_ROOT, workspace=self.directory, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.api = f"http://127.0.0.1:{self.server.server_address[1]}"
        catalog = self.request("/api/catalog")
        self.source_id = catalog["sources"][0]["id"]
        self.table_id = catalog["sync_tables"][0]["id"]
        self.endpoint = "/api/sources/" + self.source_id

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, path, payload=None, expected=200):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(self.api + path, data=data, headers={
            "Content-Type": "application/json", "X-Connector-Demo": "local-ui",
        })
        try:
            with urlopen(request, timeout=45) as response:
                self.assertEqual(response.status, expected)
                return json.load(response)
        except HTTPError as error:
            with error:
                result = json.load(error)
                self.assertEqual(error.code, expected, result)
                return result

    def run_table(self):
        result = self.request("/api/sync-tables/" + self.table_id + "/run", {})
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            result = self.request("/api/catalog/runs/" + result["id"])
            if result["status"] != "running":
                self.assertEqual(result["status"], "succeeded", result.get("error"))
                return result
            time.sleep(0.03)
        self.fail("Sync did not finish")

    def test_debug_reads_real_api_without_writing_targets_states_or_sync_history(self):
        self.run_table()
        before = self.request("/api/sync-tables/" + self.table_id)
        database_bytes = {path: path.read_bytes() for path in self.directory.rglob("*.db")}
        history = copy.deepcopy(self.server.catalog.history)
        api_server = self.server.catalog.sources[self.source_id]["studio"].demo_server
        old_requests = len(api_server.request_log)

        result = self.request(self.endpoint + "/debug", {})["debug"]

        self.assertEqual(result["status"], "succeeded", result.get("error"))
        self.assertEqual(result["records_read"], 12)
        self.assertEqual({table["table"]: table["records_read"] for table in result["tables"]},
                         {"projects": 3, "tasks": 9})
        self.assertGreater(len(api_server.request_log), old_requests)
        self.assertTrue(result["log"])
        self.assertEqual(self.server.catalog.history, history)
        self.assertEqual(self.request("/api/sync-tables/" + self.table_id)["state"], before["state"])
        self.assertEqual({path: path.read_bytes() for path in self.directory.rglob("*.db")}, database_bytes)
        self.assertEqual(self.request(self.endpoint)["debug"], result)

    def test_publish_requires_current_success_and_draft_failure_keeps_old_publication(self):
        original = self.request(self.endpoint)
        self.request(self.endpoint + "/publish", {}, expected=400)
        self.assertEqual(self.request(self.endpoint + "/debug", {})["debug"]["status"], "succeeded")
        edited = self.request(self.endpoint, {"code": original["code"] + "\n"})
        self.assertIsNone(edited["debug"])
        self.request(self.endpoint + "/publish", {}, expected=400)
        self.assertEqual(edited["published"]["revision"], original["revision"])
        old_run = self.run_table()
        self.assertEqual(old_run["revision"], original["revision"])

        self.assertEqual(self.request(self.endpoint + "/debug", {})["debug"]["status"], "succeeded")
        published = self.request(self.endpoint + "/publish", {})
        self.assertEqual(published["published"]["revision"], edited["revision"])
        self.assertFalse(self.request("/api/sync-tables/" + self.table_id)["needs_resync"])
        new_run = self.run_table()
        self.assertEqual(new_run["revision"], edited["revision"])
        self.assertEqual(new_run["initial_state"], old_run["summary"]["state"])
        self.assertEqual(new_run["destination"], old_run["destination"])

        self.request(self.endpoint, {"configuration": {"api_token": "invalid-credential"}})
        failed = self.request(self.endpoint + "/debug", {})["debug"]
        self.assertEqual(failed["status"], "failed")
        self.assertIn("401", failed["error"])
        self.assertTrue(failed["log"])
        self.assertNotIn("invalid-credential", json.dumps(failed))
        self.request(self.endpoint + "/publish", {}, expected=400)
        still_published = self.run_table()
        self.assertEqual(still_published["revision"], new_run["revision"])
        self.assertEqual(self.request("/api/sync-tables/" + self.table_id + "/data")["count"], 9)

    def test_empty_result_can_publish_but_discovery_alone_cannot(self):
        source = self.request("/api/sources", {
            "name": "Empty API", "configuration": {}, "selected_tables": ["items"],
            "code": "from connector_demo.sdk import Source,Table\ndef read_items(ctx):\n    pass\n"
                    "source=Source(name='empty',tables=[Table(name='items',schema={'id':'STRING'},"
                    "primary_key=['id'],sync_type='full_refresh',read=read_items)])\n",
        })
        endpoint = "/api/sources/" + source["id"]
        self.request(endpoint + "/discover", {})
        self.request(endpoint + "/publish", {}, expected=400)
        self.request("/api/sync-tables", {"name": "blocked", "source_id": source["id"],
                                         "source_table": "items"}, expected=400)
        result = self.request(endpoint + "/debug", {})
        self.assertEqual(result["debug"]["status"], "succeeded")
        self.assertEqual(result["debug"]["tables"][0]["records"], [])
        self.assertEqual(result["debug"]["records_read"], 0)
        self.assertIsNone(result["published"])
        published = self.request(endpoint + "/publish", {})
        self.assertEqual(published["tables"][0]["table"], "items")

    def test_debug_parameter_preflight_does_not_read_or_create_resources(self):
        source = self.request("/api/sources", {
            "name": "Parameter preflight", "configuration": {"api_token": "saved-local-token", "other": 7},
            "code": "from connector_demo.sdk import Source,Table\n"
                    "def create_client(config):\n    raise AssertionError('resource must not execute')\n"
                    "def read_items(ctx):\n    raise AssertionError('reader must not execute')\n"
                    "source=Source(name='parameters',parameters={"
                    "'api_token':{'label':'认证 Token','type':'secret','required':True,'description':'Bearer Token','default':'hidden-code-secret'},"
                    "'page_size':{'type':'integer','default':2},"
                    "'enabled':{'type':'boolean','default':False}},"
                    "resources={'api':create_client},tables=[Table(name='items',schema={'id':'STRING'},"
                    "primary_key=['id'],sync_type='full_refresh',read=read_items)])\n",
        })
        endpoint = "/api/sources/" + source["id"]
        before = self.request(endpoint)
        history = copy.deepcopy(self.server.catalog.history)
        database_bytes = {path: path.read_bytes() for path in self.directory.rglob("*.db")}

        result = self.request(endpoint + "/debug-parameters", {})

        self.assertEqual(result["revision"], before["revision"])
        self.assertEqual(result["configuration"], {"api_token": "saved-local-token", "other": 7})
        self.assertEqual(result["parameters"]["api_token"], {
            "label": "认证 Token", "type": "secret", "required": True, "description": "Bearer Token",
        })
        self.assertEqual(result["parameters"]["page_size"]["default"], 2)
        self.assertIs(result["parameters"]["enabled"]["default"], False)
        self.assertNotIn("hidden-code-secret", json.dumps(result))
        self.assertEqual(self.request(endpoint), before)
        self.assertEqual(self.server.catalog.history, history)
        self.assertEqual({path: path.read_bytes() for path in self.directory.rglob("*.db")}, database_bytes)

    def test_debug_parameter_preflight_supports_missing_config_and_reports_import_errors(self):
        source = self.request("/api/sources", {
            "name": "Missing required parameter", "configuration": {},
            "code": "from connector_demo.sdk import Source\n"
                    "source=Source(name='incomplete',parameters={'api_token':{'type':'secret','required':True}},tables=[])\n",
        })
        endpoint = "/api/sources/" + source["id"]
        result = self.request(endpoint + "/debug-parameters", {})
        self.assertEqual(result["parameters"], {"api_token": {"type": "secret", "required": True}})
        self.assertEqual(result["configuration"], {})
        self.request(endpoint, {"code": "raise RuntimeError('parameter import failed')\n"})
        failed = self.request(endpoint + "/debug-parameters", {}, expected=400)
        self.assertIn("parameter import failed", failed["error"])
        self.assertFalse(self.request(endpoint)["busy"])


if __name__ == "__main__":
    unittest.main()
