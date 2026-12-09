import { useEffect, useRef, useState } from 'react'
import { authenticatedFetch } from '../training/auth'
import { automaticAssignmentSummary, type FormationFillResult, operationalStatusKeys, operationalStatusLabel, operationalStatusLabels, operationalStatusOptions } from './personStatus'
import ResourceRosterPage from './ResourceRosterPage'

type Squad = {
  id: number
  name: string
  description: string | null
  person_count: number
  breakdown?: Record<string, number>
  roster?: SquadMember[]
}

type SquadMember = {
  military_number: string
  name: string
  branch: string
  rank: string | null
  category: string
  position: string | null
  specialty: string | null
  specialty_name: string | null
  specialty_category: string | null
  service_year: number | null
  status: string
  operational_statuses: string[]
}
type FormationPerson = {
  military_number: string
  name: string
  branch: string
  rank: string | null
  category: string
  position: string | null
  specialty: string | null
  specialty_name?: string | null
  specialty_category?: string | null
  service_year?: number | null
  status?: string
  operational_statuses: string[]
  squad_id: number | null
  squad_name: string | null
  assignment_state: 'assigned' | 'eligible' | 'excluded'
  exclusion_reason: string | null
}
type FormationRow = FormationPerson & { squadName: string }
type SquadCandidate = {
  military_number: string
  name: string
  branch: string
  category: string
  position: string | null
  service_year: number | null
  specialty: string | null
  tier: string
  rank: number
  reason: string
}
type SquadCandidateGroup = {
  branch: string
  category: string
  position: string
  year_band: string | null
  candidates: SquadCandidate[]
}
type SquadCandidateResponse = {
  squad_id: number
  squad_name: string
  current_count: number
  capacity: number
  groups: SquadCandidateGroup[]
  reason: string | null
}
type FormationOverview = {
  counts: {
    total_people: number
    assigned: number
    eligible_candidates: number
    excluded_candidates: number
    remaining_eligible: number
  }
  excluded_by_reason: Record<string, number>
  unplaced_by_reason: Record<string, number>
  people: FormationPerson[]
  gap_analysis: {
    branch: string
    category: string
    position: string | null
    year_band: string | null
    vacancies: number
    compatible_candidates: number
    gap: number
    shortage: number
    surplus: number
    planned_assignments: number
  }[]
  assignments: { military_number: string; squad_id: number; squad_name: string }[]
  total_shortfall: number
}

type OrganizationNode = {
  id: number
  parent_id: number | null
  kind: 'root' | 'company' | 'platoon' | 'squad'
  name: string
  squad_id: number | null
  person_count: number
  planned_strength: number | null
  planned_actual: number | null
  shortfall: number | null
}
type ScopedResult = FormationFillResult & {
  scope_id: number
  assigned?: { military_number: string; squad_id: number; name?: string }[]
}
type ExpansionResult = { created_platoons: { id: number; name: string }[]; created_squads: { id: number; squad_id: number; name: string }[]; total_platoons: number; total_squads: number }
type RolloverPreview = {
  preview_id: string
  calendar_year: number
  changes: { military_number: string; name: string; rank: string | null; old_year: number | null;
    new_year: number | null; old_band: string | null; new_band: string | null; squad_name: string | null }[]
  releases: { military_number: string; name: string; squad_name: string | null; reason: string }[]
  mixed_squads: { squad_id: number; squad_name: string | null }[]
}

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api'
type RosterSortKey = 'name' | 'branch' | 'position' | 'specialty' | 'service_year' | 'status' | 'squadName'
const rosterColumns: { key: RosterSortKey; label: string }[] = [
  { key: 'name', label: '이름 · 군번' }, { key: 'branch', label: '군별 · 계급' },
  { key: 'position', label: '직책' }, { key: 'specialty', label: '주특기' },
  { key: 'service_year', label: '연차' },
  { key: 'status', label: '상태' },
  { key: 'squadName', label: '소속 분대(편성 부대)' },
]
const rosterCollator = new Intl.Collator('ko', { numeric: true })
const unitNames: Record<OrganizationNode['kind'], string> = {
  root: '편제', company: '중대', platoon: '소대', squad: '분대',
}
const canAdd: Record<OrganizationNode['kind'], OrganizationNode['kind'][]> = {
  root: ['company', 'platoon', 'squad'], company: ['platoon', 'squad'],
  platoon: ['squad'], squad: [],
}

async function responseError(response: Response, fallback: string) {
  try {
    const data = await response.json() as { detail?: string }
    return data.detail ?? fallback
  } catch {
    return fallback
  }
}

