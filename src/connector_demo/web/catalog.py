import copy
import json
import sqlite3
from contextlib import contextmanager
from tempfile import TemporaryDirectory
import threading
import uuid
from pathlib import Path

from connector_demo.runtime.dependencies import DependencyError, DependencyManager
from connector_demo.runtime.executor import run_sync
from connector_demo.sdk.catalog import resolve_catalog, validate_cursor_value
from connector_demo.sdk.messages import ProtocolError, json_snapshot

from .ai import AiError
from .configuration import normalize_configuration
from .publication import binding_for, data_binding, plan, validation_key
from .preview import read_preview
from .server import APIError, Studio, timestamp, write_json
from .templates import STARTER_CODE


class Catalog:
    validation_key = staticmethod(validation_key)
    MAX_ACTIVE_JOBS = 4

    def _check_capacity(self):
        if len(self.active_sources) + sum(bool(s["studio"].busy) for s in self.sources.values()) >= self.MAX_ACTIVE_JOBS:
            raise APIError(429, "本地正在执行的任务较多，请等待其他任务结束后重试。")

    @contextmanager
    def agent_operation(self, identifier):
        """Count executing tools, not model calls or time waiting for user input."""
        with self.lock:
            source = self._source(identifier)
            self._assert_source_idle(source)
            self._check_capacity()
            studio = source["studio"]
            studio.busy = True
        try:
            yield
        finally:
            with self.lock, studio.lock:
                studio.busy = False

    @staticmethod
    def _check_revision(studio, expected):
        if expected is not None and expected != studio.settings["revision"]:
            raise APIError(409, "连接器已在其他页面更新，请刷新后再操作。")

    def __init__(self, root: Path, workspace: Path):
        self.root = Path(root).resolve()
        self.workspace = Path(workspace).resolve() / "catalog"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.closing = False
        self.sources_path = self.workspace / "sources.json"
        self.tables_path = self.workspace / "sync_tables.json"
        self.history_path = self.workspace / "runs.json"
        self.sources = {}
        self.sync_tables = {}
        self.history = self._load(self.history_path, [])
        self.active_sources = {}
        self.active_tables = {}
        self.run_threads = {}
        self.cancel_events = {}
        for entry in self.history:
            if entry["status"] == "running":
                entry.update(status="failed", error="服务上次退出时同步尚未完成，请重新运行。", finished_at=timestamp())
        try:
            for metadata in self._load(self.sources_path, []):
                source = dict(metadata)
                source["studio"] = Studio(self.root, self.workspace / "sources" / source["id"])
                self.sources[source["id"]] = source
                studio = source["studio"]
                if "published" not in studio.settings:
                    studio.settings["published"] = self._publication(studio, legacy=True) if studio.settings["tables"] else None
                studio.settings.setdefault("debug", None)
                self._persist_publication(studio)
                studio._persist_settings()
            for table in self._load(self.tables_path, []):
                table.setdefault("description", "")
                table.setdefault("last_edited_at", table["updated_at"])
                self.sync_tables[table["id"]] = table
            self._restore_bindings()
            if not self.sources_path.exists():
                source = self._new_source("项目管理 API", "内置项目与任务 API，支持分页、父子调用和增量同步。")
                source["studio"].discover()
                source["studio"].settings["published"] = self._publication(source["studio"], legacy=True)
                self._persist_publication(source["studio"])
                source["studio"]._persist_settings()
                self._new_table("项目任务表", source, "tasks")
            self._persist_sources()
            self._persist_tables()
            self._persist_history()
        except Exception:
            self.close()
            raise

    @staticmethod
    def _load(path, default):
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default

    @staticmethod
    def _name(value):
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 120:
            raise APIError(400, "名称不能为空，且不能超过 120 字符。")
        return value.strip()

    @staticmethod
    def _description(value):
        if not isinstance(value, str) or len(value) > 2000:
            raise APIError(400, "描述需要是最多 2,000 字符的文本。")
        return value

    def _persist_sources(self):
        write_json(self.sources_path, [{key: value for key, value in source.items() if key != "studio"}
                                       for source in self.sources.values()])

    def _persist_tables(self):
        write_json(self.tables_path, list(self.sync_tables.values()))

    def _persist_history(self):
        write_json(self.history_path, self.history)

    def _assert_open(self):
        if self.closing:
            raise APIError(503, "服务正在关闭。")

    def _source(self, identifier):
        if not isinstance(identifier, str) or not identifier:
            raise APIError(400, "请选择有效的数据源。")
        source = self.sources.get(identifier)
        if source is None:
            raise APIError(404, "找不到这个数据源。")
        return source

    def _table(self, identifier):
        if not isinstance(identifier, str) or not identifier:
            raise APIError(400, "请选择有效的同步表。")
        table = self.sync_tables.get(identifier)
        if table is None:
            raise APIError(404, "找不到这张同步表。")
        return table

    def _assert_source_idle(self, source):
        self._assert_open()
        if source["id"] in self.active_sources:
            raise APIError(409, "这个数据源有同步任务正在运行，请等待任务结束。")
        with source["studio"].lock:
            source["studio"]._assert_idle()

    def _new_source(self, name, description, *, demo=True):
        identifier = uuid.uuid4().hex
        studio = Studio(self.root, self.workspace / "sources" / identifier, demo=demo)
        studio.settings["published"] = None
        studio.settings["debug"] = None
        source = {"id": identifier, "name": name, "description": description,
                  "created_at": timestamp(), "updated_at": timestamp(), "studio": studio}
        self.sources[identifier] = source
        return source

    @staticmethod
    def _publication(studio, legacy=False):
        artifact = {key: copy.deepcopy(studio.settings[key]) for key in (
            "revision", "code", "configuration", "selected_tables", "batch_size", "tables", "dependencies"
        )} | {"published_at": timestamp(), "legacy": legacy}

        if not legacy:
            result = studio.settings["debug"]
            artifact["parameters"] = copy.deepcopy(result["parameters"])
            artifact["configuration"] = normalize_configuration(artifact["parameters"], artifact["configuration"])
            artifact["sampled"] = bool(result.get("sampled"))
        binding_for(artifact)
        return artifact

    @staticmethod
    def _published_tables(source):
        return (source["studio"].settings.get("published") or {}).get("tables", [])

    def _published_parameters(self, source):
        studio = source["studio"]
        publication = studio.settings.get("published")
        if not publication:
            raise APIError(400, "连接器尚未发布，请先调试并发布。")
        if "parameters" not in publication:
            from connector_demo.runtime.executor import describe_parameters
            directory = studio.workspace / "published" / publication["revision"]
            publication["parameters"] = describe_parameters(
                directory / "connector.py",
                python_executable=(publication.get("dependencies") or {}).get("python_executable"),
                execution_policy={"allowed_origins": []},
            )
            studio._persist_settings()
        return publication["parameters"]

    def sync_parameters(self, identifier):
        with self.lock:
            source = self._source(identifier)
            self._assert_source_idle(source)
            parameters = self._published_parameters(source)
            return {"revision": source["studio"].settings["published"]["revision"],
                    "parameters": copy.deepcopy(parameters)}

    def _sync_configuration(self, source, payload):
        publication = source["studio"].settings.get("published")
        if not publication:
            raise APIError(400, "连接器尚未发布，请先调试并发布。")
        if "source_revision" in payload and payload["source_revision"] != publication["revision"]:
            raise APIError(409, "连接器已发布新版本，请重新选择来源连接。")
        if "configuration" in payload:
            raise APIError(400, "请在数据源中统一维护连接参数，同步表无需单独填写。")
        parameters = self._published_parameters(source)
        try:
            values = normalize_configuration(parameters, publication["configuration"])
        except ValueError as exc:
            raise APIError(400, str(exc)) from None
        return values, [name for name, definition in parameters.items() if definition.get("type") == "secret"]

    def _legacy_table_configuration(self, table):
        identifier = table.get("configuration_id")
        if identifier:
            path = self.workspace / "configurations" / (identifier + ".json")
            if not path.is_file():
                raise APIError(400, "同步表的连接参数文件不存在，请重新创建同步表并填写参数。")
            values = self._load(path, {})
            if not isinstance(values, dict):
                raise APIError(400, "同步表的连接参数文件无效，请重新创建同步表并填写参数。")
            return values
        return copy.deepcopy(self._source(table["source_id"])["studio"].settings["published"]["configuration"])

    @staticmethod
    def _persist_publication(studio):
        publication = studio.settings.get("published")
        if not publication:
            return
        directory = studio.workspace / "published" / publication["revision"]
        directory.mkdir(parents=True, exist_ok=True)
        code = directory / "connector.py"
        code.write_text(publication["code"], encoding="utf-8")
        code.chmod(0o600)
        write_json(directory / "configuration.json", studio._runtime_configuration(publication["configuration"], publication["code"]))
        write_json(directory / "dependencies.json", publication.get("dependencies"))

    def _new_table(self, name, source, source_table, description=""):
        known = {schema["table"] for schema in self._published_tables(source)}
        if not isinstance(source_table, str) or source_table not in known:
            raise APIError(400, "请先调试并发布连接器，再选择已发布的来源表。")
        identifier = uuid.uuid4().hex
        created_at = timestamp()
        table = {"id": identifier, "name": name, "description": description, "source_id": source["id"],
                 "source_table": source_table, "target_table": source_table,
                 "created_at": created_at, "updated_at": created_at, "last_edited_at": created_at,
                 "revision": source["studio"].settings["published"]["revision"]}
        table.update(data_binding=binding_for(source["studio"].settings["published"]), generation=table["revision"])
        self.sync_tables[identifier] = table
        return table

    def _group_tables(self, table):
        group = table.get("execution_group_id")
        return ([item for item in self.sync_tables.values()
                 if item.get("execution_group_id") == group and item["source_id"] == table["source_id"]]
                if group else [table])

    def _effective_schema(self, table):
        source = self._source(table["source_id"])
        canonical = self._published_tables(source)
        root = table.get("root_table", table["source_table"])
        modes = ({root: table.get("subtable_mode", "AS_SUBTABLE")}
                 if any(item["table"] == root and item.get("table_role") == "MAIN" for item in canonical) else {})
        schemas = resolve_catalog(canonical, modes)
        return next((schema for schema in schemas if schema["table"] == table["source_table"]), None)

    @staticmethod
    def _run_contains(run, identifier):
        return identifier in run.get("table_ids", [run["table_id"]])

    def _source_summary(self, source):
        studio = source["studio"]
        publication = studio.settings.get("published")
        tables = self._published_tables(source)
        return {"id": source["id"], "name": source["name"], "description": source["description"],
                "created_at": source["created_at"], "updated_at": source["updated_at"],
                "revision": studio.settings["revision"], "tables": copy.deepcopy(tables),
                "table_count": len(tables),
                "published": {key: copy.deepcopy(publication[key]) for key in ("revision", "published_at", "tables")} if publication else None,
                "sync_table_count": sum(table["source_id"] == source["id"] for table in self.sync_tables.values()),
                "active_run": self.active_sources.get(source["id"]), "busy": studio.busy,
                "demo": {"base_url": studio.demo_url,
                         "failure": bool(studio.demo_server and studio.demo_server.fail_project), "mutation": studio.settings["mutation"]}}

    def _restore_bindings(self):
        """Upgrade saved instances without using a different account's cursor or target."""
        for table in self.sync_tables.values():
            source = self._source(table["source_id"])
            artifact = source["studio"].settings.get("published")
            if not artifact:
                continue
            table.setdefault("generation", table["revision"])
            if "data_binding" not in table:
                table["data_binding"] = binding_for(artifact)
                if table["revision"] != artifact["revision"]:
                    table["legacy_scope_unknown"] = True
            if table.get("configuration_id"):
                try:
                    old_config = self._legacy_table_configuration(table)
                    old = data_binding(artifact, old_config)
                    table["legacy_scope_unknown"] = bool(table.get("legacy_scope_unknown")
                                                         or old["scope"] != binding_for(artifact)["scope"])
                except (ValueError, OSError, APIError):
                    table["legacy_scope_unknown"] = True

    def _update_blocker(self, table):
        """Report incompatible source changes before offering a scope reset."""
        group = self._group_tables(table)
        for member in group:
            schema = self._effective_schema(member)
            if not schema:
                return (f"当前发布版已不包含来源表「{member['source_table']}」。"
                        "请在连接器中恢复该表并发布，或按新来源创建同步表。原数据仍可查看。")
            parent = self.sync_tables.get(member.get("parent_sync_table_id"))
            if (member.get("root_table", member["source_table"]) != schema.get("root_table", schema["table"])
                    or schema.get("parent") != (parent["source_table"] if parent else None)
                    or (parent and parent not in group)):
                return "当前发布版改变了主子表关系，请按新的关联关系重新创建同步表组。原数据仍可查看。"
        return None

    def _plan(self, table):
        group = self._group_tables(table)
        root = next((t for t in group if not t.get("parent_sync_table_id")), table)
        publication = self._source(root["source_id"])["studio"].settings["published"]
        target, confirm, rebuild = plan(root, publication)
        if any(t.get("legacy_scope_unknown") for t in group) and not root.get("approved_revision") == publication["revision"]:
            target, confirm, rebuild = publication["revision"], True, True
        if confirm:
            visible = root.get("generation", root["revision"])
            path = self.workspace / "tables" / root.get("execution_group_id", root["id"])
            has_data = (path / f"target-{visible}.db").exists() or bool(self._state_for_job({
                "state_path": str(path / "runtime.db"),
                "sync_id": f"table_{root.get('execution_group_id', root['id'])}_{visible}",
            }))
            schema = next((t for t in publication["tables"] if t["table"] == root["source_table"]), {})
            confirm = has_data and schema.get("sync_mode", schema.get("sync_type")) != "full_refresh"
            if not has_data:
                rebuild = False
            if target == visible and has_data:
                target = "fresh-" + publication["revision"]
        return target, confirm, rebuild

    def reinitialize_table(self, identifier, expected_revision=None):
        with self.lock:
            table = self._table(identifier)
            source = self._source(table["source_id"])
            self._assert_source_idle(source)
            revision = source["studio"].settings["published"]["revision"]
            if expected_revision is not None and expected_revision != revision:
                raise APIError(409, "来源已发布新版本，请刷新后重新确认。")
            blocker = self._update_blocker(table)
            if blocker:
                raise APIError(409, blocker)
            if not self._plan(table)[1]:
                raise APIError(409, "当前同步表无需重新初始化。")
            generation = uuid.uuid4().hex
            for member in self._group_tables(table):
                member.update(approved_revision=revision, pending_generation=generation)
            self._persist_tables()
            return self.table_detail(identifier)

    def _job(self, table, *, visible=False):
        source = self._source(table["source_id"])
        job = copy.deepcopy(source["studio"]._job())
        group = self._group_tables(table)
        owner = table.get("execution_group_id", table["id"])
        directory = self.workspace / "tables" / owner
        publication = source["studio"].settings.get("published")
        if not publication:
            raise APIError(400, "连接器尚未发布，请先调试并发布。")
        revision = publication["revision"]
        generation = table.get("generation", table["revision"]) if visible else self._plan(table)[0]
        source_directory = source["studio"].workspace / "published" / revision
        job.update(connector=str(source_directory / "connector.py"),
                   configuration=str(source_directory / "configuration.json"),
                   python_executable=(publication.get("dependencies") or {}).get("python_executable"))
        job["destination"]["batch_size"] = publication["batch_size"]
        job.update(sync_id=f"table_{owner}_{generation}", selected_tables=[item["source_table"] for item in group],
                   state_path=str(directory / "runtime.db"), log_dir=str(directory / "logs"))
        root = next((item for item in group if not item.get("parent_sync_table_id")), table)
        job["initial_positions"] = ({root["source_table"]: root["start_position"]}
                                    if "start_position" in root else {})
        job["output_modes"] = ({root["source_table"]: root.get("subtable_mode", "AS_SUBTABLE")}
                               if any(item["table"] == root["source_table"] and item.get("table_role") == "MAIN"
                                      for item in self._published_tables(source)) else {})
        job["destination"]["path"] = str(directory / f"target-{generation}.db")
        return job

    @staticmethod
    def _state_for_job(job):
        path = Path(job["state_path"])
        if not path.is_file():
            return {}
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5) as connection:
            ready = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_states'").fetchone()
            if not ready:
                return {}
            row = connection.execute("SELECT state_json FROM sync_states WHERE sync_id = ?", (job["sync_id"],)).fetchone()
        return json.loads(row[0]) if row else {}

    def _table_summary(self, table):
        source = self._source(table["source_id"])
        latest = next((run for run in reversed(self.history) if self._run_contains(run, table["id"])), None)
        last_success = next((run for run in reversed(self.history)
                             if self._run_contains(run, table["id"]) and run["status"] == "succeeded"), None)
        revision = source["studio"].settings["published"]["revision"]
        schema = self._effective_schema(table)
        related = [{"id": item["id"], "name": item["name"], "source_table": item["source_table"],
                    "table_role": (self._effective_schema(item) or {}).get("table_role", "NORMAL")}
                   for item in self._group_tables(table)]
        job = self._job(table, visible=True)
        blocker = self._update_blocker(table)
        _, confirm, rebuild = self._plan(table) if not blocker else (None, False, False)
        public_table = {key: copy.deepcopy(value) for key, value in table.items()
                        if key not in {"configuration_id", "secret_parameter_names", "data_binding",
                                       "approved_revision", "pending_generation", "legacy_scope_unknown", "generation"}}
        return {**public_table, "source_name": source["name"], "source_description": source["description"],
                "table_role": (schema or {}).get("table_role", "NORMAL"), "related_tables": related,
                "status": latest["status"] if latest else "not_run", "latest_run": copy.deepcopy(latest),
                "last_success_at": last_success["finished_at"] if last_success else None,
                "active_run": self.active_tables.get(table["id"]),
                "count": read_preview(job["destination"]["path"], table["target_table"], count_only=True)["count"],
                "state": self._state_for_job(job), "source_revision": revision,
                "needs_resync": rebuild, "migration_required": confirm, "update_blocker": blocker}

    def bootstrap(self):
        with self.lock:
            return json_snapshot({"sources": [self._source_summary(source) for source in self.sources.values()],
                                  "sync_tables": [self._table_summary(table) for table in self.sync_tables.values()],
                                  "active_runs": [copy.deepcopy(run) for run in self.history if run["status"] == "running"]})

    def source_detail(self, identifier):
        with self.lock:
            source = self._source(identifier)
            studio = source["studio"]
            result = studio.settings.get("debug")
            if result and result.get("status") == "succeeded" and result.get("validation_key") != validation_key(studio):
                result = None
            debug = self._redact_debug(studio, result)
            if debug:
                debug.pop("validation_key", None)
                debug.pop("parameters", None)
            return {**studio.bootstrap(), **self._source_summary(source), "debug": debug}

    @staticmethod
    def _ai_redactor(settings):
        secrets = set()

        def collect(value, sensitive=False):
            if isinstance(value, dict):
                for key, item in value.items():
                    normalized = str(key).lower().replace("_", "").replace("-", "")
                    hidden = sensitive or any(part in normalized for part in (
                        "token", "secret", "password", "credential", "authorization",
                        "apikey", "accesskey", "privatekey",
                    ))
                    collect(item, hidden)
            elif isinstance(value, list):
                for item in value:
                    collect(item, sensitive)
            elif sensitive and isinstance(value, str) and value:
                secrets.add(value)

        collect(settings.get("configuration", {}))
        collect((settings.get("published") or {}).get("configuration", {}))

        def redact(value):
            if isinstance(value, str):
                for secret in sorted(secrets, key=len, reverse=True):
                    value = value.replace(secret, "[REDACTED]")
                return value
            if isinstance(value, list):
                return [redact(item) for item in value]
            if isinstance(value, dict):
                return {key: redact(item) for key, item in value.items()}
            return value

        return redact

    def _ai_context(self, identifier):
        with self.lock:
            self._assert_open()
            studio = self._source(identifier)["studio"]
            with studio.lock:
                settings = copy.deepcopy(studio.settings)
            return studio.workspace, settings, self._ai_redactor(settings)

    def ai_history(self, identifier, service):
        workspace, settings, redact = self._ai_context(identifier)
        return self._ai_call(service.history, workspace, redact)

    @staticmethod
    def _ai_call(method, workspace, redact, *arguments):
        try:
            return redact(method(workspace, *arguments))
        except AiError as error:
            raise APIError(error.status, redact(str(error))) from None

    def ai_chat(self, identifier, service, payload):
        workspace, settings, redact = self._ai_context(identifier)
        message = payload.get("message")
        code = payload.get("code", settings["code"])
        if not isinstance(message, str) or not message.strip():
            raise APIError(400, "请输入要交给数灵的需求或 API 文档。")
        if not isinstance(code, str):
            raise APIError(400, "连接器代码必须是文本。")
        return self._ai_call(service.chat, workspace, redact, redact(message), redact(code))

    def ai_reset(self, identifier, service):
        workspace, settings, redact = self._ai_context(identifier)
        return self._ai_call(service.reset, workspace, redact)

    @staticmethod
    def _redact_debug(studio, result):
        if result is None:
            return None
        # Only redact presentation fields. Short values must not alter status, IDs or schemas.
        result = copy.deepcopy(result)
        params = result.get("parameters") or {}
        values = studio.settings["configuration"]
        secrets = [values[k] for k, spec in params.items() if spec.get("type") == "secret"
                   and isinstance(values.get(k), str) and values[k]]

        def scrub(value):
            if isinstance(value, str):
                value = studio._redact(value)
                for secret in secrets:
                    value = value.replace(secret, "[REDACTED]")
            elif isinstance(value, dict):
                return {k: scrub(v) for k, v in value.items()}
            elif isinstance(value, list):
                return [scrub(v) for v in value]
            return value

        for key in ("error", "log"):
            if key in result:
                result[key] = scrub(result[key])
        for table in result.get("tables", []):
            for key in ("records", "json_records"):
                if key in table:
                    table[key] = scrub(table[key])
        return result

    def debug_parameters(self, identifier):
        with self.lock:
            source = self._source(identifier)
            self._assert_source_idle(source)
            self._check_capacity()
            studio = source["studio"]
            revision = studio.settings["revision"]
            job = studio._job()
            configuration = copy.deepcopy(studio.settings["configuration"])
            studio.busy = True
        try:
            from connector_demo.runtime.executor import describe_parameters

            parameters = describe_parameters(job["connector"], python_executable=job.get("python_executable"))
            return {"revision": revision, "parameters": parameters, "configuration": configuration}
        except Exception as error:
            raise APIError(400, "无法读取连接器参数声明：" + studio._redact(str(error))) from error
        finally:
            with studio.lock:
                studio.busy = False

    def debug_source(self, identifier):
        with self.lock:
            source = self._source(identifier)
            self._assert_source_idle(source)
            studio = source["studio"]
            self._check_capacity()
            studio.busy = True
            revision = studio.settings["revision"]
            job = studio._job()
        try:
            from connector_demo.runtime.executor import debug, DebugError, describe_parameters

            parameters = {}
            try:
                parameters = describe_parameters(job["connector"], python_executable=job.get("python_executable"),
                                                 execution_policy={"allowed_origins": []})
                values = normalize_configuration(parameters, studio.settings["configuration"])
                with TemporaryDirectory(dir=studio.workspace) as tmp:
                    path = Path(tmp) / "configuration.json"
                    write_json(path, studio._runtime_configuration(values))
                    result = debug(job["connector"], str(path), python_executable=job.get("python_executable"))
                result.update(status="succeeded", error=None, validation_key=validation_key(studio))
            except DebugError as error:
                result = dict(error.result)
                result.update(status="failed", error=str(error))
            except Exception as error:
                result = {"status": "failed", "error": str(error), "log": "", "tables": [], "records_read": 0}
            result.update(id=uuid.uuid4().hex, revision=revision, finished_at=timestamp(), parameters=parameters)
            with self.lock, studio.lock:
                studio.settings["debug"] = self._redact_debug(studio, result)
                studio._persist_settings()
                source["updated_at"] = timestamp()
                self._persist_sources()
                studio.busy = False
            return self.source_detail(identifier)
        finally:
            with studio.lock:
                studio.busy = False

    def publish_source(self, identifier, expected_revision=None):
        with self.lock:
            source = self._source(identifier)
            self._assert_source_idle(source)
            studio = source["studio"]
            self._check_revision(studio, expected_revision)
            result = studio.settings.get("debug") or {}
            if (result.get("status") != "succeeded" or result.get("revision") != studio.settings["revision"]
                    or result.get("validation_key") != validation_key(studio)):
                raise APIError(400, "请先成功调试当前代码、参数和依赖版本，再发布。")
            previous = copy.deepcopy(studio.settings)
            try:
                studio.settings["tables"] = [{key: copy.deepcopy(value) for key, value in table.items()
                                              if key not in {"records", "records_read", "json_records", "sampled", "preview_truncated"}} for table in result["tables"]]
                known = {table["table"] for table in studio.settings["tables"]}
                studio.settings["selected_tables"] = [table for table in studio.settings["selected_tables"] if table in known] or sorted(known)
                studio.settings["published"] = self._publication(studio)
                self._persist_publication(studio)
                studio._persist_settings()
            except Exception:
                studio.settings = previous
                studio._persist_settings()
                raise
            source["updated_at"] = timestamp()
            self._persist_sources()
            return self.source_detail(identifier)

    def create_source(self, payload):
        name = self._name(payload.get("name"))
        description = self._description(payload.get("description", ""))
        template = payload.get("template", "blank")
        if template not in ("blank", "example", "orders"):
            raise APIError(400, "请选择空白 SDK 骨架、项目 API 示例或订单主子表 API 示例。")
        with self.lock:
            self._assert_open()
            source = self._new_source(name, description, demo=template in ("example", "orders"))
            try:
                studio = source["studio"]
                example = template == "example"
                orders = template == "orders"
                default_code = ((self.root / "examples/orders_connector.py").read_text(encoding="utf-8")
                                if orders else studio.settings["code"] if example else STARTER_CODE)
                studio.save({"code": payload.get("code", default_code),
                             "configuration": payload.get("configuration", studio.settings["configuration"] if example or orders else {}),
                             "selected_tables": payload.get("selected_tables", ["orders", "order_items", "order_payments"]
                                                            if orders else ["projects", "tasks"] if example else ["items"]),
                             "batch_size": payload.get("batch_size", studio.settings["batch_size"])})
                self._persist_sources()
                return self.source_detail(source["id"])
            except Exception:
                self.sources.pop(source["id"], None)
                studio.close()
                raise

    def save_source(self, identifier, payload):
        with self.lock:
            source = self._source(identifier)
            self._assert_source_idle(source)
            name = self._name(payload.get("name", source["name"]))
            description = self._description(payload.get("description", source["description"]))
            studio = source["studio"]
            self._check_revision(studio, payload.get("expected_revision"))
            fields = ("code", "configuration", "selected_tables", "batch_size")
            if any(field in payload for field in fields):
                studio.save({field: payload.get(field, studio.settings[field]) for field in fields})
            source.update(name=name, description=description, updated_at=timestamp())
            self._persist_sources()
            return self.source_detail(identifier)

    def discover_source(self, identifier):
        with self.lock:
            source = self._source(identifier)
            self._assert_source_idle(source)
            self._check_capacity()
            studio = source["studio"]
            studio.busy = True
        try:
            from connector_demo.runtime.executor import discover

            job = studio._job()
            tables = discover(job["connector"], job["configuration"],
                              python_executable=job.get("python_executable"))
            with self.lock, studio.lock:
                studio.settings["tables"] = tables
                known = {table["table"] for table in tables}
                selected = [name for name in studio.settings["selected_tables"] if name in known]
                studio.settings["selected_tables"] = selected or [tables[0]["table"]]
                studio._persist_settings()
                source["updated_at"] = timestamp()
                self._persist_sources()
                return {"tables": copy.deepcopy(tables), "selected_tables": list(studio.settings["selected_tables"])}
        finally:
            with studio.lock:
                studio.busy = False

    def install_dependencies(self, identifier, payload):
        with self.lock:
            source = self._source(identifier)
            self._assert_source_idle(source)
            studio = source["studio"]
            studio.busy = True
            previous = copy.deepcopy(studio.settings.get("dependencies"))
        try:
            manifest = DependencyManager(studio.workspace).build(
                previous, payload.get("uploads", []), remove_filenames=payload.get("remove", []),
            )
            with self.lock, studio.lock:
                settings_before = copy.deepcopy(studio.settings)
                try:
                    studio.settings.update(dependencies=manifest, revision=uuid.uuid4().hex, tables=[], debug=None)
                    studio._persist_settings()
                except Exception:
                    studio.settings = settings_before
                    studio._persist_settings()
                    raise
                source["updated_at"] = timestamp()
                self._persist_sources()
                studio.busy = False
            return self.source_detail(identifier)
        except DependencyError as error:
            raise APIError(400, str(error), log=studio._redact(error.log)) from error
        finally:
            with studio.lock:
                studio.busy = False

    def delete_source(self, identifier):
        with self.lock:
            source = self._source(identifier)
            self._assert_source_idle(source)
            if any(table["source_id"] == identifier for table in self.sync_tables.values()):
                raise APIError(409, "这个数据源仍被同步表引用，请先删除关联同步表。")
            self.sources.pop(identifier)
            self._persist_sources()
        source["studio"].close()
        return {"deleted": identifier}

    def create_table(self, payload):
        source = self._source(payload.get("source_id"))
        definition = next((item for item in self._published_tables(source)
                           if item["table"] == payload.get("source_table")), {})
        if definition.get("table_role") in {"MAIN", "SUB"} or definition.get("parent"):
            result = self.create_tables({**payload, "source_id": source["id"], "tables": [payload],
                                         "subtable_mode": payload.get("subtable_mode", "AS_SUBTABLE")})
            return next(item for item in result["tables"] if item["source_table"] == payload["source_table"])
        name = self._name(payload.get("name"))
        description = self._description(payload.get("description", ""))
        with self.lock:
            self._assert_open()
            source = self._source(payload.get("source_id"))
            self._assert_source_idle(source)
            self._sync_configuration(source, payload)
            initial = {}
            self._set_start_position(initial, definition, payload)
            table = None
            try:
                table = self._new_table(name, source, payload.get("source_table"), description)
                table.update(initial)
                self._persist_tables()
            except Exception:
                if table:
                    self.sync_tables.pop(table["id"], None)
                raise
            return self.table_detail(table["id"])

    @staticmethod
    def _set_start_position(table, schema, payload):
        incremental = schema.get("incremental")
        if not incremental:
            if "start_position" in payload:
                raise APIError(400, "这张表没有声明标准增量游标，不能设置初始位置。")
            return
        value = payload.get("start_position", incremental.get("start_position"))
        if value is None:
            return
        try:
            if (incremental["cursor_type"] == "NUMERIC" and isinstance(value, str)
                    and schema["columns"].get(incremental.get("cursor_field")) == "INTEGER"):
                if not (value.isascii() and value.removeprefix("-").isdigit() and len(value) <= 20):
                    raise APIError(400, "初始位置必须是十进制整数。")
                value = int(value)
                if not -(2**63) <= value < 2**63:
                    raise APIError(400, "初始位置超出 64 位整数范围。")
            validate_cursor_value(value, incremental, "初始位置")
        except ProtocolError as error:
            raise APIError(400, str(error)) from error
        table["start_position"] = value

    def create_tables(self, payload):
        with self.lock:
            self._assert_open()
            source = self._source(payload.get("source_id"))
            self._assert_source_idle(source)
            self._sync_configuration(source, payload)
            entries = payload.get("tables")
            if not isinstance(entries, list) or not entries or any(not isinstance(item, dict) for item in entries):
                raise APIError(400, "请选择至少一张来源表。")
            mode = payload.get("subtable_mode", "AS_SUBTABLE")
            if mode not in {"AS_JSON", "AS_SUBTABLE"}:
                raise APIError(400, "请选择保留 JSON 或拆分子表。")
            definitions = {item["table"]: item for item in self._published_tables(source)}
            requested = {}
            for item in entries:
                name = item.get("source_table")
                if not isinstance(name, str) or name not in definitions:
                    raise APIError(400, "请先调试并发布连接器，再选择已发布的来源表。")
                if name in requested:
                    raise APIError(400, "一次创建不能重复选择相同来源表。")
                requested[name] = dict(item)
            for name in list(requested):
                parent = definitions[name].get("parent")
                if parent:
                    if mode == "AS_JSON":
                        raise APIError(400, "保留 JSON 时不能单独创建子表，请选择主表。")
                    requested.setdefault(parent, {"source_table": parent, "name": parent + "_同步表"})
            for item in requested.values():
                item["name"] = self._name(item.get("name"))
                item["description"] = self._description(item.get("description", ""))
            names = [item["name"].casefold() for item in requested.values()]
            if len(names) != len(set(names)):
                raise APIError(400, "本次创建的同步表名称不能重复。")
            before = copy.deepcopy(self.sync_tables)
            created = {}
            try:
                for name in definitions:
                    if name not in requested:
                        continue
                    item = requested[name]
                    schema = definitions[name]
                    table = self._new_table(item["name"], source, name, item["description"])
                    table.update(subtable_mode=mode, root_table=schema.get("root_table", name))
                    if not schema.get("parent"):
                        self._set_start_position(table, schema, item)
                    elif "start_position" in item:
                        raise APIError(400, "子表继承主表的初始位置，不能单独设置。")
                    created[name] = table
                for name, table in created.items():
                    root_name = definitions[name].get("root_table", name)
                    root = created[root_name]
                    if definitions[name].get("table_role") in {"MAIN", "SUB"}:
                        table["execution_group_id"] = root["id"]
                    parent_name = definitions[name].get("parent")
                    if parent_name:
                        table["parent_sync_table_id"] = created[parent_name]["id"]
                        if "start_position" in root:
                            table["start_position"] = root["start_position"]
                self._persist_tables()
            except Exception:
                self.sync_tables = before
                raise
            return {"tables": [self.table_detail(table["id"]) for table in created.values()]}

    def save_table(self, identifier, payload):
        with self.lock:
            self._assert_open()
            table = self._table(identifier)
            if identifier in self.active_tables:
                raise APIError(409, "同步表正在运行，请等待任务结束。")
            name = self._name(payload.get("name", table["name"]))
            description = self._description(payload.get("description", table["description"]))
            edited_at = timestamp()
            table.update(name=name, description=description, updated_at=edited_at, last_edited_at=edited_at)
            self._persist_tables()
            return self.table_detail(identifier)

    def delete_table(self, identifier):
        with self.lock:
            self._assert_open()
            self._table(identifier)
            if identifier in self.active_tables:
                raise APIError(409, "同步表正在运行，请等待任务结束。")
            if any(item.get("parent_sync_table_id") == identifier for item in self.sync_tables.values()):
                raise APIError(409, "这张主表仍有子表依赖，请先删除子表。")
            self.sync_tables.pop(identifier)
            self._persist_tables()
            return {"deleted": identifier}

    def table_detail(self, identifier):
        with self.lock:
            table = self._table(identifier)
            source = self._source(table["source_id"])
            schema = self._effective_schema(table)
            return {**self._table_summary(table), "schema": copy.deepcopy(schema),
                    "destination": self._job(table, visible=True)["destination"]["path"]}

    def start_table_run(self, identifier):
        with self.lock:
            table = self._table(identifier)
            source = self._source(table["source_id"])
            self._assert_source_idle(source)
            publication = source["studio"].settings.get("published")
            blocker = self._update_blocker(table)
            if blocker:
                raise APIError(400, blocker)
            studio = source["studio"]
            configuration, secret_names = self._sync_configuration(source, {})
            self._check_capacity()
            generation, confirm, _ = self._plan(table)
            if confirm:
                raise APIError(409, "数据范围可能已改变，请先确认重新初始化。原数据会保留到新同步成功。")
            job = self._job(table)
            group = self._group_tables(table)
            entry = {"id": uuid.uuid4().hex, "table_id": identifier, "table_name": table["name"],
                     "table_ids": [item["id"] for item in group],
                     "source_id": source["id"], "status": "running", "started_at": timestamp(),
                     "finished_at": None, "error": None, "summary": None, "runtime_run_id": None,
                     "sync_id": job["sync_id"], "revision": publication["revision"], "generation": generation,
                     "initial_state": self._state_for_job(job),
                     "state_path": job["state_path"], "log_dir": job["log_dir"],
                     "destination": job["destination"]["path"]}
            run_directory = self.workspace / "tables" / identifier / "runs" / entry["id"]
            run_directory.mkdir(parents=True, exist_ok=True)
            code_path = run_directory / "connector.py"
            code_path.write_text(publication["code"], encoding="utf-8")
            code_path.chmod(0o600)
            write_json(run_directory / "configuration.json", studio._runtime_configuration(configuration, publication["code"]))
            write_json(run_directory / "secret_parameter_names.json", secret_names)
            write_json(run_directory / "dependencies.json", publication.get("dependencies"))
            job["connector"] = str(code_path)
            job["configuration"] = str(run_directory / "configuration.json")
            self.history.append(entry)
            self.active_sources[source["id"]] = entry["id"]
            for item in group:
                self.active_tables[item["id"]] = entry["id"]
            cancel = threading.Event()
            self.cancel_events[entry["id"]] = cancel
            self._persist_history()
            thread = threading.Thread(target=self._execute, args=(entry["id"], job, cancel, studio), daemon=False)
            self.run_threads[entry["id"]] = thread
            thread.start()
            return json_snapshot(entry)

    @staticmethod
    def _runtime(entry):
        path = Path(entry["state_path"])
        if not path.is_file():
            return None
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5) as connection:
            connection.row_factory = sqlite3.Row
            ready = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone()
            if not ready:
                return None
            if entry.get("runtime_run_id"):
                row = connection.execute("SELECT * FROM runs WHERE run_id = ?", (entry["runtime_run_id"],)).fetchone()
            else:
                row = connection.execute(
                    "SELECT * FROM runs WHERE sync_id = ? AND started_at >= ? ORDER BY rowid DESC LIMIT 1",
                    (entry["sync_id"], entry["started_at"])).fetchone()
        return dict(row) if row else None

    def _execute(self, identifier, job, cancel, studio):
        summary = None
        error = None
        try:
            summary = run_sync(job, cancel_event=cancel)
        except Exception as exception:
            error = self._redact(studio._redact(str(exception)))
        finally:
            with self.lock:
                entry = next(run for run in self.history if run["id"] == identifier)
                try:
                    runtime = self._runtime(entry)
                except sqlite3.Error:
                    runtime = None
                if error is None:
                    previous = {tid: copy.deepcopy(self.sync_tables[tid]) for tid in entry["table_ids"]}
                    try:
                        for tid in entry["table_ids"]:
                            table = self.sync_tables[tid]
                            table.update(generation=entry["generation"], revision=entry["revision"],
                                         data_binding=binding_for(studio.settings["published"]), updated_at=timestamp())
                            for key in ("configuration_id", "secret_parameter_names", "legacy_scope_unknown",
                                        "pending_generation", "approved_revision"):
                                table.pop(key, None)
                        self._persist_tables()
                    except Exception as exc:
                        self.sync_tables.update(previous)
                        error = "同步结果登记失败：" + self._redact(str(exc))
                entry.update(status="failed" if error else "succeeded", finished_at=timestamp(),
                             error=error, summary=summary, runtime_run_id=runtime["run_id"] if runtime else None)
                self.active_sources.pop(entry["source_id"], None)
                for table_id in entry.get("table_ids", [entry["table_id"]]):
                    self.active_tables.pop(table_id, None)
                self.cancel_events.pop(identifier, None)
                self.run_threads.pop(identifier, None)
                self._persist_history()

    def list_runs(self, tableid=None):
        with self.lock:
            if tableid is not None:
                self._table(tableid)
            return json_snapshot([run for run in reversed(self.history)
                                  if tableid is None or self._run_contains(run, tableid)][:50])

    def run_detail(self, identifier):
        with self.lock:
            entry = next((run for run in self.history if run["id"] == identifier), None)
            if entry is None:
                raise APIError(404, "找不到这次运行。")
            detail = copy.deepcopy(entry)
            runtime = self._runtime(entry)
            runtime_id = detail.get("runtime_run_id")
            if detail["status"] == "running" and runtime:
                runtime_id = runtime["run_id"]
            checkpoints = []
            if runtime_id:
                with sqlite3.connect(Path(entry["state_path"]).as_uri() + "?mode=ro", uri=True, timeout=5) as connection:
                    connection.row_factory = sqlite3.Row
                    checkpoints = [dict(row) for row in connection.execute(
                        "SELECT checkpoint_id, records_committed, state_json, confirmed_at "
                        "FROM checkpoints WHERE run_id = ? ORDER BY rowid DESC LIMIT 100", (runtime_id,))][::-1]
                if detail["summary"] is None and runtime:
                    saved_state = json.loads(checkpoints[-1]["state_json"]) if checkpoints else entry.get("initial_state", {})
                    detail["summary"] = {"records_submitted": runtime["records_submitted"],
                                         "records_committed": runtime.get("records_committed", 0),
                                         "records_checkpointed": checkpoints[-1]["records_committed"] if checkpoints else 0,
                                         "checkpoints_confirmed": len(checkpoints),
                                         "state": saved_state}
            log_path = Path(entry["log_dir"]) / f"{runtime_id}.log" if runtime_id else None
            logs = ""
            if log_path and log_path.is_file():
                with log_path.open("rb") as handle:
                    handle.seek(max(0, log_path.stat().st_size - 65536))
                    logs = handle.read(65536).decode("utf-8", errors="replace")
            configuration_path = self.workspace / "tables" / entry["table_id"] / "runs" / identifier / "configuration.json"
            if configuration_path.is_file():
                configuration = self._load(configuration_path, {})
                secret_names = self._load(configuration_path.with_name("secret_parameter_names.json"), [])
                for key, value in configuration.items():
                    if (key in secret_names or any(part in key.lower() for part in ("token", "secret", "password", "api_key"))) and isinstance(value, str) and value:
                        logs = logs.replace(value, "[REDACTED]")
            detail.update(logs=self._redact(logs), checkpoints=checkpoints)
            return detail

    def table_data(self, identifier):
        with self.lock:
            table = self._table(identifier)
            schema = self._effective_schema(table) or {}
            path = self._job(table, visible=True)["destination"]["path"]
            name = table["target_table"]
        return read_preview(path, name, schema.get("columns", {}))

    def mutate_source(self, identifier):
        with self.lock:
            source = self._source(identifier)
            self._assert_source_idle(source)
            return source["studio"].mutate()

    def failure_source(self, identifier, enabled):
        with self.lock:
            source = self._source(identifier)
            self._assert_source_idle(source)
            return source["studio"].failure(enabled)

    def _redact(self, text):
        with self.lock:
            for source in self.sources.values():
                studio = source["studio"]
                text = studio._redact(text)
                publication = studio.settings.get("published") or {}
                for name, definition in publication.get("parameters", {}).items():
                    value = publication.get("configuration", {}).get(name)
                    if definition.get("type") == "secret" and isinstance(value, str) and value:
                        text = text.replace(value, "[REDACTED]")
            seen = set()
            for table in self.sync_tables.values():
                identifier = table.get("configuration_id")
                if not identifier or identifier in seen:
                    continue
                seen.add(identifier)
                try:
                    configuration = self._legacy_table_configuration(table)
                except (APIError, OSError, ValueError):
                    continue
                names = set(table.get("secret_parameter_names", []))
                publication = self._source(table["source_id"])["studio"].settings.get("published") or {}
                names.update(name for name, definition in publication.get("parameters", {}).items()
                             if definition.get("type") == "secret")
                for name in names:
                    value = configuration.get(name)
                    if isinstance(value, str) and value:
                        text = text.replace(value, "[REDACTED]")
        return text

    def close(self):
        with self.lock:
            self.closing = True
            for cancel in self.cancel_events.values():
                cancel.set()
            threads = list(self.run_threads.values())
            studios = [source["studio"] for source in self.sources.values()]
        for thread in threads:
            thread.join(timeout=10)
        for studio in studios:
            studio.close()
