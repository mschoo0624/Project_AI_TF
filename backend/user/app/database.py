"""SQLite database configuration for the testing phase."""

from __future__ import annotations

import os
import re
from pathlib import Path

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import declarative_base, sessionmaker

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "project_ai_tf.db"
DEFAULT_UNIT_NAME = "온빛누리동대"
DB_PATH = Path(os.getenv("DB_PATH", str(DEFAULT_DB_PATH)))
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DB_PATH}")

engine: Engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def ensure_person_detail_columns(connection: Connection) -> None:
    """Add optional personnel fields without populating or replacing values."""
    existing = {column["name"] for column in inspect(connection).get_columns("person")}
    for name, column_type in {
        "callup_unit": "VARCHAR(100)",
        "assembly_time": "VARCHAR(100)",
        "response_time": "VARCHAR(100)",
        "address": "VARCHAR(255)",
        "driver_license_class": "VARCHAR(4)",
    }.items():
        if name not in existing:
            connection.execute(text(f"ALTER TABLE person ADD COLUMN {name} {column_type}"))


def ensure_formation_category_columns(connection: Connection) -> None:
    """Add squad category and saved cadre priority columns; existing rows stay NULL (미지정)."""
    squad_columns = {column["name"] for column in inspect(connection).get_columns("squad")}
    if "category" not in squad_columns:
        connection.execute(text("ALTER TABLE squad ADD COLUMN category VARCHAR(16)"))
    node_columns = {column["name"] for column in inspect(connection).get_columns("organization_node")}
    if "cadre_priority" not in node_columns:
        connection.execute(text("ALTER TABLE organization_node ADD COLUMN cadre_priority VARCHAR(64)"))
    if "ranking_rules" not in node_columns:
        connection.execute(text("ALTER TABLE organization_node ADD COLUMN ranking_rules TEXT"))


def backup_before_ranking_rules_migration(bind: Engine) -> Path | None:
    """Online-backup a file DB once, right before the ranking_rules column is added.

    Returns the backup path, or None when no migration is needed (new DB, column present,
    or an in-memory DB). Any backup failure stops startup before the schema changes.
    """
    import logging
    import sqlite3
    from datetime import datetime

    if bind.url.get_backend_name() != "sqlite":
        return None
    database = bind.url.database
    if not database or database == ":memory:":
        return None
    inspector = inspect(bind)
    if "organization_node" not in inspector.get_table_names():
        return None
    if "ranking_rules" in {column["name"] for column in inspector.get_columns("organization_node")}:
        return None
    source_path = Path(database)
    target = source_path.with_name(f"{source_path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}")
    try:
        with sqlite3.connect(str(source_path)) as source, sqlite3.connect(str(target)) as copy:
            source.backup(copy)
    except Exception as error:
        raise RuntimeError(
            f"순위 기준 컬럼 추가 전 DB 백업에 실패했습니다 ({target}). 서버 시작을 중단합니다: {error}"
        ) from error
    logging.getLogger(__name__).warning("ranking_rules migration: backed up %s to %s", source_path, target)
    return target


def main_db_path() -> Path:
    """File behind the business engine; the worklog and classifier stores share it."""
    if engine.url.get_backend_name() != "sqlite" or not engine.url.database or engine.url.database == ":memory:":
        raise RuntimeError("Shared stores need a file-based SQLite DATABASE_URL")
    return Path(engine.url.database)


def ensure_training_complaint_columns(connection: Connection) -> None:
    """Add recorded complaint facts without inferring values for existing rows."""
    additions = {
        "training_schedule": {"location": "VARCHAR(200)"},
        "training_notification": {
            "delivered_at": "DATETIME", "recipient": "VARCHAR(200)",
            "deliverer": "VARCHAR(200)",
        },
        "education": {"absence_reason": "TEXT"},
    }
    for table, columns in additions.items():
        existing = {column["name"] for column in inspect(connection).get_columns(table)}
        for name, column_type in columns.items():
            if name not in existing:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {column_type}"))


