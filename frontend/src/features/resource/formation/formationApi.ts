import { authenticatedFetch } from '../../auth/auth'
import type { RequestPlacement } from './planEdit'

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api'

/** Display-only options for the squad category select; the backend validates the value. */
export const SQUAD_CATEGORY_OPTIONS: { value: string; label: string }[] = [
  { value: '5~6년차', label: '5~6년차 (기본·작계훈련)' },
  { value: '7~8년차', label: '7~8년차' },
  { value: '동원지정', label: '동원지정 (동원훈련Ⅰ형 · 동원)' },
  { value: '동원미지정', label: '동원미지정 (동원훈련Ⅱ형 · 동미참)' },
]

export type PlanPerson = {
  military_number: string
  name: string
  rank: string | null
  branch: string
  personnel_category?: string | null
  service_year: number | null
  position: string | null
  specialty: string | null
  driver_license_class?: string | null
  category: string | null
  category_label: string | null
  squad_id: number | null
  training_type?: string | null
  required_hours?: number | null
  completed_hours?: number | null
  remaining_hours?: number | null
  priority?: number
  priority_label?: string
  criterion?: string
  tier?: string
  reason?: string
  review_warning?: string | null
  unplaced_reason?: string | null
  /** Pool rows only: an open seat is available for this person in the focused squad. */
  vacancy_ok?: boolean
  /** Pool rows only: members of the focused squad this person may legally replace. */
  substitutes_for?: string[]
  /** Pool rows only: a saved member swapped out in this edited plan. */
  released?: boolean
}

export type PlanSquad = {
  squad_id: number
  node_id: number
  name: string
  path: string
  category: string | null
  category_label: string | null
  capacity: number
  current_count: number
  proposed_count: number
  remaining_seats: number
  members: PlanPerson[]
  proposed: PlanPerson[]
  driver_count?: number
  driver_candidates?: number
}

export type OverviewPerson = PlanPerson & {
  squad_name: string | null
  operational_statuses: string[]
  assignment_state: 'assigned' | 'eligible' | 'excluded'
  exclusion_reason: string | null
}

/** Summary of the 동대's 1·2·3순위·기타 rules that produced a list (the backend is the authority). */
export type RankingRulesSummary = {
  version: number
  source: 'default' | 'legacy' | 'saved' | 'trial'
  fingerprint: string
}

/** Shared shape of `formation-overview` and `auto-fill/preview` (both are the same dry run). */
export type FormationPlan = {
  scope_id: number
  root_name: string
  snapshot_id: string
  ranking_rules: RankingRulesSummary
  counts: {
    total_people: number
    assigned: number
    eligible_candidates: number
    excluded_candidates: number
    expected_assignments: number
    vacancies_before: number
    vacancies: number
    remaining_eligible: number
  }
  excluded_by_reason: Record<string, number>
  unplaced_by_reason: Record<string, number>
  squads: PlanSquad[]
  /** Report only (no rule): squads whose preview seats no 운전병, with their pool candidates. */
  squads_without_driver?: { squad_id: number; name: string; path: string; driver_candidates: number }[]
  available: { priority: number; label: string; people: PlanPerson[] }[]
  assignments: { military_number: string; name: string; squad_id: number; squad_name: string }[]
  people: OverviewPerson[]
  total_shortfall: number
}

export type TargetRecommendation = {
  squad_id: number
  node_id: number
  squad_name: string
  path: string
  category: string | null
  current_count: number
  capacity: number
  remaining_seats: number
  reason: string
  priority: number
  priority_label: string
}

/** Per-squad pool returned for `focus_squad`: only the unplaced people who may join it. */
export type SquadPool = {
  squad_id: number
  category: string | null
  category_label: string | null
  capacity: number
  seated: number
  remaining_seats: number
  seated_members?: string[]
  ranking_rules?: RankingRulesSummary
  assignable: PlanPerson[]
  blocked_by_reason: Record<string, number>
  driver_count?: number
  driver_candidates?: number
}

