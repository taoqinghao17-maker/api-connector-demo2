import copy
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from connector_demo.destinations.sqlite import SQLiteDestination
from connector_demo.runtime.executor import worker_environment


def table_definitions(mode="incremental", child_key=True):
    return [
        {
            "table": "orders",
            "columns": {"id": "STRING", "amount": "DOUBLE"},
            "primary_key": ["id"],
            "sync_type": mode,
        },
        {
            "table": "order_items",
            "columns": {"order_id": "STRING", "line_id": "STRING", "quantity": "INTEGER"},
            "primary_key": ["order_id", "line_id"] if child_key else [],
            "sync_type": mode,
            "parent": "orders",
            "array_path": ["items"],
            "parent_key": {"order_id": "id"},
            "collection_mode": "replace",
        },
        {
            "table": "order_payments",
            "columns": {"order_id": "STRING", "id": "STRING"},
            "primary_key": ["order_id", "id"],
            "sync_type": mode,
            "parent": "orders",
            "array_path": ["payments"],
            "parent_key": {"order_id": "id"},
            "collection_mode": "replace",
        },
    ]


def record_set(identifier="O1", lines=("L1", "L2"), amount=100.0, payments=False):
    message = {
        "type": "RECORD_SET",
        "table": "orders",
        "data": {"id": identifier, "amount": amount},
        "children": {
            "order_items": {
                "parent_values": {"order_id": identifier},
                "records": [
                    {"order_id": identifier, "line_id": line, "quantity": 1}
                    for line in lines
                ],
            },
        },
    }
    if payments:
        message["children"]["order_payments"] = {
            "parent_values": {"order_id": identifier},
            "records": [{"order_id": identifier, "id": "P1"}],
        }
    return message


class MasterDetailWriterTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="master-detail-writer-")
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "target.db"

    def destination(self, mode="incremental", selected=None, child_key=True, batch_size=1):
        destination = SQLiteDestination(
            self.path,
            table_definitions(mode, child_key),
            selected if selected is not None else ["orders", "order_items"],
            batch_size=batch_size,
        )
        self.addCleanup(destination.close)
        return destination

    def rows(self, table):
        with sqlite3.connect(self.path) as connection:
            return connection.execute(f'SELECT * FROM "{table}" ORDER BY 1, 2').fetchall()

    def seed(self, **options):
        destination = self.destination(**options)
        destination.write_record_set(record_set(payments="order_payments" in destination._selected))
        destination.finish()
        destination.close()

    def test_replaces_only_current_parent_collection_and_counts_inserted_rows(self):
        destination = self.destination()
        destination.write_record_set(record_set())
        destination.write_record_set(record_set("O2", ("other",)))
        destination.write_record_set(record_set(lines=("L2",), amount=50.0))
        destination.finish()

        self.assertEqual(self.rows("orders"), [("O1", 50.0), ("O2", 100.0)])
        self.assertEqual(self.rows("order_items"), [("O1", "L2", 1), ("O2", "other", 1)])
        self.assertEqual(destination.records_written, 7)

    def test_empty_child_collection_clears_previous_rows(self):
        self.seed()
        destination = self.destination()
        destination.write_record_set(record_set(lines=(), amount=0.0))
        destination.finish()

        self.assertEqual(self.rows("orders"), [("O1", 0.0)])
        self.assertEqual(self.rows("order_items"), [])
        self.assertEqual(destination.records_written, 1)

    def test_prevalidates_all_rows_before_touching_parent_or_children(self):
        self.seed()
        destination = self.destination()
        message = record_set(lines=("L3", "bad"), amount=500.0)
        message["children"]["order_items"]["records"][1]["quantity"] = "invalid"

        with self.assertRaises(ValueError):
            destination.write_record_set(message)
        destination.commit()

        self.assertEqual(self.rows("orders"), [("O1", 100.0)])
        self.assertEqual(self.rows("order_items"), [("O1", "L1", 1), ("O1", "L2", 1)])
        self.assertEqual(destination.records_written, 0)

    def test_database_failure_rolls_back_whole_pack_even_with_batch_size_one(self):
        self.seed()
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "CREATE TRIGGER reject_bad_line BEFORE INSERT ON order_items "
                "WHEN NEW.line_id = 'bad' BEGIN SELECT RAISE(ABORT, 'bad line'); END"
            )
        destination = self.destination()

        with self.assertRaisesRegex(sqlite3.IntegrityError, "bad line"):
            destination.write_record_set(record_set(lines=("L3", "bad"), amount=500.0))
        destination.commit()

        self.assertEqual(self.rows("orders"), [("O1", 100.0)])
        self.assertEqual(self.rows("order_items"), [("O1", "L1", 1), ("O1", "L2", 1)])
        self.assertEqual(destination.records_written, 0)

    def test_incomplete_or_incorrect_parent_collections_are_rejected(self):
        destination = self.destination()
        invalid_messages = []
        missing_collection = record_set()
        missing_collection["children"] = {}
        invalid_messages.append(missing_collection)
        wrong_parent = record_set()
        wrong_parent["children"]["order_items"]["parent_values"]["order_id"] = "O2"
        invalid_messages.append(wrong_parent)
        wrong_foreign_key = record_set()
        wrong_foreign_key["children"]["order_items"]["records"][0]["order_id"] = "O2"
        invalid_messages.append(wrong_foreign_key)
        invalid_messages.append(record_set(lines=("L1", "L1")))
        invalid_messages.append(record_set(payments=True))

        for message in invalid_messages:
            with self.subTest(message=message), self.assertRaises(ValueError):
                destination.write_record_set(message)
        destination.commit()
        self.assertEqual(self.rows("orders"), [])
        self.assertEqual(self.rows("order_items"), [])

    def test_selected_child_automatically_includes_parent(self):
        destination = self.destination(selected=["order_items"])
        destination.write_record_set(record_set())
        destination.finish()

        self.assertEqual(self.rows("orders"), [("O1", 100.0)])
        self.assertEqual(len(self.rows("order_items")), 2)

    def test_unselected_sibling_is_preserved(self):
        self.seed(selected=["orders", "order_items", "order_payments"])
        destination = self.destination()
        destination.write_record_set(record_set(lines=()))
        destination.finish()

        self.assertEqual(self.rows("order_items"), [])
        self.assertEqual(self.rows("order_payments"), [("O1", "P1")])

    def test_selected_master_detail_cannot_bypass_collection_protocol(self):
        destination = self.destination()
        with self.assertRaisesRegex(ValueError, "RECORD_SET"):
            destination.upsert("orders", {"id": "O1", "amount": 100.0})
        with self.assertRaisesRegex(ValueError, "RECORD_SET"):
            destination.upsert("order_items", {"order_id": "O1", "line_id": "L1", "quantity": 1})

    def test_split_parent_only_cannot_bypass_collection_protocol(self):
        destination = self.destination(selected=["orders"])
        with self.assertRaisesRegex(ValueError, "RECORD_SET"):
            destination.upsert("orders", {"id": "O1", "amount": 100.0})
        message = record_set()
        message["children"] = {}
        destination.write_record_set(message)
        destination.finish()
        self.assertEqual(self.rows("orders"), [("O1", 100.0)])

    def test_effective_json_catalog_allows_plain_parent_upsert(self):
        tables = [{
            "table": "orders", "columns": {"id": "STRING", "items": "JSON"},
            "primary_key": ["id"], "sync_type": "incremental",
            "table_role": "MAIN", "output_mode": "AS_JSON",
        }]
        destination = SQLiteDestination(self.path, tables, ["orders"], batch_size=1)
        self.addCleanup(destination.close)
        destination.upsert("orders", {"id": "O1", "items": [{"quantity": 2}]})
        destination.finish()
        rows = self.rows("orders")
        self.assertEqual(rows[0][0], "O1")
        self.assertEqual(json.loads(rows[0][1]), [{"quantity": 2}])

    def test_child_key_collision_cannot_move_another_parents_row(self):
        tables = table_definitions()
        tables[1]["primary_key"] = ["line_id"]
        destination = SQLiteDestination(self.path, tables, ["orders", "order_items"], batch_size=1)
        self.addCleanup(destination.close)
        destination.write_record_set(record_set(lines=("shared",)))

        with self.assertRaises(sqlite3.IntegrityError):
            destination.write_record_set(record_set("O2", ("shared",)))
        destination.commit()

        self.assertEqual(self.rows("orders"), [("O1", 100.0)])
        self.assertEqual(self.rows("order_items"), [("O1", "shared", 1)])

    def test_full_refresh_stages_main_and_child_until_complete(self):
        self.seed()
        destination = self.destination(mode="full_refresh")
        destination.write_record_set(record_set("O2", ("new",)))
        destination.commit()

        self.assertEqual(self.rows("orders"), [("O1", 100.0)])
        self.assertEqual(len(self.rows("order_items")), 2)
        destination.finish()

        self.assertEqual(self.rows("orders"), [("O2", 100.0)])
        self.assertEqual(self.rows("order_items"), [("O2", "new", 1)])

    def test_failed_full_refresh_preserves_main_and_child(self):
        self.seed()
        destination = self.destination(mode="full_refresh")
        destination.write_record_set(record_set("O2", ("new",)))
        destination.close()

        self.assertEqual(self.rows("orders"), [("O1", 100.0)])
        self.assertEqual(self.rows("order_items"), [("O1", "L1", 1), ("O1", "L2", 1)])

    def test_child_without_primary_key_uses_complete_collection_replacement(self):
        destination = self.destination(child_key=False)
        destination.write_record_set(record_set(lines=("same", "same")))
        self.assertEqual(len(self.rows("order_items")), 2)
        destination.write_record_set(record_set(lines=("new",)))
        destination.finish()

        self.assertEqual(self.rows("order_items"), [("O1", "new", 1)])

    def test_writer_acknowledges_parent_and_child_row_count(self):
        payload = Path(self.directory.name) / "writer.json"
        payload.write_text(json.dumps({
            "path": str(self.path), "selected_tables": ["order_items"], "batch_size": 1,
        }), encoding="utf-8")
        messages = [
            {"type": "SCHEMA", "tables": table_definitions()},
            record_set(),
            {"type": "CHECKPOINT", "checkpoint_id": 1, "state": {"cursor": 1}},
            {"type": "COMPLETE"},
        ]
        result = subprocess.run(
            [sys.executable, "-m", "connector_demo.runtime.writer_worker", "--input", str(payload)],
            input="".join(json.dumps(message) + "\n" for message in messages),
            capture_output=True, text=True, encoding="utf-8", env=worker_environment(), timeout=15,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([json.loads(line) for line in result.stdout.splitlines()], [
            {"type": "ACK", "checkpoint_id": 1, "records": 3}, {"type": "COMPLETE"},
        ])

    def test_write_message_is_not_mutated(self):
        destination = self.destination()
        message = record_set()
        before = copy.deepcopy(message)
        destination.write_record_set(message)
        self.assertEqual(message, before)


class KeylessDestinationTests(unittest.TestCase):
    def test_keyless_incremental_appends_and_full_refresh_replaces(self):
        with tempfile.TemporaryDirectory(prefix="keyless-writer-") as directory:
            path = Path(directory) / "target.db"
            tables = [{
                "table": "events", "columns": {"name": "STRING"},
                "primary_key": [], "sync_type": "incremental", "allow_replay": True,
            }]
            destination = SQLiteDestination(path, tables, ["events"], batch_size=1)
            try:
                destination.upsert("events", {"name": "same"})
                destination.upsert("events", {"name": "same"})
                destination.finish()
            finally:
                destination.close()
            with sqlite3.connect(path) as connection:
                self.assertEqual(connection.execute("SELECT name FROM events").fetchall(), [("same",), ("same",)])
            tables[0]["sync_type"] = "full_refresh"
            destination = SQLiteDestination(path, tables, ["events"], batch_size=1)
            try:
                destination.upsert("events", {"name": "new"})
                destination.finish()
            finally:
                destination.close()
            with sqlite3.connect(path) as connection:
                self.assertEqual(connection.execute("SELECT name FROM events").fetchall(), [("new",)])


if __name__ == "__main__":
    unittest.main()
