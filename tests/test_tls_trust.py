import importlib.util
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from connector_demo.runtime.tls_trust import tls_environment


class TlsEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="connector-tls-env-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bundle = self.root / "roots.pem"
        self.bundle.write_text("fixture CA path")
        self.clean = patch.dict(os.environ, {}, clear=True)
        self.clean.start()
        self.addCleanup(self.clean.stop)

    def paths(self, cafile=None, capath=None):
        return ssl.DefaultVerifyPaths(cafile, capath, "SSL_CERT_FILE", "/missing/ca.pem", "SSL_CERT_DIR", "/missing/certs")

    def test_fallback_uses_public_roots_without_copying_service_environment(self):
        with patch.dict(os.environ, {"SERVICE_SECRET": "private"}), patch(
            "connector_demo.runtime.tls_trust.ssl.get_default_verify_paths", return_value=self.paths()
        ), patch("connector_demo.runtime.tls_trust._certifi_bundle", return_value=str(self.bundle)):
            original = {"PATH": "/usr/bin"}
            result = tls_environment(original)
        self.assertEqual(original, {"PATH": "/usr/bin"})
        self.assertEqual(result, {"PATH": "/usr/bin", "SSL_CERT_FILE": str(self.bundle), "REQUESTS_CA_BUNDLE": str(self.bundle)})
        self.assertNotIn("SERVICE_SECRET", result)

    def test_explicit_parent_ca_is_retained_even_if_invalid(self):
        with patch.dict(os.environ, {"SSL_CERT_FILE": "/administrator/missing.pem"}):
            result = tls_environment({})
        self.assertEqual(result["SSL_CERT_FILE"], "/administrator/missing.pem")
        self.assertEqual(result["REQUESTS_CA_BUNDLE"], "/administrator/missing.pem")

    def test_explicit_requests_ca_is_used_by_standard_library_too(self):
        with patch.dict(os.environ, {"REQUESTS_CA_BUNDLE": str(self.bundle)}):
            result = tls_environment({})
        self.assertEqual(result["SSL_CERT_FILE"], str(self.bundle))

    def test_explicit_distinct_stores_are_not_overwritten(self):
        result = tls_environment({"SSL_CERT_FILE": "ssl.pem", "REQUESTS_CA_BUNDLE": "requests.pem"})
        self.assertEqual(result, {"SSL_CERT_FILE": "ssl.pem", "REQUESTS_CA_BUNDLE": "requests.pem"})

    def test_explicit_ssl_directory_and_requests_directory_stay_directories(self):
        for settings in ({"SSL_CERT_DIR": str(self.root)}, {"REQUESTS_CA_BUNDLE": str(self.root)}):
            with self.subTest(settings=settings):
                result = tls_environment(settings)
                self.assertEqual(result["SSL_CERT_DIR"], str(self.root))
                self.assertEqual(result["REQUESTS_CA_BUNDLE"], str(self.root))
                self.assertNotIn("SSL_CERT_FILE", result)

    def test_existing_system_file_has_priority_over_certifi(self):
        with patch("connector_demo.runtime.tls_trust.ssl.get_default_verify_paths", return_value=self.paths(str(self.bundle))), patch(
            "connector_demo.runtime.tls_trust._certifi_bundle"
        ) as fallback:
            result = tls_environment({})
        self.assertEqual(result["SSL_CERT_FILE"], str(self.bundle))
        fallback.assert_not_called()

    def test_existing_system_directory_has_priority_over_certifi(self):
        with patch("connector_demo.runtime.tls_trust.ssl.get_default_verify_paths", return_value=self.paths(capath=str(self.root))), patch(
            "connector_demo.runtime.tls_trust._certifi_bundle"
        ) as fallback:
            result = tls_environment({})
        self.assertEqual(result["SSL_CERT_DIR"], str(self.root))
        self.assertNotIn("SSL_CERT_FILE", result)
        fallback.assert_not_called()

    def test_no_store_does_not_disable_verification(self):
        with patch("connector_demo.runtime.tls_trust.ssl.get_default_verify_paths", return_value=self.paths()), patch(
            "connector_demo.runtime.tls_trust._certifi_bundle", return_value=None
        ):
            result = tls_environment({})
        self.assertEqual(result, {})
        self.assertEqual(ssl.create_default_context().verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ssl.create_default_context().check_hostname)