def ensure_prosecution_document_schema(bind: Engine) -> None:
    """Allow unlinked drafts while preserving saved documents and child records.

    SQLite needs a table rebuild to remove NOT NULL. Disable foreign keys only
    on this migration connection, outside its transaction, so dropping the old
    table cannot cascade into saved attachments. Preserve the original schema,
    indexes and triggers, and roll back if rebuilding introduces an FK error.
    """
    with bind.connect() as connection:
        columns = {column['name']: column for column in inspect(connection).get_columns('prosecution_document')}
        if columns['person_id']['nullable'] and {'mode', 'unit_code'} <= columns.keys():
            return
        foreign_keys = connection.exec_driver_sql('PRAGMA foreign_keys').scalar_one()
        connection.commit()
        try:
            connection.exec_driver_sql('PRAGMA foreign_keys=OFF')
            connection.commit()
            # Explicit BEGIN makes SQLite DDL transactional even with legacy
            # sqlite3 transaction control, and serializes simultaneous startups.
            connection.exec_driver_sql('BEGIN IMMEDIATE')
            previous_violations = set(connection.exec_driver_sql('PRAGMA foreign_key_check').all())
            columns = {column['name']: column for column in inspect(connection).get_columns('prosecution_document')}
            if 'unit_code' not in columns:
                connection.exec_driver_sql('ALTER TABLE prosecution_document ADD COLUMN unit_code VARCHAR(20)')
            if 'mode' not in columns:
                connection.exec_driver_sql("ALTER TABLE prosecution_document ADD COLUMN mode VARCHAR(20) NOT NULL DEFAULT 'linked'")
            if not columns['person_id']['nullable']:
                original_sql = connection.exec_driver_sql(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='prosecution_document'",
                ).scalar_one()
                auxiliaries = connection.exec_driver_sql(
                    "SELECT sql FROM sqlite_master WHERE tbl_name='prosecution_document' "
                    "AND type IN ('index', 'trigger') AND sql IS NOT NULL ORDER BY type, name",
                ).scalars().all()
                declaration, changes = re.subn(
                    r'((?:\bperson_id\b|"person_id"|`person_id`|\[person_id\])\s+[^,]*?)\s+NOT\s+NULL\b',
                    r'\1', original_sql[original_sql.index('('):], count=1, flags=re.IGNORECASE,
                )
                if changes != 1:
                    raise RuntimeError('고발장 대상자 열의 기존 정의를 확인할 수 없습니다.')
                connection.exec_driver_sql('CREATE TABLE prosecution_document_rebuild ' + declaration)
                quote = connection.dialect.identifier_preparer.quote_identifier
                names = ', '.join(quote(column['name']) for column in inspect(connection).get_columns('prosecution_document'))
                connection.exec_driver_sql(
                    f'INSERT INTO prosecution_document_rebuild ({names}) SELECT {names} FROM prosecution_document',
                )
                connection.exec_driver_sql('DROP TABLE prosecution_document')
                connection.exec_driver_sql('ALTER TABLE prosecution_document_rebuild RENAME TO prosecution_document')
                for statement in auxiliaries:
                    connection.exec_driver_sql(statement)
            if set(connection.exec_driver_sql('PRAGMA foreign_key_check').all()) - previous_violations:
                raise RuntimeError('고발장 마이그레이션의 참조 무결성 검사에 실패했습니다.')
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.exec_driver_sql(f'PRAGMA foreign_keys={int(foreign_keys)}')
            connection.commit()


