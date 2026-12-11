"""Confirmed absence eligibility, excusals, and prosecution explanations."""

import pytest
from datetime import date, timedelta
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.api.reservists import list_prosecution_targets
from user.app.services.training import training_progress
from user.app.models.education import Education
from backend.tests.support.database import make_session


def test_prosecution_page_requires_confirmed_type_i_or_third_round_type_ii_absence() -> None:
    db = make_session()
    people = {
        key: Person(
            military_number=f"26-PROSECUTION-{key}", name=key, branch="육군", rank="병장",
            service_year=1, position="소총수", mobilization_status=status, status="active",
        )
        for key, status in (
            ("type-i-confirmed", "동원지정"),
            ("type-i-unconfirmed", "동원지정"),
            ("round-three-confirmed", "동원미지정"),
            ("round-three-unconfirmed", "동원미지정"),
            ("round-three-satisfied", "동원미지정"),
            ("outstanding-hours", "동원지정"),
            ("overdue", "동원지정"),
            ("no-record", "동원지정"),
        )
    }
    db.add_all(people.values())
    db.flush()
    records = [
        Education(
            person_id=people["type-i-confirmed"].military_number, education_year=1,
            training_year=2026, training_type="동원훈련Ⅰ형", training_round=1,
            attendance_status="무단불참", training_hours=0, confirmed_by="approver",
        ),
        Education(
            person_id=people["type-i-unconfirmed"].military_number, education_year=1,
            training_year=2026, training_type="동원훈련Ⅰ형", training_round=1,
            attendance_status="무단불참", training_hours=0,
        ),
        Education(
            person_id=people["round-three-confirmed"].military_number, education_year=1,
            training_year=2026, training_type="동원훈련Ⅱ형", training_round=3,
            attendance_status="무단불참", training_hours=0, confirmed_by="approver",
        ),
        Education(
            person_id=people["round-three-unconfirmed"].military_number, education_year=1,
            training_year=2026, training_type="동원훈련Ⅱ형", training_round=3,
            attendance_status="무단불참", training_hours=0,
        ),
        Education(
            person_id=people["round-three-satisfied"].military_number, education_year=1,
            training_year=2026, training_type="동원훈련Ⅱ형", training_round=3,
            attendance_status="이수", training_hours=32,
        ),
        Education(
            person_id=people["round-three-satisfied"].military_number, education_year=1,
            training_year=2026, training_type="동원훈련Ⅱ형", training_round=3,
            attendance_status="무단불참", training_hours=0, confirmed_by="approver",
        ),
        Education(
            person_id=people["overdue"].military_number, education_year=1,
            training_year=2026, scheduled_date=date.today() - timedelta(days=30),
            training_type="동원훈련Ⅰ형", training_round=1,
            attendance_status="scheduled", training_hours=0,
        ),
        Education(
            person_id=people["outstanding-hours"].military_number, education_year=1,
            training_year=2026, training_type="동원훈련Ⅰ형", training_round=1,
            attendance_status="참석", training_hours=8,
        ),
    ]
    records.extend(Education(
        person_id=people["round-three-confirmed"].military_number, education_year=1,
        training_year=2026, training_type="동원훈련Ⅱ형", training_round=round_number,
        attendance_status="무단불참", training_hours=0, confirmed_by="approver",
    ) for round_number in (1, 2))
    db.add_all(records)
    db.commit()

    targets = list_prosecution_targets(db)

    assert {item["military_number"] for item in targets} == {
        people["type-i-confirmed"].military_number,
        people["round-three-confirmed"].military_number,
    }
    assert all(item["service_year"] == 1 for item in targets)
    db.close()


