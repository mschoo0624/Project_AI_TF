export const DEFAULT_ROSTER_COLUMNS = ['name', 'military_number', 'training_remaining', 'status'] as const

export const OPTIONAL_ROSTER_COLUMNS = [
  { key: 'squad_category', label: '분대 구분' },
  { key: 'formation_category', label: '개인 구분' },
  { key: 'training_type', label: '훈련 유형' },
  { key: 'training_hours', label: '이수/필요/잔여 시간' },
  { key: 'formation_check', label: '편성 확인 필요' },
  { key: 'service_year', label: '연차' },
  { key: 'branch', label: '군별' },
  { key: 'rank', label: '계급' },
  { key: 'position', label: '직책' },
  { key: 'specialty', label: '주특기' },
  { key: 'squad_id', label: '소속 분대' },
  { key: 'mobilization_status', label: '동원 상태' },
] as const

export type RequiredRosterColumn = typeof DEFAULT_ROSTER_COLUMNS[number]
export type OptionalRosterColumn = typeof OPTIONAL_ROSTER_COLUMNS[number]['key']
export type RosterColumn = RequiredRosterColumn | OptionalRosterColumn
type StorageLike = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>

export const ROSTER_COLUMN_LABELS: Record<RosterColumn, string> = {
  name: '이름',
  military_number: '군번',
  training_remaining: '훈련시간',
  status: '상태',
  ...Object.fromEntries(OPTIONAL_ROSTER_COLUMNS.map(column => [column.key, column.label])) as Record<OptionalRosterColumn, string>,
}

const STORAGE_PREFIX = 'rosterTable.columns.v1.'
const REQUIRED = new Set<string>(DEFAULT_ROSTER_COLUMNS)
const KNOWN = new Set<string>([...DEFAULT_ROSTER_COLUMNS, ...OPTIONAL_ROSTER_COLUMNS.map(column => column.key)])

export function isRequiredRosterColumn(key: RosterColumn): key is RequiredRosterColumn {
  return REQUIRED.has(key)
}

export function rosterColumnsStorageKey(userId: string | number | null | undefined): string {
  const id = userId === null || userId === undefined || String(userId).trim() === '' ? 'anonymous' : String(userId)
  return `${STORAGE_PREFIX}${id}`
}

/** Keeps known ids in their saved order; required columns are always present. Invalid data gives the defaults. */
export function normalizeRosterColumns(value: unknown): RosterColumn[] {
  if (!Array.isArray(value)) return [...DEFAULT_ROSTER_COLUMNS]
  const seen = new Set<string>()
  const known = value.filter((item): item is RosterColumn => {
    if (typeof item !== 'string' || !KNOWN.has(item) || seen.has(item)) return false
    seen.add(item)
    return true
  })
  const missingRequired = DEFAULT_ROSTER_COLUMNS.filter(key => !seen.has(key))
  return [...missingRequired, ...known]
}

export function readRosterColumns(userId: string | number | null | undefined, storage: StorageLike | null | undefined): RosterColumn[] {
  try {
    const stored = storage?.getItem(rosterColumnsStorageKey(userId)) ?? null
    return stored === null ? [...DEFAULT_ROSTER_COLUMNS] : normalizeRosterColumns(JSON.parse(stored))
  } catch {
    return [...DEFAULT_ROSTER_COLUMNS]
  }
}

export function writeRosterColumns(
  userId: string | number | null | undefined, columns: readonly RosterColumn[], storage: StorageLike | null | undefined,
): void {
  try {
    storage?.setItem(rosterColumnsStorageKey(userId), JSON.stringify(normalizeRosterColumns(columns)))
  } catch {
    // Storage may be full or blocked; the choice still applies for this session.
  }
}

export function resetRosterColumns(userId: string | number | null | undefined, storage: StorageLike | null | undefined): RosterColumn[] {
  try {
    storage?.removeItem(rosterColumnsStorageKey(userId))
  } catch {
    // Ignore blocked storage; defaults are returned regardless.
  }
  return [...DEFAULT_ROSTER_COLUMNS]
}

export function toggleRosterColumn(columns: readonly RosterColumn[], key: RosterColumn, visible: boolean): RosterColumn[] {
  const current = normalizeRosterColumns(columns)
  if (isRequiredRosterColumn(key)) return current
  if (visible) return current.includes(key) ? current : [...current, key]
  return current.filter(column => column !== key)
}

export function moveRosterColumn(columns: readonly RosterColumn[], key: RosterColumn, offset: -1 | 1): RosterColumn[] {
  const current = normalizeRosterColumns(columns)
  const from = current.indexOf(key)
  const to = from + offset
  if (from < 0 || to < 0 || to >= current.length) return current
  const next = [...current]
  next.splice(from, 1)
  next.splice(to, 0, key)
  return next
}

/** 편성 확인 필요: an assigned person whose own category differs from their squad's category. */
export function hasFormationMismatch(person: {
  squad_id: number | null
  formation_category?: string | null
  squad_category?: string | null
}): boolean {
  return person.squad_id !== null && (person.formation_category ?? null) !== (person.squad_category ?? null)
}
