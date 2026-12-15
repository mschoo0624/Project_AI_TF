"""전투편성 1·2·3순위·기타 기준: golden equivalence, per-동대 rules and every consumer agreeing."""
import itertools
import json
import sqlite3

import pytest
from sqlalchemy import create_engine, func, inspect, select

from backend.tests.support.database import make_session
from backend.tests.support.formation import ROOT, add_squads
from backend.tests.support.training_api import authenticated_client
from user.app.database import backup_before_ranking_rules_migration, init_db
from user.app.main import app
from user.app.models.annual_status import AnnualStatus
from user.app.models.audit_log import AuditLog
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.training_recalculation import TrainingCarryover
from user.app.models.transfer_intake import TransferIntake
from user.app.models.user import User
from user.app.services.assignment import (
    classify_person_specialty, grouped_candidates, is_priority_medic_origin, personnel_category,
    specialty_priority, squad_candidate_people, transfer_assignment_recommendations,
)
from user.app.services.auth import hash_password
from user.app.services.formation_rules import (
    LICENSE_ORDER, PRIORITY_CRITERIA, RIFLEMAN_POSITION, rank_candidate, rank_people,
)
from user.app.services.organization import (
    FormationPreviewChanged, RankingRulesChanged, confirm_formation_preview, formation_overview,
    reset_ranking_rules, save_ranking_rules, try_ranking_rules, validate_formation_plan,
)
from user.app.services.ranking_rules import (
    DEFAULT_RULES, default_rules, describe, rule_warnings, rules_by_unit, rules_for_root,
    validate_rules,
)


# --- golden: the default rule set reproduces the previous fixed ranking exactly ---------------

def _old_key(person: Person, cadre_order: tuple[str, ...]) -> tuple:
    """The pre-rules rank_candidate key, copied from the previous implementation."""
    cadre = personnel_category(person.rank) in {"부사관", "장교"}
    stripped = (person.position or "").strip()
    if stripped == "보병" and (cadre or person.rank == "병장"):
        criterion = "보병"
    elif stripped == "운전병":
        criterion = "운전병"
    else:
        criterion = "기타"
    order = cadre_order if cadre else PRIORITY_CRITERIA
    priority = order.index(criterion) + 1
    position = person.position or ""
    tier = classify_person_specialty(person, position)
    year = person.service_year if person.service_year is not None else 0
    license_class = (person.driver_license_class or "").strip()
    if criterion == "보병":
        within: tuple = (-year,)
    elif criterion == "운전병":
        within = (LICENSE_ORDER.get(license_class, len(LICENSE_ORDER)),)
    else:
        medic_first = 0 if position == "의무병" and is_priority_medic_origin(person) else 1
        within = (1 if position == RIFLEMAN_POSITION else 0, medic_first, specialty_priority(tier))
    within = (*within, 0, 0, 0)[:3]
    return (priority, *within, -year, person.military_number)


def _golden_people() -> list[Person]:
    ranks = ("병장", "상병", "하사", "중사", "소위", "대위")
    positions = ("보병", "운전병", "소총수", "의무병", "행정병")
    specialties = ("411101", "3111101", "1111", None)
    extras = (None, "공중보건의", "대형", "중형", "소형", "기타면허")
    people = []
    for index, (rank, position, year, specialty, extra) in enumerate(
        itertools.product(ranks, positions, range(1, 9), specialties, extras)
    ):
        people.append(Person(
            military_number=f"g-{index:05d}", rank=rank, position=position, service_year=year,
            specialty=specialty,
            origin_type=extra if extra == "공중보건의" else None,
            driver_license_class=extra if extra not in {None, "공중보건의"} else None,
        ))
    return people


