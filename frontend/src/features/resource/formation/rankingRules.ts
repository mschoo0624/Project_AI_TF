/**
 * Pure helpers for the 순위 기준 editor draft. They only arrange items; the backend validates
 * the rule set, decides where unlisted items rank and computes every 순위.
 */
import type {
  RankingRulesSummary, RuleGroupKey, RuleItemKind, RuleSubOrder, RuleTab, RulesPayload,
} from './formationApi'

export const RULE_GROUP_KEYS: readonly RuleGroupKey[] = ['병사', '부사관', '장교']
export const TIER_NAMES = ['1순위', '2순위', '3순위', '기타'] as const
export const ETC_TIER = 3

export type DraftItem = { kind: RuleItemKind; value: string; sub_order: RuleSubOrder }
export type RulesDraft = Record<RuleGroupKey, DraftItem[][]>

const RULE_SOURCES: Record<RankingRulesSummary['source'], string> = {
  default: '기본값', legacy: '이전 부사관·장교 순서', saved: '동대 저장 기준', trial: '적용해 보기',
}

export const rulesLabel = (rules: RankingRulesSummary) =>
  `${RULE_SOURCES[rules.source] ?? rules.source}${rules.version ? ` · v${rules.version}` : ''}`

const sameItem = (item: { kind: string; value: string }, kind: RuleItemKind, value: string) =>
  item.kind === kind && item.value === value

export function draftFromTabs(groups: Record<RuleGroupKey, RuleTab>): RulesDraft {
  const draft = {} as RulesDraft
  for (const key of RULE_GROUP_KEYS) {
    const tiers = groups[key]?.tiers ?? [[], [], [], []]
    draft[key] = [0, 1, 2, 3].map(tier => (tiers[tier] ?? []).map(item => ({
      kind: item.kind, value: item.value, sub_order: item.sub_order,
    })))
  }
  return draft
}

export function toPayload(draft: RulesDraft): RulesPayload {
  const payload = {} as RulesPayload
  for (const key of RULE_GROUP_KEYS) payload[key] = { tiers: draft[key].map(tier => tier.map(item => ({ ...item }))) }
  return payload
}

export const sameDraft = (left: RulesDraft, right: RulesDraft) =>
  JSON.stringify(toPayload(left)) === JSON.stringify(toPayload(right))

/** Tier index of an item in a tab, or -1 when it is unassigned. */
export function tierOf(draft: RulesDraft, group: RuleGroupKey, kind: RuleItemKind, value: string): number {
  return draft[group].findIndex(tier => tier.some(item => sameItem(item, kind, value)))
}

/** Suggested sub-order for a newly added item (the user can change it). */
export function defaultSubOrder(kind: RuleItemKind, value: string): RuleSubOrder {
  if (kind === 'position' && value === '보병') return 'year_desc'
  if (kind === 'position' && value === '운전병') return 'license_desc'
  return 'fit'
}

const withGroup = (draft: RulesDraft, group: RuleGroupKey, tiers: DraftItem[][]): RulesDraft =>
  ({ ...draft, [group]: tiers })

/** Put an item at the end of a tier; an item sits in only one tier, so it leaves any other. */
export function addItem(
  draft: RulesDraft, group: RuleGroupKey, tier: number, kind: RuleItemKind, value: string,
  subOrder?: RuleSubOrder,
): RulesDraft {
  if (tier < 0 || tier > ETC_TIER) return draft
  const existing = draft[group].flat().find(item => sameItem(item, kind, value))
  const item: DraftItem = { kind, value, sub_order: subOrder ?? existing?.sub_order ?? defaultSubOrder(kind, value) }
  const tiers = draft[group].map(items => items.filter(entry => !sameItem(entry, kind, value)))
  tiers[tier] = [...tiers[tier], item]
  return withGroup(draft, group, tiers)
}

export function removeItem(draft: RulesDraft, group: RuleGroupKey, kind: RuleItemKind, value: string): RulesDraft {
  return withGroup(draft, group, draft[group].map(items => items.filter(entry => !sameItem(entry, kind, value))))
}

/** Move an item up (-1) or down (+1) inside its tier; out-of-range moves change nothing. */
export function moveItem(draft: RulesDraft, group: RuleGroupKey, kind: RuleItemKind, value: string, delta: -1 | 1): RulesDraft {
  const tier = tierOf(draft, group, kind, value)
  if (tier < 0) return draft
  const items = [...draft[group][tier]]
  const index = items.findIndex(item => sameItem(item, kind, value))
  const target = index + delta
  if (target < 0 || target >= items.length) return draft
  ;[items[index], items[target]] = [items[target], items[index]]
  const tiers = [...draft[group]]
  tiers[tier] = items
  return withGroup(draft, group, tiers)
}

export function setSubOrder(
  draft: RulesDraft, group: RuleGroupKey, kind: RuleItemKind, value: string, subOrder: RuleSubOrder,
): RulesDraft {
  return withGroup(draft, group, draft[group].map(items => items.map(item =>
    sameItem(item, kind, value) ? { ...item, sub_order: subOrder } : item)))
}

/** Case-insensitive catalog search over the value and its extra text (주특기 이름, 직책). */
export function searchCatalog<T extends { value: string; text?: string }>(entries: readonly T[], query: string): T[] {
  const needle = query.trim().toLocaleLowerCase()
  if (!needle) return [...entries]
  return entries.filter(entry => `${entry.value} ${entry.text ?? ''}`.toLocaleLowerCase().includes(needle))
}

export const itemKey = (item: { kind: string; value: string }) => `${item.kind}:${item.value}`
