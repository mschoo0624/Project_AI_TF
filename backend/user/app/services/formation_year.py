"""Year bands used by squad formation (labels only; squad categories live in formation_rules)."""


def formation_year_band(service_year: int | None, rank: str | None) -> str | None:
    """Return the display band; None means 9년차 이상 (excluded) or an unknown year."""
    if service_year is None:
        return None
    if 1 <= service_year <= 4:
        return "1~4년차"
    if 5 <= service_year <= 6:
        return "5~6년차"
    if 7 <= service_year <= 8:
        return "7~8년차"
    return None
