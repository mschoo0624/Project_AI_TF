"""Reversible designation changes made when a person joins a squad."""

from __future__ import annotations

from sqlalchemy import Boolean, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from user.app.database import Base


class FormationDesignation(Base):
    __tablename__ = "formation_designation"

    person_id: Mapped[str] = mapped_column(ForeignKey("person.military_number"), primary_key=True)
    service_year: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    previous_annual_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    previous_annual_exists: Mapped[bool] = mapped_column(Boolean, nullable=False)
    changed: Mapped[bool] = mapped_column(Boolean, nullable=False)
