"""Bounded standard-library HTTP transport shared by Reader executions."""
import copy
import hashlib
import json as jsonlib
import math
import socket
import ssl
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from connector_demo.execution_limits import HTTP_REQUEST_TIMEOUT_SECONDS

from .messages import ProtocolError
from .errors import HttpRequestError


@dataclass
class RequestSpec:
    method: str = "GET"
    url: str | None = None
    path: str | None = None
    params: dict = field(default_factory=dict)
    headers: dict = field(default_factory=dict)
    json: object = None
    data: object = None
    auth: object = None
    timeout: float = HTTP_REQUEST_TIMEOUT_SECONDS
    max_retries: int = 2
    retryable: bool | None = None

    def validate(self):
        if not isinstance(self.method, str) or self.method.upper() not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
            raise ProtocolError("Unsupported HTTP method")
        if not isinstance(self.timeout, (int, float)) or isinstance(self.timeout, bool) or not math.isfinite(self.timeout) or not 0 < self.timeout <= 300:
            raise ProtocolError("Request timeout must be between 0 and 300 seconds")
        if type(self.max_retries) is not int or not 0 <= self.max_retries <= 5:
            raise ProtocolError("max_retries must be between 0 and 5")
        if self.retryable is not None and type(self.retryable) is not bool:
            raise ProtocolError("retryable must be boolean or None")
        if self.auth is not None and not callable(getattr(self.auth, "apply", None)):
            raise ProtocolError("RequestSpec.auth must provide apply(request, ctx)")
        if any(value is not None and not isinstance(value, str) for value in (self.url, self.path)):
            raise ProtocolError("Request URL and path must be strings")
        if not isinstance(self.params, dict) or not isinstance(self.headers, dict):
            raise ProtocolError("Request params and headers must be objects")
        names = set()
        for name, value in self.headers.items():
            if (not isinstance(name, str) or not name or not isinstance(value, str)
                    or any(char in name + value for char in "\r\n")):
                raise ProtocolError("Request headers require string names/values without line breaks")
            if name.lower() in names:
                raise ProtocolError("Request headers must not repeat a name with different casing")
            names.add(name.lower())
        if self.json is not None and self.data is not None:
            raise ProtocolError("Use json or data, not both")
        return self

    def clone(self):
        return replace(self, params=copy.deepcopy(self.params), headers=dict(self.headers),
                       json=copy.deepcopy(self.json), data=copy.deepcopy(self.data))

    def with_headers(self, values):
        result = self.clone()
        names = {name.lower() for name in values}
        result.headers = {name: value for name, value in result.headers.items() if name.lower() not in names}
        result.headers.update(values)
        return result

    def with_params(self, values):
        result = self.clone()
        result.params.update(values)
        return result

    def with_json_fields(self, values):
        result = self.clone()
        if result.json is None:
            result.json = {}
        if not isinstance(result.json, dict):
            raise ProtocolError("JSON credential injection requires an object body")
        result.json.update(values)
        return result


@dataclass(frozen=True)
class HttpResponse:
    status_code: int
    headers: dict
    content: bytes
    url: str

    @property
    def status(self):
        return self.status_code

    @property
    def text(self):
        return self.content.decode("utf-8-sig")

    def json(self):
        return jsonlib.loads(self.text)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class BoundHttpClient:
    def __init__(self, runtime, ctx):
        self.runtime, self.ctx = runtime, ctx

    def send(self, request, *, use_cache=False):
        ensure_active = getattr(self.ctx, "_ensure_active", None)
        if ensure_active:
            ensure_active()
        return self.runtime.send(request, self.ctx, use_cache=use_cache)


