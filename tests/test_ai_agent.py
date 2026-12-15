import copy
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from connector_demo.web.ai import AiError, AiService
from connector_demo.web.ai_agent import AgentSessions, origins_in
from connector_demo.web.server import create_server


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class ApiOriginTests(unittest.TestCase):
    def test_urls_next_to_chinese_punctuation_and_default_ports(self):
        self.assertEqual(origins_in(
            '接口：https://openapi.yunxuetang.cn。另一个 HTTPS://API.EXAMPLE.COM:443/path；'
            '本地 http://127.0.0.1:8080/items，带凭据 https://user:pass@invalid.example/items'),
            {'https://openapi.yunxuetang.cn', 'https://api.example.com', 'http://127.0.0.1:8080'})


class AgentIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="connector-agent-test-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        configuration = self.directory / "test-ai.json"
        configuration.write_text(json.dumps({"url": "http://127.0.0.1:1", "key": "synthetic-model-key", "model": "fixture-model"}))
        self.ai = AiService(PROJECT_ROOT, config_path=configuration)
        with patch("connector_demo.web.server.AiService", return_value=self.ai):
            self.server = create_server(project_root=PROJECT_ROOT, workspace=self.directory / "web", port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.url = "http://127.0.0.1:" + str(self.server.server_address[1])
        self.requests = []
        requests = self.requests

        class ApiHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append({"path": self.path, "authorization": self.headers.get("Authorization")})
                body = json.dumps({"data": [{"id": "one", "value": 7}], "echo": self.headers.get("Authorization")}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.business = ThreadingHTTPServer(("127.0.0.1", 0), ApiHandler)
        self.business_thread = threading.Thread(target=self.business.serve_forever, daemon=True)
        self.business_thread.start()
        self.addCleanup(self.stop_business)
        self.origin = "http://127.0.0.1:" + str(self.business.server_address[1])
        source = self.request("/api/sources", {"name": "Agent integration fixture", "template": "blank"})
        self.identifier = source["id"]
        self.endpoint = "/api/sources/" + self.identifier
        self.workspace = self.server.catalog.sources[self.identifier]["studio"].workspace
        self.actions = []
        self.contexts = []
        self.action_handler = None
        self.model_patch = patch("connector_demo.web.ai_agent_model.next_action", side_effect=self.next_action)
        self.model_patch.start()
        self.addCleanup(self.model_patch.stop)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def stop_business(self):
        self.business.shutdown()
        self.business.server_close()
        self.business_thread.join(timeout=5)

    def next_action(self, service, messages):
        self.contexts.append(copy.deepcopy(messages))
        if self.action_handler:
            return self.action_handler()
        if not self.actions:
            return {"action": "ask", "message": "Need more information", "question": "What should happen next?"}
        action = self.actions.pop(0)
        if isinstance(action, Exception):
            raise action
        return action

    def request(self, path, payload=None, headers=None, expected=200):
        request_headers = {"Content-Type": "application/json", "X-Connector-Demo": "local-ui"}
        request_headers.update(headers or {})
        request = Request(self.url + path, data=None if payload is None else json.dumps(payload).encode(), headers=request_headers)
        try:
            with urlopen(request, timeout=10) as response:
                self.assertEqual(response.status, expected)
                return json.load(response)
        except HTTPError as error:
            with error:
                result = json.load(error)
                self.assertEqual(error.code, expected, result)
                return result

    def wait(self, status=None, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            run = self.request(self.endpoint + "/ai/agent")["run"]
            if run and (run["status"] == status if status else run["status"] != "running"):
                return run
            time.sleep(0.02)
        self.fail("Agent did not reach expected state: " + str(run))

    def start(self, message=None):
        return self.request(self.endpoint + "/ai/agent", {"message": message or "Read " + self.origin + "/items and build a full refresh connector"})["run"]

    def connector(self, invalid=False, secret=False):
        headers = '{"Authorization": "Bearer " + ctx.config["api_token"]}' if secret else "{}"
        parameters = '{"api_token": {"type": "secret", "label": "API Token", "required": True}}' if secret else "{}"
        value = '"wrong-type"' if invalid else 'row["value"]'
        return f'''from connector_demo.sdk import Source, Table, HttpReader, RequestSpec

class ItemsReader(HttpReader):
    name = "items_api"
    tables = [Table(name="items", schema={{"id":"STRING","value":"INTEGER"}},
                    primary_key=["id"], sync_mode="full_refresh")]

    def build_request(self, ctx, stream_slice, next_page_token=None):
        return RequestSpec(method="GET", url={self.origin + "/items"!r}, headers={headers}, timeout=2, max_retries=0)

    def parse_response(self, ctx, response, stream_slice):
        for row in response.json()["data"]:
            ctx.emit(table="items", record={{"id": row["id"], "value": {value}}})

source = Source(name="fixture", parameters={parameters}, readers=[ItemsReader()])
'''

    def probe(self, secret=False):
        headers = '{"Authorization": "Bearer " + config["api_token"]}' if secret else "{}"
        return f'''import json
from urllib.request import Request, urlopen
request = Request({self.origin + "/items"!r}, headers={headers})
with urlopen(request, timeout=2) as response:
    print(json.dumps({{"status": response.status, "body": json.load(response)}}))
'''


    def test_long_task_preserves_code_latest_correction_and_tool_result(self):
        from connector_demo.web.ai_agent_policy import model_context
        from connector_demo.web.ai import MAX_HISTORY_CHARS
        def entry(**values):
            return {"role": "user", "content": json.dumps(values)}
        initial = entry(request="all orders", current_connector_code="original", execution_limits={})
        answer = entry(user_answer="keep items as JSON")
        last = entry(tool_result="connector", result={"status": "failed", "error_stage": "parse"})
        old = {"role": "assistant", "content": "old draft " * 1500}
        messages = [initial, answer] + [old] * 110 + [last]
        context = model_context({"messages": messages, "candidate": None, "origins": set(),
                                 "configuration": {"optional": " ", "limit": 0, "flag": False}}, 4, 60)
        self.assertLessEqual(len(context), 100)
        self.assertLessEqual(sum(len(m["content"]) for m in context), MAX_HISTORY_CHARS)
        self.assertEqual(context[:2], [initial, answer])
        self.assertEqual(context[-2], last)
        self.assertEqual(json.loads(context[-1]["content"])["task_state"]["available_parameter_names"],
                         ["flag", "limit"])

    def test_duplicate_actions_skip_network_then_allow_targeted_repair(self):
        probe = {"action": "probe", "message": "Inspect", "code": self.probe()}
        bad = {"action": "connector", "message": "Test", "code": self.connector(invalid=True)}
        self.actions = [probe, {**probe, "code": "# retry\n" + probe["code"]}, bad, bad,
                        {"action": "connector", "message": "Repair", "code": self.connector()},
                        {"action": "finish", "message": "Validated"}]
        self.start()
        run = self.wait("succeeded")
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(sum(e["stage"] == "probe_result" for e in run["events"]), 1)
        self.assertEqual(sum(e["stage"] == "debug_result" for e in run["events"]), 2)
        self.assertEqual(run["outcome"], "saved_draft")
        self.assertTrue(json.loads(self.contexts[-1][-1]["content"])["task_state"]["candidate_ready"])
        feedback = [json.loads(m["content"]) for m in self.contexts[-1] if '"action_feedback"' in m["content"]]
        self.assertEqual([(m["action_feedback"], m["executed"]) for m in feedback],
                         [("probe", False), ("connector", False)])

    def test_repeated_parameter_form_skipped_new_parameter_only_and_edit_retries_probe(self):
        secret = "fixture-original-private"
        updated = "fixture-updated-private"
        definitions = {"api_token": {"type": "secret", "label": "Token", "required": True}}
        form = {"action": "parameters", "message": "Credentials", "parameters": definitions}
        probe = {"action": "probe", "message": "Check", "code": self.probe(secret=True)}
        self.actions = [form, form, {**form, "parameters": {
            **definitions, "region": {"type": "string", "label": "Region", "required": True}}},
            probe, {"action": "ask", "message": "Verify", "question": "Region?"}]
        self.start()
        run = self.wait("waiting_parameters")
        self.request(self.endpoint + "/ai/agent/response", {"run_id": run["id"], "configuration": {"api_token": secret}})
        second = self.wait("waiting_parameters")
        self.assertEqual(set(second["parameters"]), {"region"})
        self.request(self.endpoint + "/ai/agent/response", {"run_id": run["id"], "configuration": {"region": "eu"}})
        self.wait("waiting_user")
        metadata = self.request(self.endpoint + "/parameters")
        self.assertEqual(set(metadata["parameters"]), {"region", "api_token"})
        self.actions = [probe, {"action": "answer", "message": "Verified"}]
        self.request(self.endpoint + "/parameters", {"run_id": run["id"], "revision": metadata["revision"],
            "configuration": {"api_token": updated, "region": "eu"}, "resume": True})
        self.wait("succeeded")
        self.assertEqual([req["authorization"] for req in self.requests], ["Bearer " + secret, "Bearer " + updated])
        self.assertEqual(json.loads(self.contexts[-1][-1]["content"])["task_state"]["available_parameter_names"],
                         ["api_token", "region"])
        for value in (secret, updated):
            self.assertNotIn(value, json.dumps(self.contexts))

    def test_new_business_answer_invalidates_old_debug_and_suppresses_repeated_question(self):
        question = {"action": "ask", "message": "Output", "question": "Which table name?"}
        self.actions = [{"action": "connector", "message": "First try", "code": self.connector()}, question]
        self.start()
        waiting = self.wait("waiting_user")
        self.assertTrue(waiting["debug"])
        new_code = self.connector().replace('"items"', '"products"')
        self.actions = [question, {"action": "finish", "message": "Premature"},
                        {"action": "connector", "message": "Rename", "code": new_code},
                        {"action": "finish", "message": "Done"}]
        self.request(self.endpoint + "/ai/agent/response", {"run_id": waiting["id"], "message": "products"})
        run = self.wait("succeeded")
        self.assertEqual(sum(e["stage"] == "question" for e in run["events"]), 1)
        self.assertEqual(self.request(self.endpoint)["code"], new_code)
        self.assertEqual(len(self.requests), 2)

    def test_excessive_repetitions_fail_without_phantom_calls_or_draft(self):
        self.actions = [{"action": "probe", "code": self.probe(), "message": "Again"}] * 8
        self.start()
        run = self.wait("failed")
        self.assertIn("停止重复调用", run["error"])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(self.contexts), 4)
        self.assertNotIn("code", run)

    def test_followup_start_inherits_api_origin_from_prior_user_history(self):
        prior_url = self.origin + "/items"
        history = [
            {"id": "old-user", "role": "user", "content": "之前的接口是 " + prior_url, "created_at": "2026-01-01T00:00:00Z"},
            {"id": "old-assistant", "role": "assistant", "content": "等待参数", "created_at": "2026-01-01T00:00:00Z", "code": None, "base_code_hash": "old"},
        ]
        # The original API description must survive more than four follow-ups.
        for index in range(5):
            history.extend([
                {"id": str(index), "role": "user", "content": "修改参数说明", "created_at": "2026-01-01T00:00:00Z"},
                {"id": str(index), "role": "assistant", "content": "已了解", "created_at": "2026-01-01T00:00:00Z", "code": None, "base_code_hash": "old"},
            ])
        self.ai._write(self.workspace, {"messages": history})
        self.actions = [{"action": "probe", "message": "继续探测之前提供的接口", "code": self.probe()},
                        {"action": "ask", "message": "探测完成", "question": "是否继续？"}]
        self.start("让我再次填写参数后继续")
        run = self.wait("waiting_user")
        self.assertTrue(self.requests)
        self.assertIn(self.origin, run["allowed_origins"])
        self.assertTrue(any(prior_url in entry["content"] for entry in self.contexts[0]))
        self.assertNotIn("白名单", run["question"])

    def test_assistant_history_cannot_authorize_a_new_origin(self):
        self.ai._write(self.workspace, {"messages": [
            {"id": "u", "role": "user", "content": "创建连接器", "created_at": "2026-01-01T00:00:00Z"},
            {"id": "a", "role": "assistant", "content": "试试 " + self.origin + "/items", "created_at": "2026-01-01T00:00:00Z", "code": None, "base_code_hash": "old"},
        ]})
        self.actions = [{"action": "probe", "message": "尝试未经用户提供的地址", "code": self.probe()},
                        {"action": "ask", "message": "缺少接口地址", "question": "请提供完整 API URL"}]
        self.start("继续")
        run = self.wait("waiting_user")
        self.assertFalse(self.requests)
        self.assertEqual(run["allowed_origins"], [])
        result = next(e["result"] for e in run["events"] if e["stage"] == "probe_result")
        self.assertEqual(result["error_code"], "missing_api_url")

    def test_reply_adds_url_and_persists_followup_without_requiring_a_new_task(self):
        self.actions = [{"action": "ask", "message": "缺少接口地址", "question": "请提供完整 API URL"}]
        self.start("创建连接器")
        waiting = self.wait("waiting_user")
        self.actions = [{"action": "probe", "message": "探测用户补充的地址", "code": self.probe()},
                        {"action": "ask", "message": "探测完成", "question": "是否继续？"}]
        answer = "接口是 " + self.origin + "/items，继续"
        self.request(self.endpoint + "/ai/agent/response", {"run_id": waiting["id"], "message": answer})
        run = self.wait("waiting_user")
        self.assertEqual(run["id"], waiting["id"])
        self.assertIn(self.origin, run["allowed_origins"])
        self.assertIn(answer, run["request"])
        self.assertIn(answer, json.loads((self.workspace / "ai/agent.json").read_text())["request"])
        self.assertTrue(self.requests)

    def test_saved_ai_parameters_can_be_edited_while_waiting_and_resumed(self):
        original_secret, corrected_secret = "synthetic-wrong-token", "synthetic-correct-token"
        self.actions = [
            {"action": "parameters", "message": "输入认证参数", "parameters": {
                "api_token": {"type": "secret", "label": "Token", "required": True, "description": "认证"}}},
            {"action": "ask", "message": "可以修改参数", "question": "需要继续吗？"},
        ]
        self.start()
        initial = self.wait("waiting_parameters")
        self.request(self.endpoint + "/ai/agent/response", {"run_id": initial["id"], "configuration": {"api_token": original_secret}})
        self.wait("waiting_user")
        metadata = self.request(self.endpoint + "/parameters")
        self.assertEqual(metadata["parameters"]["api_token"]["type"], "secret")
        self.assertEqual(metadata["configuration"]["api_token"], original_secret)
        # Save alone must not invoke API or lose the waiting task.
        saved = self.request(self.endpoint + "/parameters", {
            "run_id": initial["id"], "revision": metadata["revision"],
            "configuration": {"api_token": corrected_secret}})
        self.assertEqual(saved["run"]["status"], "waiting_user")
        self.assertEqual(saved["source"]["configuration"]["api_token"], corrected_secret)
        self.assertFalse(self.requests)
        self.actions = [{"action": "probe", "message": "使用新参数", "code": self.probe(secret=True)},
                        {"action": "answer", "message": "新参数已验证"}]
        self.request(self.endpoint + "/parameters", {"run_id": initial["id"],
            "revision": saved["source"]["revision"], "configuration": {"api_token": corrected_secret}, "resume": True})
        run = self.wait("succeeded")
        self.assertEqual(run["id"], initial["id"])
        self.assertEqual(self.requests[0]["authorization"], "Bearer " + corrected_secret)
        self.assertNotIn(corrected_secret, json.dumps(run))
        self.assertNotIn(corrected_secret, json.dumps(self.contexts))

    def test_parameters_can_be_corrected_after_failure_and_retry_reuses_history_url(self):
        self.actions = [AiError(500, "synthetic failure")]
        self.start()
        failed = self.wait("failed")
        # Legacy configuration without saved AI parameter definitions is editable.
        detail = self.request(self.endpoint, {"configuration": {"api_token": "old-synthetic-secret"}})
        metadata = self.request(self.endpoint + "/parameters")
        self.assertEqual(metadata["parameters"]["api_token"]["type"], "secret")
        self.actions = [{"action": "probe", "message": "重新验证", "code": self.probe(secret=True)},
                        {"action": "answer", "message": "已重试"}]
        self.request(self.endpoint + "/parameters", {"revision": detail["revision"], "run_id": failed["id"],
            "configuration": {"api_token": "new-synthetic-secret"}, "resume": True})
        run = self.wait("succeeded")
        self.assertNotEqual(run["id"], failed["id"])
        self.assertEqual(self.requests[0]["authorization"], "Bearer new-synthetic-secret")
        self.assertIn(self.origin, run["allowed_origins"])

    def test_parameter_edit_rejects_stale_revision_and_invalid_types(self):
        self.actions = [{"action": "parameters", "message": "参数", "parameters": {
            "count": {"type": "integer", "label": "数量", "required": True, "description": "读取数"}}}]
        self.start()
        waiting = self.wait("waiting_parameters")
        metadata = self.request(self.endpoint + "/parameters")
        for payload in [{"revision": "stale", "configuration": {"count": 1}},
                        {"revision": metadata["revision"], "configuration": {"count": True}},
                        {"revision": metadata["revision"], "configuration": {}}]:
            expected = 409 if payload["revision"] == "stale" else 400
            self.request(self.endpoint + "/parameters", {**payload, "run_id": waiting["id"]}, expected=expected)
        self.assertEqual(self.request(self.endpoint)["configuration"], {})
        self.assertEqual(self.wait()["status"], "waiting_parameters")

    def test_ai_form_overrides_empty_editors_example_token_and_survives_input(self):
        definitions = {"appId": {"type": "string", "label": "应用 ID", "required": True, "description": "厂商认证"},
                       "appSecret": {"type": "secret", "label": "应用密钥", "required": True, "description": "厂商认证"}}
        self.actions = [{"action": "parameters", "message": "厂商认证参数", "parameters": definitions},
                        {"action": "ask", "message": "检查参数", "question": "继续吗？"}]
        self.start()
        waiting = self.wait("waiting_parameters")
        metadata = self.request(self.endpoint + "/parameters")
        self.assertEqual(metadata["parameters"], definitions)
        self.request(self.endpoint + "/ai/agent/response", {"run_id": waiting["id"],
            "configuration": {"appId": "synthetic-id", "appSecret": "synthetic-secret"}})
        self.wait("waiting_user")
        self.assertEqual(self.request(self.endpoint + "/parameters")["parameters"], definitions)

    def test_legacy_probe_is_projected_on_restart_without_network_replay(self):
        self.actions = [{"action": "ask", "message": "Output", "question": "Choose an output"}]
        self.start()
        run = self.wait("waiting_user")
        self.server.agent.close()
        path = self.workspace / "ai/agent-continuation.json"
        saved = json.loads(path.read_text())
        saved["messages"].append({"role": "user", "content": json.dumps({
            "tool_result": "probe", "result": {"status": "succeeded", "script": "OLD_SCRIPT",
            "stdout": json.dumps({"http_status": 200, "data": [{"name": "PRIVATE_USER"}]})}})})
        path.write_text(json.dumps(saved))
        self.server.agent = AgentSessions(self.server.catalog, self.ai)
        self.assertEqual(self.wait()["status"], "waiting_user")
        self.actions = [{"action": "answer", "message": "Updated"}]
        self.request(self.endpoint + "/ai/agent/response", {"run_id": run["id"], "message": "Keep JSON"})
        self.wait("succeeded")
        text = json.dumps(self.contexts[-1])
        self.assertIn("http_status", text)
        self.assertNotIn("PRIVATE_USER", text)
        self.assertNotIn("OLD_SCRIPT", text)
        self.assertFalse(self.requests)

    def test_waiting_task_survives_manager_restart_with_credentials_editable(self):
        self.actions = [{"action": "parameters", "message": "认证参数", "parameters": {
            "appSecret": {"type": "secret", "required": True, "label": "密钥", "description": "认证"}}},
            {"action": "ask", "message": "等待继续", "question": "继续吗？"}]
        self.start()
        waiting = self.wait("waiting_parameters")
        self.request(self.endpoint + "/ai/agent/response", {"run_id": waiting["id"],
            "configuration": {"appSecret": "synthetic-restart-secret"}})
        self.wait("waiting_user")
        self.server.agent.close()
        self.server.agent = AgentSessions(self.server.catalog, self.ai)
        restored = self.request(self.endpoint + "/ai/agent")["run"]
        self.assertEqual(restored["status"], "waiting_user")
        self.assertEqual(restored["id"], waiting["id"])
        metadata = self.request(self.endpoint + "/parameters")
        self.assertEqual(metadata["configuration"]["appSecret"], "synthetic-restart-secret")
        self.assertEqual(set(metadata["parameters"]), {"appSecret"})
        self.assertNotIn("synthetic-restart-secret", (self.workspace / "ai/agent-continuation.json").read_text())
        self.actions = [{"action": "probe", "message": "继续原地址", "code": self.probe()},
                        {"action": "answer", "message": "恢复成功"}]
        self.request(self.endpoint + "/ai/agent/response", {"run_id": waiting["id"], "message": "继续"})
        self.assertEqual(self.wait("succeeded")["id"], waiting["id"])
        self.assertTrue(self.requests)

    def test_real_probe_failed_candidate_repair_and_commit_without_publication_or_target_writes(self):
        original = self.request(self.endpoint)
        protected = {path: path.read_bytes() for path in self.directory.rglob("*.db")}
        self.actions = [
            {"action": "probe", "message": "Read a real response", "code": self.probe()},
            {"action": "connector", "message": "Validate initial candidate", "code": self.connector(invalid=True)},
            {"action": "connector", "message": "Repair the integer mapping", "code": self.connector()},
            {"action": "finish", "message": "Verified the response and connector; pagination is not part of this endpoint."},
        ]
        self.start()
        run = self.wait("succeeded")
        stages = [event["stage"] for event in run["events"]]
        self.assertIn("probe_result", stages)
        results = [event["result"]["status"] for event in run["events"] if event["stage"] == "debug_result"]
        self.assertEqual(results, ["failed", "succeeded"])
        self.assertEqual(run["debug"]["records_read"], 1)
        self.assertTrue(run["debug"]["tables"][0]["records"])
        for context in self.contexts:
            for message in context:
                if message["role"] != "user":
                    continue
                try:
                    observation = json.loads(message["content"])
                except ValueError:
                    continue
                if observation.get("tool_result") == "connector":
                    self.assertTrue(observation["result"]["record_values_omitted"])
                    for table in observation["result"].get("tables", []):
                        self.assertNotIn("records", table)
                        self.assertNotIn("json_records", table)
        self.assertGreaterEqual(len(self.requests), 3)
        saved = self.request(self.endpoint)
        self.assertNotEqual(saved["revision"], original["revision"])
        self.assertEqual(saved["code"], self.connector())
        self.assertEqual(saved["debug"]["status"], "succeeded")
        self.assertEqual(saved["debug"]["revision"], saved["revision"])
        self.assertIsNone(saved["published"])
        self.assertEqual({path: path.read_bytes() for path in self.directory.rglob("*.db")}, protected)
        self.assertEqual(len(self.request(self.endpoint + "/ai")["thread"]["messages"]), 2)

    def test_debugged_agent_source_can_be_published_and_synced_explicitly(self):
        self.actions = [{"action": "connector", "message": "Build source", "code": self.connector()},
                        {"action": "finish", "message": "Debugged"}]
        self.start()
        run = self.wait("succeeded")
        self.assertNotIn("validation_key", run["debug"])
        self.request(self.endpoint + "/publish", {"revision": run["source_revision"]})
        table = self.request("/api/sync-tables", {
            "name": "AI items", "source_id": self.identifier, "source_table": "items",
        })
        endpoint = "/api/sync-tables/" + table["id"]
        started = self.request(endpoint + "/run", {})
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = self.request("/api/catalog/runs/" + started["id"])
            if result["status"] != "running":
                break
            time.sleep(0.03)
        self.assertEqual(result["status"], "succeeded", result.get("error"))
        self.assertEqual(self.request(endpoint + "/data")["count"], 1)

    def test_model_timeout_retries_once_with_probe_evidence_and_without_repeating_probe(self):
        self.actions = [
            {"action": "probe", "message": "Inspect response", "code": self.probe()},
            AiError(504, "AI 回复超时"),
            {"action": "connector", "message": "Build from retained evidence", "code": self.connector()},
            {"action": "finish", "message": "Debugged and saved"},
        ]
        self.start()
        run = self.wait("succeeded")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(sum(event["stage"] == "probe_result" for event in run["events"]), 1)
        self.assertTrue(any("自动重试一次" in event["message"] for event in run["events"]))
        retry_context = self.contexts[2]
        observations = [json.loads(item["content"]) for item in retry_context if item["role"] == "user"]
        self.assertTrue(any(item.get("tool_result") == "probe" for item in observations))
        self.assertTrue(any(item.get("tool_result") == "model_timeout" for item in observations))
        self.assertIsNone(self.request(self.endpoint)["published"])

    def test_second_model_timeout_fails_without_unbounded_retries(self):
        original = self.request(self.endpoint)
        self.actions = [AiError(504, "AI 回复超时"), AiError(504, "AI 回复超时")]
        self.start()
        run = self.wait("failed")
        self.assertEqual(len(self.contexts), 2)
        self.assertIn("AI 回复超时", run["error"])
        self.assertEqual(self.request(self.endpoint)["revision"], original["revision"])
        self.assertEqual(len(self.requests), 0)

    def test_parameters_wait_for_safe_form_resume_without_leaking_credentials(self):
        secret = "synthetic-user-token-4892"
        self.actions = [
            {"action": "parameters", "message": "Authentication is required", "parameters": {"api_token": {"type": "secret", "label": "API Token", "required": True, "description": "Authentication"}}},
            {"action": "probe", "message": "Probe authenticated endpoint", "code": self.probe(secret=True)},
            {"action": "connector", "message": "Validate authenticated source", "code": self.connector(secret=True)},
            {"action": "finish", "message": "Authenticated source validated"},
        ]
        self.start()
        waiting = self.wait("waiting_parameters")
        self.assertFalse(self.requests)
        self.request(self.endpoint + "/ai/agent/response", {"run_id": waiting["id"], "configuration": {}}, expected=400)
        self.request(self.endpoint + "/ai/agent/response", {"run_id": waiting["id"], "configuration": {"api_token": secret}})
        run = self.wait("succeeded")
        self.assertTrue(all(request["authorization"] == "Bearer " + secret for request in self.requests))
        self.assertNotIn(secret, json.dumps(run))
        self.assertNotIn(secret, json.dumps(self.contexts))
        self.assertNotIn(secret, (self.workspace / "ai" / "agent.json").read_text())
        self.assertNotIn(secret, json.dumps(self.request(self.endpoint + "/ai")))
        self.assertEqual(self.request(self.endpoint)["configuration"]["api_token"], secret)

    def test_ask_resumes_same_run_and_preserves_previous_conversation(self):
        previous = {"id": "old", "created_at": "2026-01-01T00:00:00Z"}
        self.ai._write(self.workspace, {"messages": [
            {**previous, "role": "user", "content": "Preserve previous requirement"},
            {**previous, "role": "assistant", "content": "Previous answer", "code": None, "base_code_hash": "old"},
        ]})
        self.actions = [{"action": "ask", "message": "Need a business decision", "question": "Should this be full refresh?"}]
        initial = self.start()
        waiting = self.wait("waiting_user")
        self.assertEqual(waiting["id"], initial["id"])
        self.actions = [{"action": "connector", "message": "Build full refresh", "code": self.connector()}, {"action": "finish", "message": "Done"}]
        self.request(self.endpoint + "/ai/agent/response", {"run_id": waiting["id"], "message": "Yes, full refresh"})
        done = self.wait("succeeded")
        self.assertEqual(done["id"], initial["id"])
        history = self.request(self.endpoint + "/ai")["thread"]["messages"]
        self.assertEqual(history[0]["content"], "Preserve previous requirement")
        self.assertEqual(len(history), 4)
        self.assertIn("Yes, full refresh", json.dumps(self.contexts))

    def test_cancel_stops_real_probe_and_does_not_apply_candidate(self):
        original = self.request(self.endpoint)
        self.actions = [{"action": "probe", "message": "Run a bounded slow probe", "code": self.probe() + "\nimport time\ntime.sleep(10)\n"}]
        self.start()
        deadline = time.monotonic() + 10
        while not self.requests and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.requests)
        running = self.request(self.endpoint + "/ai/agent")["run"]
        self.request(self.endpoint + "/ai/agent/cancel", {"run_id": running["id"]})
        self.assertEqual(self.wait()["status"], "cancelled")
        self.server.agent.sessions[self.identifier]["thread"].join(timeout=3)
        self.assertFalse(self.server.agent.sessions[self.identifier]["thread"].is_alive())
        self.assertEqual(self.request(self.endpoint)["code"], original["code"])

    def test_external_draft_edit_is_not_overwritten_by_model_result(self):
        entered = threading.Event()
        released = threading.Event()
        self.addCleanup(released.set)

        def delayed_action():
            entered.set()
            released.wait(5)
            return {"action": "connector", "message": "A stale candidate", "code": self.connector()}

        self.action_handler = delayed_action
        self.start()
        self.assertTrue(entered.wait(5))
        external = self.request(self.endpoint, {"code": "# User's new draft\n" + self.connector()})
        released.set()
        run = self.wait("failed")
        self.assertIn("草稿或依赖已变化", run["error"])
        self.assertEqual(self.request(self.endpoint)["code"], external["code"])
        self.assertFalse(self.requests)

    def test_probe_completion_is_not_labeled_as_api_success(self):
        self.actions = [
            {"action": "probe", "message": "Classify the request failure", "code": "print('{\"result\":\"connection_failed\"}')"},
            {"action": "ask", "message": "Request did not succeed", "question": "Please provide the documented API details"},
        ]
        self.start()
        run = self.wait("waiting_user")
        observation = next(event for event in run["events"] if event["stage"] == "probe_result")
        self.assertIn("执行完成", observation["message"])
        self.assertNotIn("试调成功", observation["message"])
        self.assertIn("connection_failed", observation["result"]["stdout"])

    def test_finish_without_successful_debug_cannot_commit(self):
        original = self.request(self.endpoint)
        self.actions = [{"action": "finish", "message": "Pretend done"}, {"action": "ask", "message": "Need source rules", "question": "Provide source rules"}]
        self.start()
        run = self.wait("waiting_user")
        self.assertNotEqual(run["status"], "succeeded")
        self.assertIsNone(self.request(self.endpoint)["debug"])
        self.assertEqual(self.request(self.endpoint)["code"], original["code"])
        self.assertIn("未有成功调试", json.dumps(self.contexts, ensure_ascii=False))

    def test_explanation_answer_completes_without_applying_code_or_running_api(self):
        original = self.request(self.endpoint)
        self.actions = [{"action": "answer", "message": "Source declares the connector; Table declares a logical source table; read implements extraction."}]
        self.start("Explain Source, Table, and read in this connector")
        run = self.wait("succeeded")
        self.assertNotIn("code", run)
        self.assertNotIn("debug", run)
        self.assertFalse(self.requests)
        saved = self.request(self.endpoint)
        self.assertEqual(saved["revision"], original["revision"])
        self.assertEqual(saved["code"], original["code"])
        self.assertEqual(saved["debug"], original["debug"])
        self.assertEqual(saved["published"], original["published"])
        history = self.request(self.endpoint + "/ai")["thread"]["messages"]
        self.assertEqual(history[-1]["content"], run["message"])
        self.assertIsNone(history[-1]["code"])

    def test_parameter_change_requires_another_real_debug_before_finish(self):
        code = self.connector().replace("parameters={}", 'parameters={"region": {"type": "string"}}')
        marker = '        return RequestSpec('
        indent = marker[:len(marker) - len(marker.lstrip())]
        code = code.replace(marker, indent + 'if ctx.config.get("region") == "domestic": raise ValueError("unsupported region")\n' + marker)
        self.actions = [
            {"action": "connector", "message": "Initial debug", "code": code},
            {"action": "parameters", "message": "Choose region",
             "parameters": {"region": {"type": "string", "label": "Region", "required": True}}},
            {"action": "finish", "message": "Done"},
        ]
        self.start()
        waiting = self.wait("waiting_parameters")
        self.assertEqual(waiting["debug"]["status"], "succeeded")
        self.request(self.endpoint + "/ai/agent/response",
                     {"run_id": waiting["id"], "configuration": {"region": "domestic"}})
        run = self.wait("waiting_user")
        self.assertEqual([e["result"]["status"] for e in run["events"] if e["stage"] == "debug_result"],
                         ["succeeded", "failed"])
        self.assertNotEqual(self.request(self.endpoint)["code"], code)
        self.assertIsNone(self.request(self.endpoint)["debug"])

    def test_parameters_preserve_status_and_redact_custom_secrets_across_restart(self):
        secret = "operator-credential-value"
        self.actions = [
            {"action": "parameters", "message": "Setup", "parameters": {
                "region": {"type": "string"}, "passphrase": {"type": "secret"}}},
            {"action": "ask", "message": "Choose business rule", "question": "Use us region?"},
        ]
        self.start()
        waiting = self.wait("waiting_parameters")
        self.request(self.endpoint + "/ai/agent/response",
                     {"run_id": waiting["id"], "configuration": {"region": "us", "passphrase": secret}})
        run = self.wait()
        self.assertEqual(run["status"], "waiting_user")
        self.assertIn("us region", run["question"])
        self.server.agent.close()
        self.server.agent = AgentSessions(self.server.catalog, self.ai)
        self.assertEqual(self.wait()["status"], "waiting_user")
        self.actions = [{"action": "answer", "message": "OK"}]
        self.request(self.endpoint + "/ai/agent/response",
                     {"run_id": waiting["id"], "message": "Use us region " + secret})
        done = self.wait("succeeded")
        self.assertNotIn(secret, json.dumps(done))
        self.assertNotIn(secret, json.dumps(self.contexts))
        self.assertNotIn(secret, json.dumps(self.request(self.endpoint + "/ai")))
        self.assertIn("us region", done["request"])

    def test_reset_removes_task_and_history_but_not_source(self):
        self.actions = [{"action": "ask", "message": "Please choose", "question": "Which API?"}]
        self.start()
        waiting = self.wait("waiting_user")
        self.request(self.endpoint + "/ai/reset", {}, expected=409)
        self.request(self.endpoint + "/ai/agent/cancel", {"run_id": waiting["id"]})
        source = self.request(self.endpoint)
        self.assertEqual(self.request(self.endpoint + "/ai/reset", {}), {"thread": {"messages": []}})
        self.assertIsNone(self.request(self.endpoint + "/ai/agent")["run"])
        self.assertFalse((self.workspace / "ai" / "agent.json").exists())
        self.assertFalse((self.workspace / "ai" / "agent-continuation.json").exists())
        self.assertEqual(source["revision"], self.request(self.endpoint)["revision"])
        self.server.agent = AgentSessions(self.server.catalog, self.ai)
        self.assertIsNone(self.request(self.endpoint + "/ai/agent")["run"])

    def test_gateway_auth_failure_does_not_retry_as_a_format_error(self):
        self.actions = [AiError(502, "AI 服务认证失败", kind="auth")]
        self.start()
        self.assertIn("认证失败", self.wait()["error"])
        self.assertEqual(len(self.contexts), 1)

    def test_protocol_repair_is_bounded(self):
        self.actions = [AiError(502, "格式问题", kind="invalid_action") for _ in range(5)]
        self.start()
        self.assertIn("格式问题", self.wait("failed")["error"])
        self.assertEqual(len(self.contexts), 3)

    def test_status_and_agent_routes_enforce_local_request_contract(self):
        self.assertTrue(self.request("/api/ai/status")["agent_enabled"])
        routes = [(self.endpoint + "/ai/agent", None), (self.endpoint + "/ai/agent", {"message": "Read data"}),
                  (self.endpoint + "/ai/agent/response", {"run_id": "unknown", "message": "answer"}),
                  (self.endpoint + "/ai/agent/cancel", {"run_id": "unknown"})]
        for route, payload in routes:
            for headers in ({"Host": "outside.example"}, {"Origin": "https://outside.example"}):
                with self.subTest(route=route, headers=headers):
                    self.request(route, payload, headers=headers, expected=403)
            if payload is not None:
                self.request(route, payload, headers={"X-Connector-Demo": ""}, expected=403)
                self.request(route, payload, headers={"Content-Type": "text/plain"}, expected=415)
        self.request("/api/sources/missing/ai/agent", expected=404)
        self.assertFalse(self.contexts)


    def test_timeline_survives_completion_and_retains_user_choice_for_followup(self):
        self.actions = [{"action": "probe", "message": "Inspect response", "code": self.probe()},
                        {"action": "ask", "message": "需要确认输出方式", "question": "保留 JSON 还是拆成子表？"}]
        self.start("创建连接器 " + self.origin + "/items")
        waiting = self.wait("waiting_user")
        self.actions = [{"action": "answer", "message": "已记住你的输出选择"}]
        self.request(self.endpoint + "/ai/agent/response", {"run_id": waiting["id"], "message": "保留 JSON"})
        done = self.wait("succeeded")
        history = self.request(self.endpoint + "/ai")["thread"]["messages"]
        archive = history[-1]["agent_run"]
        self.assertEqual(history[-1]["run_id"], done["id"])
        self.assertEqual(history[-2]["content"], "创建连接器 " + self.origin + "/items")
        stages = [event["stage"] for event in archive["events"]]
        self.assertLess(stages.index("question"), stages.index("user_answer"))
        probe = next(event for event in archive["events"] if event["stage"] == "probe_result")
        started = next(event for event in archive["events"] if event["stage"] == "probing")
        self.assertEqual(probe["action_id"], started["action_id"])
        self.assertGreaterEqual(probe["duration_seconds"], 0)
        self.assertEqual(archive["outcome"], "answer")
        self.actions = [{"action": "answer", "message": "继续沿用 JSON 方式"}]
        self.start("继续说明刚才的选择")
        self.wait("succeeded")
        self.assertTrue(any("用户补充：保留 JSON" in item["content"] for item in self.contexts[-1]))


if __name__ == "__main__":
    unittest.main()
