"""Historical fallback status captured before a formation designation change."""

from __future__ import annotations

from sqlalchemy import ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from user.app.database import Base


class FormationHistoryStatus(Base):
    __tablename__ = "formation_history_status"

    person_id: Mapped[str] = mapped_column(ForeignKey("person.military_number"), primary_key=True)
    service_year: Mapped[int] = mapped_column(Integer, primary_key=True)
    mobilization_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
