"""Save the business decision and its source document in one SQLite transaction."""

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from classifier_agent import submissions
from classifier_agent.decision_history import SCOPE_FIELDS, actor_name as recorded_actor
from classifier_agent.review_decision import (
    apply_decision, check_revision, correct_decision, prepare_review, require_complete, revoke_decision,
)
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.training_schedule import TrainingSession
from user.app.services.classifier_client import validate_submission_id
from user.app.services.training_recalculation import recalculate_person
from user.app.services.postponement_period import allows_ongoing_hold


def submission_in_session(db: Session, submission_id: str) -> dict:
    validate_submission_id(submission_id)
    connection = db.connection().connection.driver_connection
    try:
        return submissions.get_in_transaction(connection, submission_id)
    except KeyError as exc:
        raise HTTPException(404, "연결된 제출 문서를 찾을 수 없습니다.") from exc


def validate_scope(db: Session, item: Postponement, *, required: bool = False) -> None:
    if required and (item.start_date is None or (item.end_date is None and not allows_ongoing_hold(item))):
        raise HTTPException(422, "승인 적용 시작일과 종료일을 입력하세요.")
    if item.start_date and item.end_date and item.end_date < item.start_date:
        raise HTTPException(422, "종료일은 시작일보다 빠를 수 없습니다.")
    if item.education_record_id is not None:
        record = db.get(Education, item.education_record_id)
        if record is None or record.person_id != item.person_id:
            raise HTTPException(422, "해당 대상자에게 부과된 훈련을 선택하세요.")
        if required:
            period = db.execute(select(func.min(TrainingSession.session_date), func.max(TrainingSession.session_date))
                                .where(TrainingSession.schedule_id == record.schedule_id)).one() if record.schedule_id else (None, None)
            first, last = period[0] or record.scheduled_date, period[1] or record.scheduled_date
            if first and last and ((item.end_date is not None and item.end_date < first) or item.start_date > last):
                raise HTTPException(422, "선택한 훈련 일정과 승인 적용 기간이 겹치지 않습니다.")
        item.training_year = record.training_year


def lock_review_transaction(db: Session):
    connection = db.connection().connection.driver_connection
    # A SELECT does not start a native transaction with sqlite3's legacy mode.
    # Lock before reloading so simultaneous approval/rejection cannot both win.
    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")
    return connection


def approval_scope(item: Postponement) -> dict:
    return {key: value.isoformat() if hasattr(value, 'isoformat') else value
            for key in SCOPE_FIELDS for value in [getattr(item, key)]}


def validate_document_link(item: Postponement, submission: dict, *, approving: bool) -> None:
    if submission.get('military_number') != item.person_id:
        raise HTTPException(409, '문서의 대상자와 신청 대상자가 일치하지 않습니다.')
    expected_type = 'delay' if submission['application_type'].startswith('postponement.') else 'hold'
    if approving and (item.category != submission['application_type'] or item.type != expected_type):
        raise HTTPException(409, '문서의 신청 유형과 업무 신청 유형이 일치하지 않습니다.')


def decide_postponement(
    db: Session, item: Postponement, decision: str, actor_name: str,
    *, actor_user_id: int | None = None, note: str | None = None,
    scope: dict | None = None, expected_revision: int | None = None,
    checks: dict[str, bool] | None = None,
) -> Postponement:
    target = "approved" if decision == "approved" else "rejected"
    try:
        connection = lock_review_transaction(db)
        db.refresh(item)
        submission = (submission_in_session(db, item.classifier_submission_id)
                      if item.classifier_submission_id else None)
        document_status = "approved" if target == "approved" else "declined"
        if item.status == target:
            if submission and submission.get("status") != document_status:
                raise HTTPException(409, "문서와 신청의 처리 상태가 일치하지 않습니다. 검토 상태를 확인하세요.")
            db.commit()
            return item
        if item.status != "pending":
            raise HTTPException(409, "이미 처리된 신청입니다.")
        if submission and submission.get("status") != "pending":
            raise HTTPException(409, "문서와 신청의 처리 상태가 일치하지 않습니다. 검토 상태를 확인하세요.")
        if target == "approved":
            for key, value in (scope or {}).items():
                setattr(item, key, value)
            with db.no_autoflush:
                validate_scope(db, item, required=True)
            if submission and expected_revision is None:
                raise HTTPException(422, "최신 문서의 확인 항목을 검토한 뒤 승인하세요.")
        if submission:
            if expected_revision is None:
                raise HTTPException(422, '최신 문서의 검토 버전과 확인 항목을 함께 전송하세요.')
            validate_document_link(item, submission, approving=target == 'approved')
            submissions.update_in_transaction(
                connection, item.classifier_submission_id,
                lambda current: apply_decision(current, document_status, note=note,
                                               expected_revision=expected_revision, actor=recorded_actor(actor_name),
                                               scope=approval_scope(item), checks=checks),
            )
        item.status = target
        item.approved_at = datetime.now(timezone.utc).replace(tzinfo=None) if target == "approved" else None
        item.decided_by = actor_name[:100]
        db.flush()
        reason = ("postponement_rejected" if target == "rejected" else
                  "deferral_approved" if item.type in {"delay", "연기"} else "hold_approved")
        recalculate_person(db, item.person_id, 1, reason, actor_name, actor_user_id=actor_user_id)
        db.commit()
        db.refresh(item)
        return item
    except Exception:
        db.rollback()
        raise


