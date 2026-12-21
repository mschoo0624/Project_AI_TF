"""Planning replays the training service without attaching computed rows to the DB."""

from __future__ import annotations

import csv
import io
from dataclasses import replace
from datetime import date, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.models.person import Person
from user.app.models.training_recalculation import TrainingCarryover
from user.app.schemas.training_planning import (
    CarryoverDifference,
    PlanningDiscrepancy,
    PlanningFlags,
    PlanningHours,
    PlanningPerson,
    TrainingPlanningResponse,
)
from user.app.services.training import (
    KOREA,
    ROUND_SCHEDULED,
    all_training_progress,
    effective_attendance_status,
    load_training_inputs,
    mobilization_status_for_year,
)
from user.app.services.training_recalculation import (
    _base_date,
    _current_service_year,
    _status_policy_map,
    calculate_training_state,
    calculated_training_inputs,
)
from user.app.services.training_results import csv_safe_cell

PlanningView = Literal["all", "targets", "carryover", "discrepancies"]


def planning_now() -> datetime:
    return datetime.now(KOREA)


def _person_at_year(person: Person, service_year: int) -> Person:
    return Person(**{
        column.key: service_year if column.key == "service_year" else getattr(person, column.key)
        for column in Person.__table__.columns
    })


def training_planning(
    db: Session, target_year: int | None = None, *, as_of: datetime | None = None,
    person_id: str | None = None,
    person_ids: set[str] | None = None,
) -> TrainingPlanningResponse:
    as_of = (as_of or planning_now()).astimezone(KOREA)
    today = as_of.date()
    target_year = target_year if target_year is not None else today.year + 1
    if not today.year < target_year <= date.max.year:
        raise ValueError("대상 연도는 현재 연도 이후의 유효한 연도여야 합니다.")
    target_date = date(target_year, 1, 1)
    query = select(Person).order_by(Person.name, Person.military_number)
    if person_id is not None:
        query = query.where(Person.military_number == person_id)
    if person_ids is not None:
        query = query.where(Person.military_number.in_(person_ids))
    people = list(db.scalars(query))
    sources = load_training_inputs(db, people)
    stored: dict[str, list[TrainingCarryover]] = {}
    for row in db.scalars(select(TrainingCarryover).where(TrainingCarryover.person_id.in_(sources))):
        stored.setdefault(row.person_id, []).append(row)
    policies = _status_policy_map(db) if people else {}
    rows: list[PlanningPerson] = []
    discrepancies: list[PlanningDiscrepancy] = []

    with db.no_autoflush:
        for person in people:
            current_year, date_review = _current_service_year(person, today)
            target_service_year = current_year + target_year - today.year
            current_person = _person_at_year(person, current_year)
            target_person = _person_at_year(person, target_service_year)
            source = sources[person.military_number]
            imported = [row for row in stored.get(person.military_number, []) if row.imported_hours > 0]
            current_state = calculate_training_state(
                db, current_person, today, inputs=replace(source), policies=policies, imported_rows=imported,
            )
            target_state = calculate_training_state(
                db, target_person, target_date, inputs=replace(source), policies=policies, imported_rows=imported,
            )
            current_progress = all_training_progress(
                db, current_person,
                inputs=replace(source, recalculated=calculated_training_inputs(current_state)),
            )[current_year]
            target_progress = all_training_progress(
                db, target_person,
                inputs=replace(source, recalculated=calculated_training_inputs(target_state)),
            )[target_service_year]
            required = int(current_progress["target_hours"])
            recognized = int(current_progress["recognized_hours"])
            carried = int(current_progress["carryover_hours"])
            remaining = max(required - recognized, 0)
            excess = max(recognized - required, 0)
            projected = sum(debt.remaining_hours for debt in target_state.debts.values())
            obligation = int(target_progress["target_hours"])

            old = {
                (row.origin_year, row.training_type, row.origin_round): row.remaining_hours
                for row in stored.get(person.military_number, []) if row.remaining_hours > 0
            }
            fresh = {
                key: debt.remaining_hours for key, debt in current_state.debts.items()
                if debt.remaining_hours > 0
            }
            differences = [
                CarryoverDifference(
                    origin_service_year=key[0], training_type=key[1], origin_round=key[2],
                    stored_hours=old.get(key, 0), projected_hours=fresh.get(key, 0),
                )
                for key in sorted(old.keys() | fresh.keys())
                if old.get(key, 0) != fresh.get(key, 0)
            ]
            if differences:
                discrepancies.append(PlanningDiscrepancy(
                    military_number=person.military_number, name=person.name,
                    differences=differences,
                ))
            pending = [
                record for record in source.records
                if record.training_year == today.year
                and effective_attendance_status(record, source) in ROUND_SCHEDULED | {"overdue"}
            ]
            unfinished = any(
                source.last_session_days.get(record.id) is not None
                and source.last_session_days[record.id] >= today for record in pending
            )
            missing = any(
                source.last_session_days.get(record.id) is None
                or source.last_session_days[record.id] < today for record in pending
            )
            expiry_review = target_service_year > 8 and projected > 0
            reasons = [
                str(values["needs_review_reason"])
                for calculated in (current_state, target_state)
                for values in calculated.results.values()
                if values["needs_review_reason"]
            ]
            if date_review:
                reasons.append(date_review)
            if person.service_year is None:
                reasons.append("missing_service_year")
            elif _base_date(person) is not None and person.service_year != current_year:
                reasons.append("service_year_mismatch")
            for flag, reason in (
                (unfinished, "unfinished_sessions"),
                (missing, "missing_results"),
                (expiry_review, "carryover_expiry_policy_not_defined"),
                (bool(differences), "stored_vs_projected_mismatch"),
            ):
                if flag:
                    reasons.append(reason)
            reasons = list(dict.fromkeys(reasons))
            state: Literal["remaining", "completed", "excess", "needs_review"]
            if reasons:
                state, label = "needs_review", "확인 필요"
            elif excess:
                state, label = "excess", f"초과 {excess}시간"
            elif remaining:
                state, label = "remaining", f"잔여 {remaining}시간"
            else:
                state, label = "completed", "완료"
            rows.append(PlanningPerson(
                military_number=person.military_number, name=person.name,
                registration_status=person.status,
                personnel_category=str(current_progress["personnel_category"]),
                stored_service_year=person.service_year,
                current_service_year=current_year, target_service_year=target_service_year,
                mobilization_status=mobilization_status_for_year(db, current_person, current_year, inputs=source),
                target_mobilization_status=mobilization_status_for_year(
                    db, target_person, target_service_year, inputs=source,
                ),
                current_hours=PlanningHours(
                    required_hours=required, recognized_hours=recognized,
                    remaining_hours=remaining, excess_hours=excess, carried_hours=carried,
                ),
                projected_carryover_hours=projected,
                target_obligation_hours=obligation,
                target_total_required_hours=obligation + projected,
                is_target=obligation > 0 or projected > 0 or bool(reasons),
                hours_state=state, hours_label=label,
                flags=PlanningFlags(
                    unfinished_sessions=unfinished, missing_results=missing,
                    expiry_policy_review=expiry_review,
                    stored_vs_projected_mismatch=bool(differences),
                ),
                review_reasons=reasons, as_of=as_of,
            ))
    return TrainingPlanningResponse(
        current_year=today.year, target_year=target_year, as_of=as_of,
        assumptions=[
            "현재 저장된 자료만 사용하며, 앞으로의 훈련 이수나 동원 분류 변경을 가정하지 않습니다.",
            "필요·인정·잔여·초과는 당해 연도 기준이며 기존 이월시간은 별도입니다.",
            "대상 연도 1월 1일 기준 예상치입니다. 대상 연도 동원 기록이 없으면 기존 서비스의 현재 동원 분류를 사용합니다.",
            "기존 서비스에 8→9년차 이월 소멸 규칙이 없어 소멸 여부는 미확정(null)이며 관련 인원은 확인 필요입니다.",
            "불일치는 현재 기준 저장 이월과 재계산 예상 이월의 비교이며, 내년 신규 이월 증가 자체는 불일치가 아닙니다.",
        ],
        people=rows, discrepancies=discrepancies,
    )