export default function OrganizationPage({
  revision,
  onDataChanged,
  onOpenTrainingEvent,
}: {
  revision: number
  onDataChanged: () => void
  onOpenTrainingEvent?: (scheduleId: number) => void
}) {
  const [squads, setSquads] = useState<Squad[]>([])
  const [rosterError, setRosterError] = useState('')
  const [rosterLoading, setRosterLoading] = useState(true)
  const [retryCount, setRetryCount] = useState(0)
  const [detailPersonId, setDetailPersonId] = useState<string | null>(null)
  const [rollover, setRollover] = useState<RolloverPreview | null>(null)
  const [rolloverError, setRolloverError] = useState('')
  const [rolloverLoadedKey, setRolloverLoadedKey] = useState('')
  const [rolloverWorking, setRolloverWorking] = useState(false)
  const [rolloverOpen, setRolloverOpen] = useState(false)
  const [rolloverRefresh, setRolloverRefresh] = useState(0)
  const rolloverDialog = useRef<HTMLDialogElement>(null)
  const rolloverKey = `${revision}:${rolloverRefresh}`
  const rolloverLoading = rolloverLoadedKey !== rolloverKey

  useEffect(() => {
    if (rolloverOpen) rolloverDialog.current?.showModal()
    else rolloverDialog.current?.close()
  }, [rolloverOpen])

  useEffect(() => {
    const controller = new AbortController()
    fetch(`${API_BASE}/organization/year-rollover/preview`, { signal: controller.signal })
      .then(async response => {
        if (!response.ok) throw new Error(await responseError(response, '연차 변경을 불러오지 못했습니다.'))
        return response.json() as Promise<RolloverPreview>
      })
      .then(data => { if (!controller.signal.aborted) { setRollover(data); setRolloverError('') } })
      .catch(cause => { if (!controller.signal.aborted) {
        setRollover(null)
        setRolloverError(cause instanceof Error ? cause.message : '연차 변경을 불러오지 못했습니다.')
      } })
      .finally(() => { if (!controller.signal.aborted) setRolloverLoadedKey(rolloverKey) })
    return () => controller.abort()
  }, [rolloverKey])

  const applyRollover = async () => {
    if (!rollover || rolloverWorking) return
    setRolloverWorking(true); setRolloverError('')
    try {
      const response = await authenticatedFetch(`${API_BASE}/organization/year-rollover/confirm`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ preview_id: rollover.preview_id }),
      })
      if (!response.ok) throw new Error(await responseError(response, '연차 변경을 적용하지 못했습니다.'))
      setRolloverOpen(false)
      onDataChanged()
    } catch (cause) {
      setRolloverError(cause instanceof Error ? cause.message : '연차 변경을 적용하지 못했습니다.')
    } finally { setRolloverWorking(false) }
  }

  useEffect(() => {
    const controller = new AbortController()
    fetch(`${API_BASE}/squads`, { signal: controller.signal }).then(async response => {
      if (!response.ok) throw new Error(await responseError(response, '분대 목록을 불러오지 못했습니다.'))
      return response.json() as Promise<Squad[]>
    }).then(nextSquads => {
      if (controller.signal.aborted) return
      setSquads(nextSquads)
      setRosterError('')
    }).catch(cause => {
      if (!controller.signal.aborted) {
        setRosterError(cause instanceof Error ? cause.message : '편성 자료를 불러오지 못했습니다.')
      }
    }).finally(() => { if (!controller.signal.aborted) setRosterLoading(false) })
    return () => controller.abort()
  }, [revision, retryCount])

  const retry = () => {
    setRosterLoading(true)
    setRosterError('')
    setRetryCount(value => value + 1)
  }
  const refresh = () => {
    setRosterLoading(true)
    setRosterError('')
    onDataChanged()
  }
  return <>
    <OrganizationView squads={squads} refreshKey={`${revision}:${retryCount}`}
      onRefresh={refresh} onRetry={retry} rosterError={rosterError} rosterLoading={rosterLoading}
      onOpenPerson={setDetailPersonId} onOpenRollover={() => setRolloverOpen(true)}
      rolloverCount={rollover ? new Set([...rollover.changes, ...rollover.releases].map(person => person.military_number)).size : null} />
    <dialog ref={rolloverDialog} className="rm-org-release-dialog rm-org-rollover-dialog"
      aria-labelledby="rm-rollover-title" onCancel={event => {
        if (rolloverWorking) event.preventDefault()
        else setRolloverOpen(false)
      }}>
      <h2 id="rm-rollover-title">연차 변경 검토</h2>
      <p>확인 전에는 연차 변경과 그에 따른 편성 해제가 적용되지 않습니다.</p>
      {rolloverLoading && <p role="status">연차 변경을 불러오는 중입니다.</p>}
      {rolloverError && <p className="rm-org-error" role="alert">{rolloverError}</p>}
      {rollover && !rolloverLoading && <>
        <h3>연차 변경 {rollover.changes.length}명</h3>
        <ul>{rollover.changes.map(person => <li key={person.military_number}>
          {person.name} ({person.military_number}, {person.rank ?? '계급 미등록'}):
          {' '}{person.old_year ?? '미등록'} → {person.new_year ?? '미등록'}년차
          {' '}({person.old_band ?? '편성 제외'} → {person.new_band ?? '편성 제외'})
          {person.squad_name && ` · ${person.squad_name}`}
        </li>)}</ul>
        <h3>승인 시 편성 해제 {rollover.releases.length}명</h3>
        <ul>{rollover.releases.map(person => <li key={person.military_number}>
          {person.name} ({person.military_number}) · {person.squad_name ?? '분대 미등록'} · {person.reason}
        </li>)}</ul>
        {rollover.mixed_squads.length > 0 && <p>연차가 섞인 분대 {rollover.mixed_squads.length}개: {' '}
          {rollover.mixed_squads.map(squad => squad.squad_name ?? `${squad.squad_id}번 분대`).join(', ')}.
          기존 혼합 분대는 자동으로 분리하지 않습니다.
        </p>}
      </>}
      <div className="rm-org-release-actions">
        <button type="button" className="rm-org-save" disabled={rolloverWorking || rolloverLoading || !rollover
          || (!rollover.changes.length && !rollover.releases.length)}
          onClick={() => void applyRollover()}>{rolloverWorking ? '적용 중…' : '검토 후 적용'}</button>
        <button type="button" disabled={rolloverWorking} onClick={() => setRolloverRefresh(value => value + 1)}>다시 조회</button>
        <button type="button" disabled={rolloverWorking} onClick={() => setRolloverOpen(false)}>닫기</button>
      </div>
      <div className="rm-org-tree-legend" aria-label="분대 편성 상태 범례">
        <span className="is-empty">○ 공석</span><span className="is-partial">◐ 일부</span>
        <span className="is-full">● 만원</span><span className="is-alert">! 과원 / 확인 필요</span>
      </div>
    </dialog>
    {detailPersonId !== null && <ResourceRosterPage key={detailPersonId}
      revision={revision} onDataChanged={onDataChanged} onOpenTrainingEvent={onOpenTrainingEvent}
      detailPersonId={detailPersonId} onCloseDetail={() => setDetailPersonId(null)} />}
  </>
}

