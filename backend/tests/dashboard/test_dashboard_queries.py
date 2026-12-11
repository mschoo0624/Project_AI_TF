"""Dashboard aggregation query budget and refresh behavior."""


import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from user.app import models
from user.app.services.dashboard import dashboard_counts
from backend.tests.support.query_counter import select_queries
from backend.tests.support.training_data import add_person, add_result


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    models.Person.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def test_dashboard_queries_do_not_grow_per_person_and_refresh_after_changes(db):
    first = add_person(db, "person-0")
    first_result = add_result(db, first, unmet_hours=32)
    db.commit()
    observed = []
    for size in (1, 25):
        if size > 1:
            for index in range(1, size):
                add_result(db, add_person(db, f"person-{index}"), unmet_hours=32)
            db.commit()
        with select_queries(db) as queries:
            summary = dashboard_counts(db)
        dashboard_queries = len(queries)
        assert summary["training_targets"] == size
        assert summary["training_completed"] == 0
        observed.append(dashboard_queries)
    assert observed[0] == observed[1]
    assert observed[1] <= 8

    first_result.counted_hours = 32
    first_result.unmet_hours = 0
    db.commit()
    assert dashboard_counts(db)["training_completed"] == 1