export type PlanValidation = {
  valid: boolean
  errors: { military_number: string; name?: string; squad_id: number; reason: string }[]
  targets?: {
    military_number: string
    valid_squad_ids: number[]
    recommendations: TargetRecommendation[]
    invalid: Record<string, string | null>
    failure: { rule: string; detail: string } | null
  }
  squad_pool?: SquadPool
}

export type ConfirmResult = {
  trace_id: string
  scope_id: number
  total_assigned: number
  new_assignments: number
  vacancies: number
  total_shortfall: number
  assigned: { military_number: string; name: string; squad_id: number; squad_name: string }[]
  released?: { military_number: string; name: string; squad_id: number }[]
  review_warnings: string[]
  remaining_eligible: number
  excluded_candidates: number
  excluded_by_reason: Record<string, number>
  ranking_rules: RankingRulesSummary
}

export type SquadCandidate = PlanPerson & { priority: number; priority_label: string; reason: string }
export type SquadCandidates = {
  squad_id: number
  squad_name: string
  path: string
  category: string | null
  current_count: number
  capacity: number
  remaining_seats: number
  ranking_rules: RankingRulesSummary
  groups: {
    category: string | null
    category_label: string | null
    branch_group: string
    personnel_category: string
    priorities: { priority: number; label: string; candidates: SquadCandidate[] }[]
  }[]
  reason: string | null
}

export class ApiError extends Error {
  status: number
  detail: unknown
  constructor(message: string, status: number, detail: unknown) {
    super(message)
    this.status = status
    this.detail = detail
  }
}

