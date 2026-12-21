import { jsonRequest, readErrorDetail } from '../../shared/http'
import { authenticatedFetch } from '../auth/auth'
export { jsonRequest } from '../../shared/http'

const approvalTimeFormatter = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Seoul', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})

export const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api'
export const CLASSIFIER_BASE = import.meta.env.VITE_CLASSIFIER_API_BASE_URL ?? '/classifier-api'
export type Fact = { value: string | boolean | number | null; source: string }
export type Proof = { quote?: string; page?: number; source?: string; bbox?: [number, number, number, number] | null }
export type ExtractedField = { value: string | string[] | boolean | number | null; status: string; evidence: Proof[]; errors: string[] }
export type Extraction = { application_type: string; fields: Record<string, ExtractedField>; status?: string; pdf?: { pages: { number: number; width: number; height: number }[] } }
export type ReviewItem = { id: string; label: string; fields: string[]; description?: string; person_fields?: string[]; context_fields?: string[] }
export type Citation = { table: number; page: number; item: string; provision: string; page_text: string; source_url: string }
export type Check = { id: string; label: string; status: 'pass' | 'fail' | 'missing' | 'review'; message?: string; values?: Record<string, unknown>; children?: Check[]; evidence?: Proof[]; required_for_result?: boolean }
export type Verification = { result: string; result_label: string; checks: Check[]; missing_information: string[]; related_provisions: Citation[] }
export type DecisionScope = { start_date: string | null; end_date: string | null; education_record_id: number | null; training_year: number | null }
export type DecisionSnapshot = {
  status: 'pending' | 'approved' | 'declined' | 'revoked'; note: string | null;
  decided_at: string | null; approved_at: string | null; revoked_at: string | null;
  scope: DecisionScope | null; review_checks: Record<string, boolean>
}
export type DecisionHistory = {
  action: 'initial' | 'correction' | 'revocation'; at: string | null; actor: string | null; reason: string | null;
  legacy?: boolean; before: DecisionSnapshot | null; after: DecisionSnapshot
}
export type Submission = {
  id: string; filename: string; saved_path: string; military_number: string; applicant_name: string;
  application_type: string; reason_category: string; extraction: Extraction; verification: Verification | null;
  context: Record<string, Fact>; status: 'pending' | 'approved' | 'declined' | 'revoked'; note: string | null;
  confirmation_requested: boolean; received_on?: string | null; created_at: string; decided_at: string | null; projectPostponementId?: number
  analysis_state?: 'queued' | 'analyzing' | 'completed' | 'failed' | 'cancelled'; analysis_error?: string | null;
  analysis_completed_at?: string | null
  review_items: ReviewItem[]; review_checks: Record<string, boolean>; review_revision: number
  reanalysis?: boolean
  approved_at?: string | null
  revoked_at?: string | null
  approval_scope?: DecisionScope | null
  decision_history?: DecisionHistory[]
}
export type SubmissionSummary = Omit<Submission, 'extraction' | 'verification' | 'context' | 'review_items' | 'review_checks' | 'saved_path' | 'decision_history'> & {
  document_title?: string | null; issued_on?: string | null; document_number?: string | null; occupation?: string | null
}
export type ApprovalScope = { start_date: string; end_date: string | null; education_record_id: number | null }
export const allowsOngoingHold = (applicationType: string) => ['statutory.police', 'statutory.firefighter'].includes(applicationType)
export const validApprovalScope = (applicationType: string, scope?: ApprovalScope | null) => Boolean(scope?.start_date
  && (scope.end_date === null ? allowsOngoingHold(applicationType) : scope.end_date && scope.start_date <= scope.end_date))
export type PeriodDateEvidence = { value: string | null; basis: string; evidence: Proof[]; fields: string[] }
export type PeriodSuggestion = {
  start_date: string | null; end_date: string | null; status: 'suggested' | 'partial' | 'needs_review'
  basis: string; warnings: string[]; sources: { field: string; label: string; evidence: Proof[] }[]; provision: string
  source_url?: string | null; effective_date?: string | null
  end_condition?: 'employment_ends' | null; ongoing?: boolean
  date_evidence?: { start_date: PeriodDateEvidence; end_date: PeriodDateEvidence }
}
export type ReviewContext = {
  person: { name: string; military_number: string; branch: string } | null
  trainings: { id: number; training_type: string; training_round: number | null; training_year: number | null; scheduled_date: string | null; start_date: string | null; end_date: string | null }[]
  application?: { id: number; start_date: string | null; end_date: string | null; education_record_id: number | null; status: string } | null
  period_suggestion?: PeriodSuggestion
}
export type MatchedPerson = { military_number: string; name: string; branch: string; status: string; service_year: number; position?: string; mobilization_status?: string }
export type Postponement = { id: number; person_id: string; classifier_submission_id: string | null; status: string; type: string; category: string | null; reason: string; approved_at?: string | null; start_date?: string | null; end_date?: string | null; training_year?: number | null }
export type ApplicationType = { id: string; label: string }
export type Rule = { op: string; label: string; fields?: string[]; value?: unknown; children?: Rule[] }
export type RuleCatalog = { common: Rule[]; types: Record<string, { common?: Rule[]; checks: Rule[] }> }
export type FieldDefinitions = Record<string, { label: string; type: string }>

