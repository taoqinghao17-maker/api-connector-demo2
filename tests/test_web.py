import json
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from connector_demo.web.server import create_server
from connector_demo.runtime.state_store import StateStore


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def read_state(state):
    return next(iter(state.get("_read_states", {}).values()), {})


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="connector-web-test-")
        self.addCleanup(self.temporary.cleanup)
        self.server = create_server(
            project_root=PROJECT_ROOT,
            workspace=Path(self.temporary.name),
            port=0,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.stopped = False
        self.addCleanup(self.stop_server)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop_server(self):
        if self.stopped:
            return
        self.stopped = True
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, path, payload=None, headers=None, expected_status=200):
        request_headers = {}
        if payload is not None:
            request_headers = {
                "Content-Type": "application/json",
                "X-Connector-Demo": "local-ui",
            }
        request_headers.update(headers or {})
        request = Request(
            self.base_url + path,
            data=None if payload is None else json.dumps(payload).encode("utf-8"),
            headers=request_headers,
        )
        try:
            with urlopen(request, timeout=10) as response:
                self.assertEqual(response.status, expected_status)
                content_type = response.headers.get("Content-Type", "")
                content = response.read().decode("utf-8")
                return json.loads(content) if "application/json" in content_type else content
        except HTTPError as error:
            try:
                content = error.read().decode("utf-8")
                self.assertEqual(error.code, expected_status, content)
                return json.loads(content)
            finally:
                error.close()

    def wait_for_run(self, run_id, prefix="/api/runs"):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            result = self.request(f"{prefix}/{run_id}")
            if result["status"] != "running":
                return result
            time.sleep(0.03)
        self.fail(f"Web run {run_id} did not finish")

    def start_and_wait(self):
        started = self.request("/api/runs", {})
        self.assertEqual(started["status"], "running")
        return self.wait_for_run(started["id"])

    def workspace_payload(self, bootstrap):
        return {
            "code": bootstrap["code"],
            "configuration": bootstrap["configuration"],
            "selected_tables": bootstrap["selected_tables"],
            "batch_size": bootstrap["batch_size"],
        }

    def run_sync_table(self, table_id):
        started = self.request(f"/api/sync-tables/{table_id}/run", {})
        self.assertEqual(started["table_id"], table_id)
        self.assertEqual(started["status"], "running")
        return self.wait_for_run(started["id"], "/api/catalog/runs")

    def debug_and_publish(self, source_url):
        debugged = self.request(source_url + "/debug", {})
        self.assertEqual(debugged["debug"]["status"], "succeeded", debugged["debug"].get("error"))
        self.assertEqual(debugged["debug"]["revision"], debugged["revision"])
        published = self.request(source_url + "/publish", {})
        self.assertEqual(published["published"]["revision"], debugged["revision"])
        return published

    def test_sync_parameter_endpoint_uses_publication_and_does_not_return_debug_values(self):
        source = self.request("/api/catalog")["sources"][0]
        source_url = f"/api/sources/{source['id']}"
        metadata = self.request(source_url + "/sync-parameters")
        self.assertEqual(set(metadata), {"revision", "parameters"})
        self.assertEqual(metadata["revision"], source["published"]["revision"])
        self.assertEqual(metadata["parameters"]["api_token"]["type"], "secret")
        self.assertNotIn("demo-token", json.dumps(metadata))
        self.assertNotIn("configuration", metadata)
        unpublished = self.request("/api/sources", {"name": "Unpublished parameter fixture"})
        self.request(f"/api/sources/{unpublished['id']}/sync-parameters", expected_status=400)

    def test_user_authored_connector_fetches_paginated_api_and_writes_its_own_sqlite_schema(self):
        existing = self.request("/api/catalog")["sources"][0]
        api_server = self.server.catalog.sources[existing["id"]]["studio"].demo_server
        code = '''import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from connector_demo.sdk import Connector, Operations as op


def schema(configuration):
    return [{
        "table": "api_projects",
        "primary_key": ["project_id"],
        "columns": {"project_id": "STRING", "title": "STRING", "updated_at": "STRING"},
    }]


def update(configuration, state):
    if not op.is_selected("api_projects"):
        return
    page = 1
    latest = state.get("updated_at")
    while True:
        parameters = {"page": page, "per_page": 1}
        if state.get("updated_at"):
            parameters["updated_since"] = state["updated_at"]
        request = Request(
            configuration["api_url"] + "/projects?" + urlencode(parameters),
            headers={"Authorization": "Bearer " + configuration["api_token"]},
        )
        with urlopen(request, timeout=5) as response:
            payload = json.load(response)
        for project in payload["data"]:
            op.upsert(table="api_projects", data={
                "project_id": project["id"],
                "title": project["name"].upper(),
                "updated_at": project["updated_at"],
            })
            latest = max(latest or project["updated_at"], project["updated_at"])
        if payload["next_page"] is None:
            break
        page = payload["next_page"]
    op.checkpoint(state={"updated_at": latest})
    print("custom api_projects connector completed")


connector = Connector(schema=schema, update=update)
'''
        source = self.request("/api/sources", {
            "name": "自行编写的项目连接器",
            "code": code,
            "configuration": {"api_url": existing["demo"]["base_url"], "api_token": "demo-token"},
            "selected_tables": ["api_projects"],
        })
        self.assertEqual(source["code"], code)
        source_url = f"/api/sources/{source['id']}"
        discovered = self.request(source_url + "/discover", {})["tables"]
        self.assertEqual([item["table"] for item in discovered], ["api_projects"])
        self.assertEqual(api_server.request_log, [])
        self.request("/api/sync-tables", {
            "name": "尚未发布", "source_id": source["id"], "source_table": "api_projects",
        }, expected_status=400)
        self.debug_and_publish(source_url)
        self.assertEqual(len(api_server.request_log), 3)
        api_server.request_log.clear()
        table = self.request("/api/sync-tables", {
            "name": "自定义项目同步表", "source_id": source["id"], "source_table": "api_projects",
        })
        first = self.run_sync_table(table["id"])
        self.assertEqual(first["status"], "succeeded", first.get("error"))
        self.assertEqual(first["summary"]["records_committed"], 3)
        self.assertIn("custom api_projects connector completed", first["logs"])
        self.assertEqual(
            [(request["path"], request["query"]["page"]) for request in api_server.request_log],
            [("/projects", ["1"]), ("/projects", ["2"]), ("/projects", ["3"])],
        )
        expected = [
            ("p1", "CUSTOMER PORTAL", "2026-01-02T09:00:00Z"),
            ("p2", "DATA PLATFORM", "2026-01-03T09:00:00Z"),
            ("p3", "OPERATIONS DASHBOARD", "2026-01-04T09:00:00Z"),
        ]
        with sqlite3.connect(table["destination"]) as connection:
            stored = connection.execute(
                "SELECT project_id, title, updated_at FROM api_projects ORDER BY project_id"
            ).fetchall()
            self.assertEqual(stored, expected)
        saved_state = {"updated_at": "2026-01-04T09:00:00Z"}
        with sqlite3.connect(first["state_path"]) as connection:
            serialized = connection.execute(
                "SELECT state_json FROM sync_states WHERE sync_id = ?", (first["sync_id"],)
            ).fetchone()[0]
            self.assertEqual(json.loads(serialized), saved_state)
        preview = self.request(f"/api/sync-tables/{table['id']}/data")
        self.assertEqual(preview["count"], 3)
        self.assertEqual(sorted(tuple(row[column] for column in preview["columns"]) for row in preview["rows"]), expected)
        second = self.run_sync_table(table["id"])
        self.assertEqual(second["status"], "succeeded", second.get("error"))
        self.assertEqual(second["initial_state"], saved_state)
        self.assertEqual(second["summary"]["records_committed"], 1)
        self.assertEqual(api_server.request_log[-1]["query"]["updated_since"], [saved_state["updated_at"]])
        self.assertEqual(self.request(f"/api/sync-tables/{table['id']}/data")["count"], 3)

    def test_catalog_http_source_table_and_incremental_run_lifecycle(self):
        source = self.request("/api/sources", {"name": "新项目 API", "description": "独立数据源", "template": "example"})
        source_id = source["id"]
        source_url = f"/api/sources/{source_id}"
        self.assertEqual(source["tables"], [])
        self.assertIn(source_id, {item["id"] for item in self.request("/api/sources")["sources"]})
        self.assertEqual(self.request(source_url)["name"], "新项目 API")
        self.request("/api/sync-tables", {
            "name": "还未解析", "source_id": source_id, "source_table": "tasks",
        }, expected_status=400)
        schemas = self.request(source_url + "/discover", {})["tables"]
        self.assertEqual({item["table"] for item in schemas}, {"projects", "tasks"})
        self.request("/api/sync-tables", {
            "name": "尚未发布", "source_id": source_id, "source_table": "tasks",
        }, expected_status=400)
        self.debug_and_publish(source_url)

        table = self.request("/api/sync-tables", {
            "name": "任务同步表", "source_id": source_id, "source_table": "tasks",
        })
        table_url = f"/api/sync-tables/{table['id']}"
        self.assertEqual(table["schema"]["table"], "tasks")
        self.assertEqual(self.request(table_url + "/data")["count"], 0)
        first = self.run_sync_table(table["id"])
        self.assertEqual(first["status"], "succeeded", first.get("error"))
        self.assertEqual(first["source_id"], source_id)
        self.assertEqual(first["summary"]["records_committed"], 9)
        self.assertEqual(len(first["checkpoints"]), 1)
        data = self.request(table_url + "/data")
        self.assertEqual(data["count"], 9)
        old_title = next(row["title"] for row in data["rows"] if row["id"] == "t1")
        self.assertEqual(self.request(source_url + "/mutate", {})["mutation"], 1)
        second = self.run_sync_table(table["id"])
        self.assertEqual(second["status"], "succeeded", second.get("error"))
        changed = self.request(table_url + "/data")
        self.assertEqual(changed["count"], 10)
        self.assertNotEqual(next(row["title"] for row in changed["rows"] if row["id"] == "t1"), old_title)
        self.assertEqual(len(self.request(table_url + "/runs")["runs"]), 2)
        unrelated = self.request("/api/catalog")["sync_tables"][0]
        self.assertEqual(self.request(f"/api/sync-tables/{unrelated['id']}/runs")["runs"], [])
        self.request("/api/runs/" + first["id"], expected_status=404)
        self.assertEqual(self.request(table_url, {"name": "已改名任务表"})["name"], "已改名任务表")
        source_before = self.request(source_url)
        self.request(source_url, {"name": "已改名 API"})
        self.assertEqual(self.request(source_url)["revision"], source_before["revision"])
        self.assertEqual(self.request(table_url)["source_name"], "已改名 API")
        previous = self.request(table_url)
        saved = self.request(source_url, {"code": source_before["code"] + "\n"})
        self.assertNotEqual(saved["revision"], source_before["revision"])
        self.assertEqual(saved["published"], source_before["published"])
        self.assertEqual(saved["tables"], source_before["tables"])
        draft = self.request(table_url)
        self.assertFalse(draft["needs_resync"])
        self.assertEqual(draft["state"], previous["state"])
        self.assertEqual(draft["count"], previous["count"])
        self.assertEqual(draft["destination"], previous["destination"])
        self.request(source_url + "/publish", {}, expected_status=400)
        self.debug_and_publish(source_url)
        fresh = self.request(table_url)
        self.assertFalse(fresh["needs_resync"])
        self.assertEqual(fresh["state"], previous["state"])
        self.assertEqual(fresh["count"], 10)
        rebuilt = self.run_sync_table(table["id"])
        self.assertEqual(rebuilt["initial_state"], previous["state"])
        self.assertEqual(rebuilt["destination"], previous["destination"])
        self.assertFalse(self.request(table_url)["needs_resync"])
        historical = self.request("/api/catalog/runs/" + first["id"])
        self.assertEqual(historical["runtime_run_id"], first["runtime_run_id"])
        self.assertEqual(historical["checkpoints"], first["checkpoints"])
        self.request(source_url + "/delete", {}, expected_status=409)
        self.request(table_url + "/delete", {})
        self.request(table_url, expected_status=404)
        self.assertEqual(self.request("/api/catalog/runs/" + first["id"])["status"], "succeeded")
        self.request(source_url + "/delete", {})
        self.request(source_url, expected_status=404)

    def test_new_sdk_example_is_read_only_until_user_saves_it(self):
        source = self.request("/api/catalog")["sources"][0]
        source_url = f"/api/sources/{source['id']}"
        before = self.request(source_url)
        example = self.request("/api/connector-example")
        self.assertIn("source = Source(", example["code"])
        self.assertIn("TasksReader(parent=projects_reader)", example["code"])
        self.assertEqual(example["configuration"], {"api_token": "demo-token"})
        unchanged = self.request(source_url)
        self.assertEqual(unchanged["code"], before["code"])
        self.assertEqual(unchanged["revision"], before["revision"])
        saved = self.request(source_url, {
            "code": example["code"] + "\n",
            "configuration": example["configuration"],
        })
        self.assertNotEqual(saved["revision"], before["revision"])
        self.assertEqual(saved["tables"], before["tables"])
        self.assertEqual(saved["published"], before["published"])
        self.assertIsNone(saved["debug"])
        self.assertEqual(saved["code"], example["code"] + "\n")

    def test_copied_sdk_guide_uses_token_only_and_publishes_full_snapshots(self):
        guide = self.request("/sources-ui.js")
        code = re.search(r"const SDK_GUIDE_CODE = `([\s\S]*?)`;", guide).group(1)
        source = self.request("/api/sources", {
            "name": "指南中的全量项目连接器",
            "code": code,
            "configuration": {"api_token": "demo-token"},
            "selected_tables": ["projects"],
        })
        self.assertEqual(source["configuration"], {"api_token": "demo-token"})
        source_url = f"/api/sources/{source['id']}"
        tables = self.request(source_url + "/discover", {})["tables"]
        self.assertEqual(tables[0]["sync_type"], "full_refresh")
        self.debug_and_publish(source_url)
        table = self.request("/api/sync-tables", {
            "name": "指南项目快照", "source_id": source["id"], "source_table": "projects",
        })
        first = self.run_sync_table(table["id"])
        self.assertEqual(first["status"], "succeeded", first.get("error"))
        data_url = f"/api/sync-tables/{table['id']}/data"
        self.assertEqual(self.request(data_url)["count"], 3)
        studio = self.server.catalog.sources[source["id"]]["studio"]
        data = json.loads(studio.data_path.read_text(encoding="utf-8"))
        data["projects"] = data["projects"][:1]
        studio.data_path.write_text(json.dumps(data), encoding="utf-8")
        second = self.run_sync_table(table["id"])
        self.assertEqual(second["status"], "succeeded", second.get("error"))
        self.assertEqual(self.request(data_url)["count"], 1)
        self.assertEqual(self.request(f"/api/sync-tables/{table['id']}")["state"], {})

    def test_catalog_http_rejects_invalid_resources_and_unsupported_routes(self):
        catalog = self.request("/api/catalog")
        source = catalog["sources"][0]
        table = catalog["sync_tables"][0]
        for route in (
            f"/api/sources/{source['id']}/extra", f"/api/sources/{source['id']}/discover",
            "/api/sources/missing", "/api/sources/missing/extra", "/api/sync-tables/missing",
            f"/api/sync-tables/{table['id']}/extra", "/api/catalog/runs/missing",
            "/api/runs/missing/extra",
        ):
            with self.subTest(route=route):
                self.request(route, expected_status=404)
        self.request("/api/sources", {"name": " "}, expected_status=400)
        self.request("/api/sources", {"name": "坏代码", "code": "def invalid(:"}, expected_status=400)
        self.request(f"/api/sources/{source['id']}", {"configuration": []}, expected_status=400)
        for payload in (
            {"name": "缺源"}, {"name": "无效源", "source_id": {}},
            {"name": "缺表", "source_id": source["id"]},
            {"name": "越界表", "source_id": source["id"], "source_table": "not_declared"},
            {"name": "无效表", "source_id": source["id"], "source_table": []},
        ):
            with self.subTest(payload=payload):
                self.request("/api/sync-tables", payload, expected_status=400)
        self.request("/api/sources/missing/discover", {}, expected_status=404)
        self.request("/api/sources/missing/debug", {}, expected_status=404)
        self.request("/api/sources/missing/publish", {}, expected_status=404)
        self.request("/api/sync-tables/missing/run", {}, expected_status=404)
        self.request(f"/api/sources/{source['id']}/failure", {"enabled": "yes"}, expected_status=400)
        self.request("/api/catalog", headers={"Origin": "https://outside.example"}, expected_status=403)
        self.assertEqual(len(self.request("/api/catalog")["sources"]), 1)

    def test_catalog_discovery_errors_and_historical_logs_redact_source_credentials(self):
        secret = "catalog-test-secret-credential"
        fail_marker = Path(self.temporary.name) / "fail-after-publish.txt"
        code = (
            "from pathlib import Path\n"
            "from connector_demo.sdk import Connector\n"
            "def schema(configuration):\n"
            "    if configuration.get('fail_discovery'):\n"
            "        raise RuntimeError(configuration['api_token'])\n"
            "    return [{'table':'tasks','primary_key':['id'],'columns':{'id':'STRING'}}]\n"
            "def update(configuration, state):\n"
            f"    if Path({str(fail_marker)!r}).exists():\n"
            "        print(configuration['api_token'])\n"
            "        raise RuntimeError(configuration['api_token'])\n"
            "connector = Connector(schema=schema, update=update)\n"
        )
        source = self.request("/api/sources", {
            "name": "错误脱敏 API", "code": code, "selected_tables": ["tasks"],
            "configuration": {"api_token": secret, "fail_discovery": True},
        })
        source_url = f"/api/sources/{source['id']}"
        failure = self.request(source_url + "/discover", {}, expected_status=500)
        self.assertNotIn(secret, failure["error"])
        self.assertIn("[REDACTED]", failure["error"])
        self.request(source_url, {"configuration": {"api_token": secret}})
        self.debug_and_publish(source_url)
        table = self.request("/api/sync-tables", {
            "name": "错误任务", "source_id": source["id"], "source_table": "tasks",
        })
        fail_marker.write_text("fail", encoding="utf-8")
        failed = self.run_sync_table(table["id"])
        self.assertEqual(failed["status"], "failed")
        self.assertNotIn(secret, json.dumps(failed))
        self.assertIn("[REDACTED]", failed["logs"])
        self.request(source_url, {"configuration": {"api_token": "a-new-credential"}})
        self.request(f"/api/sync-tables/{table['id']}/delete", {})
        self.request(source_url + "/delete", {})
        history = self.request("/api/catalog/runs/" + failed["id"])
        self.assertNotIn(secret, json.dumps(history))
        self.assertIn("[REDACTED]", history["logs"])

    def test_catalog_failed_run_retains_its_own_state_after_recovery(self):
        catalog = self.request("/api/catalog")
        source = catalog["sources"][0]
        table = catalog["sync_tables"][0]
        source_url = f"/api/sources/{source['id']}"
        self.request(source_url + "/failure", {"enabled": True})
        failed = self.run_sync_table(table["id"])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(read_state(failed["summary"]["state"]), {})
        self.request(source_url + "/failure", {"enabled": False})
        recovered = self.run_sync_table(table["id"])
        self.assertEqual(recovered["status"], "succeeded", recovered.get("error"))
        self.assertIn("cursor", read_state(recovered["summary"]["state"])["tables"]["tasks"])
        historical = self.request("/api/catalog/runs/" + failed["id"])
        self.assertEqual(historical["summary"], failed["summary"])
        self.assertEqual(historical["checkpoints"], failed["checkpoints"])

    def test_catalog_running_guards_and_server_close_cancel_workers(self):
        slow_marker = Path(self.temporary.name) / "slow-after-publish.txt"
        source = self.request("/api/sources", {
            "name": "慢速 API", "selected_tables": ["tasks"],
            "code": (
                "import time\nfrom pathlib import Path\nfrom connector_demo.sdk import Connector\n"
                "def schema(configuration):\n"
                "    return [{'table':'tasks','primary_key':['id'],'columns':{'id':'STRING'}}]\n"
                "def update(configuration, state):\n"
                f"    if Path({str(slow_marker)!r}).exists():\n"
                "        time.sleep(30)\n"
                "connector = Connector(schema=schema, update=update)\n"
            ),
        })
        source_url = f"/api/sources/{source['id']}"
        self.debug_and_publish(source_url)
        table = self.request("/api/sync-tables", {
            "name": "慢速任务", "source_id": source["id"], "source_table": "tasks",
        })
        table_url = f"/api/sync-tables/{table['id']}"
        slow_marker.write_text("slow", encoding="utf-8")
        started = self.request(table_url + "/run", {})
        for route, payload in (
            (table_url + "/run", {}), (table_url + "/delete", {}),
            (table_url, {"name": "运行中改名"}), (source_url, {"name": "运行中修改"}),
            (source_url + "/discover", {}), (source_url + "/delete", {}),
            (source_url + "/debug", {}), (source_url + "/publish", {}),
            (source_url + "/dependencies", {"uploads": [], "remove": []}),
            (source_url + "/mutate", {}), (source_url + "/failure", {"enabled": True}),
        ):
            with self.subTest(route=route):
                self.request(route, payload, expected_status=409)
        self.assertEqual(self.request(table_url)["active_run"], started["id"])
        self.assertEqual(self.request(source_url)["active_run"], started["id"])
        workers = list(self.server.catalog.run_threads.values())
        self.assertIsNone(self.server.catalog.sources[source["id"]]["studio"].demo_thread)
        demo_threads = [item["studio"].demo_thread for item in self.server.catalog.sources.values()
                        if item["studio"].demo_thread is not None]
        self.stop_server()
        self.assertTrue(all(not thread.is_alive() for thread in workers + demo_threads))
        self.assertFalse(self.server.app.demo_thread.is_alive())
        self.assertFalse(self.server.catalog.active_tables)
        self.assertFalse(self.server.catalog.run_threads)
        from connector_demo.runtime.executor import sync_lock
        # A persistent lock file is safe; a stopped task must release its OS lock.
        with sync_lock(started["state_path"], started["sync_id"]):
            self.assertIsNone(self.server.catalog.table_detail(table["id"])["active_run"])
        run = self.server.catalog.run_detail(started["id"])
        self.assertEqual(run["status"], "failed")
        self.assertIn("cancelled", run["error"])

    def test_polling_runs_tolerates_database_creation_before_runtime_tables_exist(self):
        catalog = self.request("/api/catalog")
        table_id = catalog["sync_tables"][0]["id"]
        self.request("/api/discover", {})
        for run_url, detail_prefix, state_url in (
            ("/api/runs", "/api/runs", "/api/state"),
            (f"/api/sync-tables/{table_id}/run", "/api/catalog/runs", f"/api/sync-tables/{table_id}"),
        ):
            with self.subTest(run_url=run_url):
                created = threading.Event()
                resume = threading.Event()

                def delayed_state_store(path):
                    path = Path(path)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    sqlite3.connect(path).close()
                    created.set()
                    if not resume.wait(timeout=5):
                        raise TimeoutError("Test did not release runtime initialization")
                    return StateStore(path)

                with patch("connector_demo.runtime.executor.StateStore", side_effect=delayed_state_store):
                    started = self.request(run_url, {})
                    try:
                        self.assertTrue(created.wait(timeout=5))
                        initializing = self.request(detail_prefix + "/" + started["id"])
                        self.assertEqual(initializing["status"], "running")
                        self.assertIsNone(initializing["runtime_run_id"])
                        self.assertEqual(initializing["checkpoints"], [])
                        self.assertEqual(self.request(state_url)["state"], {})
                    finally:
                        resume.set()
                    completed = self.wait_for_run(started["id"], detail_prefix)
                    self.assertEqual(completed["status"], "succeeded", completed.get("error"))
                    self.assertTrue(completed["runtime_run_id"])

    def test_browser_api_runs_real_sync_and_incremental_changes(self):
        document = self.request("/")
        self.assertIn("<html", document.lower())
        bootstrap = self.request("/api/bootstrap")
        self.assertIn("class ProjectsReader(HttpReader)", bootstrap["code"])
        self.assertEqual(bootstrap["configuration"], {"api_token": "demo-token"})
        tables = self.request("/api/discover", {})["tables"]
        self.assertEqual({table["table"] for table in tables}, {"projects", "tasks"})

        first = self.start_and_wait()

        self.assertEqual(first["status"], "succeeded", first.get("error"))
        self.assertEqual(first["summary"]["records_committed"], 12)
        self.assertEqual(len(first["checkpoints"]), 1)
        projects = self.request("/api/data?table=projects")
        tasks = self.request("/api/data?table=tasks")
        self.assertEqual(projects["count"], 3)
        self.assertEqual(tasks["count"], 9)
        old_title = next(row["title"] for row in tasks["rows"] if row["id"] == "t1")
        state = self.request("/api/state")["state"]
        self.assertIn("cursor", read_state(state)["tables"]["tasks"])

        mutation = self.request("/api/demo/mutate", {})
        self.assertEqual(mutation["mutation"], 1)
        second = self.start_and_wait()

        self.assertEqual(second["status"], "succeeded", second.get("error"))
        updated = self.request("/api/data?table=tasks")
        self.assertEqual(updated["count"], 10)
        new_title = next(row["title"] for row in updated["rows"] if row["id"] == "t1")
        self.assertNotEqual(new_title, old_title)
        runs = self.request("/api/runs")["runs"]
        self.assertEqual(len(runs), 2)
        self.assertTrue(all(run["status"] == "succeeded" for run in runs))

    def test_invalid_source_and_cross_origin_requests_are_rejected(self):
        bootstrap = self.request("/api/bootstrap")
        invalid = self.workspace_payload(bootstrap)
        invalid["code"] = "def broken(:\n"
        failure = self.request("/api/workspace", invalid, expected_status=400)
        self.assertIn("error", failure)
        self.assertEqual(self.request("/api/bootstrap")["code"], bootstrap["code"])
        marker = Path(self.temporary.name) / "import-marker.txt"
        unexecuted = self.workspace_payload(bootstrap)
        unexecuted["code"] = (
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('executed', encoding='utf-8')\n"
            + bootstrap["code"]
        )
        self.request("/api/workspace", unexecuted)
        self.assertFalse(marker.exists())
        missing_header = Request(
            self.base_url + "/api/runs",
            data=b"{}",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(HTTPError) as raised:
            urlopen(missing_header, timeout=5)
        self.assertEqual(raised.exception.code, 403)
        raised.exception.close()
        self.request(
            "/api/runs", {}, headers={"Origin": "http://evil.example"}, expected_status=403
        )
        self.request(
            "/api/bootstrap", headers={"Host": "evil.example"}, expected_status=403
        )
        self.request("/../README.md", expected_status=404)

    def test_injected_failure_preserves_confirmed_progress_and_recovers(self):
        self.request("/api/discover", {})
        self.assertTrue(self.request("/api/demo/failure", {"enabled": True})["failure"])

        failed = self.start_and_wait()

        self.assertEqual(failed["status"], "failed")
        self.assertTrue(failed["error"])
        state = self.request("/api/state")["state"]
        self.assertEqual(state, {})
        self.assertGreaterEqual(self.request("/api/data?table=tasks")["count"], 4)
        self.assertEqual(self.request("/api/data?table=projects")["count"], 0)
        self.assertFalse(self.request("/api/demo/failure", {"enabled": False})["failure"])

        recovered = self.start_and_wait()

        self.assertEqual(recovered["status"], "succeeded", recovered.get("error"))
        self.assertEqual(self.request("/api/data?table=tasks")["count"], 9)
        state = self.request("/api/state")["state"]
        self.assertIn("cursor", read_state(state)["tables"]["tasks"])

    def test_active_run_rejects_duplicate_execution_and_workspace_changes(self):
        bootstrap = self.request("/api/bootstrap")
        payload = self.workspace_payload(bootstrap)
        payload["code"] = (
            "import time\n"
            "from connector_demo.sdk import Connector\n"
            "def schema(configuration):\n"
            "    return [{'table': 'tasks', 'primary_key': ['id'], "
            "'columns': {'id': 'STRING'}}]\n"
            "def update(configuration, state):\n"
            "    time.sleep(30)\n"
            "connector = Connector(schema=schema, update=update)\n"
        )
        payload["selected_tables"] = ["tasks"]
        saved = self.request("/api/workspace", payload)
        self.assertEqual(saved["code"], payload["code"])
        self.request("/api/discover", {})
        started = self.request("/api/runs", {})
        self.assertEqual(started["status"], "running")

        self.request("/api/runs", {}, expected_status=409)
        self.request("/api/workspace", payload, expected_status=409)
        self.request("/api/demo/mutate", {}, expected_status=409)
        self.request("/api/demo/failure", {"enabled": True}, expected_status=409)
        self.assertEqual(self.request("/api/bootstrap")["active_run"], started["id"])


if __name__ == "__main__":
    unittest.main()
