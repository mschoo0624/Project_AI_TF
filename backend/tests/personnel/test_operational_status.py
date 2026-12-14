"""Personnel badges, registration changes and formation eligibility."""

from datetime import timedelta
import pytest

from backend.tests.support.http import get_json, make_client as api_client
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from user.app.api import reservists, squads
from user.app.database import Base
from user.app.models.education import Education
from user.app.models.annual_status import AnnualStatus
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.squad import Squad
from user.app.services.person_status import assignment_blockers, operational_statuses
from user.app.services.assignment import confirm_assignment_selections
from user.app.services.training_recalculation import _today_korea
from sqlalchemy.pool import StaticPool
from backend.tests.support.formation import attach_squads


@pytest.fixture
def database():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Squad(name="가상분대"))
        db.add(Person(military_number="OLD", name="old", branch="육군", service_year=1,
                      rank="병장", position="소총수", mobilization_status="동원미지정"))
        db.commit()
    yield engine
    engine.dispose()


def make_client(engine):
    return api_client(engine, reservists.persons_router, squads.router)


def place_old_under_root(db):
    attach_squads(db, {db.scalar(select(Squad.id)): "동원지정"})
    db.get(Person, "OLD").unit = "삼각동대"
    db.flush()


def test_badges_use_current_approved_period_and_canonical_prosecution(database):
    engine = database
    today = _today_korea()
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.position, person.mobilization_status = "행정병", "동원지정"
        for state, offset in (("pending", 0), ("rejected", 0), ("approved", -30), ("approved", 30)):
            db.add(Postponement(person_id="OLD", type="hold", status=state, reason="test",
                                start_date=today + timedelta(days=offset),
                                end_date=today + timedelta(days=offset + 2)))
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["편성 가능"]
        db.add(Postponement(person_id="OLD", type="delay", status="approved", reason="test",
                            start_date=today, end_date=today))
        db.add(Education(person_id="OLD", education_year=1, training_year=today.year,
                         scheduled_date=today, training_type="동원훈련Ⅰ형",
                         attendance_status="무단불참", training_hours=0, confirmed_by=None))
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["연기"]



@pytest.mark.parametrize(("changes", "expected"), [
    ({"mobilization_status": "학생예비군"}, ["학생예비군"]),
    ({"mobilization_status": "동원미지정"}, ["동원미지정", "편성 가능"]),
    ({"mobilization_status": "동원지정"}, ["편성 가능"]),
    ({"service_year": 0}, ["0년차", "동원미지정"]),
    ({"service_year": None}, ["연차 미등록", "동원미지정"]),
    ({"status": "inactive"}, ["비활성", "동원미지정"]),
])
def test_operational_status_describes_real_conditions(database, changes, expected):
    engine = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        for key, value in changes.items():
            setattr(person, key, value)
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == expected



def test_student_badge_uses_current_annual_status_and_flags_invalid_membership(database):
    engine = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        db.add(AnnualStatus(person_id="OLD", service_year=2, mobilization_status="학생예비군"))
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["동원미지정", "편성 가능"]
        db.add(AnnualStatus(person_id="OLD", service_year=1, mobilization_status="학생예비군"))
        person.squad_id = db.scalar(select(Squad.id))
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["학생예비군", "동원 상태 확인 필요", "편성 확인 필요"]



def test_profile_and_squad_status_refresh_after_registration_change(database):
    engine = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.mobilization_status = "동원지정"
        person.specialty = "1111"
        db.flush()
        place_old_under_root(db)
        confirm_assignment_selections(db, [("OLD", db.scalar(select(Squad.id)))])
    client = make_client(engine)
    profile = get_json(client, "/persons/OLD")
    assert profile["operational_statuses"] == ["편성 완료"]
    members = [person for squad in get_json(client, "/squads") for person in squad["roster"]]
    assert members[0]["operational_statuses"] == ["편성 완료"]
    payload = {key: profile[key] or "" for key in (
        "military_number", "name", "unit", "branch", "mobilization_status", "position", "specialty",
    )}
    response = client.patch("/persons/OLD/profile", json={**payload, "status": "inactive"})
    assert response.status_code == 200, response.text
    assert response.json()["operational_statuses"] == ["비활성"]
    assert response.json()["squad_id"] is None
    assert get_json(client, "/persons/OLD")["operational_statuses"] == ["비활성"]
    assert get_json(client, "/persons/roster")[0]["operational_statuses"] == ["비활성"]
    assert not any(squad["roster"] for squad in get_json(client, "/squads"))



