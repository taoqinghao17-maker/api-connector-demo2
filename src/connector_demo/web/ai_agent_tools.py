"""Presentation and evidence shaping shared by the two demo agents.

Tool completion is deliberately distinct from API/business success. These
helpers summarize platform facts without interpreting an arbitrary API payload.
"""

import copy
import json
import re


_PATH = re.compile(r"[\w.$\[\]-]{1,128}")
_CODE = re.compile(r"[-\w.]{1,40}", re.ASCII)
_TYPES = {"null", "none", "nonetype", "string", "str", "int", "integer", "long", "number",
          "float", "double", "boolean", "bool", "array", "list", "object", "dict", "json", "unknown"}
_COUNTS = {"page", "pageNum", "pageSize", "totalNum", "total", "totalPages", "offset", "limit",
           "page_num", "page_size", "total_count", "total_pages", "count", "record_count", "row_count"}
_FLAGS = {"success", "token_present", "has_more", "hasMore", "has_next", "has_next_page",
          "has_next_cursor", "has_token", "next_cursor_present", "has_next_url", "has_nested_arrays"}
_CODES = {"code", "subCode", "sub_code", "errCode", "errcode", "error_code", "business_code", "business_status"}


def _shape(value, declared=False, depth=0):
    """Describe values without returning examples, including nested child arrays."""
    if depth < 4 and isinstance(value, dict):
        return {key: _shape(child, declared, depth + 1) for key, child in list(value.items())[:100]
                if _PATH.fullmatch(key)}
    if depth < 4 and isinstance(value, list):
        types = []
        for child in value[:5]:
            shape = _shape(child, declared, depth + 1)
            if shape not in types:
                types.append(shape)
        return types
    if declared and isinstance(value, str) and value.lower() in _TYPES:
        return value
    return {dict: "object", list: "array", bool: "boolean", int: "integer", float: "number",
            str: "string", type(None): "null"}[type(value)]


def _facts(payload):
    """Extract explicit facts only; vendor status codes are not universal."""
    facts = {}
    for key, value in payload.items():
        if key in _COUNTS and type(value) is int:
            facts[key] = value
        elif key in _FLAGS and isinstance(value, bool):
            facts[key] = value
        elif key in _CODES and (type(value) in (int, bool) or value is None or
                                isinstance(value, str) and _CODE.fullmatch(value)):
            facts[key] = value
        elif key in {"cursor", "next_cursor", "nextCursor", "next", "next_url", "nextPageToken"}:
            facts[key + "_present"] = value is not None and value != ""
    return facts


def _probe_line(value):
    if not isinstance(value, dict):
        return {"response_shape": _shape(value)}
    out = _facts(value)
    http = value.get("http_status", value.get("status") if "body" in value else None)
    if type(http) is int and 100 <= http <= 599:
        out["http_status"] = http
    for key in ("step", "record_path", "data_path", "records_path", "error_type"):
        if isinstance(value.get(key), str) and _PATH.fullmatch(value[key]):
            out[key] = value[key]
    if value.get("result") in ("connection_failed", "timeout", "http_error", "invalid_json"):
        out["result"] = value["result"]
    for key in ("fields", "field_types", "schema"):
        if isinstance(value.get(key), dict):
            out[key] = _shape(value[key], declared=True)
        elif isinstance(value.get(key), list):
            out[key] = [field for field in value[key][:100] if isinstance(field, str) and _PATH.fullmatch(field)]
    if isinstance(value.get("nested_arrays"), list):
        out["nested_arrays"] = [field for field in value["nested_arrays"][:50]
                                if isinstance(field, str) and _PATH.fullmatch(field)]
    for key in ("business_status", "pagination"):
        if isinstance(value.get(key), dict):
            out[key] = _facts(value[key])
    body = value.get("body", value)
    if isinstance(body, dict):
        for key, item in _facts(body).items():
            out.setdefault(key, item)
        for key in ("data", "output", "records", "items", "rows", "sample"):
            if key in body:
                out[key] = None if body[key] is None else _shape(body[key])
                if isinstance(body[key], list):
                    out[key + "_count"] = len(body[key])
        if "body" in value:
            out["body_keys"] = [field for field in list(body)[:100] if _PATH.fullmatch(field)]
    elif "body" in value:
        out["body"] = _shape(body)
    return out


def _probe_result(result):
    """Accept JSON lines from a partial/failed probe, never pass through raw body text."""
    result.pop("script", None)
    if isinstance(result.get("observations"), list) and result.get("record_values_omitted"):
        return result  # A saved event has already been projected.
    raw = result.pop("stdout", "") or ""
    stderr = result.pop("stderr", "") or ""
    observations = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            facts = _probe_line(json.loads(line))
        except (ValueError, RecursionError):
            facts = {}
        if facts:
            observations.append(facts)
        else:
            result["unparsed_output_omitted"] = True
    if len(observations) > 12:
        observations = observations[:6] + observations[-6:]
        result["output_truncated"] = True
    if stderr:
        # The worker reports exceptions as "Type: message". Messages may contain
        # a URL, credentials or a response body. Keep only diagnostic markers.
        markers = re.findall(r"\b(?:[a-zA-Z_]\w{0,50}(?:Error|Exception)|CERTIFICATE_VERIFY_FAILED|"
                             r"timed out|HTTP Error [1-5]\d\d|API origin is not authorized|"
                             r"API hostname is not authorized|API network destination is not authorized)\b", stderr)
        result["stderr"] = " · ".join(dict.fromkeys(markers))[:500] or "脚本错误详情已省略"
    result["observations"] = observations
    result["record_values_omitted"] = True
    # The existing execution detail pane renders stdout as text.
    result["stdout"] = "\n".join(json.dumps(item, ensure_ascii=False) for item in observations)
    return result