@pytest.mark.parametrize("cadre_order", list(itertools.permutations(PRIORITY_CRITERIA)))
def test_default_rules_reproduce_the_previous_ranking_for_the_whole_pool(cadre_order):
    """Every placement list ranks one compatible group, so compare per 인원 구분.

    (Across 병 and 간부 the old key compared unrelated fields — a license rank against a
    소총수 flag — whenever a legacy order put 기타 and 운전병 on the same 순위 number.)
    """
    people = _golden_people()
    rules = default_rules(cadre_order)
    for category in ("병사", "부사관", "장교"):
        group = [person for person in people if personnel_category(person.rank) == category]
        expected = sorted(group, key=lambda person: _old_key(person, cadre_order))
        ranked = rank_people(group, rules)
        assert [item.person.military_number for item in ranked] == [p.military_number for p in expected]
        assert [item.priority for item in ranked] == [_old_key(p, cadre_order)[0] for p in expected]
    if cadre_order == PRIORITY_CRITERIA:
        expected = sorted(people, key=lambda person: _old_key(person, cadre_order))
        assert [item.person.military_number for item in rank_people(people)] == \
            [p.military_number for p in expected]


def test_medic_priority_keeps_its_narrow_origin_condition():
    def medic(number, origin):
        return Person(military_number=number, rank="병장", position="의무병", specialty="411101",
                      service_year=2, origin_type=origin)

    people = [medic("a-other", "의사"), medic("b-none", None), medic("z-doctor", "공중보건의출신")]
    assert [item.person.military_number for item in rank_people(people)][0] == "z-doctor"
    fit_item = {"tiers": [[{"kind": "position", "value": "의무병", "sub_order": "fit"}], [], [], []]}
    payload = {**_default_payload(), "병사": fit_item}
    custom = validate_rules(payload, DEFAULT_RULES)
    order = [item.person.military_number for item in rank_people(people, custom)]
    assert order == ["z-doctor", "a-other", "b-none"]
    # The medic bonus only applies inside a fit item, never to a year- or license-ordered item.
    year_item = {"tiers": [[{"kind": "position", "value": "의무병", "sub_order": "year_desc"}], [], [], []]}
    by_year = validate_rules({**_default_payload(), "병사": year_item}, DEFAULT_RULES)
    assert [item.person.military_number for item in rank_people(people, by_year)] == [
        "a-other", "b-none", "z-doctor"]


# --- rule model -------------------------------------------------------------------------------

def _item(value, sub_order="fit", kind="position"):
    return {"kind": kind, "value": value, "sub_order": sub_order}


def _default_payload() -> dict[str, dict[str, object]]:
    view = describe(DEFAULT_RULES)["groups"]
    return {group: {"tiers": [[{key: item[key] for key in ("kind", "value", "sub_order")} for item in tier]
                              for tier in tab["tiers"]]}
            for group, tab in view.items()}


CUSTOM = {
    **_default_payload(),
    "병사": {"tiers": [[_item("행정병")], [_item("보병", "year_desc")], [_item("운전병", "license_desc")], []]},
}


def test_specialty_item_beats_position_and_is_named_in_the_reason():
    payload = {**_default_payload(), "병사": {"tiers": [
        [_item("행정병")], [], [_item("311102", kind="specialty")], [],
    ]}}
    rules = validate_rules(payload, DEFAULT_RULES)
    by_specialty = rank_candidate(Person(military_number="s", rank="병장", position="행정병",
                                         specialty="311102", service_year=2), rules)
    by_position = rank_candidate(Person(military_number="p", rank="병장", position="행정병",
                                        specialty="3111101", service_year=2), rules)
    assert (by_specialty.priority, by_position.priority) == (3, 1)
    assert by_specialty.reason.startswith("3순위 · 311102 행정병 · ")
    assert by_position.reason.startswith("1순위 · 행정병 · ")
    assert rule_warnings(rules) and "주특기 항목이 우선" in rule_warnings(rules)[0]["message"]
    # Unlisted people of a customized tab fall into 기타; the default keeps them in 3순위.
    rifle = Person(military_number="r", rank="병장", position="소총수", specialty="1111", service_year=2)
    assert rank_candidate(rifle, rules).label == "기타"
    assert rank_candidate(rifle).label == "3순위"


def test_infantry_item_counts_only_sergeants_for_soldiers():
    sergeant = Person(military_number="s", rank="병장", position="보병", service_year=4)
    corporal = Person(military_number="c", rank="상병", position="보병", service_year=4)
    assert rank_candidate(sergeant).reason == "1순위 · 보병 (병장만) · 4년차"
    assert rank_candidate(corporal).priority == 3


