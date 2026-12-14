import { apiBase, authenticatedFetch, readAuth } from '../auth/auth'

export type Kind = 'stay' | 'seaman' | 'aircrew'
export const KIND_LABELS: Record<Kind, string> = {
  stay: '일반 국외여행·체류', seaman: '외항선원', aircrew: '국제선 조종사·승무원',
}
export const KIND_SHORT: Record<Kind, string> = { stay: '일반', seaman: '선원', aircrew: '조종사·승무원' }
export const DATE_LABELS: Record<Kind, [string, string]> = {
  stay: ['출국일', '귀국일'], seaman: ['승선일', '하선일'], aircrew: ['업무 시작일', '업무 종료일'],
}
export const SOURCES = ['병무청 명부', '조회', '지방병무청 확인', '수동입력'] as const

export type RecordInput = {
  person_id: string; kind: Kind; start_date: string; end_date: string | null; expected_return_date: string | null
  country: string; source: string
  role: string; organization: string; intl_confirmed: boolean; doc_confirmed: boolean; doc_memo: string
  dual_national: boolean; mma_checked: boolean
}
export type Attachment = { id: number; filename: string; size: number }
export type TravelRecord = RecordInput & {
  attachments: Attachment[]
  status: '출국자' | '보류자' | '귀국자'
  id: number; name: string; branch: string; is_latest: boolean; chain_size: number; chain_days: number | null
  hold_days: number; reach_date: string | null; reboard_deadline: string | null; location: string; treatment: string
}
export type TaskTraining = {
  education_id: number; training_type: string; round: number; start: string; end: string; status: string
}
export type TaskGroup = 'hold' | 'defer' | 'other'
export type Task = {
  key: string; type: 'release' | 'hold' | 'hold_apply' | 'defer' | 'recheck' | 'reboard' | 'review'; kind: Kind
  /** 서버가 분류한 처리할 일 묶음 (보류 전환 / 연기 전환 / 그 밖) */
  group: TaskGroup
  title: string; reason: string; person_id: string; name: string; record_id: number; due: string | null
  action: string | null; blocked: string; warning: string; trainings: TaskTraining[]; signature: string
  squad_id: number | null; squad_label: string | null
}
/** 확정 전 미리보기: 확정하면 현재 분대에서 해제되는지 서버가 계산합니다. */
export type TaskPreview = {
  person_id: string; name: string; squad_id: number | null; squad_label: string | null
  will_release: boolean; release_reason: string
}

/** 서버의 group 값으로만 나눕니다(보류·연기 판단을 화면에서 다시 하지 않습니다). */
export const groupTasks = (tasks: Task[]) => ({
  hold: tasks.filter(task => task.group === 'hold'),
  defer: tasks.filter(task => task.group === 'defer'),
  other: tasks.filter(task => task.group !== 'hold' && task.group !== 'defer'),
})
export type Overview = {
  today: string; tasks: Task[]; records: TravelRecord[]
  rules: { hold_days: number; merge_days: number; count_domestic: boolean; reboard_days: number }
}
export type Decision = {
  id: number; type: 'defer' | 'hold'; kind: Kind; kind_label?: string; status: 'active' | 'released' | 'cancelled'
  start_date: string; end_date: string | null; note: string; decided_by: string; decided_at: string
  closed_by: string; closed_at: string | null
  trainings: { education_id: number; training_type: string; round: number | null; date: string | null; applied: boolean }[]
}
export type History = {
  person_id: string; name: string; records: TravelRecord[]; decisions: Decision[]
  logs: { id: number; changed_at: string; actor: string; summary: string }[]
}
export type PersonHit = { person_id: string; name: string; branch: string; service_year: number | null }

/** 조회 전용(감사실)은 입력할 수 없고, 확정과 취소는 승인 권한이 있어야 합니다. */
export const travelPermissions = () => {
  const user = readAuth()?.user
  return { edit: user?.position !== '감사실', confirm: user?.role === 'approver' }
}

async function errorMessage(response: Response) {
  try {
    const { detail } = await response.json() as { detail?: string | { msg: string }[] }
    if (typeof detail === 'string') return detail
    if (detail?.length) return detail[0].msg.replace(/^Value error, /, '')
  } catch { /* 본문이 JSON이 아니면 아래 기본 문구를 씁니다. */ }
  return `요청에 실패했습니다. (${response.status})`
}

export async function travelRequest<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await authenticatedFetch(`${apiBase()}/travel-records${path}`, {
    method, signal, cache: 'no-store',
    ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  if (!response.ok) throw new Error(await errorMessage(response))
  return (response.status === 204 ? undefined : await response.json()) as T
}

export const FILE_ACCEPT = '.pdf,.jpg,.jpeg,.png,.hwp,.hwpx,.doc,.docx,.xlsx'

export async function uploadAttachment(recordId: number, file: File) {
  const body = new FormData()
  body.append('file', file)
  const response = await authenticatedFetch(`${apiBase()}/travel-records/${recordId}/attachments`, { method: 'POST', body })
  if (!response.ok) throw new Error(await errorMessage(response))
}

export async function downloadAttachment(item: Attachment) {
  const response = await authenticatedFetch(`${apiBase()}/travel-records/attachments/${item.id}`, { cache: 'no-store' })
  if (!response.ok) throw new Error(await errorMessage(response))
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = item.filename
  anchor.click()
  URL.revokeObjectURL(url)
}

export const messageOf = (reason: unknown) => reason instanceof Error ? reason.message : '요청에 실패했습니다.'
export const daysBetween = (from: string, to: string) => Math.round((Date.parse(to) - Date.parse(from)) / 86400000)
export const dueText = (today: string, due: string) => {
  const left = daysBetween(today, due)
  return left > 0 ? `D-${left}` : left === 0 ? '오늘까지' : `${-left}일 지남`
}

export type Draft = { id: number | null; values: RecordInput; personLabel: string }

export const emptyDraft = (): Draft => ({
  id: null, personLabel: '',
  values: {
    person_id: '', kind: 'stay', start_date: '', end_date: null, expected_return_date: null, country: '', source: '수동입력', role: '',
    organization: '', intl_confirmed: false, doc_confirmed: false, doc_memo: '', dual_national: false, mma_checked: false,
  },
})

/** 서버(출입국 기록 API)의 필드 이름으로 바꿉니다. */
export const toPayload = ({ person_id, start_date, end_date, ...rest }: RecordInput) =>
  ({ ...rest, military_number: person_id, departure_date: start_date, actual_return_date: end_date })

export const draftFrom = (record: TravelRecord): Draft => ({
  id: record.id, personLabel: `${record.name} (${record.person_id})`,
  values: {
    person_id: record.person_id, kind: record.kind, start_date: record.start_date, end_date: record.end_date,
    expected_return_date: record.expected_return_date,
    country: record.country, source: record.source, role: record.role, organization: record.organization,
    intl_confirmed: record.intl_confirmed, doc_confirmed: record.doc_confirmed, doc_memo: record.doc_memo,
    dual_national: record.dual_national, mma_checked: record.mma_checked,
  },
})
