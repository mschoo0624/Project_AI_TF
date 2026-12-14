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

const STORAGE_PREFIX = 'orgTable.columns.v1.'
const LEGACY_STORAGE_PREFIX = 'rosterTable.columns.v1.'
const REQUIRED = new Set<string>(DEFAULT_ROSTER_COLUMNS)
const KNOWN = new Set<string>([...DEFAULT_ROSTER_COLUMNS, ...OPTIONAL_ROSTER_COLUMNS.map(column => column.key)])

export const ROSTER_COLUMN_MIN_WIDTH = 64
export const ROSTER_COLUMN_MAX_WIDTH = 480
const DEFAULT_WIDTHS: Partial<Record<RosterColumn, number>> = {
  name: 150,
  military_number: 130,
  training_remaining: 220,
  status: 200,
  training_hours: 170,
  specialty: 160,
  squad_id: 160,
}
const FALLBACK_WIDTH = 120

export type RosterColumnWidths = Partial<Record<RosterColumn, number>>
export interface RosterTableLayout { columns: RosterColumn[]; widths: RosterColumnWidths }
export type RosterTableScreen = 'roster'

export function isRequiredRosterColumn(key: RosterColumn): key is RequiredRosterColumn {
  return REQUIRED.has(key)
}

function ownerId(userId: string | number | null | undefined): string {
  return userId === null || userId === undefined || String(userId).trim() === '' ? 'anonymous' : String(userId)
}

export function rosterColumnsStorageKey(userId: string | number | null | undefined): string {
  return `${STORAGE_PREFIX}${ownerId(userId)}`
}

export function defaultRosterColumnWidth(key: RosterColumn): number {
  return DEFAULT_WIDTHS[key] ?? FALLBACK_WIDTH
}

export function clampRosterColumnWidth(width: number): number {
  if (!Number.isFinite(width)) return FALLBACK_WIDTH
  return Math.round(Math.min(ROSTER_COLUMN_MAX_WIDTH, Math.max(ROSTER_COLUMN_MIN_WIDTH, width)))
}

export function rosterColumnWidth(widths: RosterColumnWidths, key: RosterColumn): number {
  return widths[key] ?? defaultRosterColumnWidth(key)
}

/** Keeps only known column ids with finite numeric widths, clamped to the allowed range. */
export function normalizeRosterWidths(value: unknown): RosterColumnWidths {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
  const widths: RosterColumnWidths = {}
  for (const [key, width] of Object.entries(value as Record<string, unknown>)) {
    if (KNOWN.has(key) && typeof width === 'number' && Number.isFinite(width)) {
      widths[key as RosterColumn] = clampRosterColumnWidth(width)
    }
  }
  return widths
}

/** Double-click behaviour: fit to the measured content; when already fitted, return to the default width. */
export function autoFitRosterColumnWidth(key: RosterColumn, current: number, contentWidth: number): number {
  const fitted = clampRosterColumnWidth(contentWidth)
  return Math.abs(fitted - current) <= 2 ? defaultRosterColumnWidth(key) : fitted
}

export function defaultRosterLayout(): RosterTableLayout {
  return { columns: [...DEFAULT_ROSTER_COLUMNS], widths: {} }
}

function readStore(userId: string | number | null | undefined, storage: StorageLike | null | undefined): Record<string, unknown> {
  const stored = storage?.getItem(rosterColumnsStorageKey(userId)) ?? null
  if (stored === null) return {}
  const parsed: unknown = JSON.parse(stored)
  return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed as Record<string, unknown> : {}
}

export function readRosterLayout(
  userId: string | number | null | undefined, storage: StorageLike | null | undefined, screen: RosterTableScreen = 'roster',
): RosterTableLayout {
  try {
    const entry = readStore(userId, storage)[screen]
    if (entry && typeof entry === 'object' && !Array.isArray(entry)) {
      const { columns, widths } = entry as { columns?: unknown; widths?: unknown }
      return { columns: normalizeRosterColumns(columns), widths: normalizeRosterWidths(widths) }
    }
    const legacy = storage?.getItem(`${LEGACY_STORAGE_PREFIX}${ownerId(userId)}`) ?? null
    return legacy === null ? defaultRosterLayout() : { columns: normalizeRosterColumns(JSON.parse(legacy)), widths: {} }
  } catch {
    return defaultRosterLayout()
  }
}

export function writeRosterLayout(
  userId: string | number | null | undefined, layout: RosterTableLayout, storage: StorageLike | null | undefined,
  screen: RosterTableScreen = 'roster',
): void {
  try {
    let store: Record<string, unknown>
    try { store = readStore(userId, storage) } catch { store = {} }
    store[screen] = { columns: normalizeRosterColumns(layout.columns), widths: normalizeRosterWidths(layout.widths) }
    storage?.setItem(rosterColumnsStorageKey(userId), JSON.stringify(store))
  } catch {
    // Storage may be full or blocked; the choice still applies for this session.
  }
}

export function resetRosterLayout(
  userId: string | number | null | undefined, storage: StorageLike | null | undefined, screen: RosterTableScreen = 'roster',
): RosterTableLayout {
  try {
    let store: Record<string, unknown>
    try { store = readStore(userId, storage) } catch { store = {} }
    delete store[screen]
    if (Object.keys(store).length === 0) storage?.removeItem(rosterColumnsStorageKey(userId))
    else storage?.setItem(rosterColumnsStorageKey(userId), JSON.stringify(store))
    storage?.removeItem(`${LEGACY_STORAGE_PREFIX}${ownerId(userId)}`)
  } catch {
    // Ignore blocked storage; defaults are returned regardless.
  }
  return defaultRosterLayout()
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
