from datetime import date

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

import seed_formation_test_data as seed
from user.app.database import Base
from user.app.models.annual_status import AnnualStatus
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.models.user import User
from user.app.services.training_recalculation import _today_korea


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'copy.db'}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine) as db:
        root = OrganizationNode(kind="root", name="삼각동대")
        db.add(root)
        db.flush()
        platoon = OrganizationNode(kind="platoon", name="1소대", parent_id=root.id)
        db.add(platoon)
        db.flush()
        for number in range(1, 15):
            squad = Squad(name=f"{number}분대")
            db.add(squad)
            db.flush()
            db.add(OrganizationNode(kind="squad", name=squad.name, parent_id=platoon.id,
                                    squad_id=squad.id, planned_strength=11))
        db.add(User(username="chief", password_hash="x", role="approver"))
        db.add(Person(military_number="REAL-1", name="실제인원", branch="육군", rank="병장",
                      unit="삼각동대", service_year=2, position="소총수", mobilization_status="동원미지정"))
        db.add(Person(military_number="TEST-0001", name="가상예전1", branch="육군", rank="병장",
                      unit="삼각동대", service_year=2, position="소총수",
                      mobilization_status="동원미지정", is_test_data=True))
        db.add(AnnualStatus(person_id="TEST-0001", service_year=2, mobilization_status="동원미지정"))
        db.commit()
    yield engine
    engine.dispose()


def test_regenerate_replaces_only_flagged_people_with_realistic_keys(engine):
    with Session(engine) as db:
        with db.begin():
            result = seed.regenerate(db, _today_korea())
        assert result["deleted"]["person"] == 1 and result["deleted"]["annual_status"] == 1
        assert db.get(Person, "REAL-1").is_test_data is False
        assert db.get(Person, "TEST-0001") is None
        people = list(db.scalars(select(Person).where(Person.is_test_data.is_(True))))
        assert len(people) == sum(spec.count for spec in seed.SPECS)
        assert len({person.name for person in people}) == len(people)
        for person in people:
            pattern = seed.SOLDIER_NUMBER if person.rank == "병장" else seed.CADRE_NUMBER
            assert pattern.fullmatch(person.military_number), person.military_number

        report = seed.run_auto_fill(db)
        placed = {row["military_number"] for row in report["result"]["assigned"]}
        controls = {person.military_number for person in people if person.unit != "삼각동대"}
        assert controls and not placed & controls
        assert report["result"]["excluded_by_reason"]["소속 불일치"] == len(controls)
        assert all(row["count"] <= row["capacity"] for row in report["squads"])


def test_seed_refuses_the_live_database():
    with pytest.raises(SystemExit, match="live database"):
        seed.guard_isolated_path(seed.LIVE_DB)
