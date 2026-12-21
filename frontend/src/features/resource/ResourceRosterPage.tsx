import { useEffect, useMemo, useRef, useState } from 'react'
import { RosterHeading, RosterSummary, RosterPagination } from '../../components/PersonnelRosterParts'
import type { FormEvent } from 'react'
import { authenticatedFetch, readAuth } from '../auth/auth'
import PersonProfileFields from './PersonProfileFields'
import PanelDialog from '../../components/PanelDialog'
import PersonResultEditor from './PersonResultEditor'
import TrainingRecordCreateDialog from './TrainingRecordCreateDialog'
import { CorrectionError } from './personResultCorrection'
import type { PersonDetailTab } from './rosterNavigation'
import TrainingHoursBar, { TrainingStatusChip } from './TrainingHoursBar'
import type { TrainingHoursSummary } from './TrainingHoursBar'
import { operationalStatusKeys, operationalStatusLabel, operationalStatusLabels, operationalStatusOptions } from './personStatus'
import OperationalStatusBadges from './OperationalStatusBadges'
import FormationCardDownloadButton from './FormationCardDownloadButton'
import {
  OPTIONAL_ROSTER_COLUMNS, ROSTER_COLUMN_LABELS, autoFitRosterColumnWidth, defaultRosterLayout, hasFormationMismatch,
  isRequiredRosterColumn, moveRosterColumn, readRosterLayout, resetRosterLayout, rosterColumnWidth, toggleRosterColumn,
  writeRosterLayout, type RosterColumn, type RosterTableLayout,
} from './rosterColumns'
import ColumnResizeHandle from './ColumnResizeHandle'
import { readFormationError, reviewWarningNames } from './formationReview'
import ReviewWarningDialog from './ReviewWarningDialog'
import './formationReview.css'
import '../../components/PersonnelDetailTheme.css'

type Squad = {
  id: number
  name: string
  description: string | null
  person_count: number
}

type ResourcePerson = {
  military_number: string
  name: string
  branch: string
  rank: string | null
  unit: string | null
  callup_unit: string | null
  assembly_time: string | null
  response_time: string | null
  address: string | null
  specialty: string | null
  specialty_name: string | null
  specialty_category: string | null
  origin_type: string | null
  registration_type: string | null
  service_year: number | null
  position: string | null
  mobilization_status: string | null
  status: string
  operational_statuses: string[]
  squad_id: number | null
  training_hours_summary: TrainingHoursSummary | null
  formation_category?: string | null
  formation_category_label?: string | null
  squad_category?: string | null
  squad_category_label?: string | null
  training_type?: string | null
}

type TrainingRecord = {
  id: number
  version: number
  education_year: number
  training_year: number | null
  scheduled_date: string | null
  training_type: string
  training_round: number
  attendance_status: string
  effective_attendance_status?: string
  prosecution_trigger?: boolean
  training_hours: number
  schedule_id?: number | null
  required_hours?: number | null
  notes: string | null
  correction_reason_required?: boolean
}

type TrainingProgress = {
  transfer_hours?: number
  service_year: number
  mobilization_status: string | null
  training_plan: { name: string; hours: number }[]
  target_hours: number
  required_hours: number
  completed_hours: number
  credited_hours: number
  recognized_hours: number
  carryover_hours: number
  unmet_required_hours: number
  remaining_hours: number
  training_status: string
  needs_review_reason?: string | null
  over_limit?: boolean
  prosecution_risk: boolean
  absence_recorded: boolean
  round_escalated: boolean
  review_hints: string[]
}

type RecalculationAudit = {
  id: number
  reason: string
  actor: string
  created_at: string
  changes: { entity: string; key: string; before: unknown; after: unknown }[]
}

type CreatePersonForm = {
  military_number: string
  name: string
  branch: string
  rank: string
  unit: string
  callup_unit: string
  assembly_time: string
  response_time: string
  address: string
  specialty: string
  service_year: number
  position: string
  mobilization_status: string
  status: string
  previous_training_hours: string
}

const personBranches = ['육군', '해군', '공군', '해병대']
const personRanks = ['이병', '일병', '상병', '병장', '하사', '중사', '상사', '소위', '중위', '대위']
const personMobilizationStatuses = ['동원지정', '동원미지정', '학생예비군', '일부보류', '해당없음']
const initialCreatePersonForm: CreatePersonForm = {
  military_number: '', name: '', branch: '육군', rank: '병장', unit: '', specialty: '',
  service_year: 1, position: '소총수', mobilization_status: '동원미지정', status: 'active',
  previous_training_hours: '',
  callup_unit: '', assembly_time: '', response_time: '', address: '',
}

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api'
type SortKey = 'checked' | 'number' | RosterColumn
const UNKNOWN_FILTER_VALUE = '__none__'
const matchesOptionalFilter = (value: string | null | undefined, filter: string) => !filter
  || (filter === UNKNOWN_FILTER_VALUE ? !value : value === filter)
const formatHours = (value: number | null | undefined) => value === null || value === undefined ? '—' : `${value}`
const trainingHoursTitle = (summary: TrainingHoursSummary) =>
  `이수 ${formatHours(summary.credited_hours)}시간 / 필요 ${formatHours(summary.required_hours)}시간 / 잔여 ${formatHours(summary.remaining_hours)}시간`
const mismatchTitle = (person: { formation_category_label?: string | null; squad_category_label?: string | null }) =>
  `편성 확인 필요: 개인 구분 ${person.formation_category_label ?? '미확인'} · 분대 구분 ${person.squad_category_label ?? '미확인'}`
const warningStatusKeys = new Set(['7년차 이상', '편성 확인 필요'])
const rosterCollator = new Intl.Collator('ko', { numeric: true })

type GroupTab = 'none' | 'year' | 'rank' | 'rankYear' | 'branch' | 'specialty' | 'specialtyCategory'
const groupTabs: { key: GroupTab; label: string }[] = [
  { key: 'none', label: '전체' },
  { key: 'year', label: '연차별' },
  { key: 'rank', label: '계급별' },
  { key: 'rankYear', label: '계급/연차별' },
  { key: 'branch', label: '군별' },
  { key: 'specialty', label: '주특기별' },
  { key: 'specialtyCategory', label: '병과별' },
]
const yearBucketOrder = ['0년차', '1~4년차', '5~6년차', '7~8년차', '연차 미등록']
const rankOrder = ['대령', '중령', '소령', '대위', '중위', '소위', '원사', '상사', '중사', '하사', '병장', '상병', '일병', '이병']
const yearBucketLabel = (year: number | null) => {
  if (year === 0) return '0년차'
  if (year !== null && year >= 1 && year <= 4) return '1~4년차'
  if (year !== null && year >= 5 && year <= 6) return '5~6년차'
  if (year !== null && year >= 7 && year <= 8) return '7~8년차'
  return '연차 미등록'
}
const rankCategoryOrder = ['장교', '부사관', '병사', '기타']
const soldierRanks = new Set(['이병', '일병', '상병', '병장'])
const ncoRanks = new Set(['하사', '중사', '상사', '원사'])
const officerRanks = new Set(['소위', '중위', '대위', '소령', '중령', '대령'])
const normalizeGroupValue = (value: string | null | undefined, fallback: string) =>
  value?.trim().replace(/\s+/g, ' ') || fallback
const rankCategoryLabel = (rank: string | null) => {
  const normalizedRank = normalizeGroupValue(rank, '')
  if (soldierRanks.has(normalizedRank)) return '병사'
  if (ncoRanks.has(normalizedRank)) return '부사관'
  if (officerRanks.has(normalizedRank)) return '장교'
  return '기타'
}
const groupKeyFor = (person: ResourcePerson, tab: GroupTab): string => {
  switch (tab) {
    case 'year': return yearBucketLabel(person.service_year)
    case 'rank': return normalizeGroupValue(person.rank, '계급 미등록')
    case 'rankYear': return `${rankCategoryLabel(person.rank)} · ${yearBucketLabel(person.service_year)}`
    case 'branch': return normalizeGroupValue(person.branch, '군별 미등록')
    case 'specialty': return normalizeGroupValue(person.specialty, '주특기 미등록')
    case 'specialtyCategory': return normalizeGroupValue(person.specialty_category, '병과 미등록')
    default: return ''
  }
}
const sortGroupValues = (values: string[], tab: GroupTab): string[] => [...values].sort((a, b) => {
  if (tab === 'rank') {
    const rankA = rankOrder.indexOf(a)
    const rankB = rankOrder.indexOf(b)
    const orderA = rankA < 0 ? rankOrder.length : rankA
    const orderB = rankB < 0 ? rankOrder.length : rankB
    if (orderA !== orderB) return orderA - orderB
  }
  if (tab === 'rankYear') {
    const categoryA = rankCategoryOrder.findIndex(label => a.startsWith(label))
    const categoryB = rankCategoryOrder.findIndex(label => b.startsWith(label))
    if (categoryA !== categoryB) return categoryA - categoryB
  }
  if (tab === 'year' || tab === 'rankYear') {
    const orderA = yearBucketOrder.findIndex(label => a.endsWith(label))
    const orderB = yearBucketOrder.findIndex(label => b.endsWith(label))
    if (orderA !== orderB) return orderA - orderB
  }
  return rosterCollator.compare(a, b)
})

async function responseError(response: Response, fallback: string) {
  try {
    const data = await response.json() as { detail?: unknown }
    if (typeof data.detail === 'string') return data.detail
    if (Array.isArray(data.detail)) {
      const messages = data.detail.map((item: unknown) => {
        if (typeof item !== 'object' || item === null || !('msg' in item)) return String(item)
        const message = String(item.msg)
        const location = 'loc' in item && Array.isArray(item.loc)
          ? item.loc.map(String).join('.')
          : ''
        return location ? `${location}: ${message}` : message
      })
      return messages.join('; ') || fallback
    }
    return fallback
  } catch {
    return fallback
  }
}