def revoke_postponement(
    db: Session, item: Postponement, actor_name: str, *, actor_user_id: int | None = None,
) -> Postponement:
    try:
        connection = lock_review_transaction(db)
        db.refresh(item)
        if item.status != "approved":
            raise HTTPException(409, "승인된 신청만 취소할 수 있습니다.")
        if item.classifier_submission_id:
            submission_in_session(db, item.classifier_submission_id)
            submissions.update_in_transaction(connection, item.classifier_submission_id,
                                               lambda current: revoke_decision(current, actor=recorded_actor(actor_name)))
        item.status = "revoked"
        item.decided_by = actor_name[:100]
        db.flush()
        recalculate_person(db, item.person_id, 1, "postponement_revoked", actor_name,
                           actor_user_id=actor_user_id)
        db.commit()
        db.refresh(item)
        return item
    except Exception:
        db.rollback()
        raise


def revise_document_decision(
    db: Session, submission_id: str, decision: str, reviewer: str,
    *, actor_user_id: int | None, note: str | None, change_reason: str,
    expected_revision: int, checks: dict[str, bool], scope: dict,
) -> dict:
    """Change a final result without reopening it or losing its previous decision."""
    try:
        connection = lock_review_transaction(db)
        document = submission_in_session(db, submission_id)
        require_complete(document)
        if document['status'] not in {'approved', 'declined', 'revoked'}:
            raise HTTPException(409, '처리 완료된 문서만 결과를 수정할 수 있습니다.')
        check_revision(document, expected_revision)
        item = db.scalar(select(Postponement).where(
            Postponement.classifier_submission_id == submission_id,
        ).execution_options(populate_existing=True))
        target = 'approved' if decision == 'approved' else 'rejected'
        if item:
            expected_status = {'approved': 'approved', 'declined': 'rejected', 'revoked': 'revoked'}[document['status']]
            if item.status != expected_status:
                raise HTTPException(409, '문서와 신청의 처리 상태가 일치하지 않습니다. 검토 상태를 확인하세요.')
            validate_document_link(item, document, approving=target == 'approved')
        elif target == 'approved':
            person_id = document.get('military_number')
            if not person_id or db.get(Person, person_id) is None:
                raise HTTPException(422, '먼저 대상자를 연결하세요.')
            item = Postponement(person_id=person_id, classifier_submission_id=submission_id,
                                type='delay' if document['application_type'].startswith('postponement.') else 'hold',
                                category=document['application_type'], reason=document['reason_category'],
                                source_file=document['filename'], status='rejected')
            db.add(item)
        previous_scope = approval_scope(item) if item else document.get('approval_scope')
        previous_status = item.status if item else None
        if target == 'approved':
            for key in ('start_date', 'end_date', 'education_record_id'):
                setattr(item, key, scope.get(key))
            if item.education_record_id is None:
                item.training_year = None
            with db.no_autoflush:
                validate_scope(db, item, required=True)
        next_scope = approval_scope(item) if item else document.get('approval_scope')
        markers = {}
        if item:
            if previous_scope != next_scope or previous_status != target:
                item.resolution_reported_at = None
                item.hold_ended_recalculated_at = None
            markers = {key: value.isoformat() if value else None
                       for key in ('resolution_reported_at', 'hold_ended_recalculated_at')
                       for value in [getattr(item, key)]}
        result = submissions.update_in_transaction(connection, submission_id, lambda current: correct_decision(
            current, decision, note=note, expected_revision=expected_revision, checks=checks, scope=next_scope,
            actor=recorded_actor(reviewer), reason=change_reason, resolution_markers=markers,
        ))
        if result.get('review_revision', 0) != expected_revision and item:
            item.status = target
            item.approved_at = (datetime.fromisoformat(result['approved_at']).replace(tzinfo=None)
                                if target == 'approved' else None)
            item.decided_by = recorded_actor(reviewer)
            db.flush()
            recalculate_person(db, item.person_id, 1, 'postponement_decision_revised', reviewer,
                               actor_user_id=actor_user_id)
        db.commit()
        return prepare_review(result)
    except Exception:
        db.rollback()
        raise
