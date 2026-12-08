"""Current-year chat summaries reuse the roster's batched training calculation."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.models.education import Education
from user.app.models.person import Person
from user.app.services.training import COMPLETED, all_training_progress, load_training_inputs, training_progress


@dataclass(frozen=True)
class YearHours:
	service_year: int
	required: int
	carryover: int
	completed: int
	remaining: int
	credited: int = 0
	needs_review_reason: str | None = None


def current_year_hours(db: Session, people: list[Person]) -> dict[str, YearHours]:
	"""Military number → current service year hours. People without a valid year are skipped."""
	valid_people = [person for person in people if person.service_year is not None and person.service_year >= 0]
	inputs = load_training_inputs(db, valid_people)
	result: dict[str, YearHours] = {}
	for person in valid_people:
		current = person.service_year
		progress = all_training_progress(db, person, inputs=inputs[person.military_number])[current]
		result[person.military_number] = YearHours(
			service_year=current,
			required=int(progress["required_hours"]),
			carryover=int(progress["carryover_hours"]),
			completed=int(progress["completed_hours"]),
			remaining=int(progress["remaining_hours"]),
			credited=int(progress["credited_hours"]),
			needs_review_reason=progress["needs_review_reason"],
		)
	return result


def prosecution_reasons(db: Session, people: list[Person], hours: dict[str, YearHours]) -> dict[str, str]:
	"""Military number → 고발 검토 사유. 판단은 training_progress 그대로 하되,
	미이수·불참 기록이 있는 3년차 이상만 계산한다(그 외에는 대상이 될 수 없다)."""
	ids = [person.military_number for person in people if (person.service_year or 0) >= 3]
	with_failures = set(db.scalars(
		select(Education.person_id).where(Education.person_id.in_(ids), Education.attendance_status.not_in(COMPLETED))
	).all())
	result: dict[str, str] = {}
	for person in people:
		if person.military_number not in with_failures or person.military_number not in hours:
			continue
		progress = training_progress(db, person, person.service_year, hours[person.military_number].carryover)
		if progress["prosecution_risk"]:
			result[person.military_number] = str(progress["prosecution_reason"])
	return result
