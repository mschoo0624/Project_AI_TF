"""Shared review checks and mutations for a caller-owned transaction."""
from fastapi import HTTPException

from . import submissions
from .verification import rules_catalog


def require_complete(item):
    if item.get('analysis_state', 'completed') != 'completed':
        raise HTTPException(409, '분석 완료된 문서만 검토할 수 있습니다.')


def prepare_review(item):
    rules = rules_catalog()
    item['review_items'] = rules['types'][item['application_type']].get('review_items', [])
    item.setdefault('analysis_state', 'completed')
    item.setdefault('review_revision', 0)
    if item.get('review_rules_version') != rules['version']:
        item['review_checks'] = {}
    item.setdefault('review_checks', {})
    return item


def apply_decision(item, decision, note=None, expected_revision=None):
    """Validate and mutate a loaded row; persistence is the caller's responsibility."""
    if decision not in {'approved', 'declined'}:
        raise ValueError('Unsupported review decision')
    require_complete(item)
    if item['status'] == decision:
        return item
    if item['status'] != 'pending':
        raise HTTPException(409, '이미 처리된 신청입니다.')
    if expected_revision is not None and item.get('review_revision', 0) != expected_revision:
        raise HTTPException(409, '검토 기록이 변경되었습니다. 새로고침 후 다시 확인하세요.')
    if decision == 'approved':
        if not item.get('military_number'):
            raise HTTPException(422, '먼저 대상자를 연결하세요.')
        prepare_review(item)
        if not item['review_items'] or not all(item['review_checks'].get(check['id']) is True for check in item['review_items']):
            raise HTTPException(409, '모든 근거 항목을 확인해야 최종 승인할 수 있습니다.')
    timestamp = submissions.now()
    item.update(status=decision, decided_at=timestamp, note=note,
                confirmation_requested=False, review_revision=item.get('review_revision', 0)+1)
    if decision == 'approved':
        item['approved_at'] = timestamp
    return item


def revoke_decision(item, note=None):
    if item['status'] == 'revoked':
        return item
    if item['status'] != 'approved':
        raise HTTPException(409, '승인된 신청만 취소할 수 있습니다.')
    item.update(status='revoked', revoked_at=submissions.now(), confirmation_requested=False,
                review_revision=item.get('review_revision', 0)+1)
    if note is not None:
        item['note'] = note
    return item


def linked_postponement(connection, submission_id):
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='postponement'").fetchone():
        return None
    row = connection.execute('SELECT id FROM postponement WHERE classifier_submission_id=?', (submission_id,)).fetchone()
    return row[0] if row else None
