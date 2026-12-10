"""Operational badges shared by the roster and main dashboard."""

from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session
from sqlalchemy import select

from user.app.models.person import Person
from user.app.models.transfer_intake import TransferIntake
from user.app.schemas.person import OperationalStatus
from user.app.services.training import (
    DESIGNATED, NON_DESIGNATED, PARTIAL_HOLD, STUDENT, TrainingInputs,
    load_training_inputs,
)
from user.app.services.training_summary import prosecution_reasons
from user.app.services.training_recalculation import _hold_is_eligible, _today_korea


def operational_status_labels(statuses: list[OperationalStatus]) -> list[str]:
    labels = {"편성 가능": "편성 대상", "고발대상자": "고발 검토 대상"}
    return [labels.get(status, status) for status in statuses]


def _mobilization_kind(value: str | None) -> str | None:
    for aliases, label in ((DESIGNATED, "동원지정"), (NON_DESIGNATED, "동원미지정"),
                           (STUDENT, "학생예비군"), (PARTIAL_HOLD, "일부보류")):
        if value in aliases:
            return label
    return value


def _current_mobilization(person: Person, source: TrainingInputs) -> str | None:
    annual = source.annual.get(person.service_year)
    if annual is not None:
        return annual.mobilization_status
    if person.service_year in source.formation_history:
        return source.formation_history[person.service_year]
    return person.mobilization_status


def _mobilization_classifications(person: Person, source: TrainingInputs) -> set[str | None]:
    return {person.mobilization_status, _current_mobilization(person, source)}


def _has_mobilization_conflict(person: Person, source: TrainingInputs) -> bool:
    annual = source.annual.get(person.service_year)
    stored = person.mobilization_status
    current = annual.mobilization_status if annual else None
    return bool(
        stored and stored.strip() and current and current.strip()
        and _mobilization_kind(stored) != _mobilization_kind(current)
    )


def current_review_statuses(person: Person, source: TrainingInputs, today: date) -> list[OperationalStatus]:
    labels: list[OperationalStatus] = []
    if (_mobilization_classifications(person, source) & PARTIAL_HOLD
            or person.status in {"hold", "on_hold", "보류"}):
        labels.append("보류")
    if person.status in {"delay", "delayed", "postponed", "연기"}:
        labels.append("연기")
    for row in source.approved:
        if row.training_year is not None and row.training_year != today.year:
            continue
        if row.start_date is not None and row.start_date > today:
            continue
        if row.end_date is not None and row.end_date < today:
            continue
        kind = (row.type or "").lower()
        is_hold = kind in {"hold", "보류", "법규보류", "방침보류"}
        label = "보류" if is_hold and _hold_is_eligible(row) else (
            "연기" if is_hold or kind in {"delay", "연기"} else None
        )
        if label and label not in labels:
            labels.append(label)
    return labels


@dataclass(frozen=True)
class PersonStatus:
    labels: tuple[OperationalStatus, ...]
    assignment_blocker: str | None


def resolve_person_status(person: Person, source: TrainingInputs, today: date) -> PersonStatus:
    """Resolve all eligibility reasons once; prosecution review is deliberately separate."""
    labels = current_review_statuses(person, source, today)
    registration_labels: dict[str, OperationalStatus] = {
        "inactive": "비활성", "on_leave": "휴가 중", "overseas": "국외 체류",
    }
    if person.status in registration_labels:
        labels.append(registration_labels[person.status])
    elif person.status not in {"active", "hold", "on_hold", "보류", "delay", "delayed", "postponed", "연기"}:
        labels.append("등록 상태 확인 필요")
    if person.service_year is None:
        labels.append("연차 미등록")
    elif person.service_year == 0:
        labels.append("0년차")
    elif person.service_year < 0:
        labels.append("연차 확인 필요")
    if not person.position or not person.position.strip():
        labels.append("직책 미등록")
    if _mobilization_classifications(person, source) & STUDENT:
        labels.append("학생예비군")
    if _has_mobilization_conflict(person, source):
        labels.append("동원 상태 확인 필요")
    from user.app.services.formation_rules import squad_category_for

    annual = source.annual.get(person.service_year) if person.service_year is not None else None
    problem = squad_category_for(
        person.rank, person.service_year, person.mobilization_status,
        annual.mobilization_status if annual is not None else None,
    ).problem
    if problem:
        labels.append(problem)
    return PersonStatus(tuple(labels), " · ".join(labels) if labels else None)


