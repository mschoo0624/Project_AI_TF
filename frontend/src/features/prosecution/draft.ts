import type { DraftFields, DraftSources, Training } from './types'

export type Field = [key: string, label: string]

export const fieldGroups: { title: string; fields: Field[] }[] = [
  { title: '문서 정보', fields: [['number', '문서번호'], ['date', '작성일'], ['police', '수신 경찰서']] },
  { title: '1. 고발인', fields: [['commander', '부대장 성명'], ['complainant_address', '주소'], ['office_phone', '사무실 전화'], ['mobile_phone', '휴대폰']] },
  { title: '2. 피고발인', fields: [['name', '성명'], ['birth_digits', '주민번호 앞자리'], ['address', '현거주지'], ['phone', '휴대폰'], ['home_phone', '자택 전화'], ['work_phone', '사무실 전화'], ['reserve_unit', '예비군 소속부대'], ['rank', '예비역 계급'], ['military_number', '군번']] },
  { title: '4. 범죄사실', fields: [['offense', '범죄명'], ['law', '적용법조'], ['period', '훈련기간'], ['location', '훈련장소'], ['delivered_at', '소집통지서 전달일시'], ['deliverer', '전달자'], ['recipient', '수령자']] },
]

export const textFields: Field[] = [['summary', '범죄사실요약'], ['reason', '5. 고발이유'], ['evidence', '6. 증거자료']]
const authoritativeFields = ['number', 'police', 'commander', 'complainant_address', 'office_phone', 'mobile_phone', 'repeat']

export function createBlankDraft(): DraftFields {
  const fields = [...fieldGroups.flatMap(group => group.fields), ...textFields, ['repeat', '']]
  return Object.fromEntries(fields.map(([key]) => [key, '']))
}

export function fieldMaxLength(key: string) {
  if (textFields.some(([name]) => name === key)) return 6000
  if (key === 'address') return 255
  return key === 'period' || key === 'reserve_unit' ? 1500 : 200
}

export function isLinkedField(key: string, manual = false) {
  return authoritativeFields.includes(key) || (!manual && key === 'military_number')
}

export function applyManualDefaults(current: DraftFields, defaults: DraftFields): DraftFields {
  return { ...current, ...Object.fromEntries(authoritativeFields.map(key => [key, defaults[key] ?? ''])) }
}

export function mergeAutomaticFields(current: DraftFields, previous: DraftFields | null, next: DraftFields): DraftFields {
  const changes = Object.fromEntries(Object.entries(next).filter(([key]) =>
    authoritativeFields.includes(key) || key === 'military_number'
    || current[key] === (previous?.[key] ?? '')))
  return updateDraftFields(current, changes)
}

export const formatTraining = (record: Training) =>
  `${(mobilizationPeriod(record) ?? record.dates.join(', ')) || '훈련일 미확인'} / ${record.training_type} ${record.training_round}차 / ${record.service_year}년차`

function mobilizationPeriod(record: Training): string | null {
  const type = record.training_type.normalize('NFKC').replace(/\s/g, '')
  if (!['동원훈련I형', '동원훈련1형', '동원훈련II형', '동원훈련2형'].includes(type)) return null
  const dates = [...new Set(record.dates)].sort()
  return dates.length ? `${dates[0].replaceAll('-', '.')} ~ ${dates[dates.length - 1].replaceAll('-', '.')}` : ''
}

function compactDates(dates: string[]) {
  let previousYear = ''
  return [...new Set(dates)].sort().map(day => {
    const year = day.slice(0, 4)
    const display = year === previousYear ? day.slice(5) : day
    previousYear = year
    return display.replaceAll('-', '.')
  }).join(', ')
}

export function trainingLaw(records: Training[]) {
  const clauses = records.map(record => {
    const type = record.training_type.normalize('NFKC').replace(/\s/g, '')
    if (['동원훈련I형', '동원훈련1형'].includes(type)) return '병역법 제90조제1항제1호'
    if (['동원훈련II형', '동원훈련2형', '동미참훈련', '기본훈련', '작계훈련'].includes(type)) {
      return '예비군법 제15조제9항제1호'
    }
    return ''
  })
  return [...new Set(clauses.filter(Boolean))].join(', ')
}

export function complaintReason(fields: DraftFields): string {
  const value = (key: string) => fields[key]?.trim() ?? ''
  return `피고발인 ${value('name')}(군번: ${value('military_number')})은 ${value('reserve_unit')} 소속으로, `
    + `${value('delivered_at')} 전달자 ${value('deliverer')}가 수령자 ${value('recipient')}에게 전달한 소집통지서에 따른 `
    + `${value('period')} ${value('location')}에서 실시한 훈련에 무단불참하였습니다.\n`
    + `이에 ${value('law')} 위반(${value('offense')})으로 고발합니다.`
}

export function updateDraftFields(current: DraftFields, changes: DraftFields): DraftFields {
  const next = { ...current, ...changes }
  const automatic = current.reason === complaintReason(current)
  if (!('reason' in changes) && automatic) next.reason = complaintReason(next)
  return next
}

export function applySources(current: DraftFields, sources: DraftSources, records: Training[], now = new Date()): DraftFields {
  const dates = [...new Set(records.flatMap(record => record.dates))].sort()
  const periods = records.map(mobilizationPeriod)
  const displayedDates = records.map((record, index) => periods[index] ?? compactDates(record.dates))
  const facts = records.map((record, index) => [displayedDates[index], record.training_type, `${record.training_round}차`]
    .filter(Boolean).join(' '))
  const initial = !current.military_number && !current.reason ? { ...current, reason: complaintReason(current) } : current
  return updateDraftFields(initial, {
    ...sources.person,
    ...sources.document_defaults,
    repeat: sources.repeat,
    rank: sources.person.rank || current.rank,
    reserve_unit: sources.person.reserve_unit || current.reserve_unit,
    address: sources.person.address || current.address,
    period: periods.some(period => period !== null) ? displayedDates.filter(Boolean).join(', ') : compactDates(dates),
    summary: facts.length ? `${facts.join('; ')} 무단불참.` : '',
    date: current.date || `${now.getFullYear()}년 ${now.getMonth() + 1}월 ${now.getDate()}일`,
    offense: current.offense || '예비군 훈련 불참',
    law: trainingLaw(records),
  })
}

export function draftSizeError(form: DraftFields, records: Training[]) {
  return records.length > 100 || form.period.length > fieldMaxLength('period') || form.summary.length > fieldMaxLength('summary')
    ? '선택한 훈련의 내용이 한 고발장의 저장 한도를 넘었습니다. 포함할 훈련을 줄여서 나누어 작성하세요.' : ''
}

export const fieldsEqual = (current: DraftFields, saved: DraftFields) =>
  Object.keys(current).every(key => current[key] === (saved[key] ?? ''))

// Server-assigned fields may differ after save or recovery; keep all editable input.
export const reconcileAuthoritativeFields = (current: DraftFields, saved: DraftFields): DraftFields => ({
  ...current,
  ...Object.fromEntries(authoritativeFields.map(key => [key, saved[key] ?? ''])),
})

const snapshotKey = (records: Training[]) => JSON.stringify([...records].sort((a, b) => a.id - b.id)
  .map(record => Object.fromEntries(Object.entries(record).sort(([a], [b]) => a.localeCompare(b)))))

export const sameTraining = (left: Training[], right: Training[]) => snapshotKey(left) === snapshotKey(right)