export default function ResourceRosterPage({ revision, onDataChanged, copilotFilter = null, onClearCopilotFilter, onOpenTrainingEvent, detailPersonId, onCloseDetail, detailReadOnly = false, linkedPersonId = null, linkedDetailTab = 'training', onPersonDetailNavigate }: {
  revision: number
  onDataChanged: () => void
  copilotFilter?: { label: string; ids: string[] } | null
  onClearCopilotFilter?: () => void
  onOpenTrainingEvent?: (scheduleId: number) => void
  detailPersonId?: string
  onCloseDetail?: () => void
  detailReadOnly?: boolean
  linkedPersonId?: string | null
  linkedDetailTab?: PersonDetailTab
  onPersonDetailNavigate?: (person: string | null, tab: PersonDetailTab, replace?: boolean) => void
}) {
  const [squads, setSquads] = useState<Squad[]>([])
  const [people, setPeople] = useState<ResourcePerson[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [input, setInput] = useState('')
  const [unit, setUnit] = useState('')
  const [status, setStatus] = useState('')
  const [trainingFilter, setTrainingFilter] = useState('')
  const [position, setPosition] = useState('')
  const [year, setYear] = useState('')
  const [squadCategoryFilter, setSquadCategoryFilter] = useState('')
  const [trainingTypeFilter, setTrainingTypeFilter] = useState('')
  // 입력 중인 검색 조건과 실제 목록에 적용된 조건을 분리합니다.
  // 검색 버튼 또는 Enter를 누르기 전에는 어떤 드롭다운도 목록을 변경하지 않습니다.
  const [appliedFilters, setAppliedFilters] = useState({
    query: '', unit: '', status: '', position: '', year: '', training: '', squadCategory: '', trainingType: '',
  })
  const [page, setPage] = useState(1)
  const [sort, setSort] = useState<{ key: SortKey; direction: 'ascending' | 'descending' }>({ key: 'squad_id', direction: 'ascending' })
  const [groupTab, setGroupTab] = useState<GroupTab>('none')
  const [groupValue, setGroupValue] = useState<string | null>(null)
  const [rankYearOptionsVisible, setRankYearOptionsVisible] = useState(true)
  const [checked, setChecked] = useState<Set<string>>(() => new Set())
  const [selectedId, setSelectedId] = useState<string | null>(detailPersonId ?? linkedPersonId)
  const [mainDetailTab, setMainDetailTab] = useState<PersonDetailTab>(linkedDetailTab)
  const [seenDetailRoute, setSeenDetailRoute] = useState({ person: linkedPersonId, tab: linkedDetailTab })
  const [records, setRecords] = useState<TrainingRecord[]>([])
  const [trainingProgress, setTrainingProgress] = useState<TrainingProgress[]>([])
  const [recalculationAudit, setRecalculationAudit] = useState<RecalculationAudit[]>([])
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [detailReload, setDetailReload] = useState(0)
  const [editingRecord, setEditingRecord] = useState<TrainingRecord | null>(null)
  const [editingYear, setEditingYear] = useState<number | null>(null)
  const [creatingTrainingYear, setCreatingTrainingYear] = useState<number | null>(null)
  const [editorMessage, setEditorMessage] = useState('')
  const [actionError, setActionError] = useState('')
  const [assignmentLoading, setAssignmentLoading] = useState(false)
  const [createPersonOpen, setCreatePersonOpen] = useState(false)
  const [createPersonForm, setCreatePersonForm] = useState<CreatePersonForm>(initialCreatePersonForm)
  const [createPersonLoading, setCreatePersonLoading] = useState(false)
  const [createPersonError, setCreatePersonError] = useState('')
  const [reviewPrompt, setReviewPrompt] = useState<{ names: string[]; message: string; squadId: number } | null>(null)
  const columnOwner = readAuth()?.user.id ?? null
  const columnStorage = typeof window === 'undefined' ? null : window.localStorage
  const [layout, setLayout] = useState<RosterTableLayout>(() =>
    columnStorage ? readRosterLayout(columnOwner, columnStorage) : defaultRosterLayout())
  const visibleColumns = layout.columns
  const [dragWidth, setDragWidth] = useState<{ key: RosterColumn; width: number } | null>(null)
  const [columnOptionsOpen, setColumnOptionsOpen] = useState(false)
  const tableRef = useRef<HTMLTableElement>(null)

  if (seenDetailRoute.person !== linkedPersonId || seenDetailRoute.tab !== linkedDetailTab) {
    setSeenDetailRoute({ person: linkedPersonId, tab: linkedDetailTab })
    if (seenDetailRoute.person !== linkedPersonId) {
      setSelectedId(linkedPersonId)
      setRecords([]); setTrainingProgress([]); setRecalculationAudit([])
      setDetailError(''); setActionError(''); setEditingRecord(null); setEditingYear(null); setEditorMessage('')
      setDetailLoading(Boolean(linkedPersonId))
    }
    setMainDetailTab(linkedDetailTab)
  }

  const saveLayout = (next: RosterTableLayout) => {
    setLayout(next)
    writeRosterLayout(columnOwner, next, columnStorage)
  }
  const saveColumns = (next: RosterColumn[]) => saveLayout({ ...layout, columns: next })
  const toggleColumn = (key: RosterColumn, checked: boolean) => saveColumns(toggleRosterColumn(visibleColumns, key, checked))
  const moveColumn = (key: RosterColumn, offset: -1 | 1) => saveColumns(moveRosterColumn(visibleColumns, key, offset))
  const resetColumns = () => {
    setDragWidth(null)
    setLayout(resetRosterLayout(columnOwner, columnStorage))
  }
  const columnWidth = (key: RosterColumn) => dragWidth?.key === key ? dragWidth.width : rosterColumnWidth(layout.widths, key)
  const commitColumnWidth = (key: RosterColumn, width: number) => {
    setDragWidth(null)
    saveLayout({ ...layout, widths: { ...layout.widths, [key]: width } })
  }
  const resetColumnWidth = (key: RosterColumn) => {
    setDragWidth(null)
    const widths = { ...layout.widths }
    delete widths[key]
    saveLayout({ ...layout, widths })
  }
  const autoFitColumn = (key: RosterColumn) => {
    const index = visibleColumns.indexOf(key)
    const table = tableRef.current
    if (index < 0 || !table) return
    // Column 1 is the checkbox column; nth-child is 1-based.
    const cells = table.querySelectorAll<HTMLElement>(`tr > :nth-child(${index + 2})`)
    // scrollWidth grows with the column itself, so measure each cell's content off-screen at max-content width.
    const probe = document.createElement('div')
    probe.style.cssText = 'position:absolute;left:-9999px;top:0;visibility:hidden;white-space:nowrap;width:max-content'
    document.body.appendChild(probe)
    let content = 0
    cells.forEach(cell => {
      const style = window.getComputedStyle(cell)
      const padding = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight)
      const source = cell.querySelector<HTMLElement>('.rm-sort-button, .rm-cell-fit') ?? cell
      const sourceStyle = window.getComputedStyle(source)
      probe.style.font = sourceStyle.font
      probe.style.letterSpacing = sourceStyle.letterSpacing
      probe.innerHTML = source.innerHTML
      probe.querySelectorAll<HTMLElement>('*').forEach(node => { node.style.maxWidth = 'none'; node.style.flex = 'none' })
      content = Math.max(content, Math.ceil(probe.getBoundingClientRect().width) + padding + 8)
    })
    probe.remove()
    commitColumnWidth(key, autoFitRosterColumnWidth(key, columnWidth(key), content))
  }

  useEffect(() => {
    const controller = new AbortController()
    fetch(`${API_BASE}/squads`, { signal: controller.signal })
      .then(async response => {
        if (!response.ok) throw new Error(await responseError(response, '분대 목록을 불러오지 못했습니다.'))
        return response.json() as Promise<Squad[]>
      })
      .then(result => { if (!controller.signal.aborted) setSquads(result) })
      .catch(() => { if (!controller.signal.aborted) setSquads([]) })
    return () => controller.abort()
  }, [revision])

  useEffect(() => {
    const controller = new AbortController()
    // 이름·군번 검색 및 나머지 필터는 로컬에 보관하여 탭 전환 중에도 유지합니다.
    const load = async () => {
      setLoading(true)
      setError('')
      try {
        const response = await fetch(`${API_BASE}/persons/roster`, { signal: controller.signal })
        if (!response.ok) throw new Error(await responseError(response, '인원 목록을 불러오지 못했습니다.'))
        const result = await response.json() as ResourcePerson[]
        if (!controller.signal.aborted) setPeople(result)
      } catch (cause) {
        if (!controller.signal.aborted) setError(detailReadOnly || onPersonDetailNavigate ? '인원 정보를 불러오지 못했습니다. 다시 불러오기를 눌러 주세요.' : cause instanceof Error ? cause.message : '인원 목록을 불러오지 못했습니다.')
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }
    void load()
    return () => controller.abort()
  }, [revision, detailReload, detailReadOnly, onPersonDetailNavigate])

  useEffect(() => {
    if (!selectedId) return
    const controller = new AbortController()
    const load = async () => {
      setDetailLoading(true)
      setDetailError('')
      try {
        const response = await fetch(`${API_BASE}/reservists/${encodeURIComponent(selectedId)}/training-hours`,
          { signal: controller.signal })
        if (!response.ok) throw new Error(await responseError(response, '훈련 기록을 불러오지 못했습니다.'))
        const result = await response.json() as {
          records: TrainingRecord[]
          progress: TrainingProgress[]
          recalculation_audit?: RecalculationAudit[]
        }
        if (!controller.signal.aborted) {
          setRecords(result.records ?? [])
          setTrainingProgress(result.progress ?? [])
          setRecalculationAudit(result.recalculation_audit ?? [])
        }
      } catch (cause) {
        if (!controller.signal.aborted) setDetailError(detailReadOnly ? '훈련 정보를 불러오지 못했습니다. 다시 불러오기를 눌러 주세요.' : cause instanceof Error ? cause.message : '훈련 기록을 불러오지 못했습니다.')
      } finally {
        if (!controller.signal.aborted) setDetailLoading(false)
      }
    }
    void load()
    return () => controller.abort()
  }, [selectedId, revision, detailReload, detailReadOnly])

  // Copilot 검색 결과(군번 목록)는 기존 검색 조건 위에 한 번 더 걸립니다.
  const copilotIds = useMemo(() => copilotFilter ? new Set(copilotFilter.ids) : null, [copilotFilter])
  const [seenCopilotFilter, setSeenCopilotFilter] = useState(copilotFilter)
  if (copilotFilter !== seenCopilotFilter) {
    setSeenCopilotFilter(copilotFilter)
    setPage(1)
  }
  const squadNames = useMemo(() => new Map(squads.map(squad => [squad.id, squad.name])), [squads])
  const units = useMemo(() => [...new Set(people.map(person => person.unit).filter((name): name is string => !!name))].sort(), [people])
  const positions = useMemo(() => [...new Set(people.map(person => person.position).filter((name): name is string => !!name))].sort(), [people])
  const years = useMemo(() => [...new Set(people.map(person => person.service_year)
    .filter((number): number is number => number !== null))].sort((a, b) => a - b), [people])
  const squadCategories = useMemo(() => [...new Set(people.map(person => person.squad_category_label)
    .filter((label): label is string => !!label))].sort(rosterCollator.compare), [people])
  const trainingTypeOptions = useMemo(() => [...new Set(people.map(person => person.training_type)
    .filter((label): label is string => !!label))].sort(rosterCollator.compare), [people])
  const searchFiltered = useMemo(() => people.filter(person => {
    const term = appliedFilters.query.toLocaleLowerCase()
    return (!copilotIds || copilotIds.has(person.military_number))
      && (!term || person.name.toLocaleLowerCase().includes(term) || person.military_number.toLocaleLowerCase().includes(term))
      && (!appliedFilters.unit || (appliedFilters.unit === '__unassigned__'
        ? person.squad_id === null : person.unit === appliedFilters.unit))
      && (!appliedFilters.status || operationalStatusKeys(person.operational_statuses).includes(appliedFilters.status))
      && (!appliedFilters.position || person.position === appliedFilters.position)
      && (!appliedFilters.year || String(person.service_year) === appliedFilters.year)
      && (!appliedFilters.training || ((person.training_hours_summary?.unmet_required_hours ?? 0) > 0
        && person.training_hours_summary?.training_status !== '훈련 예정'))
      && matchesOptionalFilter(person.squad_category_label, appliedFilters.squadCategory)
      && matchesOptionalFilter(person.training_type, appliedFilters.trainingType)
  }), [people, appliedFilters, copilotIds])
  const groupOptions = useMemo(() => {
    if (groupTab === 'none') return []
    return sortGroupValues([...new Set(searchFiltered.map(person => groupKeyFor(person, groupTab)))], groupTab)
  }, [searchFiltered, groupTab])
  const filtered = useMemo(() => {
    if (groupTab === 'none' || groupValue === null) return searchFiltered
    return searchFiltered.filter(person => groupKeyFor(person, groupTab) === groupValue)
  }, [searchFiltered, groupTab, groupValue])
  const personNumbers = useMemo(() => new Map(people.map((person, index) => [person.military_number, index + 1])), [people])
  const sorted = useMemo(() => {
    const value = (person: ResourcePerson): string | number | null => {
      switch (sort.key) {
        case 'checked': return Number(checked.has(person.military_number))
        case 'number': return personNumbers.get(person.military_number) ?? 0
        case 'squad_id': return person.squad_id === null ? null : (squadNames.get(person.squad_id) ?? `${person.squad_id}번 분대`)
        case 'status': return operationalStatusLabels(person.operational_statuses).join(', ')
        case 'training_remaining': return person.training_hours_summary?.unmet_required_hours ?? null
        case 'training_hours': return person.training_hours_summary?.remaining_hours ?? null
        case 'squad_category': return person.squad_category_label ?? null
        case 'formation_category': return person.formation_category_label ?? null
        case 'training_type': return person.training_type ?? null
        case 'formation_check': return Number(hasFormationMismatch(person))
        default: return person[sort.key]
      }
    }
    return [...filtered].sort((a, b) => {
      const left = value(a)
      const right = value(b)
      // 미편성 인원은 편성 부대 내림차순에서 맨 앞에 표시합니다.
      if (left === null || right === null) {
        const comparison = left === right ? 0 : left === null ? 1 : -1
        return sort.key === 'squad_id' && sort.direction === 'descending' ? -comparison : comparison
      }
      const comparison = typeof left === 'number' && typeof right === 'number'
        ? left - right : rosterCollator.compare(String(left), String(right))
      return sort.direction === 'ascending' ? comparison : -comparison
    })
  }, [filtered, sort, checked, personNumbers, squadNames])
  const changeSort = (key: SortKey) => {
    setSort(previous => ({ key, direction: previous.key === key && previous.direction === 'ascending' ? 'descending' : 'ascending' }))
    setPage(1)
  }
  const selectGroupTab = (tab: GroupTab) => {
    setGroupTab(tab)
    setPage(1)
    if (tab === 'rankYear') setRankYearOptionsVisible(true)
    if (tab === 'none') { setGroupValue(null); return }
    const values = sortGroupValues([...new Set(searchFiltered.map(person => groupKeyFor(person, tab)))], tab)
    setGroupValue(values[0] ?? null)
  }
  const selectGroupValue = (value: string) => { setGroupValue(value); setPage(1) }
  const visibleRosterColumns = visibleColumns.map(key => ({ key, label: ROSTER_COLUMN_LABELS[key] }))
  const renderPersonCell = (person: ResourcePerson, key: RosterColumn) => {
    switch (key) {
      case 'name': {
        const warnings = operationalStatusKeys(person.operational_statuses).filter(label => warningStatusKeys.has(label))
        const mismatch = hasFormationMismatch(person) && !warnings.includes('편성 확인 필요')
        return <td key={key} className="rm-table-name" title={person.name}>
          <span className="rm-name-cell rm-cell-fit">
            <span className="rm-name-text">{person.name}</span>
            {warnings.map(label => <span key={label} className="rm-roster-warning-icon" role="img"
              aria-label={operationalStatusLabel(label)} title={operationalStatusLabel(label)}>!</span>)}
            {mismatch && <span className="rm-roster-warning-icon" role="img"
              aria-label="편성 확인 필요" title={mismatchTitle(person)}>!</span>}
          </span>
        </td>
      }
      case 'squad_category': return <td key={key} className="fr-cell-text">{person.squad_category_label ?? '—'}</td>
      case 'formation_category': return <td key={key} className="fr-cell-text">{person.formation_category_label ?? '—'}</td>
      case 'training_type': return <td key={key} className="fr-cell-text" title={person.training_type ?? undefined}>{person.training_type ?? '—'}</td>
      case 'training_hours': {
        const summary = person.training_hours_summary
        return <td key={key} className="fr-cell-text">{summary
          ? `${formatHours(summary.credited_hours)} / ${formatHours(summary.required_hours)} / ${formatHours(summary.remaining_hours)}`
          : <span className="fr-cell-muted">연차 미등록</span>}</td>
      }
      case 'formation_check': return <td key={key}>{hasFormationMismatch(person)
        ? <span className="fr-mismatch-icon" role="img" aria-label="편성 확인 필요" title={mismatchTitle(person)}>!</span>
        : <span className="fr-cell-muted" aria-label="해당 없음">—</span>}</td>
      case 'military_number': return <td key={key} className="rm-num" title={person.military_number}>{person.military_number}</td>
      case 'branch': return <td key={key}>{person.branch}</td>
      case 'rank': return <td key={key}>{person.rank ?? '—'}</td>
      case 'position': return <td key={key} title={person.position ?? undefined}>{person.position ?? '—'}</td>
      case 'specialty': return <td key={key} className="rm-specialty-cell">
        <span>{person.specialty ?? '—'}{person.specialty_name && ` · ${person.specialty_name}`}</span>
        {person.specialty_category && <small>{person.specialty_category}</small>}
      </td>
      case 'squad_id': return <td key={key} title={squadLabel(person)}>{squadLabel(person)}</td>
      case 'status': {
        const labels = operationalStatusLabels(person.operational_statuses)
        return <td key={key} className="rm-status-cell" title={labels.length > 0 ? labels.join(', ') : undefined}>
          <span className="rm-cell-fit"><OperationalStatusBadges statuses={person.operational_statuses} /></span>
        </td>
      }
      case 'mobilization_status': return <td key={key}>{person.mobilization_status ?? '—'}</td>
      case 'service_year': return <td key={key}>{person.service_year === null ? '—' : `${person.service_year}년차`}</td>
      case 'training_remaining': return <td key={key} className="rm-training-hours-cell"
        title={person.training_hours_summary ? trainingHoursTitle(person.training_hours_summary) : '연차 미등록'}>{person.training_hours_summary
        ? <TrainingHoursBar
            summary={person.training_hours_summary}
            size="compact"
            statusLabel={person.training_hours_summary.training_status === 'NEEDS_REVIEW'
              ? 'NEEDS_REVIEW'
              : person.training_hours_summary.training_status}
            onActivate={() => openPerson(person.military_number)}
          />
        : <span className="rm-training-summary-missing">연차 미등록</span>}</td>
      default: return null
    }
  }
  const renderPersonRow = (person: ResourcePerson) => <tr key={person.military_number}
    className={selectedId === person.military_number ? 'is-selected' : ''}
    tabIndex={0} aria-selected={selectedId === person.military_number}
    onClick={() => openPerson(person.military_number)}
    onKeyDown={event => {
      if (event.target !== event.currentTarget) return
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault()
        openPerson(person.military_number)
      }
    }}>
    <td><input type="checkbox" aria-label={`${person.name} 선택`} checked={checked.has(person.military_number)}
      onClick={event => event.stopPropagation()}
      onChange={event => toggleChecked(person.military_number, event.target.checked)} /></td>
    {visibleRosterColumns.map(column => renderPersonCell(person, column.key))}
  </tr>
  const pageSize = 20
  const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize))
  const actualPage = Math.min(page, pageCount)
  const pageRows = sorted.slice((actualPage - 1) * pageSize, actualPage * pageSize)
  const selected = people.find(person => person.military_number === selectedId) ?? null
  const checkedOnPage = pageRows.length > 0 && pageRows.every(person => checked.has(person.military_number))
  const squadLabel = (person: ResourcePerson) => person.squad_id === null
    ? '-' : (squadNames.get(person.squad_id) ?? `${person.squad_id}번 분대`)

  const openPerson = (id: string) => {
    setRecords([]); setTrainingProgress([]); setRecalculationAudit([]); setDetailError(''); setActionError(''); setEditingRecord(null); setEditingYear(null); setCreatingTrainingYear(null); setEditorMessage('')
    setMainDetailTab('training'); setDetailLoading(true); setSelectedId(id)
    onPersonDetailNavigate?.(id, 'training')
  }
  const closePerson = () => {
    setSelectedId(null); setRecords([]); setDetailError(''); setActionError(''); setEditingRecord(null); setEditingYear(null); setCreatingTrainingYear(null); setEditorMessage('')
    onCloseDetail?.()
    onPersonDetailNavigate?.(null, 'training')
  }
  const changeDetailTab = (tab: PersonDetailTab) => {
    setMainDetailTab(tab)
    onPersonDetailNavigate?.(selectedId, tab, true)
  }
  const confirmPersonAssignment = async (person: ResourcePerson, squadId: number, reviewAcknowledged: boolean) => {
    const response = await authenticatedFetch(`${API_BASE}/squads/assignments/confirm`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        assignments: [{ person_id: person.military_number, squad_id: squadId }],
        review_acknowledged: reviewAcknowledged,
      }),
    })
    if (response.ok) {
      setReviewPrompt(null)
      setActionError('')
      onDataChanged()
      return
    }
    const failure = await readFormationError(response, '자동편성에 실패했습니다.')
    if (failure.review && !reviewAcknowledged) {
      const names = new Map(people.map(item => [item.military_number, item.name]))
      setReviewPrompt({ names: reviewWarningNames(failure.review.people, names), message: failure.review.message, squadId })
      return
    }
    throw new Error(failure.message)
  }
  const autoAssignPerson = async () => {
    if (!selected || selected.squad_id !== null || assignmentLoading) return
    setActionError('')
    setAssignmentLoading(true)
    try {
      const recommendationsResponse = await fetch(`${API_BASE}/squads/assignments/recommendations/${encodeURIComponent(selected.military_number)}`)
      if (!recommendationsResponse.ok) throw new Error(await responseError(recommendationsResponse, '자동편성 추천을 불러오지 못했습니다.'))
      const recommendations = await recommendationsResponse.json() as { squad_id: number }[]
      if (recommendations.length === 0) throw new Error('호환되는 분대가 없습니다. 먼저 편제에 분대를 추가하세요.')
      await confirmPersonAssignment(selected, recommendations[0].squad_id, false)
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : '자동편성에 실패했습니다.')
    } finally {
      setAssignmentLoading(false)
    }
  }
  const acknowledgeReviewAndAssign = async () => {
    if (!reviewPrompt || !selected || assignmentLoading) return
    setAssignmentLoading(true)
    try {
      await confirmPersonAssignment(selected, reviewPrompt.squadId, true)
    } catch (cause) {
      setReviewPrompt(null)
      setActionError(cause instanceof Error ? cause.message : '자동편성에 실패했습니다.')
    } finally {
      setAssignmentLoading(false)
    }
  }
  const refreshDetails = () => {
    if (!selectedId) return
    setDetailError('')
    setDetailLoading(true)
    fetch(`${API_BASE}/reservists/${encodeURIComponent(selectedId)}/training-hours`)
      .then(async response => {
        if (!response.ok) throw new Error(await responseError(response, '훈련 정보를 불러오지 못했습니다.'))
        return response.json() as Promise<{ records: TrainingRecord[]; progress: TrainingProgress[] }>
      })
      .then(result => { setRecords(result.records ?? []); setTrainingProgress(result.progress ?? []) })
      .catch(cause => setActionError(cause instanceof Error ? cause.message : '훈련 정보를 불러오지 못했습니다.'))
      .finally(() => setDetailLoading(false))
  }
  const editYear = (year: number) => {
    const rows = records.filter(record => record.education_year === year)
    if (rows.length === 0) setCreatingTrainingYear(year)
    else if (rows.length === 1) setEditingRecord(rows[0])
    else setEditingYear(year)
  }
  const submitCreatePerson = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setCreatePersonError('')
    const previousHours = createPersonForm.previous_training_hours.trim()
    if (!createPersonForm.military_number.trim() || !createPersonForm.name.trim()) {
      setCreatePersonError('군번과 이름은 필수 입력 항목입니다.')
      return
    }
    if (previousHours && (!Number.isInteger(Number(previousHours)) || Number(previousHours) < 0)) {
      setCreatePersonError('이전 훈련시간은 0 이상의 정수로 입력하세요.')
      return
    }

    setCreatePersonLoading(true)
    try {
      const payload = {
        ...createPersonForm,
        military_number: createPersonForm.military_number.trim(),
        name: createPersonForm.name.trim(),
        unit: createPersonForm.unit.trim() || null,
        callup_unit: createPersonForm.callup_unit.trim() || null,
        assembly_time: createPersonForm.assembly_time.trim() || null,
        response_time: createPersonForm.response_time.trim() || null,
        address: createPersonForm.address.trim() || null,
        specialty: createPersonForm.specialty.trim() || null,
        previous_training_hours: previousHours ? Number(previousHours) : null,
      }
      const response = await fetch(`${API_BASE}/persons`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
      if (!response.ok) throw new Error(await responseError(response, '인원 등록에 실패했습니다.'))

      setCreatePersonOpen(false)
      setCreatePersonForm(initialCreatePersonForm)
      setInput(''); setUnit(''); setStatus(''); setTrainingFilter(''); setPosition(''); setYear('')
      setSquadCategoryFilter(''); setTrainingTypeFilter('')
      setAppliedFilters({ query: '', unit: '', status: '', position: '', year: '', training: '', squadCategory: '', trainingType: '' })
      setPage(1); setChecked(new Set())
      onDataChanged()
    } catch (cause) {
      setCreatePersonError(cause instanceof Error ? cause.message : '인원 등록에 실패했습니다.')
    } finally {
      setCreatePersonLoading(false)
    }
  }
  const toggleChecked = (id: string, value: boolean) => setChecked(previous => {
    const next = new Set(previous)
    if (value) next.add(id)
    else next.delete(id)
    return next
  })
  const submitSearch = () => {
    setAppliedFilters({
      query: input.trim(), unit, status, position, year, training: trainingFilter,
      squadCategory: squadCategoryFilter, trainingType: trainingTypeFilter,
    })
    setPage(1)
  }
  const reset = () => {
    setInput(''); setUnit(''); setStatus(''); setTrainingFilter(''); setPosition(''); setYear('')
    setSquadCategoryFilter(''); setTrainingTypeFilter('')
    setAppliedFilters({ query: '', unit: '', status: '', position: '', year: '', training: '', squadCategory: '', trainingType: '' })
    setPage(1)
    setChecked(new Set())
    setGroupTab('none')
    setGroupValue(null)
  }
  const metrics: { label: string; number: number; description: string; color: 'blue' | 'orange' | 'green' }[] = [
    { label: '전체 대상자', number: people.length, description: '전체 예비군 등록 인원', color: 'blue' },
    { label: '분대 편성', number: people.filter(person => person.squad_id !== null).length, description: '소속 분대가 있는 인원', color: 'blue' },
    { label: '미편성', number: people.filter(person => person.squad_id === null).length, description: '소속 분대가 없는 인원', color: 'orange' },
    { label: '편성 대상', number: people.filter(person => person.operational_statuses.includes('편성 가능')).length, description: '개인 자격 충족 미편성 인원', color: 'green' },
  ]

  return <div className={detailPersonId ? undefined : 'rm-roster-layout'}>
    {!detailPersonId && <div className="rm-roster-main">
      <RosterHeading>예비군 대상자 관리</RosterHeading>
      <RosterSummary metrics={metrics.map(metric => ({ ...metric, value: loading ? '—' : `${metric.number.toLocaleString('ko-KR')}명` }))} />
      <form className="rm-search-controls" onSubmit={event => { event.preventDefault(); submitSearch() }}>
        <label className="rm-query-input"><span aria-hidden="true">⌕</span><input aria-label="성명 또는 군번 검색"
          value={input} onChange={event => setInput(event.target.value)} placeholder="이름, 군번을 입력하세요." /></label>
        <select aria-label="소속 선택" value={unit} onChange={event => setUnit(event.target.value)}>
          <option value="">소속 선택</option><option value="__unassigned__">소속 분대 없음</option>
          {units.map(value => <option key={value} value={value}>{value}</option>)}
        </select>
        <select aria-label="상태 선택" value={status} onChange={event => setStatus(event.target.value)}>
          <option value="">상태 선택</option>
          {operationalStatusOptions.map(key => <option key={key} value={key}>{operationalStatusLabel(key)}</option>)}
        </select>
        <select aria-label="직책 선택" value={position} onChange={event => setPosition(event.target.value)}>
          <option value="">직책 선택</option>{positions.map(value => <option key={value} value={value}>{value}</option>)}
        </select>
        <select aria-label="연차 선택" value={year} onChange={event => setYear(event.target.value)}>
          <option value="">연차 선택</option>{years.map(value => <option key={value} value={value}>{value}년차</option>)}
        </select>
        <select aria-label="훈련 상태 선택" value={trainingFilter} onChange={event => setTrainingFilter(event.target.value)}>
          <option value="">훈련 상태 전체</option><option value="incomplete">훈련 미이수</option>
        </select>
        <select aria-label="분대 구분 선택" value={squadCategoryFilter} onChange={event => setSquadCategoryFilter(event.target.value)}>
          <option value="">분대 구분 전체</option><option value={UNKNOWN_FILTER_VALUE}>분대 구분 없음</option>
          {squadCategories.map(value => <option key={value} value={value}>{value}</option>)}
        </select>
        <select aria-label="훈련 유형 선택" value={trainingTypeFilter} onChange={event => setTrainingTypeFilter(event.target.value)}>
          <option value="">훈련 유형 전체</option><option value={UNKNOWN_FILTER_VALUE}>훈련 유형 미확인</option>
          {trainingTypeOptions.map(value => <option key={value} value={value}>{value}</option>)}
        </select>
        <button type="submit" className="rm-btn rm-btn-primary">검색</button>
        <button type="button" className="rm-btn" onClick={reset}>초기화</button>
      </form>
      <section className="rm-person-list" aria-label="편성인원 목록">
        <nav className="rm-group-tabs" aria-label="편성인원목록 정렬 기준">
          {groupTabs.map(tab => <button key={tab.key} type="button"
            className={groupTab === tab.key ? 'is-active' : ''}
            aria-current={groupTab === tab.key ? 'page' : undefined}
            onClick={() => selectGroupTab(tab.key)}>{tab.label}</button>)}
        </nav>
        {groupTab === 'rankYear' && <button type="button" className="rm-rank-year-toggle"
          aria-expanded={rankYearOptionsVisible} aria-controls="rm-rank-year-options"
          onClick={() => setRankYearOptionsVisible(visible => !visible)}>
          <span>계급/연차별 목록</span>
          <span className="rm-rank-year-toggle-current">{groupValue ?? '조건 선택'}</span>
          <strong>{rankYearOptionsVisible ? '숨기기' : '보기'}</strong>
          <span className="rm-rank-year-toggle-icon" aria-hidden="true">{rankYearOptionsVisible ? '⌃' : '⌄'}</span>
        </button>}
        {groupTab !== 'none' && <nav
          id={groupTab === 'rankYear' ? 'rm-rank-year-options' : undefined}
          hidden={groupTab === 'rankYear' && !rankYearOptionsVisible}
          className={`rm-group-options${groupTab === 'rankYear' ? ' is-rank-year' : ''}`}
          aria-label="세부 목록 선택">
          {groupOptions.length === 0 ? <span className="rm-group-options-empty">해당 조건의 목록이 없습니다.</span>
            : groupTab === 'rankYear'
              ? rankCategoryOrder.map(category => {
                const prefix = `${category} · `
                const categoryOptions = groupOptions.filter(value => value.startsWith(prefix))
                return categoryOptions.length === 0 ? null : <div className="rm-rank-year-column" key={category}>
                  <strong className="rm-rank-year-column-title">{category}</strong>
                  <div className="rm-rank-year-column-options">{categoryOptions.map(value => <button key={value} type="button"
                    className={groupValue === value ? 'is-active' : ''}
                    aria-current={groupValue === value ? 'page' : undefined}
                    onClick={() => selectGroupValue(value)}>{value.slice(prefix.length)}</button>)}</div>
                </div>
              })
              : groupOptions.map(value => <button key={value} type="button"
                className={groupValue === value ? 'is-active' : ''}
                aria-current={groupValue === value ? 'page' : undefined}
                onClick={() => selectGroupValue(value)}>{value}</button>)}
        </nav>}
        <div className="rm-person-list-toolbar">
          <label><input type="checkbox" checked={checkedOnPage} disabled={pageRows.length === 0}
            onChange={event => {
              const isChecked = event.target.checked
              setChecked(previous => {
                const next = new Set(previous)
                pageRows.forEach(person => isChecked ? next.add(person.military_number) : next.delete(person.military_number))
                return next
              })
            }} />현재 페이지 전체선택</label>
          <span>선택 {checked.size}명</span>
          {copilotFilter && <span className="rm-copilot-filter">Copilot: {copilotFilter.label}
            <button type="button" onClick={onClearCopilotFilter} aria-label="Copilot 필터 해제" title="필터 해제">×</button></span>}
          <span className="rm-list-total">총 {filtered.length.toLocaleString('ko-KR')}명</span>
          <div className="rm-column-options">
            <button type="button" className="rm-column-options-trigger" aria-expanded={columnOptionsOpen}
              aria-controls="rm-roster-column-options" onClick={() => setColumnOptionsOpen(open => !open)}>
              표시 항목
            </button>
            {columnOptionsOpen && <div id="rm-roster-column-options" className="fr-column-panel"
              role="group" aria-label="표시 항목">
              <h3>표시 순서</h3>
              <ol>{visibleColumns.map((key, index) => <li key={key}>
                {isRequiredRosterColumn(key)
                  ? <span className="fr-column-required">{ROSTER_COLUMN_LABELS[key]} <small>기본</small></span>
                  : <label><input type="checkbox" checked onChange={() => toggleColumn(key, false)} />{ROSTER_COLUMN_LABELS[key]}</label>}
                <button type="button" aria-label={`${ROSTER_COLUMN_LABELS[key]} 위로`} disabled={index === 0}
                  onClick={() => moveColumn(key, -1)}>↑</button>
                <button type="button" aria-label={`${ROSTER_COLUMN_LABELS[key]} 아래로`} disabled={index === visibleColumns.length - 1}
                  onClick={() => moveColumn(key, 1)}>↓</button>
              </li>)}</ol>
              {OPTIONAL_ROSTER_COLUMNS.some(column => !visibleColumns.includes(column.key)) && <>
                <h3>추가할 항목</h3>
                <ul>{OPTIONAL_ROSTER_COLUMNS.filter(column => !visibleColumns.includes(column.key)).map(column => <li key={column.key}>
                  <label><input type="checkbox" checked={false} onChange={() => toggleColumn(column.key, true)} />{column.label}</label>
                </li>)}</ul>
              </>}
              <button type="button" className="fr-column-reset" onClick={resetColumns}>기본값으로</button>
            </div>}
          </div>
          <button type="button" className="rm-roster-add-button" onClick={() => {
            setCreatePersonForm(initialCreatePersonForm)
            setCreatePersonError('')
            setCreatePersonOpen(true)
          }}>+ 인원 추가</button>
        </div>
        {loading ? <p className="rm-list-message">인원 목록을 불러오는 중입니다.</p>
          : error ? <p className="rm-list-message rm-error">{error}</p>
          : <div className="rm-list-scroll"><table className="rm-person-table rm-person-table--resizable" ref={tableRef}
            style={{ width: 40 + visibleRosterColumns.reduce((sum, column) => sum + columnWidth(column.key), 0) }}>
            <colgroup><col style={{ width: '40px' }} />{visibleRosterColumns.map(column =>
              <col key={column.key} style={{ width: `${columnWidth(column.key)}px` }} />)}</colgroup>
            <thead><tr><th scope="col" aria-label="선택" />
              {visibleRosterColumns.map(column => <th key={column.key} scope="col"
              aria-sort={sort.key === column.key ? sort.direction : 'none'}>
              <button type="button" className="rm-sort-button" onClick={() => changeSort(column.key)} title={column.label}
                aria-label={`${column.label}, ${sort.key === column.key && sort.direction === 'ascending' ? '내림차순' : '오름차순'} 정렬`}>
                <span>{column.label}</span>
                <span className="rm-sort-indicator" aria-hidden="true">{sort.key === column.key ? (sort.direction === 'ascending' ? '▼' : '▲') : ''}</span>
              </button>
              <ColumnResizeHandle label={column.label} width={columnWidth(column.key)}
                onPreview={width => setDragWidth({ key: column.key, width })}
                onCommit={width => commitColumnWidth(column.key, width)}
                onAutoFit={() => autoFitColumn(column.key)}
                onReset={() => resetColumnWidth(column.key)} />
            </th>)}</tr></thead>
            <tbody>{pageRows.map(renderPersonRow)}</tbody>
          </table>{filtered.length === 0 && <p className="rm-list-message">검색 결과가 없습니다.</p>}</div>}
        <RosterPagination total={filtered.length} page={actualPage} pageSize={pageSize} onPageChange={setPage} label="인원 목록 페이지" />
      </section>
    </div>}
    {(detailPersonId || linkedPersonId) && !selected && <div className="rm-person-detail-backdrop">
      <section className="rm-person-detail" role={detailReadOnly ? 'region' : 'dialog'} aria-modal={detailReadOnly ? undefined : true} aria-label="대상자 상세 정보">
        <header className="rm-detail-heading"><h2>대상자 상세 정보</h2><div className="rm-detail-heading-actions">
          {(detailReadOnly || onPersonDetailNavigate) && <button type="button" onClick={() => setDetailReload(value => value + 1)}>다시 불러오기</button>}
          <button type="button" onClick={closePerson}>닫기</button>
        </div></header>
        <div className="rm-detail-body"><p className="rm-detail-note" role={error || !loading ? 'alert' : 'status'}>
          {loading ? '인원 정보를 불러오는 중입니다.' : error || '해당 인원을 찾을 수 없습니다.'}
        </p></div>
      </section>
    </div>}
    {selected && <div className="rm-person-detail-backdrop" onMouseDown={event => {
      if (event.target === event.currentTarget) closePerson()
    }}>
      <section className="rm-person-detail" role={detailReadOnly ? 'region' : 'dialog'} aria-modal={detailReadOnly ? undefined : true} aria-label="대상자 상세 정보">
      <header className="rm-detail-heading"><h2>대상자 상세 정보</h2><div className="rm-detail-heading-actions">
        {(detailReadOnly || onPersonDetailNavigate) && <button type="button" onClick={() => setDetailReload(value => value + 1)}>다시 불러오기</button>}
        {!detailReadOnly && selected.squad_id === null && <button type="button" className="rm-detail-auto-assign"
          disabled={assignmentLoading || !selected.operational_statuses.includes('편성 가능')}
          title={selected.operational_statuses.includes('편성 가능') ? '동원 분류와 무관하게 같은 직책의 호환 분대에 자동편성' : '활성·1년차 이상·직책 등록이 필요하며, 학생예비군과 현재 보류·연기·일부보류 대상자는 제외됩니다.'}
          onClick={() => void autoAssignPerson()}>{assignmentLoading ? '편성 중...' : '자동편성'}</button>}
        <button type="button" autoFocus={detailReadOnly} onClick={closePerson}>닫기</button>
      </div></header>
      <div className="rm-detail-body">
        <div className="rm-detail-person"><span className="rm-detail-avatar" aria-hidden="true">♙</span><div>
          <h3>{selected.name}</h3><p>군번: {selected.military_number}</p>
          <span className="rm-detail-tag">{squadLabel(selected)}</span>
        </div></div>
        <nav className="rm-detail-tabs" role="tablist" aria-label="대상자 상세 탭">
          {([['training', '훈련현황'], ['card', '편성카드']] as const).map(([tab, label]) => <button key={tab}
            type="button" role="tab" id={`detail-${detailPersonId ? 'embedded' : 'roster'}-${selected.military_number}-${tab}-tab`}
            aria-controls={`detail-${detailPersonId ? 'embedded' : 'roster'}-${selected.military_number}-${tab}`}
            aria-selected={mainDetailTab === tab} tabIndex={mainDetailTab === tab ? 0 : -1}
            className={mainDetailTab === tab ? 'is-active' : ''} onClick={() => changeDetailTab(tab)}
            onKeyDown={event => {
              const next = event.key === 'Home' ? 'training' : event.key === 'End' ? 'card'
                : ['ArrowLeft', 'ArrowRight'].includes(event.key) ? tab === 'card' ? 'training' : 'card' : null
              if (!next) return
              event.preventDefault()
              changeDetailTab(next)
              event.currentTarget.parentElement?.querySelector<HTMLButtonElement>(`[aria-controls$="-${next}"]`)?.focus()
            }}>{label}</button>)}
        </nav>
        <section className="rm-detail-card" hidden={mainDetailTab !== 'card'} role="tabpanel"
          id={`detail-${detailPersonId ? 'embedded' : 'roster'}-${selected.military_number}-card`}
          aria-labelledby={`detail-${detailPersonId ? 'embedded' : 'roster'}-${selected.military_number}-card-tab`}>
          <div className="rm-training-panel-heading"><h4>인적사항</h4>
            <FormationCardDownloadButton key={selected.military_number} militaryNumber={selected.military_number} name={selected.name} />
          </div>
          <PersonProfileFields key={selected.military_number} readOnly={detailReadOnly} person={selected} squadName={squadLabel(selected)} onSaved={updated => {
            const oldNumber = selected.military_number
            setPeople(current => current.map(person => person.military_number === oldNumber ? { ...person, ...updated } : person))
            setSelectedId(current => current === oldNumber ? updated.military_number : current)
            setChecked(current => { const next = new Set(current); if (next.delete(oldNumber)) next.add(updated.military_number); return next })
            if (updated.military_number !== oldNumber) onPersonDetailNavigate?.(updated.military_number, 'card', true)
            onDataChanged()
          }} />
        </section>
        <section hidden={mainDetailTab !== 'training'} role="tabpanel"
          id={`detail-${detailPersonId ? 'embedded' : 'roster'}-${selected.military_number}-training`}
          aria-labelledby={`detail-${detailPersonId ? 'embedded' : 'roster'}-${selected.military_number}-training-tab`}>
        {editorMessage && <p className="rm-detail-note" role="status">{editorMessage}</p>}
        {actionError && <p className="rm-detail-note rm-error">{actionError}</p>}
        {detailLoading ? <p className="rm-detail-note">훈련 정보를 불러오는 중입니다.</p>
          : detailError ? <p className="rm-detail-note rm-error">{detailError}</p>
          : <div className="rm-detail-overview">
            <section className="rm-detail-overview-profile">
              <div className="rm-training-panel-heading"><h4>인적사항</h4>
                <FormationCardDownloadButton key={selected.military_number} militaryNumber={selected.military_number} name={selected.name} />
              </div>
              <PersonProfileFields key={selected.military_number} readOnly={detailReadOnly} person={selected} squadName={squadLabel(selected)} onSaved={updated => {
                const oldNumber = selected.military_number
                setPeople(current => current.map(person => person.military_number === oldNumber ? { ...person, ...updated } : person))
                setSelectedId(current => current === oldNumber ? updated.military_number : current)
                setChecked(current => { const next = new Set(current); if (next.delete(oldNumber)) next.add(updated.military_number); return next })
                if (updated.military_number !== oldNumber) onPersonDetailNavigate?.(updated.military_number, 'training', true)
                onDataChanged()
              }} />
            </section>
            <TrainingProgressPanel
              person={selected}
              currentYear={selected.service_year}
              progress={trainingProgress}
              records={records}
              audit={recalculationAudit}
              onOpenTrainingEvent={onOpenTrainingEvent}
              onEditYear={detailReadOnly ? undefined : editYear}
              onEditRecord={detailReadOnly ? undefined : setEditingRecord}
              onAddPlannedYear={detailReadOnly ? undefined : setCreatingTrainingYear}
            />
          </div>}
        </section>
      </div>
      </section>
    </div>}
    {selected && editingYear !== null && <PanelDialog title={`${editingYear}년차 수정할 훈련 선택`} className="rm-result-dialog" onClose={() => setEditingYear(null)}>
      <div className="rm-result-dialog-body"><p>연차 전체의 시간을 직접 바꾸지 않고, 수정할 훈련 기록 한 건을 선택합니다.</p>
        {records.filter(record => record.education_year === editingYear).map(record => <button type="button" className="rm-year-record-choice" key={record.id}
          onClick={() => { setEditingYear(null); setEditingRecord(record) }}>
          {record.training_type} · {record.training_round}차 · {record.scheduled_date ?? '일정 미부과'} · {record.training_hours}시간
        </button>)}
      </div>
    </PanelDialog>}
    {selected && editingRecord && <PersonResultEditor key={`${selected.military_number}-${editingRecord.id}`} person={selected.military_number}
      record={editingRecord} onClose={() => setEditingRecord(null)}
      onSaved={() => {
        setEditingRecord(null); setEditorMessage('훈련 결과 1건을 저장했습니다.'); refreshDetails(); onDataChanged()
      }}
      onRefresh={async () => {
        const response = await authenticatedFetch(`${API_BASE}/reservists/${encodeURIComponent(selected.military_number)}/training-hours`, {}, { preserveSessionOnUnauthorized: true })
        if (!response.ok) throw new CorrectionError('최신 훈련 자료를 불러오지 못했습니다. 권한과 연결 상태를 확인해 주세요.', response.status, response.headers.get('X-Request-ID') ?? '')
        const data = await response.json() as { records: TrainingRecord[]; progress: TrainingProgress[]; recalculation_audit: RecalculationAudit[] }
        setRecords(data.records); setTrainingProgress(data.progress); setRecalculationAudit(data.recalculation_audit)
        return data.records.find(record => record.id === editingRecord.id) ?? null
      }} />}
    {selected && creatingTrainingYear !== null && <TrainingRecordCreateDialog
      key={`${selected.military_number}-${creatingTrainingYear}`}
      person={selected.military_number}
      serviceYear={creatingTrainingYear}
      planned={creatingTrainingYear > (selected.service_year ?? creatingTrainingYear)}
      trainingTypes={[...new Set([
        ...trainingProgress.find(item => item.service_year === creatingTrainingYear)?.training_plan.map(plan => plan.name) ?? [],
        ...records.filter(record => record.education_year === creatingTrainingYear).map(record => record.training_type),
      ])]}
      onClose={() => setCreatingTrainingYear(null)}
      onSaved={() => {
        setCreatingTrainingYear(null)
        setEditorMessage(creatingTrainingYear > (selected.service_year ?? creatingTrainingYear)
          ? `${creatingTrainingYear}년차 훈련 예정 기록을 추가했습니다.`
          : `${creatingTrainingYear}년차 훈련 기록을 추가했습니다.`)
        refreshDetails()
        onDataChanged()
      }}
    />}
    {createPersonOpen && <div className="rm-create-person-backdrop" onMouseDown={event => {
      if (event.target === event.currentTarget && !createPersonLoading) setCreatePersonOpen(false)
    }}>
      <section className="rm-create-person-dialog" role="dialog" aria-modal="true" aria-labelledby="rm-create-person-title">
        <header><div><span>NEW RESERVIST</span><h2 id="rm-create-person-title">신규 인원 추가</h2></div>
          <button type="button" aria-label="닫기" disabled={createPersonLoading} onClick={() => setCreatePersonOpen(false)}>×</button>
        </header>
        <form onSubmit={submitCreatePerson}>
          <div className="rm-create-person-grid">
            <label>군번 *<input autoFocus required value={createPersonForm.military_number} onChange={event => setCreatePersonForm(form => ({ ...form, military_number: event.target.value }))} /></label>
            <label>이름 *<input required value={createPersonForm.name} onChange={event => setCreatePersonForm(form => ({ ...form, name: event.target.value }))} /></label>
            <label>군별<select value={createPersonForm.branch} onChange={event => setCreatePersonForm(form => ({ ...form, branch: event.target.value }))}>{personBranches.map(branch => <option key={branch}>{branch}</option>)}</select></label>
            <label>계급<select value={createPersonForm.rank} onChange={event => setCreatePersonForm(form => ({ ...form, rank: event.target.value }))}>{personRanks.map(rank => <option key={rank}>{rank}</option>)}</select></label>
            <label>복무연차<input type="number" min="1" max="8" required value={createPersonForm.service_year} onChange={event => setCreatePersonForm(form => ({ ...form, service_year: Number(event.target.value) }))} /></label>
            <label>동원구분<select value={createPersonForm.mobilization_status} onChange={event => setCreatePersonForm(form => ({ ...form, mobilization_status: event.target.value }))}>{personMobilizationStatuses.filter(status => createPersonForm.service_year > 4 || status !== '해당없음').map(status => <option key={status}>{status}</option>)}</select></label>
            <label>직책 *<input required value={createPersonForm.position} onChange={event => setCreatePersonForm(form => ({ ...form, position: event.target.value }))} /></label>
            <label>소속부대<input value={createPersonForm.unit} onChange={event => setCreatePersonForm(form => ({ ...form, unit: event.target.value }))} /></label>
            <label>소집부대<input maxLength={100} value={createPersonForm.callup_unit} onChange={event => setCreatePersonForm(form => ({ ...form, callup_unit: event.target.value }))} /></label>
            <label>집결일시<input maxLength={100} value={createPersonForm.assembly_time} onChange={event => setCreatePersonForm(form => ({ ...form, assembly_time: event.target.value }))} /></label>
            <label>응소시간<input maxLength={100} value={createPersonForm.response_time} onChange={event => setCreatePersonForm(form => ({ ...form, response_time: event.target.value }))} /></label>
            <label>주소<input maxLength={255} value={createPersonForm.address} onChange={event => setCreatePersonForm(form => ({ ...form, address: event.target.value }))} /></label>
            <label>주특기<input value={createPersonForm.specialty} onChange={event => setCreatePersonForm(form => ({ ...form, specialty: event.target.value }))} /></label>
            <label>이전 훈련시간<input type="number" min="0" step="1" value={createPersonForm.previous_training_hours} onChange={event => setCreatePersonForm(form => ({ ...form, previous_training_hours: event.target.value }))} /><small>이수시간이 있으면 전입 인원으로 등록됩니다.</small></label>
            <label>등록 상태<select value={createPersonForm.status} onChange={event => setCreatePersonForm(form => ({ ...form, status: event.target.value }))}><option value="active">활성</option><option value="on_leave">휴가 중</option></select></label>
          </div>
          <p className="rm-create-person-note">새 인원은 미편성 상태로 등록됩니다. 부대 배정은 전투편성기구도에서 진행할 수 있습니다.</p>
          {createPersonError && <p className="rm-create-person-error" role="alert">{createPersonError}</p>}
          <footer><button type="button" disabled={createPersonLoading} onClick={() => setCreatePersonOpen(false)}>취소</button>
            <button type="submit" disabled={createPersonLoading}>{createPersonLoading ? '등록 중...' : '인원 등록'}</button></footer>
        </form>
      </section>
    </div>}
    {reviewPrompt && <ReviewWarningDialog names={reviewPrompt.names} message={reviewPrompt.message}
      busy={assignmentLoading} onCancel={() => setReviewPrompt(null)}
      onConfirm={() => void acknowledgeReviewAndAssign()} />}
  </div>
}