class HttpRuntime:
    MAX_RESPONSE = 16 * 1024 * 1024
    MAX_CACHE = 16 * 1024 * 1024
    MAX_RETRY_WAIT = 60

    @staticmethod
    def _retry_after(headers):
        """Honor both RFC forms; invalid hints fall back to local backoff."""
        value = next((value for key, value in headers.items() if key.lower() == "retry-after"), None)
        if not isinstance(value, str):
            return None
        value = value.strip()
        if value.isascii() and value.isdigit():
            # Avoid enormous integer conversion from an untrusted HTTP header.
            return float(value) if len(value) < 20 else float("inf")
        try:
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                return None
            return max(0.0, (parsed - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None

    def __init__(self):
        self.cache = {}
        self.cache_bytes = 0

    def send(self, specification, ctx, *, use_cache=False):
        if not isinstance(specification, RequestSpec):
            raise ProtocolError("build_request() must return RequestSpec")
        specification.validate()
        refreshed = False
        failures, attempts = 0, 0
        while True:
            spec = specification.clone()
            if spec.auth is not None:
                result = spec.auth.apply(spec, ctx)
                if result is not None:
                    spec = result
            if not isinstance(spec, RequestSpec):
                raise ProtocolError("AuthProvider.apply() must return RequestSpec or None")
            spec.validate()
            method = spec.method.upper()
            safe = spec.retryable if spec.retryable is not None else method in {"GET", "HEAD", "OPTIONS"}
            url = spec.url or urljoin(getattr(ctx.reader, "url_base", ""), spec.path or "")
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
                raise ProtocolError("RequestSpec requires an HTTP(S) URL without embedded credentials")
            query = parse_qsl(parsed.query, keep_blank_values=True) + list(spec.params.items())
            url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query, doseq=True), ""))
            headers = dict(spec.headers)
            body = None
            if spec.json is not None:
                body = jsonlib.dumps(spec.json, ensure_ascii=False, allow_nan=False).encode("utf-8")
                if not any(key.lower() == "content-type" for key in headers):
                    headers["Content-Type"] = "application/json"
            elif isinstance(spec.data, dict):
                body = urlencode(spec.data, doseq=True).encode()
                if not any(key.lower() == "content-type" for key in headers):
                    headers["Content-Type"] = "application/x-www-form-urlencoded"
            elif spec.data is not None:
                body = spec.data.encode() if isinstance(spec.data, str) else spec.data
                if not isinstance(body, bytes):
                    raise ProtocolError("data must be bytes, text, or a form object")
            key = hashlib.sha256(method.encode() + url.encode() + repr(sorted(headers.items())).encode() + (body or b"")).hexdigest()
            cacheable = use_cache and method in {"GET", "HEAD"}
            if cacheable and key in self.cache:
                ctx.log.info("[%s] HTTP %s %s (run cache)", ctx.reader.name, method, parsed.path)
                return self.cache[key]
            label = f"HTTP {method} {parsed.path}"
            started = time.monotonic()
            delay_hint = None
            attempts += 1
            try:
                opener = build_opener(_NoRedirect())
                with opener.open(Request(url, data=body, headers=headers, method=method), timeout=spec.timeout) as response:
                    content = response.read(self.MAX_RESPONSE + 1)
                    if len(content) > self.MAX_RESPONSE:
                        raise ProtocolError("HTTP response exceeds the 16 MiB demo limit")
                    result = HttpResponse(response.status, dict(response.headers), content, url)
                ctx.log.info("[%s] %s -> %s", ctx.reader.name, label, result.status_code)
                if cacheable and self.cache_bytes + len(content) <= self.MAX_CACHE:
                    self.cache[key] = result
                    self.cache_bytes += len(content)
                return result
            except HTTPError as error:
                status = error.code
                delay_hint = self._retry_after(error.headers or {})
                error.close()
                if status == 401 and safe and not refreshed and callable(getattr(specification.auth, "invalidate", None)):
                    specification.auth.invalidate()
                    refreshed = True
                    ctx.log.info("[%s] %s -> 401; refreshing shared credentials once", ctx.reader.name, label)
                    continue
                retry = safe and (status == 429 or 500 <= status <= 599)
                if not retry or failures >= spec.max_retries:
                    raise HttpRequestError(f"{label} failed with status {status}; attempts={attempts}",
                                           method=method, path=parsed.path, status_code=status,
                                           attempts=attempts, retry_after=delay_hint) from None
                if delay_hint is not None and delay_hint > self.MAX_RETRY_WAIT:
                    # Do not cap the delay and retry earlier than the API allows.
                    raise HttpRequestError(
                        f"{label} failed with status {status}; Retry-After exceeds the {self.MAX_RETRY_WAIT}s demo wait limit; retry this task later",
                        method=method, path=parsed.path, status_code=status,
                        attempts=attempts, retry_after=delay_hint,
                    ) from None
            except (URLError, TimeoutError, OSError) as error:
                reason = error.reason if isinstance(error, URLError) else error
                # Classify without including raw exception text, credentials, or bodies.
                if isinstance(reason, ssl.SSLCertVerificationError):
                    detail, retry = "TLS certificate verification failed", False
                elif isinstance(reason, ssl.SSLError):
                    detail, retry = "TLS negotiation failed", safe
                elif isinstance(reason, TimeoutError):
                    detail, retry = f"request timed out (timeout={spec.timeout:g}s)", safe
                elif isinstance(reason, socket.gaierror):
                    detail, retry = "DNS resolution failed", safe
                elif isinstance(reason, ConnectionRefusedError):
                    detail, retry = "connection refused", safe
                elif isinstance(reason, PermissionError):
                    detail, retry = "network operation was denied", False
                else:
                    detail, retry = "network connection failed", safe
                elapsed = time.monotonic() - started
                if not retry or failures >= spec.max_retries:
                    raise HttpRequestError(
                        f"{label}: {detail}; attempts={attempts}, last_attempt={elapsed:.1f}s",
                        method=method, path=parsed.path, attempts=attempts,
                    ) from None
                ctx.log.warning("[%s] %s: %s (%.1fs)", ctx.reader.name, label, detail, elapsed)
            failures += 1
            delay = delay_hint if delay_hint is not None else min(0.1 * 2 ** (failures - 1), 2)
            ctx.log.warning("[%s] %s retry %s/%s in %.1fs", ctx.reader.name, label, failures, spec.max_retries, delay)
            time.sleep(delay)
