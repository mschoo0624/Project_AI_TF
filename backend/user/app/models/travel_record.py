"""Overseas departure/return records linked to the person roster."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from user.app.database import Base
from user.app.models.person import Person


class TravelRecord(Base):
    __tablename__ = "travel_record"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    person_id: Mapped[str] = mapped_column(ForeignKey("person.military_number"), nullable=False, index=True)
    country: Mapped[str] = mapped_column(String(50), nullable=False)
    departure_date: Mapped[date] = mapped_column(Date, nullable=False)
    expected_return_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    actual_return_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    # person.status before this trip, restored on return unless someone changed it meanwhile.
    previous_person_status: Mapped[str | None] = mapped_column(String(50), nullable=True)
    hold_postponement_id: Mapped[int | None] = mapped_column(ForeignKey("postponement.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    person: Mapped[Person] = relationship()
