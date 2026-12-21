import { API_BASE, analysisComplete, koreaDate, loadSubmissionData, pdfUrl, receivedOn, request,
  type MatchedPerson, type Postponement, type SubmissionSummary } from './classifierApi'

export type Document = {
  id: string
  filename: string
  type: string
  issued: string
  application_date: string
  expiry: string
  status: '검토대기' | '승인' | '반려' | '확인요청' | '승인 취소'
  owner: string
  file_path: string | null
  verify_number: string | null
  reject_reason: string | null
  verify_reason: string | null
  reviewer: string | null
  reviewed_at: string | null
}

/** 출국자/귀국자 화면에서 직권으로 확정해 적용 중인 연기·보류 */
export type TravelTreatment = {
  id: number; type: 'defer' | 'hold'; kind_label: string; start_date: string; end_date: string | null
  decided_by: string; note: string
  trainings: { education_id: number; training_type: string; round: number | null; date: string | null; applied: boolean }[]
}
type TravelRosterEntry = {
  person_id: string; name: string; branch: string; position: string | null; service_year: number | null
  mobilization_status: string | null; classification: string; decisions: TravelTreatment[]
}

export type Person = {
  operational_statuses: string[]
  travel?: TravelTreatment[]
  person_id: string
  name: string
  occupation: string | null
  branch: string
  discharge_year: number | null
  mobilization_designated: boolean
  resource_year: number | null
  classification: string
  exemption_type: string | null
  rule_code: string | null
  mobilization: string
  training: string
  hours: number | null
  makeup_hours: number | null
  carryover: number | null
  total_hours: number | null
  reasons: string[]
  alerts: string[]
  pending_count: number
  documents: Document[]
}

export type QueueItem = Document & {
  submission: SubmissionSummary
  person_id: string
  person_name: string
  occupation: string | null
  waiting_days: number
  current_classification: string
  if_accepted_classification: string
}

export type Bootstrap = {
  as_of: string
  training_date: string
  people: Person[]
  queue: QueueItem[]
  completed: QueueItem[]
}

export function reviewReason(item: QueueItem): string {
  return item.submission.reason_category || item.owner || item.type
}

export function reviewClassification(item: QueueItem): string {
  const classification = item.if_accepted_classification || item.current_classification || ''
  if (classification.includes('연기')) return '연기자'
  if (classification.includes('보류') || classification.includes('후순위')) return '보류자'
  return item.submission.application_type.startsWith('postponement.') ? '연기자' : '보류자'
}

export function countReviewDocuments(queue: QueueItem[]): number {
  return new Set(queue.filter(item => item.status === '검토대기' || item.status === '확인요청').map(item => item.id)).size
}

function classification(type: string): string {
  return type.startsWith('statutory.') ? '법규보류' : type.startsWith('policy.') ? '방침보류' : type.startsWith('postponement.') || type === 'delay' ? '연기' : '보류'
}
function toDocument(item: SubmissionSummary): Document {
  return { id: item.id, filename: item.filename, type: item.document_title || '—', issued: item.issued_on || '—', expiry: '—',
    application_date: receivedOn(item),
    status: item.status === 'approved' ? '승인' : item.status === 'declined' ? '반려' : item.status === 'revoked' ? '승인 취소' : item.confirmation_requested ? '확인요청' : '검토대기',
    owner: item.reason_category, file_path: pdfUrl(item.id), verify_number: item.document_number ?? null,
    reject_reason: item.status === 'declined' ? item.note : null, verify_reason: item.confirmation_requested ? item.note : null,
    reviewer: null, reviewed_at: item.status === 'approved' ? item.approved_at ?? item.decided_at : item.decided_at }
}
function groupBy<T>(items: T[], key: (item: T) => string): Map<string, T[]> {
  const groups = new Map<string, T[]>()
  for (const item of items) {
    const id = key(item)
    const group = groups.get(id)
    if (group) group.push(item)
    else groups.set(id, [item])
  }
  return groups
}
function isActive(record: Postponement, today: string): boolean {
  return record.status === 'approved' && (!record.training_year || record.training_year === Number(today.slice(0, 4)))
    && (!record.start_date || record.start_date <= today) && (!record.end_date || record.end_date >= today)
}
// 출입국 직권 처리는 제출 서류가 없으므로 명부에 따로 합칩니다.
async function loadTravelRoster(signal?: AbortSignal): Promise<TravelRosterEntry[] | null> {
  try {
    return await request<TravelRosterEntry[]>(`${API_BASE}/travel-records/roster`, { signal, cache: 'no-store' })
  } catch (error) {
    if (signal?.aborted) throw error
    return null
  }
}

function addTravelPeople(people: Person[], entries: TravelRosterEntry[] | null,
  roster: ReadonlyMap<string, { operational_statuses: string[] }>) {
  const peopleById = new Map(people.map(person => [person.person_id, person]))
  if (entries === null) {
    people.forEach(person => person.alerts.push('출입국 직권 처리 자료를 불러오지 못했습니다.'))
    return peopleById
  }
  for (const entry of entries) {
    const reasons = entry.decisions.map(item =>
      `출입국 직권 ${item.type === 'hold' ? '보류' : '연기'}: ${item.kind_label} ${item.start_date} ~ ${item.end_date ?? '진행 중'}`)
    const existing = peopleById.get(entry.person_id)
    if (existing) {
      existing.travel = entry.decisions
      existing.reasons = [...existing.reasons, ...reasons]
      // 서류로 승인된 분류가 없거나, 직권 보류가 있으면 직권 분류를 보여줍니다.
      if (existing.classification === '해당없음' || entry.classification === '법규보류')
        existing.classification = entry.classification === '일반' ? '해당없음' : entry.classification
      continue
    }
    const person: Person = { person_id: entry.person_id, name: entry.name, occupation: null, branch: entry.branch,
      operational_statuses: roster.get(entry.person_id)?.operational_statuses ?? ['명부 미등록'],
      discharge_year: null, mobilization_designated: ['지정', '동원지정', 'designated'].includes(entry.mobilization_status ?? ''),
      resource_year: entry.service_year, classification: entry.classification === '일반' ? '해당없음' : entry.classification, exemption_type: null, rule_code: '출입국 직권',
      mobilization: entry.mobilization_status ?? '—', training: '출입국 직권 처리', hours: null, makeup_hours: null,
      carryover: null, total_hours: null, reasons, alerts: [], pending_count: 0, documents: [], travel: entry.decisions }
    people.push(person); peopleById.set(person.person_id, person)
  }
  return peopleById
}

