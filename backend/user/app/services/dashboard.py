"""Dashboard headcounts based on current service years, not calendar years."""
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.transfer_intake import TransferIntake
from user.app.models.travel_record import TravelRecord
from user.app.services.assignment import personnel_category
from user.app.services.person_status import operational_statuses
from user.app.services.training import (
    UNEXCUSED_ABSENCE,
    all_training_progress,
    load_training_inputs,
)
from user.app.worklog.repository import KST, recorded_transfers


def dashboard_counts(db: Session) -> dict[str, int]:
    people = list(db.scalars(select(Person)).all())
    inputs = load_training_inputs(db, people)
    badges = operational_statuses(db, people, inputs=inputs)

    counts = dict(total_people=len(people), held_or_delayed=0, prosecution_people=0,
                  training_targets=0, training_completed=0, absent_people=0)
    for person in people:
        source = inputs[person.military_number]
        current = person.service_year
        labels = badges[person.military_number]
        counts["held_or_delayed"] += int("보류" in labels or "연기" in labels)
        counts["prosecution_people"] += int("고발대상자" in labels)
        if current is None or current < 0:
            continue

        current_progress = all_training_progress(db, person, inputs=source)[current]
        current_absence_records = [
            row for row in source.records
            if row.education_year == current and row.attendance_status in UNEXCUSED_ABSENCE
        ]
        absent = any(row.id not in source.excused_record_ids for row in current_absence_records)
        counts["absent_people"] += int(absent)

        required = int(current_progress["required_hours"])
        if required > 0:
            counts["training_targets"] += 1
            counts["training_completed"] += int(current_progress["unmet_required_hours"] == 0
                                                and current_progress["training_status"] != "NEEDS_REVIEW")
    return counts


def daily_counts(db: Session, selected_date: date) -> dict[str, object]:
    """Count each person once per movement or approval on the selected Korean day."""
    # Approval and intake timestamps are UTC. Travel dates are already calendar dates.
    start = datetime.combine(selected_date, time(), tzinfo=KST).astimezone(timezone.utc).replace(tzinfo=None)
    end = start + timedelta(days=1)
    approvals = func.count(Postponement.person_id.distinct())
    hold, delay = db.execute(select(
        approvals.filter(Postponement.type.in_(("hold", "보류"))),
        approvals.filter(Postponement.type.in_(("delay", "연기"))),
    ).where(Postponement.status == "approved", Postponement.approved_at >= start,
            Postponement.approved_at < end)).one()

    # For crew records these columns are employment/boarding periods.
    travelers = func.count(TravelRecord.person_id.distinct())
    departure, arrival = db.execute(select(
        travelers.filter(TravelRecord.departure_date == selected_date),
        travelers.filter(TravelRecord.actual_return_date == selected_date),
    ).where(TravelRecord.kind == "stay")).one()

    incoming, outgoing = recorded_transfers(db.connection(), selected_date)
    incoming.update(db.scalars(select(TransferIntake.military_number).where(
        TransferIntake.status == "confirmed",
        TransferIntake.reviewed_at >= start, TransferIntake.reviewed_at < end,
    )))
    return {"date": selected_date.isoformat(), "counts": {
        "hold": hold, "delay": delay, "departure": departure, "arrival": arrival,
        "transfer_in": len(incoming), "transfer_out": len(outgoing),
    }}


def composition_counts(db: Session) -> dict[str, object]:
    """Use existing rank, service year and position fields without inferring corps."""
    totals = {"officers": 0, "soldiers": 0, "other": 0}
    years = {"1~4년차": 0, "5~6년차": 0, "7~8년차": 0, "0년차/미등록": 0}
    positions = defaultdict(int)
    for rank, year, position in db.execute(select(Person.rank, Person.service_year, Person.position)):
        category = personnel_category(rank)
        key = "soldiers" if category == "병사" else "officers" if category in {"장교", "부사관"} else "other"
        totals[key] += 1
        if key == "soldiers":
            group = "1~4년차" if year in range(1, 5) else "5~6년차" if year in (5, 6) else "7~8년차" if year in (7, 8) else "0년차/미등록"
            years[group] += 1
        positions[(position or "").strip() or "미등록"] += 1
    return {**totals, "service_years": years,
            "positions": [{"label": label, "count": count} for label, count in sorted(positions.items(), key=lambda item: (-item[1], item[0]))]}
