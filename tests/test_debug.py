import json
import tempfile
import textwrap
import unittest
from pathlib import Path

from connector_demo.runtime.executor import DebugError, debug


class DebugTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="connector-debug-test-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.connector = self.directory / "connector.py"
        self.configuration = self.directory / "configuration.json"
        self.configuration.write_text("{}", encoding="utf-8")

    def write_source(self, body, tables=None):
        tables = tables or [("items", "read_items", "incremental")]
        definitions = ["Table(name=" + repr(name) + ",schema={'id':'STRING','count':'INTEGER'},"
                       "primary_key=['id'],sync_type=" + repr(mode) + ",read=" + reader + ")"
                       for name, reader, mode in tables]
        self.connector.write_text(
            "from connector_demo.sdk import Source,Table\n" + textwrap.dedent(body)
            + "\nsource=Source(name='Debug',tables=[" + ",".join(definitions) + "])\n",
            encoding="utf-8",
        )

    def test_shared_reader_runs_once_and_distributed_readers_all_execute(self):
        self.write_source("""
            def read_shared(ctx):
                assert ctx.state == {}
                print('shared-reader-once')
                for table in sorted(ctx.selected_tables):
                    ctx.emit(table=table,record={'id':table,'count':1})
                ctx.checkpoint({'cursor':1})
            def read_other(ctx):
                ctx.emit(table='other',record={'id':'third','count':3})
        """, tables=[("parent", "read_shared", "incremental"),
                      ("child", "read_shared", "incremental"),
                      ("other", "read_other", "full_refresh")])
        before = sorted(path.name for path in self.directory.iterdir())
        result = debug(self.connector, self.configuration)
        self.assertEqual(result["records_read"], 3)
        self.assertEqual(result["log"].count("shared-reader-once"), 1)
        self.assertEqual({table["table"] for table in result["tables"]}, {"parent", "child", "other"})
        self.assertEqual(before, sorted(path.name for path in self.directory.iterdir() if path.name != "__pycache__"))
        self.assertTrue(all(table["records"] for table in result["tables"]))

    def test_preview_is_bounded_without_stopping_reader(self):
        self.write_source("""
            def read_items(ctx):
                for index in range(80):
                    ctx.emit(table='items',record={'id':str(index),'count':index})
        """)
        result = debug(self.connector, self.configuration, preview_limit=4)
        self.assertEqual(result["records_read"], 80)
        self.assertEqual(len(result["tables"][0]["records"]), 4)
        self.assertTrue(result["truncated"])

    def test_schema_type_error_includes_logs_and_partial_records(self):
        self.write_source("""
            def read_items(ctx):
                print('before-invalid-output')
                ctx.emit(table='items',record={'id':'ok','count':1})
                ctx.emit(table='items',record={'id':'bad','count':'not-integer'})
        """)
        with self.assertRaises(DebugError) as caught:
            debug(self.connector, self.configuration)
        self.assertIn("INTEGER", str(caught.exception))
        self.assertIn("before-invalid-output", caught.exception.log)
        self.assertEqual(caught.exception.result["records_read"], 1)

    def test_time_and_record_budgets_stop_execution(self):
        self.write_source("""
            def read_items(ctx):
                import time
                while True:
                    time.sleep(.05)
        """)
        with self.assertRaisesRegex(DebugError, "timed out"):
            debug(self.connector, self.configuration, timeout_seconds=.2)
        self.write_source("""
            def read_items(ctx):
                for index in range(100):
                    ctx.emit(table='items',record={'id':str(index),'count':index})
        """)
        with self.assertRaisesRegex(DebugError, "record limit"):
            debug(self.connector, self.configuration, max_records=3)

    def test_large_logs_are_drained_and_bounded(self):
        self.write_source("""
            def read_items(ctx):
                print('log-prefix-' + 'x' * 200000)
                print('log-tail')
                ctx.emit(table='items',record={'id':'1','count':1})
        """)
        result = debug(self.connector, self.configuration)
        self.assertLessEqual(len(result["log"]), 64 * 1024)
        self.assertIn("log-tail", result["log"])
        self.assertEqual(result["records_read"], 1)


if __name__ == "__main__":
    unittest.main()
