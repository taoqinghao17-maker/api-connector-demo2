import copy
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from connector_demo.runtime.executor import ExecutionError
from connector_demo.web.catalog import Catalog
from connector_demo.web.server import APIError


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def read_state(state):
    return next(iter(state.get("_read_states", {}).values()), {})


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="connector-catalog-test-")
        self.addCleanup(self.temporary.cleanup)
        self.catalog = Catalog(PROJECT_ROOT, Path(self.temporary.name))
        self.addCleanup(self.catalog.close)
        bootstrap = self.catalog.bootstrap()
        self.source_id = bootstrap["sources"][0]["id"]
        self.tasks_id = bootstrap["sync_tables"][0]["id"]

    def run_table(self, table_id):
        started = self.catalog.start_table_run(table_id)
        self.assertEqual(started["status"], "running")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            run = self.catalog.run_detail(started["id"])
            if run["status"] != "running":
                return run
            time.sleep(0.03)
        self.fail(f"Catalog run {started['id']} did not finish")

    def assert_succeeded(self, run):
        self.assertEqual(run["status"], "succeeded", run.get("error"))
        self.assertIsNone(run["error"])

    def debug_and_publish(self, source_id):
        source = self.catalog.debug_source(source_id)
        self.assertEqual(source["debug"]["status"], "succeeded", source["debug"].get("error"))
        self.assertEqual(source["debug"]["revision"], source["revision"])
        published = self.catalog.publish_source(source_id)
        self.assertEqual(published["published"]["revision"], source["revision"])
        return published

    def test_new_sources_start_with_an_unimplemented_sdk_skeleton(self):
        original = self.catalog.source_detail(self.source_id)
        source = self.catalog.create_source({"name": "手写连接器"})
        self.assertEqual(source["configuration"], {})
        self.assertEqual(source["tables"], [])
        self.assertIn("source = Source(", source["code"])
        self.assertIn("class ItemsReader(HttpReader):", source["code"])
        self.assertIn("raise NotImplementedError", source["code"])
        self.assertNotIn("def _pages", source["code"])
        self.assertNotIn("demo-token", source["code"])
        with self.assertRaisesRegex(ExecutionError, "at least one Table"):
            self.catalog.discover_source(source["id"])
        unchanged = self.catalog.source_detail(self.source_id)
        self.assertEqual(unchanged["code"], original["code"])
        self.assertEqual(unchanged["revision"], original["revision"])

        example = self.catalog.create_source({"name": "显式选择示例", "template": "example"})
        self.assertIn("def next_page_token", example["code"])
        self.assertEqual(example["configuration"]["api_token"], "demo-token")
        self.assertEqual({item["table"] for item in self.catalog.discover_source(example["id"])["tables"]},
                         {"projects", "tasks"})
        self.assertIsNone(self.catalog.source_detail(example["id"])["published"])
        with self.assertRaises(APIError):
            self.catalog.create_table({"name": "未发布", "source_id": example["id"], "source_table": "projects"})
        self.debug_and_publish(example["id"])
        with self.assertRaises(APIError):
            self.catalog.create_source({"name": "无效模板", "template": "missing"})

    def test_sync_tables_have_independent_destinations_and_incremental_state(self):
        bootstrap = self.catalog.bootstrap()
        self.assertEqual(len(bootstrap["sources"]), 1)
        self.assertEqual(bootstrap["sources"][0]["name"], "项目管理 API")
        self.assertEqual(len(bootstrap["sync_tables"]), 1)
        self.assertEqual(bootstrap["sync_tables"][0]["source_table"], "tasks")
        self.assertEqual(bootstrap["active_runs"], [])
        self.assertEqual(self.catalog.table_data(self.tasks_id)["count"], 0)
        self.assertIsNone(self.catalog.table_detail(self.tasks_id)["last_success_at"])
        source = self.catalog.source_detail(self.source_id)
        self.assertIn("class ProjectsReader(HttpReader)", source["code"])
        self.assertEqual(source["configuration"], {"api_token": "demo-token"})
        self.assertEqual({table["table"]: table["sync_type"] for table in source["tables"]},
                         {"projects": "full_refresh", "tasks": "incremental"})
        self.assertEqual({table["table"] for table in source["tables"]}, {"projects", "tasks"})

        initial = self.run_table(self.tasks_id)

        self.assert_succeeded(initial)
        self.assertEqual(initial["summary"]["records_committed"], 9)
        tasks = self.catalog.table_data(self.tasks_id)
        self.assertEqual(tasks["count"], 9)
        self.assertIn("project_id", tasks["columns"])
        old_title = next(row["title"] for row in tasks["rows"] if row["id"] == "t1")
        task_detail = self.catalog.table_detail(self.tasks_id)
        self.assertEqual(task_detail["last_success_at"], initial["finished_at"])
        task_state = copy.deepcopy(task_detail["state"])
        self.assertIn("cursor", read_state(task_state)["tables"]["tasks"])

        projects = self.catalog.create_table({
            "name": "项目表", "source_id": self.source_id, "source_table": "projects",
        })
        self.assertEqual(projects["count"], 0)
        self.assertEqual(projects["state"], {})
        self.assertNotEqual(projects["destination"], task_detail["destination"])

        projects_run = self.run_table(projects["id"])

        self.assert_succeeded(projects_run)
        self.assertEqual(projects_run["summary"]["records_committed"], 3)
        self.assertNotEqual(projects_run["state_path"], initial["state_path"])
        self.assertEqual(self.catalog.table_data(projects["id"])["count"], 3)
        project_state = copy.deepcopy(self.catalog.table_detail(projects["id"])["state"])
        self.assertEqual(project_state, {})
        self.assertEqual(self.catalog.table_detail(self.tasks_id)["state"], task_state)
        for detail, excluded in ((task_detail, "projects"), (projects, "tasks")):
            with sqlite3.connect(detail["destination"]) as connection:
                self.assertEqual(connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (excluded,),
                ).fetchall(), [])

        self.assertEqual(self.catalog.mutate_source(self.source_id)["mutation"], 1)
        incremental = self.run_table(self.tasks_id)

        self.assert_succeeded(incremental)
        updated = self.catalog.table_data(self.tasks_id)
        self.assertEqual(updated["count"], 10)
        self.assertEqual(len({row["id"] for row in updated["rows"]}), 10)
        self.assertNotEqual(next(row["title"] for row in updated["rows"] if row["id"] == "t1"), old_title)
        self.assertGreater(
            read_state(self.catalog.table_detail(self.tasks_id)["state"])["tables"]["tasks"]["cursor"],
            read_state(task_state)["tables"]["tasks"]["cursor"],
        )
        self.assertEqual(self.catalog.table_detail(projects["id"])["state"], project_state)
        self.assertEqual(self.catalog.table_data(projects["id"])["count"], 3)
        self.assertEqual(len(self.catalog.list_runs(self.tasks_id)), 2)
        self.assertEqual(len(self.catalog.list_runs(projects["id"])), 1)
        self.assertEqual(len(self.catalog.list_runs()), 3)
        self.assertEqual(self.catalog.table_detail(self.tasks_id)["last_success_at"], incremental["finished_at"])

    def test_sync_table_description_edits_persist_without_changing_runtime_configuration(self):
        created = self.catalog.create_table({
            "name": "项目说明表", "description": "用于查看项目名称", "source_id": self.source_id,
            "source_table": "projects",
        })
        self.assertEqual(created["description"], "用于查看项目名称")
        self.assertEqual(created["last_edited_at"], created["created_at"])
        self.assertEqual(created["source_description"], self.catalog.source_detail(self.source_id)["description"])

        edited = self.catalog.save_table(created["id"], {"description": "已更新描述"})

        self.assertEqual(edited["name"], created["name"])
        self.assertEqual(edited["description"], "已更新描述")
        self.assertGreaterEqual(edited["last_edited_at"], created["last_edited_at"])
        for field in ("source_id", "source_table", "target_table", "destination", "revision", "state", "count"):
            self.assertEqual(edited[field], created[field])
        renamed = self.catalog.save_table(created["id"], {"name": "项目基本信息"})
        self.assertEqual(renamed["description"], "已更新描述")
        with self.assertRaises(APIError):
            self.catalog.save_table(created["id"], {"name": "不能保存", "description": "x" * 2001})
        self.assertEqual(self.catalog.table_detail(created["id"])["name"], "项目基本信息")
        stored = next(table for table in json.loads(self.catalog.tables_path.read_text(encoding="utf-8"))
                      if table["id"] == created["id"])
        self.assertEqual(stored["description"], "已更新描述")
        self.assertEqual(stored["last_edited_at"], renamed["last_edited_at"])

    def test_legacy_sync_table_metadata_defaults_are_loaded(self):
        table = self.catalog.sync_tables[self.tasks_id]
        table.pop("description")
        table.pop("last_edited_at")
        self.catalog._persist_tables()
        self.catalog.close()

        self.catalog = Catalog(PROJECT_ROOT, Path(self.temporary.name))
        self.addCleanup(self.catalog.close)

        detail = self.catalog.table_detail(self.tasks_id)
        self.assertEqual(detail["description"], "")
        self.assertEqual(detail["last_edited_at"], table["updated_at"])
        self.assertIsNone(detail["last_success_at"])

    def test_failed_partition_preserves_only_confirmed_state_then_recovers(self):
        table = self.catalog.create_table({
            "name": "故障恢复任务表", "source_id": self.source_id, "source_table": "tasks",
        })
        self.assertTrue(self.catalog.failure_source(self.source_id, True)["failure"])

        failed = self.run_table(table["id"])

        self.assertEqual(failed["status"], "failed")
        self.assertIsNone(self.catalog.table_detail(table["id"])["last_success_at"])
        self.assertTrue(failed["error"])
        self.assertEqual(read_state(self.catalog.table_detail(table["id"])["state"]), {})
        self.assertEqual(self.catalog.table_data(table["id"])["count"], 4)
        self.assertEqual(self.catalog.table_detail(self.tasks_id)["state"], {})
        self.assertEqual(self.catalog.table_data(self.tasks_id)["count"], 0)
        self.assertFalse(self.catalog.failure_source(self.source_id, False)["failure"])

        recovered = self.run_table(table["id"])

        self.assert_succeeded(recovered)
        self.assertEqual(self.catalog.table_detail(table["id"])["last_success_at"], recovered["finished_at"])
        data = self.catalog.table_data(table["id"])
        self.assertEqual(data["count"], 9)
        self.assertEqual(len({row["id"] for row in data["rows"]}), 9)
        self.assertIn("cursor", read_state(self.catalog.table_detail(table["id"])["state"])["tables"]["tasks"])
        self.assertEqual([run["status"] for run in self.catalog.list_runs(table["id"])], ["succeeded", "failed"])

    def test_data_source_discovery_and_reference_protected_deletion(self):
        with self.assertRaises(APIError) as referenced:
            self.catalog.delete_source(self.source_id)
        self.assertEqual(referenced.exception.status, 409)

        source = self.catalog.create_source({"name": "独立项目 API", "description": "测试连接", "template": "example"})
        self.assertEqual(source["tables"], [])
        discovered = self.catalog.discover_source(source["id"])
        self.assertEqual({table["table"] for table in discovered["tables"]}, {"projects", "tasks"})
        with self.assertRaises(APIError) as unpublished:
            self.catalog.create_table({"name": "未发布项目表", "source_id": source["id"], "source_table": "projects"})
        self.assertEqual(unpublished.exception.status, 400)
        self.debug_and_publish(source["id"])
        table = self.catalog.create_table({
            "name": "另一个项目表", "source_id": source["id"], "source_table": "projects",
        })
        with self.assertRaises(APIError) as referenced:
            self.catalog.delete_source(source["id"])
        self.assertEqual(referenced.exception.status, 409)
        self.assertEqual(self.catalog.source_detail(source["id"])["sync_table_count"], 1)

        self.catalog.delete_table(table["id"])
        self.catalog.delete_source(source["id"])

        bootstrap = self.catalog.bootstrap()
        self.assertEqual([source["id"] for source in bootstrap["sources"]], [self.source_id])
        self.assertEqual([table["id"] for table in bootstrap["sync_tables"]], [self.tasks_id])

    def test_code_and_configuration_drafts_preserve_published_targets_until_publish(self):
        self.assert_succeeded(self.run_table(self.tasks_id))
        self.catalog.mutate_source(self.source_id)
        for field in ("code", "configuration"):
            with self.subTest(changed_field=field):
                source = self.catalog.source_detail(self.source_id)
                previous = self.catalog.table_detail(self.tasks_id)
                self.assertTrue(read_state(previous["state"])["tables"]["tasks"]["cursor"])
                if field == "code":
                    payload = {"code": source["code"] + "\n"}
                else:
                    payload = {"configuration": {**source["configuration"], "page_size": 1}}

                saved = self.catalog.save_source(self.source_id, payload)

                self.assertNotEqual(saved["revision"], source["revision"])
                self.assertEqual(saved["tables"], source["tables"])
                self.assertEqual(saved["published"], source["published"])
                self.assertIsNone(saved["debug"])
                draft = self.catalog.table_detail(self.tasks_id)
                self.assertFalse(draft["needs_resync"])
                self.assertEqual(draft["destination"], previous["destination"])
                self.assertEqual(draft["state"], previous["state"])
                self.assertEqual(draft["count"], previous["count"])
                self.assertTrue(Path(previous["destination"]).is_file())
                with self.assertRaises(APIError) as untested:
                    self.catalog.publish_source(self.source_id)
                self.assertEqual(untested.exception.status, 400)

                running_published = self.run_table(self.tasks_id)
                self.assert_succeeded(running_published)
                self.assertEqual(running_published["revision"], source["published"]["revision"])
                self.assertEqual(running_published["destination"], previous["destination"])
                run_directory = self.catalog.workspace / "tables" / self.tasks_id / "runs" / running_published["id"]
                self.assertEqual((run_directory / "connector.py").read_text(encoding="utf-8"), source["code"])
                frozen_configuration = json.loads((run_directory / "configuration.json").read_text(encoding="utf-8"))
                for key, value in source["configuration"].items():
                    self.assertEqual(frozen_configuration[key], value)
                if field == "configuration":
                    self.assertNotIn("page_size", frozen_configuration)

                self.catalog.discover_source(self.source_id)
                before_debug = self.catalog.table_detail(self.tasks_id)
                self.assertEqual(before_debug["state"], running_published["summary"]["state"])
                self.debug_and_publish(self.source_id)
                fresh = self.catalog.table_detail(self.tasks_id)
                self.assertFalse(fresh["needs_resync"])
                self.assertEqual(fresh["destination"], previous["destination"])
                self.assertEqual(fresh["state"], before_debug["state"])
                self.assertEqual(fresh["count"], 10)
                self.assertTrue(Path(previous["destination"]).is_file())

                reloaded = self.run_table(self.tasks_id)

                self.assert_succeeded(reloaded)
                self.assertEqual(reloaded["initial_state"], before_debug["state"])
                rows = self.catalog.table_data(self.tasks_id)
                self.assertEqual(rows["count"], 10)
                self.assertEqual(len({row["id"] for row in rows["rows"]}), 10)
                self.assertFalse(self.catalog.table_detail(self.tasks_id)["needs_resync"])
                self.assertEqual(self.catalog.table_detail(self.tasks_id)["source_revision"], saved["revision"])


    def test_removed_source_table_keeps_snapshot_without_offering_a_reset(self):
        self.assert_succeeded(self.run_table(self.tasks_id))
        self.catalog.save_source(self.source_id, {"configuration": {}, "code":
            "from connector_demo.sdk import Source, Table\n"
            "def read(ctx): ctx.emit(table='other', record={'id': 1})\n"
            "source=Source(name='new', tables=[Table('other', {'id':'INTEGER'}, ['id'], 'full_refresh', read)])\n"})
        self.debug_and_publish(self.source_id)
        detail = self.catalog.table_detail(self.tasks_id)
        self.assertIn("tasks", detail["update_blocker"])
        self.assertFalse(detail["migration_required"])
        self.assertEqual(self.catalog.table_data(self.tasks_id)["count"], 9)
        for operation in (self.catalog.start_table_run, self.catalog.reinitialize_table):
            with self.assertRaisesRegex(APIError, "来源表"):
                operation(self.tasks_id)

    def test_ai_tools_and_manual_jobs_share_capacity_and_release_on_failure(self):
        self.catalog.MAX_ACTIVE_JOBS = 1
        other = self.catalog.create_source({"name": "AI 测试"})["id"]
        with self.assertRaisesRegex(RuntimeError, "tool failed"):
            with self.catalog.agent_operation(other):
                with self.assertRaises(APIError) as busy:
                    self.catalog.start_table_run(self.tasks_id)
                self.assertEqual(busy.exception.status, 429)
                raise RuntimeError("tool failed")
        self.assertFalse(self.catalog.source_detail(other)["busy"])
        self.assert_succeeded(self.run_table(self.tasks_id))

    def test_compatible_release_and_failed_rebuild_keep_last_good_data(self):
        first = self.run_table(self.tasks_id)
        self.assert_succeeded(first)
        self.catalog.save_source(self.source_id, {"batch_size": 25})
        self.debug_and_publish(self.source_id)
        self.assertFalse(self.catalog.table_detail(self.tasks_id)["needs_resync"])
        self.assertEqual(self.run_table(self.tasks_id)["initial_state"], first["summary"]["state"])
        code = self.catalog.source_detail(self.source_id)["code"]
        self.catalog.save_source(self.source_id, {"code": code + "\nMAPPING_VERSION = 2\n"})
        self.debug_and_publish(self.source_id)
        self.catalog.failure_source(self.source_id, True)
        failed = self.run_table(self.tasks_id)
        self.assertEqual(failed["status"], "failed")
        self.assertNotEqual(failed["destination"], first["destination"])
        info = self.catalog.table_detail(self.tasks_id)
        self.assertTrue(info["needs_resync"])
        self.assertEqual(info["destination"], first["destination"])
        self.assertEqual(info["count"], 9)
        self.catalog.failure_source(self.source_id, False)
        retry = self.run_table(self.tasks_id)
        self.assert_succeeded(retry)
        self.assertEqual(retry["destination"], failed["destination"])
        self.assertFalse(self.catalog.table_detail(self.tasks_id)["needs_resync"])

    def test_legacy_scope_reinitialization_and_key_rotation(self):
        from connector_demo.runtime.executor import run_sync

        code = """from connector_demo.sdk import Source, Table
def read(ctx):
    assert ctx.config["limit"] == 0 and ctx.config["flag"] is False and "removed" not in ctx.config
    for seq in ([8] if ctx.config["account"] == "A" else [3, 9]):
        if seq > ctx.state.get("last", 0):
            ctx.emit(table="events", record={"id": seq, "account": ctx.config["account"]})
            ctx.checkpoint({"last": seq})
source=Source(name="fixture", parameters={"account": {"type": "string", "required": True},
    "access": {"type": "secret"}, "limit": {"type": "integer", "default": 1},
    "flag": {"type": "boolean", "default": False}},
    tables=[Table(name="events", schema={"id":"INTEGER","account":"STRING"},
                  primary_key=["id"], sync_type="incremental", read=read)])
"""
        values = {"account": "B", "access": "us", "removed": 1, "limit": 0}
        sid = self.catalog.create_source({"name": "accounts", "code": code, "configuration": values})["id"]
        self.assertIsNone(self.catalog.sources[sid]["studio"].demo_thread)
        self.debug_and_publish(sid)
        tid = self.catalog.create_table({"name": "events", "source_table": "events", "source_id": sid})["id"]
        directory = self.catalog.workspace / "configurations"
        directory.mkdir(exist_ok=True)
        path = directory / "legacy.json"
        path.write_text(json.dumps(dict(account="A", flag=False, limit=0)))
        table = self.catalog.sync_tables[tid]
        table["configuration_id"] = "legacy"
        self.catalog._persist_tables()
        job = self.catalog._job(table)
        job["configuration"] = str(path)
        run_sync(job)
        self.catalog.close()
        self.catalog = Catalog(PROJECT_ROOT, Path(self.temporary.name))
        self.addCleanup(self.catalog.close)
        detail = self.catalog.table_detail(tid)
        self.assertTrue(detail["migration_required"])
        with self.assertRaises(APIError) as caught:
            self.catalog.start_table_run(tid)
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(APIError):
            self.catalog.reinitialize_table(tid, "stale")
        approved = self.catalog.reinitialize_table(tid, detail["source_revision"])
        self.assertTrue(approved["needs_resync"])
        self.assertEqual(self.catalog.table_data(tid)["rows"], [{"account": "A", "id": 8}])
        result = self.run_table(tid)
        self.assert_succeeded(result)
        self.assertEqual(result["initial_state"], {})
        self.assertNotEqual(result["destination"], detail["destination"])
        self.assertEqual([(row["account"], row["id"]) for row in self.catalog.table_data(tid)["rows"]],
                         [("B", 3), ("B", 9)])
        self.assertFalse(self.catalog.table_detail(tid)["needs_resync"])
        self.catalog.save_source(sid, {"configuration": {**values, "access": "updated"}})
        self.debug_and_publish(sid)
        self.assertEqual(self.run_table(tid)["initial_state"], result["summary"]["state"])
        self.catalog.save_source(sid, {"configuration": {**values, "account": "A"}})
        self.debug_and_publish(sid)
        self.assertTrue(self.catalog.table_detail(tid)["migration_required"])

    def test_stale_tabs_and_stale_debug_result_cannot_publish(self):
        draft = self.catalog.save_source(self.source_id, {"batch_size": 4})
        self.assertNotIn("validation_key", self.catalog.debug_source(self.source_id)["debug"])
        with self.assertRaises(APIError):
            self.catalog.save_source(self.source_id, {"expected_revision": "old", "batch_size": 6})
        with self.assertRaises(APIError):
            self.catalog.publish_source(self.source_id, "old")
        studio = self.catalog.sources[self.source_id]["studio"]
        studio.settings["batch_size"] = 5
        self.assertIsNone(self.catalog.source_detail(self.source_id)["debug"])
        with self.assertRaises(APIError):
            self.catalog.publish_source(self.source_id, draft["revision"])

    def test_integer_cursor_across_browser_boundary(self):
        from connector_demo.web.server import browser_values

        schema = {"columns": {"seq": "INTEGER"}, "incremental": {
            "cursor_type": "NUMERIC", "cursor_field": "seq", "start_position": 9007199254740995}}
        payload = browser_values(schema)["incremental"]
        self.assertEqual(payload["start_position"], "9007199254740995")
        table = {}
        self.catalog._set_start_position(table, schema, payload)
        self.assertEqual(table["start_position"], 9007199254740995)
        with self.assertRaises(APIError):
            self.catalog._set_start_position(table, schema, {"start_position": str(2**63)})


if __name__ == "__main__":
    unittest.main()
