"""Postponement API backed by the integrated classifier routes."""

from datetime import date, datetime
import logging
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from classifier_agent import submissions
from classifier_agent.layout import refine_evidence_boxes
from classifier_agent.periods import suggest_period

from user.app.database import get_db
from user.app.models.person import Person
from user.app.models.education import Education
from user.app.models.training_schedule import TrainingSession
from user.app.models.postpoment import Postponement
from user.app.models.user import User
from user.app.schemas.postponement import PostponementCreate, PostponementRead, PostponementUpdate
from user.app.services.classifier_client import (
    validate_submission_id,
    get_submission,
    verify_documents,
)
from user.app.services.auth import get_current_user, require_approver, require_scheduler, require_viewer
from user.app.services.postponement_decisions import (
    decide_postponement,
    lock_review_transaction,
    revoke_postponement as revoke_decision,
    revise_document_decision,
    submission_in_session,
    validate_scope,
)
from user.app.services.training_recalculation import (
    HOLD_RESOLUTION_GRACE_DAYS,
    recalculate_person,
)


router = APIRouter(prefix="/postponements", tags=["postponements"])


def _actor_value(actor: User) -> str:
    return actor.username[:100]


def _decision_actor(actor: User = Depends(get_current_user),
                    _permission: User = Depends(require_approver)) -> User:
    return actor


class ResolveApplicant(BaseModel):
    submission_id: str = Field(pattern=r'^qwen_[0-9a-f]{32}$')
    military_number: str | None = None


@router.post('/resolve-applicant')
def resolve_applicant(payload: ResolveApplicant, db: Session = Depends(get_db)):
    from user.app.services.classifier_client import VERIFICATION_URL
    try:
        item = get_submission(payload.submission_id)
        if item.get('military_number'):
            return {'submission': item, 'message': '대상자가 연결되어 있습니다.'}
        field = item.get('extraction', {}).get('fields', {}).get('subject_name', {})
        name = field.get('value') if field.get('status') == 'observed' else None
        name = name.strip() if isinstance(name, str) else ''
        if payload.military_number:
            person = db.get(Person, payload.military_number.strip())
            matches = [person] if person else []
        else:
            matches = db.scalars(select(Person).where(Person.name == name).limit(2)).all() if name else []
        if len(matches) != 1:
            return {'submission': item, 'message': '동명이인이 있습니다. 군번으로 대상자를 연결하세요.' if len(matches) > 1 else '일치하는 대상자를 찾지 못했습니다. 군번으로 대상자를 연결하세요.'}
        person = matches[0]
        if name and person.name != name:
            raise HTTPException(422, 'PDF에서 추출한 성명과 대상자 성명이 다릅니다.')
        response = httpx.post(f'{VERIFICATION_URL}/submissions/{item["id"]}/identity', json={
            'military_number': person.military_number, 'applicant_name': person.name}, timeout=15)
        response.raise_for_status()
        return {'submission': response.json(), 'message': f'{person.name} 대상자와 연결했습니다.'}
    except httpx.HTTPError as exc:
        raise HTTPException(502, '대상자 연결 서비스를 확인하세요.') from exc


class VerificationInput(BaseModel):
    person_id: str
    education_id: int | None = None
    documents: list[dict] = Field(min_length=1, max_length=20)
    context: dict = Field(default_factory=dict)
    submission_id: str | None = None


@router.get('/submissions/{submission_id}/review-context')
def review_context(submission_id: str, db: Session = Depends(get_db), _viewer: User = Depends(require_viewer)):
    item = submission_in_session(db, submission_id)
    try:
        refine_evidence_boxes(submissions.root() / (submission_id + '.pdf'), item.get('extraction', {}).get('fields', {}))
    except Exception:
        # A damaged original must not block review or change the stored recommendation.
        logging.getLogger(__name__).warning('Could not refine PDF evidence positions for %s', submission_id)
    person = db.get(Person, item.get('military_number')) if item.get('military_number') else None
    training = list(db.scalars(select(Education).where(Education.person_id == person.military_number)
                              .order_by(Education.scheduled_date.desc(), Education.id.desc())).all()) if person else []
    schedule_ids = {row.schedule_id for row in training if row.schedule_id is not None}
    periods = {row[0]: (row[1], row[2]) for row in db.execute(
        select(TrainingSession.schedule_id, func.min(TrainingSession.session_date), func.max(TrainingSession.session_date))
        .where(TrainingSession.schedule_id.in_(schedule_ids)).group_by(TrainingSession.schedule_id)
    )} if schedule_ids else {}
    application = db.scalar(select(Postponement).where(Postponement.classifier_submission_id == submission_id))
    return {'period_suggestion': suggest_period(item),
            'person': {'name': person.name, 'military_number': person.military_number, 'branch': person.branch} if person else None,
            'trainings': [{
                'id': row.id, 'training_type': row.training_type, 'training_round': row.training_round,
                'training_year': row.training_year, 'scheduled_date': row.scheduled_date,
                'start_date': periods.get(row.schedule_id, (row.scheduled_date, row.scheduled_date))[0],
                'end_date': periods.get(row.schedule_id, (row.scheduled_date, row.scheduled_date))[1],
            } for row in training],
            'application': {'id': application.id, 'status': application.status,
                            'start_date': application.start_date, 'end_date': application.end_date,
                            'education_record_id': application.education_record_id} if application else None}


