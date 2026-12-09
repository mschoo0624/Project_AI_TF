export const DEFAULT_ROSTER_COLUMNS = ['name', 'military_number', 'training_remaining', 'status'] as const

export const OPTIONAL_ROSTER_COLUMNS = [
  { key: 'service_year', label: '연차' },
  { key: 'branch', label: '군별' },
  { key: 'rank', label: '계급' },
  { key: 'position', label: '직책' },
  { key: 'specialty', label: '주특기' },
  { key: 'squad_id', label: '소속 분대' },
  { key: 'mobilization_status', label: '동원 상태' },
] as const

export type OptionalRosterColumn = typeof OPTIONAL_ROSTER_COLUMNS[number]['key']
export type RosterColumn = typeof DEFAULT_ROSTER_COLUMNS[number] | OptionalRosterColumn
type StorageLike = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>

const STORAGE_PREFIX = 'project-ai-tf.roster-columns.'
const DEFAULTS = new Set<string>(DEFAULT_ROSTER_COLUMNS)
const OPTIONALS = new Set<string>(OPTIONAL_ROSTER_COLUMNS.map(column => column.key))

export function rosterColumnsStorageKey(username: string): string {
  return `${STORAGE_PREFIX}${encodeURIComponent(username || 'guest')}`
}

export function normalizeRosterColumns(value: unknown): RosterColumn[] {
  if (!Array.isArray(value) || !value.every(item => typeof item === 'string')) {
    return [...DEFAULT_ROSTER_COLUMNS]
  }
  const selected = new Set(value.filter(item => DEFAULTS.has(item) || OPTIONALS.has(item)))
  return [
    ...DEFAULT_ROSTER_COLUMNS,
    ...OPTIONAL_ROSTER_COLUMNS.map(column => column.key).filter(key => selected.has(key)),
  ]
}

export function readRosterColumns(username: string, storage: StorageLike): RosterColumn[] {
  try {
    const stored = storage.getItem(rosterColumnsStorageKey(username))
    return stored === null ? [...DEFAULT_ROSTER_COLUMNS] : normalizeRosterColumns(JSON.parse(stored))
  } catch {
    return [...DEFAULT_ROSTER_COLUMNS]
  }
}

export function writeRosterColumns(username: string, columns: readonly RosterColumn[], storage: StorageLike): void {
  storage.setItem(rosterColumnsStorageKey(username), JSON.stringify(normalizeRosterColumns(columns)))
}

export function resetRosterColumns(username: string, storage: StorageLike): void {
  storage.removeItem(rosterColumnsStorageKey(username))
}
