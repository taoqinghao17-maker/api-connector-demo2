import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from connector_demo.sdk.messages import (
    decode_message, encode_message, message_record_count,
)

from connector_demo.execution_limits import DEBUG_TIMEOUT_SECONDS, SYNC_TIMEOUT_SECONDS

from .state_store import StateStore


class ExecutionError(RuntimeError):
    pass


class DebugError(ExecutionError):
    def __init__(self, message, result):
        super().__init__(message)
        self.result = result
        self.log = result["log"]
        self.tables = result["tables"]


def load_json(path):
    with Path(path).open(encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return value


def load_job(path):
    path = Path(path).resolve()
    job = load_json(path)
    root_value = job.get("project_root")
    root = (path.parent / root_value).resolve() if root_value else path.parent

    def resolve(value):
        candidate = Path(value)
        return str(candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve())

    sync_id = job.get("sync_id")
    if not isinstance(sync_id, str) or not sync_id.strip():
        raise ValueError("sync_id must be a nonempty string")
    selected = job.get("selected_tables")
    if (not isinstance(selected, list) or not selected
            or any(not isinstance(table, str) or not table.strip() for table in selected)
            or len(selected) != len(set(selected))):
        raise ValueError("selected_tables must be a nonempty list of unique table names")
    destination = job.get("destination", {})
    if destination.get("type") != "sqlite":
        raise ValueError("Only the sqlite destination is supported")
    runtime = job.get("runtime", {})
    timeout = runtime.get("timeout_seconds", SYNC_TIMEOUT_SECONDS)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 86400:
        raise ValueError("timeout_seconds must be between 0 and 86400")
    python_executable = runtime.get("python_executable")
    if python_executable is not None:
        if not isinstance(python_executable, str) or not python_executable:
            raise ValueError("python_executable must be a Python executable path")
        candidate = Path(python_executable)
        candidate = candidate.absolute() if candidate.is_absolute() else (root / candidate).absolute()
        if not candidate.is_file():
            raise ValueError("python_executable does not exist")
        python_executable = str(candidate)
    return {
        "sync_id": sync_id,
        "root": str(root),
        "connector": resolve(job["connector"]),
        "configuration": resolve(job["configuration"]),
        "selected_tables": selected,
        "destination": {**destination, "path": resolve(destination["path"])},
        "state_path": resolve(runtime.get("state_path", ".local/runtime.db")),
        "timeout_seconds": timeout,
        "log_dir": resolve(runtime.get("log_dir", ".local/logs")),
        "python_executable": python_executable,
        "initial_positions": job.get("initial_positions", {}),
        "output_modes": job.get("output_modes", {}),
    }


def worker_environment():
    environment = os.environ.copy()
    source_path = str(Path(__file__).resolve().parents[2])
    old_path = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = source_path + (os.pathsep + old_path if old_path else "")
    environment["PYTHONUNBUFFERED"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    return environment


def start_worker(module, input_path, directory, stdin=None, python_executable=None, restricted=False):
    environment = worker_environment()
    if restricted:
        environment = {"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
                       "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
                       "PYTHONNOUSERSITE": "1", "LANG": "en_US.UTF-8"}
    if python_executable:
        environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
        environment["PYTHONNOUSERSITE"] = "1"
        environment.pop("PYTHONHOME", None)
    from .tls_trust import tls_environment
    environment = tls_environment(environment)
    return subprocess.Popen(
        [python_executable or sys.executable, "-m", module, "--input", str(input_path)],
        cwd=directory,
        env=environment,
        stdin=stdin if stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="strict",
        bufsize=1,
    )


def write_payload(path, value):
    descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, allow_nan=False)


@contextmanager
def sync_lock(state_path, sync_id):
    import hashlib

    digest = hashlib.sha256(sync_id.encode("utf-8")).hexdigest()[:24]
    lock_path = Path(state_path).parent / f".sync-{digest}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # A persistent inode avoids the unlink/reopen race. The OS releases the
    # lock on descriptor close, including SIGKILL and interpreter crashes.
    with os.fdopen(os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600), "r+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as error:
            raise ExecutionError(f"This sync is already running: {sync_id}") from error
        handle.seek(0)
        handle.write(str(os.getpid()).encode("ascii"))
        handle.truncate()
        handle.flush()
        yield


def describe_parameters(connector_path, timeout_seconds=30, python_executable=None, execution_policy=None):
    with tempfile.TemporaryDirectory(prefix="connector-parameters-") as directory:
        input_path = Path(directory) / "source.json"
        write_payload(input_path, {
            "connector": str(Path(connector_path).resolve()),
            "operation": "parameters", "timeout_seconds": timeout_seconds,
            "execution_policy": execution_policy,
        })
        process = start_worker("connector_demo.runtime.source_worker", input_path, directory,
                               python_executable=python_executable, restricted=execution_policy is not None)
        try:
            output, errors = process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as error:
            process.kill()
            process.communicate()
            raise ExecutionError("Connection parameter discovery timed out") from error
        messages = [decode_message(line) for line in output.splitlines() if line]
        if process.returncode or len(messages) != 1 or messages[0]["type"] != "COMPLETE":
            failure = next((message["message"] for message in messages if message["type"] == "ERROR"), None)
            raise ExecutionError(failure or errors[-2000:] or "Connection parameter discovery failed")
        parameters = messages[0].get("parameters")
        if not isinstance(parameters, dict):
            raise ExecutionError("Connection parameter discovery must return an object")
        return parameters


def discover(connector_path, configuration_path, timeout_seconds=30, python_executable=None):
    with tempfile.TemporaryDirectory(prefix="connector-discover-") as directory:
        input_path = Path(directory) / "source.json"
        write_payload(input_path, {
            "connector": str(Path(connector_path).resolve()),
            "configuration": load_json(configuration_path),
            "operation": "discover", "timeout_seconds": timeout_seconds,
        })
        process = start_worker("connector_demo.runtime.source_worker", input_path, directory,
                               python_executable=python_executable)
        try:
            output, errors = process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as error:
            process.kill()
            process.communicate()
            raise ExecutionError("Schema discovery timed out") from error
        messages = [decode_message(line) for line in output.splitlines() if line]
        if process.returncode or not messages or messages[-1]["type"] != "COMPLETE":
            failure = next((message["message"] for message in messages if message["type"] == "ERROR"), None)
            raise ExecutionError(failure or errors[-2000:] or "Schema discovery failed")
        schemas = [message["tables"] for message in messages if message["type"] == "SCHEMA"]
        if len(schemas) != 1:
            raise ExecutionError("Discovery must emit exactly one SCHEMA")
        return schemas[0]


def debug(connector_path, configuration_path, python_executable=None, timeout_seconds=DEBUG_TIMEOUT_SECONDS,
          preview_limit=50, max_records=None, execution_policy=None, cancel_event=None, *, sample=None):
    """Run every declared output with empty state, retaining bounded previews only."""
    from connector_demo.destinations.sqlite import SQLiteDestination

    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds <= 300:
        raise ValueError("Debug timeout_seconds must be between 0 and 300")
    if type(preview_limit) is not int or not 1 <= preview_limit <= 200:
        raise ValueError("Debug preview_limit must be between 1 and 200")
    if sample is None:
        sample = max_records is None
    if type(sample) is not bool:
        raise ValueError("Debug sample must be boolean")
    if max_records is None:
        max_records = 10000
    if type(max_records) is not int or not 1 <= max_records <= 100000:
        raise ValueError("Debug max_records must be between 1 and 100000")
    started = time.monotonic()
    tables = {}
    sampled_tables = []
    destination = json_destination = None
    json_roots = set()
    records_read = 0
    preview_bytes = 0
    truncated = False
    log_chunks = []
    log_size = 0
    log_lock = threading.Lock()
    stopped = threading.Event()
    events = queue.Queue(maxsize=64)
    process = None
    threads = []
    failure = None
    complete = False
    temporary = tempfile.TemporaryDirectory(prefix="connector-debug-")

    def append_log(text):
        nonlocal log_size
        with log_lock:
            log_chunks.append(text)
            log_size += len(text)
            while log_chunks and log_size > 64 * 1024:
                log_size -= len(log_chunks.pop(0))

    def push(event):
        while not stopped.is_set():
            try:
                events.put(event, timeout=0.1)
                return
            except queue.Full:
                continue

    def read_protocol(pipe):
        try:
            while not stopped.is_set():
                line = pipe.readline(1024 * 1024 + 1)
                if not line:
                    break
                if len(line) > 1024 * 1024 or not line.endswith("\n"):
                    raise ExecutionError("Source protocol line exceeds 1 MiB or has no newline")
                push(("message", decode_message(line)))
        except Exception as error:
            push(("error", str(error)))
        finally:
            push(("eof", None))
            pipe.close()

    def read_log(pipe):
        try:
            pipe.reconfigure(errors="replace")
            while True:
                text = pipe.read(4096)
                if not text:
                    return
                append_log(text)
        except Exception as error:
            append_log("\nLog reading failed: " + str(error))
        finally:
            pipe.close()

    def preview_record(name, record):
        nonlocal records_read, preview_bytes, truncated
        if name not in tables:
            raise ExecutionError(f"Unknown debug output table: {name}")
        table = tables[name]
        records_read += 1
        table["records_read"] += 1
        if records_read > max_records:
            raise ExecutionError(f"Debug exceeded the {max_records} record limit; narrow the API query and retry")
        size = len(json.dumps(record, ensure_ascii=False).encode("utf-8"))
        if len(table["records"]) < preview_limit and preview_bytes + size <= 4 * 1024 * 1024:
            table["records"].append(record)
            preview_bytes += size
        else:
            truncated = True

    try:
        directory = temporary.name
        input_path = Path(directory) / "source.json"
        write_payload(input_path, {"connector": str(Path(connector_path).resolve()),
                                   "configuration": load_json(configuration_path),
                                   "operation": "debug", "state": {}, "execution_policy": execution_policy,
                                   "timeout_seconds": timeout_seconds, "sample_limit": max_records if sample else None})
        process = start_worker("connector_demo.runtime.source_worker", input_path, directory,
                               python_executable=python_executable, restricted=execution_policy is not None)
        threads = [threading.Thread(target=read_protocol, args=(process.stdout,), daemon=True),
                   threading.Thread(target=read_log, args=(process.stderr,), daemon=True)]
        for thread in threads:
            thread.start()
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise ExecutionError("Connector debug cancelled")
            remaining = timeout_seconds - (time.monotonic() - started)
            if remaining <= 0:
                raise ExecutionError(f"Debug timed out after {timeout_seconds} seconds")
            try:
                kind, value = events.get(timeout=min(0.1, remaining))
            except queue.Empty:
                continue
            if kind == "eof":
                process.wait(timeout=max(0.01, remaining))
                if not complete or process.returncode:
                    raise ExecutionError(f"Source ended before completing debug ({process.returncode})")
                break
            if kind == "error":
                raise ExecutionError(value)
            message_type = value["type"]
            if complete:
                raise ExecutionError("Source emitted a message after COMPLETE")
            if message_type == "SCHEMA":
                if tables:
                    raise ExecutionError("Debug received more than one schema")
                tables = {table["table"]: {**table, "records": [], "records_read": 0}
                          for table in value["tables"]}
                # Exercise real SQLite DDL, constraints and record-set writes
                # with a disposable destination. Never open the live target.
                destination = SQLiteDestination(Path(directory) / "validation.db", value["tables"], list(tables))
                json_roots = {name for name, definition in tables.items()
                              if definition.get("table_role") == "MAIN" and definition.get("json_columns")}
                if json_roots:
                    from connector_demo.sdk.catalog import resolve_catalog
                    flat = resolve_catalog(value["tables"], {name: "AS_JSON" for name in json_roots})
                    json_destination = SQLiteDestination(Path(directory) / "json-validation.db", flat, sorted(json_roots))
            elif message_type == "UPSERT":
                if destination is None:
                    raise ExecutionError("Debug received a record before a schema")
                definition = tables.get(value["table"], {})
                if definition.get("parent") or (definition.get("table_role") == "MAIN"
                                                  and definition.get("output_mode") != "AS_JSON"):
                    raise ExecutionError("Master-detail outputs must use complete RECORD_SET messages")
                destination.upsert(value["table"], value["data"])
                preview_record(value["table"], value["data"])
            elif message_type == "RECORD_SET":
                if destination is None:
                    raise ExecutionError("Debug received a record set before a schema")
                destination.write_record_set(value)
                if value["table"] in json_roots:
                    json_destination.upsert(value["table"], value["raw_data"])
                preview_record(value["table"], value["data"])
                if "raw_data" in value:
                    raw = value["raw_data"]
                    size = len(json.dumps(raw, ensure_ascii=False).encode("utf-8"))
                    samples = tables[value["table"]].setdefault("json_records", [])
                    if len(samples) < preview_limit and preview_bytes + size <= 4 * 1024 * 1024:
                        samples.append(raw)
                        preview_bytes += size
                    else:
                        truncated = True
                for name, collection in value["children"].items():
                    for record in collection["records"]:
                        preview_record(name, record)
            elif message_type == "CHECKPOINT":
                pass
            elif message_type == "COMPLETE":
                if not tables:
                    raise ExecutionError("Debug completed without a schema")
                sampled_tables = value.get("sampled_tables", [])
                if not isinstance(sampled_tables, list) or not set(sampled_tables) <= set(tables):
                    raise ExecutionError("Invalid debug sampling result")
                for label in sampled_tables:
                    tables[label]["sampled"] = True
                destination.finish()
                if json_destination is not None:
                    json_destination.finish()
                complete = True
            elif message_type == "ERROR":
                raise ExecutionError(value["message"])
            else:
                raise ExecutionError(f"Unexpected debug message: {message_type}")
    except Exception as error:
        failure = str(error)
    finally:
        stopped.set()
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
        for thread in threads:
            thread.join(timeout=2)
        for temporary_target in (destination, json_destination):
            if temporary_target is not None:
                temporary_target.close()
        temporary.cleanup()
    result = {"sampled": bool(sampled_tables), "sampled_tables": sampled_tables,
              "validation_mode": "sample" if sampled_tables else "full",
              "record_limit": max_records, "tables": list(tables.values()), "records_read": records_read,
              "log": "".join(log_chunks), "duration_seconds": round(time.monotonic() - started, 3),
              "preview_limit": preview_limit, "truncated": truncated,
              "timeout_seconds": timeout_seconds}
    if failure:
        if failure.startswith("Debug timed out"):
            result["error_stage"] = "debug_execution_timeout"
        raise DebugError(failure, result=result)
    return result


def run_sync(job, cancel_event=None):
    with sync_lock(job["state_path"], job["sync_id"]):
        return _run_sync(job, cancel_event=cancel_event)


def _run_sync(job, cancel_event=None):
    run_id = uuid.uuid4().hex
    started = time.monotonic()
    store = StateStore(job["state_path"])
    source = None
    writer = None
    stopped = threading.Event()
    events = queue.Queue(maxsize=64)
    writer_events = queue.Queue(maxsize=64)
    writer_input = queue.Queue(maxsize=32)
    threads = []
    pending = {}
    submitted = 0
    committed = 0
    checkpointed = 0
    checkpoints = 0
    source_complete = False
    writer_complete = False
    source_eof = False
    writer_eof = False
    writer_input_closed = False
    schema_seen = False
    failure = None
    checkpoint_number = 0
    log_dir = Path(job["log_dir"])
    log_path = log_dir / f"{run_id}.log"
    log_lock = threading.Lock()

    def push_event(event):
        channel = writer_events if event[0] in {
            "writer", "writer_eof", "feed_error", "writer_reader_error", "log_error"
        } else events
        while not stopped.is_set():
            try:
                channel.put(event, timeout=0.1)
                return
            except queue.Full:
                continue

    def read_output(label, pipe):
        try:
            while not stopped.is_set():
                line = pipe.readline(1024 * 1024 + 1)
                if not line:
                    break
                if len(line) > 1024 * 1024 or not line.endswith("\n"):
                    raise ExecutionError(f"{label} protocol line exceeds 1 MiB or has no newline")
                push_event((label, decode_message(line)))
        except Exception as error:
            push_event((label + "_reader_error", f"{label}: {error}"))
        finally:
            push_event((label + "_eof", None))
            pipe.close()

    log_remaining = 1024 * 1024
    log_marker = "\n[executor] Log truncated at 1 MiB; continuing to drain worker output.\n"

    def drain_log(label, pipe):
        nonlocal log_remaining
        try:
            pipe.reconfigure(errors="replace")
            while True:
                line = pipe.readline(8192)
                if not line:
                    break
                with log_lock:
                    if log_remaining <= 0:
                        continue
                    data = f"[{label}] {line}".encode("utf-8")
                    if len(data) + len(log_marker) > log_remaining:
                        log_file.write(data[:max(0, log_remaining - len(log_marker))].decode("utf-8", "ignore"))
                        log_file.write(log_marker)
                        log_remaining = 0
                    else:
                        log_file.write(data.decode("utf-8"))
                        log_remaining -= len(data)
                    log_file.flush()
        except Exception as error:
            push_event(("log_error", f"{label} log: {error}"))
        finally:
            pipe.close()

    def feed_writer():
        try:
            while not stopped.is_set():
                try:
                    message = writer_input.get(timeout=0.1)
                except queue.Empty:
                    continue
                if message is None:
                    break
                writer.stdin.write(encode_message(message) + "\n")
                writer.stdin.flush()
        except Exception as error:
            push_event(("feed_error", str(error)))
        finally:
            try:
                writer.stdin.close()
            except (OSError, ValueError):
                pass

    def send(message):
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise ExecutionError("Sync cancelled because its server is shutting down")
            if time.monotonic() - started >= job["timeout_seconds"]:
                raise ExecutionError("Sync timed out while waiting for the writer")
            if writer.poll() is not None:
                raise ExecutionError("Writer exited before accepting all data")
            try:
                writer_input.put(message, timeout=0.02)
                return
            except queue.Full:
                consume_writer_events()

    def handle_writer(message):
        nonlocal writer_complete, committed, checkpointed, checkpoints, failure
        kind = message["type"]
        if writer_complete:
            raise ExecutionError("Writer emitted a message after COMPLETE")
        if kind == "PROGRESS":
            if not committed <= message["records"] <= submitted:
                raise ExecutionError("Invalid committed record count")
            committed = message["records"]
        elif kind == "ACK":
            checkpoint_id = message["checkpoint_id"]
            if checkpoint_id not in pending or checkpoint_id != next(iter(pending)):
                raise ExecutionError("Unexpected or out-of-order checkpoint acknowledgement")
            candidate, count = pending.pop(checkpoint_id)
            if message.get("records") != count:
                raise ExecutionError("Checkpoint acknowledgement record count does not match")
            store.confirm(job["sync_id"], run_id, checkpoint_id, candidate, count)
            checkpointed = count
            checkpoints += 1
        elif kind == "COMPLETE":
            writer_complete = True
        elif kind == "ERROR":
            failure = failure or "Writer: " + message["message"]
            if source.poll() is None:
                source.terminate()
        else:
            raise ExecutionError(f"Unexpected writer output: {kind}")

    def consume_writer_events():
        nonlocal writer_eof
        while True:
            try:
                label, value = writer_events.get_nowait()
            except queue.Empty:
                return
            if label == "writer":
                handle_writer(value)
            elif label == "writer_eof":
                writer_eof = True
                if not writer_complete:
                    raise ExecutionError(failure or "Writer ended before completing the sync")
            elif label in {"feed_error", "writer_reader_error", "log_error"}:
                raise ExecutionError(value)

    try:
        configuration = load_json(job["configuration"])
        state = store.load(job["sync_id"])
        store.start_run(run_id, job["sync_id"])
        log_dir.mkdir(parents=True, exist_ok=True)
        with log_path.open("w", encoding="utf-8") as log_file:
            with tempfile.TemporaryDirectory(prefix="connector-run-") as directory:
                source_path = Path(directory) / "source.json"
                writer_path = Path(directory) / "writer.json"
                write_payload(source_path, {
                    "connector": job["connector"], "configuration": configuration, "timeout_seconds": job["timeout_seconds"],
                    "selected_tables": job["selected_tables"], "state": state,
                    "initial_positions": job.get("initial_positions", {}),
                    "output_modes": job.get("output_modes", {}),
                })
                write_payload(writer_path, {
                    **job["destination"], "selected_tables": job["selected_tables"], "report_progress": True,
                })
                writer = start_worker("connector_demo.runtime.writer_worker", writer_path, directory, subprocess.PIPE)
                source = start_worker("connector_demo.runtime.source_worker", source_path, directory,
                                      python_executable=job.get("python_executable"))
                for label, process in (("source", source), ("writer", writer)):
                    threads.append(threading.Thread(target=read_output, args=(label, process.stdout), daemon=True))
                    threads.append(threading.Thread(target=drain_log, args=(label, process.stderr), daemon=True))
                threads.append(threading.Thread(target=feed_writer, daemon=True))
                for thread in threads:
                    thread.start()
                try:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise ExecutionError("Sync cancelled because its server is shutting down")
                        consume_writer_events()
                        if time.monotonic() - started >= job["timeout_seconds"]:
                            raise ExecutionError(f"Sync timed out after {job['timeout_seconds']} seconds")
                        if source_eof and source.poll() is not None and not writer_input_closed:
                            if not source_complete or source.returncode != 0:
                                failure = failure or f"Source exited unsuccessfully ({source.returncode})"
                            if writer.poll() is None:
                                if not failure:
                                    send({"type": "COMPLETE"})
                                send(None)
                            writer_input_closed = True
                        if source_eof and writer_eof and source.poll() is not None and writer.poll() is not None:
                            break
                        try:
                            label, message = events.get(timeout=0.05)
                        except queue.Empty:
                            continue
                        if label == "source":
                            kind = message["type"]
                            if source_complete:
                                raise ExecutionError("Source emitted a message after COMPLETE")
                            if kind == "ERROR":
                                failure = failure or "Source: " + message["message"]
                            elif kind == "SCHEMA":
                                if schema_seen:
                                    raise ExecutionError("Source emitted more than one SCHEMA")
                                schema_seen = True
                                send(message)
                            elif kind == "COMPLETE":
                                if not schema_seen:
                                    raise ExecutionError("Source completed without a SCHEMA")
                                source_complete = True
                            elif kind in {"UPSERT", "RECORD_SET", "CHECKPOINT"}:
                                if failure or not schema_seen:
                                    raise ExecutionError("Invalid source message order")
                                if kind in {"UPSERT", "RECORD_SET"}:
                                    submitted += message_record_count(message)
                                else:
                                    checkpoint_number += 1
                                    checkpoint_id = str(checkpoint_number)
                                    message["checkpoint_id"] = checkpoint_id
                                    pending[checkpoint_id] = (message["state"], submitted)
                                send(message)
                            else:
                                raise ExecutionError(f"Unexpected source output: {kind}")
                        elif label == "writer":
                            handle_writer(message)
                        elif label == "source_eof":
                            source_eof = True
                        elif label == "writer_eof":
                            writer_eof = True
                            if source.poll() is None and not writer_complete:
                                source.terminate()
                        elif label in {"source_reader_error", "writer_reader_error", "feed_error"}:
                            raise ExecutionError(message)
                    if failure or not source_complete or not writer_complete or source.returncode or writer.returncode or pending:
                        raise ExecutionError(failure or "Workers did not complete the protocol successfully")
                finally:
                    stopped.set()
                    for process in (source, writer):
                        if process.poll() is None:
                            process.terminate()
                    for process in (source, writer):
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                    for thread in threads:
                        thread.join(timeout=3)
        store.finish_run(run_id, "succeeded", submitted, committed)
        return {
            "run_id": run_id, "sync_id": job["sync_id"], "status": "succeeded",
            "records_submitted": submitted, "records_committed": committed,
            "records_checkpointed": checkpointed, "checkpoints_confirmed": checkpoints, "state": store.load(job["sync_id"]),
            "target_path": job["destination"]["path"], "log_path": str(log_path),
        }
    except BaseException as error:
        store.finish_run(run_id, "failed", submitted, committed, str(error))
        if isinstance(error, KeyboardInterrupt):
            raise
        raise ExecutionError(f"{error}. Worker log: {log_path}") from error
    finally:
        for process in (source, writer):
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
        store.close()
