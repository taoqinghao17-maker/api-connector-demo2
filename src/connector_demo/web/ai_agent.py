"""Bounded, observable API exploration and connector development sessions."""

import copy
import hashlib
import json
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .ai import AiError, MAX_HISTORY_CHARS, MAX_MESSAGE_CHARS
from .configuration import normalize_configuration
from .ai_agent_policy import ActionGuard, available_names, missing_parameters, model_context
from .ai_agent_tools import history_run, tool_observation, tool_summary, user_context
from connector_demo.execution_limits import (AI_PROBE_TIMEOUT_SECONDS, DEBUG_TIMEOUT_SECONDS,
                                             HTTP_REQUEST_TIMEOUT_SECONDS)


ACTIVE = {"running", "waiting_user", "waiting_parameters"}
MAX_STEPS = 18
MAX_SECONDS = 600


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def origins_in(text):
    origins = set()
    for raw in re.findall(r"https?://[^\s\"'<>`\\，。；：！？、（）【】]+", text, re.IGNORECASE):
        try:
            parsed = urlsplit(raw.rstrip(".,;，。；)）]}"))
            if not parsed.hostname or parsed.username or parsed.password:
                continue
            port = parsed.port
            host = parsed.hostname.lower()
            if ":" in host:
                host = "[" + host + "]"
            default = 443 if parsed.scheme == "https" else 80
            origins.add(parsed.scheme + "://" + host + (":" + str(port) if port and port != default else ""))
        except ValueError:
            continue
    return origins