def test_invalid_rule_sets_are_rejected():
    duplicate = {**_default_payload(), "병사": {"tiers": [[_item("행정병")], [_item("행정병")], [], []]}}
    with pytest.raises(ValueError, match="한 구간에만"):
        validate_rules(duplicate)
    with pytest.raises(ValueError, match="직책 목록"):
        validate_rules({**_default_payload(), "병사": {"tiers": [[_item("없는직책")], [], [], []]}})
    with pytest.raises(ValueError, match="세부 순서"):
        validate_rules({**_default_payload(), "병사": {"tiers": [[_item("행정병", "random")], [], [], []]}})
    with pytest.raises(ValueError, match="4개 구간"):
        validate_rules({**_default_payload(), "병사": {"tiers": [[], []]}})


# --- per-동대 rules in the preview, the pool and every consumer -------------------------------

def _person(db, number, position, specialty=None, license_class=None, unit=ROOT) -> Person:
    person = Person(
        military_number=number, name=number, branch="육군", rank="병장", position=position,
        specialty=specialty, service_year=2, status="active", mobilization_status="동원지정",
        unit=unit, driver_license_class=license_class,
    )
    db.add(person)
    db.flush()
    return person


def _setup():
    db = make_session()
    squads = add_squads(db, {"1분대": "동원지정"}, capacity=1)
    root = db.scalars(select(OrganizationNode).where(OrganizationNode.kind == "root")).one()
    _person(db, "p-clerk", "행정병", "3111101")
    _person(db, "p-driver", "운전병", "241102", "대형")
    _person(db, "p-inf", "보병")
    db.add(AnnualStatus(person_id="p-clerk", service_year=2, mobilization_status="동원지정"))
    db.add(TrainingCarryover(person_id="p-driver", origin_year=1, training_type="동원훈련Ⅱ형",
                             origin_round=1, original_hours=12, remaining_hours=8, status="open"))
    db.commit()
    return db, root, squads["1분대"]


def _protected_rows(db) -> list:
    db.expire_all()
    rows = []
    for model in (AnnualStatus, TrainingCarryover):
        columns = [column.key for column in inspect(model).mapper.column_attrs]
        rows.append(sorted(tuple(getattr(row, name) for name in columns) for row in db.scalars(select(model))))
    return rows


def _proposed(overview) -> list[str]:
    return [person["military_number"] for squad in overview["squads"] for person in squad["proposed"]]


def _available(overview) -> dict[str, list[str]]:
    return {bucket["label"]: [person["military_number"] for person in bucket["people"]]
            for bucket in overview["available"]}


def _pool(db, root, squad) -> list[str]:
    result = validate_formation_plan(db, root.id, [], focus_squad=squad.id)["squad_pool"]
    return [row["military_number"] for row in result["assignable"]]


def _candidates(db, squad) -> list[str]:
    group = squad_candidate_people(db, squad.id)["groups"][0]
    return [person["military_number"] for item in group["priorities"] for person in item["candidates"]]


