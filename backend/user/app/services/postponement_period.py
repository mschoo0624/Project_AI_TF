"""Date bounds for approved holds; an unknown end is not normally unlimited."""

EMPLOYMENT_HOLD_TYPES = frozenset({'statutory.police', 'statutory.firefighter'})


def allows_ongoing_hold(item):
    return ((item.type or '').lower() in {'hold', '보류', '법규보류'}
            and item.category in EMPLOYMENT_HOLD_TYPES)


def includes_date(item, day):
    return bool(day is not None and item.start_date is not None and item.start_date <= day
                and (day <= item.end_date if item.end_date is not None else allows_ongoing_hold(item)))
