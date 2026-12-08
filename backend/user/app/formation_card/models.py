"""Values that can be printed on the supplied formation-card form."""

from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True)
class TrainingRecord:
    training_type: str = ''
    dates: str = ''
    progress: str = ''
    planned_hours: str = ''
    completed_hours: str = ''
    remaining_hours: str = ''
    result: str = ''
    location: str = ''


@dataclass(frozen=True)
class TrainingYear:
    service_year: int
    records: list[TrainingRecord] = field(default_factory=list)


@dataclass(frozen=True)
class FormationCard:
    fields: dict[str, str]
    years: list[TrainingYear]
    printed_on: date