def test_absence_streak_is_a_review_hint_not_a_prosecution_trigger() -> None:
    db = make_session()
    person = Person(
        military_number="26-70099600", name="테스터", branch="육군", rank="병장",
        service_year=3, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    db.add_all([
        Education(person_id=person.military_number, education_year=1, training_year=2024,
                  training_type="기본훈련", training_round=3, attendance_status="무단불참", confirmed_by="unit-test"),
        Education(person_id=person.military_number, education_year=2, training_year=2025,
                  training_type="기본훈련", training_round=1, attendance_status="무단불참", confirmed_by="unit-test"),
        Education(person_id=person.military_number, education_year=3, training_year=2026,
                  training_type="기본훈련", training_round=1, attendance_status="무단불참", confirmed_by="unit-test"),
    ])

    progress = training_progress(db, person, 3)

    assert progress["consecutive_unexcused_absences"] == 3
    assert progress["absence_recorded"] is True
    assert progress["round_escalated"] is True
    assert progress["prosecution_status"] is None
    assert progress["prosecution_risk"] is False
    assert "연속 무단불참 3회" in progress["review_hints"]
    db.close()


def test_postponement_breaks_absence_streak_and_hold_is_not_prosecuted() -> None:
    db = make_session()
    person = Person(
        military_number="26-70099700", name="테스터", branch="육군", rank="병장",
        service_year=4, mobilization_status="일부보류", status="active",
    )
    db.add(person)
    db.flush()
    db.add_all([
        Education(person_id=person.military_number, education_year=1, training_year=2024,
                  training_round=1, attendance_status="무단불참", confirmed_by="unit-test"),
        Education(person_id=person.military_number, education_year=2, training_year=2025,
                  training_round=1, attendance_status="연기"),
        Education(person_id=person.military_number, education_year=3, training_year=2026,
                  training_round=1, attendance_status="무단불참", confirmed_by="unit-test"),
        Education(person_id=person.military_number, education_year=4, training_year=2026,
                  training_round=2, attendance_status="무단불참", confirmed_by="unit-test"),
    ])
    db.commit()

    progress = training_progress(db, person, 4)

    assert progress["consecutive_unexcused_absences"] == 2
    assert progress["prosecution_status"] is None
    assert progress["prosecution_risk"] is False
    db.close()


def test_third_round_unexcused_basic_training_is_a_prosecution_trigger() -> None:
    db = make_session()
    person = Person(
        military_number="26-70099800", name="테스터", branch="육군", rank="병장",
        service_year=5, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    db.add(Education(
        person_id=person.military_number, education_year=5, training_year=2026,
        training_type="기본훈련", training_round=3,
        attendance_status="무단불참", training_hours=0, confirmed_by="unit-test",
    ))
    db.commit()

    progress = training_progress(db, person, 5)

    assert progress["current_zero_training_hours"] is True
    assert progress["prosecution_status"] == "고발대상자"
    assert progress["prosecution_reason"] == "기본훈련 3차 무단불참"
    db.close()


def test_future_year_training_gaps_are_not_prosecution_targets() -> None:
    db = make_session()
    person = Person(
        military_number="26-70099900", name="테스터", branch="육군", rank="병장",
        service_year=4, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.commit()

    progress = training_progress(db, person, 5)

    assert progress["training_status"] == "훈련 예정"
    assert progress["prosecution_status"] is None
    assert progress["prosecution_risk"] is False
    db.close()


def test_third_round_unexcused_absence_prosecutes_before_service_year_three() -> None:
    db = make_session()
    person = Person(
        military_number="26-70099950", name="테스터", branch="육군", rank="병장",
        service_year=2, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    db.add(Education(
        person_id=person.military_number, education_year=2, training_year=2026,
        training_type="기본훈련", training_round=3,
        attendance_status="무단불참", confirmed_by="unit-test",
    ))
    db.commit()

    progress = training_progress(db, person, 2)

    assert progress["prosecution_status"] == "고발대상자"
    assert progress["prosecution_risk"] is True
    db.close()


def test_type_i_absence_prosecutes_immediately_in_service_year_one() -> None:
    db = make_session()
    person = Person(
        military_number="26-70100000", name="간부", branch="육군", rank="하사",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    db.add(Education(person_id=person.military_number, education_year=1, training_year=2026,
                     training_type="동원훈련Ⅰ형", training_round=1,
                     attendance_status="무단불참", confirmed_by="unit-test"))
    db.commit()

    progress = training_progress(db, person, 1)

    assert progress["prosecution_status"] == "고발대상자"
    assert progress["prosecution_reason"] == "동원훈련Ⅰ형 무단불참"
    db.close()


@pytest.mark.parametrize('type_i_first', [True, False])
def test_prosecution_reason_and_absence_count_use_the_same_incident(type_i_first):
    db = make_session()
    person = Person(military_number='incident-count', name='동일 연차 복수 사유', branch='육군',
                    rank='병장', service_year=1, mobilization_status='동원미지정')
    db.add(person)
    db.flush()
    order = [('동원훈련Ⅰ형', 1), *[('동원훈련Ⅱ형', value) for value in (1, 2, 3)]]
    if not type_i_first:
        order = order[1:] + order[:1]
    for kind, number in order:
        db.add(Education(person_id=person.military_number, education_year=1, training_year=2025,
                         training_type=kind, training_round=number, attendance_status='무단불참',
                         training_hours=0, confirmed_by='reviewer'))
    db.flush()
    progress = training_progress(db, person, 1)
    assert progress['prosecution_reason'] == ('동원훈련Ⅰ형 무단불참' if type_i_first else '동원훈련Ⅱ형 3차 무단불참')
    assert progress['prosecution_absence_count'] == (1 if type_i_first else 3)
    db.close()


def test_approved_hold_excludes_linked_type_i_absence_from_prosecution() -> None:
    db = make_session()
    person = Person(
        military_number="26-70100001", name="보류 대상", branch="육군", rank="병장",
        service_year=1, position="소총수", mobilization_status="동원지정", status="active",
    )
    record = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        scheduled_date=date(2026, 6, 1),
        training_type="동원훈련Ⅰ형",
        training_round=1,
        attendance_status="무단불참",
        training_hours=0,
        confirmed_by="확인자",
    )
    db.add_all([person, record])
    db.flush()
    from user.app.models.postpoment import Postponement

    db.add(Postponement(
        person_id=person.military_number,
        type="hold",
        reason="법규보류",
        status="approved",
        training_year=2026,
        education_record_id=record.id,
        start_date=date(2026, 5, 1),
        end_date=date(2026, 6, 30),
    ))
    db.commit()

    progress = training_progress(db, person, 1)

    assert progress["absence_recorded"] is False
    assert progress["consecutive_unexcused_absences"] == 0
    assert progress["prosecution_status"] is None
    db.close()


def test_first_round_general_training_absence_only_escalates_round() -> None:
    db = make_session()
    person = Person(
        military_number="26-70100100", name="병사", branch="육군", rank="병장",
        service_year=5, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    db.add(Education(person_id=person.military_number, education_year=5, training_year=2026,
                     training_type="기본훈련", training_round=1,
                     attendance_status="무단불참", confirmed_by="unit-test"))
    db.commit()

    progress = training_progress(db, person, 5)

    assert progress["absence_recorded"] is True
    assert progress["round_escalated"] is True
    assert progress["prosecution_status"] is None
    assert progress["prosecution_risk"] is False
    db.close()


def test_postponed_type_ii_third_round_is_not_a_prosecution_trigger() -> None:
    db = make_session()
    person = Person(
        military_number="26-70100200", name="병사", branch="육군", rank="병장",
        service_year=3, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    db.add_all([
        Education(person_id=person.military_number, education_year=3, training_year=2026,
                  training_type="동원훈련Ⅱ형", training_round=1, attendance_status="연기"),
        Education(person_id=person.military_number, education_year=3, training_year=2026,
                  training_type="동원훈련Ⅱ형", training_round=2, attendance_status="연기"),
        Education(person_id=person.military_number, education_year=3, training_year=2026,
                  training_type="동원훈련Ⅱ형", training_round=3, attendance_status="연기"),
    ])
    db.commit()

    progress = training_progress(db, person, 3)

    assert progress["prosecution_status"] is None
    assert progress["prosecution_risk"] is False
    db.close()


def test_type_ii_training_completed_by_third_round_is_not_prosecuted() -> None:
    db = make_session()
    person = Person(
        military_number="26-70100300", name="병사", branch="육군", rank="병장",
        service_year=3, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    db.add_all([
        Education(person_id=person.military_number, education_year=3, training_year=2026,
                  training_type="동원훈련Ⅱ형", training_round=1, attendance_status="연기"),
        Education(person_id=person.military_number, education_year=3, training_year=2026,
                  training_type="동원훈련Ⅱ형", training_round=2, attendance_status="연기"),
        Education(person_id=person.military_number, education_year=3, training_year=2026,
                  training_type="동원훈련Ⅱ형", training_round=3, attendance_status="참석", training_hours=32),
    ])
    db.commit()

    progress = training_progress(db, person, 3)

    assert progress["prosecution_status"] is None
    db.close()


def test_type_ii_three_consecutive_round_absences_trigger_prosecution() -> None:
    db = make_session()
    person = Person(
        military_number="26-70100310", name="병사", branch="육군", rank="병장",
        service_year=3, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    db.add_all([
        Education(person_id=person.military_number, education_year=3, training_year=2026,
                  training_type="동원훈련Ⅱ형", training_round=round_number,
                  attendance_status="무단불참", confirmed_by="unit-test")
        for round_number in (1, 2, 3)
    ])
    db.commit()

    progress = training_progress(db, person, 3)

    assert progress["prosecution_status"] == "고발대상자"
    assert progress["prosecution_reason"] == "동원훈련Ⅱ형 3차 무단불참"
    db.close()


def test_type_ii_new_year_first_round_absence_is_not_prosecuted_after_prior_completion() -> None:
    db = make_session()
    person = Person(
        military_number="26-70100311", name="병사", branch="육군", rank="병장",
        service_year=2, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    db.add_all([
        Education(person_id=person.military_number, education_year=1, training_year=2025,
                  training_type="동원훈련Ⅱ형", training_round=1, attendance_status="연기"),
        Education(person_id=person.military_number, education_year=1, training_year=2025,
                  training_type="동원훈련Ⅱ형", training_round=2, attendance_status="연기"),
        Education(person_id=person.military_number, education_year=1, training_year=2025,
                  training_type="동원훈련Ⅱ형", training_round=3, attendance_status="참석",
                  training_hours=32),
        Education(person_id=person.military_number, education_year=2, training_year=2026,
                  training_type="동원훈련Ⅱ형", training_round=1,
                  attendance_status="무단불참", confirmed_by="unit-test"),
    ])
    db.commit()

    progress = training_progress(db, person, 2)

    assert progress["prosecution_status"] is None
    assert progress["prosecution_risk"] is False
    db.close()


def test_absences_in_earlier_years_do_not_create_a_later_year_prosecution_trigger() -> None:
    db = make_session()
    person = Person(
        military_number="26-70100400", name="병사", branch="육군", rank="병장",
        service_year=3, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    db.add_all([
        Education(person_id=person.military_number, education_year=1, training_year=2024,
                  training_type="기본훈련", training_round=2, attendance_status="무단불참", confirmed_by="unit-test"),
        Education(person_id=person.military_number, education_year=2, training_year=2025,
                  training_type="기본훈련", training_round=1, attendance_status="무단불참", confirmed_by="unit-test"),
    ])
    db.commit()

    progress = training_progress(db, person, 3)

    assert progress["consecutive_unexcused_absences"] == 2
    assert progress["absence_recorded"] is False
    assert progress["prosecution_status"] is None
    assert progress["prosecution_risk"] is False
    db.close()


@pytest.mark.parametrize(
    "training_type",
    ["기본훈련", "작계훈련(전·후반기)", "학생예비군"],
)
def test_third_round_unexcused_absence_prosecutes_for_each_training_type(training_type: str) -> None:
    db = make_session()
    person = Person(
        military_number=f"26-70200{len(training_type):03d}",
        name="예비군",
        branch="육군",
        rank="병장",
        service_year=1,
        position="소총수",
        mobilization_status="학생예비군" if training_type == "학생예비군" else "동원미지정",
        status="active",
    )
    db.add(person)
    db.add(Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        training_type=training_type,
        training_round=3,
        attendance_status="무단불참",
        training_hours=0,
        confirmed_by="unit-test",
    ))
    db.commit()

    progress = training_progress(db, person, 1)

    assert progress["absence_recorded"] is True
    assert progress["prosecution_status"] == "고발대상자"
    assert progress["prosecution_reason"] == f"{training_type} 3차 무단불참"
    db.close()


def test_counted_hours_satisfy_round_even_when_status_is_attended() -> None:
    db = make_session()
    person = Person(
        military_number="26-70200001", name="예비군", branch="육군", rank="병장",
        service_year=5, position="소총수", mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.add_all([
        Education(person_id=person.military_number, education_year=5, training_year=2026,
                  training_type="기본훈련", training_round=3, attendance_status="참석",
                  training_hours=8),
        Education(person_id=person.military_number, education_year=5, training_year=2026,
                  training_type="기본훈련", training_round=3, attendance_status="무단불참",
                  training_hours=0),
    ])
    db.commit()

    progress = training_progress(db, person, 5)

    assert progress["completed_hours"] == 8
    assert progress["prosecution_status"] is None
    assert progress["prosecution_risk"] is False
    db.close()
