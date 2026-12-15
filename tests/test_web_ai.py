import copy
import hashlib
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from connector_demo.web.server import create_server
from connector_demo.web.templates import STARTER_CODE


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class WebAiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="connector-web-ai-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.ai = Mock()
        self.ai.status.return_value = {"configured": True, "model": "test-model"}
        self.threads = {}
        self.ai.history.side_effect = self.ai_history
        self.ai.chat.side_effect = self.ai_chat
        self.ai.reset.side_effect = self.ai_reset
        self.service_patch = patch("connector_demo.web.server.AiService", return_value=self.ai)
        self.service_constructor = self.service_patch.start()
        self.addCleanup(self.service_patch.stop)
        self.server = create_server(project_root=PROJECT_ROOT, workspace=self.directory, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.api = f"http://127.0.0.1:{self.server.server_address[1]}"
        catalog = self.request("/api/catalog")
        self.source_id = catalog["sources"][0]["id"]
        self.table_id = catalog["sync_tables"][0]["id"]
        self.endpoint = "/api/sources/" + self.source_id
        self.studio = self.server.catalog.sources[self.source_id]["studio"]

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, path, payload=None, headers=None, expected=200):
        request_headers = {"Content-Type": "application/json", "X-Connector-Demo": "local-ui"}
        request_headers.update(headers or {})
        request = Request(self.api + path,
                          data=None if payload is None else json.dumps(payload).encode("utf-8"),
                          headers=request_headers)
        try:
            with urlopen(request, timeout=10) as response:
                self.assertEqual(response.status, expected)
                return json.load(response)
        except HTTPError as error:
            with error:
                result = json.load(error)
                self.assertEqual(error.code, expected, result)
                return result

    def ai_history(self, workspace):
        return {"thread": {"messages": copy.deepcopy(self.threads.get(str(workspace), []))}}

    def ai_chat(self, workspace, message, code):
        assistant = {"role": "assistant", "content": "Review this connector proposal.",
                     "code": code + "\nAI_PROPOSAL = True\n",
                     "base_code_hash": hashlib.sha256(code.encode("utf-8")).hexdigest()}
        self.threads.setdefault(str(workspace), []).extend([
            {"role": "user", "content": message}, assistant,
        ])
        return {**self.ai_history(workspace), "assistant": copy.deepcopy(assistant), "model": "test-model"}

    def ai_reset(self, workspace):
        self.threads[str(workspace)] = []
        return self.ai_history(workspace)

    def run_table(self):
        result = self.request("/api/sync-tables/" + self.table_id + "/run", {})
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            result = self.request("/api/catalog/runs/" + result["id"])
            if result["status"] != "running":
                self.assertEqual(result["status"], "succeeded", result.get("error"))
                return
            time.sleep(0.03)
        self.fail("Sync did not finish")

    def test_status_returns_only_public_model_metadata(self):
        result = self.request("/api/ai/status")

        self.assertEqual(result, {"configured": True, "model": "test-model"})
        self.service_constructor.assert_called_once_with(PROJECT_ROOT)
        self.ai.status.assert_called_once_with()
        self.ai.chat.assert_not_called()

    def test_unknown_source_is_rejected_before_ai_service_invocation(self):
        self.request("/api/sources/missing/ai", expected=404)
        self.request("/api/sources/missing/ai/messages", {"message": "Generate a connector"}, expected=404)
        self.request("/api/sources/missing/ai/reset", {}, expected=404)

        self.ai.history.assert_not_called()
        self.ai.chat.assert_not_called()
        self.ai.reset.assert_not_called()

    def test_new_blank_connector_generates_with_its_own_context_and_preserves_existing_source(self):
        existing = self.request(self.endpoint)
        tables_before = self.request("/api/catalog")["sync_tables"]
        source = self.request("/api/sources", {"name": "AI 连接器 1", "template": "blank"})
        self.assertNotEqual(source["id"], self.source_id)
        self.assertEqual(source["code"], STARTER_CODE)
        self.assertEqual(source["configuration"], {})
        self.assertEqual(source["tables"], [])
        self.assertIsNone(source["published"])
        self.assertIsNone(source["debug"])

        endpoint = "/api/sources/" + source["id"]
        self.request(endpoint + "/ai/messages", {"message": "从零编写一个公开 API 连接器"})

        workspace = self.server.catalog.sources[source["id"]]["studio"].workspace
        self.ai.chat.assert_called_once_with(workspace, "从零编写一个公开 API 连接器", STARTER_CODE)
        self.assertEqual(self.request(endpoint), source)
        self.assertEqual(self.request(self.endpoint), existing)
        self.assertEqual(self.request("/api/catalog")["sync_tables"], tables_before)
        self.assertEqual(self.request(self.endpoint + "/ai")["thread"]["messages"], [])
        self.assertEqual(len(self.request(endpoint + "/ai")["thread"]["messages"]), 2)

    def test_ai_routes_enforce_local_host_origin_and_post_headers(self):
        routes = [("/api/ai/status", None), (self.endpoint + "/ai", None),
                  (self.endpoint + "/ai/messages", {"message": "Improve pagination"}),
                  (self.endpoint + "/ai/reset", {})]
        for route, payload in routes:
            for headers in ({"Host": "outside.example"}, {"Origin": "https://outside.example"}):
                with self.subTest(route=route, headers=headers):
                    self.request(route, payload, headers=headers, expected=403)
        for route, payload in routes[2:]:
            self.request(route, payload, headers={"X-Connector-Demo": ""}, expected=403)
            self.request(route, payload, headers={"Content-Type": "text/plain"}, expected=415)

        self.assertEqual(self.ai.method_calls, [])

    def test_saved_current_and_published_secrets_are_removed_before_model_call(self):
        secrets = ["current-token-12345", "published-token-67890", "nested-password-12345",
                   "Bearer header-credential-12345"]
        with self.studio.lock:
            self.studio.settings["configuration"] = {
                "api_token": secrets[0], "password": {"value": secrets[2]},
                "headers": {"Authorization": secrets[3]}, "tenant": "public-example-tenant",
            }
            self.studio.settings["published"]["configuration"] = {"api_token": secrets[1]}
            self.studio._persist_settings()
        code = "\n".join(f"credential_{index} = {secret!r}" for index, secret in enumerate(secrets))
        message = "Please fix these literals: " + " ".join(secrets)

        self.request(self.endpoint + "/ai/messages", {"message": message, "code": code,
                                                      "configuration": {"extra": "never-forward"}})

        self.ai.chat.assert_called_once()
        forwarded = self.ai.chat.call_args.args
        self.assertEqual(forwarded[0], self.studio.workspace)
        self.assertEqual(len(forwarded), 3)
        self.assertEqual(self.ai.chat.call_args.kwargs, {})
        serialized = json.dumps(forwarded[1:])
        for secret in secrets:
            self.assertNotIn(secret, serialized)
        self.assertNotIn("never-forward", serialized)
        self.assertTrue(forwarded[1].startswith("Please fix these literals:"))

    def test_code_defaults_to_saved_draft_and_unsaved_code_is_only_proposed(self):
        saved = self.request(self.endpoint)
        result = self.request(self.endpoint + "/ai/messages", {"message": "Improve pagination"})

        self.ai.chat.assert_called_once_with(self.studio.workspace, "Improve pagination", saved["code"])
        self.assertEqual(result["assistant"]["base_code_hash"],
                         hashlib.sha256(saved["code"].encode("utf-8")).hexdigest())
        self.assertEqual(self.request(self.endpoint), saved)

        unsaved = saved["code"] + "\nUNSAVED_EDITOR_VALUE = True\n"
        result = self.request(self.endpoint + "/ai/messages", {"message": "Refine this code", "code": unsaved})
        self.assertEqual(self.ai.chat.call_args.args[2], unsaved)
        self.assertEqual(result["assistant"]["base_code_hash"],
                         hashlib.sha256(unsaved.encode("utf-8")).hexdigest())
        self.assertEqual(self.request(self.endpoint), saved)

    def test_generated_code_is_not_executed_and_preserves_debug_publication_and_sync_state(self):
        self.run_table()
        self.assertEqual(self.request(self.endpoint + "/debug", {})["debug"]["status"], "succeeded")
        source_before = self.request(self.endpoint)
        table_before = self.request("/api/sync-tables/" + self.table_id)
        history_before = copy.deepcopy(self.server.catalog.history)
        files_before = {path: path.read_bytes() for path in self.directory.rglob("*") if path.is_file()}
        api_requests = len(self.studio.demo_server.request_log)
        marker = self.directory / "ai-proposal-was-executed.txt"
        dangerous_proposal = f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n"
        self.ai.chat.side_effect = None
        self.ai.chat.return_value = {"thread": {"messages": []}, "assistant": {
            "role": "assistant", "content": "A proposal only.", "code": dangerous_proposal,
            "base_code_hash": hashlib.sha256(source_before["code"].encode("utf-8")).hexdigest(),
        }, "model": "test-model"}

        result = self.request(self.endpoint + "/ai/messages", {"message": "Create a connector"})

        self.assertEqual(result["assistant"]["code"], dangerous_proposal)
        self.assertFalse(marker.exists())
        self.assertEqual(self.request(self.endpoint), source_before)
        self.assertEqual(self.request("/api/sync-tables/" + self.table_id), table_before)
        self.assertEqual(self.server.catalog.history, history_before)
        self.assertEqual(len(self.studio.demo_server.request_log), api_requests)
        self.assertEqual({path: path.read_bytes() for path in self.directory.rglob("*") if path.is_file()}, files_before)

    def test_history_and_reset_are_scoped_to_each_source_workspace(self):
        second = self.request("/api/sources", {"name": "Independent AI conversation"})
        second_endpoint = "/api/sources/" + second["id"]
        second_workspace = self.server.catalog.sources[second["id"]]["studio"].workspace
        self.request(self.endpoint + "/ai/messages", {"message": "First source request"})
        self.request(second_endpoint + "/ai/messages", {"message": "Second source request"})

        first_history = self.request(self.endpoint + "/ai")
        second_history = self.request(second_endpoint + "/ai")
        self.assertEqual(first_history["thread"]["messages"][0]["content"], "First source request")
        self.assertEqual(second_history["thread"]["messages"][0]["content"], "Second source request")
        self.assertEqual(self.request(self.endpoint + "/ai/reset", {}), {"thread": {"messages": []}})
        self.assertEqual(self.request(self.endpoint + "/ai"), {"thread": {"messages": []}})
        self.assertEqual(self.request(second_endpoint + "/ai"), second_history)
        self.ai.reset.assert_called_once_with(self.studio.workspace)
        self.assertIn(((second_workspace,), {}), self.ai.history.call_args_list)

    def test_outgoing_history_proposals_and_service_errors_redact_saved_secrets(self):
        from connector_demo.web.ai import AiError

        secret = "saved-secret-must-not-leak"
        published_secret = "published-only-secret-must-not-leak"
        nested_secret = "nested-authorization-must-not-leak"
        self.request(self.endpoint, {"configuration": {"api_token": secret,
                                                      "headers": {"Authorization": nested_secret}}})
        with self.studio.lock:
            self.studio.settings["published"]["configuration"] = {"api_token": published_secret}
            self.studio._persist_settings()
        self.ai.history.side_effect = None
        self.ai.history.return_value = {"thread": {"messages": [{"role": "assistant", "content": secret,
                                                                 "code": f"token = {secret!r}"}]}}
        history = self.request(self.endpoint + "/ai")
        self.assertNotIn(secret, json.dumps(history))
        self.ai.chat.side_effect = None
        self.ai.chat.return_value = {"thread": {"messages": []}, "assistant": {
            "role": "assistant", "content": secret, "code": f"token = {secret!r}", "base_code_hash": "hash",
        }, "model": "test-model"}
        proposal = self.request(self.endpoint + "/ai/messages", {"message": "Create a proposal"})
        self.assertNotIn(secret, json.dumps(proposal))
        reflected_secrets = " ".join((secret, published_secret, nested_secret))
        for status in (409, 503):
            with self.subTest(status=status):
                self.ai.chat.side_effect = AiError(status, "AI service unavailable: " + reflected_secrets)
                error = self.request(self.endpoint + "/ai/messages", {"message": "Retry"}, expected=status)
                for credential in (secret, published_secret, nested_secret):
                    self.assertNotIn(credential, json.dumps(error))
        self.ai.history.side_effect = AiError(502, reflected_secrets)
        self.ai.reset.side_effect = AiError(502, reflected_secrets)
        for route, payload in ((self.endpoint + "/ai", None), (self.endpoint + "/ai/reset", {})):
            with self.subTest(route=route):
                error = self.request(route, payload, expected=502)
                for credential in (secret, published_secret, nested_secret):
                    self.assertNotIn(credential, json.dumps(error))

    def test_ai_request_does_not_block_saving_draft_or_mark_source_busy(self):
        entered = threading.Event()
        release = threading.Event()
        replies = []
        failures = []

        def delayed_reply(workspace, message, code):
            entered.set()
            if not release.wait(timeout=8):
                raise RuntimeError("Test did not release AI request")
            return self.ai_chat(workspace, message, code)

        def request_proposal():
            try:
                replies.append(self.request(self.endpoint + "/ai/messages", {"message": "Slow proposal"}))
            except Exception as error:
                failures.append(error)

        self.ai.chat.side_effect = delayed_reply
        worker = threading.Thread(target=request_proposal, daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(timeout=3))
            self.assertFalse(self.studio.busy)
            updated_code = self.studio.settings["code"] + "\nEDITED_WHILE_AI_RESPONDS = True\n"
            saved = self.request(self.endpoint, {"code": updated_code})
            self.assertEqual(saved["code"], updated_code)
        finally:
            release.set()
            worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(len(replies), 1)
        self.assertEqual(self.request(self.endpoint)["code"], updated_code)


if __name__ == "__main__":
    unittest.main()
