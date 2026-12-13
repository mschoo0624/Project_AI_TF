"""Squad database model for the SQLite testing phase."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from user.app.database import Base

DEFAULT_SQUAD_CAPACITY = 11

if TYPE_CHECKING:
    from user.app.models.person import Person


class Squad(Base):
    __tablename__ = "squad"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # 분대 구분(5~6년차/7~8년차/동원지정/동원미지정). NULL이면 미지정이라 자동편성에서 제외된다.
    category: Mapped[str | None] = mapped_column(String(16), nullable=True)

    persons: Mapped[list["Person"]] = relationship(back_populates="squad")

