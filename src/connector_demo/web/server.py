import argparse
import ast
import copy
import json
import mimetypes
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from connector_demo.runtime.executor import discover, run_sync
from connector_demo.execution_limits import SYNC_TIMEOUT_SECONDS
from connector_demo.sdk.messages import json_snapshot

from .ai import AiError, AiService


class APIError(Exception):
    def __init__(self, status, message, log=None):
        self.status = status
        self.log = log
        super().__init__(message)


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
    os.replace(temporary, path)


def browser_values(value):
    """Preserve large integer IDs and cursor positions across JSON.parse."""
    if type(value) is int and abs(value) > 2**53 - 1:
        return str(value)
    if isinstance(value, (list, tuple)):
        return [browser_values(item) for item in value]
    if isinstance(value, dict):
        return {key: browser_values(item) for key, item in value.items()}
    return value


class Studio:
    def __init__(self, project_root, workspace, *, demo=True):
        self.root = Path(project_root).resolve()
        self.workspace = Path(workspace).resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.active_run = None
        self.busy = False
        self.closing = False
        self.run_thread = None
        self.cancel_event = threading.Event()
        self.history_path = self.workspace / "web_runs.json"
        self.settings_path = self.workspace / "workspace.json"
        self.data_path = self.workspace / "api_data.json"
        self.history = json.loads(self.history_path.read_text(encoding="utf-8")) if self.history_path.exists() else []
        for entry in self.history:
            if entry["status"] == "running":
                entry.update(status="failed", error="服务上次退出时任务尚未完成，请重新运行。", finished_at=timestamp())
        self.demo_server = self.demo_thread = self.demo_url = None
        self._defer_demo = not demo
        if self.settings_path.exists():
            self.settings = json.loads(self.settings_path.read_text(encoding="utf-8"))
            self._defer_demo = False
        else:
            self.settings = {
                "code": (self.root / "connectors/project_api/connector.py").read_text(encoding="utf-8"),
                "configuration": {"api_token": "demo-token"},
                "selected_tables": ["projects", "tasks"], "batch_size": 2,
                "tables": [], "revision": uuid.uuid4().hex, "mutation": 0,
            }
        if not self._defer_demo and any("_base_url" in code for code in (
                self.settings["code"], (self.settings.get("published") or {}).get("code", ""))):
            self._ensure_demo()
        self.settings["demo_base_url"] = self.demo_url
        self.settings.setdefault("dependencies", None)
        self._persist_settings()
        self._persist_history()
        self._defer_demo = False

    def _ensure_demo(self):
        if self.demo_server is not None:
            return
        old_url = self.settings.get("demo_base_url")
        if not self.data_path.exists():
            self.data_path.write_text((self.root / "mock_api/data.json").read_text(encoding="utf-8"), encoding="utf-8")
        import importlib.util

        spec = importlib.util.spec_from_file_location("studio_demo_api", self.root / "mock_api/server.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.demo_server = module.create_server(data_file=self.data_path)
        self.demo_thread = threading.Thread(target=self.demo_server.serve_forever, daemon=True)
        self.demo_thread.start()
        self.demo_url = f"http://127.0.0.1:{self.demo_server.server_address[1]}"
        if old_url:
            for artifact in (self.settings, self.settings.get("published") or {}):
                config = artifact.get("configuration", {})
                if config.get("base_url") == old_url:
                    config["base_url"] = self.demo_url
        self.settings["demo_base_url"] = self.demo_url

    def _persist_settings(self):
        write_json(self.settings_path, self.settings)
        code_path = self.workspace / "connector.py"
        descriptor = os.open(str(code_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(self.settings["code"])
        write_json(self.workspace / "configuration.json", self._runtime_configuration())

    def _runtime_configuration(self, values=None, code=None):
        configuration = copy.deepcopy(self.settings["configuration"] if values is None else values)
        code = self.settings["code"] if code is None else code
        if "_base_url" in code and not self._defer_demo:
            with self.lock:
                self._ensure_demo()
                configuration.setdefault("_base_url", configuration.get("base_url", self.demo_url))
        return configuration

    def _persist_history(self):
        write_json(self.history_path, self.history)

    def _assert_idle(self):
        if self.closing:
            raise APIError(503, "服务正在关闭。")
        if self.active_run or self.busy:
            raise APIError(409, "当前有任务正在执行，请等待任务结束。")

    def _job(self):
        revision = self.settings["revision"]
        return {
            "sync_id": "web_" + revision,
            "root": str(self.workspace),
            "connector": str(self.workspace / "connector.py"),
            "configuration": str(self.workspace / "configuration.json"),
            "selected_tables": list(self.settings["selected_tables"]),
            "destination": {"type": "sqlite", "path": str(self.workspace / f"target-{revision}.db"),
                            "batch_size": self.settings["batch_size"]},
            "state_path": str(self.workspace / "runtime.db"),
            "timeout_seconds": SYNC_TIMEOUT_SECONDS,
            "log_dir": str(self.workspace / "logs"),
            "python_executable": (self.settings.get("dependencies") or {}).get("python_executable"),
        }

    def dependencies(self):
        manifest = self.settings.get("dependencies")
        if not manifest:
            return None
        return {
            "id": manifest["id"],
            "python_version": manifest["python_version"],
            "packages": [{key: package[key] for key in ("filename", "sha256", "size")}
                         for package in manifest["packages"]],
            "installed": copy.deepcopy(manifest["installed"]),
            "log": self._redact(manifest["log"]),
        }

    def _state(self):
        path = self.workspace / "runtime.db"
        if not path.is_file():
            return {}
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5) as connection:
            ready = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_states'").fetchone()
            if not ready:
                return {}
            row = connection.execute("SELECT state_json FROM sync_states WHERE sync_id = ?",
                                     (self._job()["sync_id"],)).fetchone()
        return json.loads(row[0]) if row else {}

    def bootstrap(self):
        with self.lock:
            return json_snapshot({
                "name": "Project API", "code": self.settings["code"],
                "configuration": self.settings["configuration"],
                "selected_tables": self.settings["selected_tables"],
                "batch_size": self.settings["batch_size"], "tables": self.settings["tables"],
                "destination": self._job()["destination"]["path"],
                "state": self._state(), "runs": self.history[-50:][::-1],
                "active_run": self.active_run,
                "dependencies": self.dependencies(),
                "demo": {"base_url": self.demo_url, "failure": bool(self.demo_server and self.demo_server.fail_project),
                         "mutation": self.settings["mutation"]},
            })

    def save(self, payload):
        code = payload.get("code")
        configuration = payload.get("configuration")
        selected = payload.get("selected_tables")
        batch_size = payload.get("batch_size")
        if not isinstance(code, str) or not code.strip() or len(code) > 500_000:
            raise APIError(400, "连接器代码不能为空，且不能超过 500,000 字符。")
        try:
            ast.parse(code, filename="connector.py")
        except SyntaxError as error:
            raise APIError(400, f"Python 语法错误：第 {error.lineno} 行，{error.msg}") from error
        if not isinstance(configuration, dict):
            raise APIError(400, "连接配置必须是 JSON 对象。")
        if (not isinstance(selected, list) or not selected
                or any(not isinstance(name, str) or not name.strip() for name in selected)
                or len(selected) != len(set(selected))):
            raise APIError(400, "至少选择一张表，表名不能为空或重复。")
        if type(batch_size) is not int or not 1 <= batch_size <= 10000:
            raise APIError(400, "批次大小需要是 1 至 10,000 的整数。")
        json_snapshot(configuration)
        with self.lock:
            self._assert_idle()
            changed = code != self.settings["code"] or configuration != self.settings["configuration"]
            if changed or selected != self.settings["selected_tables"] or batch_size != self.settings["batch_size"]:
                self.settings["revision"] = uuid.uuid4().hex
                self.settings["debug"] = None
            if changed:
                self.settings["tables"] = []
            self.settings.update(code=code, configuration=configuration, selected_tables=selected, batch_size=batch_size)
            self._persist_settings()
            return self.bootstrap()

    def discover(self):
        with self.lock:
            self._assert_idle()
            self.busy = True
            job = self._job()
        try:
            tables = discover(job["connector"], job["configuration"],
                              python_executable=job.get("python_executable"))
            with self.lock:
                self.settings["tables"] = tables
                known = {table["table"] for table in tables}
                selected = [name for name in self.settings["selected_tables"] if name in known]
                self.settings["selected_tables"] = selected or [tables[0]["table"]]
                self._persist_settings()
            return {"tables": tables, "selected_tables": self.settings["selected_tables"]}
        finally:
            with self.lock:
                self.busy = False

    def start_run(self):
        with self.lock:
            self._assert_idle()
            if not self.settings["tables"]:
                raise APIError(400, "请先解析表结构，再运行同步。")
            known = {table["table"] for table in self.settings["tables"]}
            if not set(self.settings["selected_tables"]) <= known:
                raise APIError(400, "所选表不存在，请重新选择并保存。")
            entry = {
                "id": uuid.uuid4().hex, "status": "running", "started_at": timestamp(),
                "finished_at": None, "error": None, "summary": None, "runtime_run_id": None,
                "sync_id": self._job()["sync_id"], "initial_state": self._state(),
            }
            self.active_run = entry["id"]
            self.history.append(entry)
            self._persist_history()
            self.cancel_event.clear()
            job = copy.deepcopy(self._job())
            run_directory = self.workspace / "runs" / entry["id"]
            run_directory.mkdir(parents=True, exist_ok=True)
            (run_directory / "connector.py").write_text(self.settings["code"], encoding="utf-8")
            write_json(run_directory / "configuration.json", self._runtime_configuration())
            write_json(run_directory / "dependencies.json", self.settings.get("dependencies"))
            job["connector"] = str(run_directory / "connector.py")
            job["configuration"] = str(run_directory / "configuration.json")
            self.run_thread = threading.Thread(target=self._execute, args=(entry["id"], job), daemon=False)
            self.run_thread.start()
            return json_snapshot(entry)

    def _execute(self, identifier, job):
        summary = None
        error = None
        try:
            summary = run_sync(job, cancel_event=self.cancel_event)
        except Exception as exception:
            error = str(exception)
        finally:
            with self.lock:
                entry = next(run for run in self.history if run["id"] == identifier)
                try:
                    runtime = self._latest_runtime(entry["sync_id"], entry["started_at"])
                except sqlite3.Error:
                    runtime = None
                entry.update(
                    status="failed" if error else "succeeded", finished_at=timestamp(),
                    error=self._redact(error) if error else None, summary=summary,
                    runtime_run_id=runtime["run_id"] if runtime else None,
                )
                self.active_run = None
                self._persist_history()

    def _latest_runtime(self, sync_id, started_at=None, run_id=None):
        path = self.workspace / "runtime.db"
        if not path.is_file():
            return None
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5) as connection:
            connection.row_factory = sqlite3.Row
            ready = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone()
            if not ready:
                return None
            if run_id:
                row = connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            elif started_at:
                row = connection.execute(
                    "SELECT * FROM runs WHERE sync_id = ? AND started_at >= ? ORDER BY rowid DESC LIMIT 1",
                    (sync_id, started_at)).fetchone()
            else:
                row = connection.execute("SELECT * FROM runs WHERE sync_id = ? ORDER BY rowid DESC LIMIT 1", (sync_id,)).fetchone()
        return dict(row) if row else None

    def _redact(self, text):
        if not text:
            return text
        for key, value in self.settings["configuration"].items():
            if any(part in key.lower() for part in ("token", "secret", "password", "api_key")) and isinstance(value, str) and value:
                text = text.replace(value, "[REDACTED]")
        return text

    def run_detail(self, identifier):
        with self.lock:
            entry = next((run for run in self.history if run["id"] == identifier), None)
            if entry is None:
                raise APIError(404, "找不到这次运行。")
            detail = copy.deepcopy(entry)
            runtime = self._latest_runtime(entry["sync_id"], entry["started_at"], entry.get("runtime_run_id"))
            runtime_id = detail.get("runtime_run_id")
            if detail["status"] == "running" and runtime:
                runtime_id = runtime["run_id"]
            checkpoints = []
            if runtime_id:
                with sqlite3.connect((self.workspace / "runtime.db").as_uri() + "?mode=ro", uri=True, timeout=5) as connection:
                    connection.row_factory = sqlite3.Row
                    checkpoints = [dict(row) for row in connection.execute(
                        "SELECT checkpoint_id, records_committed, state_json, confirmed_at "
                        "FROM checkpoints WHERE run_id = ? ORDER BY rowid DESC LIMIT 100", (runtime_id,)
                    )][::-1]
                if detail["summary"] is None and runtime:
                    detail["summary"] = {
                        "records_submitted": runtime["records_submitted"],
                        "records_committed": runtime.get("records_committed", 0),
                        "records_checkpointed": checkpoints[-1]["records_committed"] if checkpoints else 0,
                        "checkpoints_confirmed": len(checkpoints),
                        "state": json.loads(checkpoints[-1]["state_json"]) if checkpoints else entry.get("initial_state", {}),
                    }
            log_path = self.workspace / "logs" / f"{runtime_id}.log" if runtime_id else None
            logs = ""
            if log_path and log_path.is_file():
                with log_path.open("rb") as handle:
                    handle.seek(max(0, log_path.stat().st_size - 65536))
                    logs = handle.read(65536).decode("utf-8", errors="replace")
            detail.update(logs=self._redact(logs), checkpoints=checkpoints)
            return detail

    def data(self, table):
        with self.lock:
            tables = {item["table"]: item for item in self.settings["tables"]}
            if table not in tables or table not in self.settings["selected_tables"]:
                raise APIError(400, "请选择已声明并参与同步的表。")
            result = {"table": table, "columns": list(tables[table]["columns"]), "rows": [], "count": 0}
            path = Path(self._job()["destination"]["path"])
            if not path.is_file():
                return result
            with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5) as connection:
                connection.row_factory = sqlite3.Row
                exists = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                if not exists:
                    return result
                quoted = '"' + table.replace('"', '""') + '"'
                result["count"] = connection.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
                result["rows"] = [dict(row) for row in connection.execute(f"SELECT * FROM {quoted} LIMIT 100")]
            return result

    def mutate(self):
        with self.lock:
            self._assert_idle()
            configuration = self.settings["configuration"]
            if not self.demo_server or configuration.get("base_url", configuration.get("_base_url", self.demo_url)) != self.demo_url:
                raise APIError(400, "当前连接没有使用内置演示 API。")
            data = json.loads(self.data_path.read_text(encoding="utf-8"))
            generation = self.settings["mutation"] + 1
            date = (datetime(2026, 2, 1, tzinfo=timezone.utc) + timedelta(minutes=generation)).strftime("%Y-%m-%dT%H:%M:%SZ")
            if any(table["table"] == "orders" for table in self.settings["tables"]):
                if "orders" not in data:
                    data["orders"] = json.loads((self.root / "mock_api/orders.json").read_text(encoding="utf-8"))
                first_order = next(order for order in data["orders"] if order["id"] == "O1001")
                first_order.update(updated_at=date, items=first_order["items"][:1] if generation % 2 else [],
                                   amount=100.0 if generation % 2 else 0.0)
                write_json(self.data_path, data)
                self.settings["mutation"] = generation
                self._persist_settings()
                return {"message": "已更新订单 O1001 并减少商品明细，再次更新验证旧明细清理。", "mutation": generation}
            first = next(task for task in data["tasks"] if task["id"] == "t1")
            first.update(title=f"增量更新 · 第 {generation} 次变更", updated_at=date)
            data["tasks"].append({
                "id": f"web-{generation}", "project_id": "p1", "title": f"新任务 · 第 {generation} 批",
                "status": "open", "updated_at": date,
            })
            write_json(self.data_path, data)
            self.settings["mutation"] = generation
            self._persist_settings()
            return {"message": "已更新 t1 并新增一条任务，运行同步查看增量结果。", "mutation": generation}

    def failure(self, enabled):
        if type(enabled) is not bool:
            raise APIError(400, "enabled 必须是布尔值。")
        with self.lock:
            self._assert_idle()
            if not self.demo_server:
                raise APIError(400, "当前连接没有使用内置演示 API。")
            self.demo_server.fail_project = "p2" if enabled else None
            self.demo_server.fail_page = 2 if enabled else None
            return {"failure": enabled}

    def close(self):
        with self.lock:
            self.closing = True
            self.cancel_event.set()
        if self.run_thread is not None:
            self.run_thread.join(timeout=10)
        if self.demo_server is None:
            return
        self.demo_server.shutdown()
        self.demo_server.server_close()
        self.demo_thread.join(timeout=3)


class StudioHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def server_close(self):
        super().server_close()
        if hasattr(self, "agent"):
            self.agent.close()
        if hasattr(self, "catalog"):
            self.catalog.close()
        self.app.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "ConnectorStudio/0.1"

    def log_message(self, format, *args):
        return

    def _redact(self, text):
        text = self.server.app._redact(text)
        return self.server.catalog._redact(text)

    def _send(self, status, payload, content_type="application/json; charset=utf-8"):
        body = json.dumps(browser_values(payload), ensure_ascii=False, allow_nan=False).encode("utf-8") if isinstance(payload, (dict, list)) else payload
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _guard(self):
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = self.headers.get("Host", "")
        if host not in allowed:
            raise APIError(403, "仅允许本机访问。")
        origin = self.headers.get("Origin")
        if origin and origin not in {"http://" + item for item in allowed}:
            raise APIError(403, "拒绝跨站请求。")
        if self.command == "POST":
            if self.headers.get("X-Connector-Demo") != "local-ui":
                raise APIError(403, "缺少本地界面请求标记。")
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                raise APIError(415, "请求必须使用 application/json。")

    def do_GET(self):
        try:
            self._guard()
            route = urlsplit(self.path)
            app = self.server.app
            catalog = self.server.catalog
            parts = route.path.strip("/").split("/")
            if route.path == "/api/catalog":
                self._send(200, catalog.bootstrap())
            elif route.path == "/api/ai/status":
                result = self.server.ai.status()
                if getattr(self.server.ai, "agent_enabled", False) is True:
                    result = {**result, "agent_enabled": True}
                self._send(200, result)
            elif route.path == "/api/connector-example":
                self._send(200, {
                    "code": (app.root / "connectors/project_api/connector.py").read_text(encoding="utf-8"),
                    "configuration": {"api_token": "demo-token"},
                    "selected_tables": ["projects", "tasks"],
                })
            elif parts[:2] == ["api", "sources"]:
                if len(parts) == 2:
                    result = {"sources": catalog.bootstrap()["sources"]}
                elif len(parts) == 3:
                    result = catalog.source_detail(parts[2])
                elif len(parts) == 4 and parts[3] == "sync-parameters":
                    result = catalog.sync_parameters(parts[2])
                elif len(parts) == 4 and parts[3] == "parameters":
                    result = self.server.agent.parameters(parts[2])
                elif len(parts) == 4 and parts[3] == "ai":
                    result = catalog.ai_history(parts[2], self.server.ai)
                elif len(parts) == 5 and parts[3:] == ["ai", "agent"]:
                    result = self.server.agent.get(parts[2])
                else:
                    raise APIError(404, "接口不存在。")
                self._send(200, result)
            elif parts[:2] == ["api", "sync-tables"]:
                if len(parts) == 2:
                    result = {"sync_tables": catalog.bootstrap()["sync_tables"]}
                elif len(parts) == 3:
                    result = catalog.table_detail(parts[2])
                elif len(parts) == 4 and parts[3] == "data":
                    result = catalog.table_data(parts[2])
                elif len(parts) == 4 and parts[3] == "runs":
                    result = {"runs": catalog.list_runs(parts[2])}
                else:
                    raise APIError(404, "接口不存在。")
                self._send(200, result)
            elif parts[:3] == ["api", "catalog", "runs"] and len(parts) == 4:
                self._send(200, catalog.run_detail(parts[3]))
            elif route.path == "/api/bootstrap":
                self._send(200, app.bootstrap())
            elif route.path == "/api/runs":
                with app.lock:
                    self._send(200, {"runs": copy.deepcopy(app.history[-50:][::-1])})
            elif parts[:2] == ["api", "runs"] and len(parts) == 3:
                self._send(200, app.run_detail(parts[2]))
            elif route.path == "/api/data":
                self._send(200, app.data(parse_qs(route.query).get("table", [""])[0]))
            elif route.path == "/api/state":
                with app.lock:
                    self._send(200, {"state": app._state()})
            else:
                assets = {"/": "index.html", "/index.html": "index.html"}
                for filename in ("styles.css", "app.js", "product-ui.css", "sources-ui.css", "sources-ui.js", "dependency-ui.css", "dependency-ui.js", "sync-ui.js", "dropdowns.js", "dropdowns.css", "ai-ui.js", "ai-ui.css"):
                    assets[f"/{filename}"] = filename
                for filename in ("fdc-banner.svg", "fdc-logo.svg", "nav-preparation.svg", "nav-preparation-active.svg", "nav-connection.svg", "nav-connection-active.svg", "sync-table.svg", "select-table.svg", "preparation-guide.svg"):
                    assets[f"/assets/{filename}"] = f"assets/{filename}"
                filename = assets.get(route.path)
                if filename is None:
                    raise APIError(404, "页面不存在。")
                path = Path(__file__).with_name("static") / filename
                if not path.is_file():
                    raise APIError(404, "前端文件尚未就绪。")
                self._send(200, path.read_bytes(), (mimetypes.guess_type(filename)[0] or "application/octet-stream") + "; charset=utf-8")
        except (BrokenPipeError, ConnectionResetError):
            return
        except (APIError, AiError) as error:
            self._send(error.status, {"error": self._redact(str(error))})
        except Exception as error:
            self._send(500, {"error": self._redact(str(error))})

    def do_POST(self):
        try:
            self._guard()
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as error:
                raise APIError(400, "Content-Length 必须是整数。") from error
            path = urlsplit(self.path).path
            parts = path.strip("/").split("/")
            dependency_upload = len(parts) == 4 and parts[:2] == ["api", "sources"] and parts[3] == "dependencies"
            maximum = 29_000_000 if dependency_upload else 1_000_000
            if not 0 < length <= maximum:
                raise APIError(413, "依赖请求体超过大小限制。" if dependency_upload else "请求体不能为空或超过 1 MB。")
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError()
                json_snapshot(payload)
            except (ValueError, UnicodeDecodeError) as error:
                raise APIError(400, "请求体必须是合法的 JSON 对象。") from error
            app = self.server.app
            catalog = self.server.catalog
            if parts[:2] == ["api", "sources"]:
                if len(parts) == 2:
                    result = catalog.create_source(payload)
                elif len(parts) == 3:
                    result = catalog.save_source(parts[2], payload)
                elif len(parts) == 4 and parts[3] == "parameters":
                    result = self.server.agent.save_parameters(parts[2], payload)
                elif len(parts) == 5 and parts[3] == "ai" and parts[4] == "messages":
                    result = catalog.ai_chat(parts[2], self.server.ai, payload)
                elif len(parts) == 5 and parts[3:] == ["ai", "agent"]:
                    result = self.server.agent.start(parts[2], payload)
                elif len(parts) == 6 and parts[3:5] == ["ai", "agent"] and parts[5] in {"response", "cancel"}:
                    method = self.server.agent.respond if parts[5] == "response" else self.server.agent.cancel
                    result = method(parts[2], payload)
                elif len(parts) == 5 and parts[3] == "ai" and parts[4] == "reset":
                    result = self.server.agent.reset(parts[2])
                elif len(parts) == 4 and parts[3] == "dependencies":
                    result = catalog.install_dependencies(parts[2], payload)
                elif len(parts) == 4 and parts[3] == "debug":
                    result = catalog.debug_source(parts[2])
                elif len(parts) == 4 and parts[3] == "debug-parameters":
                    result = catalog.debug_parameters(parts[2])
                elif len(parts) == 4 and parts[3] == "publish":
                    result = catalog.publish_source(parts[2], payload.get("expected_revision"))
                elif len(parts) == 4 and parts[3] in {"discover", "delete", "mutate", "failure"}:
                    action = parts[3]
                    if action == "failure":
                        result = catalog.failure_source(parts[2], payload.get("enabled"))
                    else:
                        method = {"discover": catalog.discover_source, "delete": catalog.delete_source, "mutate": catalog.mutate_source}[action]
                        result = method(parts[2])
                else:
                    raise APIError(404, "接口不存在。")
            elif parts[:2] == ["api", "sync-tables"]:
                if len(parts) == 2:
                    result = catalog.create_table(payload)
                elif parts == ["api", "sync-tables", "batch"]:
                    result = catalog.create_tables(payload)
                elif len(parts) == 3:
                    result = catalog.save_table(parts[2], payload)
                elif len(parts) == 4 and parts[3] == "reinitialize":
                    result = catalog.reinitialize_table(parts[2], payload.get("source_revision"))
                elif len(parts) == 4 and parts[3] in {"run", "delete"}:
                    method = catalog.start_table_run if parts[3] == "run" else catalog.delete_table
                    result = method(parts[2])
                else:
                    raise APIError(404, "接口不存在。")
            elif path == "/api/workspace":
                result = app.save(payload)
            elif path == "/api/discover":
                result = app.discover()
            elif path == "/api/runs":
                result = app.start_run()
            elif path == "/api/demo/mutate":
                result = app.mutate()
            elif path == "/api/demo/failure":
                result = app.failure(payload.get("enabled"))
            else:
                raise APIError(404, "接口不存在。")
            self._send(200, result)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (APIError, AiError) as error:
            response = {"error": self._redact(str(error))}
            if getattr(error, "log", None) is not None:
                response["log"] = self._redact(error.log)
            self._send(error.status, response)
        except Exception as error:
            self._send(500, {"error": self._redact(str(error))})


def create_server(project_root=None, workspace=None, port=0):
    from connector_demo.web.catalog import Catalog

    root = Path(project_root) if project_root else Path(__file__).resolve().parents[3]
    workspace_path = Path(workspace) if workspace else root / ".local/web"
    app = Studio(root, workspace_path)
    catalog = None
    try:
        catalog = Catalog(root, workspace_path)
        server = StudioHTTPServer(("127.0.0.1", port), Handler)
        server.app = app
        server.catalog = catalog
        server.ai = AiService(root)
        from .ai_agent import AgentSessions
        server.agent = AgentSessions(catalog, server.ai)
        return server
    except Exception:
        if catalog is not None:
            catalog.close()
        app.close()
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local Connector Studio")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--workspace", type=Path)
    args = parser.parse_args(argv)
    server = create_server(workspace=args.workspace, port=args.port)
    print(f"Connector Studio: http://127.0.0.1:{server.server_address[1]}", flush=True)
    print("Local Python code runs with your current user permissions. Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
