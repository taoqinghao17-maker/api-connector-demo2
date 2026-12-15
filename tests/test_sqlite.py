import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from connector_demo.destinations.sqlite import SQLiteDestination
from connector_demo.runtime.executor import worker_environment


TABLES = [
    {
        "table": "tasks",
        "primary_key": ["project_id", "id"],
        "columns": {
            "project_id": "STRING",
            "id": "STRING",
            "title": "STRING",
            "count": "INTEGER",
            "score": "DOUBLE",
            "active": "BOOLEAN",
            "details": "JSON",
        },
    }
]


class SQLiteDestinationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "target.db"

    def destination(self, **kwargs):
        destination = SQLiteDestination(self.path, TABLES, ["tasks"], **kwargs)
        self.addCleanup(destination.close)
        return destination

    def rows(self):
        with sqlite3.connect(self.path) as connection:
            return connection.execute("SELECT * FROM tasks ORDER BY project_id, id").fetchall()

    def test_persists_types_and_updates_complete_rows_by_composite_key(self):
        destination = self.destination()
        destination.upsert(
            "tasks",
            {
                "project_id": "p1",
                "id": "t1",
                "title": "first",
                "count": 2,
                "score": 1.5,
                "active": True,
                "details": {"nested": ["value"]},
            },
        )
        destination.upsert("tasks", {"project_id": "p2", "id": "t1", "title": "other"})
        destination.commit()
        first = self.rows()[0]
        self.assertEqual(first[3:6], (2, 1.5, 1))
        self.assertEqual(json.loads(first[6]), {"nested": ["value"]})
        destination.upsert("tasks", {"project_id": "p1", "id": "t1", "title": "updated"})
        destination.commit()
        self.assertEqual(self.rows()[0], ("p1", "t1", "updated", None, None, None, None))
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(destination.records_written, 3)

    def test_close_rolls_back_uncommitted_rows(self):
        destination = self.destination()
        destination.upsert("tasks", {"project_id": "p1", "id": "t1"})
        destination.close()
        self.assertEqual(self.rows(), [])
        self.assertEqual(destination.records_written, 0)

    def test_batch_commit_keeps_completed_batch_and_rolls_back_tail(self):
        destination = self.destination(batch_size=2)
        for number in range(3):
            destination.upsert("tasks", {"project_id": "p1", "id": str(number)})
        destination.close()
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(destination.records_written, 2)

    def test_rejects_invalid_rows_before_writing(self):
        destination = self.destination()
        invalid = [
            {"id": "t1"},
            {"project_id": "p1", "id": None},
            {"project_id": "p1", "id": "t1", "unknown": "value"},
            {"project_id": "p1", "id": "t1", "count": True},
            {"project_id": "p1", "id": "t1", "count": 2**63},
            {"project_id": "p1", "id": "t1", "active": 1},
            {"project_id": "p1", "id": "t1", "score": float("nan")},
            {"project_id": "p1", "id": "t1", "details": {1: "invalid"}},
        ]
        for record in invalid:
            with self.subTest(record=record), self.assertRaises(ValueError):
                destination.upsert("tasks", record)
        destination.commit()
        self.assertEqual(self.rows(), [])

    def test_rejects_changed_schema_and_primary_key(self):
        destination = self.destination()
        destination.close()
        changed = [{**TABLES[0], "primary_key": ["id"]}]
        with self.assertRaisesRegex(ValueError, "schema or primary key"):
            SQLiteDestination(self.path, changed, ["tasks"])

    def test_quotes_names(self):
        tables = [{"table": 'table"name', "primary_key": ['key"name'], "columns": {'key"name': "STRING"}}]
        destination = SQLiteDestination(self.path, tables, ['table"name'])
        self.addCleanup(destination.close)
        destination.upsert('table"name', {'key"name': "safe"})
        destination.commit()
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(connection.execute('SELECT "key""name" FROM "table""name"').fetchall(), [("safe",)])


class SnapshotDestinationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="snapshot-writer-")
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "target.db"
        self.tables = [
            {
                "table": name,
                "primary_key": ["id"],
                "columns": {"id": "STRING", "name": "STRING"},
                "sync_type": mode,
            }
            for name, mode in (
                ("snapshot", "full_refresh"),
                ("changes", "incremental"),
                ("untouched", "full_refresh"),
            )
        ]
        seed_tables = [{**table, "sync_type": "incremental"} for table in self.tables]
        seed = SQLiteDestination(self.path, seed_tables, ["snapshot", "changes", "untouched"])
        try:
            for table in seed_tables:
                seed.upsert(table["table"], {"id": "old", "name": "previous"})
            seed.finish()
        finally:
            seed.close()

    def destination(self, selected=None, **options):
        destination = SQLiteDestination(
            self.path, self.tables, selected or ["snapshot"], **options
        )
        self.addCleanup(destination.close)
        return destination

    def rows(self, table="snapshot"):
        with sqlite3.connect(self.path) as connection:
            return connection.execute(f'SELECT id, name FROM "{table}" ORDER BY id').fetchall()

    def test_snapshot_is_published_only_after_success_and_removes_old_rows(self):
        destination = self.destination(batch_size=1)
        destination.upsert("snapshot", {"id": "new", "name": "replacement"})
        destination.commit()

        self.assertEqual(self.rows(), [("old", "previous")])
        destination.finish()

        self.assertEqual(self.rows(), [("new", "replacement")])
        self.assertEqual(destination.records_written, 1)
        self.assertEqual(self.rows("untouched"), [("old", "previous")])

    def test_failed_snapshot_preserves_previous_data_even_after_batch_commits(self):
        destination = self.destination(batch_size=1)
        destination.upsert("snapshot", {"id": "new", "name": "incomplete"})
        destination.close()

        self.assertEqual(self.rows(), [("old", "previous")])

    def test_successful_empty_snapshot_clears_selected_table_only(self):
        destination = self.destination()
        destination.finish()

        self.assertEqual(self.rows(), [])
        self.assertEqual(self.rows("untouched"), [("old", "previous")])

    def test_mixed_sync_preserves_snapshot_on_failure_and_upserts_incremental_rows(self):
        destination = self.destination(["snapshot", "changes"], batch_size=1)
        destination.upsert("snapshot", {"id": "new", "name": "replacement"})
        destination.upsert("changes", {"id": "change", "name": "new event"})
        destination.close()

        self.assertEqual(self.rows(), [("old", "previous")])
        self.assertEqual(self.rows("changes"), [("change", "new event"), ("old", "previous")])

    def test_all_snapshots_publish_in_one_transaction(self):
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "CREATE TRIGGER reject_untouched BEFORE INSERT ON untouched "
                "BEGIN SELECT RAISE(ABORT, 'rejected snapshot'); END"
            )
        destination = self.destination(["snapshot", "untouched"])
        destination.upsert("snapshot", {"id": "new", "name": "replacement"})
        destination.upsert("untouched", {"id": "new", "name": "replacement"})
        destination.commit()

        with self.assertRaisesRegex(sqlite3.IntegrityError, "rejected snapshot"):
            destination.finish()

        self.assertEqual(self.rows(), [("old", "previous")])
        self.assertEqual(self.rows("untouched"), [("old", "previous")])

    def run_writer(self, messages, selected=None):
        payload = Path(self.directory.name) / "writer.json"
        payload.write_text(json.dumps({
            "path": str(self.path),
            "selected_tables": selected or ["snapshot"],
            "batch_size": 1,
        }), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-m", "connector_demo.runtime.writer_worker", "--input", str(payload)],
            input="".join(json.dumps(message) + "\n" for message in messages),
            capture_output=True, text=True, encoding="utf-8", env=worker_environment(),
            timeout=15,
        )
        return result, [json.loads(line) for line in result.stdout.splitlines()]

    def test_writer_does_not_acknowledge_mixed_checkpoint_before_snapshot_success(self):
        result, output = self.run_writer([
            {"type": "SCHEMA", "tables": self.tables},
            {"type": "UPSERT", "table": "snapshot", "data": {"id": "new", "name": "partial"}},
            {"type": "UPSERT", "table": "changes", "data": {"id": "new", "name": "event"}},
            {"type": "CHECKPOINT", "checkpoint_id": 1, "state": {"cursor": 1}},
        ], ["snapshot", "changes"])

        self.assertEqual(result.returncode, 1)
        self.assertEqual([message["type"] for message in output], ["ERROR"])
        self.assertEqual(self.rows(), [("old", "previous")])
        self.assertEqual(self.rows("changes"), [("new", "event"), ("old", "previous")])

    def test_writer_acknowledges_snapshots_in_order_with_checkpoint_counts(self):
        result, output = self.run_writer([
            {"type": "SCHEMA", "tables": self.tables},
            {"type": "UPSERT", "table": "snapshot", "data": {"id": "first", "name": "one"}},
            {"type": "CHECKPOINT", "checkpoint_id": 1, "state": {"cursor": 1}},
            {"type": "UPSERT", "table": "snapshot", "data": {"id": "second", "name": "two"}},
            {"type": "CHECKPOINT", "checkpoint_id": 2, "state": {"cursor": 2}},
            {"type": "COMPLETE"},
        ])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(output, [
            {"type": "ACK", "checkpoint_id": 1, "records": 1},
            {"type": "ACK", "checkpoint_id": 2, "records": 2},
            {"type": "COMPLETE"},
        ])
        self.assertEqual(self.rows(), [("first", "one"), ("second", "two")])

    def test_writer_keeps_immediate_acknowledgements_for_incremental_only(self):
        result, output = self.run_writer([
            {"type": "SCHEMA", "tables": self.tables},
            {"type": "UPSERT", "table": "changes", "data": {"id": "new", "name": "event"}},
            {"type": "CHECKPOINT", "checkpoint_id": 1, "state": {"cursor": 1}},
        ], ["changes"])

        self.assertEqual(result.returncode, 1)
        self.assertEqual(output[0], {"type": "ACK", "checkpoint_id": 1, "records": 1})
        self.assertEqual(output[-1]["type"], "ERROR")


if __name__ == "__main__":
    unittest.main()
