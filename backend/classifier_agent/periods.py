"""Suggest editable application dates from evidence and the shared rule catalog."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
import re

from . import submissions
from .verification import Evaluation, rules_catalog


def _empty_endpoint():
    return {'value': None, 'basis': '', 'evidence': [], 'fields': []}


def _empty_date_evidence():
    return {key: _empty_endpoint() for key in ('start_date', 'end_date')}


def _unique(values):
    result = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


@dataclass
class PeriodCandidate:
    start: date | None
    end: date | None
    label: str
    date_evidence: dict


def _duration_end(start, count, unit):
    if not 0 < count <= 36500:
        raise ValueError('기간의 수치를 확인하세요.')
    if unit in ('일', '주'):
        return start + timedelta(days=count * (7 if unit == '주' else 1) - 1)
    if unit not in ('개월', '년'):
        raise ValueError('기간 단위를 확인하세요.')
    months = count * (12 if unit == '년' else 1)
    year, month = divmod(start.year * 12 + start.month - 1 + months, 12)
    month += 1
    # Calendar months, not an invented 30-day approximation; start is day one.
    last = monthrange(year, month)[1]
    if start.day > last:
        return date(year, month, last)
    return date(year, month, start.day) - timedelta(days=1)


class PeriodEvidence:
    def __init__(self, item):
        self.evaluation = Evaluation([item.get('extraction') or {}], {})
        self.cache = {}
        self.sources = {}

    def label(self, field):
        return self.evaluation.definitions.get(field, {}).get('label', field)

    def endpoint(self, value, basis, fields):
        if value is None:
            return _empty_endpoint()
        # Only fields selected by this candidate supply endpoint provenance.
        # The legacy sources collection also contains rejected/unused branches.
        fields = list(dict.fromkeys(fields))
        proof = [entry for field in fields for entry in self.cache.get(field, (None, None, []))[2]]
        return {'value': value.isoformat(), 'basis': basis,
                'evidence': _unique(proof), 'fields': fields}

    def direct_endpoint(self, value, field, select=None):
        selection = {'min': '가장 이른 날짜', 'max': '마지막 날짜'}.get(select, '날짜')
        return self.endpoint(value, f'{self.label(field)}: 문서에 기재된 {selection} {value}', [field])

    def read(self, field):
        if not field:
            return None
        if field not in self.cache:
            self.cache[field] = self.evaluation.read_raw(field)
        value, state, proof = self.cache[field]
        if proof:
            self.sources[field] = {'field': field,
                                   'label': self.label(field),
                                   'evidence': proof}
        if state == 'review':
            raise ValueError(f'{self.label(field)}의 원문 근거 또는 상충 값을 확인하세요.')
        return value if state == 'pass' else None

    def day(self, field, select=None):
        value = self.read(field)
        return Evaluation.date_endpoint(value, select) if value is not None else None

    def matches(self, condition):
        if not condition:
            return True
        if 'any' in condition:
            return any(self.matches(child) for child in condition['any'])
        if 'all' in condition:
            return all(self.matches(child) for child in condition['all'])
        value = self.read(condition['field'])
        compact = lambda text: re.sub(r'\s+', '', str(text))
        return value is not None and compact(value) in {compact(v) for v in condition['accepted']}

    def duration(self, rule):
        text = self.read(rule['text_field'])
        if text is None:
            return None, None, _empty_date_evidence()
        if not isinstance(text, str):
            raise ValueError('문서에 기재된 기간을 확인하세요.')
        if rule.get('exclude_pattern') and re.search(rule['exclude_pattern'], text):
            raise ValueError('조건부·부정 표현이 포함된 기간은 담당자 확인이 필요합니다.')
        matches = list(re.finditer(rule['duration_pattern'], text))
        if not matches:
            return None, None, _empty_date_evidence()
        values = {(int(match['count']), match['unit']) for match in matches}
        if len(values) != 1:
            raise ValueError('서로 다른 기간이 기재되어 있어 적용할 기간을 확인해야 합니다.')
        count, unit = values.pop()
        anchors = rule.get('anchor_fields', {})
        # Only the clause introducing this duration supplies its anchor. Earlier
        # aftercare instructions (e.g. after removing a cast) are not its start.
        prefixes = [re.split(r'[,;\n]|(?<=[.!?])\s+(?!\d)', text[:match.start()])[-1]
                    for match in matches]
        compact = re.sub(r'\s+', '', ' '.join(prefixes))
        remaining = compact
        explicit, anchor_labels = [], []
        for label, field in anchors.items():
            pattern = re.escape(label.removesuffix('일')) + r'(?:일)?(?:을|를)?(?:기준으로|기준|로부터|부터|이후|후)'
            if re.search(pattern, compact):
                if field not in explicit:
                    explicit.append(field)
                    anchor_labels.append(label)
                remaining = re.sub(pattern, '', remaining)
        literal_pattern = r'(\d{4})[.년/-](\d{1,2})[.월/-](\d{1,2})[.일]?\)?(?:로)?부터'
        literal_dates = re.findall(literal_pattern, compact)
        remaining = re.sub(literal_pattern, '', remaining).replace('향후', '').replace('추후', '')
        # Unsupported explicit anchors such as 재진 후 / 수술을 받은 날부터
        # need confirmation, not a silent substitution of the diagnosis date.
        if re.search(r'부터|기준|이후|후', remaining):
            raise ValueError('문서에 명시된 기간 시작기점의 날짜를 확인하세요.')
        starts = {date(*map(int, components)) for components in literal_dates}
        anchor_fields = list(explicit)
        if literal_dates:
            anchor_labels.append('소견에 명시된 시작일')
        for field in explicit:
            value = self.day(field)
            if value is None:
                raise ValueError('문서에 명시된 기간 시작기점의 날짜가 없습니다.')
            starts.add(value)
        if not explicit and not literal_dates:
            field = rule['anchor_field']
            value = self.day(field)
            if value is not None:
                starts.add(value)
                anchor_fields.append(field)
                anchor_labels.append(next((label for label, key in anchors.items() if key == field), self.label(field)))
        if len(starts) != 1:
            raise ValueError('기간 시작기점이 없거나 서로 다릅니다.')
        start = starts.pop()
        end = _duration_end(start, count, unit)
        fields = [*anchor_fields, rule['text_field']]
        anchor = f'{"·".join(anchor_labels)} {start}'
        start_basis = (f'치료 소견의 기산점: {anchor}' if explicit or literal_dates
                       else f'별도 기산점이 없어 {anchor} 적용')
        duration = f'{count}{unit}'
        if unit == '주':
            duration += f'({count * 7}일)'
        elif unit in ('개월', '년'):
            duration += '(달력 기준)'
        return start, end, {
            'start_date': self.endpoint(start, start_basis, fields),
            'end_date': self.endpoint(end, f'{anchor} 기준 {duration}, 시작일 포함 → {end}', fields),
        }

    def candidate(self, rule):
        if not self.matches(rule.get('when')):
            return None
        if rule.get('fallback_for') and self.read(rule['fallback_for']) is not None:
            return None
        op = rule['op']
        if op == 'manual':
            return None
        if op == 'range':
            start = self.day(rule.get('start_field'), rule.get('start_select'))
            end = self.day(rule.get('end_field'), rule.get('end_select'))
            date_evidence = {
                'start_date': self.direct_endpoint(start, rule.get('start_field'), rule.get('start_select')),
                'end_date': self.direct_endpoint(end, rule.get('end_field'), rule.get('end_select')),
            }
        elif op == 'window':
            day = self.day(rule['field'])
            if day is None:
                return None
            start, end = day - timedelta(days=rule.get('before', 0)), day + timedelta(days=rule.get('after', 0))
            anchor = f'{self.label(rule["field"])} {day}'
            before, after = rule.get('before', 0), rule.get('after', 0)
            before_label = f'{before}일 전' if before else '당일'
            after_label = f'{after}일 후' if after else '당일'
            date_evidence = {
                'start_date': self.endpoint(start, f'{anchor} 기준 {before_label} → {start}', [rule['field']]),
                'end_date': self.endpoint(end, f'{anchor} 기준 {after_label} → {end}', [rule['field']]),
            }
        elif op == 'duration':
            start, end, date_evidence = self.duration(rule)
        else:
            raise ValueError('지원하지 않는 기간 규칙입니다.')
        if start is not None and end is not None and end < start:
            raise ValueError('문서의 종료일이 시작일보다 빠릅니다. 기재된 기간을 확인하세요.')
        return PeriodCandidate(start, end, rule['label'], date_evidence) if start or end else None


def document_period(item):
    """Compute the evidence interval for training comparisons independently of receipt."""
    spec = rules_catalog()['types'].get(item.get('application_type'), {}).get('period', {})
    result = {'start_date': None, 'end_date': None, 'status': 'needs_review',
              'basis': spec.get('basis', ''), 'warnings': [], 'sources': [],
              'date_evidence': _empty_date_evidence(),
              'end_condition': spec.get('end_condition'), 'ongoing': False,
              'provision': spec.get('provision', ''), 'source_url': spec.get('source_url'),
              'effective_date': spec.get('effective_date')}
    if not spec:
        result['warnings'] = ['신청 유형의 기간 기준을 담당자가 확인하세요.']
        return result
    if item.get('analysis_state') != 'completed' or not item.get('extraction'):
        result['warnings'] = ['문서 분석 완료 후 기간을 확인할 수 있습니다.']
        return result
    evidence = PeriodEvidence(item)
    candidates, errors = [], []
    for rule in spec.get('children', []):
        try:
            candidate = evidence.candidate(rule)
            if candidate:
                candidates.append(candidate)
        except (ValueError, TypeError, KeyError, OverflowError) as error:
            errors.append(f'{rule.get("label", "기간")}: {error}')
    complete = [value for value in candidates if value.start and value.end]
    selected = complete or candidates
    bounds = {(value.start, value.end) for value in selected}
    if complete and any((value.start and value.start != full.start) or (value.end and value.end != full.end)
                        for value in candidates for full in complete):
        errors.append('문서의 일부 날짜가 계산된 기간과 다릅니다. 시작일·종료일의 적용 근거를 확인하세요.')
    if len(bounds) > 1:
        errors.append('문서의 기간 근거가 여러 개입니다. 적용할 기간을 직접 확인하세요: ' +
                      '; '.join(f'{value.label} {value.start or "미기재"} ~ {value.end or "미기재"}' for value in selected))
    result['sources'] = list(evidence.sources.values())
    result['warnings'] = list(spec.get('warnings', [])) + errors
    if errors:
        return result
    if bounds:
        start, end = bounds.pop()
        result.update(start_date=start.isoformat() if start else None,
                      end_date=end.isoformat() if end else None,
                      status='suggested' if start and end else 'partial')
        result['basis'] = ' · '.join(dict.fromkeys(value.label for value in selected))
        for key in ('start_date', 'end_date'):
            endpoints = [value.date_evidence[key] for value in selected if value.date_evidence[key]['value']]
            if endpoints:
                result['date_evidence'][key] = {
                    'value': result[key],
                    'basis': ' · '.join(dict.fromkeys(endpoint['basis'] for endpoint in endpoints)),
                    'evidence': _unique(entry for endpoint in endpoints for entry in endpoint['evidence']),
                    'fields': _unique(field for endpoint in endpoints for field in endpoint['fields']),
                }
    else:
        # The reviewer can supply a missing date. Conflicting evidence returned early above.
        result['status'] = 'partial'
    if spec.get('end_condition') == 'employment_ends' and not result['end_date']:
        try:
            result['ongoing'] = evidence.read('current_employment') is True
        except (ValueError, TypeError, KeyError) as error:
            result['warnings'].append(str(error))
            result['status'] = 'needs_review'
        if result['ongoing']:
            result['date_evidence']['end_date'] = {
                'value': None, 'basis': '현재 재직 중: 퇴직·면직 등 보류사유가 해소되는 날까지',
                'evidence': evidence.cache['current_employment'][2], 'fields': ['current_employment'],
            }
            if result['start_date']:
                result['status'] = 'suggested'
        result['sources'] = list(evidence.sources.values())
    return result


def suggest_period(item):
    """Use the application receipt as the editable start, retaining the document-derived end."""
    result = document_period(item)
    if item.get('analysis_state') != 'completed' or not item.get('extraction'):
        return result

    if result.get('end_condition') == 'employment_ends':
        result['basis'] = '경찰·소방공무원 신분 취득일부터 보류사유 해소일까지'
        if not result['start_date']:
            result['warnings'].append('재직 시작일을 증명서에서 확인하여 입력하세요.')
        if not result['end_date'] and not result['ongoing']:
            result['warnings'].append('현재 재직 여부 또는 퇴직·면직 등 보류사유 해소일을 확인하세요.')
        return result

    start = submissions.received_on(item)
    result['start_date'] = start
    if start:
        field = 'received_on' if item.get('received_on') else 'created_at'
        label = '신청 접수일' if field == 'received_on' else '접수일 기록이 없어 업로드일(한국시간) 적용'
        result['date_evidence']['start_date'] = {
            'value': start, 'basis': f'{label} {start}', 'evidence': [], 'fields': [field],
        }
        result['sources'].insert(0, {'field': field, 'label': label, 'evidence': []})
    else:
        result['date_evidence']['start_date'] = _empty_endpoint()
        result['warnings'].append('신청 접수일을 확인할 수 없습니다. 적용 시작일을 직접 입력하세요.')

    end = result['end_date']
    result['basis'] = '신청 접수일부터 문서상 사유 종료일까지'
    if start and end and end < start:
        result['warnings'].append(f'문서상 종료일({end})이 신청 접수일({start})보다 빠릅니다. 적용 기간을 확인하세요.')
        result['end_date'] = None
        result['date_evidence']['end_date'] = _empty_endpoint()
        result['status'] = 'needs_review'
    elif result['status'] != 'needs_review':
        result['status'] = 'suggested' if start and end else 'partial'
        if not end:
            result['warnings'].append('종료일을 확정할 근거가 없습니다. 담당자가 확인하여 입력하세요.')
    return result
