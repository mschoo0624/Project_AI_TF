import type { DraftFields, DraftSources, Training } from './types'

export type Field = [key: string, label: string]

export const fieldGroups: { title: string; fields: Field[] }[] = [
  { title: '문서 정보', fields: [['number', '문서번호'], ['date', '작성일'], ['police', '수신 경찰서']] },
  { title: '1. 고발인', fields: [['commander', '부대장 성명'], ['complainant_address', '주소'], ['office_phone', '사무실 전화'], ['mobile_phone', '휴대폰']] },
  { title: '2. 피고발인', fields: [['name', '성명'], ['birth_digits', '주민번호 앞자리'], ['address', '현거주지'], ['phone', '휴대폰'], ['home_phone', '자택 전화'], ['work_phone', '사무실 전화'], ['reserve_unit', '예비군 소속부대'], ['rank', '예비역 계급'], ['military_number', '군번']] },
  { title: '4. 범죄사실', fields: [['offense', '범죄명'], ['law', '적용법조'], ['period', '훈련기간'], ['location', '훈련장소'], ['delivered_at', '소집통지서 전달일시'], ['deliverer', '전달자'], ['recipient', '수령자']] },
]

export const textFields: Field[] = [['summary', '범죄사실요약'], ['reason', '5. 고발이유'], ['evidence', '6. 증거자료']]
const authoritativeFields = ['number', 'police', 'commander', 'complainant_address', 'office_phone', 'mobile_phone']
export const manualTextDefaults = { offense: '예비군법 위반', law: '예비군법 제6조 제1항, 제15조 제9항 제1호' }

export function createBlankDraft(): DraftFields {
  const fields = [...fieldGroups.flatMap(group => group.fields), ...textFields, ['repeat', ''], ['repeat_source', ''], ['repeat_note', '']]
  return Object.fromEntries(fields.map(([key]) => [key, '']))
}

export function fieldMaxLength(key: string) {
  if (textFields.some(([name]) => name === key)) return 6000
  if (key === 'address') return 255
  if (key === 'repeat_note') return 1000
  return key === 'period' || key === 'reserve_unit' ? 1500 : 200
}

export function isLinkedField(key: string, manual = false) {
  return authoritativeFields.includes(key) || (!manual && key === 'military_number')
}

export function applyManualDefaults(current: DraftFields, defaults: DraftFields): DraftFields {
  return { ...current, ...Object.fromEntries(authoritativeFields.map(key => [key, defaults[key] ?? ''])),
    ...suggestRepeat(current, defaults.repeat ?? '') }
}

export function suggestRepeat(current: DraftFields, value: string): DraftFields {
  return current.repeat_source === 'manual' ? {} : { repeat: value, repeat_source: 'suggested' }
}

export function mergeAutomaticFields(current: DraftFields, previous: DraftFields | null, next: DraftFields, records: Training[] = [], previousRecords: Training[] = records): DraftFields {
  const changes = Object.fromEntries(Object.entries(next).filter(([key]) => {
    if (['repeat', 'repeat_source'].includes(key)) return false
    return authoritativeFields.includes(key) || key === 'military_number' || current[key] === (previous?.[key] ?? '')
  }))
  const merged = { ...current, ...changes, ...suggestRepeat(current, next.repeat ?? '') }
  if (current.summary === (previous?.summary ?? '') || current.summary === complaintSummary(current, previousRecords)) {
    merged.summary = complaintSummary(merged, records)
  }
  if (current.reason === (previous?.reason ?? '') || current.reason === complaintReason(current, previousRecords)) {
    merged.reason = complaintReason(merged, records)
  }
  return merged
}

export const formatTraining = (record: Training) =>
  `${trainingPeriod(record) || '훈련일 미확인'} / ${record.training_type} ${record.training_round}차 / ${record.service_year}년차`

function trainingKind(record: Training) {
  const type = record.training_type.normalize('NFKC').replace(/\s/g, '')
  if (['동원훈련I형', '동원훈련1형'].includes(type)) return 'type1'
  if (['동원훈련II형', '동원훈련2형', '동미참훈련'].includes(type)) return 'type2'
  return type
}

function dateText(day: string, omitYear = false) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day)
  if (!match) return day
  return `${omitYear ? '' : `${match[1]}. `}${Number(match[2])}. ${Number(match[3])}.`
}

