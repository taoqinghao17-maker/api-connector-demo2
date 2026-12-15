import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .executor import discover, load_job, run_sync, sync_lock
from .state_store import StateStore


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local API connector SDK demo")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("sync", "state", "inspect", "reset-state"):
        command = commands.add_parser(name)
        command.add_argument("--job", required=True)
    discovery = commands.add_parser("discover")
    discovery.add_argument("--connector", required=True)
    discovery.add_argument("--config", required=True)
    web = commands.add_parser("web")
    web.add_argument("--port", type=int, default=8788)
    web.add_argument("--workspace", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "web":
            from connector_demo.web.server import main as web_main

            arguments = ["--port", str(args.port)]
            if args.workspace is not None:
                arguments.extend(["--workspace", str(args.workspace)])
            return web_main(arguments)
        if args.command == "discover":
            result = discover(args.connector, args.config)
        else:
            job = load_job(args.job)
            if args.command == "sync":
                result = run_sync(job)
            elif args.command == "inspect":
                path = Path(job["destination"]["path"])
                if not path.is_file():
                    raise ValueError("Target database does not exist; run sync first")
                connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
                connection.row_factory = sqlite3.Row
                try:
                    result = {}
                    for table in job["selected_tables"]:
                        quoted = '"' + table.replace('"', '""') + '"'
                        count = connection.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
                        rows = connection.execute(f"SELECT * FROM {quoted} LIMIT 20").fetchall()
                        result[table] = {"count": count, "sample": [dict(row) for row in rows]}
                finally:
                    connection.close()
            else:
                store = StateStore(job["state_path"])
                try:
                    if args.command == "reset-state":
                        with sync_lock(job["state_path"], job["sync_id"]):
                            store.reset(job["sync_id"])
                    result = {"sync_id": job["sync_id"], "state": store.load(job["sync_id"])}
                finally:
                    store.close()
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except Exception as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
