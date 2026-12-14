"""Safety helpers shared by the maintenance scripts that write to a database file.

Scripts work on isolated copies by default. The live DB is only accepted with an
explicit, verified backup taken outside the repository (backend stopped first).
"""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import sys

BACKEND = Path(__file__).resolve().parent
REPO = BACKEND.parent
LIVE_DB = (BACKEND / "project_ai_tf.db").resolve()


def is_live(path: Path) -> bool:
    """Any database carrying the live file name is treated as live, wherever it sits.

    Path identity alone is not enough: the maintenance scripts also run from git
    worktrees whose own backend/project_ai_tf.db is a different (often absent) file.
    """
    path = path.resolve()
    if path.name == LIVE_DB.name:
        return True
    return LIVE_DB.exists() and path.exists() and path.samefile(LIVE_DB)


def guard_isolated_path(raw: Path) -> Path:
    path = raw.resolve()
    if is_live(path):
        raise SystemExit(f"Refusing to modify the live database: {path}")
    if not path.is_file():
        raise SystemExit(f"Isolated DB copy not found: {path}")
    return path


def _row_count(path: Path, table: str) -> int:
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as connection:
        return connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]


def verify_backup(backup: Path, target: Path) -> Path:
    """The backup must live outside the repo, pass integrity_check and match the target's people."""
    backup = backup.resolve()
    if not backup.is_file():
        raise SystemExit(f"Backup not found: {backup}")
    if REPO in backup.parents:
        raise SystemExit(f"Backup must be stored outside the repository: {backup}")
    with sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True) as connection:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise SystemExit(f"Backup integrity check failed: {backup}")
    if _row_count(backup, "person") != _row_count(target, "person"):
        raise SystemExit("Backup person count differs from the target; take a fresh backup.")
    return backup


def resolve_target(db: Path, allow_live: Path | None) -> tuple[Path, bool]:
    """Return (path, live). The live DB needs --allow-live BACKUP; copies need nothing."""
    path = db.resolve()
    if is_live(path):
        if allow_live is None:
            raise SystemExit(f"Refusing to modify the live database without --allow-live BACKUP: {path}")
        if not path.is_file():
            raise SystemExit(f"Database not found: {path}")
        verify_backup(allow_live, path)
        return path, True
    if not path.is_file():
        raise SystemExit(f"Database not found: {path}")
    return path, False


def bind_app_engine(path: Path) -> None:
    """The app engine is created at import time, so point it at the target first."""
    os.environ["DB_PATH"] = str(path)
    os.environ["DATABASE_URL"] = f"sqlite:///{path}"
    os.environ.setdefault("DISABLE_BACKGROUND_JOBS", "1")
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    from user.app.database import main_db_path

    if main_db_path().resolve() != path.resolve():
        raise SystemExit(f"Engine is not bound to the target: {main_db_path()}")


def table_counts(connection) -> dict[str, int]:
    names = [row[0] for row in connection.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {name: connection.exec_driver_sql(f'SELECT COUNT(*) FROM "{name}"').scalar() for name in names}


def count_diff(before: dict[str, int], after: dict[str, int]) -> str:
    lines = ["table | before | after | change", "--- | --- | --- | ---"]
    for name in sorted(set(before) | set(after)):
        old, new = before.get(name, 0), after.get(name, 0)
        if old != new:
            lines.append(f"{name} | {old} | {new} | {new - old:+d}")
    unchanged = sorted(name for name in before if before[name] == after.get(name))
    lines.append(f"(unchanged: {', '.join(unchanged)})")
    return "\n".join(lines)
