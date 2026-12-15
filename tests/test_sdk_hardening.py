"""Safety and recovery contracts of the public HttpReader SDK."""
import io
import logging
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

from connector_demo.runtime.source_runner import execute_source
from connector_demo.sdk import (
    BusinessError, HeaderTokenAuth, HttpReader, HttpRequestError, HttpResponse,
    ProtocolError, ReaderError, RefreshingTokenAuth, RequestSpec, Source, Table, Token,
)
from connector_demo.sdk.http import HttpRuntime


class ItemsReader(HttpReader):
    name = "items_api"
    tables = [Table(name="items", schema={"id": "STRING"}, primary_key=["id"], sync_mode="full_refresh")]

    def build_request(self, ctx, stream_slice, next_page_token=None):
        return RequestSpec(url="https://example.com/items")

    def parse_response(self, ctx, response, stream_slice):
        ctx.emit(table="items", record={"id": "one"})


class ReaderSafetyTests(unittest.TestCase):
    def execute(self, reader, events=None):
        events = [] if events is None else events
        with patch.object(HttpRuntime, "send", return_value=HttpResponse(200, {}, b"{}", "https://example.com/items")):
            execute_source(Source(name="test", readers=[reader]), {}, ["items"], {}, events.append)
        return events

    def test_missing_hooks_fail_while_registering_source(self):
        for hook in ("build_request", "parse_response"):
            with self.subTest(hook=hook):
                reader = ItemsReader()
                setattr(reader, hook, getattr(HttpReader, hook).__get__(reader))
                with self.assertRaisesRegex(ProtocolError, "implement " + hook):
                    Source(name="invalid", readers=[reader])

    def test_async_hooks_and_wrong_signatures_fail_before_resources(self):
        async def asynchronous(*args):
            return None
        def generator(*args):
            yield {}
        for hook, method in (("build_request", asynchronous), ("parse_response", asynchronous),
                             ("next_page_token", asynchronous), ("stream_slices", asynchronous),
                             ("build_request", generator), ("next_page_token", generator),
                             ("parse_response", lambda ctx: None)):
            with self.subTest(hook=hook, method=method):
                reader = ItemsReader()
                setattr(reader, hook, method)
                with self.assertRaisesRegex(ProtocolError, hook):
                    Source(name="invalid", readers=[reader])

    def test_invalid_limits_are_definition_errors(self):
        for name, value in (("max_pages", 0), ("max_slices", -1), ("max_pages", True),
                            ("use_cache", "false"), ("url_base", 123)):
            with self.subTest(name=name, value=value):
                reader = ItemsReader()
                setattr(reader, name, value)
                with self.assertRaisesRegex(ProtocolError, name):
                    Source(name="invalid", readers=[reader])

    def test_business_error_keeps_code_and_reader_location(self):
        class Failed(ItemsReader):
            def parse_response(self, ctx, response, stream_slice):
                raise BusinessError("查询时间超过接口允许范围", code="2640010")
        events = []
        with self.assertRaises(ReaderError) as failure:
            self.execute(Failed(), events)
        error = failure.exception
        self.assertEqual((error.reader, error.phase, error.slice_index, error.page), ("items_api", "parse", 1, 1))
        self.assertIsInstance(error.original_error, BusinessError)
        self.assertEqual(error.original_error.code, "2640010")
        self.assertIn("2640010", str(error))
        self.assertEqual(events, [])

    def test_slice_generator_failure_retains_next_slice_location_and_closes(self):
        closed = []
        class Failed(ItemsReader):
            def stream_slices(self, ctx):
                try:
                    yield {}
                    raise ValueError("missing parent identifier")
                finally:
                    closed.append(True)
        events = []
        with self.assertRaises(ReaderError) as failure:
            self.execute(Failed(), events)
        self.assertEqual((failure.exception.phase, failure.exception.slice_index, failure.exception.page), ("slices", 2, None))
        self.assertEqual(len(events), 1)
        self.assertEqual(closed, [True])

    def test_invalid_slice_and_page_limit_report_consistent_locations(self):
        reader = ItemsReader()
        reader.stream_slices = lambda ctx: iter([[]])
        with self.assertRaises(ReaderError) as failure:
            self.execute(reader)
        self.assertEqual((failure.exception.phase, failure.exception.slice_index), ("slices", 1))
        reader = ItemsReader()
        reader.max_pages = 1
        reader.next_page_token = lambda *args: {"page": 2}
        with self.assertRaises(ReaderError) as failure:
            self.execute(reader)
        self.assertEqual((failure.exception.phase, failure.exception.slice_index, failure.exception.page), ("pagination", 1, 1))

    def test_invalid_cursor_never_reaches_output_even_when_user_catches_error(self):
        rejected = []
        class Incremental(ItemsReader):
            tables = [Table(name="items", schema={"id": "STRING", "updated_at": "STRING"}, primary_key=["id"],
                            sync_mode="incremental", cursor_field="updated_at")]
            def parse_response(self, ctx, response, stream_slice):
                for row in ({"id": "invalid", "updated_at": "not-a-timestamp"},
                            {"id": 123, "updated_at": "2099-01-01T00:00:00Z"}):
                    try:
                        ctx.emit(table="items", record=row)
                    except ProtocolError:
                        rejected.append(True)
                ctx.emit(table="items", record={"id": "valid", "updated_at": "2026-01-01T00:00:00Z"})
        events = self.execute(Incremental())
        self.assertEqual(rejected, [True, True])
        self.assertEqual([e["data"]["id"] for e in events if e["type"] == "UPSERT"], ["valid"])
        saved = next(e["state"] for e in events if e["type"] == "CHECKPOINT")
        cursor = next(iter(saved["_read_states"].values()))["tables"]["items"]["cursor"]
        self.assertEqual(cursor, "2026-01-01T00:00:00Z")

    def test_retained_reader_context_cannot_output_or_request_after_run(self):
        contexts = []
        class Retained(ItemsReader):
            def parse_response(self, ctx, response, stream_slice):
                contexts.append(ctx)
        self.execute(Retained())
        ctx = contexts[0]
        for operation in (lambda: ctx.emit(table="items", record={"id": "late"}),
                          lambda: ctx.http.send(RequestSpec(url="https://example.com/items")),
                          ctx.state.snapshot):
            with self.assertRaisesRegex(RuntimeError, "no longer active"):
                operation()

    def test_one_start_time_is_shared_across_pages_readers_and_parent_dependencies(self):
        observed = []
        class Parent(ItemsReader):
            def build_request(self, ctx, stream_slice, next_page_token=None):
                observed.append(ctx.started_at)
                return super().build_request(ctx, stream_slice, next_page_token)
            def parse_response(self, ctx, response, stream_slice):
                super().parse_response(ctx, response, stream_slice)
                yield {"id": "parent"}
            def next_page_token(self, ctx, response, stream_slice):
                count = getattr(ctx, "pages", 0) + 1
                ctx.pages = count
                return count if count == 1 else None
        class Child(ItemsReader):
            name = "child_api"
            tables = [Table(name="child", schema={"id": "STRING"}, primary_key=["id"], sync_mode="full_refresh")]
            def build_request(self, ctx, stream_slice, next_page_token=None):
                observed.append(ctx.started_at)
                return super().build_request(ctx, stream_slice, next_page_token)
            def parse_response(self, ctx, response, stream_slice):
                pass
        parent = Parent()
        with patch.object(HttpRuntime, "send", return_value=HttpResponse(200, {}, b"{}", "https://example.com/items")):
            execute_source(Source(name="times", readers=[parent, Child(parent=parent)]), {}, ["items", "child"], {}, lambda event: None)
        self.assertEqual(len(observed), 6)
        self.assertEqual(len(set(observed)), 1)
        self.assertIsNotNone(observed[0].tzinfo)


