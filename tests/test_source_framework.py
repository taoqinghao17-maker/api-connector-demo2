import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from connector_demo.runtime.executor import ExecutionError, discover, load_job, run_sync


SOURCE_CODE = '''from pathlib import Path
from connector_demo.sdk import Source, Table

def event(config, value):
    with Path(config["events"]).open("a", encoding="utf-8") as handle:
        handle.write(value + "\\n")

class Client:
    def __init__(self, config):
        self.config = config
        event(config, "create")

    def close(self):
        event(self.config, "close")

def create_client(config):
    return Client(config)

def read_family(ctx):
    event(ctx.resources["api"].config, "family")
    if ctx.config.get("wrong_output"):
        ctx.emit(table="customers", record={"id": "unexpected", "count": 1})
    count = ctx.state.get("cursor", 0) + 1
    if "projects" in ctx.selected_tables:
        ctx.emit(table="projects", record={"id": "p1", "count": count})
    if "items" in ctx.selected_tables:
        ctx.emit(table="items", record={"id": "line1", "parent_id": "p1", "count": count})
    ctx.checkpoint({"cursor": count, "kind": "family"})

def read_customers(ctx):
    event(ctx.resources["api"].config, "customers")
    count = ctx.state.get("cursor", 0) + 1
    ctx.emit(table="customers", record={"id": "c1", "count": count})
    ctx.checkpoint({"cursor": count, "kind": "customers"})

source = Source(
    name="Framework acceptance",
    resources={"api": create_client},
    tables=[
        Table(name="projects", schema={"id": "STRING", "count": "INTEGER"},
              primary_key=["id"], sync_type="incremental", read=read_family),
        Table(name="items", schema={"id": "STRING", "parent_id": "STRING", "count": "INTEGER"},
              primary_key=["id"], sync_type="incremental", read=read_family),
        Table(name="customers", schema={"id": "STRING", "count": "INTEGER"},
              primary_key=["id"], sync_type="incremental", read=read_customers),
    ],
)
'''


class SourceFrameworkTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="source-framework-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.connector = self.directory / "connector.py"
        self.connector.write_text(SOURCE_CODE, encoding="utf-8")
        self.events_path = self.directory / "events.txt"
        self.configuration_path = self.directory / "configuration.json"
        self.configuration = {"events": str(self.events_path)}
        self.write_configuration()

    def write_configuration(self):
        self.configuration_path.write_text(json.dumps(self.configuration), encoding="utf-8")

    def job(self, selected):
        path = self.directory / "job.json"
        path.write_text(json.dumps({
            "sync_id": "framework-test",
            "connector": str(self.connector),
            "configuration": str(self.configuration_path),
            "selected_tables": selected,
            "destination": {"type": "sqlite", "path": "target.db"},
            "runtime": {"state_path": "runtime.db", "log_dir": "logs", "timeout_seconds": 10},
        }), encoding="utf-8")
        return load_job(path)

    def events(self):
        return self.events_path.read_text(encoding="utf-8").splitlines()

    def query(self, sql):
        with sqlite3.connect(self.directory / "target.db") as connection:
            return connection.execute(sql).fetchall()

    def test_discovery_reads_table_definitions_without_starting_resources(self):
        tables = discover(self.connector, self.configuration_path)

        self.assertEqual([table["table"] for table in tables], ["projects", "items", "customers"])
        self.assertTrue(all(table["sync_type"] == "incremental" for table in tables))
        self.assertFalse(self.events_path.exists())

    def test_shared_read_runs_once_and_emits_related_tables(self):
        result = run_sync(self.job(["projects", "items"]))

        self.assertEqual(self.events(), ["create", "family", "close"])
        self.assertEqual(result["records_submitted"], 2)
        self.assertEqual(self.query("SELECT id, count FROM projects"), [("p1", 1)])
        self.assertEqual(self.query("SELECT id, parent_id, count FROM items"), [("line1", "p1", 1)])
        self.assertEqual(self.query("SELECT name FROM sqlite_master WHERE name='customers'"), [])

    def test_independent_readers_receive_separate_state_and_reuse_one_resource(self):
        job = self.job(["items", "customers"])
        first = run_sync(job)
        second = run_sync(job)

        self.assertEqual(self.events(), ["create", "family", "customers", "close"] * 2)
        self.assertEqual(self.query("SELECT count FROM items"), [(2,)])
        self.assertEqual(self.query("SELECT count FROM customers"), [(2,)])
        self.assertEqual(self.query("SELECT name FROM sqlite_master WHERE name='projects'"), [])
        states = list(second["state"]["_read_states"].values())
        self.assertEqual(len(states), 2)
        self.assertEqual({state["kind"] for state in states}, {"family", "customers"})
        self.assertEqual({state["cursor"] for state in states}, {2})
        self.assertEqual({state["cursor"] for state in first["state"]["_read_states"].values()}, {1})

    def test_reader_cannot_write_another_readers_selected_table_and_resources_close(self):
        self.configuration["wrong_output"] = True
        self.write_configuration()

        with self.assertRaises(ExecutionError):
            run_sync(self.job(["projects", "customers"]))

        self.assertEqual(self.events(), ["create", "family", "close"])

    def test_changing_selected_outputs_does_not_reuse_another_outputs_cursor(self):
        run_sync(self.job(["projects"]))

        result = run_sync(self.job(["items"]))

        self.assertEqual(self.query("SELECT count FROM projects"), [(1,)])
        self.assertEqual(self.query("SELECT count FROM items"), [(1,)])
        self.assertEqual(len(result["state"]["_read_states"]), 2)


if __name__ == "__main__":
    unittest.main()
