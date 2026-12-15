"""Read-only preview queries. The sidebar never loads row contents."""
from contextlib import closing
from pathlib import Path
import sqlite3


def read_preview(path, table, columns=(), *, count_only=False):
    result = {"table": table, "columns": list(columns), "rows": [], "count": 0}
    path = Path(path)
    if not path.is_file():
        return result
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        found = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if found:
            quoted = '"' + table.replace('"', '""') + '"'
            result["count"] = db.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
            if not count_only:
                cursor = db.execute(f"SELECT * FROM {quoted} LIMIT 100")
                result["columns"] = [column[0] for column in cursor.description]
                result["rows"] = [dict(row) for row in cursor]
    return result