@router.post('/verify')
def verify_postponement(payload: VerificationInput, db: Session = Depends(get_db)):
    person = db.get(Person, payload.person_id)
    if person is None:
        raise HTTPException(404, '대상자를 찾을 수 없습니다.')
    context = dict(payload.context)
    # Database identity always overrides caller-supplied values.
    for key, value in [('applicant_name', person.name), ('applicant_service_number', person.military_number)]:
        context[key] = {'value': value, 'source': f'person:{person.military_number}'}
    if payload.education_id is not None:
        education = db.get(Education, payload.education_id)
        if education is None or education.person_id != person.military_number:
            raise HTTPException(404, '해당 대상자의 훈련을 찾을 수 없습니다.')
        context['training_start'] = {'value': education.scheduled_date.isoformat() if education.scheduled_date else None,
                                     'source': f'education:{education.id}:scheduled_date'}
        # No end-date column or comprehensive MMA history exists: never invent either.
    try:
        if payload.submission_id:
            import re
            if not re.fullmatch(r'qwen_[0-9a-f]{32}', payload.submission_id): raise HTTPException(422, '잘못된 제출 ID입니다.')
            return verify_documents(payload.documents, context, payload.submission_id)
        return verify_documents(payload.documents, context)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 409:
            raise HTTPException(409, '새 검증 요청이나 문서 변경으로 검증이 취소되었습니다. 최신 상태를 확인하세요.') from exc
        if exc.response.status_code == 422:
            raise HTTPException(422, '검증 입력 형식이나 외부 확인값을 확인하세요.') from exc
        raise HTTPException(502, '검증 서비스를 사용할 수 없습니다.') from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, '검증 서비스를 사용할 수 없습니다.') from exc


@router.get("", response_model=list[PostponementRead])
def list_postponements(
    db: Session = Depends(get_db),
    _viewer: User = Depends(require_viewer),
) -> list[Postponement]:
    return list(db.scalars(select(Postponement).order_by(Postponement.id.desc())).all())


@router.post("", response_model=PostponementRead, status_code=status.HTTP_201_CREATED)
def create_postponement(
    payload: PostponementCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_scheduler),
) -> Postponement:
    if db.get(Person, payload.person_id) is None:
        raise HTTPException(status_code=404, detail="Reservist not found")

    if payload.classifier_submission_id:
        validate_submission_id(payload.classifier_submission_id)
        lock_review_transaction(db)
        existing = db.scalar(select(Postponement).where(Postponement.classifier_submission_id == payload.classifier_submission_id))
        if existing:
            if existing.person_id != payload.person_id: raise HTTPException(409, '다른 대상자에게 연결된 신청입니다.')
            return existing

        submission = submission_in_session(db, payload.classifier_submission_id)
        if submission['military_number'] != payload.person_id:
            raise HTTPException(409, '제출 대상자가 일치하지 않습니다.')
        if submission.get('status') != 'pending':
            raise HTTPException(409, '이미 처리된 문서는 새 신청에 연결할 수 없습니다.')
        payload.category = submission['application_type']
        payload.reason = submission['reason_category']
        payload.source_file = submission['filename']
        payload.type = 'delay' if submission['application_type'].startswith('postponement.') else 'hold'

    category = (payload.category or '').strip()
    if not category:
        raise HTTPException(status_code=422, detail='보류·연기 신청 유형을 지정하세요.')

    postponement = Postponement(
        person_id=payload.person_id,
        type=payload.type,
        reason=payload.reason,
        category=category,
        training_year=payload.training_year,
        education_record_id=payload.education_record_id,
        start_date=payload.start_date,
        end_date=payload.end_date,
        credited_hours=payload.credited_hours,
        source_file=payload.source_file,
        classifier_submission_id=payload.classifier_submission_id,
    )
    validate_scope(db, postponement)
    db.add(postponement)
    db.flush()
    recalculate_person(
        db, payload.person_id, 1, "postponement_created", _actor_value(actor),
        actor_user_id=actor.id,
    )
    db.commit()
    db.refresh(postponement)
    return postponement