export async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await authenticatedFetch(url, init)
  if (!response.ok) {
    let message = `요청 실패 (HTTP ${response.status})`
    const detail = await readErrorDetail(response)
    if (typeof detail === 'string') message = detail
    else if (Array.isArray(detail)) message = detail.map((e: { msg: string }) => e.msg).join(' ')
    throw new Error(message)
  }
  return response.json() as Promise<T>
}
export const notifyReviewChanged = () => window.dispatchEvent(new Event('review-data-changed'))
export const pdfUrl = (id: string) => `${CLASSIFIER_BASE}/submissions/${encodeURIComponent(id)}/pdf`
export const analysisComplete = (item: SubmissionSummary) => !item.analysis_state || item.analysis_state === 'completed'
export const analysisLabel = (item: SubmissionSummary) => analysisComplete(item) ? '분석 완료' : item.analysis_state === 'failed' ? '분석 실패' : item.analysis_state === 'cancelled' ? '취소됨' : '분석중'
export const submissionTitle = (item: SubmissionSummary) => `${item.applicant_name || '성명 확인 중'} · ${item.application_type.startsWith('postponement.') ? '연기자' : '보류자'} · ${item.reason_category}`
export function formatApprovalTime(value?: string | null): string {
  if (!value) return '기록 없음'
  // The business DB stores UTC without an offset; classifier timestamps include it.
  const date = new Date(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : `${value}Z`)
  if (Number.isNaN(date.getTime())) return '기록 없음'
  return approvalTimeFormatter.format(date)
}
export function koreaDate(now = new Date()): string {
  return approvalTimeFormatter.format(now).slice(0, 10)
}
type SubmissionDates = Pick<Submission, 'received_on' | 'created_at'>
export function receivedOn(item: SubmissionDates): string {
  if (item.received_on) return item.received_on
  const uploaded = formatApprovalTime(item.created_at)
  return uploaded === '기록 없음' ? '' : uploaded.slice(0, 10)
}
export function submissionDates(item: SubmissionDates): string {
  return `신청 접수일 ${receivedOn(item) || '기록 없음'} · 업로드 일시 ${formatApprovalTime(item.created_at)} (한국시간)`
}
export async function uploadSubmission(file: File, applicationType: string, receipt: string, person: MatchedPerson | null) {
  if (!receipt || receipt > koreaDate()) throw new Error('신청 접수일은 오늘 또는 이전 날짜로 입력하세요.')
  const form = new FormData()
  form.append('file', file)
  form.append('application_type', applicationType)
  form.append('received_on', receipt)
  if (person) {
    form.append('military_number', person.military_number)
    form.append('applicant_name', person.name)
  }
  return request<Submission>(`${CLASSIFIER_BASE}/submissions`, { method: 'POST', body: form })
}
export function fieldValue(submission: Submission, key: string): string {
  const value = submission.extraction.fields[key]?.value
  if (Array.isArray(value)) return value.length ? value.join(', ') : '—'
  return value == null ? '—' : typeof value === 'boolean' ? value ? '예' : '아니오' : String(value)
}
export async function loadSubmissionData(signal?: AbortSignal): Promise<{ submissions: SubmissionSummary[]; postponements: Postponement[] }> {
  const [submissions, links] = await Promise.all([
    request<SubmissionSummary[]>(`${CLASSIFIER_BASE}/submissions?summary=true`, { signal }), request<Postponement[]>(`${API_BASE}/postponements`, { signal }),
  ])
  const linksBySubmission = new Map(links.filter(link => link.classifier_submission_id).map(link => [link.classifier_submission_id, link]))
  const linkedSubmissions = submissions.map<SubmissionSummary>(item => {
    const link = linksBySubmission.get(item.id)
    return { ...item, projectPostponementId: link?.id,
      approved_at: link?.approved_at ?? (item.status === 'approved' ? item.decided_at : null),
      status: link?.status === 'approved' ? 'approved' : link?.status === 'rejected' ? 'declined' : link?.status === 'revoked' ? 'revoked' : link?.status === 'pending' ? 'pending' : item.status }
  })
  return { submissions: linkedSubmissions, postponements: links }
}
export async function loadSubmissions(signal?: AbortSignal): Promise<SubmissionSummary[]> {
  return (await loadSubmissionData(signal)).submissions
}
export async function loadSubmission(id: string, signal?: AbortSignal): Promise<Submission> {
  return request<Submission>(`${CLASSIFIER_BASE}/submissions/${encodeURIComponent(id)}`, { signal })
}
const catalogCache = new Map<string, Promise<unknown>>()
export function loadCatalog<T>(name: 'application-types' | 'verification-rules' | 'field-definitions'): Promise<T> {
  let cached = catalogCache.get(name)
  if (!cached) {
    cached = request<T>(`${CLASSIFIER_BASE}/${name}`).catch(error => { catalogCache.delete(name); throw error })
    catalogCache.set(name, cached)
  }
  return cached as Promise<T>
}
export async function linkSubmission(item: Submission): Promise<number> {
  if (!item.military_number) throw new Error('먼저 대상자를 연결하세요.')
  const linked = await request<Postponement>(`${API_BASE}/postponements`, jsonRequest('POST', {
    person_id: item.military_number, type: item.application_type.startsWith('postponement.') ? 'delay' : 'hold',
    reason: item.reason_category, category: item.application_type, source_file: item.filename, classifier_submission_id: item.id,
  }))
  notifyReviewChanged()
  return linked.id
}
export async function requestConfirmation(id: string, note: string) {
  await request(`${CLASSIFIER_BASE}/submissions/${encodeURIComponent(id)}/request-confirmation`, jsonRequest('POST', { note }))
  notifyReviewChanged()
}

