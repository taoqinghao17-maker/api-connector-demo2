"""Bounded local execution for AI API exploration.

This is defense in depth for a local demo, not an OS security sandbox. Production
must run the worker inside an independently isolated container or equivalent.
"""

import base64
import json
import math
import os
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote, quote_plus, urlsplit

from connector_demo.execution_limits import AI_PROBE_TIMEOUT_SECONDS, HTTP_REQUEST_TIMEOUT_SECONDS


MAX_PROBE_CODE_BYTES = 100_000
MAX_PROBE_CONFIG_BYTES = 64_000
MAX_PROBE_OUTPUT_BYTES = 32_768


def normalize_origins(origins):
    """Validate exact user-authorized HTTP origins (never an arbitrary URL)."""
    if not isinstance(origins, (list, tuple, set)) or len(origins) > 20:
        raise ValueError("allowed_origins must contain at most 20 HTTP origins")
    result = set()
    for origin in origins:
        if not isinstance(origin, str) or any(c in origin for c in "\r\n\t"):
            raise ValueError("Invalid allowed API origin")
        parsed = urlsplit(origin)
        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        except ValueError:
            raise ValueError("Invalid allowed API origin") from None
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in {"", "/"} or not 0 < port < 65536):
            raise ValueError("allowed_origins must contain HTTP origins without paths or credentials")
        host = parsed.hostname.lower().rstrip(".")
        if ":" in host:
            host = "[" + host + "]"
        default = 443 if parsed.scheme == "https" else 80
        result.add(parsed.scheme + "://" + host + (":" + str(port) if port != default else ""))
    return sorted(result)


def redact_probe_output(value, configuration):
    """Do not send credential values or common encodings back to the model."""
    secrets = set()

    def collect(item):
        if isinstance(item, str) and item:
            secrets.add(item)
            secrets.add(quote(item, safe=""))
            secrets.add(quote_plus(item, safe=""))
            secrets.add(json.dumps(item, ensure_ascii=True)[1:-1])
            secrets.add(base64.b64encode(item.encode()).decode())
        elif isinstance(item, dict):
            for child in item.values():
                collect(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                collect(child)

    collect(configuration)
    for secret in sorted(secrets, key=len, reverse=True):
        value = value.replace(secret, "[REDACTED]")
    value = re.sub(r"(?i)(\bBearer\s+)\S+", r"\1[REDACTED]", value)
    value = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}\b", "[REDACTED]", value)
    pattern = r"(?i)([\"']?(?:[A-Za-z0-9_]*?(?:api[_-]?key|token|password|secret))[\"']?\s*[:=]\s*)([\"'])([^\r\n]*?)(\2)"
    return re.sub(pattern, lambda m: m[1] + m[2] + "[REDACTED]" + m[4], value)


