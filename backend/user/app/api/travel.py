"""출국자/귀국자 API: 기록 관리, 처리할 일, 확정·취소, 첨부파일, 보류·연기 목록 연동."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from user.app.database import DB_PATH, get_db
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.travel import TravelAttachment, TravelDecision, TravelLog
from user.app.models.travel_record import TravelRecord
from user.app.models.user import User
from user.app.services import travel as records
from user.app.services import travel_tasks as service
from user.app.services import travel_rules as rules
from user.app.services.auth import require_authenticated_approver, require_scheduler, require_viewer
from user.app.services.organization_labels import squad_labels

router = APIRouter(prefix="/travel-records", tags=["travel"])

# 증빙 파일은 개인정보가 들어 있어 Git에 올라가는 DB가 아닌 별도 폴더에 둡니다.
FILES_DIR = Path(os.getenv("TRAVEL_FILES_DIR", str(DB_PATH.parent / "travel_files")))
ALLOWED_SUFFIXES = (".pdf", ".jpg", ".jpeg", ".png", ".hwp", ".hwpx", ".doc", ".docx", ".xlsx")
MAX_FILE_BYTES = 10 * 1024 * 1024


class RecordInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    military_number: str = Field(min_length=1, max_length=50)
    name: str | None = Field(default=None, max_length=100)
    kind: Literal["stay", "seaman", "aircrew"] = "stay"
    country: str = Field(default="", max_length=50)
    departure_date: date
    expected_return_date: date | None = None
    actual_return_date: date | None = None
    source: Literal["병무청 명부", "조회", "지방병무청 확인", "수동입력"] = "수동입력"
    role: Literal["", "조종사", "승무원"] = ""
    organization: str = Field(default="", max_length=100)
    intl_confirmed: bool = False
    doc_confirmed: bool = False
    doc_memo: str = Field(default="", max_length=200)
    dual_national: bool = False
    mma_checked: bool = False

    @model_validator(mode="after")
    def check(self):
        if self.kind == "stay" and not self.country:
            raise ValueError("출국 국가를 입력하세요.")
        if self.kind == "aircrew" and not self.role:
            raise ValueError("직책(조종사/승무원)을 선택하세요.")
        return self


class TravelRecordRead(BaseModel):
    id: int
    military_number: str
    name: str
    kind: str
    country: str
    departure_date: date
    expected_return_date: date | None
    actual_return_date: date | None
    status: str
    person_status: str
    hold_postponement_id: int | None


def _read(record: TravelRecord) -> TravelRecordRead:
    return TravelRecordRead(
        id=record.id, military_number=record.person_id, name=record.person.name, kind=record.kind,
        country=record.country, departure_date=record.departure_date,
        expected_return_date=record.expected_return_date, actual_return_date=record.actual_return_date,
        status=record.status, person_status=record.person.status, hold_postponement_id=record.hold_postponement_id,
    )


def _run(db: Session, action):
    """서비스 호출 하나를 한 트랜잭션으로 처리하고 오류를 HTTP 응답으로 바꿉니다."""
    try:
        result = action()
        db.commit()
    except records.TravelPermissionError as error:
        db.rollback()
        raise HTTPException(403, str(error)) from error
    except LookupError as error:
        db.rollback()
        raise HTTPException(404, str(error)) from error
    except (records.TravelConflictError, service.TravelConflict) as error:
        db.rollback()
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        db.rollback()
        raise HTTPException(422, str(error)) from error
    except Exception:
        db.rollback()
        raise
    return result


class ConfirmInput(BaseModel):
    key: str = Field(max_length=600)
    signature: str = Field(max_length=2000)
    note: str = Field(default="", max_length=300)


class CancelInput(BaseModel):
    note: str = Field(min_length=1, max_length=300)


def _row(item) -> dict[str, object]:
    return {column.name: getattr(item, column.name) for column in item.__table__.columns}


def _record_row(record: TravelRecord) -> dict[str, object]:
    row = _row(record)
    # 인원 상태 복원용 값은 화면에 보내지 않습니다.
    row.pop("previous_person_status")
    return {**row, "military_number": record.person_id, "start_date": record.start_date, "end_date": record.end_date}


def _attachments(db: Session, person_ids: list[str]) -> dict[int, list[dict[str, object]]]:
    """record_id별 첨부파일. 저장 파일명은 화면에 보내지 않습니다."""
    result: dict[int, list[dict[str, object]]] = {}
    for row in db.scalars(select(TravelAttachment).where(TravelAttachment.person_id.in_(person_ids))
                          .order_by(TravelAttachment.id)):
        result.setdefault(row.record_id, []).append(
            {"id": row.id, "filename": row.filename, "size": row.size,
             "uploaded_by": row.uploaded_by, "uploaded_at": row.uploaded_at})
    return result


def _record_views(state: service.State, today: date,
                  files: dict[int, list[dict[str, object]]]) -> list[dict[str, object]]:
    views = []
    # 처리할 일이 있으면 '보류 검토'·'해소 대기'로 보여주기 위해 묶음별로 모읍니다.
    pending: dict[int, set[str]] = {}
    for task in service.person_tasks(state, today):
        pending.setdefault(task["anchor_id"], set()).add(task["type"])
    for chain in rules.build_chains(state.records):
        # 표는 합산 기록을 한 줄로 보여주므로 묶음의 파일을 함께 담습니다.
        chain_files = [item for record in chain.records for item in files.get(record.id, [])]
        days = rules.stay_days(chain, today) if chain.kind == "stay" else None
        active = [row for row in state.decisions if row.record_id in chain.record_ids and row.status == "active"]
        released = [row for row in state.decisions
                    if row.record_id in chain.record_ids and row.status == "released"]
        todo = pending.get(chain.anchor_id, set())
        # 위치(국외·국내)와 따로, 훈련을 어떻게 처리했는지 보여줍니다.
        if any(row.type == "hold" for row in active):
            treatment = "해소 대기" if "release" in todo else "보류"
        elif "hold" in todo:
            treatment = "보류 검토"
        elif active:
            # 365일 전에 귀국했거나 하선 후 해소된 경우, 연기한 훈련은 다시 부과해야 합니다.
            # (선원은 보류 해소 뒤에도 하선 후 90일 기간의 훈련이 연기로 남습니다.)
            treatment = "연기 · 재부과 필요" if chain.end is not None else "연기"
        elif released:
            treatment = "보류 해소"
        else:
            treatment = "해당 없음"
        latest = chain.records[-1]
        if latest.start_date > today:
            location = "예정"
        elif latest.end_date is None:
            location = {"stay": "국외", "seaman": "승선 중", "aircrew": "근무 중"}[chain.kind]
        else:
            location = {"stay": "국내", "seaman": "하선", "aircrew": "업무 종료"}[chain.kind]
        for record in chain.records:
            views.append({
                **_record_row(record), "name": state.person.name, "branch": state.person.branch,
                "is_latest": record.id == latest.id, "chain_size": len(chain.records),
                "chain_days": days, "hold_days": rules.HOLD_MIN_DAYS,
                "reach_date": rules.hold_reach_date(chain, today) if days is not None and days < rules.HOLD_MIN_DAYS else None,
                "reboard_deadline": latest.end_date + timedelta(days=rules.SEAMAN_REBOARD_DAYS)
                if chain.kind == "seaman" and latest.end_date else None,
                "location": location, "treatment": treatment, "attachments": chain_files,
            })
    return views


@router.get("", response_model=list[TravelRecordRead], dependencies=[Depends(require_viewer)])
def list_travel_records(db: Session = Depends(get_db)) -> list[TravelRecordRead]:
    return [_read(record) for record in records.list_records(db)]


@router.get("/overview", dependencies=[Depends(require_viewer)])
def get_overview(db: Session = Depends(get_db)) -> dict[str, object]:
    today = service.today_korea()
    states = service.load_states(db)
    files = _attachments(db, list(states))
    views = [view for state in states.values() for view in _record_views(state, today, files)]
    tasks = service.all_tasks(states, today)
    # 확정하면 편성에서 해제될 수 있으므로 지금 소속 분대를 함께 보여줍니다.
    squads = {person_id: state.person.squad_id for person_id, state in states.items()}
    paths = squad_labels(db, squads.values(), full_path=True)
    for task in tasks:
        squad_id = squads.get(task["person_id"])
        task["squad_id"] = squad_id
        task["squad_label"] = paths.get(squad_id) if squad_id is not None else None
    return {
        "today": today, "tasks": tasks,
        "records": sorted(views, key=lambda item: (item["end_date"] is not None, -item["start_date"].toordinal())),
        "rules": {"hold_days": rules.HOLD_MIN_DAYS, "merge_days": rules.REENTRY_MERGE_DAYS,
                  "count_domestic": rules.COUNT_DOMESTIC_DAYS, "reboard_days": rules.SEAMAN_REBOARD_DAYS},
    }


@router.get("/persons", dependencies=[Depends(require_viewer)])
def search_persons(q: str, db: Session = Depends(get_db)) -> list[dict[str, object]]:
    term = q.strip()
    if not term:
        return []
    rows = db.scalars(select(Person).where(or_(Person.name.contains(term), Person.military_number.contains(term)))
                      .order_by(Person.name, Person.military_number).limit(20))
    return [{"person_id": row.military_number, "name": row.name, "branch": row.branch,
             "service_year": row.service_year} for row in rows]


def _decision_views(db: Session, state: service.State) -> list[dict[str, object]]:
    educations = {row.id: row for row in
                  db.scalars(select(Education).where(Education.person_id == state.person.military_number))}
    trainings = {item.record.id: item for item in state.trainings}
    views = []
    for decision in reversed(state.decisions):
        linked = []
        for link in state.links.get(decision.id, []):
            education = educations.get(link.education_id)
            item = trainings.get(link.education_id)
            linked.append({
                "education_id": link.education_id,
                "training_type": education.training_type if education else "삭제된 훈련",
                "round": education.training_round if education else None,
                "date": item.first if item else None,
                "applied": state.linked.get(link.education_id, (None,))[0] == decision.id,
            })
        views.append({**_row(decision), "trainings": linked})
    return views


@router.get("/people/{person_id}", dependencies=[Depends(require_viewer)])
def get_person_history(person_id: str, db: Session = Depends(get_db)) -> dict[str, object]:
    state = service.load_states(db, [person_id]).get(person_id)
    if state is None:
        raise HTTPException(404, "대상자를 찾을 수 없습니다.")
    logs = db.scalars(select(TravelLog).where(TravelLog.person_id == person_id).order_by(TravelLog.id.desc()))
    return {"person_id": person_id, "name": state.person.name,
            "records": _record_views(state, service.today_korea(), _attachments(db, [person_id])),
            "decisions": _decision_views(db, state), "logs": [_row(row) for row in logs]}


@router.get("/roster", dependencies=[Depends(require_viewer)])
def get_roster(db: Session = Depends(get_db)) -> list[dict[str, object]]:
    """보류·연기 대상자 목록에 합칠, 출입국 직권으로 적용 중인 인원."""
    person_ids = list(db.scalars(select(TravelDecision.person_id).where(TravelDecision.status == "active").distinct()))
    result = []
    for state in service.load_states(db, person_ids).values():
        active = [row for row in _decision_views(db, state)
                  if row["status"] == "active" and (row["type"] == "hold" or any(t["applied"] for t in row["trainings"]))]
        if not active:
            continue
        person = state.person
        result.append({
            "person_id": person.military_number, "name": person.name, "branch": person.branch,
            "position": person.position, "service_year": person.service_year,
            "mobilization_status": person.mobilization_status,
            "classification": "법규보류" if any(row["type"] == "hold" for row in active) else "연기",
            "decisions": [{**row, "kind_label": rules.KIND_LABELS[row["kind"]]} for row in active],
        })
    return result


def _values(payload: RecordInput) -> dict[str, object]:
    values = payload.model_dump()
    if payload.kind != "aircrew":
        values["role"] = ""
    return values


@router.post("", response_model=TravelRecordRead, status_code=201)
def create_travel_record(payload: RecordInput, db: Session = Depends(get_db),
                         actor: User = Depends(require_scheduler)) -> TravelRecordRead:
    return _read(_run(db, lambda: records.create_record(db, actor, **_values(payload))))


@router.put("/{record_id}", response_model=TravelRecordRead)
def update_travel_record(record_id: int, payload: RecordInput, db: Session = Depends(get_db),
                         actor: User = Depends(require_scheduler)) -> TravelRecordRead:
    return _read(_run(db, lambda: records.update_record(db, actor, record_id, **_values(payload))))


@router.delete("/{record_id}")
def delete_travel_record(record_id: int, db: Session = Depends(get_db),
                         actor: User = Depends(require_scheduler)) -> dict[str, str]:
    return {"person_id": _run(db, lambda: records.delete_record(db, actor, record_id))}


@router.post("/{record_id}/attachments", status_code=201)
def upload_attachment(record_id: int, file: UploadFile = File(...), db: Session = Depends(get_db),
                      actor: User = Depends(require_scheduler)) -> dict[str, object]:
    record = db.get(TravelRecord, record_id)
    if record is None:
        raise HTTPException(404, "기록을 찾을 수 없습니다.")
    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(400, f"첨부할 수 있는 형식: {', '.join(ALLOWED_SUFFIXES)}")
    content = file.file.read(MAX_FILE_BYTES + 1)
    if not content:
        raise HTTPException(400, "빈 파일은 첨부할 수 없습니다.")
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(413, "파일은 10MB 이하만 첨부할 수 있습니다.")
    if len(filename) > 200:
        filename = filename[:200 - len(suffix)] + suffix
    # 올린 이름은 표시용으로만 쓰고, 저장 이름은 서버에서 만듭니다.
    row = TravelAttachment(record_id=record_id, person_id=record.person_id, filename=filename,
                           stored_name=uuid.uuid4().hex + suffix, size=len(content),
                           uploaded_by=actor.username[:100])
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    path = FILES_DIR / row.stored_name
    path.write_bytes(content)
    try:
        db.add(row)
        service.add_log(db, record.person_id, actor.username, f"첨부파일 추가 (기록 #{record_id}): {filename}")
        db.commit()
    except Exception:
        db.rollback()
        path.unlink(missing_ok=True)
        raise
    return {"id": row.id, "filename": row.filename, "size": row.size, "person_id": row.person_id}


@router.get("/attachments/{attachment_id}", dependencies=[Depends(require_viewer)])
def download_attachment(attachment_id: int, db: Session = Depends(get_db)) -> FileResponse:
    row = db.get(TravelAttachment, attachment_id)
    if row is None or not (FILES_DIR / row.stored_name).is_file():
        raise HTTPException(404, "첨부파일을 찾을 수 없습니다.")
    return FileResponse(FILES_DIR / row.stored_name, filename=row.filename,
                        media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


@router.delete("/attachments/{attachment_id}")
def delete_attachment(attachment_id: int, db: Session = Depends(get_db),
                      actor: User = Depends(require_scheduler)) -> dict[str, str]:
    row = db.get(TravelAttachment, attachment_id)
    if row is None:
        raise HTTPException(404, "첨부파일을 찾을 수 없습니다.")
    person_id, path = row.person_id, FILES_DIR / row.stored_name
    service.add_log(db, person_id, actor.username, f"첨부파일 삭제 (기록 #{row.record_id}): {row.filename}")
    db.delete(row)
    db.commit()
    path.unlink(missing_ok=True)
    return {"person_id": person_id}


@router.post("/tasks/preview")
def preview(payload: ConfirmInput, db: Session = Depends(get_db),
            actor: User = Depends(require_authenticated_approver)) -> dict[str, object]:
    """확정 전 확인창용: 같은 확정 경로를 실행해 편성 해제 여부만 알려주고 모두 되돌립니다."""
    try:
        return service.preview_confirm(db, payload.key, payload.signature, actor.username, actor.id)
    except service.TravelConflict as error:
        raise HTTPException(409, str(error)) from error
    finally:
        db.rollback()


@router.post("/tasks/confirm")
def confirm(payload: ConfirmInput, db: Session = Depends(get_db),
            actor: User = Depends(require_authenticated_approver)) -> dict[str, str]:
    _run(db, lambda: service.confirm_task(db, payload.key, payload.signature, payload.note.strip(),
                                          actor.username, actor.id))
    return {"person_id": payload.key.split(":")[1]}


@router.post("/decisions/{decision_id}/cancel")
def cancel(decision_id: int, payload: CancelInput, db: Session = Depends(get_db),
           actor: User = Depends(require_authenticated_approver)) -> dict[str, str]:
    _run(db, lambda: service.cancel_decision(db, decision_id, payload.note.strip(), actor.username, actor.id))
    return {"person_id": db.get(TravelDecision, decision_id).person_id}
