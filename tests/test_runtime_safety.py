"""Regression scenarios from the cross-demo data integrity review."""
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from connector_demo.destinations.sqlite import SQLiteDestination
from connector_demo.runtime.executor import DebugError, ExecutionError, debug, run_sync, sync_lock, worker_environment
from connector_demo.runtime.source_runner import execute_source
from connector_demo.sdk import ProtocolError, Source, Table


class RuntimeSafetyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="connector-runtime-safety-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "configuration.json"
        self.config.write_text("{}")
        self.connector = self.root / "connector.py"
        self.state = self.root / "runtime.db"
        self.target = self.root / "target.db"

    def job(self):
        return {"sync_id": "review", "state_path": str(self.state), "connector": str(self.connector),
                "configuration": str(self.config), "selected_tables": ["events"],
                "destination": {"path": str(self.target), "batch_size": 1},
                "timeout_seconds": 15, "log_dir": str(self.root / "logs")}

    def source(self, body, columns=None):
        self.connector.write_text(
            "from connector_demo.sdk import Source, Table\n"
            "def read(ctx):\n    " + body.replace("\n", "\n    ") + "\n"
            "source = Source(name='test', tables=[Table(name='events', primary_key=['id'], "
            "sync_type='incremental', schema=" + repr(columns or {"id": "INTEGER"}) + ", read=read)])\n"
        )

    def test_debug_checks_sqlite_before_publishing(self):
        self.source("pass", {"id": "INTEGER", "ID": "INTEGER"})
        with self.assertRaisesRegex(DebugError, "ignoring case"):
            debug(self.connector, self.config)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.state.exists())

    def test_debug_samples_and_does_not_change_real_sync(self):
        self.source("for i in range(10001):\n    ctx.emit(table='events', record={'id': i})")
        result = debug(self.connector, self.config)
        self.assertEqual(result["records_read"], 10000)
        self.assertEqual(result["sampled_tables"], ["events"])
        self.assertEqual(result["validation_mode"], "sample")
        self.assertEqual(len(result["tables"][0]["records"]), 50)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.state.exists())
        job = self.job()
        job["destination"]["batch_size"] = 1000
        self.assertEqual(run_sync(job)["records_committed"], 10001)

    def test_sample_cannot_hide_unvisited_output_of_shared_reader(self):
        self.connector.write_text(
            "from connector_demo.sdk import Source, Table\n"
            "def read(ctx):\n"
            "    for i in range(5): ctx.emit(table='a', record={'id': i})\n"
            "    ctx.emit(table='b', record={'id': 1})\n"
            "source=Source(name='sample', tables=[Table(n, {'id':'INTEGER'}, ['id'], 'full_refresh', read) "
            "for n in ['a','b']])\n"
        )
        with self.assertRaisesRegex(DebugError, "before validating"):
            debug(self.connector, self.config, max_records=3, sample=True)

    def test_partial_batch_commit_is_separate_from_checkpoint(self):
        self.source("ctx.emit(table='events', record={'id': 1})\nraise RuntimeError('before checkpoint')")
        with self.assertRaisesRegex(ExecutionError, "before checkpoint"):
            run_sync(self.job())
        with sqlite3.connect(self.target) as db:
            self.assertEqual(db.execute("SELECT * FROM events").fetchall(), [(1,)])
        with sqlite3.connect(self.state) as db:
            self.assertEqual(db.execute("SELECT records_submitted, records_committed FROM runs").fetchall(), [(1, 1)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checkpoints").fetchone(), (0,))
        self.source("ctx.emit(table='events', record={'id': 1})\nctx.checkpoint({'cursor': 1})")
        retry = run_sync(self.job())
        self.assertEqual(retry["records_checkpointed"], 1)
        with sqlite3.connect(self.target) as db:
            self.assertEqual(db.execute("SELECT * FROM events").fetchall(), [(1,)])

    def test_explicit_keyless_replay_consent(self):
        def read(ctx):
            pass

        with self.assertRaisesRegex(ProtocolError, "stable primary key"):
            Source(name="bad", tables=[Table("a", {"id": "INTEGER"}, [], "incremental", read)])
        source = Source(name="append", tables=[Table("a", {"id": "INTEGER"}, [], "incremental", read, allow_replay=True)])
        self.assertIn("重复", source.schema()[0]["warnings"][0])

    def test_shared_read_maintains_independent_monotonic_progress(self):
        calls = []

        def read(ctx):
            calls.append((ctx.cursor_for("a"), ctx.cursor_for("b")))
            ctx.checkpoint_cursor(ctx.cursor_for("a") + 1, table="a")
            ctx.checkpoint_cursor(ctx.cursor_for("b") + 2, table="b")
            ctx.state["tables"]["a"]["cursor"] = -1
            with self.assertRaisesRegex(ProtocolError, "backwards"):
                ctx.checkpoint_cursor(0, table="a")

        tables = [Table(name, {"id": "INTEGER"}, ["id"], "incremental", read,
                        incremental={"cursor_type": "NUMERIC", "cursor_field": "id", "start_position": start})
                  for name, start in (("a", 0), ("b", 20))]
        source = Source(name="many", tables=tables)
        events = []
        execute_source(source, {}, ["a", "b"], {}, events.append)
        execute_source(source, {}, ["a", "b"], events[-1]["state"], events.append)
        self.assertEqual(calls, [(0, 20), (1, 22)])

    def test_older_version_cannot_replace_parent_or_children(self):
        definitions = [
            {"table": "orders", "columns": {"id": "INTEGER", "v": "INTEGER"},
             "sync_type": "incremental", "version_field": "v", "primary_key": ["id"]},
            {"table": "items", "parent": "orders", "array_path": ["items"], "parent_key": {"oid": "id"},
             "columns": {"oid": "INTEGER", "value": "STRING"}, "primary_key": [],
             "sync_type": "incremental", "collection_mode": "replace"},
        ]
        dest = SQLiteDestination(self.target, definitions, ["orders", "items"], batch_size=1)
        self.addCleanup(dest.close)
        for version, item in [(10, "first"), (20, "newest"), (20, "correction"), (10, "old")]:
            dest.write_record_set({"type": "RECORD_SET", "table": "orders", "data": {"id": 1, "v": version},
                                   "children": {"items": {"parent_values": {"oid": 1},
                                                          "records": [{"oid": 1, "value": item}]}}})
        dest.finish()
        with sqlite3.connect(self.target) as db:
            self.assertEqual(db.execute("SELECT * FROM orders").fetchall(), [(1, 20)])
            self.assertEqual(db.execute("SELECT * FROM items").fetchall(), [(1, "correction")])
        self.assertEqual((dest.records_processed, dest.records_written), (8, 6))

    def test_timestamp_version_compares_instants_and_ack_counts_input(self):
        self.connector.write_text(
            "from connector_demo.sdk import Source, Table\n"
            "def read(ctx):\n"
            "    for stamp in ['2026-01-02T00:00:00Z', '2026-01-02T05:00:00+08:00']:\n"
            "        ctx.emit(table='events', record={'id': 1, 'stamp': stamp})\n"
            "    ctx.checkpoint({'cursor': 2})\n"
            "source=Source(name='v', tables=[Table('events', {'id':'INTEGER','stamp':'STRING'}, ['id'],"
            "'incremental', read, version_field='stamp')])\n"
        )
        result = run_sync(self.job())
        self.assertEqual((result["records_submitted"], result["records_committed"], result["records_checkpointed"]), (2, 1, 2))
        with sqlite3.connect(self.target) as db:
            self.assertEqual(db.execute("SELECT stamp FROM events").fetchone(), ("2026-01-02T00:00:00Z",))

    def test_worker_crash_releases_lock_and_reconciles_interrupted_run(self):
        process = subprocess.run(
            [sys.executable, "-c", "import os, sys\n"
             "from connector_demo.runtime.executor import sync_lock, StateStore\n"
             "with sync_lock(sys.argv[1], 'review'):\n"
             "    StateStore(sys.argv[1]).start_run('old', 'review')\n"
             "    os._exit(3)", str(self.state)], env=worker_environment(), check=False, timeout=10)
        self.assertEqual(process.returncode, 3)
        with sync_lock(self.state, "review"):
            with self.assertRaisesRegex(ExecutionError, "already running"), sync_lock(self.state, "review"):
                self.fail("second lock must not be granted")
        self.source("pass")
        run_sync(self.job())
        with sqlite3.connect(self.state) as db:
            self.assertEqual(db.execute("SELECT status FROM runs WHERE run_id='old'").fetchone(), ("failed",))

    def test_sync_log_limit_does_not_block_source(self):
        self.source("print('x' * 1200000)\nctx.emit(table='events', record={'id': 1})")
        result = run_sync(self.job())
        log = Path(result["log_path"]).read_bytes()
        self.assertLessEqual(len(log), 1024 * 1024)
        self.assertIn(b"Log truncated", log)
        self.assertEqual(result["records_committed"], 1)
