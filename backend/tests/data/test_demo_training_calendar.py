"""Pure calendar rules for generated demonstration training."""

from datetime import date, timedelta

import pytest

from demo_training_dates import demo_training_sessions


@pytest.mark.parametrize("kind,hours,expected_hours", [
    ("동원훈련Ⅰ형", 28, (8, 12, 8)),
    ("동원훈련Ⅱ형", 28, (8, 12, 8)),
    ("동원훈련Ⅱ형", 32, (8, 8, 8, 8)),
])
@pytest.mark.parametrize("offset", range(7))
def test_demo_training_week_is_monday_based(kind, hours, expected_hours, offset):
    sessions = demo_training_sessions(date(2026, 12, 7) + timedelta(days=offset), kind, hours)
    assert tuple(day.weekday() for day, _ in sessions) == tuple(range(len(expected_hours)))
    assert tuple(credit for _, credit in sessions) == expected_hours
    assert sessions[0][0] == date(2026, 12, 7)


def test_demo_training_dates_keep_year_and_future_boundaries():
    assert demo_training_sessions(date(2026, 1, 1), "동원훈련Ⅰ형", 28)[0][0] == date(2026, 1, 5)
    assert demo_training_sessions(date(2025, 12, 31), "동원훈련Ⅱ형", 32)[-1][0] == date(2025, 12, 25)
    assert demo_training_sessions(date(2026, 12, 12), "동원훈련Ⅱ형", 32,
                                  not_before=date(2026, 12, 11))[0][0] == date(2026, 12, 14)
    assert demo_training_sessions(date(2026, 12, 10), "기본훈련", 8) == ((date(2026, 12, 11), 8),)
    assert demo_training_sessions(date(2027, 1, 1), "학생예비군", 8) == ((date(2027, 1, 1), 8),)
    assert demo_training_sessions(date(2026, 12, 28), "기본훈련", 8)[0][0] == date(2026, 12, 25)
    with pytest.raises(ValueError):
        demo_training_sessions(date(2026, 12, 28), "기본훈련", 8, not_before=date(2026, 12, 28))
    assert demo_training_sessions(date(2026, 11, 18), "작계훈련(전·후반기)", 12, completed=True) == (
        (date(2026, 3, 9), 6), (date(2026, 9, 14), 6),
    )
    assert demo_training_sessions(date(2026, 11, 18), "작계훈련(전·후반기)", 12) == (
        (date(2026, 11, 16), 6), (date(2026, 11, 23), 6),
    )


@pytest.mark.parametrize("day,expected", [
    (date(2027, 1, 1), date(2027, 1, 4)),
    (date(2026, 12, 31), date(2026, 12, 28)),
])
def test_calendar_year_boundaries_keep_training_in_its_original_year(day, expected):
    sessions = demo_training_sessions(day, "동원훈련Ⅱ형", 32)
    assert sessions[0][0] == expected
    assert all(value.year == day.year for value, _ in sessions)
    assert [value for value, _ in sessions] == [expected + timedelta(days=index) for index in range(4)]