function OrganizationView({ squads, refreshKey, onRefresh, onRetry, rosterError, rosterLoading, onOpenPerson, onOpenRollover, rolloverCount }: {
  squads: Squad[]; refreshKey: string; onRefresh: () => void; onRetry: () => void;
  rosterError: string; rosterLoading: boolean;
  onOpenPerson: (id: string) => void;
  onOpenRollover: () => void; rolloverCount: number | null;
}) {
  const [nodes, setNodes] = useState<OrganizationNode[]>([])
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [expanded, setExpanded] = useState<Set<number>>(() => new Set())
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [overview, setOverview] = useState<FormationOverview | null>(null)
  const [overviewLoading, setOverviewLoading] = useState(true)
  const [overviewError, setOverviewError] = useState('')
  const [candidateState, setCandidateState] = useState<{
    key: string
    data: SquadCandidateResponse | null
    loading: boolean
    error: string
  }>({ key: '', data: null, loading: false, error: '' })
  const [candidateRefresh, setCandidateRefresh] = useState(0)
  const [treeQuery, setTreeQuery] = useState('')
  const [activePool, setActivePool] = useState<'new' | 'vacancies' | 'eligible' | 'excluded' | null>(null)
  const [showTree, setShowTree] = useState(true)
  const [showDetail, setShowDetail] = useState(() => window.innerWidth > 1500)
  const [working, setWorking] = useState(false)
  const [result, setResult] = useState<ScopedResult | null>(null)
  const [expansionResult, setExpansionResult] = useState<ExpansionResult | null>(null)
  const [draft, setDraft] = useState({
    query: '', status: '', category: '', branch: '', position: '', squadId: '', specialtyCategory: '',
  })
  const [applied, setApplied] = useState(draft)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(50)
  const [sort, setSort] = useState<{ key: RosterSortKey; direction: 'ascending' | 'descending' }>({ key: 'name', direction: 'ascending' })
  const [checkedMembers, setCheckedMembers] = useState<Set<string>>(() => new Set())
  const [releaseTarget, setReleaseTarget] = useState<{ id: number; name: string; personIds: string[] } | null>(null)
  const [releaseError, setReleaseError] = useState('')
  const releaseDialog = useRef<HTMLDialogElement>(null)
  const unitDialog = useRef<HTMLDialogElement>(null)
  const [unitEditor, setUnitEditor] = useState<{ mode: 'add' | 'rename'; node: OrganizationNode } | null>(null)
  const [unitKind, setUnitKind] = useState<OrganizationNode['kind']>('squad')
  const [unitName, setUnitName] = useState('')
  const [unitError, setUnitError] = useState('')

  useEffect(() => {
    if (unitEditor) unitDialog.current?.showModal()
    else unitDialog.current?.close()
  }, [unitEditor])

  useEffect(() => {
    if (releaseTarget) releaseDialog.current?.showModal()
    else releaseDialog.current?.close()
  }, [releaseTarget])

  const releaseMembers = async (nodeId: number, personIds: string[]) => {
    if (working || !personIds.length) return
    setWorking(true); setError(''); setReleaseError(''); setResult(null)
    try {
      const response = await authenticatedFetch(`${API_BASE}/organization/${nodeId}/release-members`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ person_ids: personIds }),
      })
      if (!response.ok) throw new Error(await responseError(response, '편성 해제에 실패했습니다.'))
      setReleaseTarget(null)
      setCheckedMembers(new Set())
      onRefresh()
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : '편성 해제에 실패했습니다.'
      setReleaseError(message)
    } finally { setWorking(false) }
  }

  useEffect(() => {
    const controller = new AbortController()
    fetch(`${API_BASE}/organization`, { signal: controller.signal }).then(async response => {
      if (!response.ok) throw new Error(await responseError(response, '편제 정보를 불러오지 못했습니다.'))
      return response.json() as Promise<OrganizationNode[]>
    }).then(data => {
      if (controller.signal.aborted) return
      setNodes(data)
      setSelectedId(current => data.some(node => node.id === current)
        ? current : (data.find(node => node.kind === 'root')?.id
          ?? data.find(node => node.kind === 'platoon')?.id ?? null))
      setError('')
    }).catch(e => {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : '편제 정보를 불러오지 못했습니다.')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [refreshKey])

  useEffect(() => {
    if (selectedId === null) return
    const controller = new AbortController()
    fetch(`${API_BASE}/organization/${selectedId}/formation-overview`, { signal: controller.signal })
      .then(async response => {
        if (!response.ok) throw new Error(await responseError(response, '편성 현황을 불러오지 못했습니다.'))
        return response.json() as Promise<FormationOverview>
      }).then(data => {
        if (!controller.signal.aborted) {
          setOverview(data)
          setOverviewError('')
        }
      }).catch(cause => {
        if (!controller.signal.aborted) {
          setOverviewError(cause instanceof Error ? cause.message : '편성 현황을 불러오지 못했습니다.')
        }
      }).finally(() => { if (!controller.signal.aborted) setOverviewLoading(false) })
    return () => controller.abort()
  }, [selectedId, refreshKey])

  const selectedCandidateNode = nodes.find(item => item.id === selectedId)
  const candidateRequestKey = selectedCandidateNode?.kind === 'squad'
    && selectedCandidateNode.squad_id !== null && activePool === 'eligible'
    ? `${selectedCandidateNode.id}:${refreshKey}:${candidateRefresh}` : null
  useEffect(() => {
    if (!candidateRequestKey || selectedCandidateNode?.kind !== 'squad'
      || selectedCandidateNode.squad_id === null) return
    const controller = new AbortController()
    fetch(`${API_BASE}/squads/${selectedCandidateNode.squad_id}/candidates`, { signal: controller.signal })
      .then(async response => {
        if (!response.ok) throw new Error(await responseError(response, '편성 대상 추천을 불러오지 못했습니다.'))
        return response.json() as Promise<SquadCandidateResponse>
      }).then(data => {
        if (!controller.signal.aborted) setCandidateState({
          key: candidateRequestKey, data, loading: false, error: '',
        })
      }).catch(cause => {
        if (!controller.signal.aborted) {
          setCandidateState({
            key: candidateRequestKey, data: null, loading: false,
            error: cause instanceof Error ? cause.message : '편성 대상 추천을 불러오지 못했습니다.',
          })
        }
      })
    return () => controller.abort()
  }, [candidateRequestKey, selectedCandidateNode])
  const currentCandidateState = candidateRequestKey && candidateState.key === candidateRequestKey
    ? candidateState : {
      key: candidateRequestKey ?? '', data: null,
      loading: candidateRequestKey !== null, error: '',
    }

  const selected = nodes.find(node => node.id === selectedId) ?? null
  const childrenOf = (id: number) => nodes.filter(node => node.parent_id === id)
  const descendants = (id: number): OrganizationNode[] => childrenOf(id).flatMap(node => [node, ...descendants(node.id)])
  const scopedNodes = selected ? [selected, ...descendants(selected.id)] : []
  const scopedIds = new Set(scopedNodes.map(node => node.squad_id).filter((id): id is number => id !== null))
  const squadNames = new Map(squads.map(squad => [squad.id, squad.name]))
  const rosterDetails = new Map(squads.flatMap(squad =>
    (squad.roster ?? []).map(person => [person.military_number, person] as const)))
  const roster: FormationRow[] = overview
    ? overview.people.map(person => ({
      ...person,
      ...rosterDetails.get(person.military_number),
      squadName: person.squad_id === null ? '' : squadNames.get(person.squad_id) ?? person.squad_name ?? '',
    }))
    : squads.filter(squad => scopedIds.has(squad.id)).flatMap(squad =>
      (squad.roster ?? []).map(person => ({
        ...person, squad_id: squad.id, squad_name: squad.name, squadName: squad.name,
        assignment_state: 'assigned' as const, exclusion_reason: null,
      })))
  const newAssignmentIds = new Set(
    (result?.assigned ?? overview?.assignments ?? []).map(person => person.military_number),
  )
  const poolRows = activePool === 'eligible' ? roster.filter(person => person.assignment_state === 'eligible')
    : activePool === 'excluded' ? roster.filter(person => person.assignment_state === 'excluded')
    : activePool === 'new' ? roster.filter(person => newAssignmentIds.has(person.military_number))
    : activePool === 'vacancies' ? []
    : roster.filter(person => person.assignment_state === 'assigned' && person.squad_id !== null
      && scopedIds.has(person.squad_id))
  const filtered = poolRows.filter(person => {
    const q = applied.query.trim().toLowerCase()
    return (!q || person.name.toLowerCase().includes(q) || person.military_number.toLowerCase().includes(q))
      && (!applied.category || person.category === applied.category)
      && (!applied.branch || person.branch === applied.branch)
      && (!applied.position || person.position === applied.position)
      && (!applied.squadId || String(person.squad_id ?? '') === applied.squadId)
      && (!applied.specialtyCategory || person.specialty_category === applied.specialtyCategory)
      && (!applied.status || operationalStatusKeys(person.operational_statuses).includes(applied.status))
  })
  const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize))
  const actualPage = Math.min(page, pageCount)
  const sorted = [...filtered].sort((a, b) => {
    const left = sort.key === 'status' ? operationalStatusLabels(a.operational_statuses).join(', ') : a[sort.key]
    const right = sort.key === 'status' ? operationalStatusLabels(b.operational_statuses).join(', ') : b[sort.key]
    if (left == null && right != null) return 1
    if (left != null && right == null) return -1
    const comparison = rosterCollator.compare(String(left ?? ''), String(right ?? ''))
    return (sort.direction === 'ascending' ? comparison : -comparison)
      || rosterCollator.compare(a.military_number, b.military_number)
  })
  const pageRows = sorted.slice((actualPage - 1) * pageSize, actualPage * pageSize)
  const selectedMembers = poolRows.filter(person => checkedMembers.has(person.military_number))
  const allMembersChecked = filtered.length > 0 && filtered.every(person => checkedMembers.has(person.military_number))
  const positions = [...new Set(roster.map(person => person.position).filter((value): value is string => !!value))].sort()
  const branches = [...new Set(roster.map(person => person.branch).filter(Boolean))].sort(rosterCollator.compare)
  const canReleaseSelected = selectedMembers.length > 0 && selectedMembers.every(person =>
    person.assignment_state === 'assigned' && person.squad_id !== null && scopedIds.has(person.squad_id))
  const breadcrumb: OrganizationNode[] = []
  if (selected) {
    let current: OrganizationNode | undefined = selected
    while (current) {
      breadcrumb.unshift(current)
      current = nodes.find(node => node.id === current?.parent_id)
    }
  }
  const mayAdd = selected ? canAdd[selected.kind] : []
  const canAutoFill = scopedNodes.some(node =>
    node.kind === 'squad' && node.planned_strength !== null)
  const candidateParents = selected ? nodes.filter(node =>
    node.id !== selected.id && canAdd[node.kind].includes(selected.kind)
      && !descendants(selected.id).some(child => child.id === node.id)) : []
  const selectedPathIds = new Set<number>()
  let selectedAncestor: OrganizationNode | undefined = selected ?? undefined
  while (selectedAncestor) {
    if (childrenOf(selectedAncestor.id).length) selectedPathIds.add(selectedAncestor.id)
    selectedAncestor = nodes.find(node => node.id === selectedAncestor?.parent_id)
  }
  const retry = () => {
    setLoading(true)
    setOverviewLoading(true)
    setError('')
    setOverviewError('')
    onRetry()
  }
  const refresh = () => {
    setLoading(true)
    setOverviewLoading(true)
    setError('')
    setOverviewError('')
    onRefresh()
  }
  const treeVisibleIds = new Set<number>()
  const treeSearchExpandedIds = new Set<number>()
  if (treeQuery.trim()) {
    const query = treeQuery.trim().toLocaleLowerCase()
    const matches = nodes.filter(node => node.name.toLocaleLowerCase().includes(query))
    for (const match of matches) {
      treeVisibleIds.add(match.id)
      let parent = nodes.find(node => node.id === match.parent_id)
      while (parent) {
        treeVisibleIds.add(parent.id)
        treeSearchExpandedIds.add(parent.id)
        parent = nodes.find(node => node.id === parent?.parent_id)
      }
    }
  }
  const selectNode = (node: OrganizationNode) => {
    setSelectedId(node.id)
    setCandidateRefresh(value => value + 1)
    setOverview(null)
    setOverviewLoading(true)
    setOverviewError('')
    setPage(1)
    setActivePool(null)
    setResult(null)
    setCheckedMembers(new Set())
    const path = new Set<number>()
    let current: OrganizationNode | undefined = node
    while (current) {
      if (childrenOf(current.id).length) path.add(current.id)
      current = nodes.find(item => item.id === current?.parent_id)
    }
    setExpanded(path)
  }

  const mutate = async (path: string, init: RequestInit, failure: string) => {
    setWorking(true); setError(''); setResult(null)
    try {
      const response = await fetch(`${API_BASE}${path}`, init)
      if (!response.ok) throw new Error(await responseError(response, failure))
      refresh()
    } catch (cause) { setError(cause instanceof Error ? cause.message : failure) }
    finally { setWorking(false) }
  }
  const openUnitEditor = (mode: 'add' | 'rename') => {
    if (!selected || working || (mode === 'add' && !mayAdd.length)) return
    setUnitName(mode === 'rename' ? selected.name : '')
    setUnitKind(mayAdd[0] ?? 'squad')
    setUnitError('')
    setUnitEditor({ mode, node: selected })
  }
  const saveUnit = async () => {
    if (!unitEditor || working || !unitName.trim()) return
    const { mode, node } = unitEditor
    setWorking(true); setUnitError('')
    try {
      const response = await fetch(`${API_BASE}/organization${mode === 'rename' ? `/${node.id}/name` : ''}`, {
        method: mode === 'rename' ? 'PATCH' : 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(mode === 'rename' ? { name: unitName.trim() }
          : { parent_id: node.id, kind: unitKind, name: unitName.trim() }),
      })
      if (!response.ok) throw new Error(await responseError(response, '편제 저장에 실패했습니다.'))
      if (mode === 'add') setExpanded(current => new Set([...current, node.id]))
      setUnitEditor(null)
      refresh()
    } catch (cause) { setUnitError(cause instanceof Error ? cause.message : '편제 저장에 실패했습니다.') }
    finally { setWorking(false) }
  }
  const deleteSelected = () => {
    if (!selected || selected.kind === 'root' || !window.confirm(`${selected.name}을(를) 삭제하시겠습니까?\n분대인 경우 연결된 분대도 함께 삭제됩니다. 하위 단위나 배정 인원이 있는 경우 삭제되지 않습니다.`)) return
    void mutate(`/organization/${selected.id}`, { method: 'DELETE' }, '편제 삭제 실패')
  }
  const moveSelected = (parentId: number) => {
    if (!selected) return
    void mutate(`/organization/${selected.id}/parent`, { method: 'PATCH',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ parent_id: parentId }) }, '편제 이동 실패')
    setExpanded(current => new Set([...current, parentId]))
  }
  const autoFill = async () => {
    if (!selected || working || !canAutoFill) return
    setWorking(true); setError(''); setResult(null)
    try {
      const response = await authenticatedFetch(`${API_BASE}/organization/${selected.id}/auto-fill`, { method: 'POST' })
      if (!response.ok) throw new Error(await responseError(response, '자동편성 실패'))
      const result = await response.json() as ScopedResult
      automaticAssignmentSummary(result)
      setResult(result)
      refresh()
    } catch (cause) { setError(cause instanceof Error ? cause.message : '자동편성 실패') }
    finally { setWorking(false) }
  }
  const expandFormation = async () => {
    if (!selected || selected.kind !== 'root' || working) return
    setWorking(true); setError(''); setExpansionResult(null)
    try {
      const response = await fetch(`${API_BASE}/organization/${selected.id}/expand`, { method: 'POST' })
      if (!response.ok) throw new Error(await responseError(response, '편제 확장 실패'))
      setExpansionResult(await response.json() as ExpansionResult)
      refresh()
    } catch (cause) { setError(cause instanceof Error ? cause.message : '편제 확장 실패') }
    finally { setWorking(false) }
  }

  const needsReviewSquadIds = new Set(squads.filter(squad =>
    squad.roster?.some(person => person.operational_statuses.includes('편성 확인 필요'))).map(squad => squad.id))
  const treeRows = (parentId: number | null, level: number): React.ReactNode =>
    nodes.filter(node => node.parent_id === parentId && (!treeQuery.trim() || treeVisibleIds.has(node.id)))
      .sort((a, b) => {
        const order = { root: 0, platoon: 1, company: 2, squad: 3 }
        return order[a.kind] - order[b.kind] || rosterCollator.compare(a.name, b.name)
      }).map(node => {
      const hasChildren = childrenOf(node.id).length > 0
      const open = treeQuery.trim() ? treeSearchExpandedIds.has(node.id)
        : expanded.has(node.id) || selectedPathIds.has(node.id)
      const childSquads = node.kind === 'squad' ? [node] : descendants(node.id).filter(child => child.kind === 'squad')
      const fillCount = node.kind === 'squad' ? node.person_count
        : childSquads.reduce((count, squad) => count + squad.person_count, 0)
      const fillCapacity = node.kind === 'squad' ? node.planned_strength
        : childSquads.reduce((count, squad) => count + (squad.planned_strength ?? 0), 0)
      const overfilled = fillCapacity !== null && fillCapacity > 0 && fillCount > fillCapacity
      const needsReview = childSquads.some(squad => squad.squad_id !== null && needsReviewSquadIds.has(squad.squad_id))
      const fill = fillCapacity ? Math.min(100, fillCount / fillCapacity * 100) : null
      const fillState = overfilled || needsReview ? 'alert'
        : fill === null || fillCount === 0 ? 'empty'
        : fill >= 100 ? 'full' : 'partial'
      const stateLabel = overfilled ? '과원' : needsReview ? '확인 필요'
        : fill === null ? '정원 미설정' : fillState === 'full' ? '만원'
        : fillState === 'partial' ? '일부 편성' : '공석'
      const complete = fillCapacity ? `${fillCount}/${fillCapacity}` : `${fillCount}/—`
      return <div key={node.id}>
        <div className={`rm-org-tree-item ${selectedId === node.id ? 'is-active' : ''}`}
          style={{ paddingLeft: `${12 + level * 13}px` }}>
          {hasChildren ? <button type="button" className="rm-org-toggle"
            aria-label={`${node.name} ${open ? '접기' : '펼치기'}`} aria-expanded={open}
            disabled={!!treeQuery.trim()}
            onClick={() => setExpanded(old => { const next = new Set(old); if (next.has(node.id)) next.delete(node.id); else next.add(node.id); return next })}>
            {open ? '▲' : '▼'}</button> : <span className="rm-org-toggle-placeholder" />}
          <button type="button" className="rm-org-tree-select" onClick={() => selectNode(node)}
            aria-current={selectedId === node.id ? 'page' : undefined}>
            <span aria-hidden="true" className="rm-org-folder">{node.kind === 'squad' ? '▢' : '▱'}</span>
            <span className="rm-org-tree-name">{node.name}<small>{unitNames[node.kind]}</small></span>
          </button>
          <span className={`rm-org-tree-count is-${fillState}`} aria-label={`${stateLabel}, ${complete}명`}>
            <span className="rm-org-tree-state">{overfilled ? '!' : needsReview ? '⚠' : fillState === 'full' ? '●' : fillState === 'partial' ? '◐' : '○'} {stateLabel}</span>
            <span>{complete}</span>
            {fill !== null && <span className="rm-org-tree-fill" aria-hidden="true"><i style={{ width: `${fill}%` }} /></span>}
          </span>
        </div>
        {hasChildren && open && treeRows(node.id, level + 1)}
      </div>
    })

  const scopedRoster = roster.filter(person => person.assignment_state === 'assigned'
    && person.squad_id !== null && scopedIds.has(person.squad_id))
  const capacity = selected?.planned_strength ?? null
  const fillRate = capacity && capacity > 0
    ? Math.min(100, Math.round((selected?.planned_actual ?? 0) / capacity * 100)) : null
  const vacancyCount = selected?.shortfall ?? overview?.total_shortfall ?? 0
  const newAssignmentCount = result?.total_assigned ?? overview?.assignments.length ?? 0
  const poolTitle = activePool === 'new' ? '신규 편성'
    : activePool === 'vacancies' ? '빈자리 분석'
    : activePool === 'eligible' ? '편성 대상'
    : activePool === 'excluded' ? '편성 제외' : '편성 인원'
  const resetFilters = () => {
    const empty = { query: '', status: '', category: '', branch: '', position: '', squadId: '', specialtyCategory: '' }
    setDraft(empty); setApplied(empty); setPage(1); setCheckedMembers(new Set())
  }

  return <div className={`rm-org-layout${showTree ? '' : ' is-tree-collapsed'}${showDetail ? '' : ' is-detail-collapsed'}`}>
    {showTree && <aside className="rm-org-navigator" aria-label="전투편성 트리">
      <header>
        <div><span>조직 구조</span><strong>편제 트리</strong></div>
        <button type="button" className="rm-org-icon-button" aria-label="편제 트리 접기"
          onClick={() => setShowTree(false)}>‹</button>
      </header>
      <div className="rm-org-tree-tools">
        <label><span aria-hidden="true">⌕</span><input aria-label="편제 검색" placeholder="부대 이름 검색"
          value={treeQuery} onChange={event => setTreeQuery(event.target.value)} /></label>
        <div>
          <button type="button" disabled={loading || nodes.length === 0}
            onClick={() => setExpanded(new Set(nodes.filter(node => childrenOf(node.id).length).map(node => node.id)))}>모두 펼치기</button>
          <button type="button" disabled={loading || nodes.length === 0}
            onClick={() => setExpanded(new Set())}>모두 접기</button>
        </div>
      </div>
      <div className="rm-org-tree" aria-label="편제 목록" aria-busy={loading}>
        {loading && <div className="rm-org-tree-skeleton" aria-label="편제 로딩 중">
          {[0, 1, 2, 3, 4].map(item => <i key={item} />)}
        </div>}
        {!loading && error && <div className="rm-org-empty-state is-error" role="alert">
          <strong>편제 정보를 불러오지 못했습니다.</strong><p>{error}</p>
          <button type="button" onClick={retry}>다시 시도</button>
        </div>}
        {!loading && !error && nodes.length === 0 && <div className="rm-org-empty-state">
          <strong>편제가 없습니다.</strong><p>관리자에게 편제 생성 권한을 요청해 주세요.</p>
        </div>}
        {!loading && !error && nodes.length > 0 && treeRows(null, 0)}
        {!loading && treeQuery.trim() && treeVisibleIds.size === 0
          && <p className="rm-org-tree-no-match">검색 결과가 없습니다.</p>}
      </div>
      <footer className="rm-org-toolbar" aria-label="편제 관리 도구">
        <button type="button" title="하위 편제 추가" aria-label="하위 편제 추가" disabled={working || !mayAdd.length} onClick={() => openUnitEditor('add')}><span aria-hidden="true">+</span></button>
        <button type="button" className="rm-org-toolbar-delete" title="선택 단위 삭제"
          aria-label="선택 단위 삭제" disabled={working || !selected || selected.kind === 'root'} onClick={deleteSelected}><span aria-hidden="true">−</span></button>
        <button type="button" title="이름 바꾸기" aria-label="이름 바꾸기" disabled={working || !selected} onClick={() => openUnitEditor('rename')}>
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M4 20h16M5 15l-1 4 4-1L19 7l-3-3L5 15ZM14 6l3 3" /></svg>
        </button>
        <span>편제 관리</span>
      </footer>
    </aside>}

    <main className="rm-org-main" aria-busy={loading || overviewLoading || rosterLoading || currentCandidateState.loading}>
      <header className="rm-org-page-header">
        <div className="rm-org-page-title">
          <span>전투편성기구도</span>
          <h1>{selected?.name ?? '편제 현황'}</h1>
          <p>{breadcrumb.map((node, index) => <span key={node.id}>{index > 0 ? ' / ' : ''}{node.name}</span>)}</p>
        </div>
        <div className="rm-org-header-actions">
          {!showTree && <button type="button" onClick={() => setShowTree(true)}>트리 열기</button>}
          {!showDetail && <button type="button" onClick={() => setShowDetail(true)}>상세 열기</button>}
          <button type="button" className="rm-org-secondary-action" onClick={onOpenRollover}>
            연차 변경 검토 {rolloverCount === null ? '' : `(${rolloverCount})`}
          </button>
          <details className="rm-org-rule-popover">
            <summary aria-label="편성 안내 보기"><span aria-hidden="true">i</span> 편성 안내</summary>
            <div role="note">후보는 최상위 동대 이름과 인원 소속이 양끝 공백 제거·NFC 정규화 후 정확히 일치해야 합니다. 다른 소속과 동원 상태 충돌은 제외하며, 동원미지정은 그 자체로 편성을 막지 않습니다.</div>
          </details>
          {selected?.kind === 'root' && <button type="button" className="rm-org-secondary-action" disabled={working}
            onClick={() => void expandFormation()}>소대·분대 확장</button>}
          <button type="button" className="rm-org-primary-action" disabled={working || !canAutoFill}
            onClick={() => void autoFill()}>{working ? '편성 중…' : '자동편성'}</button>
        </div>
      </header>

      <div className="rm-org-result-chips" aria-label="편성 결과 요약">
        <button type="button" className={activePool === 'new' ? 'is-active' : ''} onClick={() => { setActivePool('new'); setPage(1); setCheckedMembers(new Set()) }}
          title={result ? '최근 자동편성 결과의 신규 배정 인원' : '현재 서버 계획 기준 신규 편성 후보'}>
          신규 편성 <b>{newAssignmentCount}</b>
        </button>
        <button type="button" className={activePool === 'vacancies' ? 'is-active' : ''} onClick={() => { setActivePool('vacancies'); setPage(1); setCheckedMembers(new Set()) }}>
          남은 빈자리 <b>{vacancyCount}</b>
        </button>
        <button type="button" className={activePool === 'eligible' ? 'is-active' : ''} onClick={() => { setActivePool('eligible'); setPage(1); setCheckedMembers(new Set()) }}>
          편성 대상 <b>{overview?.counts.eligible_candidates ?? '—'}</b>
        </button>
        <button type="button" className={activePool === 'excluded' ? 'is-active' : ''} onClick={() => { setActivePool('excluded'); setPage(1); setCheckedMembers(new Set()) }}>
          편성 제외 <b>{overview?.counts.excluded_candidates ?? '—'}</b>
        </button>
      </div>

      <section className="rm-org-kpi-row" aria-label="편성 현황">
        <div className="rm-org-kpi-progress">
          <div><span>편성률</span><b>{fillRate === null ? '정원 미설정' : `${fillRate}%`}</b></div>
          <div className="rm-org-progress-track" role="progressbar" aria-label="편성률"
            aria-valuemin={0} aria-valuemax={100} aria-valuenow={fillRate ?? 0}>
            <i style={{ width: `${fillRate ?? 0}%` }} />
          </div>
          <small>{selected?.planned_actual ?? 0} / {capacity ?? '—'}명</small>
        </div>
      </section>

      <div className="rm-org-pool-tabs" role="tablist" aria-label="편성 인원 구분">
        <button type="button" role="tab" aria-selected={activePool === null}
          className={activePool === null ? 'is-active' : ''}
          onClick={() => { setActivePool(null); setPage(1); setCheckedMembers(new Set()) }}>
          편성 인원 <b>{scopedRoster.length}</b>
        </button>
        <button type="button" role="tab" aria-selected={activePool === 'eligible'}
          className={activePool === 'eligible' ? 'is-active' : ''}
          onClick={() => { setActivePool('eligible'); setPage(1); setCheckedMembers(new Set()) }}>
          편성 대상 <b>{overview?.counts.eligible_candidates ?? '—'}</b>
        </button>
        <button type="button" role="tab" aria-selected={activePool === 'excluded'}
          className={activePool === 'excluded' ? 'is-active' : ''}
          onClick={() => { setActivePool('excluded'); setPage(1); setCheckedMembers(new Set()) }}>
          편성 제외 <b>{overview?.counts.excluded_candidates ?? '—'}</b>
        </button>
      </div>

      {result && <div className="rm-org-result-banner" role="status">
        <strong>자동편성 결과</strong><span>{automaticAssignmentSummary(result)}</span>
      </div>}
      {expansionResult && <div className="rm-org-result-banner" role="status">
        <strong>편제 확장 완료</strong><span>소대 {expansionResult.total_platoons}개 · 분대 {expansionResult.total_squads}개</span>
      </div>}
      {selected && !canAutoFill && <div className="rm-org-alert" role="status">
        <span aria-hidden="true">i</span><div><strong>편성 가능한 분대가 없습니다.</strong><p>현재 단위 아래에 분대를 추가하거나 다른 편제 단위를 선택하세요.</p></div>
        {mayAdd.includes('squad') && <button type="button" onClick={() => openUnitEditor('add')}>분대 추가</button>}
      </div>}
      {error && <div className="rm-org-error" role="alert"><div><strong>요청을 완료하지 못했습니다.</strong><p>{error}</p></div>
        <button type="button" onClick={retry}>현황 다시 불러오기</button></div>}
      {rosterError && <div className="rm-org-error" role="alert"><div><strong>분대 자료를 불러오지 못했습니다.</strong><p>{rosterError}</p></div>
        <button type="button" onClick={retry}>다시 시도</button></div>}
      {overviewError && <div className="rm-org-error" role="alert"><div><strong>편성 풀을 불러오지 못했습니다.</strong><p>{overviewError}</p></div>
        <button type="button" onClick={retry}>다시 시도</button></div>}

      {selected && <form className="rm-org-filters" onSubmit={event => { event.preventDefault(); setApplied(draft); setPage(1); setCheckedMembers(new Set()) }}>
        <label className="rm-org-search"><span aria-hidden="true">⌕</span><input aria-label="편성 인원 검색" placeholder="이름 또는 군번 검색"
          value={draft.query} onChange={event => setDraft(p => ({ ...p, query: event.target.value }))} /></label>
        <select aria-label="군별 필터" value={draft.branch} onChange={event => setDraft(p => ({ ...p, branch: event.target.value }))}>
          <option value="">전체 군별</option>{branches.map(value => <option key={value}>{value}</option>)}
        </select>
        <select aria-label="소속 분대 필터" value={draft.squadId} onChange={event => setDraft(p => ({ ...p, squadId: event.target.value }))}>
          <option value="">전체 분대</option>{squads.map(squad => <option key={squad.id} value={squad.id}>{squad.name}</option>)}
        </select>
        <select aria-label="편성 상태 필터" value={draft.status} onChange={event => setDraft(p => ({ ...p, status: event.target.value }))}>
          <option value="">전체 상태</option>
          {operationalStatusOptions.map(key => <option key={key} value={key}>{operationalStatusLabel(key)}</option>)}
        </select>
        <select aria-label="인원 구분 필터" value={draft.category} onChange={event => setDraft(p => ({ ...p, category: event.target.value }))}>
          <option value="">전체 구분</option>{['병사', '부사관', '장교', '기타'].map(value => <option key={value}>{value}</option>)}
        </select>
        <select aria-label="직책 필터" value={draft.position} onChange={event => setDraft(p => ({ ...p, position: event.target.value }))}>
          <option value="">전체 직책</option>{positions.map(value => <option key={value}>{value}</option>)}
        </select>
        <button type="submit" className="rm-org-primary-action">검색</button>
        <button type="button" className="rm-org-clear-action" onClick={resetFilters}>초기화</button>
        <button type="button" className="rm-org-release-action" disabled={working || !canReleaseSelected}
          title={!canReleaseSelected ? '현재 편제 범위의 편성 인원을 선택하세요.' : undefined}
          onClick={() => { setReleaseError(''); setReleaseTarget({ id: selected.id, name: breadcrumb.map(node => node.name).join('>'), personIds: selectedMembers.map(person => person.military_number) }) }}>
          편성 해제{selectedMembers.length > 0 ? ` (${selectedMembers.length})` : ''}
        </button>
      </form>}

      {selected && activePool === 'vacancies' && <section className="rm-org-gap-panel" aria-label="빈자리 분석">
        <header><div><span>호환성 요약</span><h2>빈자리 분석</h2></div><p>편성 단위의 빈자리와 서버가 계산한 호환 후보 수입니다.</p></header>
        {overviewLoading && <div className="rm-org-table-skeleton" aria-label="빈자리 분석 로딩 중"><i /><i /><i /></div>}
        {!overviewLoading && overview?.gap_analysis.length ? <div className="rm-org-gap-scroll"><table>
          <thead><tr><th>군별</th><th>인원 구분</th><th>직책</th><th>연차 구간</th><th>빈자리</th><th>호환 후보</th><th>부족 / 잔여</th></tr></thead>
          <tbody>{overview.gap_analysis.map((gap, index) => <tr key={`${gap.branch}-${gap.category}-${gap.position}-${index}`}>
            <td>{gap.branch}</td><td>{gap.category}</td><td>{gap.position ?? '미등록'}</td>
            <td>{gap.year_band ?? '미등록'}</td>
            <td>{gap.vacancies}</td><td>{gap.compatible_candidates}</td>
            <td>{gap.shortage > 0 ? `후보 부족 ${gap.shortage}` : gap.surplus > 0 ? `후보 잔여 ${gap.surplus}` : '균형'}</td>
          </tr>)}</tbody>
        </table></div> : !overviewLoading && <div className="rm-org-empty-state">
          <strong>표시할 빈자리 분석이 없습니다.</strong><p>편제와 정원을 확인하거나 다른 단위를 선택하세요.</p>
        </div>}
      </section>}

      {selected && activePool === 'eligible' && selected.kind === 'squad' && <section className="rm-org-candidates" aria-label="분대 편성 대상 추천">
        <header><div><h2>{selected.name} 편성 대상</h2>
          <span>현재 {currentCandidateState.data?.current_count ?? selected.person_count}/{currentCandidateState.data?.capacity ?? selected.planned_strength ?? '—'}명</span></div>
          <small>공유 편성 규칙 및 자동편성 순위 기준 · 그룹별 최대 3명</small>
        </header>
        {currentCandidateState.loading && <div className="rm-org-table-skeleton" aria-label="편성 대상 추천 로딩 중" role="status"><i /><i /><i /></div>}
        {!currentCandidateState.loading && currentCandidateState.error && <div className="rm-org-empty-state is-error" role="alert">
          <strong>편성 대상 추천을 불러오지 못했습니다.</strong><p>{currentCandidateState.error}</p>
          <button type="button" onClick={() => setCandidateRefresh(value => value + 1)}>다시 시도</button>
        </div>}
        {!currentCandidateState.loading && !currentCandidateState.error && currentCandidateState.data?.groups.length
          ? <div className="rm-org-candidate-groups">{currentCandidateState.data.groups.map(group => <section key={`${group.branch}-${group.category}-${group.position}-${group.year_band}`}>
            <h3>{group.branch} {group.category} · {group.position} · {group.year_band ?? '연차 미등록'}</h3>
            <ol>{group.candidates.map(candidate => <li key={candidate.military_number}>
              <span className="rm-org-candidate-rank">{candidate.rank}순위</span>
              <span><strong>{candidate.name}</strong><small>{candidate.military_number} · {candidate.reason}</small></span>
            </li>)}</ol>
          </section>)}</div>
          : !currentCandidateState.loading && !currentCandidateState.error && <div className="rm-org-empty-state">
            <strong>{currentCandidateState.data?.reason ?? '편성 대상이 없습니다.'}</strong>
            <p>현재 분대와 호환되는 편성 대상이 없거나 분대 정원이 가득 찼습니다.</p>
          </div>}
      </section>}

      {selected && activePool !== 'vacancies' && !(activePool === 'eligible' && selected.kind === 'squad') && <section className="rm-org-roster" aria-label={`${poolTitle} 목록`}>
        <header className="rm-org-roster-heading"><div><h2>{poolTitle}</h2><span>{filtered.length}명</span></div>
          {activePool === 'eligible' && <small>편성 대상 여부는 서버 판정을 표시합니다.</small>}
        </header>
        <div className="rm-org-table-scroll">
          {(loading || rosterLoading || (overviewLoading && !overview)) && <div className="rm-org-table-skeleton" aria-label="인원 목록 로딩 중">
            {[0, 1, 2, 3, 4, 5].map(item => <i key={item} />)}
          </div>}
          {!loading && !rosterLoading && !overviewLoading && filtered.length === 0 && <div className="rm-org-empty-state">
            <strong>{activePool === 'eligible' ? '현재 편성 대상이 없습니다.'
              : activePool === 'excluded' ? '편성 제외 인원이 없습니다.'
              : activePool === 'new' ? '표시할 신규 편성 인원이 없습니다.'
              : '이 단위에 편성된 인원이 없습니다.'}</strong>
            <p>{activePool === 'eligible' ? '다른 결과 칩이나 검색 조건을 확인하세요.'
              : activePool === 'excluded' ? '제외 상태는 서버에서 제공하는 현재 상태를 기준으로 표시합니다.'
              : activePool === 'new' ? '자동편성 결과 또는 현재 계획에 신규 배정 인원이 없습니다.'
              : '왼쪽 트리에서 다른 분대나 상위 단위를 선택하세요.'}</p>
            {(applied.query || applied.branch || applied.squadId || applied.status || applied.position)
              && <button type="button" onClick={resetFilters}>검색 조건 초기화</button>}
          </div>}
          {!loading && !rosterLoading && !overviewLoading && filtered.length > 0 && <table>
            <colgroup>{[4, 21, 12, 11, 16, 8, 16, 12].map((width, index) => <col key={index} style={{ width: `${width}%` }} />)}</colgroup>
            <thead><tr><th className="rm-org-check-column"><input type="checkbox" aria-label="현재 필터 결과 전체 선택"
              title="현재 필터 결과 전체 선택" checked={allMembersChecked} disabled={working || filtered.length === 0}
              ref={element => { if (element) element.indeterminate = !allMembersChecked && selectedMembers.length > 0 }}
              onChange={event => setCheckedMembers(event.target.checked
                ? new Set(filtered.map(person => person.military_number)) : new Set())} /></th>
              {rosterColumns.map(column => <th key={column.key} scope="col" aria-sort={sort.key === column.key ? sort.direction : 'none'}>
                <button type="button" className="rm-sort-button"
                  aria-label={`${column.label}, ${sort.key === column.key && sort.direction === 'ascending' ? '내림차순' : '오름차순'} 정렬`}
                  onClick={() => { setSort(current => ({ key: column.key, direction: current.key === column.key && current.direction === 'ascending' ? 'descending' : 'ascending' })); setPage(1) }}>
                  <span>{column.label}</span><span className="rm-sort-indicator" aria-hidden="true">{sort.key === column.key ? (sort.direction === 'ascending' ? '↑' : '↓') : '↕'}</span>
                </button>
              </th>)}
            </tr></thead>
            <tbody>{pageRows.map(person => {
              const labels = operationalStatusLabels(person.operational_statuses)
              return <tr key={person.military_number} tabIndex={0}
                onClick={() => onOpenPerson(person.military_number)}
                onKeyDown={event => {
                  if (event.target !== event.currentTarget) return
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault()
                    onOpenPerson(person.military_number)
                  }
                }}>
                <td className="rm-org-check-column"><input type="checkbox" aria-label={`${person.name} 선택`}
                  checked={checkedMembers.has(person.military_number)} disabled={working}
                  onClick={event => event.stopPropagation()}
                  onChange={event => { const checked = event.target.checked; setCheckedMembers(previous => {
                    const next = new Set(previous); if (checked) next.add(person.military_number)
                    else next.delete(person.military_number); return next
                  }) }} /></td>
                <td><div className="rm-org-person-cell"><span className="rm-org-avatar" aria-hidden="true">{person.name.slice(0, 1)}</span>
                  <span><b>{person.name}</b><small>{person.military_number}</small></span></div></td>
                <td><span className="rm-org-branch">{person.branch}</span><small className="rm-org-rank">{person.rank ?? '계급 미등록'}</small></td>
                <td title={person.position ?? undefined}>{person.position ?? '직책 미등록'}</td>
                <td className="rm-org-specialty-cell"><span>{person.specialty ?? '주특기 미등록'}</span>
                  {person.specialty_name && <small>{person.specialty_name}</small>}</td>
                <td>{person.service_year == null ? '—' : `${person.service_year}년차`}</td>
                <td><div className="rm-org-status-chips" aria-label={`${person.name} 상태`}>
                  {labels.slice(0, 2).map(label => {
                    const tone = label === '편성 완료' ? 'complete'
                      : label === '고발 검토 대상' || label === '편성 확인 필요' ? 'warning'
                      : label === '동원미지정' ? 'info'
                      : person.assignment_state === 'excluded' ? 'blocking'
                      : label === '편성 대상' ? 'target' : 'neutral'
                    return <span key={label} className={`rm-org-status-chip is-${tone}`} title={label}>{label}</span>
                  })}
                  {labels.length > 2 && <span className="rm-org-status-chip is-overflow" title={labels.join(' · ')}>+{labels.length - 2}</span>}
                </div></td>
                <td><span className="rm-org-squad-pill">{person.squadName || '미편성'}</span></td>
              </tr>
            })}</tbody>
          </table>}
        </div>
        {!loading && !rosterLoading && <footer className="rm-org-roster-footer">
          <span>총 {filtered.length}명 · {filtered.length ? (actualPage - 1) * pageSize + 1 : 0}–{Math.min(actualPage * pageSize, filtered.length)}명 표시</span>
          <label>페이지 크기<select aria-label="페이지 크기" value={pageSize}
            onChange={event => { setPageSize(Number(event.target.value)); setPage(1) }}>
            {[20, 50, 100].map(size => <option key={size} value={size}>{size}개</option>)}
          </select></label>
          <div className="rm-org-pagination"><button type="button" aria-label="이전 페이지" disabled={actualPage === 1} onClick={() => setPage(value => value - 1)}>‹</button>
            <span>{actualPage} / {pageCount}</span>
            <button type="button" aria-label="다음 페이지" disabled={actualPage === pageCount} onClick={() => setPage(value => value + 1)}>›</button>
          </div>
        </footer>}
      </section>}
      {!loading && !selected && !error && <div className="rm-org-empty-state">
        <strong>선택된 편제가 없습니다.</strong><p>왼쪽 트리에서 편제 단위를 선택하세요.</p>
      </div>}
    </main>

    {showDetail && selected && <aside className="rm-org-detail" aria-label="선택 단위 상세 정보">
      <header><div><span>선택 항목</span><strong>{unitNames[selected.kind]} 상세</strong></div>
        <button type="button" className="rm-org-icon-button" aria-label="상세 패널 접기"
          onClick={() => setShowDetail(false)}>›</button></header>
      <div className="rm-org-detail-body">
        <span className="rm-org-detail-kind">{unitNames[selected.kind]}</span>
        <h2>{selected.name}</h2>
        <p>{breadcrumb.map(node => node.name).join(' · ')}</p>
        <section className="rm-org-breakdown"><h3>편성 인원 구성</h3>
          {Object.entries(scopedRoster.reduce<Record<string, number>>((acc, person) => {
            const position = person.position || '직책 미등록'
            acc[position] = (acc[position] ?? 0) + 1
            return acc
          }, {})).map(([position, count]) => <div key={position}><span>{position}</span><b>{count}명</b></div>)}
          {scopedRoster.length === 0 && <div className="rm-org-detail-empty">분대에 인원이 없습니다.</div>}
        </section>
        <section className="rm-org-edit"><h3>편제 관리</h3>
          {candidateParents.length > 0 && <label>상위 단위 이동
            <select value={selected.parent_id ?? ''} disabled={working}
              onChange={event => moveSelected(Number(event.target.value))}>
              {candidateParents.map(node => <option value={node.id} key={node.id}>{node.name} ({unitNames[node.kind]})</option>)}
            </select>
          </label>}
          <div className="rm-org-alert is-compact" role="note">
            <span aria-hidden="true">i</span>
            <div><strong>삭제 전 확인</strong><p>{selected.person_count > 0
              ? `하위 포함 ${selected.person_count}명이 있어 삭제할 수 없습니다.`
              : '하위 단위나 과거 편성 이력이 있으면 서버에서 삭제를 거부할 수 있습니다.'}</p></div>
          </div>
          {mayAdd.length > 0 && <button type="button" disabled={working} onClick={() => openUnitEditor('add')}>하위 편제 추가</button>}
        </section>
      </div>
    </aside>}
    <dialog ref={unitDialog} className="rm-org-release-dialog rm-org-unit-dialog" aria-labelledby="rm-unit-title"
      onCancel={event => { if (working) event.preventDefault(); else setUnitEditor(null) }}>
      <form onSubmit={event => { event.preventDefault(); void saveUnit() }}>
        <h2 id="rm-unit-title">{unitEditor?.mode === 'add' ? '하위 편제 추가' : '이름 바꾸기'}</h2>
        <p>{unitEditor?.node.name}{unitEditor?.mode === 'add' ? ' 아래에 새 편제를 추가합니다.' : '의 이름을 변경합니다.'}</p>
        {unitEditor?.mode === 'add' && <label>편제 종류<select value={unitKind} disabled={working}
          onChange={event => setUnitKind(event.target.value as OrganizationNode['kind'])}>
          {(['company', 'platoon', 'squad'] as const).map(kind => <option key={kind} value={kind} disabled={!canAdd[unitEditor.node.kind].includes(kind)}>{unitNames[kind]}</option>)}
        </select></label>}
        <label>이름<input autoFocus required maxLength={100} value={unitName} disabled={working} placeholder="편제 이름을 입력하세요"
          onChange={event => setUnitName(event.target.value)} /></label>
        {unitError && <p className="rm-org-error" role="alert">{unitError}</p>}
        <div className="rm-org-release-actions">
          <button type="submit" className="rm-org-save" disabled={working || !unitName.trim()}>{working ? '저장 중…' : unitEditor?.mode === 'add' ? '추가' : '저장'}</button>
          <button type="button" disabled={working} onClick={() => setUnitEditor(null)}>취소</button>
        </div>
      </form>
    </dialog>
    <dialog ref={releaseDialog} className="rm-org-release-dialog" aria-labelledby="rm-release-question"
      onCancel={event => { if (working) event.preventDefault(); else setReleaseTarget(null) }}>
      <p id="rm-release-question">선택된 {releaseTarget?.personIds.length ?? 0}명을 <strong>{releaseTarget?.name}</strong> 편성에서 해제하시겠습니까?</p>
      {releaseError && <p className="rm-org-error" role="alert">{releaseError}</p>}
      <div className="rm-org-release-actions">
        <button type="button" className="rm-org-release" disabled={working}
          onClick={() => { if (releaseTarget) void releaseMembers(releaseTarget.id, releaseTarget.personIds) }}>{working ? '해제 중…' : '확인'}</button>
        <button type="button" autoFocus disabled={working} onClick={() => setReleaseTarget(null)}>취소</button>
      </div>
    </dialog>
  </div>
}