@pytest.mark.parametrize(("stored", "annual", "blocker"), [
    ("동원지정", "학생예비군", "학생예비군"),
    ("학생예비군", "동원지정", "학생예비군"),
    ("동원지정", "동원미지정", "동원 상태 확인 필요"),
    ("동원미지정", "동원지정", "동원 상태 확인 필요"),
    ("일부보류", "동원지정", "보류"),
    ("동원지정", "일부보류", "보류"),
])
def test_conflicting_designations_and_real_exclusions_block_assignment(database, stored, annual, blocker):
    from user.app.services.person_status import assignment_blockers

    engine = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.mobilization_status = stored
        db.add(AnnualStatus(person_id="OLD", service_year=1, mobilization_status=annual))
        db.flush()
        place_old_under_root(db)
        db.commit()
        labels = operational_statuses(db, [person])["OLD"]
        assert "동원 상태 확인 필요" in labels
        blocked = assignment_blockers(db, [person])
        assert ("편성 가능" in labels) == (blocker is None)
        if blocker:
            assert blocker in blocked["OLD"]
            if blocker == "동원 상태 확인 필요":
                assert "동원 상태 확인 필요" in labels
                with pytest.raises(ValueError, match="편성 자격 제외: 동원 상태 확인 필요"):
                    confirm_assignment_selections(db, [("OLD", db.scalar(select(Squad.id)))])
        else:
            assert "OLD" not in blocked
            confirm_assignment_selections(db, [("OLD", db.scalar(select(Squad.id)))])
            assert "편성 완료" in operational_statuses(db, [person])["OLD"]
            assert "편성 확인 필요" not in operational_statuses(db, [person])["OLD"]
            assert "동원 상태 확인 필요" not in operational_statuses(db, [person])["OLD"]
        # Formation never changes designation.
        assert person.mobilization_status == stored



@pytest.mark.parametrize(("stored", "annual", "expected"), [
    (None, "동원지정", ["편성 가능"]), ("", "동원지정", ["편성 가능"]), ("동원지정", None, ["편성 가능"]),
    ("동원지정", "", ["편성 가능"]),
    # In 동원 years the squad category comes from the designation, so it must be known.
    ("unknown", None, ["동원 구분 확인 필요"]), (None, None, ["동원 구분 미등록"]),
])
def test_missing_designation_sources_are_not_conflicts_but_category_needs_one(database, stored, annual, expected):
    from user.app.services.person_status import assignment_blockers

    engine = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.mobilization_status = stored
        if annual is not None:
            db.add(AnnualStatus(person_id="OLD", service_year=1, mobilization_status=annual))
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == expected
        assert "동원 상태 확인 필요" not in assignment_blockers(db, [person]).get("OLD", "")
        assert ("OLD" in assignment_blockers(db, [person])) == (expected != ["편성 가능"])



def test_equivalent_designation_aliases_do_not_create_conflict(database):
    engine = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.mobilization_status = "지정"
        db.add(AnnualStatus(person_id="OLD", service_year=1, mobilization_status="designated"))
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["편성 가능"]



def test_warning_endpoint_and_csv_use_review_only_labels_without_assigning(database):
    import csv
    import io
    from user.app.copilot import exports

    engine = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.mobilization_status = "동원지정"
        db.add(Education(person_id="OLD", education_year=1, training_year=_today_korea().year,
                         training_type="동원훈련Ⅰ형", attendance_status="무단불참",
                         training_hours=0, confirmed_by="unit-test"))
        db.commit()
    client = make_client(engine)
    warning = client.post("/squads/assignments/review-warning", json=["OLD"])
    assert warning.status_code == 200, warning.text
    assert warning.json() == {"flagged": True}
    assert client.post("/squads/assignments/review-warning", json=["missing"]).status_code == 404
    with Session(engine) as db:
        result = exports.export_list(db, exports.ExportArgs(everyone=True))
        _, content, _ = exports.lookup(result.download.url.rsplit("/", 1)[-1])
        row = next(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
        assert set(row["상태"].split(" · ")) == {"고발 검토 대상", "편성 대상"}
        assert db.get(Person, "OLD").squad_id is None



def test_partial_hold_has_a_visible_hold_reason(database):
    from user.app.services.person_status import assignment_blockers

    engine = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.mobilization_status = "일부보류"
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["보류"]
        assert "보류" in assignment_blockers(db, [person])["OLD"]
