from concurrent.futures import ThreadPoolExecutor
from datetime import date
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select
from sqlalchemy.orm import Session, sessionmaker

from user.app.api import organization as organization_api
from user.app.api import squads as squads_api
from user.app.database import Base, get_db
from user.app.models.annual_status import AnnualStatus
from user.app.models.assignment import Assignment
from user.app.models.audit_log import AuditLog
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.models.user import User
from user.app.services.auth import issue_session
from user.app.services.organization import (
    FormationPreviewChanged, confirm_formation_preview, formation_overview, undo_formation_auto_fill,
)


def _engine(path):
    from sqlalchemy import create_engine

    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False, "timeout": 10})

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    return engine


def _person(db, number, *, branch="해군", rank="병장", position="행정병",
            service_year=1, status="active", mobilization_status="동원지정", squad_id=None,
            unit="root"):
    person = Person(
        military_number=number, name=number, branch=branch, rank=rank,
        position=position, specialty="3111101", service_year=service_year,
        status=status, mobilization_status=mobilization_status, squad_id=squad_id, unit=unit,
    )
    db.add(person)
    return person


def _formation(db, capacity=5):
    root = OrganizationNode(kind="root", name="root")
    squad = Squad(name="1분대", category="동원지정")
    db.add_all([root, squad])
    db.flush()
    node = OrganizationNode(
        parent_id=root.id, kind="squad", name=squad.name,
        squad_id=squad.id, planned_strength=capacity,
    )
    db.add(node)
    _person(db, "existing", squad_id=squad.id)
    return node


def test_formation_overview_uses_shared_blockers_and_prioritizes_each_exclusion():
    engine = _engine(":memory:")
    with Session(engine) as db:
        node = _formation(db, capacity=2)
        _person(db, "marine", branch="해병대")
        _person(db, "hold", status="hold", mobilization_status="학생예비군", service_year=None)
        _person(db, "delay", status="delay")
        _person(db, "inactive", status="inactive")
        _person(db, "zero-year", service_year=0)
        _person(db, "student", mobilization_status="학생예비군")
        _person(db, "unknown", position=None)
        db.commit()

        overview = formation_overview(db, node.id)

        assert overview["counts"] == {
            "total_people": 8,
            "assigned": 1,
            "eligible_candidates": 1,
            "excluded_candidates": 6,
            "expected_assignments": 1,
            "vacancies_before": 1,
            "vacancies": 0,
            "remaining_eligible": 0,
        }
        assert overview["excluded_by_reason"] == {
            "보류": 1, "연기": 1, "비활성": 1, "0년차": 1,
            "학생예비군": 1, "직책 미등록": 1,
        }
        rows = {row["military_number"]: row for row in overview["people"]}
        assert rows["existing"]["service_year"] == 1
        assert rows["marine"]["service_year"] == 1
        assert rows["zero-year"]["service_year"] == 0
        assert rows["hold"]["service_year"] is None
        assert rows["marine"]["assignment_state"] == "eligible"
        assert rows["marine"]["category"] == "동원지정"
        assert "편성 가능" in rows["marine"]["operational_statuses"]
        assert rows["hold"]["exclusion_reason"] == "보류"
        [squad] = overview["squads"]
        assert [member["military_number"] for member in squad["members"]] == ["existing"]
        assert [member["military_number"] for member in squad["proposed"]] == ["marine"]
        assert all(not group["people"] for group in overview["available"])
        assert overview["assignments"][0]["military_number"] == "marine"

    engine.dispose()


def test_formation_groups_different_nco_and_officer_ranks_by_category():
    engine = _engine(":memory:")
    with Session(engine) as db:
        root = OrganizationNode(kind="root", name="root")
        nco_squad = Squad(name="부사관 분대", category="동원지정")
        officer_squad = Squad(name="장교 분대", category="동원지정")
        db.add_all([root, nco_squad, officer_squad])
        db.flush()
        nco_node = OrganizationNode(
            parent_id=root.id, kind="squad", name=nco_squad.name,
            squad_id=nco_squad.id, planned_strength=2,
        )
        officer_node = OrganizationNode(
            parent_id=root.id, kind="squad", name=officer_squad.name,
            squad_id=officer_squad.id, planned_strength=2,
        )
        db.add_all([nco_node, officer_node])
        _person(db, "nco-existing", rank="하사", squad_id=nco_squad.id)
        _person(db, "nco-candidate", rank="중사")
        _person(db, "officer-existing", rank="소위", squad_id=officer_squad.id)
        _person(db, "officer-candidate", rank="중위")
        db.commit()

        overview = formation_overview(db, root.id)

        assert {
            row["military_number"]: row["squad_id"] for row in overview["assignments"]
        } == {
            "nco-candidate": nco_squad.id,
            "officer-candidate": officer_squad.id,
        }
        assert overview["counts"]["vacancies"] == 0

    engine.dispose()


