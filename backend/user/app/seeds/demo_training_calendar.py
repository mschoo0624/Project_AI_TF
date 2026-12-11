"""Correct the existing example calendar once during development/build preparation."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json

from sqlalchemy.engine import Engine


SEED_ACTION = "demo.training_calendar.v2"


def prepare_demo_training_calendar(bind: Engine) -> dict[str, object]:
    from align_demo_training_dates import align_dates

    if bind.dialect.name != "sqlite":
        raise RuntimeError("예시 훈련 일정 준비는 SQLite DB에서만 지원합니다.")
    with closing(bind.raw_connection()) as pooled:
        connection = pooled.driver_connection
        previous_row_factory = connection.row_factory
        try:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM audit_log WHERE action=? LIMIT 1", (SEED_ACTION,)).fetchone():
                connection.rollback()
                return {"applied": False, "already_applied": True}

            report = align_dates(connection, strict_fixtures=True)
            if not report.get("checked_education", 0):
                connection.rollback()
                return {"applied": False, "already_applied": False, **report}

            connection.execute(
                """INSERT INTO audit_log
                   (action, table_name, actor_label, after_data, created_at, source, summary)
                   VALUES (?, 'training_schedule', 'system', ?, ?, 'seed', ?)""",
                (SEED_ACTION, json.dumps(report, ensure_ascii=False, sort_keys=True),
                 datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
                 "예시 훈련의 요일·장소 및 작계 집중주 배치 적용"),
            )
            connection.commit()
            return {"applied": True, "already_applied": False, **report}
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.row_factory = previous_row_factory