export async function fetchBootstrap(signal?: AbortSignal): Promise<Bootstrap> {
  return createReviewLoader()(signal)
}

// Scoped to an active screen session; never shared across accounts or mounted screens.
export function createReviewLoader() {
  let rosterData: { roster: (MatchedPerson & { operational_statuses: string[] })[]; travel: TravelRosterEntry[] | null } | undefined
  let rosterLoadedAt = 0
  return async (signal?: AbortSignal, refreshRoster = false): Promise<Bootstrap> => {
    const refresh = refreshRoster || !rosterData || rosterData.travel === null || Date.now() - rosterLoadedAt >= 60_000
    if (refresh) rosterData = undefined
    const [documents, nextRoster] = await Promise.all([
      loadSubmissionData(signal),
      refresh ? Promise.all([
        request<(MatchedPerson & { operational_statuses: string[] })[]>(`${API_BASE}/persons/roster`, { signal }),
        loadTravelRoster(signal),
      ]).then(([roster, travel]) => ({ roster, travel })) : Promise.resolve(rosterData!),
    ])
    signal?.throwIfAborted()
    rosterData = nextRoster
    if (refresh) rosterLoadedAt = Date.now()
    return buildBootstrap(documents, nextRoster.roster, nextRoster.travel)
  }
}

function buildBootstrap({ submissions: loaded, postponements: records }: Awaited<ReturnType<typeof loadSubmissionData>>,
  roster: (MatchedPerson & { operational_statuses: string[] })[], travel: TravelRosterEntry[] | null): Bootstrap {
  const submissions = loaded.filter(item => analysisComplete(item) || item.reanalysis)
  const ids = [...new Set([...submissions.map(s => s.military_number), ...records.map(r => r.person_id)])].filter(Boolean)
  const byId = new Map(roster.map(person => [person.military_number, person]))
  const docsByPerson = groupBy(submissions, item => item.military_number)
  const recordsByPerson = groupBy(records, item => item.person_id)
  const now = new Date()
  const today = koreaDate(now)
  const people: Person[] = ids.map(id => {
    const person = byId.get(id)
    const docs = docsByPerson.get(id) ?? []
    const personRecords = recordsByPerson.get(id) ?? []
    const approved = personRecords.filter(record => isActive(record, today))
    const labels = person?.operational_statuses ?? []
    const hold = approved.find(record => record.type === 'hold' && record.category?.startsWith('statutory.'))
      ?? approved.find(record => record.type === 'hold' && record.category?.startsWith('policy.'))
    const currentClassification = labels.includes('보류') ? hold ? classification(hold.category!) : '보류' : labels.includes('연기') ? '연기' : '해당없음'
    return { person_id: id, name: person?.name ?? docs[0]?.applicant_name ?? id, occupation: docs.find(doc => doc.occupation)?.occupation ?? null,
      branch: person?.branch ?? '—', discharge_year: null, mobilization_designated: ['지정', '동원지정', 'designated'].includes(person?.mobilization_status ?? ''),
      resource_year: person?.service_year ?? null, classification: currentClassification,
      operational_statuses: person?.operational_statuses ?? ['명부 미등록'],
      exemption_type: null, rule_code: hold?.category ?? approved[0]?.category ?? null, mobilization: person?.mobilization_status ?? '—', training: '범위 확인 필요',
      hours: null, makeup_hours: null, carryover: null, total_hours: null,
      reasons: approved.map(r => `승인된 신청: ${r.reason}`), alerts: approved.length ? ['승인 기록 기준입니다. 실제 적용 기간과 훈련 범위를 확인하세요.'] : [],
      pending_count: docs.filter(s => s.status === 'pending').length
        + personRecords.filter(r => !r.classifier_submission_id && r.status === 'pending').length,
      documents: [] }
  })
  const peopleById = addTravelPeople(people, travel, byId)
  const queue: QueueItem[] = []
  const completed: QueueItem[] = []
  const todayStart = Date.parse(today)
  for (const submission of submissions) {
    const id = submission.military_number
    const person = peopleById.get(id)
    const document = toDocument(submission)
    person?.documents.push(document)
    const destination = submission.status === 'pending' ? queue : completed
    destination.push({
      ...document, submission, person_id: id || '대상자 미연결',
      person_name: byId.get(id)?.name ?? (submission.applicant_name || '성명 미확인'),
      occupation: submission.occupation ?? null,
      waiting_days: document.application_date ? Math.max(0, (todayStart - Date.parse(document.application_date)) / 86400000) : 0,
      current_classification: person?.classification ?? '해당없음',
      if_accepted_classification: classification(submission.application_type),
    })
  }
  return { as_of: now.toISOString(), training_date: '—', people, queue, completed }
}