class HttpSafetyTests(unittest.TestCase):
    def setUp(self):
        self.ctx = SimpleNamespace(reader=SimpleNamespace(name="test"), log=logging.getLogger("sdk-hardening"))
        self.opener = MagicMock()
        self.build = patch("connector_demo.sdk.http.build_opener", return_value=self.opener).start()
        self.sleep = patch("connector_demo.sdk.http.time.sleep").start()
        self.addCleanup(patch.stopall)

    def response(self):
        response = MagicMock()
        response.status, response.headers = 200, {}
        response.read.return_value = b"{}"
        result = MagicMock()
        result.__enter__.return_value = response
        return result

    def failure(self, *, status=429, headers=None):
        return HTTPError("https://example.com/items?secret=should-not-appear", status,
                         "sensitive upstream reason", headers or {}, io.BytesIO(b"sensitive body"))

    def test_retry_after_seconds_is_respected(self):
        self.opener.open.side_effect = [self.failure(headers={"Retry-After": "3"}), self.response()]
        HttpRuntime().send(RequestSpec(url="https://example.com/items"), self.ctx)
        self.sleep.assert_called_once_with(3.0)
        self.assertEqual(self.opener.open.call_count, 2)

    def test_retry_after_http_date_past_date_and_invalid_values(self):
        now = datetime(2026, 12, 11, tzinfo=timezone.utc)
        with patch("connector_demo.sdk.http.datetime") as clock:
            clock.now.return_value = now
            self.assertEqual(HttpRuntime._retry_after({"Retry-After": format_datetime(now + timedelta(seconds=20))}), 20)
            self.assertEqual(HttpRuntime._retry_after({"retry-after": format_datetime(now - timedelta(seconds=20))}), 0)
        for hint in ("no", "-1", "NaN", "inf", ""):
            self.assertIsNone(HttpRuntime._retry_after({"Retry-After": hint}))

    def test_invalid_retry_after_uses_finite_fallback(self):
        self.opener.open.side_effect = [self.failure(headers={"Retry-After": "invalid"}), self.response()]
        HttpRuntime().send(RequestSpec(url="https://example.com/items"), self.ctx)
        self.sleep.assert_called_once_with(0.1)

    def test_long_retry_after_fails_without_retrying_early_or_logging_body(self):
        self.opener.open.side_effect = self.failure(headers={"Retry-After": "120"})
        with self.assertRaises(HttpRequestError) as failure:
            HttpRuntime().send(RequestSpec(url="https://example.com/items"), self.ctx)
        error = failure.exception
        self.assertEqual((error.status_code, error.attempts, error.retry_after), (429, 1, 120))
        self.assertIn("retry this task later", str(error))
        self.assertNotIn("sensitive", str(error))
        self.assertNotIn("should-not-appear", str(error))
        self.assertEqual(self.opener.open.call_count, 1)
        self.sleep.assert_not_called()

    def test_post_not_replayed_even_with_retry_after(self):
        self.opener.open.side_effect = self.failure(headers={"Retry-After": "1"})
        with self.assertRaises(HttpRequestError):
            HttpRuntime().send(RequestSpec(method="POST", url="https://example.com/items", json={}), self.ctx)
        self.assertEqual(self.opener.open.call_count, 1)
        self.sleep.assert_not_called()

    def test_string_false_cannot_accidentally_enable_post_retries(self):
        with self.assertRaisesRegex(ProtocolError, "retryable"):
            HttpRuntime().send(RequestSpec(method="POST", url="https://example.com/items", retryable="false"), self.ctx)
        self.opener.open.assert_not_called()

    def test_final_network_error_has_attempt_count_without_raw_reason(self):
        self.opener.open.side_effect = URLError(TimeoutError("sensitive"))
        with self.assertRaises(HttpRequestError) as failure:
            HttpRuntime().send(RequestSpec(url="https://example.com/items", max_retries=1), self.ctx)
        error = failure.exception
        self.assertEqual((error.method, error.path, error.status_code, error.attempts), ("GET", "/items", None, 2))
        self.assertNotIn("sensitive", str(error))

    def test_auth_overwrites_headers_case_insensitively_without_mutating_original(self):
        original = RequestSpec(headers={"authorization": "old", "content-type": "application/json"})
        result = HeaderTokenAuth("new").apply(original, None)
        self.assertEqual(result.headers, {"Authorization": "new", "content-type": "application/json"})
        self.assertEqual(original.headers["authorization"], "old")

    def test_form_preserves_existing_content_type_casing(self):
        self.opener.open.return_value = self.response()
        HttpRuntime().send(RequestSpec(method="POST", url="https://example.com/items", data={"a": "b"},
                                      headers={"content-type": "vendor/custom"}), self.ctx)
        request = self.opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Content-type"), "vendor/custom")

    def test_malformed_request_and_auth_result_fail_before_network(self):
        for request in (RequestSpec(method=None), RequestSpec(headers={"X-Key": 123}),
                        RequestSpec(headers={"Authorization": "one", "authorization": "two"}),
                        RequestSpec(headers={"X-Key": "value\nInjected: header"}),
                        RequestSpec(json={}, data={}),
                        RequestSpec(auth=SimpleNamespace(apply=lambda request, ctx: {}))):
            with self.subTest(request=type(request).__name__):
                with self.assertRaises(ProtocolError):
                    HttpRuntime().send(request, self.ctx)
        self.opener.open.assert_not_called()

    def test_refresh_margin_and_expiry_must_be_finite_numbers(self):
        for value in (-1, True, float("nan"), float("inf"), "30"):
            with self.assertRaises(ValueError):
                RefreshingTokenAuth(refresh_margin=value)
        auth = RefreshingTokenAuth()
        auth.fetch_token = lambda ctx: Token("token", True)
        with self.assertRaisesRegex(ValueError, "valid Token"):
            auth.apply(RequestSpec(), self.ctx)


if __name__ == "__main__":
    unittest.main()
