/**
 * Pure helpers for editing an auto-fill preview before it is confirmed.
 * They only move people between seats in the client-side plan; every edit is
 * validated by the backend (`/auto-fill/validate`) before it is kept.
 * Saved members carry `origin` (their current squad); moving them away becomes a release.
 */
export type Placement = { military_number: string; squad_id: number | null; origin?: number }
export type RequestPlacement = { military_number: string; squad_id: number }
export type DropTarget = { kind: 'squad'; squadId: number | null } | { kind: 'person'; personId: string }

export const PRIORITY_CRITERIA = ['보병', '운전병', '기타'] as const

/**
 * Saved members keep their squad (with `origin`), proposed people keep their planned squad,
 * and the other available people start unplaced (squad_id null).
 */
export function initialPlacements(
  squads: readonly {
    squad_id: number
    proposed: readonly { military_number: string }[]
    members?: readonly { military_number: string }[]
  }[],
  available: readonly { people: readonly { military_number: string }[] }[],
): Placement[] {
  const result: Placement[] = []
  const seen = new Set<string>()
  const add = (military_number: string, squad_id: number | null, origin?: number) => {
    if (seen.has(military_number)) return
    seen.add(military_number)
    result.push(origin === undefined ? { military_number, squad_id } : { military_number, squad_id, origin })
  }
  for (const squad of squads) for (const person of squad.members ?? []) add(person.military_number, squad.squad_id, squad.squad_id)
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

/**
 * The backend only accepts new seats: unplaced people and saved members who stay in their
 * own squad are left out (saved members moved away are sent as `releasedMembers`).
 */
export function requestPlacements(placements: readonly Placement[]): RequestPlacement[] {
  return placements.filter((item): item is Placement & RequestPlacement =>
    item.squad_id !== null && item.squad_id !== item.origin)
    .map(item => ({ military_number: item.military_number, squad_id: item.squad_id }))
}

/** Saved members swapped out of their squad; confirm releases them in the same transaction. */
export function releasedMembers(placements: readonly Placement[]): string[] {
  return placements.filter(item => item.origin !== undefined && item.squad_id !== item.origin)
    .map(item => item.military_number)
}

/**
 * Candidate takes the member's seat and the member returns to the available pool (null).
 * A candidate missing from the plan (e.g. only listed by the backend pool) is added.
 */
export function substitute(placements: readonly Placement[], candidateId: string, memberId: string): Placement[] {
  const member = placements.find(item => item.military_number === memberId)
  if (!member || member.squad_id === null || candidateId === memberId) return [...placements]
  const candidate = placements.find(item => item.military_number === candidateId)
  if (candidate?.squad_id === member.squad_id) return [...placements]
  const seat = member.squad_id
  const next = placements.map(item => item.military_number === memberId ? { ...item, squad_id: null }
    : item.military_number === candidateId ? { ...item, squad_id: seat } : item)
  return candidate ? next : [...next, { military_number: candidateId, squad_id: seat }]
}

/** Seats now held by someone other than in the original preview (one per swap or seat). */
export function changedSeats(initial: readonly Placement[], current: readonly Placement[]): number {
  const before = new Map(initial.map(item => [item.military_number, item.squad_id]))
  return current.filter(item => item.squad_id !== null && before.get(item.military_number) !== item.squad_id).length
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

/**
 * Seat arithmetic for display: capacity minus saved members still seated minus new seats.
 * Works whether or not saved members are part of `placements` (they carry `origin`).
 */
export function planVacancies(
  squads: readonly { squad_id: number; capacity: number; current_count: number }[],
  placements: readonly Placement[],
) {
  return squads.reduce((total, squad) => total + Math.max(0, squad.capacity - squadOccupancy(squad, placements)), 0)
}

/** People seated in one squad under the edited plan (saved members minus releases plus new seats). */
export function squadOccupancy(
  squad: { squad_id: number; current_count: number },
  placements: readonly Placement[],
): number {
  let occupied = squad.current_count
  for (const item of placements) {
    if (item.origin === squad.squad_id && item.squad_id !== squad.squad_id) occupied -= 1
    else if (item.squad_id === squad.squad_id && item.origin !== squad.squad_id) occupied += 1
  }
  return occupied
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

/** Display-only pool filter: free-text match on 이름/군번 and an exact 주특기 ('' = all). */
export function filterPool<T extends { name: string; military_number: string; specialty?: string | null }>(
  people: readonly T[], query: string, specialty: string,
): T[] {
  const needle = query.trim().toLowerCase()
  return people.filter(person => (!specialty || (person.specialty ?? '') === specialty)
    && (!needle || person.name.toLowerCase().includes(needle) || person.military_number.toLowerCase().includes(needle)))
}

/** Distinct 주특기 values of the pool, for the filter select ('' marks 미등록). */
export function specialtyOptions(people: readonly { specialty?: string | null }[]): string[] {
  return [...new Set(people.map(person => person.specialty ?? ''))].sort((left, right) => left.localeCompare(right, 'ko'))
}

/** Reorder the 부사관·장교 1/2/3순위 criteria; out-of-range moves return the same order. */
export function moveCriterion(order: readonly string[], index: number, delta: -1 | 1): string[] {
  const target = index + delta
  const next = [...order]
  if (index < 0 || index >= order.length || target < 0 || target >= order.length) return next
  ;[next[index], next[target]] = [next[target], next[index]]
  return next
}