def assignment_blockers(
    db: Session, people: list[Person], *, inputs: dict[str, TrainingInputs] | None = None,
    today: date | None = None,
) -> dict[str, str]:
    today = today or _today_korea()
    inputs = inputs if inputs is not None else load_training_inputs(db, people)
    blocked: dict[str, str] = {}
    for person in people:
        source = inputs[person.military_number]
        state = resolve_person_status(person, source, today)
        if state.assignment_blocker is not None:
            blocked[person.military_number] = state.assignment_blocker
    return blocked


EXCLUSION_REASON_PRIORITY = (
    "9년차 이상", "보류", "연기", "비활성", "0년차", "연차 미등록", "연차 확인 필요", "학생예비군",
    "동원 상태 확인 필요", "동원 구분 미등록", "동원 구분 확인 필요", "직책 미등록",
)


def assignment_exclusion_reason(blocker: str | None) -> str | None:
    """Pick the primary reason shown in badges, the 편성 제외 tab and result counts."""
    if blocker is None:
        return None
    labels = set(blocker.split(" · "))
    for reason in EXCLUSION_REASON_PRIORITY:
        if reason in labels:
            return reason
    return "편성 확인 필요"


def prosecution_review_people(
    db: Session, people: list[Person], *, inputs: dict[str, TrainingInputs] | None = None,
) -> set[str]:
    return set(prosecution_reasons(db, people, inputs=inputs))


def transfer_review_warning(db: Session, transfer: TransferIntake) -> bool:
    """Preview the same review predicate without registering the pending transfer."""
    from user.app.models.education import Education
    from user.app.schemas.transfer_intake import TransferPersonDetails, TransferTrainingRecord

    person = Person(**TransferPersonDetails.model_validate(transfer.person_details).model_dump())
    source = load_training_inputs(db, [person])[person.military_number]
    source.records = []
    source.records_by_year = {}
    for record_id, data in enumerate(transfer.training_records, start=1):
        record = TransferTrainingRecord.model_validate(data)
        # The shared rules compare record IDs; preserve import order without inserting rows.
        education = Education(
            id=record_id,
            person_id=person.military_number, education_year=record.service_year,
            training_year=record.training_year, training_type=record.training_type,
            training_round=record.training_round, training_hours=record.training_hours,
            attendance_status=record.attendance_status, confirmed_by=record.confirmed_by,
            source_kind="transfer",
        )
        source.records.append(education)
        source.records_by_year.setdefault(record.service_year, []).append(education)
    return person.military_number in prosecution_review_people(
        db, [person], inputs={person.military_number: source},
    )


def operational_statuses(
    db: Session, people: list[Person], *, inputs: dict[str, TrainingInputs] | None = None,
    today: date | None = None,
) -> dict[str, list[OperationalStatus]]:
    today = today or _today_korea()
    inputs = inputs if inputs is not None else load_training_inputs(db, people)
    review_people = prosecution_review_people(db, people, inputs=inputs)
    from user.app.models.squad import Squad
    from user.app.services.formation_rules import FormationGroup, formation_group, person_categories
    squad_ids = {person.squad_id for person in people if person.squad_id is not None}
    groups: dict[int, set[FormationGroup]] = {}
    squad_categories: dict[int, str | None] = {}
    if squad_ids:
        members = list(db.scalars(select(Person).where(Person.squad_id.in_(squad_ids))))
        member_categories = person_categories(db, members)
        for member in members:
            groups.setdefault(member.squad_id, set()).add(
                formation_group(member, member_categories[member.military_number]))
        squad_categories = dict(db.execute(select(Squad.id, Squad.category).where(Squad.id.in_(squad_ids))).all())
    categories = person_categories(db, [person for person in people if person.squad_id is not None])
    result: dict[str, list[OperationalStatus]] = {}
    for person in people:
        source = inputs[person.military_number]
        state = resolve_person_status(person, source, today)
        labels = list(state.labels)
        mobilization = _current_mobilization(person, source)
        if mobilization in NON_DESIGNATED:
            labels.append("동원미지정")
        if person.military_number in review_people:
            labels.append("고발대상자")
        if person.squad_id is not None:
            invalid_group = len(groups.get(person.squad_id, set())) > 1
            category_mismatch = categories.get(person.military_number) != squad_categories.get(person.squad_id)
            labels.append("편성 확인 필요" if state.assignment_blocker or invalid_group or category_mismatch
                          else "편성 완료")
        elif state.assignment_blocker is None:
            labels.append("편성 가능")
        result[person.military_number] = labels
    return result
