import json
import tempfile
import time
import unittest
from pathlib import Path

from connector_demo.web.catalog import Catalog
from connector_demo.web.server import APIError


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CODE = '''from connector_demo.sdk import Source, Table

def read_orders(ctx):
    ctx.log.warning("opaque credential " + ctx.config["access"])
    if ctx.config["tenant"] == "fail":
        raise ValueError("failed credential " + ctx.config["access"])
    ctx.emit_nested(table="orders", record={"id": ctx.config["tenant"], "limit": ctx.config["limit"], "enabled": ctx.config["enabled"], "items": [{"value": "line"}]})

source = Source(name="Parameter fixture", parameters={
    "access": {"type": "secret", "label": "访问凭据", "required": True},
    "tenant": {"type": "string", "required": True},
    "limit": {"type": "integer", "default": 5},
    "enabled": {"type": "boolean", "default": False}
}, tables=[
    Table(name="orders", schema={"id": "STRING", "limit": "INTEGER", "enabled": "BOOLEAN"}, primary_key=["id"], sync_type="full_refresh", read=read_orders),
    Table(name="items", schema={"order_id": "STRING", "value": "STRING"}, primary_key=[], parent="orders", array_path=["items"], parent_key={"order_id": "id"}, collection_mode="replace")
])
'''


class SyncParameterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="sync-parameters-")
        self.addCleanup(self.temporary.cleanup)
        self.catalog = Catalog(PROJECT_ROOT, Path(self.temporary.name))
        self.addCleanup(lambda: self.catalog.close())
        self.source_id = self.catalog.create_source({"name": "Parameters"})["id"]
        self.debug_values = {"access": "synthetic-debug-credential", "tenant": "debug"}
        self.catalog.save_source(self.source_id, {"code": CODE, "configuration": self.debug_values})
        debug = self.catalog.debug_source(self.source_id)["debug"]
        self.assertEqual(debug["status"], "succeeded", debug.get("error"))
        self.catalog.publish_source(self.source_id)
        self.revision = self.catalog.sync_parameters(self.source_id)["revision"]

    def create(self, **extra):
        return self.catalog.create_tables({
            "source_id": self.source_id, "source_revision": self.revision,
            "tables": [{"source_table": "items", "name": "明细"}], **extra,
        })["tables"]

    def run_table(self, identifier):
        run = self.catalog.start_table_run(identifier)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = self.catalog.run_detail(run["id"])
            if result["status"] != "running":
                return result
            time.sleep(0.02)
        self.fail("Sync did not finish")

    def publish_values(self, values):
        self.catalog.save_source(self.source_id, {"configuration": values})
        result = self.catalog.debug_source(self.source_id)["debug"]
        self.assertEqual(result["status"], "succeeded", result.get("error"))
        self.catalog.publish_source(self.source_id)
        self.revision = self.catalog.sync_parameters(self.source_id)["revision"]

    def assert_group_values(self, tables, tenant, limit, enabled):
        child = next(table for table in tables if table["source_table"] == "items")
        parent = next(table for table in tables if table["source_table"] == "orders")
        run = self.run_table(child["id"])
        self.assertEqual(run["status"], "succeeded", run.get("error"))
        rows = self.catalog.table_data(parent["id"])["rows"]
        self.assertEqual([(row["id"], row["limit"], row["enabled"]) for row in rows], [(tenant, limit, enabled)])
        self.assertEqual(self.catalog.table_data(child["id"])["rows"][0]["order_id"], tenant)
        self.assertNotIn("synthetic-", run["logs"])
        self.assertIn("[REDACTED]", run["logs"])

    def test_metadata_exposes_only_published_definitions_and_rejects_stale_revision(self):
        metadata = self.catalog.sync_parameters(self.source_id)
        self.assertEqual(set(metadata), {"revision", "parameters"})
        self.assertEqual(metadata["parameters"]["access"]["type"], "secret")
        self.assertNotIn("synthetic-debug-credential", json.dumps(metadata))
        self.catalog.save_source(self.source_id, {"configuration": {**self.debug_values, "limit": 9}})
        self.assertEqual(self.catalog.sync_parameters(self.source_id), metadata)
        self.assertEqual(self.catalog.debug_source(self.source_id)["debug"]["status"], "succeeded")
        self.catalog.publish_source(self.source_id)
        with self.assertRaises(APIError) as caught:
            self.create()
        self.assertEqual(caught.exception.status, 409)

    def test_table_creation_rejects_connection_parameter_overrides_atomically(self):
        before = len(self.catalog.sync_tables)
        for values in [None, {}, {"access": "synthetic-override", "tenant": "other"}]:
            with self.subTest(values=values), self.assertRaisesRegex(APIError, "数据源中统一维护"):
                self.create(configuration=values)
        with self.assertRaisesRegex(APIError, "数据源中统一维护"):
            self.catalog.create_table({"source_id": self.source_id, "source_table": "orders",
                                       "name": "test", "configuration": {}})
        self.assertEqual(len(self.catalog.sync_tables), before)

    def test_multiple_table_groups_share_datasource_values_and_survive_restart(self):
        self.publish_values({"access": "synthetic-source-credential", "tenant": "shared", "limit": 0, "enabled": False})
        first, second = self.create(), self.create()
        for table in first + second:
            self.assertNotIn("configuration_id", self.catalog.sync_tables[table["id"]])
        serialized = json.dumps({"catalog": self.catalog.bootstrap(), "tables": first + second})
        self.assertNotIn("synthetic-source-credential", serialized)
        self.catalog.close()
        self.catalog = Catalog(PROJECT_ROOT, Path(self.temporary.name))
        self.assert_group_values(first, "shared", 0, 0)
        self.assert_group_values(second, "shared", 0, 0)

    def test_existing_tables_use_published_source_values_and_pick_up_changes_after_publish(self):
        tables = self.create()
        self.assert_group_values(tables, "debug", 5, 0)
        updated = {"access": "synthetic-updated-credential", "tenant": "updated", "limit": 3, "enabled": True}
        self.catalog.save_source(self.source_id, {"configuration": updated})
        self.assert_group_values(tables, "debug", 5, 0)
        self.assertEqual(self.catalog.debug_source(self.source_id)["debug"]["status"], "succeeded")
        self.catalog.publish_source(self.source_id)
        self.assert_group_values(tables, "updated", 3, 1)

    def test_legacy_table_parameter_files_do_not_override_the_datasource_or_block_sync(self):
        tables = self.create()
        directory = self.catalog.workspace / "configurations"
        directory.mkdir(exist_ok=True)
        path = directory / "legacy.json"
        path.write_text(json.dumps({"access": "synthetic-old-instance", "tenant": "legacy", "limit": 1, "enabled": True}))
        for table in tables:
            self.catalog.sync_tables[table["id"]].update(configuration_id="legacy", secret_parameter_names=["access"])
        self.assert_group_values(tables, "debug", 5, 0)
        path.unlink()
        self.assert_group_values(tables, "debug", 5, 0)

    def test_missing_and_invalid_source_values_fail_before_creating_or_running_tables(self):
        tables = self.create()
        publication = self.catalog.sources[self.source_id]["studio"].settings["published"]
        for value, message in [({}, "数据源中填写"), ({**self.debug_values, "limit": True}, "类型不正确")]:
            publication["configuration"] = value
            with self.subTest(value=value):
                with self.assertRaisesRegex(APIError, message):
                    self.create()
                with self.assertRaisesRegex(APIError, message):
                    self.catalog.start_table_run(tables[0]["id"])
                self.assertFalse(self.catalog.active_sources)

    def test_declared_source_secrets_are_redacted_from_errors_logs_and_history(self):
        tables = self.create()
        # The fixture deliberately fails for this tenant; install a published bad API response scenario.
        studio = self.catalog.sources[self.source_id]["studio"]
        studio.settings["published"]["configuration"] = {"access": "synthetic-arbitrary-access-credential", "tenant": "fail"}
        run = self.run_table(tables[0]["id"])
        self.assertEqual(run["status"], "failed")
        self.assertNotIn("synthetic-arbitrary-access-credential", json.dumps(run))
        self.assertNotIn("synthetic-arbitrary-access-credential", json.dumps(self.catalog.list_runs()))
        self.assertIn("[REDACTED]", run["error"])
        self.assertIn("[REDACTED]", run["logs"])
