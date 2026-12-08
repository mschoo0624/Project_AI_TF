import pytest


@pytest.fixture(autouse=True)
def isolated_shared_stores(tmp_path, monkeypatch):
    """Worklog and classifier stores default to the real business DB; keep tests off it."""
    monkeypatch.setenv('WORKLOG_DB_PATH', str(tmp_path / 'worklog-store.sqlite3'))
    monkeypatch.setenv('CLASSIFIER_DB_PATH', str(tmp_path / 'classifier-store.sqlite3'))


@pytest.fixture(autouse=True)
def isolated_failure_log(tmp_path, monkeypatch):
    """Failures the tests provoke must not land in the real backend/logs/failures.jsonl."""
    from user.app.services import failure_log

    monkeypatch.setattr(failure_log, 'LOG_PATH', tmp_path / 'failures.jsonl')