function trainingDates(record: Training) {
  const dates = [...new Set(record.dates)].sort()
  if (!dates.length) return ''
  const first = dates[0], last = dates[dates.length - 1]
  if (dates.length > 1 && ['type1', 'type2'].includes(trainingKind(record))) {
    return `${dateText(first)} ~ ${dateText(last, first.slice(0, 4) === last.slice(0, 4))}`
  }
  return dates.map((day, index) => dateText(day, index > 0 && day.slice(0, 4) === dates[index - 1].slice(0, 4))).join(', ')
}

function hoursText(record: Training) {
  return record.scheduled_hours == null ? '' : `(${record.scheduled_hours}시간)`
}

export function trainingPeriod(record: Training) {
  return [trainingDates(record), hoursText(record)].filter(Boolean).join(' ')
}

function chronological(records: Training[]) {
  return [...records].sort((a, b) => ([...a.dates].sort().at(-1) ?? '').localeCompare([...b.dates].sort().at(-1) ?? '') || a.id - b.id)
}

function latestTraining(records: Training[]) {
  const latest = new Map<string, Training>()
  for (const record of chronological(records)) latest.set(trainingKind(record), record)
  return [...latest.values()]
}

function deliveredText(value?: string | null) {
  if (!value) return ''
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return ''
  const parts = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Seoul', year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(parsed)
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find(item => item.type === type)?.value ?? ''
  return `${part('year')}. ${Number(part('month'))}. ${Number(part('day'))}. ${part('hour')}:${part('minute')}`
}

function trainingTitle(record: Training, period?: string) {
  const editedHours = period?.match(/\(\d+(?:\.\d+)?시간\)$/)?.[0]
  return `${record.training_type} ${record.training_round}차${editedHours ?? hoursText(record)}`
}

export function trainingLaw(records: Training[]) {
  const clauses = records.map(record => {
    const type = trainingKind(record)
    if (type === 'type1') return '병역법 제50조 제3항, 제90조 제1항 제1호'
    if (['type2', '기본훈련', '작계훈련'].includes(type)) return manualTextDefaults.law
    return ''
  })
  return [...new Set(clauses.filter(Boolean))].join(', ')
}

function trainingOffense(records: Training[]) {
  return [...new Set(records.map(record => trainingKind(record) === 'type1' ? '병역법 위반'
    : ['type2', '기본훈련', '작계훈련'].includes(trainingKind(record)) ? manualTextDefaults.offense : '').filter(Boolean))].join(', ')
}

export function complaintSummary(fields: DraftFields, records: Training[] = []): string {
  if (!records.length) return ''
  const latest = latestTraining(records)
  const mainId = chronological(latest).at(-1)?.id
  return latest.map(record => {
    const received = record.id === mainId ? Boolean(fields.delivered_at?.trim() && fields.recipient?.trim()) : Boolean(record.delivered_at && record.recipient?.trim())
    const dates = latest.length === 1 ? fields.period.replace(/\s*\([^)]*시간\)$/, '') : trainingDates(record)
    const prefix = `피고발인은 ${fields.reserve_unit?.trim() ?? ''} 소속 예비군대원으로, ${dates} 실시하는 ${trainingTitle(record, latest.length === 1 ? fields.period : undefined)}`
    return received
      ? `${prefix}의 소집통지서를 수령하였으나 해당 훈련에 불참하였음.`
      : `${prefix}에 불참하였음.`
  }).join('\n')
}