function TrainingProgressPanel({ person, currentYear, progress, records, audit, onOpenTrainingEvent, onEditYear, onEditRecord, onAddPlannedYear }: {
  person: Pick<ResourcePerson, 'military_number' | 'name'>
  currentYear: number | null
  progress: TrainingProgress[]
  records: TrainingRecord[]
  audit: RecalculationAudit[]
  onOpenTrainingEvent?: (scheduleId: number) => void
  onEditYear?: (year: number) => void
  onEditRecord?: (record: TrainingRecord) => void
  onAddPlannedYear?: (year: number) => void
}) {
  const plannedYears = new Set(records
    .filter(record => ['scheduled', '훈련 예정'].includes(record.attendance_status))
    .map(record => record.education_year))
  const years = progress.filter(item => item.service_year > 0
    && (currentYear === null || item.service_year <= currentYear || plannedYears.has(item.service_year)))
  return <div className="rm-training-panel rm-training-panel--full">
    <div className="rm-training-panel-heading"><h4>연차별 현황</h4>
      <FormationCardDownloadButton key={person.military_number} militaryNumber={person.military_number} name={person.name} />
    </div>
    <div className="training-hours-legend" aria-label="훈련 달성률 색상 범례">
      <span><i className="is-low" />0% 미이수</span>
      <span><i className="is-mid" />50% 진행</span>
      <span><i className="is-high" />100% 이수</span>
    </div>
    {years.map(item => {
      const summary: TrainingHoursSummary = {
        required_hours: item.required_hours,
        counted_hours: item.completed_hours,
        credited_hours: item.credited_hours,
        recognized_hours: item.recognized_hours,
        carryover_hours: item.carryover_hours,
        unmet_required_hours: item.unmet_required_hours,
        remaining_hours: item.remaining_hours,
        training_status: item.training_status,
        needs_review_reason: item.needs_review_reason,
        over_limit: item.over_limit,
      }
      const yearRecords = records.filter(record => record.education_year === item.service_year)
      const canEditYear = onEditYear && (currentYear === null || item.service_year <= currentYear)
      return <section className="training-hours-year-card" key={item.service_year} aria-label={`${item.service_year}년차 훈련현황`}>
        <div className="training-hours-year-heading">
          <strong>{item.service_year}년차{item.service_year === currentYear ? ' · 현재' : ''}</strong>
          <div className="rm-year-heading-actions">
          {canEditYear && <button type="button" className="rm-btn rm-year-edit"
            title={yearRecords.length ? '수정할 훈련 기록을 선택합니다.' : '훈련 기록이 없어 새 기록을 추가합니다.'}
            aria-label={`${item.service_year}년차 훈련 결과 ${yearRecords.length ? '수정' : '추가'}`}
            onClick={() => onEditYear(item.service_year)}>{yearRecords.length ? '수정' : '추가'}</button>}
          <TrainingStatusChip
            summary={summary}
            statusLabel={summary.training_status === 'NEEDS_REVIEW'
              ? 'NEEDS_REVIEW'
              : summary.training_status}
          />
          </div>
        </div>
        <TrainingHoursBar summary={summary} size="full"
          onActivate={canEditYear && yearRecords.length ? () => onEditYear(item.service_year) : undefined} />
        {item.service_year === currentYear && onAddPlannedYear
          && progress.some(next => next.service_year === item.service_year + 1)
          && <button type="button" className="rm-year-add" aria-label={`${item.service_year + 1}년차 훈련 예정 추가`}
            title={`${item.service_year + 1}년차 훈련 예정 추가`}
            onClick={() => onAddPlannedYear(item.service_year + 1)}><span aria-hidden="true">+</span></button>}
        {item.service_year === currentYear && item.transfer_hours != null && item.transfer_hours > 0 &&
          <div className="training-hours-copy"><small>올해 전입 인정 {item.transfer_hours}시간</small></div>}
        <TrainingResultsPanel currentYear={currentYear} records={yearRecords} progress={progress}
          serviceYears={[item.service_year]} compact onOpenTrainingEvent={onOpenTrainingEvent} />
        <TrainingRecordsPanel records={yearRecords} onEdit={canEditYear ? onEditRecord : undefined} />
      </section>
    })}
    {years.length === 0 && <><p className="rm-detail-note">표시할 연차별 훈련 현황이 없습니다.</p><TrainingRecordsPanel records={records} onEdit={onEditRecord} /></>}
    <details className="training-hours-audit">
      <summary>훈련 감사 이력 ({audit.length})</summary>
      {audit.length === 0 ? <p>표시할 감사 이력이 없습니다.</p> : <div className="training-hours-audit-list">
        {audit.map(entry => <article key={entry.id}>
          <strong>{entry.reason} · {entry.actor}</strong>
          <time dateTime={entry.created_at}>{new Date(entry.created_at).toLocaleString('ko-KR')}</time>
          {entry.changes.map((change, index) => <p key={`${change.entity}-${change.key}-${index}`}>
            {change.entity} · {change.key}: {JSON.stringify(change.before ?? null)} → {JSON.stringify(change.after ?? null)}
          </p>)}
        </article>)}
      </div>}
    </details>
  </div>
}