def planning_export_rows(
    report: TrainingPlanningResponse, view: PlanningView,
) -> list[PlanningPerson]:
    if view == "targets":
        return [row for row in report.people if row.is_target]
    if view == "carryover":
        return [row for row in report.people if row.projected_carryover_hours > 0]
    if view == "discrepancies":
        return [row for row in report.people if row.flags.stored_vs_projected_mismatch]
    return report.people


def planning_csv(report: TrainingPlanningResponse, view: PlanningView = "all") -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([
        "이름", "군번", "현재 연도", "대상 연도", "올해 연차", "대상 연차", "동원 구분",
        "대상 동원 구분", "올해 필요시간", "올해 인정시간", "올해 잔여시간", "올해 초과시간",
        "기존 이월시간", "예상 이월시간", "대상 연도 의무시간", "대상 연도 총 필요시간",
        "상태", "미완료 일정", "결과 미입력", "이월 소멸 여부", "확인 사유", "조회 기준시각",
    ])
    for row in planning_export_rows(report, view):
        hours = row.current_hours
        writer.writerow([csv_safe_cell(value) for value in [
            row.name, row.military_number, report.current_year, report.target_year,
            row.current_service_year, row.target_service_year, row.mobilization_status or "",
            row.target_mobilization_status or "", hours.required_hours, hours.recognized_hours,
            hours.remaining_hours, hours.excess_hours, hours.carried_hours,
            row.projected_carryover_hours, row.target_obligation_hours, row.target_total_required_hours,
            row.hours_label, row.flags.unfinished_sessions, row.flags.missing_results,
            "미확정", "; ".join(row.review_reasons), report.as_of.isoformat(),
        ]])
    return output.getvalue().encode("utf-8-sig")
