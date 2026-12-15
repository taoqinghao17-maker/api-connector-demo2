"""Exercise real HTTP, worker processes, SQLite and recovery for Demo2."""
import json
import sqlite3
import sys
import threading
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from mock_api.server import create_server
from connector_demo.runtime.executor import run_sync, ExecutionError
from connector_demo.runtime.state_store import StateStore


def main():
    directory = ROOT / ".local" / "walkthrough2" / uuid.uuid4().hex[:12]
    directory.mkdir(parents=True)
    data = directory / "data.json"
    data.write_bytes((ROOT / "mock_api/data.json").read_bytes())
    api = create_server(data_file=data)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    configuration = directory / "configuration.json"
    configuration.write_text(json.dumps({"api_token": "demo-token", "_base_url": f"http://127.0.0.1:{api.server_address[1]}"}))
    def job(name, tables):
        return {"sync_id": name, "root": str(ROOT), "connector": str(ROOT / "connectors/project_api/connector.py"),
                "configuration": str(configuration), "selected_tables": tables,
                "destination": {"type": "sqlite", "path": str(directory / (name + ".db")), "batch_size": 2},
                "state_path": str(directory / "runtime.db"), "timeout_seconds": 30,
                "log_dir": str(directory / "logs"), "python_executable": None, "initial_positions": {}, "output_modes": {}}
    def count(database, table):
        with sqlite3.connect(database) as connection:
            return connection.execute('SELECT COUNT(*) FROM "' + table + '"').fetchone()[0]
    report = {}
    try:
        mixed = job("mixed", ["projects", "tasks"])
        first = run_sync(mixed)
        report["initial"] = {"projects": count(mixed["destination"]["path"], "projects"), "tasks": count(mixed["destination"]["path"], "tasks")}
        assert report["initial"] == {"projects": 3, "tasks": 9}
        fixture = json.loads(data.read_text())
        fixture["tasks"].append({"id": "demo2-new", "project_id": "p1", "title": "新增任务", "status": "open", "updated_at": "2099-01-01T00:00:00Z"})
        data.write_text(json.dumps(fixture))
        second = run_sync(mixed)
        report["incremental"] = {"tasks": count(mixed["destination"]["path"], "tasks"), "state": second["state"]}
        assert report["incremental"]["tasks"] == 10
        recovery = job("recovery", ["tasks"])
        api.fail_project, api.fail_page = "p2", 2
        try:
            run_sync(recovery)
            raise AssertionError("Injected failure was ignored")
        except ExecutionError:
            pass
        store = StateStore(recovery["state_path"])
        try:
            failed_state = store.load("recovery")
        finally:
            store.close()
        assert failed_state == {}
        report["failure"] = {"state": failed_state, "rows_already_committed": count(recovery["destination"]["path"], "tasks")}
        api.fail_project = None
        run_sync(recovery)
        report["recovered"] = {"tasks": count(recovery["destination"]["path"], "tasks")}
        assert report["recovered"]["tasks"] == 10
        report["status"] = "passed"
        report["evidence"] = str(directory)
        (directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        api.shutdown()
        api.server_close()

if __name__ == "__main__":
    main()
