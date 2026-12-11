"""Append-only decision snapshots kept with the submitted document."""

from copy import deepcopy


SCOPE_FIELDS = ('start_date', 'end_date', 'education_record_id', 'training_year')
SNAPSHOT_FIELDS = ('status', 'note', 'decided_at', 'approved_at', 'revoked_at',
                   'resolution_reported_at', 'hold_ended_recalculated_at')


def actor_name(value):
    return value if value and value != 'unauthenticated' else None


def snapshot(item):
    return {**{key: item.get(key) for key in SNAPSHOT_FIELDS},
            'scope': deepcopy(item.get('approval_scope')),
            'review_checks': deepcopy(item.get('review_checks', {}))}


def ensure_history(item):
    """Preserve only the surviving legacy state; never invent lost earlier decisions."""
    history = item.setdefault('decision_history', [])
    if not history and item.get('status') in {'approved', 'declined', 'revoked'}:
        timestamp = (item.get('revoked_at') if item['status'] == 'revoked' else
                     item.get('decided_at') or item.get('approved_at'))
        history.append({'action': 'initial', 'at': timestamp,
                        'actor': actor_name(item.get('decided_by')), 'reason': None,
                        'legacy': True, 'before': None, 'after': snapshot(item)})
    return item


def append_history(item, action, before, *, at, actor=None, reason=None):
    item.setdefault('decision_history', []).append({
        'action': action, 'at': at, 'actor': actor_name(actor), 'reason': reason,
        'before': deepcopy(before), 'after': snapshot(item),
    })


def enrich_legacy(item, connection):
    """Read existing business scope before displaying or preserving a legacy decision."""
    if item.get('status') not in {'approved', 'declined', 'revoked'}:
        return ensure_history(item)
    columns = {row[1] for row in connection.execute('PRAGMA table_info(postponement)')}
    fields = (*SCOPE_FIELDS, 'decided_by', 'approved_at',
              'resolution_reported_at', 'hold_ended_recalculated_at')
    if {'classifier_submission_id', *fields} <= columns:
        row = connection.execute(
            f'SELECT {", ".join(fields)} FROM postponement WHERE classifier_submission_id=?',
            (item['id'],),
        ).fetchone()
        if row:
            values = dict(zip(fields, row))
            if 'approval_scope' not in item:
                item['approval_scope'] = {key: values[key] for key in SCOPE_FIELDS}
            for key in ('decided_by', 'approved_at'):
                if item.get(key) is None:
                    item[key] = values[key]
            for key in ('resolution_reported_at', 'hold_ended_recalculated_at'):
                item[key] = values[key]
    return ensure_history(item)
