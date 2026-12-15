import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path

from connector_demo.runtime.executor import ExecutionError, load_job, run_sync
from connector_demo.runtime.state_store import StateStore
from mock_api.server import create_server


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def reader_state(state):
    return next(iter(state.get("_read_states", {}).values()), {})


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.data_path = self.root / "data.json"
        self.data_path.write_text(
            (PROJECT_ROOT / "mock_api" / "data.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    def start_api(self, **options):
        server = create_server(data_file=self.data_path, **options)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop_server():
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

        self.addCleanup(stop_server)
        return server

    def write_job(self, connector=None, configuration=None, timeout=10):
        configuration_path = self.root / "configuration.json"
        configuration_path.write_text(json.dumps(configuration or {}), encoding="utf-8")
        job_path = self.root / "sync.json"
        job_path.write_text(
            json.dumps(
                {
                    "sync_id": "recovery-test",
                    "project_root": ".",
                    "connector": str(
                        connector or PROJECT_ROOT / "connectors" / "project_api" / "connector.py"
                    ),
                    "configuration": "configuration.json",
                    "selected_tables": ["tasks"],
                    "destination": {
                        "type": "sqlite",
                        "path": "target.db",
                        "batch_size": 2,
                    },
                    "runtime": {
                        "state_path": "runtime.db",
                        "log_dir": "logs",
                        "timeout_seconds": timeout,
                    },
                }
            ),
            encoding="utf-8",
        )
        return load_job(job_path)

    def saved_state(self, job):
        store = StateStore(job["state_path"])
        try:
            return store.load(job["sync_id"])
        finally:
            store.close()

    def statuses(self, job):
        with sqlite3.connect(job["state_path"]) as connection:
            return [
                row[0]
                for row in connection.execute(
                    "SELECT status FROM runs WHERE sync_id = ? ORDER BY rowid",
                    (job["sync_id"],),
                )
            ]

    def write_custom_connector(self, update_body):
        connector_path = self.root / "connector.py"
        connector_path.write_text(
            "import os\n"
            "import time\n"
            "from connector_demo.sdk import Connector, Operations as op\n\n"
            "def schema(configuration):\n"
            "    return [{'table': 'tasks', 'primary_key': ['id'], "
            "'columns': {'id': 'STRING'}}]\n\n"
            "def update(configuration, state):\n"
            + "".join("    " + line + "\n" for line in update_body.splitlines())
            + "\nconnector = Connector(schema=schema, update=update)\n",
            encoding="utf-8",
        )
        return connector_path

    def test_failed_project_replays_unconfirmed_rows_without_duplicates(self):
        server = self.start_api(fail_project="p2", fail_page=2)
        job = self.write_job(configuration={"base_url": f"http://127.0.0.1:{server.server_address[1]}",
                                            "api_token": "demo-token", "page_size": 2})
        with self.assertRaises(ExecutionError):
            run_sync(job)
        # Demo2 confirms only after all parent slices of this Reader finish.
        self.assertEqual(self.saved_state(job), {})
        with sqlite3.connect(job["destination"]["path"]) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 4)
        self.assertEqual(self.statuses(job), ["failed"])
        server.fail_project = None
        server.request_log.clear()
        summary = run_sync(job)
        self.assertEqual(summary["status"], "succeeded")
        with sqlite3.connect(job["destination"]["path"]) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*), COUNT(DISTINCT id) FROM tasks").fetchone(), (9, 9))
        self.assertIn("cursor", reader_state(self.saved_state(job))["tables"]["tasks"])
        requests = [r for r in server.request_log if r["path"].endswith("/tasks")]
        self.assertTrue(all(r["query"]["updated_since"] == ["2026-01-01T00:00:00Z"] for r in requests))
        self.assertEqual(self.statuses(job), ["failed", "succeeded"])

    def test_zero_exit_without_complete_is_failure_and_does_not_save_state(self):
        connector = self.write_custom_connector(
            "op.upsert(table='tasks', data={'id': 'unconfirmed'})\nos._exit(0)"
        )
        job = self.write_job(connector=connector)

        with self.assertRaises(ExecutionError):
            run_sync(job)

        self.assertEqual(self.saved_state(job), {})
        self.assertEqual(self.statuses(job), ["failed"])
        with sqlite3.connect(job["state_path"]) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0], 0)

    def test_timeout_terminates_sync_and_preserves_confirmed_state(self):
        connector = self.write_custom_connector("time.sleep(30)")
        job = self.write_job(connector=connector, timeout=0.5)
        old_state = {"tasks": {"cursor": "already-confirmed"}}
        store = StateStore(job["state_path"])
        try:
            store.start_run("seed", job["sync_id"])
            store.confirm(job["sync_id"], "seed", "seed-checkpoint", old_state, 0)
            store.finish_run("seed", "succeeded", 0, 0)
        finally:
            store.close()
        started = time.monotonic()

        with self.assertRaisesRegex(ExecutionError, "timed out"):
            run_sync(job)

        self.assertLess(time.monotonic() - started, 8)
        self.assertEqual(self.saved_state(job), old_state)
        self.assertEqual(self.statuses(job), ["succeeded", "failed"])


if __name__ == "__main__":
    unittest.main()
