"""Venues and calendar layout for demo data, not restrictions on real training."""

from datetime import date, timedelta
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
