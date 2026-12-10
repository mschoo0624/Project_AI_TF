/**
 * Pure helpers for editing an auto-fill preview before it is confirmed.
 * They only move people between seats in the client-side plan; every edit is
 * validated by the backend (`/auto-fill/validate`) before it is kept.
 */
export type Placement = { military_number: string; squad_id: number | null }
export type RequestPlacement = { military_number: string; squad_id: number }
export type DropTarget = { kind: 'squad'; squadId: number | null } | { kind: 'person'; personId: string }

export const PRIORITY_CRITERIA = ['보병', '운전병', '기타'] as const

/** Proposed people keep their squad; the other available people start unplaced (squad_id null). */
export function initialPlacements(
  squads: readonly { squad_id: number; proposed: readonly { military_number: string }[] }[],
  available: readonly { people: readonly { military_number: string }[] }[],
): Placement[] {
  const result: Placement[] = []
  const seen = new Set<string>()
  const add = (military_number: string, squad_id: number | null) => {
    if (seen.has(military_number)) return
    seen.add(military_number)
    result.push({ military_number, squad_id })
  }
  for (const squad of squads) for (const person of squad.proposed) add(person.military_number, squad.squad_id)
  for (const group of available) for (const person of group.people) add(person.military_number, null)
  return result
}

/** Move one person to a squad (or back to the unplaced pool with null). Unknown ids are a no-op. */
export function movePerson(placements: readonly Placement[], personId: string, squadId: number | null): Placement[] {
  return placements.map(item => item.military_number === personId && item.squad_id !== squadId
    ? { ...item, squad_id: squadId } : item)
}

/** Exchange the seats of two people; each keeps their position in the placement order. */
export function swapPeople(placements: readonly Placement[], first: string, second: string): Placement[] {
  const left = placements.find(item => item.military_number === first)
  const right = placements.find(item => item.military_number === second)
  if (!left || !right || left.squad_id === right.squad_id) return [...placements]
  return placements.map(item => item.military_number === first ? { ...item, squad_id: right.squad_id }
    : item.military_number === second ? { ...item, squad_id: left.squad_id } : item)
}

/** Dropping on a squad moves the person; dropping on another person swaps their seats. */
export function applyDrop(placements: readonly Placement[], personId: string, target: DropTarget): Placement[] {
  return target.kind === 'squad' ? movePerson(placements, personId, target.squadId)
    : swapPeople(placements, personId, target.personId)
}

export function samePlacements(left: readonly Placement[], right: readonly Placement[]) {
  return left.length === right.length && left.every((item, index) =>
    item.military_number === right[index].military_number && item.squad_id === right[index].squad_id)
}

/** The backend only accepts seated people; unplaced people are simply left out. */
export function requestPlacements(placements: readonly Placement[]): RequestPlacement[] {
  return placements.filter((item): item is RequestPlacement => item.squad_id !== null)
    .map(item => ({ military_number: item.military_number, squad_id: item.squad_id }))
}

export function peopleBySquad(placements: readonly Placement[]): Map<number | null, string[]> {
  const result = new Map<number | null, string[]>()
  for (const item of placements) {
    const list = result.get(item.squad_id)
    if (list) list.push(item.military_number)
    else result.set(item.squad_id, [item.military_number])
  }
  return result
}

/** Seat arithmetic for display: capacity minus current members minus planned people. */
export function planVacancies(
  squads: readonly { squad_id: number; capacity: number; current_count: number }[],
  placements: readonly Placement[],
) {
  const planned = peopleBySquad(placements)
  return squads.reduce((total, squad) =>
    total + Math.max(0, squad.capacity - squad.current_count - (planned.get(squad.squad_id)?.length ?? 0)), 0)
}

export function planSummary(kind: 'expected' | 'confirmed', assigned: number, vacancies: number) {
  return `${kind === 'expected' ? '예상 편성' : '신규 편성'} ${assigned}명 · 빈자리 ${vacancies}개`
}

/** Non-zero exclusion reasons, largest first, for result chips. */
export function exclusionChips(reasons: Record<string, number> | null | undefined) {
  return Object.entries(reasons ?? {})
    .filter(([, count]) => Number.isFinite(count) && count > 0)
    .sort(([leftReason, left], [rightReason, right]) => right - left || leftReason.localeCompare(rightReason, 'ko'))
    .map(([reason, count]) => ({ reason, count }))
}

/** One muted line summarizing why the other unplaced people can't join the focused squad. */
export function blockedSummary(reasons: Record<string, number> | null | undefined): string {
  const chips = exclusionChips(reasons)
  return chips.length === 0 ? '' : `배치 불가: ${chips.map(chip => `${chip.reason} ${chip.count}`).join(' · ')}`
}

/** Squad ids that have at least one seated (proposed) person, for the step indicator. */
export function seatedSquadIds(placements: readonly Placement[]): Set<number> {
  const result = new Set<number>()
  for (const item of placements) if (item.squad_id !== null) result.add(item.squad_id)
  return result
}

/** Reorder the 부사관·장교 1/2/3순위 criteria; out-of-range moves return the same order. */
export function moveCriterion(order: readonly string[], index: number, delta: -1 | 1): string[] {
  const target = index + delta
  const next = [...order]
  if (index < 0 || index >= order.length || target < 0 || target >= order.length) return next
  ;[next[index], next[target]] = [next[target], next[index]]
  return next
}
