import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class StateStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(self.path), timeout=30)
        self.connection.execute("PRAGMA busy_timeout = 30000")
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS sync_states ("
            "sync_id TEXT PRIMARY KEY, state_json TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS runs ("
            "run_id TEXT PRIMARY KEY, sync_id TEXT NOT NULL, status TEXT NOT NULL, "
            "started_at TEXT NOT NULL, finished_at TEXT, records_submitted INTEGER NOT NULL DEFAULT 0, "
            "records_committed INTEGER NOT NULL DEFAULT 0, error TEXT)"
        )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS checkpoints ("
            "run_id TEXT NOT NULL, checkpoint_id TEXT NOT NULL, state_json TEXT NOT NULL, "
            "records_committed INTEGER NOT NULL, confirmed_at TEXT NOT NULL, "
            "PRIMARY KEY (run_id, checkpoint_id))"
        )
        self.connection.commit()

    def load(self, sync_id):
        row = self.connection.execute(
            "SELECT state_json FROM sync_states WHERE sync_id = ?", (sync_id,)
        ).fetchone()
        return json.loads(row[0]) if row else {}

    def start_run(self, run_id, sync_id):
        with self.connection:
            # The executor holds the OS lock for this sync_id. Any older
            # running row belongs to a process that exited without cleanup.
            self.connection.execute(
                "UPDATE runs SET status='failed', finished_at=?, error=? WHERE sync_id=? AND status='running'",
                (utc_now(), "Previous worker exited before completion", sync_id),
            )
            self.connection.execute(
                "INSERT INTO runs (run_id, sync_id, status, started_at) VALUES (?, ?, 'running', ?)",
                (run_id, sync_id, utc_now()),
            )

    def confirm(self, sync_id, run_id, checkpoint_id, state, records_committed):
        serialized = json.dumps(state, ensure_ascii=False, allow_nan=False)
        timestamp = utc_now()
        with self.connection:
            self.connection.execute(
                "INSERT INTO sync_states (sync_id, state_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(sync_id) DO UPDATE SET state_json = excluded.state_json, "
                "updated_at = excluded.updated_at",
                (sync_id, serialized, timestamp),
            )
            self.connection.execute(
                "INSERT INTO checkpoints (run_id, checkpoint_id, state_json, "
                "records_committed, confirmed_at) VALUES (?, ?, ?, ?, ?)",
                (run_id, str(checkpoint_id), serialized, records_committed, timestamp),
            )

    def finish_run(self, run_id, status, submitted, committed, error=None):
        with self.connection:
            self.connection.execute(
                "UPDATE runs SET status = ?, finished_at = ?, records_submitted = ?, "
                "records_committed = ?, error = ? WHERE run_id = ?",
                (status, utc_now(), submitted, committed, error, run_id),
            )

    def reset(self, sync_id):
        with self.connection:
            self.connection.execute("DELETE FROM sync_states WHERE sync_id = ?", (sync_id,))

    def close(self):
        self.connection.close()