def test_preview_is_read_only_confirm_revalidates_exact_plan_and_undo_logs(tmp_path):
    engine = _engine(tmp_path / "workflow.db")
    with Session(engine) as db:
        node = _formation(db, capacity=2)
        _person(db, "candidate", branch="해병대")
        db.commit()
        node_id = node.id
        before = {
            "candidate_squad": db.get(Person, "candidate").squad_id,
            "assignments": list(db.scalars(select(Assignment.person_id))),
            "audits": list(db.scalars(select(AuditLog.id))),
        }
        preview = formation_overview(db, node_id)
        assert preview["assignments"][0]["military_number"] == "candidate"
        assert db.get(Person, "candidate").squad_id == before["candidate_squad"]
        assert list(db.scalars(select(Assignment.person_id))) == before["assignments"]
        assert list(db.scalars(select(AuditLog.id))) == before["audits"]

        with Session(engine) as changed:
            changed.get(Person, "candidate").name = "changed after preview"
            changed.commit()
        try:
            confirm_formation_preview(db, node_id, preview["snapshot_id"], None, "scheduler")
            raise AssertionError("a stale preview must not be applied")
        except FormationPreviewChanged as error:
            assert "다시 미리보기" in str(error)
        assert db.get(Person, "candidate").squad_id is None
        assert not list(db.scalars(select(Assignment)))

        current = formation_overview(db, node_id)
        result = confirm_formation_preview(db, node_id, current["snapshot_id"], None, "scheduler")
        assert result["assigned"] == current["assignments"]
        assert result["new_assignments"] == 1
        assert result["vacancies"] == 0
        assert db.get(Person, "candidate").squad_id == node.squad_id
        assert db.get(Person, "candidate").mobilization_status == "동원지정"
        assert not list(db.scalars(select(AnnualStatus)))
        logs = list(db.scalars(select(AuditLog).where(
            AuditLog.trace_id == result["trace_id"], AuditLog.action == "assign",
        )))
        assert len(logs) == result["total_assigned"] == 1
        assert logs[0].actor_label == "scheduler"
        assert db.scalar(select(AuditLog.id).where(
            AuditLog.action == "organization.formation_confirm",
            AuditLog.trace_id == result["trace_id"],
        )) is not None

        undone = undo_formation_auto_fill(db, node_id, result["trace_id"], None, "scheduler")
        assert undone["undone_count"] == 1
        assert db.get(Person, "candidate").squad_id is None
        assert db.get(Person, "candidate").mobilization_status == "동원지정"
        assert db.scalar(select(AuditLog.id).where(
            AuditLog.action == "organization.auto_fill_undo",
            AuditLog.trace_id == result["trace_id"],
        )) is not None

    engine.dispose()


def test_undo_skips_released_reassigned_and_ineligible_people(tmp_path):
    engine = _engine(tmp_path / "undo.db")
    with Session(engine) as db:
        node = _formation(db, capacity=5)
        for number in ("released", "reassigned", "ineligible", "unchanged"):
            _person(db, number)
        other_squad = Squad(name="2분대")
        db.add(other_squad)
        db.commit()
        node_id = node.id

        preview = formation_overview(db, node_id)
        result = confirm_formation_preview(db, node_id, preview["snapshot_id"], None, "scheduler")
        trace_id = result["trace_id"]
        with Session(engine) as changed:
            released = changed.get(Person, "released")
            changed.execute(delete(Assignment).where(Assignment.person_id == "released"))
            released.squad_id = None
            reassigned = changed.get(Person, "reassigned")
            reassigned.squad_id = other_squad.id
            changed.execute(delete(Assignment).where(Assignment.person_id == "reassigned"))
            changed.add(Assignment(
                person_id="reassigned", squad_id=other_squad.id,
                assigned_date=date.today(), status="assigned",
            ))
            changed.get(Person, "ineligible").status = "inactive"
            changed.commit()

        undone = undo_formation_auto_fill(db, node_id, trace_id, None, "scheduler")
        assert undone["undone_count"] == 1
        assert undone["skipped_count"] == 3
        assert {item["military_number"] for item in undone["skipped"]} == {
            "released", "reassigned", "ineligible",
        }
        assert db.get(Person, "released").squad_id is None
        assert db.get(Person, "reassigned").squad_id == other_squad.id
        assert db.get(Person, "ineligible").squad_id == node.squad_id
        assert db.get(Person, "unchanged").squad_id is None
    engine.dispose()


def test_simultaneous_preview_confirms_serialize_and_only_one_applies(tmp_path):
    engine = _engine(tmp_path / "concurrent.db")
    with Session(engine) as db:
        node = _formation(db, capacity=2)
        _person(db, "candidate")
        db.commit()
        node_id = node.id
        snapshot_id = formation_overview(db, node_id)["snapshot_id"]

    sessions = sessionmaker(bind=engine)
    barrier = threading.Barrier(2)

    def confirm():
        with sessions() as db:
            barrier.wait()
            try:
                confirm_formation_preview(db, node_id, snapshot_id, None, "scheduler")
                return "committed"
            except FormationPreviewChanged:
                return "stale"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: confirm(), range(2)))
    assert sorted(outcomes) == ["committed", "stale"]
    with Session(engine) as db:
        assert db.get(Person, "candidate").squad_id is not None
        assert len(list(db.scalars(select(Assignment).where(Assignment.person_id == "candidate")))) == 1
        assert len(list(db.scalars(select(AuditLog).where(
            AuditLog.action == "assign", AuditLog.entity_key == "candidate",
        )))) == 1
    engine.dispose()


