import importlib.util
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from connector_demo.sdk import (Source, Table, HttpReader, RequestSpec, BearerTokenAuth,
                                ApiKeyAuth, RefreshingTokenAuth, Token, ProtocolError)
from connector_demo.runtime.source_runner import execute_source
from connector_demo.runtime.source_worker import load_connector
from connector_demo.runtime.executor import debug, run_sync, ExecutionError
from connector_demo.runtime.state_store import StateStore

ROOT = Path(__file__).resolve().parents[1]


class HttpReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="demo2-reader-")
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.data = self.directory / "data.json"
        self.data.write_bytes((ROOT / "mock_api/data.json").read_bytes())
        spec = importlib.util.spec_from_file_location("reader_test_api", ROOT / "mock_api/server.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.api = module.create_server(data_file=self.data)
        thread = threading.Thread(target=self.api.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)
        self.config = {"api_token": "demo-token", "_base_url": f"http://127.0.0.1:{self.api.server_address[1]}"}
        self.configuration = self.directory / "config.json"
        self.configuration.write_text(json.dumps(self.config))
        self.path = ROOT / "connectors/project_api/connector.py"
        self.source = load_connector(self.path)

    def execute(self, selected, *, state=None, source=None):
        events = []
        execute_source(source or self.source, self.config, selected, state or {}, events.append)
        return events

    def job(self, selected):
        return {"sync_id": "demo2-test", "root": str(ROOT), "connector": str(self.path),
                "configuration": str(self.configuration), "selected_tables": selected,
                "destination": {"type": "sqlite", "path": str(self.directory / "target.db"), "batch_size": 2},
                "state_path": str(self.directory / "state.db"), "timeout_seconds": 20,
                "log_dir": str(self.directory / "logs"), "python_executable": None,
                "initial_positions": {}, "output_modes": {}}

    def state(self):
        store = StateStore(self.directory / "state.db")
        try:
            return store.load("demo2-test")
        finally:
            store.close()

    def test_discovery_aggregates_tables_and_parent_without_http(self):
        definitions = self.source.schema()
        self.assertEqual([(t["table"], t["sync_type"]) for t in definitions],
                         [("projects", "full_refresh"), ("tasks", "incremental")])
        self.assertEqual(definitions[1]["parent_reader"], "projects_api")
        self.assertEqual(definitions[1]["incremental"]["cursor_field"], "updated_at")
        self.assertEqual(self.api.request_log, [])

    def test_select_parent_never_calls_child(self):
        events = self.execute(["projects"])
        self.assertEqual(len([e for e in events if e["type"] == "UPSERT"]), 3)
        self.assertTrue(all(r["path"] == "/projects" for r in self.api.request_log))
        self.assertFalse(any(e["type"] == "CHECKPOINT" for e in events))

    def test_child_only_reads_parent_but_emits_only_child(self):
        events = self.execute(["tasks"])
        rows = [e for e in events if e["type"] == "UPSERT"]
        self.assertEqual(len(rows), 9)
        self.assertEqual({e["table"] for e in rows}, {"tasks"})
        checkpoints = [e for e in events if e["type"] == "CHECKPOINT"]
        self.assertEqual(len(checkpoints), 1)
        self.assertEqual(set(next(iter(checkpoints[0]["state"]["_read_states"].values()))["tables"]), {"tasks"})

    def test_yield_interleaves_parent_pages_and_child_slices(self):
        self.execute(["tasks"])
        requests = self.api.request_log
        parent_positions = [i for i, r in enumerate(requests) if r["path"] == "/projects"]
        self.assertEqual(len(parent_positions), 2)
        self.assertEqual(requests[0]["query"]["page"], ["1"])
        self.assertTrue(any("/tasks" in r["path"] for r in requests[1:parent_positions[1]]))
        for project in ("p1", "p2", "p3"):
            pages = [int(r["query"]["page"][0]) for r in requests if r["path"] == f"/projects/{project}/tasks"]
            self.assertEqual(pages, [1, 2])

    def test_both_tables_share_resource_and_opt_in_parent_http_cache(self):
        calls = []
        self.source.resources["auth"] = lambda config: calls.append("create") or BearerTokenAuth(config["api_token"])
        events = self.execute(["projects", "tasks"])
        self.assertEqual(calls, ["create"])
        self.assertEqual(len([e for e in events if e["type"] == "UPSERT"]), 12)
        self.assertEqual(len([r for r in self.api.request_log if r["path"] == "/projects"]), 2)

    def test_start_cursor_is_immutable_within_each_project(self):
        first = self.execute(["tasks"])
        saved = [e["state"] for e in first if e["type"] == "CHECKPOINT"][-1]
        expected = next(iter(saved["_read_states"].values()))["tables"]["tasks"]["partitions"]
        self.api.request_log.clear()
        self.execute(["tasks"], state=saved)
        values = [r for r in self.api.request_log if "/tasks" in r["path"]]
        self.assertTrue(values)
        self.assertTrue(all(r["query"]["updated_since"] == [expected[r["path"].split("/")[2]]] for r in values))

    def test_late_and_new_project_tasks_do_not_inherit_global_maximum(self):
        job = self.job(["tasks"])
        run_sync(job)
        payload = json.loads(self.data.read_text())
        payload["projects"].append({"id": "p4", "name": "New", "updated_at": "2026-01-08T12:00:00Z"})
        for project, stamp in [("p1", "2026-01-07T10:30:00Z"), ("p4", "2026-01-03T08:00:00Z")]:
            payload["tasks"].append({"id": "late-" + project, "project_id": project, "title": "late",
                                     "status": "open", "updated_at": stamp})
        self.data.write_text(json.dumps(payload))
        self.api.request_log.clear()
        run_sync(job)
        since = {r["path"]: r["query"]["updated_since"][0] for r in self.api.request_log if "/tasks" in r["path"]}
        self.assertEqual(since["/projects/p1/tasks"], "2026-01-07T09:00:00Z")
        self.assertEqual(since["/projects/p4/tasks"], "2026-01-01T00:00:00Z")
        run_sync(job)
        with sqlite3.connect(self.directory / "target.db") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone(), (11,))
            self.assertEqual(db.execute("SELECT id FROM tasks WHERE id LIKE 'late-%' ORDER BY id").fetchall(),
                             [("late-p1",), ("late-p4",)])

    def test_failure_never_emits_partial_reader_checkpoint(self):
        self.api.fail_project, self.api.fail_page = "p2", 2
        events = []
        with self.assertRaisesRegex(RuntimeError, "request phase"):
            execute_source(self.source, self.config, ["tasks"], {}, events.append)
        self.assertTrue(any(e["type"] == "UPSERT" for e in events))
        self.assertFalse(any(e["type"] == "CHECKPOINT" for e in events))

    def test_dependency_only_reader_needs_no_table_or_output_port(self):
        parent_class = type(self.source.readers[0])
        child_class = type(self.source.readers[1])
        class ProjectIDs(parent_class):
            name = "ids_only"
            tables = ()
            def parse_response(self, ctx, response, stream_slice):
                for row in response.json()["data"]:
                    yield {"id": row["id"], "nested": {"name": row["name"]}}
        parent = ProjectIDs()
        source = Source(name="objects", resources=self.source.resources, readers=[parent, child_class(parent=parent)])
        self.assertEqual([t["table"] for t in source.schema()], ["tasks"])
        self.assertEqual(len([e for e in self.execute(["tasks"], source=source) if e["type"] == "UPSERT"]), 9)

    def test_multiple_incremental_outputs_have_independent_cursors(self):
        parent_class = type(self.source.readers[0])
        class Dual(parent_class):
            tables = [Table(name=name, schema={"id": "STRING", "updated_at": "STRING"}, primary_key=["id"],
                            sync_mode="incremental", cursor_field="updated_at") for name in ("a", "b")]
            def parse_response(self, ctx, response, stream_slice):
                for row in response.json()["data"]:
                    ctx.emit(table="a", record={"id": row["id"], "updated_at": "2026-01-01T00:00:00Z"})
                    ctx.emit(table="b", record={"id": row["id"], "updated_at": "2026-02-01T00:00:00Z"})
        source = Source(name="dual", readers=[Dual()], resources=self.source.resources)
        events = self.execute(["a", "b"], source=source)
        saved = [e["state"] for e in events if e["type"] == "CHECKPOINT"][-1]
        tables = next(iter(saved["_read_states"].values()))["tables"]
        self.assertEqual(tables["a"]["cursor"], "2026-01-01T00:00:00Z")
        self.assertEqual(tables["b"]["cursor"], "2026-02-01T00:00:00Z")

    def test_cycle_and_unregistered_parent_fail_before_network(self):
        parent, child = self.source.readers
        with self.assertRaisesRegex(ProtocolError, "Register every parent"):
            Source(name="bad", readers=[child])
        parent.parent = child
        with self.assertRaisesRegex(ProtocolError, "cycle"):
            Source(name="bad", readers=[parent, child])
        self.assertEqual(self.api.request_log, [])

    def test_repeated_page_token_fails(self):
        parent = self.source.readers[0]
        parent.next_page_token = lambda *args: {"page": 1}
        with self.assertRaisesRegex(RuntimeError, "Repeated next_page_token"):
            self.execute(["projects"])

    def test_shared_refreshing_auth_and_one_401_recovery(self):
        calls = []
        class Auth(RefreshingTokenAuth):
            def fetch_token(self, ctx):
                calls.append("fetch")
                return Token("expired" if len(calls) == 1 else "demo-token", 3600)
        self.source.resources["auth"] = lambda config: Auth()
        self.execute(["projects", "tasks"])
        self.assertEqual(len(calls), 2)

    def test_json_and_query_auth_injection(self):
        request = RequestSpec(method="POST", url="https://example.com", json={"page": 1})
        changed = ApiKeyAuth("token", "test-key", location="json").apply(request, None)
        self.assertEqual(changed.json, {"page": 1, "token": "test-key"})
        self.assertEqual(request.json, {"page": 1})
        changed = ApiKeyAuth("key", "test-key", location="query").apply(request, None)
        self.assertEqual(changed.params, {"key": "test-key"})

    def test_real_worker_writes_sqlite_and_incremental_upserts(self):
        job = self.job(["projects", "tasks"])
        first = run_sync(job)
        self.assertEqual(first["records_committed"], 12)
        payload = json.loads(self.data.read_text())
        payload["tasks"].append({"id": "new", "project_id": "p1", "title": "新增任务", "status": "open", "updated_at": "2099-01-01T00:00:00Z"})
        self.data.write_text(json.dumps(payload))
        second = run_sync(job)
        with sqlite3.connect(job["destination"]["path"]) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 10)
        self.assertTrue(second["state"])

    def test_custom_start_reaches_real_api_and_saved_checkpoint_wins_on_resume(self):
        job = self.job(["tasks"])
        start = "2026-01-06T00:00:00Z"
        job["initial_positions"] = {"tasks": start}
        first = run_sync(job)
        self.assertEqual(first["records_committed"], 6)
        requests = [item for item in self.api.request_log if "/tasks" in item["path"]]
        self.assertTrue(requests)
        self.assertTrue(all(item["query"]["updated_since"] == [start] for item in requests))
        saved = next(iter(first["state"]["_read_states"].values()))["tables"]["tasks"]["partitions"]
        payload = json.loads(self.data.read_text())
        payload["tasks"].append({"id": "later", "project_id": "p1", "title": "After checkpoint",
                                 "status": "open", "updated_at": "2026-01-08T00:00:00Z"})
        self.data.write_text(json.dumps(payload))
        self.api.request_log.clear()
        # A new configured start must never replace an already confirmed cursor.
        job["initial_positions"] = {"tasks": "2099-01-01T00:00:00Z"}
        second = run_sync(job)
        requests = [item for item in self.api.request_log if "/tasks" in item["path"]]
        self.assertTrue(requests)
        self.assertTrue(all(item["query"]["updated_since"] == [saved[item["path"].split("/")[2]]] for item in requests))
        self.assertEqual(second["records_committed"], 4)
        with sqlite3.connect(job["destination"]["path"]) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 7)
            self.assertEqual(db.execute("SELECT id FROM tasks WHERE id = 'later'").fetchone(), ("later",))

    def test_real_worker_failure_preserves_snapshot_and_checkpoint(self):
        job = self.job(["projects", "tasks"])
        run_sync(job)
        before = self.state()
        # Reset the job state to test a full traversal failure without changing its old target.
        store = StateStore(job["state_path"])
        store.reset(job["sync_id"])
        store.close()
        self.api.fail_project, self.api.fail_page = "p2", 2
        with self.assertRaises(ExecutionError):
            run_sync(job)
        self.assertEqual(self.state(), {})
        with sqlite3.connect(job["destination"]["path"]) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 3)
        self.assertTrue(before)

    def test_debug_runs_real_http_without_destination_or_checkpoint(self):
        result = debug(self.path, self.configuration)
        self.assertEqual(result["records_read"], 12)
        self.assertTrue(self.api.request_log)
        self.assertFalse((self.directory / "target.db").exists())
        self.assertFalse((self.directory / "state.db").exists())

    def test_post_reader_emits_atomic_master_detail_packages(self):
        source = load_connector(ROOT / "examples/orders_connector.py")
        events = self.execute(["orders", "order_items"], source=source)
        packages = [e for e in events if e["type"] == "RECORD_SET"]
        self.assertEqual(len(packages), 3)
        self.assertTrue(all(set(e["children"]) == {"order_items"} for e in packages))
        self.assertTrue(all(r.get("method") == "POST" for r in self.api.request_log))


if __name__ == "__main__":
    unittest.main()
