"""Editable daily-log tables built from recorded facts, without changing business data."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.models.annual_status import AnnualStatus
from user.app.models.formation_history_status import FormationHistoryStatus
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.services.person_status import current_review_statuses
from user.app.services.training import TrainingInputs


SECTION_TITLES = {
    'resource_status': '자원현황',
    'resource_changes': '자원증감내역',
    'unavailable': '예비군 불용자원현황',
    'training': '교육훈련실시사항',
    'references': '주요참고사항',
}
MAX_ROWS = 300
MAX_ITEM_LENGTH = 200
MAX_CONTENT_LENGTH = 6000
MAX_DOCUMENT_BYTES = 500 * 1024
KST = timezone(timedelta(hours=9))


class DigitalRow(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: StrictStr = Field(min_length=1, max_length=200)
    item: StrictStr = Field(max_length=MAX_ITEM_LENGTH)
    content: StrictStr = Field(max_length=MAX_CONTENT_LENGTH)


class DigitalSection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    key: Literal['resource_status', 'resource_changes', 'unavailable', 'training', 'references']
    title: StrictStr
    rows: list[DigitalRow] = Field(max_length=MAX_ROWS)

    @model_validator(mode='after')
    def validate_section(self) -> 'DigitalSection':
        if self.title != SECTION_TITLES[self.key]:
            raise ValueError('업무일지 항목 이름이 올바르지 않습니다.')
        if len({row.id for row in self.rows}) != len(self.rows):
            raise ValueError('같은 항목 안의 행 ID는 중복될 수 없습니다.')
        return self


class DigitalContent(BaseModel):
    model_config = ConfigDict(extra='forbid')
    schema_version: Literal[1] = 1
    sections: list[DigitalSection] = Field(min_length=5, max_length=5)

    @model_validator(mode='after')
    def validate_document(self) -> 'DigitalContent':
        if {section.key for section in self.sections} != set(SECTION_TITLES):
            raise ValueError('업무일지의 다섯 항목을 중복 없이 포함하세요.')
        size = len(json.dumps(self.model_dump(), ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
        if size > MAX_DOCUMENT_BYTES:
            raise ValueError('디지털 업무일지 내용은 전체 500 KiB 이하여야 합니다.')
        return self


def validate_content(value: dict) -> dict:
    content = DigitalContent.model_validate(value).model_dump()
    sections = {section['key']: section for section in content['sections']}
    content['sections'] = [sections[key] for key in SECTION_TITLES]
    return content


def collect_population(db: Session, day: str) -> dict:
    """Capture current population only; the caller decides when to persist it."""
    selected_day = date.fromisoformat(day)
    people = list(db.scalars(select(Person).order_by(Person.military_number)))
    source = {person.military_number: TrainingInputs() for person in people}
    if people:
        identifiers = list(source)
        for row in db.scalars(select(AnnualStatus).where(AnnualStatus.person_id.in_(identifiers))):
            source[row.person_id].annual[row.service_year] = row
        for row in db.scalars(select(FormationHistoryStatus).where(FormationHistoryStatus.person_id.in_(identifiers))):
            source[row.person_id].formation_history[row.service_year] = row.mobilization_status
        for row in db.scalars(select(Postponement).where(
            Postponement.person_id.in_(identifiers), Postponement.status == 'approved',
        )):
            source[row.person_id].approved.append(row)
    resources = Counter()
    unavailable = Counter()
    for person in people:
        branch = (person.branch or '').strip() or '미등록'
        rank = (person.rank or '').strip() or '미등록'
        resources[(branch, rank)] += 1
        statuses = set(current_review_statuses(person, source[person.military_number], selected_day))
        if person.status == 'overseas':
            statuses.add('국외 체류')
        elif person.status == 'inactive':
            statuses.add('비활성')
        elif person.status == 'on_leave':
            statuses.add('휴가 중')
        for status in statuses:
            unavailable[(branch, status)] += 1
    return {
        'total_people': len(people),
        'resource_status': [{'branch': branch, 'rank': rank, 'count': count}
                            for (branch, rank), count in sorted(resources.items())],
        'unavailable': [{'branch': branch, 'status': status, 'count': count}
                        for (branch, status), count in sorted(unavailable.items())],
    }


def _population_id(section: str, values: list[str]) -> str:
    digest = sha256(json.dumps(values, ensure_ascii=False).encode('utf-8')).hexdigest()
    return f'{section}:{digest}'


def _display(value) -> str:
    if value is None:
        return ''
    if isinstance(value, bool):
        return '예' if value else '아니요'
    if isinstance(value, list):
        return ', '.join(_display(item) for item in value)
    if isinstance(value, dict):
        return ' / '.join(f'{key}: {_display(item)}' for key, item in value.items() if item is not None)
    return str(value)


def _event_time(event: dict) -> str:
    stamp = str(event.get('occurred_at') or '')
    try:
        parsed = datetime.fromisoformat(stamp)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(KST)
        return parsed.strftime('%Y-%m-%d %H:%M')
    except ValueError:
        return stamp


def _event_text(event: dict) -> tuple[str, str]:
    details = event.get('details') or {}
    label = str(details.get('처리 내용') or event.get('summary') or '')
    item = ' · '.join(value for value in (_event_time(event), label) if value)
    # Keep long source summaries as content instead of silently shortening them.
    lines = []
    if len(item) > MAX_ITEM_LENGTH:
        item = _event_time(event)
        lines.append(label)
    for person in event.get('people') or []:
        identity = ' · '.join(str(person.get(key) or '') for key in ('name', 'military_number', 'branch', 'rank') if person.get(key))
        if identity and identity not in lines:
            lines.append(identity)
    summary = str(event.get('summary') or '')
    if summary and summary != label and summary not in lines:
        lines.append(summary)
    for key, value in details.items():
        if key not in {'처리 내용', '변경 항목'} and value is not None:
            lines.append(f'{key}: {_display(value)}')
    for change in details.get('변경 항목') or []:
        if change.get('항목') == '저장 버전':
            continue
        subject = str(change.get('대상') or '')
        field = str(change.get('항목') or '')
        before, after = _display(change.get('이전')), _display(change.get('이후'))
        lines.append(f'{subject} · {field}: {before} → {after}'.strip(' ·'))
    return item, '\n'.join(lines)


def _event_rows(event: dict) -> list[dict]:
    item, content = _event_text(event)
    pieces = [content[index:index + MAX_CONTENT_LENGTH] for index in range(0, len(content), MAX_CONTENT_LENGTH)] or ['']
    identifier = f'event:{event["id"]}'
    return [{'id': identifier if index == 0 else f'{identifier}:{index}', 'item': item, 'content': text}
            for index, text in enumerate(pieces)]


def build_digital(day: str, events: list[dict], population: dict | None) -> dict:
    """Keep accounting snapshots separate from the actual processing events."""
    date.fromisoformat(day)
    sections = {key: {'key': key, 'title': title, 'rows': []} for key, title in SECTION_TITLES.items()}
    if population is not None:
        for row in population.get('resource_status', []):
            identity = [row['branch'], row['rank']]
            sections['resource_status']['rows'].append({
                'id': _population_id('resource_status', identity),
                'item': ' · '.join(identity), 'content': f'{row["count"]}명',
            })
        for row in population.get('unavailable', []):
            identity = [row['branch'], row['status']]
            sections['unavailable']['rows'].append({
                'id': _population_id('unavailable', identity),
                'item': ' · '.join(identity), 'content': f'{row["count"]}명',
            })
    for event in events:
        category = event.get('category')
        action = str(event.get('action') or '').rsplit('.', 1)[-1]
        if (category == 'personnel' and action in {'create', 'delete'}) or (category == 'transfer_in' and action == 'confirm'):
            key = 'resource_changes'
        elif category == 'training' and action in {'results', 'schedule_complete'}:
            key = 'training'
        else:
            key = 'references'
        sections[key]['rows'].extend(_event_rows(event))
    return {'schema_version': 1, 'sections': list(sections.values())}


def merge_digital(edited: dict | None, baseline: dict | None, current: dict) -> dict:
    """Refresh untouched automatic rows; preserve explicit edits, deletions and additions."""
    if edited is None:
        return deepcopy(current)
    previous = {section['key']: section for section in (baseline or {}).get('sections', [])}
    authored = {section['key']: section for section in edited.get('sections', [])}
    result = []
    for section in current['sections']:
        key = section['key']
        old = {row['id']: row for row in previous.get(key, {}).get('rows', [])}
        latest = {row['id']: row for row in section['rows']}
        written = authored.get(key, {}).get('rows', [])
        written_ids = {row['id'] for row in written}
        deleted = old.keys() - written_ids
        rows = []
        for row in written:
            identifier = row['id']
            if identifier in old and row == old[identifier]:
                if identifier in latest:
                    rows.append(latest[identifier])
            else:
                rows.append(row)
        rows.extend(row for row in section['rows'] if row['id'] not in written_ids and row['id'] not in deleted)
        result.append({'key': key, 'title': section['title'], 'rows': deepcopy(rows)})
    return {'schema_version': 1, 'sections': result}