def test_saving_rules_reorders_the_preview_pool_and_candidates_only_for_that_root():
    db, root, squad = _setup()
    protected = _protected_rows(db)
    before = formation_overview(db, root.id)
    assert _proposed(before) == ["p-inf"]
    assert _available(before) == {"1순위": [], "2순위": ["p-driver"], "3순위": ["p-clerk"], "기타": []}
    assert _pool(db, root, squad) == ["p-inf", "p-driver", "p-clerk"]
    assert _candidates(db, squad) == ["p-inf", "p-driver", "p-clerk"]

    audits = db.scalar(select(func.count(AuditLog.id)))
    trial = try_ranking_rules(db, root.id, CUSTOM)
    assert (trial["changed_count"], trial["tier_changed_count"], trial["pool_count"]) == (3, 3, 3)
    assert trial["rules"]["source"] == "trial"
    db.expire_all()
    assert root.ranking_rules is None and db.scalar(select(func.count(AuditLog.id))) == audits

    saved = save_ranking_rules(db, root.id, CUSTOM, 0, None, "tester")
    assert saved["changed_count"] == 3 and saved["rules"]["version"] == 1
    after = formation_overview(db, root.id)
    assert after["ranking_rules"]["version"] == 1
    assert after["snapshot_id"] != before["snapshot_id"]
    assert _proposed(after) == ["p-clerk"]
    assert _available(after) == {"1순위": [], "2순위": ["p-inf"], "3순위": ["p-driver"], "기타": []}
    assert _pool(db, root, squad) == ["p-clerk", "p-inf", "p-driver"]
    assert _candidates(db, squad) == ["p-clerk", "p-inf", "p-driver"]
    proposed_row = after["squads"][0]["proposed"][0]
    assert any(str(value).startswith("1순위 · 행정병") for value in proposed_row.values())

    # Mixed-unit consumers resolve each person's own 동대 rules; other 동대 keep the default.
    other = _person(db, "a-clerk", "행정병", "3111101", unit="다른동대")
    resolver = rules_by_unit(db)
    assert resolver(db.get(Person, "p-clerk")).fingerprint == rules_for_root(root).fingerprint
    assert resolver(other).fingerprint == DEFAULT_RULES.fingerprint
    people = [other, db.get(Person, "p-clerk")]
    by_default = grouped_candidates(people, "행정병", None)["육군"]["병사"]
    by_unit = grouped_candidates(people, "행정병", None, resolver)["육군"]["병사"]
    assert [row.person.military_number for row in by_default] == ["a-clerk", "p-clerk"]
    assert [row.person.military_number for row in by_unit] == ["p-clerk", "a-clerk"]

    audit = db.scalars(select(AuditLog).where(AuditLog.action == "organization.ranking_rules")).one()
    before_data, after_data = json.loads(audit.before_data), json.loads(audit.after_data)
    assert (before_data["version"], after_data["version"]) == (0, 1)
    assert after_data["rules"]["병사"]["tiers"][0][0]["value"] == "행정병"
    assert after_data["changed_count"] == 3
    assert _protected_rows(db) == protected


def test_transfer_suggestion_uses_the_receiving_root_rules():
    db, root, _ = _setup()
    save_ranking_rules(db, root.id, CUSTOM, 0, None, "tester")
    intake = TransferIntake(military_number="t-1", status="pending", training_records=[], person_details={
        "military_number": "t-1", "name": "전입", "branch": "육군", "rank": "병장", "position": "행정병",
        "specialty": "3111101", "service_year": 2, "mobilization_status": "동원지정",
    })
    db.add(intake)
    db.commit()
    result = transfer_assignment_recommendations(db, intake, root.id)
    assert result["ranking"]["priority_label"] == "1순위"
    assert result["ranking_rules"]["version"] == 1


def test_stale_preview_and_stale_editor_are_rejected():
    db, root, _ = _setup()
    preview = formation_overview(db, root.id)
    save_ranking_rules(db, root.id, CUSTOM, 0, None, "tester")
    with pytest.raises(FormationPreviewChanged, match="순위 기준"):
        confirm_formation_preview(db, root.id, preview["snapshot_id"], 1, "tester",
                                  ranking_rules_version=preview["ranking_rules"]["version"])
    with pytest.raises(FormationPreviewChanged):
        confirm_formation_preview(db, root.id, preview["snapshot_id"], 1, "tester")
    with pytest.raises(RankingRulesChanged):
        save_ranking_rules(db, root.id, _default_payload(), 0, None, "tester")
    reset = reset_ranking_rules(db, root.id, 1, None, "tester")
    assert (reset["rules"]["version"], reset["rules"]["source"]) == (2, "default")
    assert _proposed(formation_overview(db, root.id)) == ["p-inf"]


