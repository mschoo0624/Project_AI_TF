"""Event-based prosecution counters; synthetic rows only, no application database."""

from datetime import date

from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.services.training import assess_training_absences


TODAY = date(2027, 1, 1)
TYPE_II = '동원훈련Ⅱ형'


def person(year=2):
    return Person(military_number='fixture', name='테스트', branch='육군', rank='병장',
                  service_year=year, mobilization_status='동원미지정')


def record(id, year=1, *, kind=TYPE_II, status='무단불참', hours=0, confirmed=True,
           round=1, day=None, schedule_id=None):
    return Education(id=id, person_id='fixture', education_year=year, training_year=2024 + year,
                     training_type=kind, training_round=round, attendance_status=status,
                     training_hours=hours, confirmed_by='reviewer' if confirmed else None,
                     scheduled_date=day, schedule_id=schedule_id, source_kind='attendance')


def assess(rows, **kwargs):
    return assess_training_absences(person(), rows, today=TODAY, **kwargs)


def test_type_ii_counts_actual_absences_across_years_not_round_labels():
    records = [record(1, round=1), record(2, round=2), record(3, year=2, round=1)]
    result = assess(records)
    assert result.triggers == [{'record_id': 3, 'service_year': 2, 'training_type': TYPE_II,
                                'reason': '동원훈련Ⅱ형 무단불참 3회', 'evidence_record_ids': [1, 2, 3]}]
    assert result.record_counts == {1: 1, 2: 2, 3: 3}
    assert assess([record(1, round=3)]).triggers == []
    assert assess([record(1)]).counts_by_year[2][TYPE_II] == 1


def test_complete_training_resets_two_absences_but_preserves_later_incident_only():
    rows = [record(1), record(2, round=2), record(3, status='completed', hours=32),
            record(4), record(5, round=2)]
    assert assess(rows).triggers == []
    rows.append(record(6, round=3))
    assert assess(rows).triggers[0]['evidence_record_ids'] == [4, 5, 6]


def test_partial_completion_or_unrelated_training_does_not_reset_absences():
    rows = [record(1), record(2, round=2), record(3, status='completed', hours=8),
            record(4, kind='기본훈련', status='completed', hours=8), record(5)]
    assert assess(rows).triggers[0]['evidence_record_ids'] == [1, 2, 5]


def test_postponement_hold_and_unconfirmed_status_do_not_reset_or_increase_counter():
    rows = [record(1), record(2, status='postponed'), record(3, status='보류'),
            record(4, confirmed=False), record(5), record(6)]
    assert assess(rows).triggers[0]['evidence_record_ids'] == [1, 5, 6]


def test_excluded_record_or_future_record_cannot_form_third_absence():
    rows = [record(1), record(2), record(3)]
    assert assess(rows, excluded_record_ids={2}).triggers == []
    assert assess(rows, last_session_days={3: TODAY}).triggers == []


def test_three_absence_incident_survives_later_full_completion():
    rows = [record(1), record(2), record(3), record(4, status='completed', hours=32)]
    result = assess(rows)
    assert result.triggers[0]['evidence_record_ids'] == [1, 2, 3]
    assert result.counts_by_year[1][TYPE_II] == 0


def test_new_year_completion_must_cover_carryover_and_current_type_obligation():
    rows = [record(1), record(2), record(3, year=2, status='completed', hours=32)]
    assert assess([*rows, record(4, year=2)]).triggers[0]['evidence_record_ids'] == [1, 2, 4]
    rows.append(record(4, year=2, status='completed', hours=32))
    result = assess([*rows, record(5, year=2)])
    assert result.triggers == []
    assert result.record_counts[5] == 1


def test_previous_year_excess_cannot_precomplete_next_year_training():
    rows = [record(1, status='completed', hours=64), record(2, year=2), record(3, year=2),
            record(4, year=2, status='참석', hours=8), record(5, year=2)]
    result = assess(rows)
    assert result.triggers[0]['evidence_record_ids'] == [2, 3, 5]


def test_current_year_excess_repays_prior_debt_before_counter_reset():
    rows = [record(1), record(2), record(3, year=2, status='참석', hours=56), record(4, year=2)]
    assert assess(rows).triggers[0]['evidence_record_ids'] == [1, 2, 4]
    rows = rows[:3] + [record(4, year=2, status='참석', hours=8), record(5, year=2)]
    assert assess(rows).triggers == []


def test_deferred_type_i_hours_are_part_of_type_ii_completion_before_reset():
    rows = [record(1, kind='동원훈련Ⅰ형'), record(2, year=2), record(3, year=2),
            record(4, year=2, status='completed', hours=32), record(5, year=2)]
    application = Postponement(person_id='fixture', type='delay', reason='시험', status='approved', education_record_id=1)
    options = {'excluded_record_ids': {1}, 'mobilization_by_year': {1: '동원지정', 2: '동원미지정'},
               'approved_postponements': [application]}
    assert assess(rows, **options).triggers[0]['evidence_record_ids'] == [2, 3, 5]
    completed = rows[:4] + [record(5, year=2, status='completed', hours=28), record(6, year=2)]
    assert assess(completed, **options).triggers == []


def test_carryover_completion_in_year_five_does_not_create_new_type_ii_obligation():
    rows = [record(year, year=year, status='completed', hours=32) for year in (1, 2, 3)]
    rows.extend([record(4, year=4), record(5, year=4),
                 record(6, year=5, status='completed', hours=32), record(7, year=5)])
    result = assess_training_absences(person(year=5), rows, today=date(2030, 1, 1))
    assert result.triggers == []
    assert result.record_counts[7] == 1


def test_partial_sessions_can_complete_the_full_type_without_one_full_hour_row():
    rows = [record(1), record(2), record(3, status='참석', hours=16),
            record(4, status='참석', hours=16), record(5)]
    result = assess(rows)
    assert result.triggers == []
    assert result.record_counts[5] == 1


def test_type_i_single_absence_remains_incident_after_completion():
    rows = [record(1, kind='동원훈련I형'), record(2, kind='동원훈련Ⅰ형', status='completed', hours=28)]
    assert assess(rows).triggers[0]['evidence_record_ids'] == [1]
    assert assess(rows).triggers[0]['reason'] == '동원훈련Ⅰ형 무단불참'


def test_type_aliases_share_one_counter_and_event_dates_control_order():
    rows = [record(8, day=date(2025, 1, 1)), record(9, kind='동원훈련II형', day=date(2025, 2, 1)),
            record(1, status='completed', hours=32, day=date(2025, 3, 1)),
            record(2, kind='동원훈련2형', day=date(2025, 4, 1))]
    result = assess(rows)
    assert result.triggers == []
    assert result.record_counts[2] == 1


def test_corrected_schedule_is_one_event_and_old_status_does_not_survive():
    rows = [record(1), record(2), record(3, schedule_id=9),
            record(4, schedule_id=9, status='completed', hours=32)]
    assert assess(rows).triggers == []


def test_zero_hours_without_confirmed_absence_never_creates_incident():
    rows = [record(1, status='scheduled'), record(2, status='postponed'), record(3, confirmed=False)]
    assert assess(rows).triggers == []
