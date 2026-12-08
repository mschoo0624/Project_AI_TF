"""Persisted editable complaint drafts; independent of filing or attendance status."""
from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from user.app.database import Base


class ProsecutionDocument(Base):
    __tablename__ = 'prosecution_document'

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    person_id: Mapped[str | None] = mapped_column(ForeignKey('person.military_number'), index=True, nullable=True)
    mode: Mapped[str] = mapped_column(String(20), nullable=False, default='linked', server_default='linked')
    unit_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    fields_json: Mapped[str] = mapped_column(Text, nullable=False)
    training_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False)
    creation_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(100), nullable=False)


class ProsecutionDocumentCounter(Base):
    """Last committed complaint sequence for each Korean calendar year."""
    __tablename__ = 'prosecution_document_counter'

    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    last_number: Mapped[int] = mapped_column(Integer, nullable=False)


class ProsecutionUnitSettings(Base):
    """Complaint information shared by accounts belonging to the same unit."""
    __tablename__ = 'prosecution_unit_settings'

    unit_code: Mapped[str] = mapped_column(String(20), primary_key=True)
    commander: Mapped[str] = mapped_column(String(200), nullable=False, default='')
    complainant_address: Mapped[str] = mapped_column(String(200), nullable=False, default='')
    office_phone: Mapped[str] = mapped_column(String(200), nullable=False, default='')
    mobile_phone: Mapped[str] = mapped_column(String(200), nullable=False, default='')
    police: Mapped[str] = mapped_column(String(200), nullable=False, default='')