type RoundStatusKind = 'attended' | 'completed' | 'absent' | 'postponed' | 'hold' | 'pending' | 'scheduled'
const roundStatusLabel: Record<RoundStatusKind, string> = {
  attended: '참석', completed: '이수', absent: '무단불참', postponed: '연기', hold: '보류', pending: '미처리', scheduled: '훈련 예정',
}
const attendanceKind = (status: string | undefined): RoundStatusKind => {
  if (!status) return 'pending'
  if (['이수', 'completed'].includes(status)) return 'completed'
  if (['참석', 'attended', '조기퇴소'].includes(status)) return 'attended'
  if (['무단불참', '무단_불참', 'unexcused_absence'].includes(status)) return 'absent'
  if (['연기', 'postponed'].includes(status)) return 'postponed'
  if (['보류', 'round_hold'].includes(status)) return 'hold'
  if (['훈련 예정', 'scheduled'].includes(status)) return 'scheduled'
  return 'pending'
}
const effectiveAttendanceStatus = (record?: TrainingRecord | null) => record?.effective_attendance_status ?? record?.attendance_status
type RoundCell = {
  round: number
  kind: RoundStatusKind
  label: string
  trainingHours: number
  requiredHours?: number | null
  scheduleId?: number | null
}
const isTypeITraining = (trainingType: string) =>
  ['동원훈련Ⅰ형', '동원훈련I형', '동원훈련1형'].includes(trainingType.replace(/\s/g, ''))
