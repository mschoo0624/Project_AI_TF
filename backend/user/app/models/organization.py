"""Editable unit hierarchy; squad membership remains in the existing squad/person tables."""
from __future__ import annotations

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from user.app.database import Base


class OrganizationNode(Base):
    __tablename__ = "organization_node"
    __table_args__ = (UniqueConstraint("squad_id", name="uq_organization_squad"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("organization_node.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    squad_id: Mapped[int | None] = mapped_column(ForeignKey("squad.id"), nullable=True)
    # Per-squad configured capacity; parent totals are computed from descendants.
    planned_strength: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Legacy per-동대 (root) 부사관·장교 criteria order (JSON list); read only to derive the
    # default ranking rules until ranking_rules is saved or reset.
    cadre_priority: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Per-동대 (root) 전투편성 순위 기준 (JSON, see services/ranking_rules.py); NULL = default.
    ranking_rules: Mapped[str | None] = mapped_column(Text, nullable=True)