export async function decide(item: Submission, decision: 'approved' | 'declined', note?: string, scope?: ApprovalScope) {
  if (decision === 'approved') {
    if (!item.military_number) throw new Error('먼저 대상자를 연결하세요.')
    if (!validApprovalScope(item.application_type, scope)) throw new Error('실제 적용 시작일과 종료일을 확인하세요.')
  }
  if (!item.military_number && decision === 'declined') {
    await request(`${CLASSIFIER_BASE}/submissions/${item.id}/decision`, jsonRequest('POST', { decision, note, revision: item.review_revision, review_checks: item.review_checks }))
    notifyReviewChanged(); return
  }
  const id = item.projectPostponementId ?? await linkSubmission(item)
  await request(`${API_BASE}/postponements/${id}/${decision === 'approved' ? 'approve' : 'reject'}`, jsonRequest('PATCH', decision === 'approved'
    ? { note, ...scope, review_revision: item.review_revision, review_checks: item.review_checks }
    : { note, review_revision: item.review_revision, review_checks: item.review_checks }))
  notifyReviewChanged()
}
export async function correctDecision(item: Submission, decision: 'approved' | 'declined', changeReason: string, note: string, scope?: ApprovalScope): Promise<Submission> {
  if (!changeReason.trim()) throw new Error('수정 사유를 입력하세요.')
  if (decision === 'approved') {
    if (!item.military_number) throw new Error('대상자가 연결되지 않은 문서는 승인할 수 없습니다.')
    if (!validApprovalScope(item.application_type, scope)) throw new Error('실제 적용 시작일과 종료일을 확인하세요.')
  }
  const saved = await request<Submission>(`${API_BASE}/postponements/submissions/${encodeURIComponent(item.id)}/decision`, jsonRequest('PATCH', {
    decision, note, change_reason: changeReason.trim(), review_revision: item.review_revision,
    review_checks: item.review_checks, ...(decision === 'approved' ? scope : {}),
  }))
  notifyReviewChanged()
  return saved
}
export async function verifySubmission(item: Submission, context: Record<string, Fact>): Promise<Verification> {
  const result = !item.military_number ? await request<Verification>(`${CLASSIFIER_BASE}/submissions/${item.id}/verify`, jsonRequest('POST', { context })) : await request<Verification>(`${API_BASE}/postponements/verify`, jsonRequest('POST', {
    person_id: item.military_number, submission_id: item.id, documents: [item.extraction], context,
  }))
  notifyReviewChanged()
  return result
}