const prosecutionLabel = (status: string, hasCause: boolean, kind: RoundStatusKind) =>
  !hasCause ? status : kind === 'absent' ? '무단불참 · 고발 대상' : `${status} · 무단불참 고발 사유 있음`

function buildYearRounds(records: TrainingRecord[], year: number): RoundCell[] {
  const byRound = new Map<number, TrainingRecord>()
  const prosecutionRounds = new Set<number>()
  for (const record of records) {
    if (record.education_year !== year) continue
    if (record.prosecution_trigger) prosecutionRounds.add(record.training_round)
    const existing = byRound.get(record.training_round)
    if (!existing || record.id > existing.id) byRound.set(record.training_round, record)
  }
  const cells: RoundCell[] = []
  let carriedFromRound: number | null = null
  for (let round = 1; round <= 3; round++) {
    const record = byRound.get(round)
    const roundDetails = {
      trainingHours: record?.training_hours ?? 0,
      requiredHours: record?.required_hours,
      scheduleId: record?.schedule_id,
    }
    const attendanceStatus = effectiveAttendanceStatus(record)
    const kind = attendanceKind(attendanceStatus)
    const label = (status: string) => prosecutionLabel(status, prosecutionRounds.has(round), kind)
    if (kind === 'hold') {
      // 보류: exempt this round's training hour, do not carry it forward.
      cells.push({ round, kind, label: label('보류 (면제)'), ...roundDetails })
      carriedFromRound = null
      continue
    }
    if (kind === 'postponed') {
      cells.push({ round, kind, label: label(`연기 (${round}차 유지)`), ...roundDetails })
      carriedFromRound = null
      continue
    }
    if (kind === 'pending' && carriedFromRound !== null) {
      cells.push({ round, kind: 'pending', label: label(`${carriedFromRound}차 이월분 대기`), ...roundDetails })
      carriedFromRound = null
      continue
    }
    if (kind === 'absent') {
      cells.push({ round, kind, label: label('무단불참'), ...roundDetails })
      carriedFromRound = round < 3 ? round : null
    } else {
      const status = attendanceStatus === '조기퇴소' ? '조기퇴소' : roundStatusLabel[kind]
      cells.push({
        round,
        kind,
        label: label(status),
        ...roundDetails,
      })
      carriedFromRound = null
    }
  }
  return cells
}
function buildSingleStatus(records: TrainingRecord[]): RoundCell {
  const latest = records.reduce<TrainingRecord | null>((best, record) => (!best || record.id > best.id ? record : best), null)
  const attendanceStatus = effectiveAttendanceStatus(latest)
  const kind = attendanceKind(attendanceStatus)
  const status = attendanceStatus === '조기퇴소' ? '조기퇴소' : roundStatusLabel[kind]
  const label = prosecutionLabel(status, records.some(record => record.prosecution_trigger), kind)
  return {
    round: 0,
    kind,
    label,
    trainingHours: latest?.training_hours ?? 0,
    requiredHours: latest?.required_hours,
    scheduleId: latest?.schedule_id,
  }
}
function TrainingResultsPanel({ currentYear, records, progress, serviceYears, compact = false, onOpenTrainingEvent }: {
  currentYear: number | null
  records: TrainingRecord[]
  progress: TrainingProgress[]
  serviceYears?: number[]
  compact?: boolean
  onOpenTrainingEvent?: (scheduleId: number) => void
}) {
  const years = serviceYears ?? (currentYear === null ? [] : Array.from({ length: currentYear }, (_, index) => index + 1))
  return <div className={`rm-training-panel${compact ? ' rm-training-panel--annual' : ''}`}>
    {!compact && <div className="rm-training-panel-heading"><h4>차수별 훈련 결과</h4><span>현재 및 과거 연차 · 훈련 종류별 결과와 이수시간</span></div>}
    {years.length === 0 ? <p className="rm-detail-note">해당 연차의 훈련 결과가 없습니다.</p> : <div className="rm-round-grid">
      {years.map(year => {
        const yearRecords = records.filter(record => record.education_year === year)
        const annualProgress = progress.find(item => item.service_year === year)
        const trainingTypes = [...new Set([...annualProgress?.training_plan.map(plan => plan.name) ?? [], ...yearRecords.map(record => record.training_type)])]
        const hasAnyRecord = trainingTypes.length > 0
        return <div className="rm-round-grid-row" key={year}>
          {!compact && <span className="rm-round-grid-year">{year}년차{annualProgress && <small>{annualProgress.completed_hours}/{annualProgress.required_hours}시간</small>}</span>}
          <div className="rm-round-grid-groups">
            {trainingTypes.map(type => {
              const typeRecords = yearRecords.filter(record => record.training_type === type)
              const immediateTypeI = isTypeITraining(type)
              const cells = immediateTypeI
                ? [buildSingleStatus(typeRecords)]
                : buildYearRounds(typeRecords, year)
              return <div className="rm-round-grid-type" key={type}>
                <span className="rm-round-grid-type-label">{type}</span>
                <div className={`rm-round-grid-cells${immediateTypeI ? ' rm-round-grid-cells--single' : ''}`}>
                  {cells.map(cell => <div key={cell.round} className={`rm-round-cell rm-round-cell--${cell.kind}`}>
                    <b>{immediateTypeI ? '결과' : `${cell.round}차`}</b><span>{cell.label}</span>
                    {cell.requiredHours != null
                      ? <small>{cell.trainingHours ?? 0}/{cell.requiredHours}시간</small>
                      : (cell.trainingHours ?? 0) > 0 && <small>{cell.trainingHours}시간</small>}
                    {cell.scheduleId != null && onOpenTrainingEvent && <button type="button"
                      onClick={() => { if (cell.scheduleId != null) onOpenTrainingEvent(cell.scheduleId) }}>훈련 일정 보기</button>}
                  </div>)}
                </div>
              </div>
            })}
            {!hasAnyRecord && <div className="rm-round-grid-type">
              <div className="rm-round-grid-cells rm-round-grid-cells--single">
                <div className="rm-round-cell rm-round-cell--pending"><b>결과</b><span>미처리</span></div>
              </div>
            </div>}
          </div>
        </div>
      })}
    </div>}
  </div>
}