function detailMessage(detail: unknown, fallback: string): string {
  if (typeof detail === 'string' && detail.trim()) return detail
  if (Array.isArray(detail)) {
    const messages = detail.map(item => item && typeof item === 'object' && 'msg' in item ? String(item.msg) : '')
      .filter(Boolean)
    if (messages.length) return messages.join(' · ')
  }
  if (detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string') return detail.message
  return fallback
}

async function request<T>(path: string, init: RequestInit, fallback: string): Promise<T> {
  const response = await authenticatedFetch(`${API_BASE}${path}`, init)
  if (!response.ok) {
    let detail: unknown = null
    try { detail = ((await response.json()) as { detail?: unknown }).detail ?? null } catch { /* non-JSON error body */ }
    throw new ApiError(detailMessage(detail, `${fallback} (HTTP ${response.status})`), response.status, detail)
  }
  return response.json() as Promise<T>
}

const json = (method: string, body: unknown, signal?: AbortSignal): RequestInit => ({
  method, signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})

export const fetchFormationOverview = (nodeId: number, signal?: AbortSignal) =>
  request<FormationPlan>(`/organization/${nodeId}/formation-overview`, { signal }, '편성 현황을 불러오지 못했습니다.')

export const previewFormation = (nodeId: number, signal?: AbortSignal) =>
  request<FormationPlan>(`/organization/${nodeId}/auto-fill/preview`,
    json('POST', {}, signal), '자동편성 미리보기를 불러오지 못했습니다.')

export const validateFormation = (
  nodeId: number, placements: RequestPlacement[], focusPerson: string | null,
  focusSquad?: number | null, signal?: AbortSignal,
  options: { releases?: readonly string[] } = {},
) => {
  const body: Record<string, unknown> = { placements }
  if (focusPerson) body.focus_person = focusPerson
  if (focusSquad != null) body.focus_squad = focusSquad
  if (options.releases?.length) body.releases = options.releases
  return request<PlanValidation>(`/organization/${nodeId}/auto-fill/validate`,
    json('POST', body, signal), '편성안을 검증하지 못했습니다.')
}

/** The preview's rule version goes along so a rule change in between is rejected (409). */
export const confirmFormation = (
  nodeId: number, snapshotId: string, placements: RequestPlacement[], rulesVersion: number,
  releases: readonly string[] = [],
) => request<ConfirmResult>(`/organization/${nodeId}/auto-fill/confirm`,
  json('POST', { snapshot_id: snapshotId, placements, ranking_rules_version: rulesVersion, releases }),
  '자동편성을 확정하지 못했습니다.')

export type RuleItemKind = 'position' | 'specialty'
export type RuleSubOrder = 'fit' | 'year_desc' | 'year_asc' | 'license_desc' | 'license_asc'
export type RuleItem = { kind: RuleItemKind; value: string; sub_order: RuleSubOrder; label?: string }
export type RuleGroupKey = '병사' | '부사관' | '장교'
export type RuleTab = { label: string; rest_tier: number; rest_label: string; tiers: RuleItem[][] }
export type RankingRulesDescription = RankingRulesSummary & {
  customized: boolean
  groups: Record<RuleGroupKey, RuleTab>
  warnings: { group: RuleGroupKey; message: string }[]
}
export type RuleCatalog = {
  positions: { value: string; specialties: string[] }[]
  specialties: { value: string; name: string; position: string; category: string | null; branch: string | null }[]
}
export type RankingRulesView = RankingRulesDescription & {
  root_id: number
  root_name: string
  catalog: RuleCatalog
  sub_orders: Record<RuleSubOrder, string>
}
export type RankingChange = {
  military_number: string
  name: string
  rank: string | null
  position: string | null
  specialty: string | null
  before: { priority: number; label: string; order: number; reason: string }
  after: { priority: number; label: string; order: number; reason: string }
}
export type RankingRulesDiff = {
  root_id: number
  rules: RankingRulesDescription
  pool_count: number
  changed_count: number
  tier_changed_count: number
  changes: RankingChange[]
}
export type RulesPayload = Record<RuleGroupKey, { tiers: { kind: RuleItemKind; value: string; sub_order: RuleSubOrder }[][] }>

export const fetchRankingRules = (nodeId: number, signal?: AbortSignal) =>
  request<RankingRulesView>(`/organization/${nodeId}/ranking-rules`, { signal }, '순위 기준을 불러오지 못했습니다.')

export const tryRankingRules = (nodeId: number, rules: RulesPayload) =>
  request<RankingRulesDiff>(`/organization/${nodeId}/ranking-rules/try`, json('POST', { rules }),
    '순위 기준을 적용해 보지 못했습니다.')

export const saveRankingRules = (nodeId: number, rules: RulesPayload, expectedVersion: number) =>
  request<RankingRulesDiff>(`/organization/${nodeId}/ranking-rules`,
    json('PUT', { rules, expected_version: expectedVersion }), '순위 기준을 저장하지 못했습니다.')

export const resetRankingRules = (nodeId: number, expectedVersion: number) =>
  request<RankingRulesDiff>(`/organization/${nodeId}/ranking-rules/reset`,
    json('POST', { expected_version: expectedVersion }), '순위 기준을 기본값으로 되돌리지 못했습니다.')

export const updateSquadCategory = (nodeId: number, category: string | null) =>
  request<{ node_id: number; squad_id: number; category: string | null; mismatched_count: number; mismatched: string[] }>(
    `/organization/${nodeId}/category`, json('PATCH', { category }), '분대 구분을 저장하지 못했습니다.')

export const fetchSquadCandidates = (squadId: number, signal?: AbortSignal) =>
  request<SquadCandidates>(`/squads/${squadId}/candidates`, { signal }, '추천 후보를 불러오지 못했습니다.')

/** Manual assignment; a 409 `review_warning_unacknowledged` names the 고발 검토 대상 people. */
export const confirmManualAssignments = (
  assignments: { person_id: string; squad_id: number }[], reviewAcknowledged: boolean,
) => request<unknown>('/squads/assignments/confirm',
  json('POST', { assignments, review_acknowledged: reviewAcknowledged }), '편성하지 못했습니다.')

export function reviewWarningPeople(error: unknown): string[] | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null
  const detail = error.detail
  if (!detail || typeof detail !== 'object' || !('code' in detail) || detail.code !== 'review_warning_unacknowledged') return null
  return 'people' in detail && Array.isArray(detail.people) ? detail.people.map(String) : []
}

export const errorText = (error: unknown, fallback: string) =>
  error instanceof Error && error.message ? error.message : fallback

export const isAbort = (error: unknown) => error instanceof DOMException && error.name === 'AbortError'
