import json
import sqlite3
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from connector_demo.runtime.executor import ExecutionError, load_job, run_sync
from connector_demo.runtime.state_store import StateStore


class RuntimeProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="connector-protocol-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def write_job(self, update_body, columns=None, name="protocol"):
        directory = self.root / name
        directory.mkdir()
        tables = [{
            "table": "tasks",
            "primary_key": ["id"],
            "columns": columns or {"id": "STRING"},
        }]
        connector_path = directory / "connector.py"
        connector_path.write_text(
            "import os\n"
            "from connector_demo.sdk import Connector, Operations as op\n\n"
            "def schema(configuration):\n"
            f"    return {tables!r}\n\n"
            "def update(configuration, state):\n"
            + textwrap.indent(textwrap.dedent(update_body).strip(), "    ")
            + "\n\nconnector = Connector(schema=schema, update=update)\n",
            encoding="utf-8",
        )
        (directory / "configuration.json").write_text("{}", encoding="utf-8")
        job_path = directory / "sync.json"
        job_path.write_text(json.dumps({
            "sync_id": name,
            "project_root": ".",
            "connector": "connector.py",
            "configuration": "configuration.json",
            "selected_tables": ["tasks"],
            "destination": {"type": "sqlite", "path": "target.db", "batch_size": 2},
            "runtime": {
                "state_path": "runtime.db",
                "log_dir": "logs",
                "timeout_seconds": 15,
            },
        }), encoding="utf-8")
        return load_job(job_path)

    def saved_state(self, job):
        store = StateStore(job["state_path"])
        try:
            return store.load(job["sync_id"])
        finally:
            store.close()

    def test_connector_output_is_logged_without_corrupting_protocol(self):
        job = self.write_job(
            "print('python-print-marker')\n"
            "os.write(1, b'native-stdout-marker\\n')\n"
            "os.write(2, b'invalid-utf-marker-\\xff\\n')\n"
            "op.upsert(table='tasks', data={'id': 'logged'})\n"
            "op.checkpoint(state={'cursor': 1})"
        )

        summary = run_sync(job)

        self.assertEqual(summary["status"], "succeeded")
        self.assertEqual(summary["state"], {"cursor": 1})
        self.assertEqual(summary["records_committed"], 1)
        log = Path(summary["log_path"]).read_text(encoding="utf-8")
        self.assertIn("python-print-marker", log)
        self.assertIn("native-stdout-marker", log)
        self.assertIn("invalid-utf-marker-\ufffd", log)
        with sqlite3.connect(job["destination"]["path"]) as connection:
            self.assertEqual(connection.execute("SELECT id FROM tasks").fetchall(), [("logged",)])

    def test_many_checkpoints_and_large_records_do_not_deadlock(self):
        record_count = 2000
        job = self.write_job(
            f"for cursor in range(1, {record_count + 1}):\n"
            "    op.upsert(table='tasks', data={'id': str(cursor), 'payload': 'x' * 2048})\n"
            "    op.checkpoint(state={'cursor': cursor})",
            columns={"id": "STRING", "payload": "STRING"},
        )
        started = time.monotonic()

        summary = run_sync(job)

        self.assertLess(time.monotonic() - started, 18)
        self.assertEqual(summary["status"], "succeeded")
        self.assertEqual(summary["records_submitted"], record_count)
        self.assertEqual(summary["records_committed"], record_count)
        self.assertEqual(summary["checkpoints_confirmed"], record_count)
        self.assertEqual(self.saved_state(job), {"cursor": record_count})
        with sqlite3.connect(job["destination"]["path"]) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*), MIN(LENGTH(payload)) FROM tasks").fetchone(),
                (record_count, 2048),
            )
        with sqlite3.connect(job["state_path"]) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0],
                record_count,
            )

    def test_writer_failure_cannot_confirm_invalid_record_checkpoint(self):
        invalid_records = {
            "unknown_column": {"id": "bad", "unexpected": "value"},
            "wrong_type": {"id": 123},
        }
        for name, record in invalid_records.items():
            with self.subTest(case=name):
                job = self.write_job(
                    "op.upsert(table='tasks', data={'id': 'good'})\n"
                    "op.checkpoint(state={'cursor': 1})\n"
                    f"op.upsert(table='tasks', data={record!r})\n"
                    "op.checkpoint(state={'cursor': 2})",
                    name=name,
                )

                with self.assertRaises(ExecutionError):
                    run_sync(job)

                self.assertLessEqual(self.saved_state(job).get("cursor", 0), 1)
                with sqlite3.connect(job["destination"]["path"]) as connection:
                    self.assertEqual(
                        connection.execute("SELECT id FROM tasks").fetchall(),
                        [("good",)],
                    )
                with sqlite3.connect(job["state_path"]) as connection:
                    self.assertEqual(
                        connection.execute("SELECT status FROM runs").fetchall(),
                        [("failed",)],
                    )
                    states = connection.execute("SELECT state_json FROM checkpoints").fetchall()
                    self.assertTrue(all(json.loads(row[0])["cursor"] <= 1 for row in states))


if __name__ == "__main__":
    unittest.main()
