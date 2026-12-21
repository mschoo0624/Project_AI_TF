"""Shared review checks and mutations for a caller-owned transaction."""
from fastapi import HTTPException

from . import submissions
from .decision_history import append_history, ensure_history, snapshot
from .verification import rules_catalog


def require_complete(item):
    if item.get('analysis_state', 'completed') != 'completed':
        raise HTTPException(409, '분석 완료된 문서만 검토할 수 있습니다.')


def prepare_review(item):
    ensure_history(item)
    rules = rules_catalog()
    item['review_items'] = rules['types'][item['application_type']].get('review_items', [])
    item.setdefault('analysis_state', 'completed')
    item.setdefault('review_revision', 0)
    if item.get('review_rules_version') != rules['version']:
        item['review_checks'] = {}
    item.setdefault('review_checks', {})
    return item


def check_revision(item, expected_revision):
    if expected_revision is not None and item.get('review_revision', 0) != expected_revision:
        raise HTTPException(409, '검토 기록이 변경되었습니다. 새로고침 후 다시 확인하세요.')


def require_approval_checks(item):
    if not item.get('military_number'):
        raise HTTPException(422, '먼저 대상자를 연결하세요.')
    prepare_review(item)
    if not item['review_items'] or not all(item['review_checks'].get(check['id']) is True for check in item['review_items']):
        raise HTTPException(409, '모든 근거 항목을 확인해야 최종 승인할 수 있습니다.')


def apply_decision(item, decision, note=None, expected_revision=None, *, actor=None, scope=None, checks=None):
    """Validate and mutate a loaded row; persistence is the caller's responsibility."""
    if decision not in {'approved', 'declined'}:
        raise ValueError('Unsupported review decision')
    require_complete(item)
    if item['status'] == decision:
        return item
    if item['status'] != 'pending':
        raise HTTPException(409, '이미 처리된 신청입니다.')
    check_revision(item, expected_revision)
    before = snapshot(item)
    rules = rules_catalog()
    checks = {} if checks is None else checks
    allowed = {entry['id'] for entry in rules['types'][item['application_type']].get('review_items', [])}
    if not checks.keys() <= allowed or any(type(value) is not bool for value in checks.values()):
        raise HTTPException(422, '알 수 없거나 올바르지 않은 검토 항목입니다.')
    # Pending checks belong to the caller's session. Persist them only together
    # with this final decision, never reuse another session's stored draft.
    item.update(review_checks=dict(checks), review_rules_version=rules['version'])
    if decision == 'approved':
        require_approval_checks(item)
    timestamp = submissions.now()
    item.update(status=decision, decided_at=timestamp, note=note,
                confirmation_requested=False, review_revision=item.get('review_revision', 0)+1)
    if decision == 'approved':
        item['approved_at'] = timestamp
    item['decided_by'] = actor
    if scope is not None:
        item['approval_scope'] = scope
    append_history(item, 'initial', before, at=timestamp, actor=actor)
    return item


def correct_decision(item, decision, *, note, expected_revision, checks, scope,
                     actor, reason, resolution_markers=None):
    require_complete(item)
    if item['status'] not in {'approved', 'declined', 'revoked'}:
        raise HTTPException(409, '처리 완료된 문서만 결과를 수정할 수 있습니다.')
    check_revision(item, expected_revision)
    ensure_history(item)
    before = snapshot(item)
    rules = rules_catalog()
    allowed = {entry['id'] for entry in rules['types'][item['application_type']].get('review_items', [])}
    if not checks.keys() <= allowed:
        raise HTTPException(422, '알 수 없는 검토 항목입니다.')
    item.update(review_checks=checks, review_rules_version=rules['version'])
    if decision == 'approved':
        require_approval_checks(item)
    if (before['status'] == decision and before['note'] == note
            and before['scope'] == scope and before['review_checks'] == checks):
        raise HTTPException(422, '변경된 처리 내용이 없습니다.')
    timestamp = submissions.now()
    item.update(status=decision, note=note, approval_scope=scope, decided_by=actor,
                decided_at=timestamp, approved_at=timestamp if decision == 'approved' else None,
                revoked_at=None, confirmation_requested=False,
                review_revision=item.get('review_revision', 0)+1,
                **(resolution_markers or {}))
    append_history(item, 'correction', before, at=timestamp, actor=actor, reason=reason)
    return item


def revoke_decision(item, note=None, *, actor=None):
    if item['status'] == 'revoked':
        return item
    if item['status'] != 'approved':
        raise HTTPException(409, '승인된 신청만 취소할 수 있습니다.')
    ensure_history(item)
    before = snapshot(item)
    timestamp = submissions.now()
    item.update(status='revoked', revoked_at=timestamp, decided_at=timestamp,
                decided_by=actor, confirmation_requested=False,
                review_revision=item.get('review_revision', 0)+1)
    if note is not None:
        item['note'] = note
    append_history(item, 'revocation', before, at=timestamp, actor=actor)
    return item


def linked_postponement(connection, submission_id):
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='postponement'").fetchone():
        return None
    row = connection.execute('SELECT id FROM postponement WHERE classifier_submission_id=?', (submission_id,)).fetchone()
    return row[0] if row else None
