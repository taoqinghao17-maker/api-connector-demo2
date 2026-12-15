"""Per-turn controls for model actions. No credentials or tool payloads are cached."""

import ast
import hashlib
import json
import re
from datetime import datetime

from .ai import AiError, MAX_HISTORY_CHARS


def available_names(configuration):
    return sorted(k for k, v in configuration.items() if v is not None and
                  (not isinstance(v, str) or v.strip()))


def missing_parameters(parameters, configuration):
    """Return only fields requiring user input, honoring typed false/zero and defaults."""
    missing = {}
    for name, field in parameters.items():
        kind = field.get("type", "string")
        default = None if kind == "secret" else field.get("default")
        value = configuration.get(name, default)
        blank = value is None or (isinstance(value, str) and not value.strip())
        expected = {"string": str, "secret": str, "boolean": bool, "integer": int}[kind]
        if (blank and field.get("required")) or (not blank and type(value) is not expected):
            missing[name] = field
    return missing


def _fingerprint(code):
    # Ignore changes to formatting or comments, but preserve case and literals.
    try:
        tree = ast.dump(ast.parse(code))
    except (RecursionError, ValueError, SyntaxError):
        tree = code
    return hashlib.sha256(tree.encode()).digest()


def _same_question(public, question):
    def normalize(text):
        return re.sub(r"[\s？?。]+", "", text)
    for event in reversed(public["events"]):
        if event["stage"] in ("probe_result", "debug_result", "parameters_saved"):
            break
        if event["stage"] == "question":
            return normalize(event.get("question", "")) == normalize(question)
    return False


class ActionGuard:
    """Reset on a user reply or parameter submission, never on a model retry."""

    def __init__(self):
        self.seen = set()
        self.blocked = 0

    def check(self, action, session):
        kind = action["action"]
        if kind in ("probe", "connector"):
            key = (kind, _fingerprint(action["code"]))
            if key in self.seen:
                if kind == "probe":
                    return "相同的试调已执行。使用已有证据；若失败，请针对原因修改请求或只询问缺失信息。"
                if session["candidate"]:
                    return "已有调试通过的候选。若满足需求请直接 finish，否则提交实际修改后的源码。"
                return "相同的候选已调试失败。请按上次错误修改代码，不能原样重跑。"
            self.seen.add(key)
        elif kind == "finish" and not session["candidate"]:
            return "未有成功调试的连接器；先用 connector 调试最新需求，确实缺少信息再 ask。"
        elif kind == "ask" and _same_question(session["public"], action["question"]):
            return "这个问题用户已回复。请核对 user_answer，沿用明确选择；若仍不清楚，说明具体缺口。"
        elif kind == "parameters":
            fields = action["parameters"]
            values = session["configuration"]
            latest = session["request"].rsplit("\n补充：", 1)[-1]
            edit = re.search(r"(?:重填|重新填|修改|更换|更新|重设|改错|填错|换个).{0,8}(?:参数|凭据|密钥|令牌|token|密码)|"
                             r"(?:参数|凭据|密钥|令牌|token|密码).{0,6}(?:填错|改错|重填)|"
                             r"(?:edit|change|replace|re-enter) (?:the )?(?:token|credentials|parameters)", latest, re.I)
            saved = next((e["stage"] for e in reversed(session["public"]["events"])
                          if e["stage"] in {"parameters_saved", "user_answer"}), None)
            if edit and saved != "parameters_saved":
                return None
            # Defaults on a proposed form are not yet part of injected config.
            if not missing_parameters(fields, values) and set(fields) <= set(available_names(values)):
                return "这些参数均已填写，未打开表单。直接用 config，认证失败时先核对请求。"
        return None


def model_context(session, remaining_steps, remaining_seconds):
    """Send current facts on every call, keeping history within the gateway budget."""
    state = {"candidate_ready": bool(session["candidate"]),
             "available_parameter_names": available_names(session["configuration"]),
             "allowed_origins": sorted(session["origins"]),
             "local_time": datetime.now().astimezone().isoformat(timespec="seconds"),
             "remaining_steps": remaining_steps, "remaining_seconds": max(0, int(remaining_seconds))}
    note = {"role": "user", "content": json.dumps({"task_state": state}, ensure_ascii=False)}
    messages = session["messages"]
    budget = MAX_HISTORY_CHARS - len(note["content"])
    if len(messages) < 100 and sum(len(m["content"]) for m in messages) <= budget:
        return [*messages, note]

    # Prefer the original request and recent corrections/evidence over obsolete
    # candidates. Never cut through JSON or present partial Python as a full file.
    selected = {}
    def keep(index, message):
        nonlocal budget
        if index not in selected and len(selected) < 99 and len(message["content"]) <= budget:
            selected[index] = message
            budget -= len(message["content"])

    # Older user messages can themselves look like JSON. Only use the last
    # manager request as the anchor, and ignore malformed historical entries.
    anchor = None
    for i in reversed(range(len(messages))):
        item = messages[i]
        if item["role"] != "user" or not item["content"].startswith('{"request":'):
            continue
        try:
            value = json.loads(item["content"])
        except (ValueError, RecursionError):
            continue
        if "current_connector_code" in value and "execution_limits" in value:
            anchor = i
            break
    if anchor is not None:
        keep(anchor, messages[anchor])
        if anchor not in selected:
            raise AiError(400, "当前代码和请求合计过长，请精简后重试，避免基于不完整源码改写。")
    for i in reversed(range(len(messages))):
        if messages[i]["content"].startswith('{"user_answer":'):
            keep(i, messages[i])
    for i in reversed(range(len(messages))):
        keep(i, messages[i])
    if len(messages) - 1 not in selected:
        raise AiError(400, "本轮证据超过上下文容量，请缩小取数范围后重试。")
    return [selected[i] for i in sorted(selected)] + [note]
