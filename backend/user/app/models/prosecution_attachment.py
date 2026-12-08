"""Original attachment bytes owned by a saved complaint document."""
from sqlalchemy import ForeignKey, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from user.app.database import Base


class ProsecutionAttachment(Base):
    __tablename__ = 'prosecution_attachment'

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(
        ForeignKey('prosecution_document.id', ondelete='CASCADE'), index=True,
    )
    filename: Mapped[str] = mapped_column(String(200), nullable=False)
    content_type: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    # Listing or retaining attachments should not load their binary contents.
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, deferred=True)
