"""Current-year chat summaries reuse the roster's batched training calculation."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from user.app.models.person import Person
from user.app.services.training import (
	TrainingInputs, UNEXCUSED_ABSENCE, all_training_progress, load_training_inputs,
	training_absence_assessment,
)


@dataclass(frozen=True)
class YearHours:
	service_year: int
	required: int
	carryover: int
	completed: int
	remaining: int
	credited: int = 0
	needs_review_reason: str | None = None


def current_year_hours(
	db: Session, people: list[Person], *, inputs: dict[str, TrainingInputs] | None = None,
) -> dict[str, YearHours]:
	"""Military number → current service year hours. People without a valid year are skipped."""
	valid_people = [person for person in people if person.service_year is not None and person.service_year >= 0]
	inputs = inputs if inputs is not None else load_training_inputs(db, valid_people)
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


def prosecution_reasons(
	db: Session, people: list[Person], *, inputs: dict[str, TrainingInputs] | None = None,
) -> dict[str, str]:
	"""Use the roster's incident assessment, including earlier obligations and first-year reservists."""
	inputs = inputs if inputs is not None else load_training_inputs(db, people)
	result: dict[str, str] = {}
	for person in people:
		source = inputs[person.military_number]
		if not any(record.attendance_status in UNEXCUSED_ABSENCE and record.confirmed_by
		           for record in source.records):
			continue
		reasons_by_year: dict[int, str] = {}
		for trigger in training_absence_assessment(db, person, inputs=source).triggers:
			year = int(trigger['service_year'])
			if 0 <= year <= max(8, person.service_year or 0):
				reasons_by_year.setdefault(year, str(trigger['reason']))
		if reasons_by_year:
			result[person.military_number] = reasons_by_year[max(reasons_by_year)]
	return result