class DecisionNote(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class ReviewedDecision(DecisionNote):
    review_revision: int | None = Field(default=None, ge=0)
    review_checks: dict[str, StrictBool] = Field(default_factory=dict)


class ApprovalDecision(ReviewedDecision):
    start_date: date | None = None
    end_date: date | None = None
    education_record_id: int | None = Field(default=None, gt=0)


class DecisionCorrection(DecisionNote):
    model_config = ConfigDict(extra='forbid')
    decision: Literal['approved', 'declined']
    review_revision: int = Field(ge=0)
    review_checks: dict[str, StrictBool]
    change_reason: str = Field(min_length=1, max_length=2000)
    start_date: date | None = None
    end_date: date | None = None
    education_record_id: int | None = Field(default=None, gt=0)

    @field_validator('change_reason')
    @classmethod
    def nonblank_reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('수정 사유를 입력하세요.')
        return value.strip()


@router.patch('/submissions/{submission_id}/decision')
def correct_document_decision(
    submission_id: str, payload: DecisionCorrection, db: Session = Depends(get_db),
    actor: User = Depends(_decision_actor),
) -> dict:
    return revise_document_decision(
        db, submission_id, payload.decision, _actor_value(actor), actor_user_id=actor.id,
        note=payload.note, change_reason=payload.change_reason, expected_revision=payload.review_revision,
        checks=payload.review_checks,
        scope=payload.model_dump(include={'start_date', 'end_date', 'education_record_id'}),
    )


@router.patch("/{postponement_id}/approve", response_model=PostponementRead)
def approve_postponement(
    postponement_id: int,
    payload: ApprovalDecision | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(_decision_actor),
) -> Postponement:
    postponement = db.get(Postponement, postponement_id)
    if postponement is None:
        raise HTTPException(status_code=404, detail="Postponement not found")
    scope = payload.model_dump(exclude_unset=True, include={'start_date', 'end_date', 'education_record_id'}) if payload else {}
    if 'education_record_id' in scope and scope['education_record_id'] is None:
        scope['training_year'] = None
    return decide_postponement(
        db, postponement, "approved", _actor_value(actor), actor_user_id=actor.id,
        note=payload.note if payload else None, scope=scope,
        expected_revision=payload.review_revision if payload else None,
        checks=payload.review_checks if payload else None,
    )


@router.patch("/{postponement_id}/reject", response_model=PostponementRead)
def reject_postponement(
    postponement_id: int,
    payload: ReviewedDecision | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(_decision_actor),
) -> Postponement:
    postponement = db.get(Postponement, postponement_id)
    if postponement is None:
        raise HTTPException(status_code=404, detail="Postponement not found")
    return decide_postponement(
        db, postponement, "declined", _actor_value(actor), actor_user_id=actor.id,
        note=payload.note if payload else None,
        expected_revision=payload.review_revision if payload else None,
        checks=payload.review_checks if payload else None,
    )


@router.patch("/{postponement_id}", response_model=PostponementRead)
def update_postponement(
    postponement_id: int,
    payload: PostponementUpdate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_scheduler),
) -> Postponement:
    postponement = db.get(Postponement, postponement_id)
    if postponement is None:
        raise HTTPException(status_code=404, detail="Postponement not found")
    lock_review_transaction(db)
    db.refresh(postponement)
    if postponement.status != "pending":
        raise HTTPException(status_code=409, detail="Only pending postponements can be edited")
    if postponement.classifier_submission_id:
        for key in ('type', 'category', 'reason'):
            if key in payload.model_fields_set and getattr(payload, key) != getattr(postponement, key):
                raise HTTPException(422, '제출 문서와 연결된 신청 유형·사유는 변경할 수 없습니다.')
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(postponement, key, value)
    validate_scope(db, postponement)
    recalculate_person(
        db, postponement.person_id, 1, "postponement_edited", _actor_value(actor),
        actor_user_id=actor.id,
    )
    db.commit()
    db.refresh(postponement)
    return postponement


@router.patch("/{postponement_id}/revoke", response_model=PostponementRead)
def revoke_postponement(
    postponement_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(_decision_actor),
) -> Postponement:
    postponement = db.get(Postponement, postponement_id)
    if postponement is None:
        raise HTTPException(status_code=404, detail="Postponement not found")
    return revoke_decision(db, postponement, _actor_value(actor), actor_user_id=actor.id)


@router.patch("/{postponement_id}/resolve", response_model=PostponementRead)
def report_hold_resolution(
    postponement_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_approver),
) -> Postponement:
    postponement = db.get(Postponement, postponement_id)
    if postponement is None:
        raise HTTPException(status_code=404, detail="Postponement not found")
    if postponement.status != "approved" or (postponement.type or "").lower() not in {"hold", "보류", "법규보류", "방침보류"}:
        raise HTTPException(status_code=409, detail="Only approved holds can be resolved")
    if postponement.end_date is None:
        raise HTTPException(status_code=422, detail="Hold end date is required")
    today = date.today()
    if today < postponement.end_date:
        raise HTTPException(status_code=409, detail="The hold period has not ended")
    if (today - postponement.end_date).days > HOLD_RESOLUTION_GRACE_DAYS:
        raise HTTPException(
            status_code=422,
            detail=f"Hold resolution report is outside the {HOLD_RESOLUTION_GRACE_DAYS}-day window",
        )
    postponement.resolution_reported_at = datetime.utcnow()
    postponement.decided_by = _actor_value(actor)
    recalculate_person(
        db, postponement.person_id, 1, "hold_ended", _actor_value(actor),
        actor_user_id=actor.id,
    )
    db.commit()
    db.refresh(postponement)
    return postponement