class AgentSessions:
    def __init__(self, catalog, service):
        self.catalog = catalog
        self.service = service
        self.lock = threading.RLock()
        self.sessions = {}

    def _context(self, identifier):
        return self.catalog._ai_context(identifier)

    def _safe(self, session, value):
        _, settings, redact = self._context(session["source_id"])
        names = set(session["secret_names"])
        for snapshot in (settings.get("debug"), settings.get("published")):
            for name, field in ((snapshot or {}).get("parameters") or {}).items():
                if field.get("type") == "secret":
                    names.add(name)
        known = sorted({v for k, v in session["configuration"].items()
                        if k in names and isinstance(v, str) and v}, key=len, reverse=True)

        def clean(item, data=False):
            if isinstance(item, str):
                for secret in known:
                    item = item.replace(secret, "[REDACTED]")
                return self.service._redact(redact(item))
            if isinstance(item, list):
                return [clean(entry, data) for entry in item]
            if isinstance(item, dict):
                # These are manager-generated protocol fields. Never substitute
                # into IDs, enums or dates, even for a very short secret. The
                # same field names inside untrusted records are still redacted.
                fixed = {"id", "role", "stage", "kind", "status", "action_id", "outcome",
                         "run_id", "created_at", "started_at", "updated_at", "finished_at",
                         "revision", "source_revision", "tool_result", "secret_names"}
                return {key: entry if not data and key in fixed else
                        clean(entry, data or key in {"records", "json_records", "sample"})
                        for key, entry in item.items()}
            return item
        return clean(value)

    def reset(self, identifier):
        """Clear one conversation and its resumable task, preserving the connector."""
        with self.lock:
            session = self.sessions.get(identifier)
            if session and session["public"]["status"] in ACTIVE:
                raise AiError(409, "请先停止当前任务，再清空对话。")
            workspace, _, _ = self._context(identifier)
            result = self.catalog.ai_reset(identifier, self.service)
            self.sessions.pop(identifier, None)
            path = self._path(workspace)
            path.unlink(missing_ok=True)
            path.with_name("agent-continuation.json").unlink(missing_ok=True)
            return result

    @staticmethod
    def _path(workspace):
        return Path(workspace) / "ai" / "agent.json"

    def _persist(self, session):
        from .server import write_json
        path = self._path(session["workspace"])
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, self._safe(session, session["public"]))
        continuation = path.with_name("agent-continuation.json")
        if session["public"]["status"] in {"waiting_user", "waiting_parameters"}:
            fields = ("revision", "messages", "request", "steps", "elapsed", "model_timeout_retries",
                      "action_retries", "gateway_retries", "secret_names", "pending")
            write_json(continuation, self._safe(session, {"run_id": session["public"]["id"],
                                                        **{key: session[key] for key in fields}}))
        else:
            continuation.unlink(missing_ok=True)

    def _restore_waiting(self, identifier, workspace, settings, public):
        """Restore a paused task without executing an API or storing credentials."""
        if public.get("source_revision") != settings["revision"]:
            return None
        history = self.service.history(workspace)["thread"]["messages"]
        origins = origins_in(settings["code"]) | origins_in(public["request"])
        for index, entry in enumerate(history):
            if entry["role"] == "user":
                origins.update(origins_in(user_context(entry, history[index + 1] if index + 1 < len(history) else None)["content"]))
        saved = {}
        continuation = self._path(workspace).with_name("agent-continuation.json")
        if continuation.is_file() and continuation.stat().st_size <= 2_000_000:
            saved = json.loads(continuation.read_text(encoding="utf-8"))
            if saved.get("run_id") != public["id"] or saved.get("revision") != settings["revision"]:
                saved = {}
        current = {"request": public["request"], "current_connector_code": settings["code"],
                   "available_parameter_names": available_names(settings["configuration"]), "allowed_origins": sorted(origins),
                   "execution_limits": {"request_timeout_seconds": HTTP_REQUEST_TIMEOUT_SECONDS,
                                        "probe_timeout_seconds": AI_PROBE_TIMEOUT_SECONDS,
                                        "debug_timeout_seconds": DEBUG_TIMEOUT_SECONDS}}
        messages = saved.get("messages") or [
            user_context(entry, history[i + 1] if i + 1 < len(history) else None)
            if entry["role"] == "user" else {"role": "assistant", "content": entry["content"]}
            for i, entry in enumerate(history)]
        if saved:
            # Paused tasks from older builds may contain raw probe stdout.
            for item in messages:
                if item.get("role") != "user" or not item.get("content", "").startswith('{"tool_result":'):
                    continue
                try:
                    payload = json.loads(item["content"])
                except (ValueError, RecursionError):
                    item["content"] = "旧工具结果无法解析，已省略。"
                    continue
                if payload.get("tool_result") in ("probe", "connector") and isinstance(payload.get("result"), dict):
                    result = payload["result"]
                    result.pop("script", None)
                    result.pop("excerpt", None)
                    item["content"] = json.dumps(tool_observation(payload["tool_result"], result), ensure_ascii=False)
        else:
            messages.append({"role": "user", "content": json.dumps(current, ensure_ascii=False)})
            for event in public.get("events", [])[-6:]:
                if event.get("result") and event["stage"] in {"probe_result", "debug_result"}:
                    result = copy.deepcopy(event["result"])
                    result.pop("script", None)
                    result.pop("excerpt", None)
                    kind = "probe" if event["stage"] == "probe_result" else "connector"
                    messages.append({"role": "user", "content": json.dumps(
                        tool_observation(kind, result), ensure_ascii=False)})
        messages.append({"role": "user", "content": json.dumps({"platform_notice":
            "服务已重新载入等待任务，原需求、参数和历史继续有效。地址上下文已重新收集；之前 allowed_origins 为空不是用户未配置白名单。未自动重放请求。继续时使用最新 config；候选需重新调试。",
            "allowed_origins": sorted(origins), "available_parameter_names": available_names(settings["configuration"])}, ensure_ascii=False)})
        session = {"public": public, "workspace": workspace, "source_id": identifier, "revision": settings["revision"],
                   "configuration": copy.deepcopy(settings["configuration"]), "messages": messages,
                   "request": saved.get("request", public["request"]), "base_code": settings["code"],
                   "origins": origins, "cancel": threading.Event(), "steps": saved.get("steps", 0),
                   "model_timeout_retries": saved.get("model_timeout_retries", 0), "elapsed": saved.get("elapsed", 0),
                   "candidate": None, "pending": saved.get("pending"), "recorded": False,
                   "action_retries": saved.get("action_retries", 0), "gateway_retries": saved.get("gateway_retries", 0),
                   "secret_names": saved.get("secret_names", [key for key, field in
                       public.get("parameter_definitions", {}).items() if field.get("type") == "secret"]),
                   "python": (settings.get("dependencies") or {}).get("python_executable")}
        public["allowed_origins"] = sorted(origins)
        session["messages"] = self._safe(session, session["messages"])
        last_probe = next((event.get("result", {}) for event in reversed(public.get("events", []))
                           if event["stage"] == "probe_result"), {})
        if origins and public["status"] == "waiting_user" and (
                last_probe.get("error_code") == "missing_api_url" or
                last_probe.get("error") == "尚无用户提供的 API 地址；请先询问真实API地址。"):
            public.update(stage="context_recovered", message="已从历史对话恢复接口地址，无需配置来源白名单。",
                          question="可以在右上角“连接参数”中检查或修改已填参数，然后保存并继续；参数正确时也可直接继续任务。")
        self.sessions[identifier] = session
        self._persist(session)
        return session

    def _event(self, session, stage, message, result=None, **details):
        with self.lock:
            if self.sessions.get(session["source_id"]) is not session:
                return
            public = session["public"]
            event = {"id": uuid.uuid4().hex, "stage": stage, "message": message,
                     "created_at": timestamp(), "kind": self._event_kind(stage), **details}
            if result is not None:
                safe_result = self._safe(session, result)
                encoded = json.dumps(safe_result, ensure_ascii=False)
                event["result"] = safe_result if len(encoded) <= 60000 else {
                    "truncated": True, "excerpt": encoded[:59000],
                }
                if stage in {"probe_result", "debug_result"}:
                    event["summary"] = tool_summary("connector" if stage == "debug_result" else "probe", safe_result)
            public["events"].append(event)
            public.update(stage=stage, message=message, updated_at=timestamp())
            self._persist(session)

    @staticmethod
    def _event_kind(stage):
        if stage in {"probing", "probe_result"}:
            return "probe"
        if stage in {"debugging", "debug_result"}:
            return "debug"
        if stage == "question":
            return "question"
        if stage == "user_answer":
            return "user"
        if stage in {"parameters", "parameters_saved"}:
            return "parameters"
        if stage in {"succeeded", "failed", "cancelled"}:
            return "terminal"
        return "planning"

    def get(self, identifier):
        workspace, settings, _ = self._context(identifier)
        with self.lock:
            session = self.sessions.get(identifier)
            if session:
                return {"run": self._safe(session, copy.deepcopy(session["public"]))}
            path = self._path(workspace)
            if not path.exists():
                return {"run": None}
            if path.stat().st_size > 2_000_000:
                raise AiError(500, "开发任务记录过大，请重新开始任务。")
            public = json.loads(path.read_text(encoding="utf-8"))
            if public.get("status") in {"waiting_user", "waiting_parameters"}:
                session = self._restore_waiting(identifier, workspace, settings, public)
                if session:
                    return {"run": self._safe(session, copy.deepcopy(public))}
            if public.get("status") in ACTIVE:
                public.update(status="failed", stage="interrupted", message="服务重启中断了开发任务，请重新发送需求。",
                              error="任务已中断，尚未提交的候选代码未应用。")
            return {"run": public}

    def start(self, identifier, payload):
        message = payload.get("message")
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE_CHARS:
            raise AiError(400, "请输入有效的需求或 API 文档（最多 16,000 字符）。")
        self.service._configuration()
        workspace, settings, redact = self._context(identifier)
        code = payload.get("code", settings["code"])
        if code != settings["code"]:
            raise AiError(409, "请先保存当前代码，再交给数灵开发。")
        with self.lock:
            if identifier in self.sessions and self.sessions[identifier]["public"]["status"] in ACTIVE:
                raise AiError(409, "当前连接器已有开发任务，请先继续或停止该任务。")
            with self.catalog.lock:
                self.catalog._assert_source_idle(self.catalog._source(identifier))
            message = redact(self.service._redact(message.strip()))
            history = self.service.history(workspace)["thread"]["messages"]
            history = [user_context(entry, history[index + 1] if index + 1 < len(history) else None)
                       if entry["role"] == "user" else {"role": "assistant", "content": entry["content"]}
                       for index, entry in enumerate(history)]
            # Follow-ups may contain only "continue" or a parameter correction.
            # Retain this source's user URLs, never authorize an origin merely
            # because an assistant message or probe output mentioned it.
            origins = origins_in(message) | origins_in(code)
            for index, entry in enumerate(history):
                if entry["role"] == "user":
                    origins.update(origins_in(user_context(entry, history[index + 1] if index + 1 < len(history) else None)["content"]))
            public = {"id": uuid.uuid4().hex, "status": "running", "stage": "planning", "message": "正在分析 API 信息与取数目标…", "request": message,
                      "initial_request": message, "timeline_version": 2,
                      "allowed_origins": sorted(origins), "events": [], "source_revision": settings["revision"], "started_at": timestamp()}
            current = json.dumps({"request": message,
                "current_connector_code": redact(self.service._redact(code)), "available_parameter_names": available_names(settings["configuration"]),
                "allowed_origins": sorted(origins), "execution_limits": {
                    "request_timeout_seconds": HTTP_REQUEST_TIMEOUT_SECONDS,
                    "probe_timeout_seconds": AI_PROBE_TIMEOUT_SECONDS,
                    "debug_timeout_seconds": DEBUG_TIMEOUT_SECONDS,
                }, "dependencies": (settings.get("dependencies") or {}).get("installed", [])}, ensure_ascii=False)
            messages = [{"role": entry["role"], "content": entry["content"]}
                        for entry in self.service._bounded(history, MAX_HISTORY_CHARS - len(current))]
            messages.append({"role": "user", "content": current})
            session = {"public": public, "workspace": workspace, "source_id": identifier, "revision": settings["revision"],
                       "configuration": copy.deepcopy(settings["configuration"]), "messages": messages, "request": message,
                       "base_code": code, "origins": origins, "cancel": threading.Event(), "steps": 0,
                       "model_timeout_retries": 0, "action_retries": 0, "gateway_retries": 0, "secret_names": [],
                       "elapsed": 0, "candidate": None, "pending": None, "recorded": False,
                       "python": (settings.get("dependencies") or {}).get("python_executable")}
            self.sessions[identifier] = session
            session["messages"] = self._safe(session, session["messages"])
            self._event(session, "planning", public["message"])
            self._launch(session)
            return self.get(identifier)

    def _launch(self, session):
        thread = threading.Thread(target=self._run, args=(session,), daemon=True, name="connector-ai-agent")
        session["thread"] = thread
        thread.start()

    def _recover_origins(self, session):
        """Rebuild per-task network policy when an older task predates persistence."""
        origins = set(session["origins"]) | origins_in(session["request"]) | origins_in(session["base_code"])
        history = self.service.history(session["workspace"])["thread"]["messages"]
        for index, entry in enumerate(history):
            if entry["role"] == "user":
                origins.update(origins_in(user_context(entry, history[index + 1] if index + 1 < len(history) else None)["content"]))
        if origins != session["origins"]:
            session["origins"] = origins
            session["public"]["allowed_origins"] = sorted(origins)
            self._persist(session)
        return origins

    def respond(self, identifier, payload):
        with self.lock:
            session = self.sessions.get(identifier)
            if not session or session["public"]["id"] != payload.get("run_id"):
                raise AiError(409, "任务已变化，请重新获取任务状态。")
            self._check(session)
            self._recover_origins(session)
            public = session["public"]
            if public["status"] == "waiting_user":
                message = payload.get("message")
                if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE_CHARS:
                    raise AiError(400, "请补充问题所需的信息。")
                message = self._safe(session, message.strip())
                # A new business decision can invalidate an already debugged draft.
                session["candidate"] = session["pending"] = None
                public.pop("debug", None)
                session["origins"].update(origins_in(message))
                session["request"] = (session["request"] + "\n补充：" + message)[-MAX_MESSAGE_CHARS:]
                public.update(request=session["request"], allowed_origins=sorted(session["origins"]))
                session["messages"].append({"role": "user", "content": json.dumps({"user_answer": message, "allowed_origins": sorted(session["origins"])}, ensure_ascii=False)})
                self._event(session, "user_answer", message)
                public.pop("question", None)
            elif public["status"] == "waiting_parameters":
                values = payload.get("configuration")
                if not isinstance(values, dict):
                    raise AiError(400, "请在参数表单中填写连接参数。")
                parameters = public["parameters"]
                if set(values) - set(parameters):
                    raise AiError(400, "参数表单包含未声明的参数。")
                merged = self._parameter_values(parameters, values, session["configuration"])
                self._save_configuration(session, merged)
                self._event(session, "parameters_saved", "连接参数已保存。", parameter_names=list(merged))
                session["messages"].append({"role": "user", "content": json.dumps({"tool_result": "parameters", "status": "configured", "available_parameter_names": available_names(merged)}, ensure_ascii=False)})
                public.pop("parameters", None)
            else:
                raise AiError(409, "当前任务没有等待用户输入。")
            public["status"] = "running"
            self._event(session, "planning", "已收到补充信息，继续开发…")
            self._launch(session)
            return self.get(identifier)

    def _save_configuration(self, session, merged):
        with self.catalog.lock:
            self._check(session)
            detail = self.catalog.save_source(session["source_id"], {"configuration": merged})
        if merged != session["configuration"]:
            previous = session["candidate"]
            if previous and not session["pending"]:
                session["pending"] = previous["code"]
            session["candidate"] = None
            session["public"].pop("debug", None)
        session["configuration"] = merged
        session["revision"] = detail["revision"]
        session["public"]["source_revision"] = detail["revision"]

    def parameters(self, identifier):
        """Expose an editable form even before AI has generated connector code."""
        with self.lock:
            session = self.sessions.get(identifier)
            if session and session["public"]["status"] == "running":
                raise AiError(409, "数灵正在执行，请先停止任务再修改参数。")
            public = self.get(identifier)["run"] or {}
            metadata = self.catalog.debug_parameters(identifier)
            from .templates import STARTER_CODE
            _, settings, _ = self._context(identifier)
            ai_parameters = public.get("parameter_definitions") or public.get("parameters")
            parameters = metadata["parameters"]
            if ai_parameters and public.get("source_revision") == metadata["revision"] and not public.get("code"):
                parameters = ai_parameters
            elif settings["code"] == STARTER_CODE and metadata["configuration"]:
                # The empty editor's api_token example is not the schema for an
                # unfinished AI task that already collected vendor credentials.
                parameters = {}
            # Old tasks did not persist the AI form definition. Still let users
            # repair saved values; keep unknown text credentials masked.
            if not parameters:
                parameters = {name: {"label": name, "type": "boolean" if type(value) is bool else
                                     "integer" if type(value) is int else "secret", "required": False,
                                     "description": "之前保存的测试参数"}
                              for name, value in metadata["configuration"].items()
                              if not name.startswith("_") and type(value) in (str, bool, int)}
            return {**metadata, "parameters": parameters, "run_id": public.get("id"),
                    "run_status": public.get("status")}

    @staticmethod
    def _parameter_values(parameters, values, previous):
        if not isinstance(values, dict) or set(values) - set(parameters):
            raise AiError(400, "参数表单包含未声明的参数，或参数格式不正确。")
        merged = copy.deepcopy(previous)
        for name, definition in parameters.items():
            value = values.get(name, definition.get("default"))
            kind = definition.get("type", "string")
            if value is None or (isinstance(value, str) and not value.strip()):
                if definition.get("required"):
                    raise AiError(400, "请填写" + str(definition.get("label", name)) + "。")
                merged.pop(name, None)
                continue
            expected = {"string": str, "secret": str, "integer": int, "boolean": bool}.get(kind)
            if type(value) is not expected or (kind == "integer" and abs(value) > 9007199254740991):
                raise AiError(400, "参数类型不正确：" + name)
            if isinstance(value, str) and len(value) > MAX_MESSAGE_CHARS:
                raise AiError(400, "参数过长：" + name)
            merged[name] = value
        if len(json.dumps(merged)) > 65536:
            raise AiError(400, "连接参数过大。")
        return merged

    def save_parameters(self, identifier, payload):
        with self.lock, self.catalog.lock:
            metadata = self.parameters(identifier)
            if metadata["revision"] != payload.get("revision") or metadata["run_id"] != payload.get("run_id"):
                raise AiError(409, "连接器或开发任务已变化，请重新打开连接参数。")
            if "resume" in payload and type(payload["resume"]) is not bool:
                raise AiError(400, "resume 必须是布尔值。")
            merged = self._parameter_values(metadata["parameters"], payload.get("configuration"), metadata["configuration"])
            session = self.sessions.get(identifier)
            waiting = session and session["public"]["status"] in {"waiting_user", "waiting_parameters"}
            public = self.get(identifier)["run"]
            if waiting:
                self._check(session)
                self._save_configuration(session, merged)
                session["messages"].append({"role": "user", "content": json.dumps({
                    "tool_result": "parameters", "status": "updated", "available_parameter_names": available_names(merged),
                    "instruction": "用户通过参数表单修改了连接参数。只使用最新注入的 config，不要要求重复填写。"}, ensure_ascii=False)})
                if payload.get("resume"):
                    self._event(session, "parameters_saved", "连接参数已更新。", parameter_names=list(merged))
                    session["public"].update(status="running")
                    session["public"].pop("question", None)
                    session["public"].pop("parameters", None)
                    self._event(session, "planning", "连接参数已更新，继续执行…")
                    self._launch(session)
                else:
                    self._event(session, "parameters_saved", "连接参数已更新，可以继续任务。")
            else:
                self.catalog.save_source(identifier, {"configuration": merged})
                if payload.get("resume") and public:
                    self.start(identifier, {"message": ("使用已更新的连接参数继续上一次需求：\n" + public["request"])[-MAX_MESSAGE_CHARS:]})
            return {"source": self.catalog.source_detail(identifier), **self.get(identifier)}

    def cancel(self, identifier, payload):
        with self.lock:
            session = self.sessions.get(identifier)
            if not session or session["public"]["id"] != payload.get("run_id"):
                raise AiError(409, "任务已变化，请重新获取任务状态。")
            if session["public"]["status"] in ACTIVE:
                session["cancel"].set()
                self._finish(session, "cancelled", "开发任务已停止。尚未提交的候选代码未应用。")
            return self.get(identifier)

    def _check(self, session):
        if session["cancel"].is_set():
            raise AiError(409, "开发任务已停止。")
        _, settings, _ = self._context(session["source_id"])
        if settings["revision"] != session["revision"]:
            raise AiError(409, "连接器草稿或依赖已变化，停止自动开发以保留你的修改；请重新发送需求。")

    def _tool_result(self, session, action, result):
        safe = self._safe(session, tool_observation(action, result))
        if action == "probe" and safe["result"].get("observations"):
            safe["result"].pop("stdout", None)  # UI string duplicates the structured evidence.
        text = json.dumps(safe, ensure_ascii=False)
        session["messages"].append({"role": "user", "content": text})

    @staticmethod
    def _debug_preview(result):
        preview = copy.deepcopy(result)
        preview.pop("validation_key", None)
        preview.pop("parameters", None)
        remaining = 100000
        for table in preview.get("tables", []):
            for key in ("records", "json_records"):
                samples = []
                for record in table.get(key, []):
                    size = len(json.dumps(record, ensure_ascii=False))
                    if size > remaining:
                        preview["preview_truncated"] = True
                        break
                    samples.append(record)
                    remaining -= size
                if key in table:
                    table[key] = samples
        return preview

    def _debug_candidate(self, session, code):
        from connector_demo.runtime.executor import describe_parameters, debug, DebugError, write_payload
        with tempfile.TemporaryDirectory(prefix="connector-ai-candidate-") as directory:
            path = Path(directory)
            connector = path / "connector.py"
            connector.write_text(code, encoding="utf-8")
            policy = {"allowed_origins": sorted(session["origins"])}
            parameters = describe_parameters(connector, python_executable=session["python"],
                                             execution_policy={"allowed_origins": []})
            self._remember_secrets(session, parameters)
            missing = missing_parameters(parameters, session["configuration"])
            if missing:
                session["pending"] = code
                self._wait_parameters(session, missing, definitions=parameters)
                return None
            configuration = normalize_configuration(parameters, session["configuration"])
            write_payload(path / "configuration.json", configuration)
            try:
                result = debug(connector, path / "configuration.json", python_executable=session["python"],
                               timeout_seconds=DEBUG_TIMEOUT_SECONDS, preview_limit=20, execution_policy=policy, cancel_event=session["cancel"])
                result.update(status="succeeded", error=None, parameters=parameters)
            except DebugError as error:
                result = dict(error.result)
                result.update(status="failed", error=str(error))
            return result

    @staticmethod
    def _remember_secrets(session, parameters):
        names = {name for name, field in parameters.items() if field.get("type") == "secret"}
        session["secret_names"] = sorted(set(session["secret_names"]) | names)

    def _wait_parameters(self, session, parameters, message=None, *, definitions=None):
        self._remember_secrets(session, parameters)
        public = session["public"]
        definitions = definitions or {**public.get("parameter_definitions", {}), **parameters}
        public.update(status="waiting_parameters", parameters=parameters, parameter_definitions=copy.deepcopy(definitions))
        self._event(session, "parameters", message or "请填写连接参数，数灵将继续真实试调。",
                    parameter_names=list(parameters))

    def _commit(self, session):
        candidate = session["candidate"]
        if not candidate or candidate["debug"]["status"] != "succeeded":
            raise AiError(400, "尚无成功调试的连接器，不能完成开发。")
        with self.lock, self.catalog.lock:
            self._check(session)
            if (candidate["revision"] != session["revision"] or
                    candidate["configuration"] != session["configuration"] or
                    candidate["code_hash"] != hashlib.sha256(candidate["code"].encode()).hexdigest()):
                raise AiError(409, "代码或连接参数已变化，请重新调试后再保存。")
            detail = self.catalog.save_source(session["source_id"], {"code": candidate["code"]})
            studio = self.catalog._source(session["source_id"])["studio"]
            result = copy.deepcopy(candidate["debug"])
            result.update(id=uuid.uuid4().hex, revision=detail["revision"], finished_at=timestamp())
            with studio.lock:
                result["validation_key"] = self.catalog.validation_key(studio)
                studio.settings["debug"] = self.catalog._redact_debug(studio, result)
                studio._persist_settings()
            session["revision"] = detail["revision"]
            session["public"].update(code=self._safe(session, candidate["code"]), debug=self._safe(session, self._debug_preview(result)),
                                      source_revision=detail["revision"])

    def _finish(self, session, status, message, error=None):
        with self.lock:
            if self.sessions.get(session["source_id"]) is not session or session["recorded"]:
                return
            if session["public"]["status"] == "cancelled" and status != "cancelled":
                return
            session["public"].update(status=status, finished_at=timestamp(),
                                    outcome="saved_draft" if session["public"].get("code") else
                                    "answer" if status == "succeeded" else status)
            if error:
                session["public"]["error"] = self._safe(session, error)
            self._event(session, status, message)
            if not session["recorded"]:
                session["recorded"] = True
                self._record_history(session, message)

    def _record_history(self, session, message):
        workspace = session["workspace"]
        with self.service._lock(workspace):
            thread = self.service._read(workspace)
            code = session["public"].get("code")
            thread["messages"].extend([
                {"id": uuid.uuid4().hex, "role": "user", "content": self._safe(session, session["public"].get("initial_request", session["request"])),
                 "created_at": session["public"]["started_at"], "run_id": session["public"]["id"]},
                {"id": uuid.uuid4().hex, "role": "assistant", "content": self._safe(session, message),
                 "created_at": timestamp(), "code": code,
                 "run_id": session["public"]["id"], "agent_run": self._safe(session, history_run(session["public"])),
                 "base_code_hash": hashlib.sha256(session["base_code"].encode()).hexdigest()},
            ])
            thread["messages"] = self.service._bounded(thread["messages"])
            self.service._write(workspace, thread)

    def _run(self, session):
        from .ai_agent_model import next_action
        from connector_demo.runtime.ai_probe import run_probe
        started = time.monotonic()
        guard = ActionGuard()
        try:
            while session["steps"] < MAX_STEPS and session["elapsed"] + time.monotonic() - started < MAX_SECONDS:
                self._check(session)
                if session["pending"]:
                    action = {"action": "connector", "message": "继续验证连接器", "code": session.pop("pending")}
                    session["pending"] = None
                else:
                    self._event(session, "planning", "正在分析已获取的证据并准备下一步…")
                    try:
                        remaining = MAX_SECONDS - session["elapsed"] - (time.monotonic() - started)
                        context = model_context(session, MAX_STEPS - session["steps"], remaining)
                        action = next_action(self.service, context)
                    except AiError as error:
                        self._check(session)
                        if (error.status == 504 and session["model_timeout_retries"] < 1
                                and session["steps"] < MAX_STEPS - 1
                                and session["elapsed"] + time.monotonic() - started + self.service.timeout < MAX_SECONDS):
                            session["model_timeout_retries"] += 1
                            session["steps"] += 1
                            self._event(session, "retry", "模型回复超时，保留已取得的接口证据，自动重试一次…")
                            self._tool_result(session, "model_timeout", {
                                "error": "本次模型回复超时，未产生或执行新动作。",
                                "instruction": "复用上下文中的实际工具证据，返回简洁的下一步 JSON 动作；源码须完整但避免冗长解释。不要因本次模型超时重复已经成功的 API 探测，也不要将其称为接口失败。",
                            })
                            continue
                        if (error.kind == "gateway" and session["gateway_retries"] < 1
                                and session["steps"] < MAX_STEPS - 1
                                and session["elapsed"] + time.monotonic() - started + self.service.timeout + 1 < MAX_SECONDS):
                            session["gateway_retries"] += 1
                            session["steps"] += 1
                            self._event(session, "retry", "模型服务暂时不可用，稍后自动重试一次…")
                            session["cancel"].wait(1)
                            continue
                        if (error.kind == "invalid_action" and session["action_retries"] < 2
                                and session["steps"] < MAX_STEPS - 1):
                            session["action_retries"] += 1
                            session["steps"] += 1
                            self._tool_result(session, "invalid_action", {"error": str(error), "instruction": "请按动作协议返回完整JSON，不得声称未执行的动作已执行。"})
                            continue
                        raise
                    self._check(session)
                    session["messages"].append({"role": "assistant", "content": json.dumps(action, ensure_ascii=False)})
                session["steps"] += 1
                kind = action["action"]
                feedback = guard.check(action, session)
                if feedback:
                    guard.blocked += 1
                    if guard.blocked >= 3:
                        raise AiError(409, "数灵连续提出了无法推进的操作，已停止重复调用。" + feedback)
                    session["messages"].append({"role": "user", "content": json.dumps({
                        "action_feedback": kind, "executed": False, "instruction": feedback}, ensure_ascii=False)})
                    continue
                guard.blocked = 0
                if kind == "ask":
                    session["public"].update(status="waiting_user", question=action.get("question", action["message"]))
                    self._event(session, "question", action["message"], question=action["question"])
                    return
                if kind == "parameters":
                    fields = action["parameters"]
                    missing = missing_parameters(fields, session["configuration"])
                    self._remember_secrets(session, fields)
                    self._wait_parameters(session, missing or fields, action["message"],
                                          definitions={**session["public"].get("parameter_definitions", {}), **fields})
                    return
                if kind == "probe":
                    action_id = uuid.uuid4().hex
                    tool_started = time.monotonic()
                    self._event(session, "probing", action["message"], action_id=action_id)
                    self._recover_origins(session)
                    if not session["origins"]:
                        result = {"status": "failed", "error_code": "missing_api_url",
                                  "error": "当前连接器的用户消息和已有代码中没有可识别的 HTTP(S) API 地址，尚未发送网络请求。",
                                  "instruction": "本 Demo 没有 API 来源白名单配置入口，不要要求用户配置白名单或联系管理员。如确实未提供地址，只询问完整 API URL；如历史中已有地址，应报告平台地址上下文异常，不要归因于用户未授权。"}
                    else:
                        with self.catalog.agent_operation(session["source_id"]):
                            try:
                                result = run_probe(action["code"], session["configuration"], allowed_origins=sorted(session["origins"]),
                                                   python_executable=session["python"], timeout_seconds=AI_PROBE_TIMEOUT_SECONDS, cancel_event=session["cancel"])
                            except Exception as error:
                                result = {"status": "failed", "error": str(error)}
                    self._check(session)
                    self._event(session, "probe_result", "接口试调执行完成" if result["status"] == "succeeded" else "接口试调执行失败",
                                {"script": action["code"], **tool_observation("probe", result)["result"]}, action_id=action_id,
                                duration_seconds=round(time.monotonic() - tool_started, 2))
                    self._tool_result(session, kind, result)
                elif kind == "connector":
                    action_id = uuid.uuid4().hex
                    tool_started = time.monotonic()
                    session["candidate"] = None
                    session["public"].pop("debug", None)
                    self._event(session, "debugging", action["message"], action_id=action_id)
                    with self.catalog.agent_operation(session["source_id"]):
                        try:
                            result = self._debug_candidate(session, action["code"])
                        except Exception as error:
                            result = {"status": "failed", "error": str(error), "tables": [], "records_read": 0}
                    self._check(session)
                    if result is None:
                        return
                    session["public"]["debug"] = self._safe(session, self._debug_preview(result))
                    debug_title = "连接器抽样通过" if result.get("sampled") else "连接器调试成功"
                    self._event(session, "debug_result", debug_title if result["status"] == "succeeded" else "连接器调试失败",
                                {key: value for key, value in result.items() if key != "parameters"},
                                action_id=action_id, duration_seconds=round(time.monotonic() - tool_started, 2))
                    if result["status"] == "succeeded":
                        session["candidate"] = {
                            "code": action["code"], "debug": result, "revision": session["revision"],
                            "code_hash": hashlib.sha256(action["code"].encode()).hexdigest(),
                            "configuration": copy.deepcopy(session["configuration"]),
                        }
                    else:
                        session["candidate"] = None
                    self._tool_result(session, kind, result)
                elif kind == "answer":
                    self._finish(session, "succeeded", action["message"])
                    return
                elif kind == "finish":
                    self._commit(session)
                    self._finish(session, "succeeded", action["message"])
                    return
            raise AiError(408, "已达到本次开发的执行次数或时间上限，请根据执行记录补充信息后重试。")
        except Exception as error:
            if session["cancel"].is_set():
                self._finish(session, "cancelled", "开发任务已停止。")
            else:
                self._finish(session, "failed", "本次开发未完成，可查看执行记录后继续说明需求。", str(error))
        finally:
            with self.lock:
                session["elapsed"] += time.monotonic() - started
                if session["public"]["status"] in {"waiting_user", "waiting_parameters"}:
                    self._persist(session)

    def close(self):
        with self.lock:
            sessions = list(self.sessions.values())
            for session in sessions:
                session["cancel"].set()
        for session in sessions:
            thread = session.get("thread")
            if thread and thread.is_alive():
                thread.join(timeout=1)