function TrainingRecordsPanel({ records, onEdit }: {
  records: TrainingRecord[]
  onEdit?: (record: TrainingRecord) => void
}) {
  return <details className="rm-annual-records" open={records.length > 0}>
    <summary>훈련 기록 · 메모 ({records.length})</summary>
    {records.length === 0 ? <p className="rm-detail-note">등록된 훈련 기록이 없습니다.</p> : <div className="rm-record-table-wrap">
      <table className="rm-record-table"><thead><tr><th>훈련일</th><th>종류</th><th>차수</th><th>결과</th><th>인정시간</th><th>메모</th>{onEdit && <th>관리</th>}</tr></thead>
        <tbody>{records.map(record => <tr key={record.id}><td>{record.scheduled_date ?? '일정 미부과'}</td><td>{record.training_type}</td><td>{record.training_round}차</td>
          <td>{effectiveAttendanceStatus(record) === '조기퇴소' ? '조기퇴소' : roundStatusLabel[attendanceKind(effectiveAttendanceStatus(record))]}</td>
          <td>{record.training_hours}시간</td><td>{record.notes || '-'}</td>
          {onEdit && <td><button type="button" className="rm-record-action" onClick={() => onEdit(record)}
            aria-label={`${record.training_type} ${record.training_round}차 ${record.scheduled_date ?? ''} 결과 수정`}>수정</button></td>}</tr>)}</tbody>
      </table>
    </div>}
  </details>
}
