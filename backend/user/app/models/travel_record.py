"""Overseas departure/return records linked to the person roster."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship, synonym

from user.app.database import Base
from user.app.models.person import Person


class TravelRecord(Base):
    __tablename__ = "travel_record"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    person_id: Mapped[str] = mapped_column(ForeignKey("person.military_number"), nullable=False, index=True)
    country: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    departure_date: Mapped[date] = mapped_column(Date, nullable=False)
    expected_return_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    actual_return_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="출국자")
    # person.status before this trip, restored on return unless someone changed it meanwhile.
    previous_person_status: Mapped[str | None] = mapped_column(String(50), nullable=True)
    hold_postponement_id: Mapped[int | None] = mapped_column(ForeignKey("postponement.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    # stay(일반 국외여행·체류), seaman(외항선원), aircrew(국제선 조종사·승무원).
    # 선원·승무원은 departure_date/actual_return_date가 승선·하선일, 업무 시작·종료일입니다.
    kind: Mapped[str] = mapped_column(String(10), nullable=False, default="stay", server_default="stay")
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="수동입력", server_default="수동입력")
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="", server_default="")
    organization: Mapped[str] = mapped_column(String(100), nullable=False, default="", server_default="")
    intl_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    doc_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    doc_memo: Mapped[str] = mapped_column(String(200), nullable=False, default="", server_default="")
    dual_national: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    mma_checked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")

    # 판정 규칙(travel_rules)에서 쓰는 이름
    start_date = synonym("departure_date")
    end_date = synonym("actual_return_date")

    person: Mapped[Person] = relationship()