def tool_summary(action, result):
    if action == "connector":
        if result.get("status") == "succeeded":
            label = "抽样通过" if result.get("sampled") else "调试通过"
            return "%s · %s 张表 · %s 条记录" % (label, len(result.get("tables", [])), result.get("records_read", 0))
        return "调试未通过，已反馈错误供修复"
    observations = result.get("observations")
    if observations is None:
        observations = _probe_result(dict(result))["observations"]
    status = "试调脚本已完成" if result.get("status") == "succeeded" else "试调脚本未完成"
    codes = [str(item["http_status"]) for item in observations if "http_status" in item]
    if codes:
        return status + " · HTTP " + " → ".join(codes)
    return status + ("，未取得明确的 HTTP 状态" if observations else "，无结构化响应")


def tool_observation(action, result, budget=42000):
    """Keep machine-readable status/errors/schema even when output is large."""
    result = copy.deepcopy(result)
    if action == "probe":
        result = _probe_result(result)
    if action == "connector":
        for table in result.get("tables", []):
            table.pop("records", None)
            table.pop("json_records", None)
        for key in ("stdout", "stderr", "log", "parameters"):
            result.pop(key, None)
        result["record_values_omitted"] = True
        error = str(result.get("error", ""))
        match = re.search(r"Reader ([^:\n]{1,100}): (\w+) phase(?:, slice (\d{1,12}))?(?:, page (\d{1,12}))?:", error)
        if match:
            reader, phase, part, page = match.groups()
            location = {"reader": reader, "phase": phase}
            if part:
                location["slice"] = int(part)
            if page:
                location["page"] = int(page)
            result["failure_location"] = location
        match = re.search(r"failed with status ([1-5]\d\d);", error)
        if match:
            result["http_status"] = int(match.group(1))
    for field, limit in (("stdout", 12000), ("stderr", 4000), ("log", 6000), ("error", 4000)):
        if isinstance(result.get(field), str) and len(result[field]) > limit:
            value = result[field]
            result[field] = value[:limit // 2] + "\n…[中间内容省略]…\n" + value[-limit // 3:]
            result["output_truncated"] = True
    envelope = {"tool_result": action, "result": result,
                "evidence_scope": "脚本完成不代表HTTP或业务成功；样本不证明全量、唯一性或增量可靠性。"}
    if len(json.dumps(envelope, ensure_ascii=False)) > budget:
        # Never cut serialized JSON mid-object. Prefer status/diagnosis to samples.
        result.pop("stdout", None)
        result["truncated"] = True
        if "tables" in result:
            result["tables"] = [{key: table[key] for key in ("table", "name", "records_read", "sync_mode", "sync_type")
                                 if key in table} for table in result["tables"][:50]]
        if "observations" in result:
            result["observations"] = [{key: value for key, value in item.items() if not isinstance(value, (list, dict))
                                       or key == "pagination"} for item in result["observations"]]
        if len(json.dumps(envelope, ensure_ascii=False)) > budget:
            envelope["result"] = {key: result[key] for key in ("status", "error_code", "error_stage", "failure_location",
                                  "http_status", "records_read", "sampled", "record_values_omitted", "truncated") if key in result}
            if result.get("error"):
                envelope["result"]["error"] = result["error"][:max(0, budget // 4)]
    return envelope


def history_run(public):
    """A bounded archive for replay; credentials have already been redacted."""
    run = copy.deepcopy(public)
    run.pop("code", None)  # The enclosing assistant message owns the code.
    for event in run.get("events", []):
        result = event.get("result")
        if isinstance(result, dict) and event.get("stage") == "debug_result":
            event["result"] = tool_observation("connector", result)["result"]
        elif isinstance(result, dict) and event.get("stage") == "probe_result":
            event["result"] = tool_observation("probe", result)["result"]
            if "script" in result:
                event["result"]["script"] = result["script"]
    if len(json.dumps(run, ensure_ascii=False)) > 180000:
        for event in run.get("events", []):
            result = event.get("result")
            if isinstance(result, dict):
                result.pop("script", None)
                for field in ("stdout", "stderr", "log", "excerpt"):
                    if isinstance(result.get(field), str):
                        result[field] = result[field][:1500]
        run["history_details_truncated"] = True
        run.pop("debug", None)
        for event in run.get("events", []):
            if isinstance(event.get("result"), dict):
                result = event["result"]
                event["result"] = {key: result[key] for key in ("status", "error", "error_code", "error_stage", "records_read", "duration_seconds", "sampled") if key in result}
    return run


def user_context(entry, answer=None):
    """Recover actual user choices without promoting assistant text to authority."""
    content = entry["content"]
    run = (answer or {}).get("agent_run") or {}
    for event in run.get("events", []):
        if event.get("stage") == "user_answer":
            content += "\n用户补充：" + event.get("message", "")
    return {"role": entry["role"], "content": content}
