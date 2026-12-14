"""Venues and calendar layout for demo data, not restrictions on real training."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable, Mapping
import unicodedata


DEMO_TRAINING_LOCATIONS = ("홍길동 예비군훈련장", "도깨비 예비군훈련장", "가나다 예비군훈련장")


def _kind(training_type: str) -> str:
    return unicodedata.normalize("NFKC", training_type).replace(" ", "")


def demo_training_location(training_type: str, required_hours: int, unit: str | None) -> str:
    kind = _kind(training_type)
    if kind in {"동원훈련I형", "동원훈련1형"}:
        return DEMO_TRAINING_LOCATIONS[0]
    if kind in {"동원훈련II형", "동원훈련2형"}:
        if required_hours not in {28, 32}:
            raise ValueError("Demo mobilization training must be 28 or 32 hours")
        return DEMO_TRAINING_LOCATIONS[1 if required_hours == 28 else 2]
    if kind in {"기본훈련", "학생예비군"}:
        return DEMO_TRAINING_LOCATIONS[2]
    if kind.startswith("작계훈련"):
        return f"{unit.strip()} 및 관할 작계지역" if unit and unit.strip() else ""
    raise ValueError(f"Unknown demo training kind: {training_type}")


def demo_operation_dates(year: int) -> tuple[date, date]:
    """Second Monday in March and September for a completed annual operation record."""
    first_days = (date(year, 3, 1), date(year, 9, 1))
    return tuple(day + timedelta(days=(-day.weekday()) % 7 + 7) for day in first_days)


@dataclass(frozen=True)
class DemoOperationRequest:
    key: int
    person_id: str
    year: int
    training_round: int
    hours: int
    anchor: date
    location: str
    completed: bool = False
    notes: str = ""
    not_before: date | None = None


def plan_demo_operation_sessions(
    requests: Iterable[DemoOperationRequest],
    *,
    occupied_days: Mapping[str, set[date]] | None = None,
) -> dict[int, tuple[tuple[date, int], ...]]:
    """Spread people over weekdays in operation-training weeks, preserving hours.

    First-round training uses the second week of March and September. Later
    rounds keep their own week, and a minimum date moves a group to a later
    week. A twelve-hour annual row still has two six-hour sessions.
    """
    rows = list(requests)
    if len({row.key for row in rows}) != len(rows):
        raise ValueError("Demo operation request keys must be unique")
    occupied = {person: set(days) for person, days in (occupied_days or {}).items()}
    tasks: list[tuple[date, int, DemoOperationRequest]] = []
    for row in rows:
        if row.hours not in {6, 12} or row.training_round not in {1, 2, 3}:
            raise ValueError("Demo operation training must be 6 or 12 hours and round 1 to 3")
        if row.anchor.year != row.year:
            raise ValueError("Demo operation anchor must be in its training year")
        if row.hours == 12:
            phases = (0, 1)
        elif "전반기" in row.notes and "후반기" not in row.notes:
            phases = (0,)
        elif "후반기" in row.notes and "전반기" not in row.notes:
            phases = (1,)
        else:
            phases = (0 if row.anchor.month <= 6 else 1,)
        previous_week: date | None = None
        for phase in phases:
            week = (demo_operation_dates(row.year)[phase] if row.training_round == 1
                    else row.anchor - timedelta(days=row.anchor.weekday()))
            minimum = row.not_before
            if previous_week is not None:
                minimum = max(minimum or date.min, previous_week + timedelta(days=7))
            if minimum is not None and week < minimum:
                week = minimum - timedelta(days=minimum.weekday())
            if week > date(row.year, 12, 31) or week + timedelta(days=4) < date(row.year, 1, 1):
                raise ValueError("No operation training week fits the requested year")
            tasks.append((week, phase, row))
            previous_week = week

    loads: dict[tuple[str, date], Counter[int]] = defaultdict(Counter)
    placements: dict[tuple[str, date], list[tuple[DemoOperationRequest, int]]] = defaultdict(list)
    selected: dict[int, list[tuple[date, int]]] = {row.key: [] for row in rows}
    for week, phase, row in sorted(tasks, key=lambda task: (
        task[0], task[2].location, task[1], task[2].training_round,
        task[2].person_id, task[2].key,
    )):
        used = occupied.setdefault(row.person_id, set())
        prior = selected[row.key]
        minimum = max(row.not_before or date.min,
                      prior[-1][0] + timedelta(days=7 - prior[-1][0].weekday()) if prior else date.min)
        while True:
            if week > date(row.year, 12, 31):
                raise ValueError("No conflict-free operation training week fits the requested year")
            group = (row.location, week)
            candidates = [offset for offset in range(5)
                          if (week + timedelta(days=offset)).year == row.year
                          and week + timedelta(days=offset) >= minimum
                          and week + timedelta(days=offset) not in used]
            if candidates:
                offset = min(candidates, key=lambda value: (loads[group][value], value))
                if loads[group][offset]:
                    for prior_row, position in placements[group]:
                        old_day, credit = selected[prior_row.key][position]
                        if old_day.weekday() not in candidates:
                            continue
                        free = [value for value in range(5) if not loads[group][value]
                                and (week + timedelta(days=value)).year == prior_row.year
                                and week + timedelta(days=value) >= (prior_row.not_before or date.min)
                                and week + timedelta(days=value) not in occupied[prior_row.person_id]]
                        if not free:
                            continue
                        replacement = week + timedelta(days=free[0])
                        selected[prior_row.key][position] = (replacement, credit)
                        occupied[prior_row.person_id].remove(old_day)
                        occupied[prior_row.person_id].add(replacement)
                        loads[group][old_day.weekday()] -= 1
                        loads[group][free[0]] += 1
                        offset = old_day.weekday()
                        break
                day = week + timedelta(days=offset)
                loads[group][offset] += 1
                placements[group].append((row, len(selected[row.key])))
                selected[row.key].append((day, 6))
                used.add(day)
                break
            week += timedelta(days=7)
    return {key: tuple(sessions) for key, sessions in selected.items()}


def demo_training_sessions(day: date, training_type: str, required_hours: int,
                           *, not_before: date | None = None,
                           completed: bool = False) -> tuple[tuple[date, int], ...]:
    """Separate commute/basic days while keeping a complete demo period in its year."""
    kind = _kind(training_type)
    mobilization = kind in {"동원훈련I형", "동원훈련II형", "동원훈련1형", "동원훈련2형"}
    if kind in {"기본훈련", "학생예비군"}:
        offsets, hours, weekday = (0,), (required_hours,), 4
    elif kind.startswith("작계훈련") and required_hours == 12:
        if completed:
            periods = demo_operation_dates(day.year)
            if not_before is not None and periods[0] < not_before:
                raise ValueError("Completed operation training cannot precede the minimum date")
            return tuple((value, 6) for value in periods)
        # Pending, deferred and partial annual summaries retain two six-hour
        # sessions for the outstanding half-year requirements.
        offsets, hours, weekday = (0, 7), (6, 6), 0
    elif mobilization and required_hours in {28, 32}:
        hours = (8, 12, 8) if required_hours == 28 else (8, 8, 8, 8)
        offsets, weekday = tuple(range(len(hours))), 0
    else:
        return ((day, required_hours),)
    start = day - timedelta(days=day.weekday()) + timedelta(days=weekday)
    if start.year != day.year:
        start += timedelta(days=7)
    if not_before is not None and start < not_before:
        start += timedelta(days=((not_before - start).days + 6) // 7 * 7)
    while (start + timedelta(days=offsets[-1])).year != day.year:
        start -= timedelta(days=7)
    if start.year != day.year or (not_before is not None and start < not_before):
        raise ValueError("No complete demo training week fits the requested year and minimum date")
    return tuple((start + timedelta(days=offset), value) for offset, value in zip(offsets, hours))
