"""Build the minimum formation tree the shared placement rules need.

Placement fails closed unless a squad sits under a root whose name equals Person.unit and the
squad has a category (5~6년차 / 7~8년차 / 동원지정 / 동원미지정).
"""
from sqlalchemy.orm import Session

from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import Squad

ROOT = "삼각동대"


def attach_squads(
    db: Session,
    categories: dict[int, str | None],
    *,
    root_name: str = ROOT,
    capacity: int | None = None,
    platoon: str | None = "1소대",
) -> OrganizationNode:
    """Put existing Squad rows (by id) under one root/platoon and set their categories."""
    root = db.query(OrganizationNode).filter_by(kind="root", name=root_name).one_or_none()
    if root is None:
        root = OrganizationNode(kind="root", name=root_name)
        db.add(root)
        db.flush()
    parent = root
    if platoon:
        parent = (db.query(OrganizationNode)
                  .filter_by(kind="platoon", name=platoon, parent_id=root.id).one_or_none())
        if parent is None:
            parent = OrganizationNode(kind="platoon", name=platoon, parent_id=root.id)
            db.add(parent)
            db.flush()
    for squad_id, category in categories.items():
        squad = db.get(Squad, squad_id)
        squad.category = category
        db.add(OrganizationNode(kind="squad", name=squad.name, parent_id=parent.id,
                                squad_id=squad_id, planned_strength=capacity))
    db.flush()
    return root


def add_squads(
    db: Session,
    categories: dict[str, str | None],
    *,
    root_name: str = ROOT,
    capacity: int | None = None,
    platoon: str | None = "1소대",
) -> dict[str, Squad]:
    """Create named squads with categories under one root/platoon; returns them by name."""
    squads = {name: Squad(name=name) for name in categories}
    db.add_all(squads.values())
    db.flush()
    attach_squads(db, {squad.id: categories[name] for name, squad in squads.items()},
                  root_name=root_name, capacity=capacity, platoon=platoon)
    return squads


def _formation_tree(
	db: Session, squad_ids: list[int], unit: str = ROOT, category: str | None = "동원지정",
) -> None:
	root = OrganizationNode(id=1, kind="root", name=unit)
	db.add(root)
	for index, squad_id in enumerate(squad_ids):
		platoon = OrganizationNode(
			id=10 + index, kind="platoon", name=f"{index + 1}소대", parent_id=root.id,
		)
		db.add(platoon)
		db.add(Squad(id=squad_id, name=f"{index + 1}분대", category=category))
		db.add(OrganizationNode(
			id=100 + index, kind="squad", name=f"{index + 1}분대",
			parent_id=platoon.id, squad_id=squad_id, planned_strength=11,
		))
	db.flush()



def _person(
	military_number: str,
	*,
	unit: str = ROOT,
	position: str = "소총수",
	service_year: int = 2,
	squad_id: int | None = None,
	rank: str = "병장",
	branch: str = "육군",
) -> Person:
	return Person(
		military_number=military_number, name=military_number, unit=unit,
		branch=branch, rank=rank, service_year=service_year, position=position,
		mobilization_status="동원지정", status="active", squad_id=squad_id,
	)