def test_scheduler_permissions_cover_preview_confirm_manual_and_undo(tmp_path):
    engine = _engine(tmp_path / "permissions.db")
    with Session(engine) as db:
        node = _formation(db, capacity=3)
        _person(db, "candidate")
        scheduler = User(username="scheduler", password_hash="test", role="scheduler")
        viewer = User(username="viewer", password_hash="test", role="viewer")
        db.add_all([scheduler, viewer])
        db.flush()
        scheduler_token, _ = issue_session(db, scheduler)
        viewer_token, _ = issue_session(db, viewer)
        db.commit()
        node_id = node.id

    app = FastAPI()
    app.include_router(organization_api.router)
    app.include_router(squads_api.router)

    def override_db():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app)
    preview = client.post(f"/organization/{node_id}/auto-fill/preview").json()
    payload = {"snapshot_id": preview["snapshot_id"]}
    assert client.post(f"/organization/{node_id}/auto-fill/confirm", json=payload).status_code == 401
    viewer_headers = {"Authorization": f"Bearer {viewer_token}"}
    scheduler_headers = {"Authorization": f"Bearer {scheduler_token}"}
    assert client.post(
        f"/organization/{node_id}/auto-fill/confirm", json=payload, headers=viewer_headers,
    ).status_code == 403
    swap = {**payload, "placements": [{"military_number": "candidate", "squad_id": node.squad_id}],
            "releases": ["candidate"]}
    assert client.post(
        f"/organization/{node_id}/auto-fill/confirm", json=swap, headers=viewer_headers,
    ).status_code == 403
    rejected = client.post(
        f"/organization/{node_id}/auto-fill/confirm", json=swap, headers=scheduler_headers,
    )
    assert rejected.status_code == 400
    assert rejected.json()["detail"] == "candidate: 편성되지 않은 인원은 교체할 수 없습니다."
    assert client.post(
        "/squads/assignments/confirm",
        json={"assignments": [{"person_id": "candidate", "squad_id": node.squad_id}]},
        headers=viewer_headers,
    ).status_code == 403
    assert client.post(
        f"/organization/{node_id}/auto-fill/undo",
        json={"trace_id": "a" * 32}, headers=viewer_headers,
    ).status_code == 403
    committed = client.post(
        f"/organization/{node_id}/auto-fill/confirm", json=payload, headers=scheduler_headers,
    )
    assert committed.status_code == 200, committed.text
    assert client.post(
        f"/organization/{node_id}/auto-fill/confirm", json=payload, headers=scheduler_headers,
    ).status_code == 409
    assert client.post(
        f"/organization/{node_id}/auto-fill/undo",
        json={"trace_id": committed.json()["trace_id"]}, headers=scheduler_headers,
    ).status_code == 200
    manual = client.post(
        "/squads/assignments/confirm",
        json={"assignments": [{"person_id": "candidate", "squad_id": node.squad_id}]},
        headers=scheduler_headers,
    )
    assert manual.status_code == 200, manual.text
    engine.dispose()


def test_scheduler_can_fill_and_release_from_organization_ui(tmp_path):
    engine = _engine(tmp_path / "organization-ui.db")
    with Session(engine) as db:
        node = _formation(db, capacity=2)
        _person(db, "candidate")
        scheduler = User(username="scheduler-ui", password_hash="test", role="scheduler")
        db.add(scheduler)
        db.flush()
        token, _ = issue_session(db, scheduler)
        db.commit()
        node_id = node.id

    app = FastAPI()
    app.include_router(organization_api.router)

    def override_db():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as client:
        assert client.post(f"/organization/{node_id}/auto-fill").status_code == 410
        headers = {"Authorization": f"Bearer {token}"}
        preview = client.post(f"/organization/{node_id}/auto-fill/preview", headers=headers)
        assert preview.status_code == 200, preview.text
        confirm_url = f"/organization/{node_id}/auto-fill/confirm"
        payload = {"snapshot_id": preview.json()["snapshot_id"]}
        assert client.post(confirm_url, json=payload).status_code == 401
        filled = client.post(confirm_url, json=payload, headers=headers)
        assert filled.status_code == 200, filled.text
        assert filled.json()["total_assigned"] == 1
        released = client.post(
            f"/organization/{node_id}/release-members",
            json={"person_ids": ["candidate"]}, headers=headers,
        )
        assert released.status_code == 200, released.text
        assert released.json()["released_count"] == 1
    with Session(engine) as db:
        assert db.get(Person, "candidate").squad_id is None
        assert db.get(Person, "candidate").mobilization_status == "동원지정"
    engine.dispose()