def run_probe(code, configuration, *, allowed_origins, python_executable=None,
              timeout_seconds=AI_PROBE_TIMEOUT_SECONDS, cancel_event=None):
    """Execute a temporary Python script with ``config`` available as a dict.

    Arguments, environment, and on-disk scripts never contain configuration.
    Output is capped, decoded, and redacted before return. API origins are fixed
    by the caller from the user's request, never by model-generated code.
    """
    if not isinstance(code, str) or not code.strip() or len(code.encode()) > MAX_PROBE_CODE_BYTES:
        raise ValueError("Probe code must be nonempty and at most 100000 UTF-8 bytes")
    if not isinstance(configuration, dict):
        raise ValueError("Probe configuration must be an object")
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 300):
        raise ValueError("Probe timeout_seconds must be between 0 and 300")
    origins = normalize_origins(allowed_origins)
    encoded_config = json.dumps(configuration, ensure_ascii=False, allow_nan=False)
    if len(encoded_config.encode()) > MAX_PROBE_CONFIG_BYTES:
        raise ValueError("Probe configuration is too large")
    payload = json.dumps({"code": code, "configuration": configuration,
                          "allowed_origins": origins, "timeout_seconds": timeout_seconds,
                          "request_timeout_seconds": HTTP_REQUEST_TIMEOUT_SECONDS},
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    started = time.monotonic()
    stdout = bytearray()
    stderr = bytearray()
    failure = None
    process = None

    def stop():
        if process is not None and process.poll() is None:
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                pass

    if cancel_event is not None and cancel_event.is_set():
        return {"status": "failed", "stdout": "", "stderr": "",
                "error": "API exploration cancelled", "cancelled": True,
                "duration_seconds": 0.0}
    with tempfile.TemporaryDirectory(prefix="connector-ai-probe-") as directory:
        # Deliberately do not inherit the web server's environment or PYTHONPATH.
        environment = {"PATH": os.defpath, "HOME": directory, "TMPDIR": directory,
                       "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
                       "NO_PROXY": "*", "no_proxy": "*"}
        from .tls_trust import tls_environment
        environment = tls_environment(environment)
        worker = Path(__file__).with_name("ai_probe_worker.py").resolve()
        executable = str(python_executable or sys.executable)
        events = queue.Queue(maxsize=16)
        reader_stop = threading.Event()
        readers = []
        try:
            process = subprocess.Popen([executable, "-I", "-B", "-u", str(worker)],
                                       cwd=directory, env=environment, stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       start_new_session=(os.name == "posix"))

            def drain(stream, name):
                def offer(chunk):
                    while not reader_stop.is_set():
                        try:
                            events.put((name, chunk), timeout=0.05)
                            return
                        except queue.Full:
                            pass
                try:
                    while not reader_stop.is_set():
                        chunk = os.read(stream.fileno(), 4096)
                        offer(chunk)
                        if not chunk:
                            break
                except (OSError, ValueError):
                    offer(b"")

            readers = [threading.Thread(target=drain, args=(stream, name), daemon=True)
                       for stream, name in ((process.stdout, "stdout"), (process.stderr, "stderr"))]
            for reader in readers:
                reader.start()
            try:
                process.stdin.write(payload)
                process.stdin.close()
            except BrokenPipeError:
                pass
            finished = set()
            while len(finished) < 2:
                if cancel_event is not None and cancel_event.is_set():
                    failure = "API exploration cancelled"
                    break
                remaining = timeout_seconds - (time.monotonic() - started)
                if remaining <= 0:
                    failure = f"API exploration timed out after {timeout_seconds:g} seconds"
                    break
                try:
                    name, chunk = events.get(timeout=min(0.05, remaining))
                except queue.Empty:
                    continue
                if not chunk:
                    finished.add(name)
                    continue
                target = stdout if name == "stdout" else stderr
                room = MAX_PROBE_OUTPUT_BYTES - len(stdout) - len(stderr)
                target.extend(chunk[:max(room, 0)])
                if len(chunk) > room:
                    failure = "API exploration output exceeded 32768 bytes; print a smaller sample"
                    break
            if failure:
                stop()
            process.wait(timeout=max(0.1, min(2, timeout_seconds)))
            if process.returncode and not failure:
                failure = "API exploration script failed"
        except (OSError, subprocess.SubprocessError) as error:
            failure = "Unable to run API exploration: " + str(error)
        finally:
            stop()
            reader_stop.set()
            if process is not None:
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                for stream in (process.stdin, process.stdout, process.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass
            for reader in readers:
                reader.join(timeout=0.2)
    result = {"status": "failed" if failure else "succeeded",
              "stdout": redact_probe_output(stdout.decode("utf-8", errors="replace"), configuration),
              "stderr": redact_probe_output(stderr.decode("utf-8", errors="replace"), configuration),
              "duration_seconds": round(time.monotonic() - started, 3),
              "timeout_seconds": timeout_seconds}
    if failure:
        result["error"] = redact_probe_output(failure, configuration)
        if "timed out" in failure:
            result["error_stage"] = "probe_execution_timeout"
        if "cancelled" in failure:
            result["cancelled"] = True
    return result