export function complaintReason(fields: DraftFields, records: Training[] = []): string {
  const value = (key: string) => fields[key]?.trim() ?? ''
  if (!records.length && !value('period') && !value('location')) return ''
  const latest = latestTraining(records)
  const mainId = chronological(latest).at(-1)?.id
  const groups = new Map<string, { name: string; attempts: string[] }>()
  for (const record of chronological(records)) {
    const kind = trainingKind(record)
    const group = groups.get(kind) ?? { name: record.training_type, attempts: [] }
    const dates = record.id === mainId && latest.length === 1
      ? value('period').replace(/\s*\([^)]*시간\)$/, '') : trainingDates(record)
    group.attempts.push(`${record.training_round}차${dates ? `(${dates})` : ''}`)
    groups.set(kind, group)
  }
  const history = records.length
    ? [...groups.values()].map(group => `${group.name} ${group.attempts.join(', ')}`).join('; ') : '위 훈련'
  const received = records.length ? records.every(record => record.id === mainId
    ? value('delivered_at') && value('recipient') : deliveredText(record.delivered_at) && record.recipient?.trim())
    : value('delivered_at') && value('recipient')
  const approval = records.length && records.every(record => record.postponement_approved === false)
    ? '보류·연기 승인 내역은 없'
    : records.some(record => record.postponement_approved === true) ? '일부 훈련에 보류·연기 승인 내역이 있' : ''
  const absenceReasons = [...new Set(records.map(record => record.absence_reason?.trim() ?? '').filter(Boolean))]
  const reason = absenceReasons.length ? `불참 사유는 ${absenceReasons.join(', ')}임.` : ''
  const circumstances = approval ? `${approval}${reason ? `으며, ${reason}` : '음.'}` : reason
  const provisions = [...new Set(records.map(record => trainingKind(record) === 'type1' ? '제1호' : ['type2', '기본훈련', '작계훈련'].includes(trainingKind(record)) ? '제2호' : '').filter(Boolean))]
  if (!records.length) {
    if (value('law').includes('병역법')) provisions.push('제1호')
    if (value('law').includes('예비군법')) provisions.push('제2호')
  }
  const directive = provisions.length ? `예비군 교육훈련 훈령 제18조 제4항 ${provisions.join(', ')}` : ''
  const grounds = [value('law') ? '위 적용법조' : '', directive].filter(Boolean).join(' 및 ')
  return [
    `피고발인은 ${received ? '소집통지서를 수령하고도 ' : ''}${history}에 불참하였음.`,
    circumstances,
    grounds ? `${grounds}에 따라 고발함.` : '이에 고발함.',
  ].filter(Boolean).join(' ')
}

export function updateDraftFields(current: DraftFields, changes: DraftFields, records: Training[] = []): DraftFields {
  const next = { ...current, ...changes }
  if ('repeat' in changes) next.repeat_source = 'manual'
  if (!('reason' in changes) && current.reason === complaintReason(current, records)) next.reason = complaintReason(next, records)
  if (!('summary' in changes) && current.summary === complaintSummary(current, records)) next.summary = complaintSummary(next, records)
  return next
}

export function applySources(current: DraftFields, sources: DraftSources, records: Training[], now = new Date()): DraftFields {
  const latest = latestTraining(records)
  const last = chronological(latest).at(-1)
  const next = {
    ...current,
    ...sources.person,
    ...sources.document_defaults,
    ...suggestRepeat(current, sources.repeat),
    rank: sources.person.rank || current.rank,
    reserve_unit: sources.person.reserve_unit || current.reserve_unit,
    address: sources.person.address || current.address,
    period: latest.map(trainingPeriod).filter(Boolean).join(', '),
    location: last?.location || current.location,
    delivered_at: deliveredText(last?.delivered_at) || current.delivered_at,
    recipient: last?.recipient || current.recipient,
    deliverer: last?.deliverer || current.deliverer,
    date: current.date || `${now.getFullYear()}년 ${now.getMonth() + 1}월 ${now.getDate()}일`,
    offense: trainingOffense(records),
    law: trainingLaw(records),
  }
  const fresh = !current.military_number && !current.name && !current.reason && !current.summary
  return { ...next,
    summary: fresh || current.summary === complaintSummary(current, records) ? complaintSummary(next, records) : current.summary,
    reason: fresh || current.reason === complaintReason(current, records) ? complaintReason(next, records) : current.reason,
  }
}

export function draftSizeError(form: DraftFields, records: Training[]) {
  return records.length > 100 || ['period', 'summary', 'reason'].some(key => form[key].length > fieldMaxLength(key))
    ? '선택한 훈련의 내용이 한 고발장의 저장 한도를 넘었습니다. 포함할 훈련을 줄여서 나누어 작성하세요.' : ''
}

export const fieldsEqual = (current: DraftFields, saved: DraftFields) =>
  Object.keys(current).every(key => key === 'repeat_source'
    ? (current[key] || 'suggested') === (saved[key] || 'suggested') : current[key] === (saved[key] ?? ''))

// Server-assigned fields may differ after save or recovery; keep all editable input.
export const reconcileAuthoritativeFields = (current: DraftFields, saved: DraftFields): DraftFields => ({
  ...current,
  ...Object.fromEntries(authoritativeFields.map(key => [key, saved[key] ?? ''])),
  ...suggestRepeat(current, saved.repeat ?? ''),
})

const snapshotKey = (records: Training[]) => JSON.stringify([...records].sort((a, b) => a.id - b.id)
  .map(record => Object.fromEntries(Object.entries(record).sort(([a], [b]) => a.localeCompare(b)))))

export const sameTraining = (left: Training[], right: Training[]) => snapshotKey(left) === snapshotKey(right)
