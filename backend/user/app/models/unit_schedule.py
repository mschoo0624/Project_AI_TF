"""Schedules shared by the accounts of one dongdae (unit_code). Stored in unit_schedules.db."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from user.app.unit_database import UnitBase


class UnitSchedule(UnitBase):
    __tablename__ = "unit_schedule"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    unit_code: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    date: Mapped[str] = mapped_column(String(10), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    # 상급부대 일괄 등록은 보류 상태라 지금은 '동대 자체'만 저장됩니다.
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="동대 자체")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="예정")
    manager: Mapped[str] = mapped_column(String(100), nullable=False)
    tasks: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # 두 사람이 같은 일정을 고칠 때 덮어쓰지 않기 위한 수정 번호
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
