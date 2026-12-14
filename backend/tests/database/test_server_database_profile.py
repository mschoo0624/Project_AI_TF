"""The development launcher selects one DB before application/reload imports."""

from importlib import import_module
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import run_server


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    monkeypatch.setattr(run_server, "BACKEND", tmp_path)
    for filename in run_server.DATABASE_PROFILES.values():
        (tmp_path / filename).write_bytes(b"unchanged database")
    for name in ("DB_PATH", "DATABASE_URL", "CLASSIFIER_DB_PATH", "WORKLOG_DB_PATH",
                 "DB_STARTUP_MODE", "DB_REPAIR_LEGACY_DATA"):
        monkeypatch.setenv(name, "stale-value")
    monkeypatch.setenv("CLASSIFIER_DATA_DIR", "keep-original-pdfs")
    calls = []

    def serve(options):
        calls.append((options, dict(os.environ)))

    monkeypatch.setattr(import_module("uvicorn.main"), "main", serve)
    return tmp_path, calls


@pytest.mark.parametrize("arguments,profile", [
    ([], "debug"), (["--db-profile", "debug"], "debug"),
    (["--db-profile", "demo"], "demo"),
])
def test_profile_overrides_all_stores_before_server_start(launcher, arguments, profile):
    folder, calls = launcher
    run_server.main(arguments)
    options, env = calls[0]
    path = folder / run_server.DATABASE_PROFILES[profile]
    assert options == ["user.app.main:app", "--app-dir", str(folder),
                       "--host", "127.0.0.1", "--port", "8002"]
    assert env["DATABASE_URL"] == "sqlite:///" + path.as_posix()
    assert {env[name] for name in ("DB_PATH", "CLASSIFIER_DB_PATH", "WORKLOG_DB_PATH")} == {str(path)}
    assert env["DB_STARTUP_MODE"] == "initialize"
    assert env["DB_REPAIR_LEGACY_DATA"] == ("0" if profile == "demo" else "1")
    assert env["CLASSIFIER_DATA_DIR"] == "keep-original-pdfs"
    assert all((folder / name).read_bytes() == b"unchanged database"
               for name in run_server.DATABASE_PROFILES.values())


def test_custom_address_and_uvicorn_reload_options_are_forwarded(launcher):
    folder, calls = launcher
    run_server.main(["--db-profile=demo", "--host", "0.0.0.0", "--port", "8123",
                     "--reload", "--log-level", "debug"])
    assert calls[0][0] == ["user.app.main:app", "--app-dir", str(folder), "--host", "0.0.0.0",
                           "--port", "8123", "--reload", "--log-level", "debug"]


@pytest.mark.parametrize("arguments", [
    ["--db-profile", "unknown"], ["--db-profile", "demo", "--db-profile", "debug"],
])
def test_invalid_or_ambiguous_profile_does_not_start_server(launcher, arguments):
    _, calls = launcher
    with pytest.raises(SystemExit) as error:
        run_server.main(arguments)
    assert error.value.code == 2 and calls == []
    assert os.environ["DATABASE_URL"] == "stale-value"


def test_missing_selected_file_is_not_silently_created(launcher):
    folder, calls = launcher
    path = folder / run_server.DATABASE_PROFILES["demo"]
    path.unlink()
    with pytest.raises(SystemExit) as error:
        run_server.main(["--db-profile", "demo"])
    assert error.value.code == 2 and calls == [] and not path.exists()


@pytest.mark.parametrize("profile", ["debug", "demo"])
def test_fresh_process_imports_all_stores_using_the_selected_database(launcher, profile):
    folder, _ = launcher
    script = """
import importlib, json, sys
from pathlib import Path
import run_server
run_server.BACKEND = Path(sys.argv[1])
def inspect_stores(options):
    from user.app.database import main_db_path
    from classifier_agent.submissions import db_path as classifier_path
    from user.app.worklog.repository import db_path as worklog_path
    assert 'user.app.main' not in sys.modules
    print(json.dumps([str(path()) for path in (main_db_path, classifier_path, worklog_path)]))
importlib.import_module('uvicorn.main').main = inspect_stores
run_server.main(['--db-profile', sys.argv[2]])
"""
    result = subprocess.run([sys.executable, "-B", "-c", script, str(folder), profile],
                            cwd=Path(run_server.__file__).parent, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    expected = folder / run_server.DATABASE_PROFILES[profile]
    assert [Path(value) for value in json.loads(result.stdout.splitlines()[-1])] == [expected] * 3
    assert all((folder / name).read_bytes() == b"unchanged database"
               for name in run_server.DATABASE_PROFILES.values())


def test_script_help_runs_without_importing_application_or_starting_services(tmp_path):
    result = subprocess.run([sys.executable, "-B", str(Path(run_server.__file__)), "--help"],
                            cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "--db-profile" in result.stdout and "debug,demo" in result.stdout
    assert "Database profile:" not in result.stdout
