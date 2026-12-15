import json
import unittest
from connector_demo.web.ai_agent_tools import tool_observation, tool_summary, history_run

class AgentToolEvidenceTests(unittest.TestCase):
    def test_large_output_keeps_status_and_diagnosis_without_records(self):
        result = {"status":"failed", "error":"Schema mismatch", "error_stage":"parse", "stdout":"A"*90000,
                  "tables":[{"table":"items", "columns":{"x":"STRING"}, "records":[{"x":"PRIVATE_SAMPLE"}], "json_records":[{"x":"PRIVATE_SAMPLE"}]}]}
        observed=tool_observation("connector", result)
        self.assertEqual(observed["result"]["error_stage"],"parse")
        self.assertNotIn("PRIVATE_SAMPLE", json.dumps(observed))
        self.assertLess(len(json.dumps(observed)),42000)
        self.assertTrue(observed["result"]["record_values_omitted"])
        self.assertIn("PRIVATE_SAMPLE", json.dumps(result))

    def test_probe_summary_does_not_claim_business_success(self):
        summary=tool_summary("probe",{"status":"succeeded","stdout":'{"http_status":401}'})
        self.assertIn("脚本",summary)
        self.assertNotIn("API 成功",summary)

    def test_archive_keeps_turns_and_does_not_duplicate_code_or_debug_samples(self):
        run={"id":"x","code":"SOURCE_CODE","events":[{"stage":"user_answer","message":"choice"},
             {"stage":"debug_result","result":{"status":"succeeded","tables":[{"records":[{"id":"sensitive"}]}]}}]}
        saved=history_run(run)
        self.assertNotIn("SOURCE_CODE",json.dumps(saved))
        self.assertNotIn("sensitive",json.dumps(saved))
        self.assertEqual(saved["events"][0]["message"],"choice")

    def test_probe_keeps_auth_evidence_without_interpreting_business_codes(self):
        fact = {"step": "auth", "http_status": 200, "code": 40001, "subCode": 510013,
                "data": None, "token_present": False}
        raw = {"status": "succeeded", "stdout": json.dumps(dict(fact, access_token="PRIVATE_TOKEN")),
               "script": "PRIVATE_SCRIPT"}
        result = tool_observation("probe", raw)["result"]
        self.assertEqual(result["observations"], [fact])
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertIn("HTTP 200", tool_summary("probe", result))
        self.assertEqual(result, tool_observation("probe", dict(result, script="PRIVATE_SCRIPT"))["result"])

    def test_probe_preserves_order_on_timeout_and_suppresses_values(self):
        lines = [{"step": "auth", "http_status": 200, "token_present": True},
                 {"step": "page", "status": 200, "body": {"code": 0, "data": [
                     {"id": 21, "email": "PRIVATE_PERSON", "items": [{"amount": 1.2}]},
                     {"id": 22, "email": None, "items": []}], "next_cursor": "PRIVATE_CURSOR"}},
                 {"step": "page", "http_status": 401, "data": [], "pagination": {"pageNum": 2}}]
        raw = {"status": "failed", "error_stage": "probe_execution_timeout",
               "stdout": "\n".join(map(json.dumps, lines)) + "\nPRIVATE_INVALID\n",
               "stderr": "TimeoutError: timed out on https://example.invalid/PRIVATE_URL"}
        result = tool_observation("probe", raw)["result"]
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertTrue(result["unparsed_output_omitted"])
        self.assertEqual(result["error_stage"], "probe_execution_timeout")
        self.assertIn("TimeoutError", result["stderr"])
        auth, first, second = result["observations"]
        self.assertTrue(auth["token_present"])
        self.assertEqual(first["data_count"], 2)
        self.assertEqual(first["data"][0]["items"], [{"amount": "number"}])
        self.assertEqual(first["data"][1]["email"], "null")
        self.assertTrue(first["next_cursor_present"])
        self.assertEqual(second["data"], [])
        self.assertEqual(second["pagination"], {"pageNum": 2})
        self.assertIn("HTTP 200 → 200 → 401", tool_summary("probe", result))

    def test_structured_contract_and_empty_output(self):
        fact = {"step": "data", "http_status": 200, "record_path": "data.items", "record_count": 2,
                "fields": {"id": "string", "amount": ["number", "null"]}, "nested_arrays": ["items"],
                "pagination": {"pageNum": 1, "totalNum": 2}}
        result = tool_observation("probe", {"stdout": json.dumps(fact)})["result"]
        self.assertEqual(result["observations"], [fact])
        self.assertEqual(tool_observation("probe", {"stdout": ""})["result"]["observations"], [])
        missing = {"status": "failed", "error_code": "missing_api_url", "instruction": "请提供 URL"}
        self.assertEqual(tool_observation("probe", missing)["result"]["instruction"], missing["instruction"])

    def test_failed_reader_reports_location_without_records_or_logs(self):
        raw = {"status": "failed", "error": "Reader items: parse phase, slice 2, page 3: Column items.x requires INTEGER",
               "tables": [{"name": "items", "records": [{"x": "PRIVATE_RECORD"}]}],
               "log": "PRIVATE_LOG", "parameters": {"token": "PRIVATE_SECRET"}}
        result = tool_observation("connector", raw)["result"]
        self.assertEqual(result["failure_location"], {"reader": "items", "phase": "parse", "slice": 2, "page": 3})
        self.assertIn("INTEGER", result["error"])
        self.assertNotIn("PRIVATE", json.dumps(result))
        rejected = tool_observation("connector", {"status": "failed", "error":
            "Reader users: request phase: GET /users failed with status 401; attempts=1"})["result"]
        self.assertEqual(rejected["http_status"], 401)
        self.assertEqual(rejected["failure_location"], {"reader": "users", "phase": "request"})

    def test_oversized_probe_keeps_status_and_omits_large_schema(self):
        raw = {"status": "failed", "stdout": json.dumps({"http_status": 401, "code": 10001,
               "fields": {"field%d" % i: "integer" for i in range(100)}})}
        observed = tool_observation("probe", raw, budget=800)
        self.assertLessEqual(len(json.dumps(observed, ensure_ascii=False)), 800)
        self.assertTrue(observed["result"]["truncated"])
        self.assertEqual(observed["result"]["observations"], [{"http_status": 401, "code": 10001}])
