import pytest


@pytest.fixture(autouse=True)
def isolated_shared_stores(tmp_path, monkeypatch):
    """Worklog and classifier stores default to the real business DB; keep tests off it."""
    monkeypatch.setenv('WORKLOG_DB_PATH', str(tmp_path / 'worklog-store.sqlite3'))
    monkeypatch.setenv('CLASSIFIER_DB_PATH', str(tmp_path / 'classifier-store.sqlite3'))