def test_ranking_rule_api_permissions_versions_and_errors():
    db, root, _ = _setup()
    user = User(username="scheduler-rules", password_hash=hash_password("long-enough-password"), role="scheduler")
    client, headers = authenticated_client(db, user)
    try:
        view = client.get(f"/organization/{root.id}/ranking-rules", headers=headers).json()
        assert view["version"] == 0 and view["source"] == "default"
        assert {"보병", "운전병", "행정병", "소총수"} <= {item["value"] for item in view["catalog"]["positions"]}
        assert len(view["catalog"]["specialties"]) > 50
        assert client.put(f"/organization/{root.id}/ranking-rules",
                          json={"rules": CUSTOM, "expected_version": 0}).status_code == 401
        bad = {**CUSTOM, "병사": {"tiers": [[_item("없는직책")], [], [], []]}}
        assert client.post(f"/organization/{root.id}/ranking-rules/try", json={"rules": bad},
                           headers=headers).status_code == 400
        preview = client.post(f"/organization/{root.id}/auto-fill/preview", headers=headers).json()
        saved = client.put(f"/organization/{root.id}/ranking-rules",
                           json={"rules": CUSTOM, "expected_version": 0}, headers=headers)
        assert saved.status_code == 200 and saved.json()["changed_count"] == 3
        assert client.put(f"/organization/{root.id}/ranking-rules",
                          json={"rules": CUSTOM, "expected_version": 0}, headers=headers).status_code == 409
        stale = client.post(f"/organization/{root.id}/auto-fill/confirm", headers=headers, json={
            "snapshot_id": preview["snapshot_id"], "ranking_rules_version": preview["ranking_rules"]["version"],
        })
        assert stale.status_code == 409 and "순위 기준" in stale.json()["detail"]
        fresh = client.post(f"/organization/{root.id}/auto-fill/preview", headers=headers).json()
        confirmed = client.post(f"/organization/{root.id}/auto-fill/confirm", headers=headers, json={
            "snapshot_id": fresh["snapshot_id"], "ranking_rules_version": fresh["ranking_rules"]["version"],
        })
        assert confirmed.status_code == 200
        assert [row["military_number"] for row in confirmed.json()["assigned"]] == ["p-clerk"]
        assert client.post(f"/organization/{root.id}/ranking-rules/reset", json={"expected_version": 1},
                           headers=headers).status_code == 200
    finally:
        app.dependency_overrides.clear()


# --- migration backup -------------------------------------------------------------------------

def _legacy_db(path):
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE organization_node (id INTEGER PRIMARY KEY, name VARCHAR(100), "
                           "kind VARCHAR(16), parent_id INTEGER, squad_id INTEGER, sort_order INTEGER, "
                           "planned_strength INTEGER, cadre_priority VARCHAR(64))")
        connection.execute("INSERT INTO organization_node (id, name, kind) VALUES (1, '시험동대', 'root')")


def test_migration_backs_up_only_when_adding_the_column(tmp_path):
    database = tmp_path / "legacy.db"
    _legacy_db(database)
    engine = create_engine(f"sqlite:///{database}")
    try:
        backup = backup_before_ranking_rules_migration(engine)
        assert backup is not None and backup.exists() and ".bak-" in backup.name
        with sqlite3.connect(backup) as copy:
            assert copy.execute("SELECT name FROM organization_node").fetchall() == [("시험동대",)]
        init_db(repair_legacy_data=False, bind=engine)
        assert "ranking_rules" in {column["name"] for column in inspect(engine).get_columns("organization_node")}
        backups = sorted(tmp_path.glob("legacy.db.bak-*"))
        assert backup_before_ranking_rules_migration(engine) is None
        assert sorted(tmp_path.glob("legacy.db.bak-*")) == backups
    finally:
        engine.dispose()


def test_failed_backup_stops_startup(tmp_path, monkeypatch):
    database = tmp_path / "legacy.db"
    _legacy_db(database)
    engine = create_engine(f"sqlite:///{database}")

    class Broken:
        def __init__(self, *_args, **_kwargs):
            raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(sqlite3, "connect", Broken)
    try:
        with pytest.raises(RuntimeError, match="백업에 실패"):
            init_db(repair_legacy_data=False, bind=engine)
    finally:
        monkeypatch.undo()
        engine.dispose()
    with sqlite3.connect(database) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(organization_node)")}
    assert "ranking_rules" not in columns
