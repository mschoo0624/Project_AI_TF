"""Shared transfer confirmation and compatible squad fixtures."""
from sqlalchemy.orm import Session
from backend.tests.support.formation import attach_squads
from user.app.api.transfers import TransferConfirmation, confirm_transfer_intake
from user.app.models.squad import Squad


def confirm(db: Session, transfer_id: int, **choice):
	"""Call the endpoint directly; no body means the 1순위 recommendation."""
	return confirm_transfer_intake(transfer_id, TransferConfirmation(**choice) if choice else None, db)



def add_squad(db: Session, squad_id: int, category: str | None = "동원지정", name: str | None = None) -> None:
	db.add(Squad(id=squad_id, name=name or f"{squad_id}분대"))
	db.flush()
	attach_squads(db, {squad_id: category})
