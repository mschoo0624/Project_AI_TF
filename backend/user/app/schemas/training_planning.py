"""Read-only planning responses; annual hours and existing carryover stay separate."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class PlanningHours(BaseModel):
    required_hours: int
    recognized_hours: int
    remaining_hours: int
    excess_hours: int
    carried_hours: int


class PlanningFlags(BaseModel):
    unfinished_sessions: bool
    missing_results: bool
    carryover_expiring: bool | None = None
    expiry_policy_review: bool
    stored_vs_projected_mismatch: bool


class PlanningPerson(BaseModel):
    military_number: str
    name: str
    registration_status: str
    personnel_category: str
    stored_service_year: int | None
    current_service_year: int
    target_service_year: int
    mobilization_status: str | None
    target_mobilization_status: str | None
    current_hours: PlanningHours
    projected_carryover_hours: int
    target_obligation_hours: int
    target_total_required_hours: int
    is_target: bool
    hours_state: Literal["remaining", "completed", "excess", "needs_review"]
    hours_label: str
    flags: PlanningFlags
    review_reasons: list[str]
    as_of: datetime


class CarryoverDifference(BaseModel):
    origin_service_year: int
    training_type: str
    origin_round: int
    stored_hours: int
    projected_hours: int


class PlanningDiscrepancy(BaseModel):
    military_number: str
    name: str
    differences: list[CarryoverDifference]


class TrainingPlanningResponse(BaseModel):
    current_year: int
    target_year: int
    as_of: datetime
    assumptions: list[str]
    people: list[PlanningPerson]
    discrepancies: list[PlanningDiscrepancy]
