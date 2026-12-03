"""Operational badges shared by the roster and main dashboard."""

from datetime import date

from sqlalchemy.orm import Session

from user.app.models.person import Person
from user.app.services.assignment import is_assignable
from user.app.services.training import (
    PARTIAL_HOLD, TrainingInputs, UNEXCUSED_ABSENCE, all_training_progress, load_training_inputs,
)
from user.app.services.training_recalculation import _hold_is_eligible, _today_korea


def operational_statuses(
    db: Session, people: list[Person], *, inputs: dict[str, TrainingInputs] | None = None,
    today: date | None = None,
) -> dict[str, list[str]]:
    today = today or _today_korea()
    inputs = inputs if inputs is not None else load_training_inputs(db, people)
    result: dict[str, list[str]] = {}
    for person in people:
        source = inputs[person.military_number]
        labels: list[str] = []
        annual = source.annual.get(person.service_year) if person.service_year is not None else None
        mobilization = annual.mobilization_status if annual else person.mobilization_status
        if mobilization in PARTIAL_HOLD or person.status in {"hold", "on_hold", "보류"}:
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
        if any(record.attendance_status in UNEXCUSED_ABSENCE and record.confirmed_by
               for record in source.records) and any(
            item.get("prosecution_status") == "고발대상자"
            for item in all_training_progress(db, person, inputs=source)
        ):
            labels.append("고발대상자")
        if person.squad_id is not None:
            labels.append("편성 완료")
        elif is_assignable(person):
            labels.append("편성 가능")
        result[person.military_number] = labels
    return result
