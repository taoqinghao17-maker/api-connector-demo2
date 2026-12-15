import copy
import json
import re
import unittest
from pathlib import Path

from connector_demo.web.ai import AiError, AiService, MAX_CODE_CHARS
from connector_demo.web.ai_agent_model import AGENT_PROMPT, next_action
from connector_demo.web.ai import SYSTEM_PROMPT
from connector_demo.web.sdk_method_contract import SDK_METHOD_RULES


class FakeService:
    _redact = staticmethod(AiService._redact)

    def __init__(self, response):
        self.response = response
        self.calls = []

    def _configuration(self):
        return {"key": "gateway-private-credential", "model": "test"}

    def _complete(self, config, messages):
        self.calls.append((config, messages))
        return self.response


class AiAgentModelTests(unittest.TestCase):
    def action(self, action):
        return next_action(FakeService(json.dumps(action)), [{"role": "user", "content": "测试"}])

    def test_each_action(self):
        examples = [
            {"action": "probe", "message": "探测", "code": "print({'ok': True})"},
            {"action": "connector", "message": "生成", "code": "source = None"},
            {"action": "ask", "message": "缺起点", "question": "从何时开始？"},
            {"action": "finish", "message": "已收到平台验证结果"},
            {"action": "answer", "message": "Source 用于声明连接器信息"},
            {"action": "parameters", "message": "需要认证", "parameters": {
                "api_token": {"type": "secret", "label": "Token", "required": True, "description": "认证"},
                "count": {"type": "integer", "label": "数量", "required": False, "description": "", "default": 0},
                "enabled": {"type": "boolean", "label": "开关", "required": False, "description": "", "default": False},
            }},
        ]
        for value in examples:
            with self.subTest(value=value):
                self.assertEqual(self.action(value), value)

    def test_prompt_is_prepended_and_context_is_not_mutated(self):
        messages = [{"role": "system", "content": "Allowed origins: https://example.com"},
                    {"role": "user", "content": "gateway-private-credential"}]
        original = copy.deepcopy(messages)
        service = FakeService('{"action":"finish","message":"done"}')
        next_action(service, messages)
        self.assertEqual(messages, original)
        sent = service.calls[0][1]
        self.assertEqual(sent[0], {"role": "system", "content": AGENT_PROMPT})
        self.assertEqual(sent[2]["content"], "[REDACTED]")
        self.assertIn("ctx.emit_nested", AGENT_PROMPT)
        self.assertNotIn("你只能提出代码建议", AGENT_PROMPT)

    def test_output_is_redacted(self):
        result = self.action({"action": "probe", "message": "gateway-private-credential", "code": "value = 'gateway-private-credential'"})
        self.assertNotIn("gateway-private-credential", json.dumps(result))
        self.assertIn("[REDACTED]", result["code"])

    def test_method_contract_reaches_both_model_modes_and_copyable_guide(self):
        root = Path(__file__).resolve().parents[1]
        guide = (root / "src/connector_demo/web/static/sources-ui.js").read_text()
        copied_rules = json.loads(re.search(
            r"const SDK_METHOD_RULES = (\[[\s\S]*?\n\]);", guide
        ).group(1))
        self.assertEqual(copied_rules, list(SDK_METHOD_RULES))
        documentation = (root / "docs/connector_contract.md").read_text()
        for rule in SDK_METHOD_RULES:
            with self.subTest(rule=rule.split("：", 1)[0]):
                self.assertIn(rule, SYSTEM_PROMPT)
                self.assertIn(rule, AGENT_PROMPT)
                self.assertIn(rule, documentation)
        self.assertIn("...SDK_METHOD_RULES", guide)

    def test_strict_json_and_action_fields(self):
        invalid = [
            '```json\n{"action":"finish","message":"x"}\n```',
            '{"action":"finish","message":"x","message":"y"}',
            '{"action":"finish","message":"x","extra":NaN}',
            '{"action":"parameters","message":"x","parameters":{"x":{"type":"integer","label":"x","required":false,"description":"","default":Infinity}}}',
            '[]', 'null', '{"message":"old","code":"print(1)"}',
            '{"action":"finish","message":"x","code":"print(1)"}',
            '{"action":"probe","message":"x"}',
            '{"action":"unknown","message":"x"}',
            '{"action":"finish","message":" "}',
        ]
        for response in invalid:
            with self.subTest(response=response), self.assertRaises(AiError) as raised:
                next_action(FakeService(response), [{"role": "user", "content": "x"}])
            self.assertEqual(raised.exception.status, 502)

    def test_code_is_validated_without_execution(self):
        self.assertEqual(self.action({"action": "probe", "message": "x", "code": "raise RuntimeError('must not execute')"})["action"], "probe")
        for code in ["def broken(", "", "x" * (MAX_CODE_CHARS + 1), None]:
            with self.subTest(code=str(code)[:30]), self.assertRaises(AiError):
                self.action({"action": "connector", "message": "x", "code": code})

    def test_parameter_validation(self):
        base = {"type": "string", "label": "名称", "required": True, "description": "用途"}
        variants = [
            {}, [], {"x": {}},
            {"x": {**base, "type": "secret", "default": "hidden"}},
            {"x": {**base, "type": "integer", "default": False}},
            {"x": {**base, "type": "boolean", "default": 0}},
            {"x": {**base, "default": None}},
            {"x": {**base, "type": "float"}},
            {"x": {**base, "required": 1}},
            {"x": {**base, "extra": "ignored?"}},
            {"": base},
        ]
        for parameters in variants:
            with self.subTest(parameters=parameters), self.assertRaises(AiError):
                self.action({"action": "parameters", "message": "x", "parameters": parameters})

    def test_invalid_context_does_not_call_gateway(self):
        for messages in [None, [], [{"role": "tool", "content": "x"}],
                         [{"role": "user", "content": 3}], [{"role": "user", "content": "x", "extra": True}]]:
            service = FakeService("")
            with self.subTest(messages=messages), self.assertRaises(AiError) as raised:
                next_action(service, messages)
            self.assertEqual(raised.exception.status, 400)
            self.assertEqual(service.calls, [])


if __name__ == "__main__":
    unittest.main()
