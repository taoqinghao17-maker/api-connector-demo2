import json
import shutil
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from connector_demo.runtime.executor import ExecutionError, discover, load_job, run_sync
from connector_demo.runtime.state_store import StateStore
from mock_api.server import create_server


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def reader_state(state):
    return next(iter(state.get("_read_states", {}).values()), {})


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="connector-e2e-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.data_path = self.directory / "data.json"
        shutil.copyfile(PROJECT_ROOT / "mock_api" / "data.json", self.data_path)
        self.server = create_server(port=0, data_file=self.data_path)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        self.configuration_path = self.directory / "configuration.json"
        self.configuration = {
            "base_url": f"http://127.0.0.1:{self.server.server_address[1]}",
            "api_token": "demo-token",
            "page_size": 2,
            "start_date": "2026-01-01T00:00:00Z",
        }
        self._write_configuration()
        self.job_path = self.directory / "sync.json"
        self.job_definition = {
            "project_root": ".",
            "sync_id": "end_to_end",
            "connector": str(PROJECT_ROOT / "connectors" / "project_api" / "connector.py"),
            "configuration": str(self.configuration_path),
            "selected_tables": ["projects", "tasks"],
            "destination": {
                "type": "sqlite",
                "path": str(self.directory / "target.db"),
                "batch_size": 2,
            },
            "runtime": {
                "state_path": str(self.directory / "runtime.db"),
                "log_dir": str(self.directory / "logs"),
                "timeout_seconds": 15,
            },
        }

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def _write_configuration(self):
        self.configuration_path.write_text(json.dumps(self.configuration), encoding="utf-8")

    def _job(self):
        self.job_path.write_text(json.dumps(self.job_definition), encoding="utf-8")
        return load_job(self.job_path)

    def _query(self, query):
        with sqlite3.connect(self.job_definition["destination"]["path"]) as connection:
            return connection.execute(query).fetchall()

    def _state(self):
        store = StateStore(self.job_definition["runtime"]["state_path"])
        try:
            return store.load(self.job_definition["sync_id"])
        finally:
            store.close()

    def test_initial_sync_then_incremental_updates_and_new_rows(self):
        first = run_sync(self._job())

        self.assertEqual(first["status"], "succeeded")
        self.assertEqual(first["records_submitted"], 12)
        self.assertEqual(self._query("SELECT COUNT(*) FROM projects"), [(3,)])
        self.assertEqual(self._query("SELECT COUNT(*) FROM tasks"), [(9,)])
        self.assertIn("cursor", reader_state(first["state"])["tables"]["tasks"])
        self.assertEqual(self._state(), first["state"])
        fixture = json.loads(self.data_path.read_text(encoding="utf-8"))
        first_task = next(task for task in fixture["tasks"] if task["id"] == "t1")
        first_task["title"] = "Updated after the first sync"
        first_task["updated_at"] = "2026-02-01T00:00:00Z"
        fixture["tasks"].append({
            "id": "t10",
            "project_id": "p2",
            "title": "New task",
            "status": "open",
            "updated_at": "2026-02-02T00:00:00Z",
        })
        self.data_path.write_text(json.dumps(fixture), encoding="utf-8")
        self.server.request_log.clear()

        second = run_sync(self._job())

        self.assertEqual(second["status"], "succeeded")
        self.assertEqual(self._query("SELECT COUNT(*) FROM tasks"), [(10,)])
        self.assertEqual(
            self._query("SELECT title, updated_at FROM tasks WHERE id = 't1'"),
            [("Updated after the first sync", "2026-02-01T00:00:00Z")],
        )
        task_requests = [request for request in self.server.request_log if request["path"].endswith("/tasks")]
        self.assertTrue(task_requests)
        self.assertTrue(all("updated_since" in request["query"] for request in task_requests))
        self.assertEqual(
            reader_state(second["state"])["tables"]["tasks"]["cursor"],
            "2026-02-02T00:00:00Z",
        )
        self.assertEqual(
            reader_state(second["state"])["tables"]["tasks"]["cursor"],
            "2026-02-02T00:00:00Z",
        )

    def test_selecting_tasks_reads_parent_api_without_creating_parent_table(self):
        self.job_definition["selected_tables"] = ["tasks"]

        result = run_sync(self._job())

        self.assertEqual(result["records_submitted"], 9)
        self.assertEqual(self._query("SELECT COUNT(*) FROM tasks"), [(9,)])
        self.assertEqual(
            self._query("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'projects'"),
            [],
        )
        self.assertTrue(any(request["path"] == "/projects" for request in self.server.request_log))
        self.assertIn("cursor", reader_state(result["state"])["tables"]["tasks"])

    def test_selecting_projects_skips_child_api_and_replaces_full_snapshot(self):
        self.job_definition["selected_tables"] = ["projects"]

        first = run_sync(self._job())

        self.assertEqual(first["state"], {})
        self.assertEqual(first["checkpoints_confirmed"], 0)
        self.assertEqual(self._query("SELECT COUNT(*) FROM projects"), [(3,)])
        self.assertTrue(all(request["path"] == "/projects" for request in self.server.request_log))
        fixture = json.loads(self.data_path.read_text(encoding="utf-8"))
        fixture["projects"] = fixture["projects"][:1]
        self.data_path.write_text(json.dumps(fixture), encoding="utf-8")

        run_sync(self._job())

        self.assertEqual(self._query("SELECT COUNT(*) FROM projects"), [(1,)])

    def test_shared_reader_fetches_parent_pages_once_for_both_outputs(self):
        run_sync(self._job())

        requests = [request for request in self.server.request_log if request["path"] == "/projects"]
        self.assertEqual(len(requests), 2)
        self.assertEqual(self._query("SELECT COUNT(*) FROM projects"), [(3,)])
        self.assertEqual(self._query("SELECT COUNT(*) FROM tasks"), [(9,)])

    def test_failed_mixed_read_keeps_previous_snapshot_and_confirmed_state(self):
        first = run_sync(self._job())
        old_name = self._query("SELECT name FROM projects WHERE id='p1'")
        fixture = json.loads(self.data_path.read_text(encoding="utf-8"))
        fixture["projects"][0]["name"] = "Changed but not published"
        for task in fixture["tasks"]:
            if task["project_id"] == "p2":
                task["updated_at"] = "2026-03-01T00:00:00Z"
        self.data_path.write_text(json.dumps(fixture), encoding="utf-8")
        self.server.fail_project = "p2"
        self.server.fail_page = 2

        with self.assertRaises(ExecutionError):
            run_sync(self._job())

        self.assertEqual(self._state(), first["state"])
        self.assertEqual(self._query("SELECT name FROM projects WHERE id='p1'"), old_name)
        self.server.fail_project = None

        run_sync(self._job())

        self.assertEqual(
            self._query("SELECT name FROM projects WHERE id='p1'"),
            [("Changed but not published",)],
        )

    def test_empty_api_is_a_successful_zero_record_sync(self):
        self.data_path.write_text(json.dumps({"projects": [], "tasks": []}), encoding="utf-8")

        result = run_sync(self._job())

        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["records_submitted"], 0)
        self.assertEqual(result["records_committed"], 0)
        self.assertEqual(self._query("SELECT COUNT(*) FROM projects"), [(0,)])
        self.assertEqual(self._query("SELECT COUNT(*) FROM tasks"), [(0,)])

    def test_bad_token_fails_without_advancing_state(self):
        first = run_sync(self._job())
        previous = first["state"]
        self.configuration["api_token"] = "invalid-private-token"
        self._write_configuration()

        with self.assertRaises(ExecutionError) as raised:
            run_sync(self._job())

        self.assertIn("401", str(raised.exception))
        self.assertNotIn("invalid-private-token", str(raised.exception))
        self.assertEqual(self._state(), previous)
        self.assertEqual(self._query("SELECT COUNT(*) FROM tasks"), [(9,)])
        with sqlite3.connect(self.job_definition["runtime"]["state_path"]) as connection:
            statuses = connection.execute("SELECT status FROM runs ORDER BY started_at").fetchall()
        self.assertEqual(statuses, [("succeeded",), ("failed",)])

    def test_discovery_returns_table_schemas_without_calling_api(self):
        self.configuration["api_token"] = "invalid-private-token"
        self._write_configuration()

        tables = discover(self.job_definition["connector"], self.configuration_path)

        self.assertEqual([table["table"] for table in tables], ["projects", "tasks"])
        self.assertEqual(tables[1]["primary_key"], ["id"])
        self.assertEqual(tables[0]["sync_type"], "full_refresh")
        self.assertEqual(tables[1]["sync_type"], "incremental")
        self.assertIn("project_id", tables[1]["columns"])
        self.assertEqual(self.server.request_log, [])


if __name__ == "__main__":
    unittest.main()
