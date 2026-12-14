"""Resolve squad labels and full unit paths with one batched tree read."""

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.models.organization import OrganizationNode
from user.app.models.squad import Squad


def squad_labels(db: Session, squad_ids: Iterable[int | None], *, full_path: bool = False) -> dict[int, str]:
    ids = {squad_id for squad_id in squad_ids if squad_id is not None}
    if not ids:
        return {}
    names = dict(db.execute(select(Squad.id, Squad.name).where(Squad.id.in_(ids))).all())
    nodes = {node.id: node for node in db.scalars(select(OrganizationNode).order_by(OrganizationNode.id))}
    by_squad = {}
    for node in nodes.values():
        if node.squad_id in ids:
            by_squad.setdefault(node.squad_id, node)
    result = {}
    for squad_id in ids:
        node = by_squad.get(squad_id)
        if full_path:
            parts, visited = [], set()
            while node is not None and node.id not in visited:
                parts.append(node.name)
                visited.add(node.id)
                node = nodes.get(node.parent_id)
            if parts or squad_id in names:
                result[squad_id] = ' > '.join(reversed(parts)) if parts else names[squad_id]
        else:
            parent = nodes.get(node.parent_id) if node is not None else None
            result[squad_id] = (
                f'{parent.name} {node.name}'
                if parent is not None and parent.kind == 'platoon' and not node.name.startswith(parent.name)
                else names.get(squad_id, f'{squad_id}번 분대')
            )
    return result


def squad_label(db: Session, squad_id: int) -> str:
    return squad_labels(db, [squad_id])[squad_id]
