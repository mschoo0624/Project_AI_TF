"""Separate SQLite file for unit schedules.

The shared project_ai_tf.db is used by the whole team and must not get new tables,
so schedules live in their own file (not tracked by git, created on first use).
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

UNIT_DB_PATH = Path(os.getenv("UNIT_DB_PATH", str(Path(__file__).resolve().parents[2] / "unit_schedules.db")))

unit_engine = create_engine(f"sqlite:///{UNIT_DB_PATH}", connect_args={"check_same_thread": False})
UnitSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=unit_engine)
UnitBase = declarative_base()

_create_lock = threading.Lock()
_created = False


def _create_tables_once() -> None:
    # 첫 요청이 동시에 들어와도 CREATE TABLE은 한 번만 실행합니다.
    global _created
    with _create_lock:
        if not _created:
            UnitBase.metadata.create_all(bind=unit_engine)
            _created = True


def get_unit_db():
    # 모델이 UnitBase에 등록된 뒤(요청 시점)에 없는 테이블만 만듭니다.
    _create_tables_once()
    db = UnitSessionLocal()
    try:
        yield db
    finally:
        db.close()