@unittest.skipUnless(shutil.which("openssl"), "openssl is needed to create local TLS fixtures")
class VerifiedLocalTlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="connector-local-tls-")
        cls.root = Path(cls.temporary.name)
        cls.key = cls.root / "server.key"
        cls.cert = cls.root / "server.pem"
        config = cls.root / "openssl.cnf"
        config.write_text("[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n[dn]\nCN=localhost\n[ext]\nsubjectAltName=DNS:localhost\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,digitalSignature,keyEncipherment,keyCertSign\n")
        subprocess.run([shutil.which("openssl"), "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-keyout", str(cls.key), "-out", str(cls.cert), "-config", str(config)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *args):
                pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cls.cert, cls.key)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        cls.temporary.cleanup()

    def run_client(self, host="localhost", requests=False, trusted=True):
        url = f"https://{host}:{self.server.server_port}/"
        client = ("import requests; print(requests.get(" + repr(url) + ",timeout=3).status_code)" if requests else
                  "from urllib.request import urlopen; print(urlopen(" + repr(url) + ",timeout=3).status)")
        script = "import ssl; c=ssl.create_default_context(); assert c.check_hostname and c.verify_mode == ssl.CERT_REQUIRED; " + client
        with patch.dict(os.environ, {}, clear=True):
            environment = tls_environment({"NO_PROXY": "*", "no_proxy": "*", **({"SSL_CERT_FILE": str(self.cert)} if trusted else {})})
        return subprocess.run([sys.executable, "-I", "-c", script], env=environment, capture_output=True, text=True, timeout=7)

    def test_standard_library_accepts_explicit_trusted_ca(self):
        result = self.run_client()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("200", result.stdout)

    def test_probe_worker_reads_explicit_ca_outside_its_temporary_workspace(self):
        from connector_demo.runtime.ai_probe import run_probe

        origin = f"https://localhost:{self.server.server_port}"
        script = f'''import json
import ssl
from urllib.request import urlopen
context = ssl.create_default_context()
assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
with urlopen({origin!r}, timeout=3) as response:
    print(json.dumps({{"status": response.status, "data": json.load(response)}}))
'''
        with patch.dict(os.environ, {"SSL_CERT_FILE": str(self.cert)}, clear=True):
            result = run_probe(script, {}, allowed_origins=[origin], timeout_seconds=5)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertIn('"status": 200', result["stdout"])
        self.assertIn('"ok": true', result["stdout"])

    def test_restricted_and_normal_source_workers_share_the_explicit_ca(self):
        from connector_demo.runtime.executor import debug

        origin = f"https://localhost:{self.server.server_port}"
        with tempfile.TemporaryDirectory(prefix="connector-tls-source-") as directory:
            connector = Path(directory) / "connector.py"
            configuration = Path(directory) / "configuration.json"
            configuration.write_text("{}")
            connector.write_text(f'''import json
import ssl
from urllib.request import urlopen
from connector_demo.sdk import Source, Table

def read_items(ctx):
    context = ssl.create_default_context()
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    with urlopen({origin!r}, timeout=3) as response:
        data = json.load(response)
    ctx.emit(table="items", record={{"id": "synthetic", "ok": data["ok"]}})

source = Source(name="TLS fixture", tables=[Table(name="items", schema={{"id":"STRING", "ok":"BOOLEAN"}}, primary_key=["id"], sync_type="full_refresh", read=read_items)])
''')
            for policy in (None, {"allowed_origins": [origin]}):
                with self.subTest(restricted=policy is not None), patch.dict(
                    os.environ, {"SSL_CERT_FILE": str(self.cert)}, clear=True
                ):
                    result = debug(connector, configuration, timeout_seconds=5, execution_policy=policy)
                    self.assertEqual(result["records_read"], 1)
                    self.assertEqual(result["tables"][0]["records"], [{"id": "synthetic", "ok": True}])

    def test_untrusted_certificate_is_rejected(self):
        result = self.run_client(trusted=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CERTIFICATE_VERIFY_FAILED", result.stderr)

    def test_hostname_mismatch_is_still_rejected(self):
        result = self.run_client(host="127.0.0.1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CERTIFICATE_VERIFY_FAILED", result.stderr)

    @unittest.skipUnless(importlib.util.find_spec("requests"), "requests is optional")
    def test_requests_uses_same_explicit_ca(self):
        result = self.run_client(requests=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
