import copy
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from connector_demo.web.catalog import Catalog
from connector_demo.web.server import APIError


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class MasterDetailCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="master-detail-catalog-")
        self.addCleanup(self.temporary.cleanup)
        self.catalog = Catalog(PROJECT_ROOT, Path(self.temporary.name))
        self.addCleanup(self.catalog.close)
        self.source = self.catalog.create_source({"name": "订单测试", "template": "orders"})
        self.source_id = self.source["id"]
        result = self.catalog.debug_source(self.source_id)
        self.assertEqual(result["debug"]["status"], "succeeded", result["debug"].get("error"))
        self.debug = result["debug"]
        self.catalog.publish_source(self.source_id)

    def create(self, mode="AS_SUBTABLE", tables=None, **extra):
        return self.catalog.create_tables({
            "source_id": self.source_id, "subtable_mode": mode,
            "tables": tables or [{"source_table": name, "name": name} for name in (
                ["orders"] if mode == "AS_JSON" else ["orders", "order_items", "order_payments"]
            )], **extra,
        })["tables"]

    def run_table(self, identifier):
        started = self.catalog.start_table_run(identifier)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            result = self.catalog.run_detail(started["id"])
            if result["status"] != "running":
                return result
            time.sleep(0.02)
        self.fail("主子同步超时")

    def test_debug_calls_real_post_with_body_and_previews_all_outputs_without_writes(self):
        self.assertEqual(self.debug["records_read"], 8)
        tables = {table["table"]: table for table in self.debug["tables"]}
        self.assertEqual([tables[name]["records_read"] for name in ("orders", "order_items", "order_payments")], [3, 3, 2])
        self.assertEqual(len(tables["orders"]["json_records"][0]["items"]), 2)
        studio = self.catalog.sources[self.source_id]["studio"]
        requests = studio.demo_server.request_log
        self.assertEqual(len(requests), 2)
        self.assertTrue(all(request["method"] == "POST" for request in requests))
        self.assertEqual(requests[0]["body"]["updated_since"], "2026-01-01T00:00:00Z")
        self.assertFalse(list(studio.workspace.glob("target-*.db")))
        published = self.catalog.source_detail(self.source_id)["published"]["tables"]
        self.assertTrue(all("json_records" not in table and "records" not in table for table in published))

    def test_split_group_reads_once_shares_state_database_and_run_history(self):
        tables = self.create()
        by_name = {table["source_table"]: table for table in tables}
        self.assertEqual(len({table["destination"] for table in tables}), 1)
        self.assertEqual(len({table["execution_group_id"] for table in tables}), 1)
        self.catalog.sources[self.source_id]["studio"].demo_server.request_log.clear()
        run = self.run_table(by_name["order_items"]["id"])
        self.assertEqual(run["status"], "succeeded", run.get("error"))
        self.assertEqual(run["summary"]["records_committed"], 8)
        self.assertEqual(len(self.catalog.sources[self.source_id]["studio"].demo_server.request_log), 2)
        self.assertEqual([self.catalog.table_data(by_name[name]["id"])["count"]
                          for name in ("orders", "order_items", "order_payments")], [3, 3, 2])
        states = [self.catalog.table_detail(table["id"])["state"] for table in tables]
        self.assertTrue(states[0])
        self.assertEqual(states[0], states[1])
        self.assertEqual(states[0], states[2])
        self.assertTrue(all(self.catalog.list_runs(table["id"])[0]["id"] == run["id"] for table in tables))
        detail = self.catalog.table_detail(by_name["order_items"]["id"])
        roles = {item["source_table"]: item["table_role"] for item in detail["related_tables"]}
        self.assertEqual(roles, {"orders": "MAIN", "order_items": "SUB", "order_payments": "SUB"})

    def test_json_mode_keeps_original_arrays_and_creates_no_child_tables(self):
        table = self.create("AS_JSON")[0]
        self.assertEqual(table["schema"]["columns"]["items"], "JSON")
        self.assertEqual(table["schema"]["columns"]["payments"], "JSON")
        result = self.run_table(table["id"])
        self.assertEqual(result["status"], "succeeded", result.get("error"))
        self.assertEqual(result["summary"]["records_committed"], 3)
        data = self.catalog.table_data(table["id"])
        first = next(row for row in data["rows"] if row["id"] == "O1001")
        items = json.loads(first["items"])
        self.assertEqual(len(items), 2)
        self.assertNotIn("order_id", items[0])
        with sqlite3.connect(table["destination"]) as connection:
            names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(names, {"orders"})

    def test_child_only_selection_adds_parent_and_ignores_unselected_sibling(self):
        tables = self.create(tables=[{"source_table": "order_items", "name": "商品明细"}])
        by_name = {table["source_table"]: table for table in tables}
        self.assertEqual(set(by_name), {"orders", "order_items"})
        self.assertEqual(by_name["order_items"]["parent_sync_table_id"], by_name["orders"]["id"])
        run = self.run_table(by_name["orders"]["id"])
        self.assertEqual(run["status"], "succeeded", run.get("error"))
        with sqlite3.connect(by_name["orders"]["destination"]) as connection:
            self.assertEqual(connection.execute("SELECT name FROM sqlite_master WHERE name='order_payments'").fetchall(), [])

    def test_incremental_updates_replace_reduced_and_empty_collections(self):
        tables = {table["source_table"]: table for table in self.create()}
        root = tables["orders"]["id"]
        child = tables["order_items"]["id"]
        self.assertEqual(self.run_table(root)["status"], "succeeded")
        self.catalog.mutate_source(self.source_id)
        self.assertEqual(self.run_table(child)["status"], "succeeded")
        self.assertEqual(self.catalog.table_data(child)["count"], 2)
        self.catalog.mutate_source(self.source_id)
        self.assertEqual(self.run_table(root)["status"], "succeeded")
        data = self.catalog.table_data(child)
        self.assertEqual(data["count"], 1)
        self.assertTrue(all(row["order_id"] != "O1001" for row in data["rows"]))
        self.assertEqual(self.run_table(root)["status"], "succeeded")
        self.assertEqual(self.catalog.table_data(child)["count"], 1)

    def test_invalid_nested_response_fails_without_advancing_confirmed_state(self):
        tables = {table["source_table"]: table for table in self.create()}
        root = tables["orders"]["id"]
        self.assertEqual(self.run_table(root)["status"], "succeeded")
        before = self.catalog.table_detail(root)["state"]
        studio = self.catalog.sources[self.source_id]["studio"]
        data = json.loads(studio.data_path.read_text(encoding="utf-8"))
        orders = json.loads((PROJECT_ROOT / "mock_api/orders.json").read_text(encoding="utf-8"))
        orders[0].update(updated_at="2026-02-01T00:00:00Z", items=None)
        data["orders"] = orders
        studio.data_path.write_text(json.dumps(data), encoding="utf-8")
        run = self.run_table(root)
        self.assertEqual(run["status"], "failed")
        self.assertIn("array", run["error"])
        self.assertEqual(self.catalog.table_detail(root)["state"], before)
        self.assertEqual(self.catalog.table_data(tables["order_items"]["id"])["count"], 3)

    def test_initial_position_is_inherited_and_independent_instances_are_isolated(self):
        tables = self.create(tables=[
            {"source_table": "orders", "name": "近期订单", "start_position": "2026-01-03T00:00:00Z"},
            {"source_table": "order_items", "name": "近期明细"},
        ])
        self.assertTrue(all(table["start_position"] == "2026-01-03T00:00:00Z" for table in tables))
        self.assertEqual(self.run_table(tables[0]["id"])["status"], "succeeded")
        self.assertEqual(self.catalog.table_data(tables[0]["id"])["count"], 2)
        other = self.create("AS_JSON")[0]
        self.assertNotEqual(other["destination"], tables[0]["destination"])
        self.assertEqual(other["state"], {})
        self.assertEqual(self.run_table(other["id"])["status"], "succeeded")
        self.assertEqual(self.catalog.table_data(other["id"])["count"], 3)

    def test_invalid_batch_is_atomic_and_main_deletion_requires_removing_children(self):
        before = copy.deepcopy(self.catalog.sync_tables)
        for entries, mode in (
            ([{"source_table": "orders", "name": "错误起点", "start_position": "yesterday"}], "AS_SUBTABLE"),
            ([{"source_table": "orders", "name": "重复"}, {"source_table": "order_items", "name": "重复"}], "AS_SUBTABLE"),
            ([{"source_table": "order_items", "name": "不拆子表"}], "AS_JSON"),
            ([{"source_table": "order_items", "name": "子表起点", "start_position": "2026-01-01T00:00:00Z"}], "AS_SUBTABLE"),
        ):
            with self.subTest(entries=entries), self.assertRaises(APIError):
                self.create(mode, entries)
            self.assertEqual(self.catalog.sync_tables, before)
        tables = {table["source_table"]: table for table in self.create()}
        with self.assertRaises(APIError):
            self.catalog.delete_table(tables["orders"]["id"])
        self.catalog.delete_table(tables["order_items"]["id"])
        self.catalog.delete_table(tables["order_payments"]["id"])
        self.catalog.delete_table(tables["orders"]["id"])


if __name__ == "__main__":
    unittest.main()
