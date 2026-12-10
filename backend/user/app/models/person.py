"""Person database model for the SQLite testing phase."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Date, ForeignKey, Integer, String, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from user.app.database import Base

if TYPE_CHECKING:
    from user.app.models.assignment import Assignment
    from user.app.models.annual_status import AnnualStatus
    from user.app.models.education import Education
    from user.app.models.squad import Squad


class Person(Base):
    __tablename__ = "person"

    military_number: Mapped[str] = mapped_column(String(50), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    branch: Mapped[str] = mapped_column(String(50), default="육군", nullable=False)
    rank: Mapped[str | None] = mapped_column(String(50), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(100), nullable=True)
    callup_unit: Mapped[str | None] = mapped_column(String(100), nullable=True)
    assembly_time: Mapped[str | None] = mapped_column(String(100), nullable=True)
    response_time: Mapped[str | None] = mapped_column(String(100), nullable=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    specialty: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Populate from verified personnel records; this task does not infer origin.
    origin_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    service_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    discharge_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    callup_release_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    position: Mapped[str | None] = mapped_column(String(50), nullable=True)
    mobilization_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    status: Mapped[str] = mapped_column(String(50), default="active")
    squad_id: Mapped[int | None] = mapped_column(ForeignKey("squad.id"), nullable=True)
    registration_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # 운전병 면허 등급(대형/중형/소형); 순위 2순위 정렬에만 사용한다.
    driver_license_class: Mapped[str | None] = mapped_column(String(4), nullable=True)
    # Explicit marker for generated test people; 군번 format no longer identifies them.
    is_test_data: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)

    squad: Mapped["Squad | None"] = relationship(back_populates="persons")
    assignments: Mapped[list["Assignment"]] = relationship(back_populates="person")
    annual_statuses: Mapped[list["AnnualStatus"]] = relationship(
        back_populates="person", cascade="all, delete-orphan"
    )
    education_records: Mapped[list["Education"]] = relationship(back_populates="person")

