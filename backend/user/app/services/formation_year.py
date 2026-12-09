"""Year bands used by squad formation."""


def formation_year_band(service_year: int | None, rank: str | None) -> str | None:
    if service_year is None:
        return None
    if 1 <= service_year <= 4:
        return "1~4년차"
    if 5 <= service_year <= 6:
        return "5~6년차"
    return None
