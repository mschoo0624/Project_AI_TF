"""출입국 기록(travel_record)에 대해 담당자가 확정한 연기·보류 처리, 이력, 첨부파일."""
from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from user.app.database import Base


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TravelAttachment(Base):
    """기록에 붙인 증빙 파일. 파일 내용은 DB가 아니라 서버 폴더에 저장합니다."""

    __tablename__ = "travel_attachment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    record_id: Mapped[int] = mapped_column(ForeignKey("travel_record.id"), nullable=False, index=True)
    person_id: Mapped[str] = mapped_column(ForeignKey("person.military_number"), nullable=False, index=True)
    filename: Mapped[str] = mapped_column(String(200), nullable=False)
    stored_name: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    uploaded_by: Mapped[str] = mapped_column(String(100), nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_now)


class TravelDecision(Base):
    """담당자가 확정한 처리. type: defer(훈련 1건 연기) 또는 hold(보류 1건).

    status: active(적용 중), released(보류해소), cancelled(처리 취소)
    """

    __tablename__ = "travel_decision"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    person_id: Mapped[str] = mapped_column(ForeignKey("person.military_number"), nullable=False, index=True)
    record_id: Mapped[int] = mapped_column(ForeignKey("travel_record.id"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    type: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="active")
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    decided_by: Mapped[str] = mapped_column(String(100), nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_now)
    closed_by: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class TravelLink(Base):
    """확정 처리가 어느 훈련에 어떤 연기·보류 기록을 만들었는지."""

    __tablename__ = "travel_link"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    decision_id: Mapped[int] = mapped_column(ForeignKey("travel_decision.id"), nullable=False, index=True)
    education_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    postponement_id: Mapped[int] = mapped_column(ForeignKey("postponement.id"), nullable=False)


class TravelLog(Base):
    __tablename__ = "travel_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    person_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    changed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_now)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
