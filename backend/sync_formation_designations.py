"""Back up and synchronize existing squad members' mobilization designations."""

from __future__ import annotations

import argparse
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from reset_test_data import backup_database
from user.app.database import main_db_path
from user.app.models.annual_status import AnnualStatus
from user.app.models.formation_designation import FormationDesignation
from user.app.models.formation_history_status import FormationHistoryStatus
from user.app.models.person import Person
from user.app.services.formation_designation import DESIGNATED, designate_for_assignment


def synchronize(db: Session) -> dict[str, int]:
    members = list(db.scalars(select(Person).where(Person.squad_id.is_not(None))))
    original_squads = {person.military_number: person.squad_id for person in members}
    stored_changes = annual_changes = 0
    for person in members:
        squad_id = person.squad_id
        if squad_id is None:
            raise RuntimeError("Membership changed during synchronization")
        if db.get(FormationDesignation, person.military_number) is not None:
            continue
        from user.app.services.training_recalculation import _current_service_year, _today_korea
        year, _ = _current_service_year(person, _today_korea())
        annual = db.get(AnnualStatus, (person.military_number, year))
        stored_changes += person.mobilization_status != DESIGNATED
        annual_changes += annual is None or annual.mobilization_status != DESIGNATED
        designate_for_assignment(
            db, person, squad_id, actor_label="system: existing formation synchronization",
        )
    db.flush()
    if any(person.squad_id != original_squads[person.military_number] for person in members):
        raise RuntimeError("Synchronization would release or move an existing member; rolling back")
    return {"members": len(members), "stored_changed": stored_changes,
            "annual_changed": annual_changes}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=main_db_path())
    args = parser.parse_args()
    path = args.db.resolve()
    if not path.is_file():
        parser.error(f"Existing initialized database required: {path}")
    backup = backup_database(path)
    print(f"Verified backup: {backup}", flush=True)
    engine = create_engine(URL.create("sqlite", database=str(path)), connect_args={"timeout": 30})
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.commit()
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                FormationDesignation.__table__.create(connection, checkfirst=True)
                FormationHistoryStatus.__table__.create(connection, checkfirst=True)
                with Session(bind=connection, autoflush=False) as db:
                    result = synchronize(db)
                    db.commit()
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        print(f"Assigned members: {result['members']}; stored values changed: "
              f"{result['stored_changed']}; annual values changed: {result['annual_changed']}")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
