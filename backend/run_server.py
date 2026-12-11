"""Run the development API with an explicit debug or demo database."""

from __future__ import annotations

import argparse
import os
from pathlib import Path


BACKEND = Path(__file__).resolve().parent
DATABASE_PROFILES = {
    "debug": "project_ai_tf.db",
    "demo": "project_ai_tf_demo.db",
}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Additional Uvicorn options, including --reload, are forwarded unchanged.",
        allow_abbrev=False,
    )
    parser.add_argument("--db-profile", choices=DATABASE_PROFILES, action="append",
                        help="Database to use (default: debug). May be supplied only once.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8002)
    args, uvicorn_options = parser.parse_known_args(argv)
    if args.db_profile and len(args.db_profile) != 1:
        parser.error("--db-profile may be supplied only once")
    profile = args.db_profile[0] if args.db_profile else "debug"
    path = BACKEND / DATABASE_PROFILES[profile]
    if not path.is_file():
        parser.error(f"Database file does not exist: {path}")

    # Set every shared-store override before Uvicorn imports the application.
    # Reload workers inherit these values without changing the caller's shell.
    os.environ.update({
        "DB_PATH": str(path),
        "DATABASE_URL": "sqlite:///" + path.as_posix(),
        "CLASSIFIER_DB_PATH": str(path),
        "WORKLOG_DB_PATH": str(path),
        "DB_STARTUP_MODE": "initialize",
        "DB_REPAIR_LEGACY_DATA": "0" if profile == "demo" else "1",
    })
    from uvicorn.main import main as serve

    print(f"Database profile: {profile} ({path})", flush=True)
    serve(["user.app.main:app", "--app-dir", str(BACKEND),
           "--host", args.host, "--port", str(args.port), *uvicorn_options])


if __name__ == "__main__":
    main()