def init_db(*, repair_legacy_data: bool = True, bind: Engine | None = None) -> None:
    """Migrate the schema and policies, optionally repairing legacy business data.

    Prepared databases can disable repairs to preserve personnel, assignments,
    unit settings and hierarchy. New-column compatibility conversions still run.
    """
    from user.app import models  # noqa: F401

    bind = bind if bind is not None else engine
    backup_before_ranking_rules_migration(bind)
    Base.metadata.create_all(bind=bind)
    ensure_prosecution_document_schema(bind)

    person_columns = {column["name"] for column in inspect(bind).get_columns("person")}
    user_columns = {column["name"] for column in inspect(bind).get_columns("app_user")}
    education_columns = {column["name"] for column in inspect(bind).get_columns("education")}
    annual_status_columns = {column["name"] for column in inspect(bind).get_columns("annual_status")}
    audit_log_columns = {column["name"] for column in inspect(bind).get_columns("audit_log")}
    postponement_columns = {
        column["name"] for column in inspect(bind).get_columns("postponement")
    }
    audit_columns = {column["name"] for column in inspect(bind).get_columns("audit_log")}
    copilot_message_columns = {column["name"] for column in inspect(bind).get_columns("copilot_message")}
    transfer_intake_columns = {
        column["name"] for column in inspect(bind).get_columns("transfer_intake")
    }
    training_schedule_columns = {
        column["name"] for column in inspect(bind).get_columns("training_schedule")
    }
    training_batch_columns = {
        column["name"]: column for column in inspect(bind).get_columns("training_result_batch")
    }
    travel_columns = {column["name"] for column in inspect(bind).get_columns("travel_record")}
    with bind.begin() as connection:
        ensure_person_detail_columns(connection)
        ensure_formation_category_columns(connection)
        ensure_training_complaint_columns(connection)
        _rename_default_unit(connection)
        if repair_legacy_data:
            from user.app.services.prosecution_defaults import seed_unit_settings
            seed_unit_settings(connection)
        if "departure_date" in travel_columns:
            for column, ddl in (
                ("kind", "VARCHAR(10) NOT NULL DEFAULT 'stay'"),
                ("source", "VARCHAR(20) NOT NULL DEFAULT '수동입력'"),
                ("role", "VARCHAR(20) NOT NULL DEFAULT ''"),
                ("organization", "VARCHAR(100) NOT NULL DEFAULT ''"),
                ("intl_confirmed", "BOOLEAN NOT NULL DEFAULT 0"),
                ("doc_confirmed", "BOOLEAN NOT NULL DEFAULT 0"),
                ("doc_memo", "VARCHAR(200) NOT NULL DEFAULT ''"),
                ("dual_national", "BOOLEAN NOT NULL DEFAULT 0"),
                ("mma_checked", "BOOLEAN NOT NULL DEFAULT 0"),
            ):
                if column not in travel_columns:
                    connection.execute(text(f"ALTER TABLE travel_record ADD COLUMN {column} {ddl}"))
        if "is_active" not in user_columns:
            connection.execute(text("ALTER TABLE app_user ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1"))
        if "unit_code" not in user_columns:
            connection.execute(text("ALTER TABLE app_user ADD COLUMN unit_code VARCHAR(20) NOT NULL DEFAULT ''"))
        if "position" not in user_columns:
            connection.execute(text("ALTER TABLE app_user ADD COLUMN position VARCHAR(20) NOT NULL DEFAULT ''"))
        if "service_number" not in user_columns:
            connection.execute(text("ALTER TABLE app_user ADD COLUMN service_number VARCHAR(20) NOT NULL DEFAULT ''"))
        if "version" not in training_schedule_columns:
            connection.execute(text("ALTER TABLE training_schedule ADD COLUMN version INTEGER NOT NULL DEFAULT 1"))
        if "demo_early_save_enabled" not in training_schedule_columns:
            connection.execute(text(
                "ALTER TABLE training_schedule ADD COLUMN demo_early_save_enabled BOOLEAN NOT NULL DEFAULT 0"
            ))
        if "demo_early_save_used" not in training_schedule_columns:
            connection.execute(text(
                "ALTER TABLE training_schedule ADD COLUMN demo_early_save_used BOOLEAN NOT NULL DEFAULT 0"
            ))
        if training_batch_columns and not training_batch_columns["user_id"]["nullable"]:
            connection.execute(text("""
                CREATE TABLE training_result_batch_rebuild (
                    idempotency_key VARCHAR(128) NOT NULL PRIMARY KEY,
                    user_id INTEGER NULL,
                    request_hash VARCHAR(64) NOT NULL,
                    response_data TEXT NOT NULL,
                    created_at DATETIME NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES app_user(id)
                )
            """))
            connection.execute(text("""
                INSERT INTO training_result_batch_rebuild
                    (idempotency_key, user_id, request_hash, response_data, created_at)
                SELECT idempotency_key, user_id, request_hash, response_data, created_at
                FROM training_result_batch
            """))
            connection.execute(text("DROP TABLE training_result_batch"))
            connection.execute(text(
                "ALTER TABLE training_result_batch_rebuild RENAME TO training_result_batch"
            ))
        for status_key in ("이수", "completed", "참석", "attended"):
            connection.execute(text("""
                INSERT OR IGNORE INTO training_status_policy (
                    status_key, counts_hours, credits_hours, advances_round,
                    confirmed_absence, enabled, prosecution_kind
                ) VALUES (:status_key, 1, 0, 0, 0, 1, NULL)
            """), {"status_key": status_key})
        for status_key in ("무단불참", "무단_불참", "unexcused_absence"):
            connection.execute(text("""
                INSERT OR IGNORE INTO training_status_policy (
                    status_key, counts_hours, credits_hours, advances_round,
                    confirmed_absence, enabled, prosecution_kind
                ) VALUES (:status_key, 0, 0, 1, 1, 1, 'type_i_or_round_3')
            """), {"status_key": status_key})
        for status_key in ("연기", "postponed", "보류", "round_hold", "훈련 예정", "scheduled", "overdue"):
            connection.execute(text("""
                INSERT OR IGNORE INTO training_status_policy (
                    status_key, counts_hours, credits_hours, advances_round,
                    confirmed_absence, enabled, prosecution_kind
                ) VALUES (:status_key, 0, 0, 0, 0, 1, NULL)
            """), {"status_key": status_key})
        early_dismissal_counts_hours = os.getenv(
            "EARLY_DISMISSAL_COUNTS_HOURS", "true"
        ).lower() in {"1", "true", "yes"}
        connection.execute(text("""
            INSERT OR IGNORE INTO training_status_policy (
                status_key, counts_hours, credits_hours, advances_round,
                confirmed_absence, enabled, prosecution_kind
            ) VALUES ('조기퇴소', :counts_hours, 0, 0, 0, 1, NULL)
        """), {"counts_hours": int(early_dismissal_counts_hours)})
        connection.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS annual_status (
                    person_id VARCHAR(50) NOT NULL,
                    service_year INTEGER NOT NULL,
                    mobilization_status VARCHAR(20) NOT NULL,
                    PRIMARY KEY (person_id, service_year),
                    FOREIGN KEY (person_id) REFERENCES person(military_number)
                )
                """
            )
        )
        if repair_legacy_data:
            _repair_legacy_assignments(connection)
        if "branch" not in person_columns:
            connection.execute(
                text("ALTER TABLE person ADD COLUMN branch VARCHAR(50) NOT NULL DEFAULT '육군'")
            )
        if "service_year" not in person_columns:
            connection.execute(
                text("ALTER TABLE person ADD COLUMN service_year INTEGER")
            )
        if "discharge_date" not in person_columns:
            connection.execute(text("ALTER TABLE person ADD COLUMN discharge_date DATE"))
        if "callup_release_date" not in person_columns:
            connection.execute(text("ALTER TABLE person ADD COLUMN callup_release_date DATE"))
        if "position" not in person_columns:
            connection.execute(
                text("ALTER TABLE person ADD COLUMN position VARCHAR(50)")
            )
        if "origin_type" not in person_columns:
            connection.execute(
                text("ALTER TABLE person ADD COLUMN origin_type VARCHAR(50)")
            )
        if "registration_type" not in person_columns:
            connection.execute(
                text("ALTER TABLE person ADD COLUMN registration_type VARCHAR(50)")
            )
        if "mobilization_status" not in person_columns:
            connection.execute(
                text("ALTER TABLE person ADD COLUMN mobilization_status VARCHAR(20)")
            )
        if "is_test_data" not in person_columns:
            connection.execute(text("ALTER TABLE person ADD COLUMN is_test_data BOOLEAN NOT NULL DEFAULT 0"))
            # Legacy fixtures were identified only by the TEST-0001..TEST-0120 key format.
            connection.execute(text(
                "UPDATE person SET is_test_data = 1 WHERE military_number GLOB 'TEST-[0-9][0-9][0-9][0-9]'"
            ))
        if "training_year" not in education_columns:
            connection.execute(text("ALTER TABLE education ADD COLUMN training_year INTEGER"))
        if "scheduled_date" not in education_columns:
            connection.execute(text("ALTER TABLE education ADD COLUMN scheduled_date DATE"))
        if "schedule_id" not in education_columns:
            connection.execute(
                text(
                    "ALTER TABLE education ADD COLUMN schedule_id INTEGER "
                    "REFERENCES training_schedule(id)"
                )
            )
        connection.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_education_schedule_person "
            "ON education(schedule_id, person_id) WHERE schedule_id IS NOT NULL"
        ))
        if "version" not in education_columns:
            connection.execute(text("ALTER TABLE education ADD COLUMN version INTEGER NOT NULL DEFAULT 1"))
        if "source_kind" not in education_columns:
            connection.execute(text("ALTER TABLE education ADD COLUMN source_kind VARCHAR(20) NOT NULL DEFAULT 'attendance'"))
        if "confirmed_by" not in education_columns:
            connection.execute(text("ALTER TABLE education ADD COLUMN confirmed_by VARCHAR(100)"))
        if "confirmed_at" not in education_columns:
            connection.execute(text("ALTER TABLE education ADD COLUMN confirmed_at DATETIME"))
        if "semester_completed" not in annual_status_columns:
            connection.execute(text("ALTER TABLE annual_status ADD COLUMN semester_completed BOOLEAN"))
        if "actor_label" not in audit_log_columns:
            connection.execute(text("ALTER TABLE audit_log ADD COLUMN actor_label VARCHAR(100) NOT NULL DEFAULT '미인증 요청'"))
        if "entity_key" not in audit_log_columns:
            connection.execute(text("ALTER TABLE audit_log ADD COLUMN entity_key VARCHAR(100)"))
        if "before_data" not in audit_log_columns:
            connection.execute(text("ALTER TABLE audit_log ADD COLUMN before_data TEXT"))
        if "after_data" not in audit_log_columns:
            connection.execute(text("ALTER TABLE audit_log ADD COLUMN after_data TEXT"))
        if "created_at" not in audit_log_columns:
            connection.execute(text("ALTER TABLE audit_log ADD COLUMN created_at DATETIME"))
        if repair_legacy_data:
            connection.execute(text("UPDATE audit_log SET created_at = CURRENT_TIMESTAMP WHERE created_at IS NULL"))
        if "training_type" not in education_columns:
            connection.execute(
                text(
                    "ALTER TABLE education ADD COLUMN training_type VARCHAR(50) "
                    "NOT NULL DEFAULT '기본훈련'"
                )
            )
        if "training_round" not in education_columns:
            connection.execute(
                text("ALTER TABLE education ADD COLUMN training_round INTEGER NOT NULL DEFAULT 1")
            )
        if "attendance_status" not in education_columns:
            connection.execute(
                text("ALTER TABLE education ADD COLUMN attendance_status VARCHAR(20) NOT NULL DEFAULT 'completed'")
            )
        if "category" not in postponement_columns:
            connection.execute(text("ALTER TABLE postponement ADD COLUMN category VARCHAR(50)"))
        if "training_year" not in postponement_columns:
            connection.execute(text("ALTER TABLE postponement ADD COLUMN training_year INTEGER"))
        if "source_file" not in postponement_columns:
            connection.execute(text("ALTER TABLE postponement ADD COLUMN source_file VARCHAR(255)"))
        if "classifier_submission_id" not in postponement_columns:
            connection.execute(text("ALTER TABLE postponement ADD COLUMN classifier_submission_id VARCHAR(64)"))
        if "approved_at" not in postponement_columns:
            connection.execute(text("ALTER TABLE postponement ADD COLUMN approved_at DATETIME"))
        for column, column_type in (("source", "VARCHAR(50)"),
                                    ("trace_id", "VARCHAR(32)"), ("summary", "TEXT"), ("detail", "TEXT")):
            if column not in audit_columns:
                connection.execute(text(f"ALTER TABLE audit_log ADD COLUMN {column} {column_type}"))
        for column, column_type in (("undone_at", "DATETIME"), ("undone_summary", "TEXT")):
            if column not in copilot_message_columns:
                connection.execute(text(f"ALTER TABLE copilot_message ADD COLUMN {column} {column_type}"))
        if "education_record_id" not in postponement_columns:
            connection.execute(text("ALTER TABLE postponement ADD COLUMN education_record_id INTEGER"))
        if "start_date" not in postponement_columns:
            connection.execute(text("ALTER TABLE postponement ADD COLUMN start_date DATE"))
        if "end_date" not in postponement_columns:
            connection.execute(text("ALTER TABLE postponement ADD COLUMN end_date DATE"))
        if "credited_hours" not in postponement_columns:
            connection.execute(text("ALTER TABLE postponement ADD COLUMN credited_hours INTEGER"))
        if "resolution_reported_at" not in postponement_columns:
            connection.execute(text("ALTER TABLE postponement ADD COLUMN resolution_reported_at DATETIME"))
        if "hold_ended_recalculated_at" not in postponement_columns:
            connection.execute(text("ALTER TABLE postponement ADD COLUMN hold_ended_recalculated_at DATETIME"))
        if "decided_by" not in postponement_columns:
            connection.execute(text("ALTER TABLE postponement ADD COLUMN decided_by VARCHAR(100)"))
        if "carryovers" not in transfer_intake_columns:
            connection.execute(text("ALTER TABLE transfer_intake ADD COLUMN carryovers JSON NOT NULL DEFAULT '[]'"))
        carryover_columns = {
            column["name"] for column in inspect(bind).get_columns("training_carryover")
        }
        if "imported_hours" not in carryover_columns:
            connection.execute(text("ALTER TABLE training_carryover ADD COLUMN imported_hours INTEGER NOT NULL DEFAULT 0"))
        if repair_legacy_data:
            # Fixture blanks represent unknown facts and must remain blank on restart.
            connection.execute(text("UPDATE person SET service_year = 1 WHERE service_year IS NULL AND is_test_data = 0"))
            connection.execute(text("UPDATE person SET position = '보충' WHERE position IS NULL AND is_test_data = 0"))
            _ensure_squad_based_hierarchy(connection)

    from user.app.database_setup import prepare_shared_tables
    prepare_shared_tables(bind)


def _rename_default_unit(connection: Connection) -> None:
    """Keep the existing hierarchy and the exact unit names used by assignment in sync."""
    old_name = "삼각동대"
    renamed = connection.execute(text("""
        UPDATE organization_node SET name = :new
        WHERE kind = 'root' AND name = :old
    """), {"old": old_name, "new": DEFAULT_UNIT_NAME})
    if not renamed.rowcount:
        return

    connection.execute(text("UPDATE person SET unit = :new WHERE unit = :old"),
                       {"old": old_name, "new": DEFAULT_UNIT_NAME})
    for suffix in ("", " 및 관할 작계지역"):
        connection.execute(text("UPDATE training_schedule SET location = :new WHERE location = :old"),
                           {"old": old_name + suffix, "new": DEFAULT_UNIT_NAME + suffix})


def _repair_legacy_assignments(connection: Connection) -> None:
    """Normalize mixed starter squads only before an editable hierarchy exists."""
    mixed_squad_count = connection.execute(
        text(
            """
            SELECT COUNT(*) FROM (
                SELECT squad_id
                FROM person
                WHERE squad_id IS NOT NULL
                GROUP BY squad_id
                HAVING COUNT(DISTINCT branch || ':' || CASE
                    WHEN rank IN ('이병', '일병', '상병', '병장') THEN '병사'
                    WHEN rank IN ('하사', '중사', '상사', '원사') THEN '부사관'
                    WHEN rank IN ('소위', '중위', '대위', '소령', '중령', '대령') THEN '장교'
                    ELSE '기타'
                END) > 1
            )
            """
        )
    ).scalar_one()
    # The original regrouping was a one-time legacy normalization. Running
    # it again after an editable hierarchy exists can assign people to
    # obsolete numeric squad IDs, so never run it against the new tree.
    if mixed_squad_count and connection.execute(
        text("SELECT COUNT(*) FROM organization_node")
    ).scalar_one() == 0:
        connection.execute(
            text(
                """
                WITH categorized AS (
                    SELECT military_number, branch,
                        CASE
                            WHEN rank IN ('이병', '일병', '상병', '병장') THEN '병사'
                            WHEN rank IN ('하사', '중사', '상사', '원사') THEN '부사관'
                            WHEN rank IN ('소위', '중위', '대위', '소령', '중령', '대령') THEN '장교'
                            ELSE '기타'
                        END AS category
                    FROM person
                    WHERE squad_id IS NOT NULL
                ), group_squads AS (
                    SELECT branch, category,
                        DENSE_RANK() OVER (ORDER BY branch, category) AS squad_id
                    FROM categorized
                    GROUP BY branch, category
                )
                UPDATE person
                SET squad_id = (
                    SELECT group_squads.squad_id
                    FROM categorized
                    JOIN group_squads
                      ON group_squads.branch = categorized.branch
                     AND group_squads.category = categorized.category
                    WHERE categorized.military_number = person.military_number
                )
                WHERE squad_id IS NOT NULL
                """
            )
        )
        connection.execute(
            text(
                """
                UPDATE assignment
                SET squad_id = (
                    SELECT person.squad_id
                    FROM person
                    WHERE person.military_number = assignment.person_id
                )
                WHERE person_id IN (SELECT military_number FROM person WHERE squad_id IS NOT NULL)
                """
            )
        )


def _ensure_squad_based_hierarchy(connection) -> None:
    """Initialize squad capacities and remove the old parked starter squads.

    This runs in init_db's transaction. People remain in the database; anyone
    assigned to the obsolete starter squads becomes unassigned. Assignment
    rows referring to deleted squads are removed to keep foreign keys valid.
    """
    from user.app.models.squad import DEFAULT_SQUAD_CAPACITY

    roots = connection.execute(text("""
        SELECT id, name FROM organization_node WHERE kind = 'root' ORDER BY id
    """)).mappings().all()
    created_root = not roots
    if not roots:
        root_id = connection.execute(text("""
            INSERT INTO organization_node (parent_id, kind, name, squad_id, planned_strength)
            VALUES (NULL, 'root', :name, NULL, NULL) RETURNING id
        """), {"name": DEFAULT_UNIT_NAME}).scalar_one()
    else:
        root_id = roots[0]['id']

    nodes = connection.execute(text("""
        SELECT id, parent_id, kind, name, squad_id
        FROM organization_node ORDER BY id
    """)).mappings().all()
    parked = [n for n in nodes if n['kind'] == 'company'
              and n['name'] == '기존 분대 (미배치)' and n['parent_id'] == root_id]
    obsolete_ids: set[int] = set()
    obsolete_node_ids: set[int] = set()
    parked_ids: list[int] = []
    if parked:
        for group in parked:
            children = [n for n in nodes if n['parent_id'] == group['id']]
            if any(n['kind'] != 'squad' or n['squad_id'] is None for n in children):
                raise RuntimeError('기존 분대 아래에 사용자 정의 하위 단위가 있습니다. 자동 삭제를 중단합니다.')
            parked_ids.append(group['id'])
            obsolete_ids.update(n['squad_id'] for n in children)
            obsolete_node_ids.update(n['id'] for n in children)
    else:
        # Also repair the older, untouched 20-squad root, but never classify an
        # edited hierarchy as legacy merely because it contains a numbered squad.
        nonroot = [n for n in nodes if n['kind'] != 'root']
        untouched = (
            len(roots) == 1 and roots[0]['name'] == '편제'
            and len(nonroot) == 20
            and {n['squad_id'] for n in nonroot} == set(range(1, 21))
            and all(n['kind'] == 'squad' and n['parent_id'] == root_id for n in nonroot)
        )
        if untouched:
            obsolete_ids = set(range(1, 21))
            obsolete_node_ids = {n['id'] for n in nonroot}

    # The original DB can have the starter 20 squads without *any* organization
    # nodes yet. Identify this case by all 20 original IDs and their exact names.
    # Never delete a customized squad merely because its ID is low.
    if not parked and not obsolete_ids and all(n['kind'] == 'root' for n in nodes):
        standalone_squads = connection.execute(text("""
            SELECT id, name FROM squad ORDER BY id
        """)).mappings().all()
        if len(standalone_squads) == 20 and all(
            unit['id'] == number and unit['name'] == f'{number}분대'
            for number, unit in enumerate(standalone_squads, start=1)
        ):
            obsolete_ids = set(range(1, 21))

    # Formation no longer owns designation values; releasing legacy squads only unassigns.
    for squad_id in sorted(obsolete_ids):
        connection.execute(text('UPDATE person SET squad_id = NULL WHERE squad_id = :sid'), {'sid': squad_id})
        connection.execute(text('DELETE FROM assignment WHERE squad_id = :sid'), {'sid': squad_id})
    for node_id in sorted(obsolete_node_ids):
        connection.execute(text('DELETE FROM organization_node WHERE id = :nid'), {'nid': node_id})
    for group_id in parked_ids:
        connection.execute(text('DELETE FROM organization_node WHERE id = :gid'), {'gid': group_id})
    for squad_id in sorted(obsolete_ids):
        connection.execute(text('DELETE FROM squad WHERE id = :sid'), {'sid': squad_id})

    remaining = connection.execute(text("""
        SELECT id FROM organization_node WHERE kind != 'root' LIMIT 1
    """)).first()
    # The initial demonstration layout is created only for an empty hierarchy;
    # adding or removing units later must never be undone on restart.
    if not remaining and (created_root or bool(obsolete_ids)
                          or (len(roots) == 1 and roots[0]['name'] == '편제')):
        if len(roots) == 1 and roots[0]['name'] == '편제':
            connection.execute(text("""
                UPDATE organization_node SET name = :name WHERE id = :rid
            """), {'rid': root_id, 'name': DEFAULT_UNIT_NAME})
        for platoon_number in range(1, 4):
            platoon_id = connection.execute(text("""
                INSERT INTO organization_node (parent_id, kind, name, squad_id, planned_strength)
                VALUES (:parent, 'platoon', :name, NULL, NULL) RETURNING id
            """), {'parent': root_id, 'name': f'{platoon_number}소대'}).scalar_one()
            for squad_number in range(1, 5):
                squad_id = connection.execute(text("""
                    INSERT INTO squad (name, description)
                    VALUES (:name, :description) RETURNING id
                """), {'name': f'{platoon_number}소대 {squad_number}분대',
                       'description': '기본 편제'}).scalar_one()
                connection.execute(text("""
                    INSERT INTO organization_node
                        (parent_id, kind, name, squad_id, planned_strength)
                    VALUES (:parent, 'squad', :name, :squad, :capacity)
                """), {'parent': platoon_id, 'name': f'{squad_number}분대', 'squad': squad_id,
                       'capacity': DEFAULT_SQUAD_CAPACITY})
    # Quota belongs to a squad. Platoon/root quotas are derived, not stored
    # independently, so a newly added or removed squad changes the total.
    connection.execute(text("""UPDATE organization_node SET planned_strength = :capacity
                               WHERE kind = 'squad' AND planned_strength IS NULL"""),
                       {"capacity": DEFAULT_SQUAD_CAPACITY})
    connection.execute(text("UPDATE organization_node SET planned_strength = NULL WHERE kind != 'squad'"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
