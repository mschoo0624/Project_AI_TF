"""Small shared personnel and derived-training fixtures."""

from user.app.models.person import Person
from user.app.models.training_recalculation import TrainingYearResult


def add_person(db, number, year=1):
    person = Person(military_number=number, name=number, branch="육군", rank="병장",
                    service_year=year, mobilization_status="동원미지정", status="active")
    db.add(person)
    db.flush()
    return person


def add_result(db, person, year=1, **values):
    result = TrainingYearResult(person_id=person.military_number, service_year=year,
                                training_type="동원훈련Ⅱ형", required_hours=32, **values)
    db.add(result)
    return result
