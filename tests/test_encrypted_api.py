import base64
import importlib.util
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

if importlib.util.find_spec("cryptography") is None:
    raise unittest.SkipTest("Install the encrypted-api optional dependency to test the encrypted API")

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from connector_demo.runtime.ai_probe import run_probe
from scripts.encrypted_trial_api import AAD, API_TOKEN, ENCRYPTION_KEY, EncryptedOrdersServer


class EncryptedApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="encrypted-api-test-")
        self.addCleanup(self.temporary.cleanup)
        self.log_path = Path(self.temporary.name) / "requests.jsonl"
        self.server = EncryptedOrdersServer(("127.0.0.1", 0), request_log=self.log_path)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.base_url = "http://127.0.0.1:" + str(self.server.server_address[1])

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def envelope(self, inner=None, key=ENCRYPTION_KEY, aad=AAD):
        if inner is None:
            inner = {"page_num": 1, "page_size": 2, "status": "all"}
        nonce = os.urandom(12)
        plaintext = json.dumps(inner, ensure_ascii=False).encode("utf-8")
        ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad)
        return {"nonce": base64.b64encode(nonce).decode("ascii"),
                "ciphertext": base64.b64encode(ciphertext).decode("ascii")}

    def request(self, body=None, *, path="/v1/orders/query", method="POST", token=API_TOKEN,
                content_type="application/json", raw=None):
        headers = {}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        if content_type is not None:
            headers["Content-Type"] = content_type
        if raw is None and body is not None:
            raw = json.dumps(body).encode("utf-8")
        request = Request(self.base_url + path, data=raw, headers=headers, method=method)
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            status = response.status
            text = response.read().decode("utf-8")
            try:
                payload = json.loads(text)
            except ValueError:
                payload = text
        return status, payload

    def test_health_and_documentation_are_public_and_query_requires_post(self):
        status, health = self.request(path="/health", method="GET", token=None)
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")
        status, documentation = self.request(path="/docs", method="GET", token=None)
        self.assertEqual(status, 200)
        self.assertIn("AES", json.dumps(documentation, ensure_ascii=False))
        for method in ("GET", "PUT", "DELETE"):
            with self.subTest(method=method):
                self.assertEqual(self.request(self.envelope(), method=method)[0], 405)
        self.assertEqual(self.request(self.envelope(), path="/missing")[0], 404)

    def test_encrypted_query_reads_all_pages_and_out_of_range_is_empty(self):
        records = []
        for page_num, expected_size, has_more in ((1, 2, True), (2, 2, True), (3, 1, False), (4, 0, False)):
            with self.subTest(page_num=page_num):
                status, result = self.request(self.envelope({"page_num": page_num, "page_size": 2, "status": "all"}))
                self.assertEqual(status, 200, result)
                self.assertEqual(result["code"], 0)
                self.assertEqual(len(result["rows"]), expected_size)
                self.assertEqual(result["pagination"], {
                    "page_num": page_num, "page_size": 2, "total": 5, "has_more": has_more,
                })
                records.extend(result["rows"])
        self.assertEqual(len(records), 5)
        self.assertEqual(len({row["order_id"] for row in records}), 5)
        self.assertEqual([row["status"] for row in records], ["paid", "pending", "shipped", "paid", "shipped"])

    def test_status_filter_is_applied_after_decrypting_request(self):
        for value, expected_count in (("paid", 2), ("pending", 1), ("shipped", 2)):
            with self.subTest(status=value):
                status, result = self.request(self.envelope({"page_num": 1, "page_size": 2, "status": value}))
                self.assertEqual(status, 200, result)
                self.assertEqual(result["pagination"]["total"], expected_count)
                self.assertFalse(result["pagination"]["has_more"])
                self.assertEqual(len(result["rows"]), expected_count)
                self.assertTrue(all(row["status"] == value for row in result["rows"]))

    def test_missing_or_wrong_authentication_is_rejected(self):
        for token in (None, "wrong-token"):
            with self.subTest(token=token):
                self.assertEqual(self.request(self.envelope(), token=token)[0], 401)

    def test_plaintext_and_malformed_envelopes_are_rejected(self):
        valid = self.envelope()
        invalid = [
            {"page_num": 1, "page_size": 2, "status": "all"},
            {"nonce": valid["nonce"]},
            {**valid, "extra": "unexpected"},
            {**valid, "nonce": "not base64!"},
            {**valid, "nonce": base64.b64encode(b"too-short").decode("ascii")},
            {**valid, "nonce": 12},
            {**valid, "ciphertext": "not base64!"},
            {**valid, "ciphertext": base64.b64encode(b"short").decode("ascii")},
        ]
        for body in invalid:
            with self.subTest(body=body):
                self.assertEqual(self.request(body)[0], 400)
        self.assertEqual(self.request(raw=b"{malformed")[0], 400)
        self.assertEqual(self.request(valid, content_type="text/plain")[0], 400)

    def test_wrong_key_tampered_ciphertext_and_wrong_aad_are_rejected(self):
        invalid = [self.envelope(key=bytes(reversed(range(32)))), self.envelope(aad=b"wrong-context")]
        tampered = self.envelope()
        ciphertext = bytearray(base64.b64decode(tampered["ciphertext"]))
        ciphertext[0] ^= 1
        tampered["ciphertext"] = base64.b64encode(ciphertext).decode("ascii")
        invalid.append(tampered)
        for body in invalid:
            with self.subTest(body=body):
                self.assertEqual(self.request(body)[0], 422)

    def test_decrypted_parameter_types_and_required_fields_are_validated(self):
        valid = {"page_num": 1, "page_size": 2, "status": "all"}
        invalid = [
            {"page_num": 1, "page_size": 2}, {**valid, "extra": True},
            {**valid, "page_num": True}, {**valid, "page_num": "1"},
            {**valid, "page_num": 1.0}, {**valid, "page_num": 0},
            {**valid, "page_size": False}, {**valid, "page_size": 0},
            {**valid, "page_size": 3}, {**valid, "status": "unknown"},
            {**valid, "status": None}, [],
        ]
        for inner in invalid:
            with self.subTest(inner=inner):
                self.assertEqual(self.request(self.envelope(inner))[0], 400)

    def test_request_log_contains_metadata_without_credentials_or_request_payload(self):
        body = self.envelope()
        self.assertEqual(self.request(body)[0], 200)
        logs = self.log_path.read_text(encoding="utf-8")
        self.assertTrue(logs.strip())
        for line in logs.splitlines():
            self.assertIsInstance(json.loads(line), dict)
        for secret in (API_TOKEN, base64.b64encode(ENCRYPTION_KEY).decode("ascii"), body["nonce"], body["ciphertext"]):
            self.assertNotIn(secret, logs)
        self.assertNotIn('"body"', logs)
        self.assertNotIn('"Authorization"', logs)
        self.assertIn("/v1/orders/query", logs)

    def test_restricted_ai_probe_can_import_crypto_and_make_an_encrypted_request(self):
        script = f'''import base64
import json
import os
from urllib.request import Request, urlopen
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
key = base64.b64decode(config["encryption_key"], validate=True)
nonce = os.urandom(12)
plaintext = json.dumps({{"page_num": 1, "page_size": 2, "status": "all"}}).encode("utf-8")
ciphertext = AESGCM(key).encrypt(nonce, plaintext, b"orders-query-v1")
body = {{"nonce": base64.b64encode(nonce).decode("ascii"), "ciphertext": base64.b64encode(ciphertext).decode("ascii")}}
request = Request({self.base_url + '/v1/orders/query'!r}, data=json.dumps(body).encode("utf-8"), method="POST", headers={{"Content-Type": "application/json", "Authorization": "Bearer " + config["api_token"]}})
with urlopen(request, timeout=5) as response:
    payload = json.load(response)
    print(json.dumps({{"code": payload["code"], "rows": len(payload["rows"]), "has_more": payload["pagination"]["has_more"]}}))
'''
        result = run_probe(script, {"api_token": API_TOKEN, "encryption_key": base64.b64encode(ENCRYPTION_KEY).decode("ascii")},
                           allowed_origins=[self.base_url], timeout_seconds=10)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(json.loads(result["stdout"]), {"code": 0, "rows": 2, "has_more": True})
        self.assertNotIn(API_TOKEN, json.dumps(result))


if __name__ == "__main__":
    unittest.main()
