from collections import Counter

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

import db_safety
import seed_formation_test_data as seed
from user.app.database import Base
from user.app.models.annual_status import AnnualStatus
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.models.user import User
from user.app.services.training_recalculation import _today_korea
from user.app.services.training_summary import prosecution_reasons


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'copy.db'}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine) as db:
        # The live layout before restructuring: 3 소대 × 4 squads, no 중대 node.
        root = OrganizationNode(kind="root", name=seed.UNIT)
        db.add(root)
        db.flush()
        for platoon_number in range(1, 4):
            platoon = OrganizationNode(kind="platoon", name=f"{platoon_number}소대", parent_id=root.id)
            db.add(platoon)
            db.flush()
            for number in range(1, 5):
                squad = Squad(name=f"가상{platoon_number}-{number}분대")
                db.add(squad)
                db.flush()
                db.add(OrganizationNode(kind="squad", name=squad.name, parent_id=platoon.id,
                                        squad_id=squad.id, planned_strength=11))
        db.add(User(username="chief", password_hash="x", role="approver"))
        db.add(Person(military_number="REAL-1", name="실제인원", branch="육군", rank="병장",
                      unit=seed.UNIT, service_year=2, position="소총수", mobilization_status="동원미지정"))
        db.add(Person(military_number="TEST-0001", name="가상예전1", branch="육군", rank="병장",
                      unit=seed.UNIT, service_year=2, position="소총수",
                      mobilization_status="동원미지정", is_test_data=True))
        db.flush()
        db.add(AnnualStatus(person_id="TEST-0001", service_year=2, mobilization_status="동원미지정"))
        db.commit()
    yield engine
    engine.dispose()


def test_regenerate_replaces_only_synthetic_people_and_rebuilds_the_tree(engine):
    with Session(engine) as db:
        with db.begin():
            result = seed.regenerate(db, _today_korea())
        assert result["deleted"]["person"] == 1 and result["deleted"]["annual_status"] == 1
        assert db.get(Person, "REAL-1").is_test_data is False
        assert db.get(Person, "TEST-0001") is None
        people = list(db.scalars(select(Person).where(Person.is_test_data.is_(True))))
        assert len(people) == sum(spec.count for spec in seed.SPECS) == 390
        assert len({person.name for person in people}) == len(people)
        for person in people:
            pattern = (seed.CADRE_NUMBER if person.rank in {"중사", "대위"} else seed.SOLDIER_NUMBER)
            assert pattern.fullmatch(person.military_number), person.military_number

        # D11 layout: 1중대 with 3 direct 분대 plus 3 소대 × 3 분대, 12 × 11 seats.
        squads = {row["squad_id"]: row for row in result["tree"]["squads"]}
        assert len(squads) == 12 and all(row["capacity"] == 11 for row in squads.values())
        seats = Counter()
        for row in squads.values():
            seats[row["category"]] += row["capacity"]
        assert dict(seats) == seed.CATEGORY_SEATS
        companies = list(db.scalars(select(OrganizationNode).where(OrganizationNode.kind == "company")))
        assert [node.name for node in companies] == ["1중대"]

        # 고발 검토 대상 is a warning only: flagged but still 편성 대상.
        flagged = prosecution_reasons(db, people)
        assert len(flagged) == 8
        by_number = {str(row["military_number"]): row for row in result["rows"]}
        assert all(by_number[number]["expected"] == "편성 대상" for number in flagged)

        table = seed.distribution_table(result["rows"])
        assert table.splitlines()[-1].endswith("390")

        # Spare 운전병 cover every 연차 group × 면허 in each 인원 구분, beyond the seats.
        spares = [row for row in result["rows"] if str(row["group"]).startswith("예비 운전병")]
        combos = Counter((row["category"], row["squad_category"], row["license"]) for row in spares)
        for category in ("병사", "부사관", "장교"):
            for squad_category in ("동원지정", "동원미지정", "7~8년차"):
                assert {license for (c, s, license) in combos if (c, s) == (category, squad_category)} \
                    == set(seed.LICENSES), (category, squad_category)
        assert {license for (c, s, license) in combos if (c, s) == ("병사", "5~6년차")} == set(seed.LICENSES)
        soldier_years = Counter((row["squad_category"], row["service_year"], row["license"])
                                for row in spares if row["category"] == "병사")
        assert all(soldier_years[("동원지정", year, license)] == 3
                   for year in (1, 2, 3, 4) for license in seed.LICENSES)

        # Every squad's legal pool offers at least one 운전병, before and after 자동편성.
        before = seed.driver_report(db)
        assert len(before) == 12 and all(row["pool_drivers"] >= 1 for row in before), before

        report = seed.run_auto_fill(db)
        placed = {row["military_number"] for row in report["result"]["assigned"]}
        controls = {person.military_number for person in people if person.unit != seed.UNIT}
        assert len(controls) == 8 and not placed & controls
        assert report["result"]["excluded_by_reason"]["소속 불일치"] == len(controls)
        assert report["result"]["total_assigned"] == 132  # every seat fills from the 390-person pool
        assert all(row["count"] <= row["capacity"] for row in report["squads"])
        after = seed.driver_report(db)
        assert all(row["pool_drivers"] >= 1 for row in after), after
        assert "운전병 없는 분대" in seed.driver_table(after)


def test_restructure_fails_closed_when_a_real_person_is_assigned(engine):
    with Session(engine) as db:
        squad_id = db.scalars(select(Squad.id)).first()
        db.get(Person, "REAL-1").squad_id = squad_id
        db.commit()
        with pytest.raises(SystemExit, match="non-synthetic"):
            seed.restructure_tree(db)


def test_seed_refuses_the_live_database_without_a_verified_backup():
    with pytest.raises(SystemExit, match="live database"):
        db_safety.resolve_target(seed.LIVE_DB, None)
