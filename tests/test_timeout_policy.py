"""Regression tests for slow APIs and layered execution timeouts."""
import json
import logging
import socket
import ssl
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.error import URLError

from connector_demo.runtime.ai_probe import run_probe
from connector_demo.runtime.executor import debug
from connector_demo.sdk.http import HttpRuntime, RequestSpec


class TimeoutPolicyTests(unittest.TestCase):
    def context(self):
        return SimpleNamespace(reader=SimpleNamespace(name='query'), log=logging.getLogger('timeout-test'))

    def test_post_timeout_identifies_request_stage_without_credentials_or_replay(self):
        opener = MagicMock()
        opener.open.side_effect = URLError(TimeoutError('secret-token-and-url'))
        with patch('connector_demo.sdk.http.build_opener', return_value=opener):
            with self.assertRaisesRegex(RuntimeError, r'request timed out \(timeout=60s\).*attempts=1') as failure:
                HttpRuntime().send(RequestSpec(method='POST', url='https://example.com/query',
                                              json={'page': 1}), self.context())
        self.assertEqual(opener.open.call_count, 1)
        self.assertEqual(opener.open.call_args.kwargs['timeout'], 60)
        self.assertNotIn('secret-token', str(failure.exception))

    def test_explicit_timeout_retries_only_allowed_requests(self):
        opener = MagicMock()
        response = MagicMock()
        response.status, response.headers = 200, {}
        response.read.return_value = b'{"ok": true}'
        opener.open.side_effect = [URLError(socket.timeout('sensitive')), MagicMock(
            __enter__=MagicMock(return_value=response))]
        with patch('connector_demo.sdk.http.build_opener', return_value=opener):
            result = HttpRuntime().send(RequestSpec(url='https://example.com/query', timeout=2,
                                                    max_retries=1), self.context())
        self.assertEqual(result.json(), {'ok': True})
        self.assertEqual(opener.open.call_count, 2)
        self.assertTrue(all(c.kwargs['timeout'] == 2 for c in opener.open.call_args_list))

    def test_tls_dns_and_refused_are_not_misreported_as_timeout(self):
        errors = [(ssl.SSLCertVerificationError('secret-value'), 'TLS certificate verification failed'),
                  (socket.gaierror(-2, 'secret-value'), 'DNS resolution failed'),
                  (ConnectionRefusedError('secret-value'), 'connection refused')]
        for reason, message in errors:
            with self.subTest(kind=message):
                opener = MagicMock()
                opener.open.side_effect = URLError(reason)
                with patch('connector_demo.sdk.http.build_opener', return_value=opener):
                    with self.assertRaisesRegex(RuntimeError, message) as failure:
                        HttpRuntime().send(RequestSpec(url='https://example.com/query', max_retries=0), self.context())
                self.assertNotIn('secret-value', str(failure.exception))
                self.assertNotIn('timed out', str(failure.exception))

    def test_certificate_errors_are_not_retried(self):
        opener = MagicMock()
        opener.open.side_effect = URLError(ssl.SSLCertVerificationError('sensitive'))
        with patch('connector_demo.sdk.http.build_opener', return_value=opener):
            with self.assertRaisesRegex(RuntimeError, 'TLS certificate verification failed'):
                HttpRuntime().send(RequestSpec(url='https://example.com/query'), self.context())
        self.assertEqual(opener.open.call_count, 1)

    def test_normal_exit_retains_api_failure_evidence_and_injected_budget(self):
        result = run_probe("import json,sys\nprint(json.dumps({'status':'connection_failed',"
                           "'request_timeout':request_timeout_seconds,'budget':execution_timeout_seconds}))\n"
                           "sys.exit(0)", {}, allowed_origins=[])
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertEqual(result['stderr'], '')
        self.assertEqual(json.loads(result['stdout']), {'status': 'connection_failed',
                                                       'request_timeout': 60, 'budget': 180})
        self.assertEqual(result['timeout_seconds'], 180)
        failed = run_probe('raise SystemExit(7)', {}, allowed_origins=[])
        self.assertEqual(failed['status'], 'failed')
        self.assertIn('SystemExit: 7', failed['stderr'])

    def test_probe_wall_timeout_is_distinct_and_retains_partial_output(self):
        result = run_probe("import time\nprint('first-request-completed',flush=True)\ntime.sleep(10)",
                           {}, allowed_origins=[], timeout_seconds=0.3)
        self.assertEqual(result['error_stage'], 'probe_execution_timeout')
        self.assertIn('first-request-completed', result['stdout'])
        self.assertIn('0.3 seconds', result['error'])

    def test_real_31_second_api_passes_both_probe_and_full_connector_debug(self):
        # A real response later than every old limit (request15/probe20/debug30).
        received = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                received.append(self.path)
                time.sleep(31)
                body = b'{"data":[{"id":"one"}]}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = 'http://127.0.0.1:' + str(server.server_port)
        try:
            with tempfile.TemporaryDirectory() as folder:
                connector = Path(folder) / 'connector.py'
                config = Path(folder) / 'configuration.json'
                config.write_text('{}')
                connector.write_text('''from connector_demo.sdk import Source,Table,HttpReader,RequestSpec
class SlowReader(HttpReader):
    name='slow'
    tables=[Table(name='items',schema={'id':'STRING'},primary_key=['id'],sync_mode='full_refresh')]
    def build_request(self,ctx,stream_slice,next_page_token=None):
        return RequestSpec(url=ORIGIN+'/connector',max_retries=0)
    def parse_response(self,ctx,response,stream_slice):
        for row in response.json()['data']:
            ctx.emit(table='items',record=row)
source=Source(name='slow',readers=[SlowReader()])
'''.replace('ORIGIN', repr(origin)))
                script = ("import json\nfrom urllib.request import urlopen\n"
                          "with urlopen(%r, timeout=request_timeout_seconds) as r:\n"
                          "    print(len(json.load(r)['data']))\n" % (origin + '/probe'))
                with ThreadPoolExecutor(max_workers=2) as pool:
                    probe_future = pool.submit(run_probe, script, {}, allowed_origins=[origin])
                    debug_future = pool.submit(debug, connector, config,
                                               execution_policy={'allowed_origins': [origin]})
                    probe_result = probe_future.result(timeout=45)
                    debug_result = debug_future.result(timeout=45)
                self.assertEqual(probe_result['status'], 'succeeded', probe_result)
                self.assertEqual(probe_result['stdout'], '1\n')
                self.assertEqual(debug_result['records_read'], 1)
                self.assertEqual(debug_result['timeout_seconds'], 300)
                self.assertGreaterEqual(probe_result['duration_seconds'], 31)
                self.assertGreaterEqual(debug_result['duration_seconds'], 31)
                self.assertCountEqual(received, ['/probe', '/connector'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
