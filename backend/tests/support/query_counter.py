"""Capture SELECT queries without changing the database session."""

from contextlib import contextmanager
from sqlalchemy import event


@contextmanager
def select_queries(db):
    queries = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            queries.append(statement)

    event.listen(db.bind, "before_cursor_execute", capture)
    try:
        yield queries
    finally:
        event.remove(db.bind, "before_cursor_execute", capture)
