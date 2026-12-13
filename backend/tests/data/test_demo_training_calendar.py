"""Pure calendar rules for generated demonstration training."""

from dataclasses import replace
from datetime import date, timedelta

import pytest

from demo_training_dates import DemoOperationRequest, demo_training_sessions, plan_demo_operation_sessions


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


def operation_request(key, **changes):
    return DemoOperationRequest(**{
        "key": key, "person_id": f"person-{key:02}", "year": 2026,
        "training_round": 1, "hours": 12, "anchor": date(2026, 6, 1),
        "location": "삼각동대 및 관할 작계지역", "completed": True,
        **changes,
    })


@pytest.mark.parametrize("people", [3, 5, 7])
def test_operation_training_fills_weekdays_without_adding_people_or_hours(people):
    requests = [operation_request(index) for index in range(people)]
    actual = plan_demo_operation_sessions(requests)
    assert actual == plan_demo_operation_sessions(reversed(requests))
    assert set(actual) == set(range(people))
    for index, sessions in actual.items():
        assert sessions == ((date(2026, 3, 9) + timedelta(days=index % 5), 6),
                            (date(2026, 9, 14) + timedelta(days=index % 5), 6))
        assert sum(hours for _, hours in sessions) == 12
    assert {sessions[0][0].weekday() for sessions in actual.values()} == set(range(min(people, 5)))
    normalized = [replace(row, anchor=actual[row.key][0][0]) for row in requests]
    assert plan_demo_operation_sessions(normalized) == actual


def test_single_half_year_sessions_join_the_same_first_round_training_week():
    requests = [operation_request(index, hours=6, notes="전반기 작계훈련.",
                                  anchor=date(2026, 4, 27)) for index in range(5)]
    requests += [operation_request(index + 5, person_id=f"person-{index:02}", hours=6,
                                   notes="후반기 작계훈련.", anchor=date(2026, 9, 28))
                 for index in range(5)]
    actual = plan_demo_operation_sessions(requests)
    for index in range(5):
        assert actual[index] == ((date(2026, 3, 9) + timedelta(days=index), 6),)
        assert actual[index + 5] == ((date(2026, 9, 14) + timedelta(days=index), 6),)


def test_later_operation_rounds_keep_separate_weeks_and_do_not_reset_rounds():
    requests = [operation_request(index + number * 10, person_id=f"person-{index:02}",
                                   hours=6, training_round=number, notes="전반기 작계훈련.", anchor=anchor)
                for number, anchor in [(2, date(2026, 7, 29)), (3, date(2026, 10, 30))]
                for index in range(5)]
    actual = plan_demo_operation_sessions(requests)
    for index in range(5):
        assert actual[index + 20] == ((date(2026, 7, 27) + timedelta(days=index), 6),)
        assert actual[index + 30] == ((date(2026, 10, 26) + timedelta(days=index), 6),)


def test_operation_planner_avoids_other_training_and_does_not_mutate_occupied_days():
    requests = [operation_request(index, hours=6, notes="전반기") for index in range(5)]
    occupied = {"person-00": {date(2026, 3, 9)}}
    actual = plan_demo_operation_sessions(requests, occupied_days=occupied)
    assert actual[0] == ((date(2026, 3, 10), 6),)
    assert actual[1] == ((date(2026, 3, 9), 6),)
    assert {sessions[0][0].weekday() for sessions in actual.values()} == set(range(5))
    assert occupied == {"person-00": {date(2026, 3, 9)}}
    blocked = {"person-00": {date(2026, 3, 9) + timedelta(days=index) for index in range(5)}}
    assert plan_demo_operation_sessions(requests[:1], occupied_days=blocked)[0] == ((date(2026, 3, 16), 6),)


def test_operation_week_can_fill_friday_when_the_last_person_is_busy_that_day():
    requests = [operation_request(index, hours=6, notes="전반기") for index in range(5)]
    occupied = {"person-04": {date(2026, 3, 13)}}
    actual = plan_demo_operation_sessions(requests, occupied_days=occupied)
    assert {sessions[0][0].weekday() for sessions in actual.values()} == set(range(5))
    assert actual[4][0][0] != date(2026, 3, 13)


def test_operation_minimum_date_preserves_future_training_and_two_distinct_weeks():
    requests = [operation_request(index, completed=False, not_before=date(2026, 11, 17))
                for index in range(5)]
    actual = plan_demo_operation_sessions(requests)
    for index in range(5):
        assert actual[index] == ((date(2026, 11, 17) + timedelta(days=index % 4), 6),
                                 (date(2026, 11, 23) + timedelta(days=index), 6))


def test_operation_weekday_load_is_shared_by_half_year_sessions_in_the_same_week():
    requests = [operation_request(index, completed=False, not_before=date(2026, 12, 7))
                for index in range(3)]
    requests += [operation_request(index, completed=False, not_before=date(2026, 12, 14))
                 for index in range(3, 6)]
    actual = plan_demo_operation_sessions(requests)
    middle_week = [day.weekday() for sessions in actual.values() for day, _ in sessions
                   if date(2026, 12, 14) <= day <= date(2026, 12, 18)]
    assert len(middle_week) == 6
    assert set(middle_week) == set(range(5))


def test_operation_boundary_week_uses_only_dates_in_the_training_year():
    request = operation_request(1, hours=6, training_round=2, anchor=date(2027, 1, 1), year=2027)
    assert plan_demo_operation_sessions([request])[1] == ((date(2027, 1, 1), 6),)
    request = operation_request(1, hours=6, not_before=date(2026, 12, 31))
    assert plan_demo_operation_sessions([request])[1] == ((date(2026, 12, 31), 6),)
    with pytest.raises(ValueError, match="year"):
        plan_demo_operation_sessions([replace(request, hours=12)])


def test_operation_planner_rejects_duplicate_keys_and_unsupported_hours():
    request = operation_request(1)
    with pytest.raises(ValueError, match="unique"):
        plan_demo_operation_sessions([request, request])
    with pytest.raises(ValueError, match="6 or 12"):
        plan_demo_operation_sessions([replace(request, hours=18)])
