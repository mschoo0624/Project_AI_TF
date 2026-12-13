"""Assigned training rounds determine prosecution; synthetic records only."""
from datetime import date

import pytest

from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.services.training import assess_training_absences, training_round_sequence_error

TODAY = date(2027, 1, 1)
TYPE_II = "동원훈련Ⅱ형"


def person(year=2):
    return Person(military_number="fixture", name="테스트", branch="육군", rank="병장",
                  service_year=year, mobilization_status="동원미지정")


def record(id, year=1, *, kind=TYPE_II, status="무단불참", hours=0, confirmed=True,
           round=1, day=None, schedule_id=None):
    return Education(id=id, person_id="fixture", education_year=year, training_year=2024 + year,
                     training_type=kind, training_round=round, attendance_status=status,
                     training_hours=hours, confirmed_by="reviewer" if confirmed else None,
                     scheduled_date=day, schedule_id=schedule_id, source_kind="attendance")


def assess(rows, **kwargs):
    return assess_training_absences(person(), rows, today=TODAY, **kwargs)


def test_three_absences_in_different_obligations_do_not_replace_assigned_round():
    rows = [record(1), record(2, round=2), record(3, year=2)]
    result = assess(rows)
    assert result.triggers == []
    assert result.record_counts == {1: 1, 2: 2, 3: 1}


@pytest.mark.parametrize("kind", [TYPE_II, "동원훈련II형", "동원훈련2형", "기본훈련", "작계훈련(전·후반기)"])
def test_imported_third_round_is_assessed_without_inventing_missing_absences(kind):
    result = assess([record(3, kind=kind, round=3)])
    assert len(result.triggers) == 1
    assert result.triggers[0]["evidence_record_ids"] == [3]
    assert "3차 무단불참" in result.triggers[0]["reason"]


def test_each_reimposed_third_round_absence_is_a_separate_incident():
    result = assess([record(1), record(2, round=2), record(3, round=3), record(4, round=3)])
    assert [item["record_id"] for item in result.triggers] == [3, 4]
    assert result.triggers[0]["evidence_record_ids"] == [1, 2, 3]
    assert result.triggers[1]["evidence_record_ids"] == [1, 2, 3, 4]


def test_carryover_keeps_its_obligation_and_third_round_in_the_next_calendar_year():
    result = assess([record(1, day=date(2025, 10, 1)), record(2, round=2, day=date(2025, 11, 1)),
                     record(3, round=3, day=date(2026, 3, 1))])
    assert result.triggers[0]["service_year"] == 1
    assert result.triggers[0]["evidence_record_ids"] == [1, 2, 3]


def test_completion_does_not_erase_an_existing_incident_or_charge_new_year_first_round():
    rows = [record(1), record(2, round=2), record(3, round=3),
            record(4, round=3, status="completed", hours=32), record(5, year=2)]
    assert [item["record_id"] for item in assess(rows).triggers] == [3]


def test_already_completed_obligation_cannot_generate_an_extra_absence_incident():
    rows = [record(1, status="참석", hours=16), record(2, status="참석", hours=16), record(3, round=3)]
    assert assess(rows).triggers == []


@pytest.mark.parametrize("hours,expected_incidents", [(32, 1), (64, 0)])
def test_completion_must_cover_older_same_type_debt_before_discarding_an_extra_absence(hours, expected_incidents):
    rows = [record(1), record(2, year=2, status="completed", hours=hours),
            record(3, year=2, round=3)]
    assert len(assess(rows).triggers) == expected_incidents


def test_later_completion_of_converted_type_i_debt_does_not_erase_an_earlier_type_ii_incident():
    rows = [record(1, kind="동원훈련Ⅰ형", status="postponed", day=date(2025, 5, 1)),
            record(2, year=2, round=1, day=date(2026, 1, 1)),
            record(3, year=2, round=2, day=date(2026, 2, 1)),
            record(4, year=2, round=2, status="completed", hours=32, day=date(2026, 3, 1)),
            record(5, year=2, round=3, day=date(2026, 4, 1)),
            record(6, kind="동원훈련Ⅰ형", status="completed", hours=28, day=date(2026, 5, 1))]
    approved = Postponement(person_id="fixture", type="delay", reason="승인 연기",
                            status="approved", education_record_id=1)
    result = assess(rows, mobilization_by_year={1: "동원지정", 2: "동원미지정"},
                    approved_postponements=[approved])
    assert [item["record_id"] for item in result.triggers] == [5]


@pytest.mark.parametrize("status", ["postponed", "보류", "scheduled", "조기퇴소", "참석"])
def test_nonabsence_status_never_becomes_prosecution_by_round_or_missing_hours(status):
    assert assess([record(3, round=3, status=status, hours=4 if status in {"참석", "조기퇴소"} else 0)]).triggers == []


def test_only_confirmed_past_nonestimated_incidents_are_assessed():
    rows = [record(1, round=3, confirmed=False), record(2, round=3, day=TODAY),
            record(3, round=3), record(4, round=3)]
    rows[2].source_kind = "estimated"
    assert assess(rows, excluded_record_ids={4}).triggers == []


def test_approved_excusal_removes_the_specific_incident_not_other_third_rounds():
    rows = [record(1, round=3), record(2, round=3)]
    application = Postponement(person_id="fixture", type="delay", reason="질병", status="approved", education_record_id=1)
    result = assess(rows, approved_postponements=[application])
    assert [item["record_id"] for item in result.triggers] == [2]
    assert result.triggers[0]["evidence_record_ids"] == [2]


def test_corrected_schedule_is_one_event_and_the_old_status_is_not_reused():
    rows = [record(1, round=3, schedule_id=9), record(2, round=3, schedule_id=9, status="completed", hours=32)]
    assert assess(rows).triggers == []


def test_type_i_one_absence_is_an_incident_and_other_training_does_not_change_it():
    rows = [record(1, kind="동원훈련I형"), record(2, kind="기본훈련"),
            record(3, kind="동원훈련Ⅰ형", status="completed", hours=28)]
    assert assess(rows).triggers == [{"record_id": 1, "service_year": 1,
        "training_type": "동원훈련Ⅰ형", "reason": "동원훈련Ⅰ형 무단불참", "evidence_record_ids": [1]}]


def test_postponement_keeps_round_and_allows_a_replacement_session():
    rows = [record(1, status="postponed")]
    assert training_round_sequence_error(rows, TYPE_II, 1, "scheduled", 0, 32) is None
    assert training_round_sequence_error(rows, TYPE_II, 2, "scheduled", 0, 32,
                                         approved_deferral_record_ids={1}) is not None


def test_third_round_can_repeat_after_a_confirmed_absence():
    rows = [record(1), record(2, round=2), record(3, round=3)]
    assert training_round_sequence_error(rows, TYPE_II, 3, "scheduled", 0, 32) is None


def test_approved_late_deferral_does_not_advance_original_absence():
    rows = [record(1)]
    assert training_round_sequence_error(rows, TYPE_II, 2, "scheduled", 0, 32,
                                         approved_deferral_record_ids={1}) is not None
    assert training_round_sequence_error(rows, TYPE_II, 1, "scheduled", 0, 32,
                                         approved_deferral_record_ids={1}) is None
