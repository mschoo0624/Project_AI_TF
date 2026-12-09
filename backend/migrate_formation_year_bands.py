"""Inspect an isolated SQLite snapshot before applying formation-year changes."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sqlite3

from user.app.services.formation_year import formation_year_band
from user.app.services.training import is_officer_reservist, training_plan


def inspect_database(path: Path) -> dict[str, object]:
    path = path.resolve(strict=True)
    if not path.is_file():
        raise ValueError(f"Database is not a file: {path}")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ValueError(f"Database integrity check failed: {integrity}")
        people = db.execute(
            """SELECT p.military_number, p.name, p.rank, p.branch, p.position,
                      p.service_year, p.squad_id, s.name AS squad_name
               FROM person AS p LEFT JOIN squad AS s ON s.id = p.squad_id
               ORDER BY p.military_number"""
        ).fetchall()

    assigned_7_plus = []
    squads: dict[int, list[dict[str, object]]] = defaultdict(list)
    cadre_plans: Counter[tuple[str, int, str, str, int]] = Counter()
    years: Counter[str] = Counter()
    for row in people:
        year = row["service_year"]
        band = formation_year_band(year, row["rank"])
        years[band or ("7년차 이상" if year is not None and year >= 7 else "그 외")] += 1
        if year in (5, 6) and is_officer_reservist(row["rank"]):
            plan = training_plan(year, "동원지정", row["branch"], row["rank"], row["position"])
            for item in plan:
                cadre_plans[(row["rank"], year, row["branch"], str(item["name"]), int(item["hours"]))] += 1
        if row["squad_id"] is None:
            continue
        person = {
            "military_number": row["military_number"],
            "name": row["name"],
            "rank": row["rank"],
            "service_year": year,
            "year_band": band,
            "squad_id": row["squad_id"],
            "squad_name": row["squad_name"],
        }
        squads[row["squad_id"]].append(person)
        if year is not None and year >= 7:
            assigned_7_plus.append(person)
    mixed_squads = [
        {"squad_id": squad_id, "squad_name": members[0]["squad_name"], "members": members}
        for squad_id, members in sorted(squads.items())
        if len({member["year_band"] for member in members if member["year_band"] is not None}) > 1
    ]
    return {
        "mode": "dry-run",
        "database": str(path),
        "people": len(people),
        "assigned": sum(len(members) for members in squads.values()),
        "year_counts": dict(years),
        "assigned_7_plus": assigned_7_plus,
        "mixed_band_squads": mixed_squads,
        "cadre_training_after_designation": [
            {"rank": rank, "service_year": year, "branch": branch,
             "training_type": kind, "hours": hours, "people": count}
            for (rank, year, branch, kind, hours), count in sorted(cadre_plans.items())
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="Isolated SQLite snapshot to inspect")
    parser.add_argument("--dry-run", action="store_true", required=True, help="Read only; apply nothing")
    args = parser.parse_args()
    print(json.dumps(inspect_database(args.db), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
