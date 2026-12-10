"""Revert designation values written by the retired assign-sets-동원지정 logic.

Formation no longer changes designation or training. This one-off migration restores
the values the old assignment logic overwrote, using the FormationDesignation
snapshots it left behind. A value is only restored while it still holds the
동원지정 written by assignment and no later manual edit touched that person's
designation; every other case is skipped and listed for review.

    python revert_formation_designations.py --db C:\\path\\to\\copy.db            (dry run)
    python revert_formation_designations.py --db C:\\path\\to\\copy.db --apply
    python revert_formation_designations.py --db ...\\project_ai_tf.db --apply --allow-live BACKUP

The live database is refused unless --allow-live points at a verified backup taken
outside the repository (backend stopped first).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import text

from db_safety import bind_app_engine, count_diff, resolve_target, table_counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, required=True, help="Database to inspect or modify")
    parser.add_argument("--apply", action="store_true",
                        help="Write the restorable changes (default: dry run, nothing written)")
    parser.add_argument("--allow-live", type=Path, default=None, metavar="BACKUP",
                        help="Required for the live DB: a verified backup outside the repository")
    args = parser.parse_args()
    path, live = resolve_target(args.db, args.allow_live)
    bind_app_engine(path)

    from sqlalchemy.orm import Session
    from user.app.database import engine, init_db
    from user.app.services.formation_designation import revert_formation_designations

    init_db()
    label = "designation revert (live)" if live else "designation revert (copy)"
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        connection.commit()
        before = table_counts(connection)
        connection.exec_driver_sql("BEGIN EXCLUSIVE")
        with Session(bind=connection) as db:
            report = revert_formation_designations(db, apply=args.apply, actor_label=label)
            if db.execute(text("PRAGMA foreign_key_check")).all():
                raise SystemExit("Foreign-key verification failed; transaction rolled back.")
            if args.apply:
                db.commit()
            else:
                db.rollback()
        connection.commit()
        after = table_counts(connection)
    engine.dispose()
    print(f"DB: {path}\nMode: {'apply' if args.apply else 'dry run'}")
    print(json.dumps(report.as_dict(), ensure_ascii=False, indent=1, default=str))
    print(f"Reverted: {len(report.reverted)} · Unchanged: {len(report.unchanged)}"
          f" · Conflicts (review): {len(report.conflicts)}")
    print(count_diff(before, after))


if __name__ == "__main__":
    main()
