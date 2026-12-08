"""Unit-owned complaint information and persistent annual document numbering."""
from datetime import date, datetime, timedelta, timezone
import json
import re

from fastapi import Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from user.app.models.prosecution_document import (
    ProsecutionDocument, ProsecutionDocumentCounter, ProsecutionUnitSettings,
)
from user.app.models.user import User
from user.app.services.auth import get_current_user


UNIT_FIELDS = ('commander', 'complainant_address', 'office_phone', 'mobile_phone', 'police')
SERVER_OWNED_FIELDS = frozenset({'number', 'repeat', *UNIT_FIELDS})
KOREA_TIMEZONE = timezone(timedelta(hours=9))


def require_document_actor(actor: User = Depends(get_current_user)) -> User:
    """Require a real account only for complaint routes; other auth stays unchanged."""
    if not isinstance(actor, User) or actor.id is None:
        raise HTTPException(401, '고발장 작성 기능은 로그인 후 이용하세요.')
    if not actor.unit_code or not actor.unit_code.strip():
        raise HTTPException(422, '계정에 부대코드가 등록되어 있지 않습니다.')
    return actor


def seed_unit_settings(connection: Connection) -> None:
    """Initialize only the specified unit, without replacing its edited settings."""
    connection.execute(insert(ProsecutionUnitSettings).values(
        unit_code='1234', commander='김민준', complainant_address='전남광주 북구 설죽로 447',
        office_phone='062-1231-2312', mobile_phone='010-1231-2312', police='광주북부경찰서',
    ).on_conflict_do_nothing(index_elements=[ProsecutionUnitSettings.unit_code]))


def unit_fields(db: Session, unit_code: str | None) -> dict[str, str]:
    settings = db.get(ProsecutionUnitSettings, unit_code) if unit_code else None
    return {key: getattr(settings, key) if settings else '' for key in UNIT_FIELDS}


def korea_today() -> date:
    # A fixed offset also works in the Windows desktop build without tzdata.
    return datetime.now(KOREA_TIMEZONE).date()


def _legacy_last_number(db: Session, year: int) -> int:
    """Respect previously saved numbers, including databases predating the counter."""
    pattern = re.compile(rf'{year}-([0-9]+)호')
    highest = 0
    for encoded in db.scalars(select(ProsecutionDocument.fields_json)):
        fields = json.loads(encoded)
        match = pattern.fullmatch(fields.get('number', ''))
        if match:
            highest = max(highest, int(match[1]))
    return highest


def _format_number(year: int, sequence: int) -> str:
    return f'{year}-{sequence:02d}호'


def document_defaults(db: Session, *, unit_code: str | None = None,
                      today: date | None = None) -> dict[str, str]:
    """Preview the next number without creating a row or reserving a sequence."""
    year = (today or korea_today()).year
    last_number = db.scalar(select(ProsecutionDocumentCounter.last_number).where(
        ProsecutionDocumentCounter.year == year,
    ))
    sequence = (last_number if last_number is not None else _legacy_last_number(db, year)) + 1
    return {'number': _format_number(year, sequence), **unit_fields(db, unit_code)}


def allocate_document_number(db: Session) -> str:
    """Allocate in the caller's save transaction; rollbacks do not use a number."""
    year = korea_today().year
    existing = db.scalar(select(ProsecutionDocumentCounter.last_number).where(
        ProsecutionDocumentCounter.year == year,
    ))
    legacy_last = _legacy_last_number(db, year) if existing is None else existing
    statement = insert(ProsecutionDocumentCounter).values(year=year, last_number=legacy_last + 1)
    statement = statement.on_conflict_do_update(
        index_elements=[ProsecutionDocumentCounter.year],
        set_={'last_number': func.max(ProsecutionDocumentCounter.last_number, legacy_last) + 1},
    ).returning(ProsecutionDocumentCounter.last_number)
    sequence = db.execute(statement).scalar_one()
    return _format_number(year, sequence)


def apply_document_defaults(db: Session, fields: dict[str, str], *, number: str,
                            unit_code: str | None) -> dict[str, str]:
    return {**fields, **unit_fields(db, unit_code), 'number': number}
