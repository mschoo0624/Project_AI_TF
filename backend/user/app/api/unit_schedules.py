"""Dongdae schedules.

Unlike the other routes (whose role checks are disabled in development, see
services/auth.py), these require a real session: the unit boundary depends on it.
"""

from __future__ import annotations

import datetime as dt
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from user.app.database import get_db
from user.app.models.unit_schedule import UnitSchedule
from user.app.models.user import User
from user.app.services.auth import bearer_scheme, resolve_session
from user.app.unit_database import get_unit_db

router = APIRouter(prefix="/unit-schedules", tags=["unit-schedules"])

# 감사실 부대코드 → 담당 동대. 부대 테이블이 없어 임시로 둡니다.
# frontend/src/features/mypage/orgData.ts의 UNITS와 같아야 합니다.
AUDIT_DONGDAES: dict[str, tuple[str, ...]] = {"3101": ("310101", "310102", "310103")}


class ScheduleTask(BaseModel):
    id: int
    label: str = Field(min_length=1, max_length=200)
    done: bool = False


class ScheduleInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    date: dt.date
    title: str = Field(min_length=1, max_length=200)
    status: Literal["예정", "준비 중", "준비 완료"] = "예정"
    manager: str = Field(min_length=1, max_length=100)
    tasks: list[ScheduleTask] = Field(default_factory=list, max_length=100)


class ScheduleUpdate(ScheduleInput):
    version: int


class ScheduleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    unit_code: str
    date: str
    title: str
    source: str
    status: str
    manager: str
    tasks: list[ScheduleTask]
    version: int


def signed_in_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if credentials is not None and credentials.scheme.lower() == "bearer":
        user = resolve_session(db, credentials.credentials)
        if user is not None:
            return user
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "로그인이 필요합니다.")


def _editor(user: User = Depends(signed_in_user)) -> User:
    if user.role not in ("approver", "scheduler"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "일정을 등록·수정할 권한이 없습니다.")
    if not user.unit_code:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "계정에 소속 부대코드가 없습니다.")
    return user


def _readable_units(user: User) -> tuple[str, ...]:
    if user.role == "viewer":
        return AUDIT_DONGDAES.get(user.unit_code, ())
    return (user.unit_code,) if user.unit_code else ()


@router.get("", response_model=list[ScheduleRead])
def list_schedules(
    unit_code: str | None = None,
    user: User = Depends(signed_in_user),
    db: Session = Depends(get_unit_db),
):
    readable = _readable_units(user)
    target = unit_code or (readable[0] if len(readable) == 1 else None)
    if target is None or target not in readable:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "조회할 수 없는 동대입니다.")
    return db.scalars(
        select(UnitSchedule).where(UnitSchedule.unit_code == target).order_by(UnitSchedule.date, UnitSchedule.id)
    ).all()


@router.post("", response_model=ScheduleRead, status_code=status.HTTP_201_CREATED)
def create_schedule(payload: ScheduleInput, user: User = Depends(_editor), db: Session = Depends(get_unit_db)):
    values = payload.model_dump()
    values["date"] = payload.date.isoformat()
    schedule = UnitSchedule(
        **values, unit_code=user.unit_code, source="동대 자체",
        created_by=user.username, updated_by=user.username,
    )
    db.add(schedule)
    db.commit()
    db.refresh(schedule)
    return schedule


@router.put("/{schedule_id}", response_model=ScheduleRead)
def update_schedule(
    schedule_id: int,
    payload: ScheduleUpdate,
    user: User = Depends(_editor),
    db: Session = Depends(get_unit_db),
):
    schedule = db.get(UnitSchedule, schedule_id)
    # 다른 동대의 일정은 존재 여부도 알리지 않습니다.
    if schedule is None or schedule.unit_code != user.unit_code:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "일정을 찾을 수 없습니다.")
    values = payload.model_dump(exclude={"version"})
    values["date"] = payload.date.isoformat()
    result = db.execute(
        update(UnitSchedule)
        .where(UnitSchedule.id == schedule_id, UnitSchedule.version == payload.version)
        .values(**values, version=payload.version + 1, updated_by=user.username)
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "다른 사람이 먼저 수정했습니다. 최신 내용을 확인한 뒤 다시 시도해 주세요.")
    db.commit()
    db.refresh(schedule)
    return schedule
