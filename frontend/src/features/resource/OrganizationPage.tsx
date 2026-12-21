import { useEffect, useMemo, useRef, useState } from 'react'
import { authenticatedFetch } from '../auth/auth'
import { operationalStatusKeys, operationalStatusLabel, operationalStatusLabels, operationalStatusOptions } from './personStatus'
import ResourceRosterPage from './ResourceRosterPage'
import { FILL_LEGEND, fillStateDisplay, indexOrganization, type OrganizationNode } from './organizationTree'
import {
  SQUAD_CATEGORY_OPTIONS, confirmManualAssignments, errorText, fetchFormationOverview,
  fetchSquadCandidates, isAbort, previewFormation, reviewWarningPeople, updateSquadCategory,
  type ConfirmResult, type FormationPlan, type OverviewPerson, type RankingRulesDiff, type SquadCandidates,
} from './formation/formationApi'
import { exclusionChips, planSummary } from './formation/planEdit'
import { rulesLabel } from './formation/rankingRules'
import FormationPlanPanel from './formation/FormationPlanPanel'
import RankingRulesPanel from './formation/RankingRulesPanel'
import ReviewWarningDialog from './ReviewWarningDialog'
import { reviewWarningNames } from './formationReview'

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
type FormationRow = OverviewPerson & {
  squadName: string
  specialty_name?: string | null
  specialty_category?: string | null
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
  active = true,
}: {
  active?: boolean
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
    if (!active) return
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
  }, [active, rolloverKey])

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
    if (!active) return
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
  }, [active, revision, retryCount])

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
    <OrganizationView active={active} squads={squads} refreshKey={`${revision}:${retryCount}`}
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
        {FILL_LEGEND.map(item => <span key={item.tone} className={`is-${item.tone}`}>{item.icon} {item.label}</span>)}
      </div>
    </dialog>
    {detailPersonId !== null && <ResourceRosterPage key={detailPersonId} active={active}
      revision={revision} onDataChanged={onDataChanged} onOpenTrainingEvent={onOpenTrainingEvent}
      detailPersonId={detailPersonId} onCloseDetail={() => setDetailPersonId(null)} />}
  </>
}

function OrganizationView({ squads, refreshKey, onRefresh, onRetry, rosterError, rosterLoading, onOpenPerson, onOpenRollover, rolloverCount, active }: {
  active: boolean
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
  const [overview, setOverview] = useState<FormationPlan | null>(null)
  const [overviewLoading, setOverviewLoading] = useState(true)
  const [overviewError, setOverviewError] = useState('')
  const [candidateState, setCandidateState] = useState<{
    key: string
    data: SquadCandidates | null
    loading: boolean
    error: string
  }>({ key: '', data: null, loading: false, error: '' })
  const [candidateRefresh, setCandidateRefresh] = useState(0)
  const [rulesOpen, setRulesOpen] = useState(false)
  const [rulesVersion, setRulesVersion] = useState<number | null>(null)
  const [rulesNotice, setRulesNotice] = useState<{
    action: 'save' | 'reset'; changed: number; tierChanged: number; pool: number; previewRefreshed: boolean
  } | null>(null)
  const [treeQuery, setTreeQuery] = useState('')
  const [activePool, setActivePool] = useState<'new' | 'vacancies' | 'eligible' | 'excluded' | null>(null)
  const [showTree, setShowTree] = useState(true)
  const [showDetail, setShowDetail] = useState(() => window.innerWidth > 1500)
  const [working, setWorking] = useState(false)
  const [confirmResult, setConfirmResult] = useState<ConfirmResult | null>(null)
  const [plan, setPlan] = useState<FormationPlan | null>(null)
  const [planLoading, setPlanLoading] = useState(false)
  const [planError, setPlanError] = useState('')
  const [assignBusyId, setAssignBusyId] = useState<string | null>(null)
  const [assignError, setAssignError] = useState('')
  const [reviewPrompt, setReviewPrompt] = useState<{
    names: string[]; message: string; personId: string; squadId: number
  } | null>(null)
  const [categoryBusy, setCategoryBusy] = useState(false)
  const [categoryError, setCategoryError] = useState('')
  const [categoryNotice, setCategoryNotice] = useState<{ count: number; mismatched: string[] } | null>(null)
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
    setWorking(true); setError(''); setReleaseError(''); setConfirmResult(null)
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
    if (!active) return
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
  }, [active, refreshKey])

  useEffect(() => {
    if (!active || selectedId === null) return
    const controller = new AbortController()
    fetchFormationOverview(selectedId, controller.signal)
      .then(data => {
        if (!controller.signal.aborted) {
          setOverview(data)
          setOverviewError('')
        }
      }).catch(cause => {
        if (!isAbort(cause) && !controller.signal.aborted) {
          setOverviewError(errorText(cause, '편성 현황을 불러오지 못했습니다.'))
        }
      }).finally(() => { if (!controller.signal.aborted) setOverviewLoading(false) })
    return () => controller.abort()
  }, [active, selectedId, refreshKey])

  const tree = useMemo(() => indexOrganization(nodes), [nodes])
  const { childrenOf } = tree
  const selected = selectedId === null ? null : tree.byId.get(selectedId) ?? null
  const candidateSquadId = selected?.kind === 'squad' ? selected.squad_id : null
  const candidateRequestKey = candidateSquadId !== null && activePool === 'eligible'
    ? `${candidateSquadId}:${refreshKey}:${candidateRefresh}:rules-${rulesVersion}` : null
  useEffect(() => {
    if (!active || !candidateRequestKey || candidateSquadId === null) return
    const controller = new AbortController()
    fetchSquadCandidates(candidateSquadId, controller.signal)
      .then(data => {
        if (!controller.signal.aborted) setCandidateState({
          key: candidateRequestKey, data, loading: false, error: '',
        })
      }).catch(cause => {
        if (!isAbort(cause) && !controller.signal.aborted) {
          setCandidateState({
            key: candidateRequestKey, data: null, loading: false,
            error: errorText(cause, '편성 대상 추천을 불러오지 못했습니다.'),
          })
        }
      })
    return () => controller.abort()
  }, [active, candidateRequestKey, candidateSquadId])
  const currentCandidateState = candidateRequestKey && candidateState.key === candidateRequestKey
    ? candidateState : {
      key: candidateRequestKey ?? '', data: null,
      loading: candidateRequestKey !== null, error: '',
    }

  const scopedNodes = useMemo(() => selected ? [selected, ...tree.descendantsOf(selected.id)] : [], [selected, tree])
  const scopedNodeIds = useMemo(() => new Set(scopedNodes.map(node => node.id)), [scopedNodes])
  const scopedIds = useMemo(() => new Set(scopedNodes.map(node => node.squad_id)
    .filter((id): id is number => id !== null)), [scopedNodes])
  const squadNames = useMemo(() => new Map(squads.map(squad => [squad.id, squad.name])), [squads])
  const rosterDetails = useMemo(() => new Map(squads.flatMap(squad =>
    (squad.roster ?? []).map(person => [person.military_number, person] as const))), [squads])
  const roster = useMemo<FormationRow[]>(() => overview
    ? overview.people.map(person => {
      const detail = rosterDetails.get(person.military_number)
      return {
        ...person,
        specialty_name: detail?.specialty_name ?? null,
        specialty_category: detail?.specialty_category ?? null,
        squadName: person.squad_id === null ? '' : squadNames.get(person.squad_id) ?? person.squad_name ?? '',
      }
    })
    : squads.filter(squad => scopedIds.has(squad.id)).flatMap(squad =>
      (squad.roster ?? []).map(person => ({
        military_number: person.military_number, name: person.name,
        rank: person.rank, branch: person.branch,
        personnel_category: person.category,
        service_year: person.service_year ?? null, position: person.position,
        specialty: person.specialty,
        specialty_name: person.specialty_name, specialty_category: person.specialty_category,
        category: null, category_label: null,
        squad_id: squad.id, squad_name: squad.name, squadName: squad.name,
        operational_statuses: person.operational_statuses,
        assignment_state: 'assigned' as const, exclusion_reason: null,
      }))), [overview, rosterDetails, scopedIds, squadNames, squads])
  const newAssignmentIds = useMemo(() => new Set(
    (confirmResult?.assigned ?? overview?.assignments ?? []).map(person => person.military_number),
  ), [confirmResult, overview])
  const poolRows = useMemo(() => activePool === 'eligible' ? roster.filter(person => person.assignment_state === 'eligible')
    : activePool === 'excluded' ? roster.filter(person => person.assignment_state === 'excluded')
    : activePool === 'new' ? roster.filter(person => newAssignmentIds.has(person.military_number))
    : activePool === 'vacancies' ? []
    : roster.filter(person => person.assignment_state === 'assigned' && person.squad_id !== null
      && scopedIds.has(person.squad_id)), [activePool, roster, newAssignmentIds, scopedIds])
  const filtered = useMemo(() => {
    const q = applied.query.trim().toLowerCase()
    return poolRows.filter(person => (!q || person.name.toLowerCase().includes(q) || person.military_number.toLowerCase().includes(q))
      && (!applied.category || person.personnel_category === applied.category)
      && (!applied.branch || person.branch === applied.branch)
      && (!applied.position || person.position === applied.position)
      && (!applied.squadId || String(person.squad_id ?? '') === applied.squadId)
      && (!applied.specialtyCategory || person.specialty_category === applied.specialtyCategory)
      && (!applied.status || operationalStatusKeys(person.operational_statuses).includes(applied.status)))
  }, [poolRows, applied])
  const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize))
  const actualPage = Math.min(page, pageCount)
  const sorted = useMemo(() => [...filtered].sort((a, b) => {
    const left = sort.key === 'status' ? operationalStatusLabels(a.operational_statuses).join(', ') : a[sort.key]
    const right = sort.key === 'status' ? operationalStatusLabels(b.operational_statuses).join(', ') : b[sort.key]
    if (left == null && right != null) return 1
    if (left != null && right == null) return -1
    const comparison = rosterCollator.compare(String(left ?? ''), String(right ?? ''))
    return (sort.direction === 'ascending' ? comparison : -comparison)
      || rosterCollator.compare(a.military_number, b.military_number)
  }), [filtered, sort])
  const pageRows = sorted.slice((actualPage - 1) * pageSize, actualPage * pageSize)
  const selectedMembers = poolRows.filter(person => checkedMembers.has(person.military_number))
  const allMembersChecked = filtered.length > 0 && filtered.every(person => checkedMembers.has(person.military_number))
  const positions = useMemo(() => [...new Set(roster.map(person => person.position)
    .filter((value): value is string => !!value))].sort(), [roster])
  const branches = useMemo(() => [...new Set(roster.map(person => person.branch).filter(Boolean))].sort(rosterCollator.compare), [roster])
  const canReleaseSelected = selectedMembers.length > 0 && selectedMembers.every(person =>
    person.assignment_state === 'assigned' && person.squad_id !== null && scopedIds.has(person.squad_id))
  const breadcrumb = useMemo(() => selected ? tree.pathTo(selected.id) : [], [selected, tree])
  const mayAdd = selected ? canAdd[selected.kind] : []
  const canAutoFill = scopedNodes.some(node =>
    node.kind === 'squad' && node.planned_strength !== null)
  const candidateParents = useMemo(() => selected ? nodes.filter(node =>
    !scopedNodeIds.has(node.id) && canAdd[node.kind].includes(selected.kind)) : [], [selected, nodes, scopedNodeIds])
  const selectedPathIds = useMemo(() => new Set(breadcrumb.filter(node => childrenOf(node.id).length)
    .map(node => node.id)), [breadcrumb, childrenOf])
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
  const { treeVisibleIds, treeSearchExpandedIds } = useMemo(() => {
    const treeVisibleIds = new Set<number>()
    const treeSearchExpandedIds = new Set<number>()
    const query = treeQuery.trim().toLocaleLowerCase()
    const matches = query ? nodes.filter(node => node.name.toLocaleLowerCase().includes(query)) : []
    for (const match of matches) {
      treeVisibleIds.add(match.id)
      for (const parent of tree.pathTo(match.id).slice(0, -1)) {
        treeVisibleIds.add(parent.id)
        treeSearchExpandedIds.add(parent.id)
      }
    }
    return { treeVisibleIds, treeSearchExpandedIds }
  }, [nodes, tree, treeQuery])
  const selectNode = (node: OrganizationNode) => {
    setSelectedId(node.id)
    setCandidateRefresh(value => value + 1)
    setOverview(null)
    setOverviewLoading(true)
    setOverviewError('')
    setPage(1)
    setActivePool(node.kind === 'squad' ? 'eligible' : null)
    setConfirmResult(null)
    setPlan(null)
    setPlanError('')
    setAssignError('')
    setReviewPrompt(null)
    setCategoryNotice(null)
    setCategoryError('')
    setCheckedMembers(new Set())
    setExpanded(new Set(tree.pathTo(node.id).filter(item => childrenOf(item.id).length).map(item => item.id)))
  }

  const mutate = async (path: string, init: RequestInit, failure: string) => {
    setWorking(true); setError(''); setConfirmResult(null)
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
  const runPreview = async () => {
    if (!selected || planLoading || !canAutoFill) return
    setPlanLoading(true); setPlanError(''); setConfirmResult(null)
    try {
      const data = await previewFormation(selected.id)
      setPlan(data)
    } catch (cause) {
      if (!isAbort(cause)) setPlanError(errorText(cause, '자동편성 미리보기를 불러오지 못했습니다.'))
    } finally { setPlanLoading(false) }
  }
  // Saved rules change every 순위 list: reload the overview and candidates (new rule-version key)
  // and rebuild an open preview, because confirm rejects a preview made with older rules.
  const rulesSaved = (result: RankingRulesDiff, action: 'save' | 'reset') => {
    setRulesOpen(false)
    setRulesVersion(result.rules.version)
    const previewRefreshed = plan !== null
    setRulesNotice({ action, changed: result.changed_count, tierChanged: result.tier_changed_count,
      pool: result.pool_count, previewRefreshed })
    refresh()
    if (previewRefreshed) void runPreview()
  }
  const assignCandidate = async (personId: string, acknowledged: boolean) => {
    if (candidateSquadId === null || assignBusyId) return
    setAssignBusyId(personId); setAssignError('')
    try {
      await confirmManualAssignments([{ person_id: personId, squad_id: candidateSquadId }], acknowledged)
      setReviewPrompt(null)
      refresh()
    } catch (cause) {
      const flagged = reviewWarningPeople(cause)
      if (flagged && !acknowledged) {
        const names = new Map(roster.map(person => [person.military_number, person.name]))
        setReviewPrompt({
          names: reviewWarningNames(flagged.length ? flagged : [personId], names),
          message: errorText(cause, ''), personId, squadId: candidateSquadId,
        })
      } else {
        setReviewPrompt(null)
        setAssignError(errorText(cause, '편성하지 못했습니다.'))
      }
    } finally { setAssignBusyId(null) }
  }
  const changeCategory = async (category: string | null) => {
    if (!selected || categoryBusy) return
    setCategoryBusy(true); setCategoryError('')
    try {
      const changed = await updateSquadCategory(selected.id, category)
      setCategoryNotice(changed.mismatched_count > 0
        ? { count: changed.mismatched_count, mismatched: changed.mismatched } : null)
      refresh()
    } catch (cause) {
      setCategoryError(errorText(cause, '분대 구분을 저장하지 못했습니다.'))
    } finally { setCategoryBusy(false) }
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

  const treeRows = (parentId: number | null, level: number): React.ReactNode =>
    childrenOf(parentId).filter(node => !treeQuery.trim() || treeVisibleIds.has(node.id)).map(node => {
      const hasChildren = childrenOf(node.id).length > 0
      const open = treeQuery.trim() ? treeSearchExpandedIds.has(node.id)
        : expanded.has(node.id) || selectedPathIds.has(node.id)
      const display = fillStateDisplay(node)
      const fill = node.planned_strength ? Math.min(100, node.person_count / node.planned_strength * 100) : null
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
            <span className="rm-org-tree-name">{node.name}<small>{unitNames[node.kind]}</small></span>
          </button>
          <span className={`rm-org-tree-count is-${display.tone}`} aria-label={`${display.label}, ${display.count}명`}>
            <span className="rm-org-tree-state">{display.icon} {display.label}</span>
            <span>{display.count}</span>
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
  const vacancyCount = confirmResult?.vacancies ?? selected?.shortfall ?? overview?.counts.vacancies_before ?? 0
  const newAssignmentCount = confirmResult?.new_assignments ?? overview?.assignments.length ?? 0
  const summaryChip = confirmResult
    ? planSummary('confirmed', confirmResult.new_assignments, confirmResult.vacancies)
    : overview ? planSummary('expected', overview.counts.expected_assignments, overview.counts.vacancies) : null
  const reasonChips = exclusionChips(confirmResult?.excluded_by_reason ?? overview?.excluded_by_reason)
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
      <div className="rm-org-tree-legend" aria-label="분대 편성 상태 범례">
        {FILL_LEGEND.map(item => <span key={item.tone} className={`is-${item.tone}`}>{item.icon} {item.label}</span>)}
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
          {selected && <button type="button" className="rm-org-secondary-action" disabled={working}
            onClick={() => setRulesOpen(true)}>순위 기준</button>}
          <button type="button" className="rm-org-primary-action" disabled={working || planLoading || !canAutoFill}
            onClick={() => void runPreview()}>{planLoading ? '미리보기 작성 중…' : '자동편성 미리보기'}</button>
        </div>
      </header>
      {rulesNotice && <div className="rm-org-result-banner" role="status">
        <strong>순위 기준 {rulesNotice.action === 'reset' ? '기본값으로 되돌림' : '저장'}</strong>
        <span><b>{rulesNotice.changed}명의 순위가 바뀜</b> (구간 변경 {rulesNotice.tierChanged}명 · 편성 대상 {rulesNotice.pool}명)
          {rulesNotice.previewRefreshed && ' · 미리보기를 새 기준으로 다시 만들었습니다.'}</span>
        <button type="button" aria-label="알림 닫기" onClick={() => setRulesNotice(null)}>✕</button>
      </div>}

      <div className="rm-org-result-chips" aria-label="편성 결과 요약">
        <button type="button" className={activePool === 'new' ? 'is-active' : ''} onClick={() => { setActivePool('new'); setPage(1); setCheckedMembers(new Set()) }}
          title={confirmResult ? '최근 확정된 자동편성의 신규 배정 인원' : '현재 서버 계획 기준 신규 편성 후보'}>
          신규 편성 <b>{newAssignmentCount}</b>
        </button>
        <button type="button" className={activePool === 'vacancies' ? 'is-active' : ''} onClick={() => { setActivePool('vacancies'); setPage(1); setCheckedMembers(new Set()) }}>
          빈자리 <b>{vacancyCount}</b>개
        </button>
        <button type="button" className={activePool === 'eligible' ? 'is-active' : ''} onClick={() => { setActivePool('eligible'); setPage(1); setCheckedMembers(new Set()) }}>
          편성 대상 <b>{overview?.counts.eligible_candidates ?? '—'}</b>
        </button>
        <button type="button" className={activePool === 'excluded' ? 'is-active' : ''} onClick={() => { setActivePool('excluded'); setPage(1); setCheckedMembers(new Set()) }}>
          편성 제외 <b>{overview?.counts.excluded_candidates ?? '—'}</b>
        </button>
      </div>
      {(summaryChip || reasonChips.length > 0) && <div className="rm-org-plan-chips" aria-label="편성 계획 요약">
        {summaryChip && <span className="rm-org-plan-chip is-primary">{summaryChip}</span>}
        {reasonChips.map(chip => <span key={chip.reason} className="rm-org-plan-chip is-muted"
          title={`편성 제외 사유: ${chip.reason}`}>{chip.reason} {chip.count}명</span>)}
      </div>}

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

      {planError && <div className="rm-org-error" role="alert">
        <div><strong>자동편성 미리보기를 불러오지 못했습니다.</strong><p>{planError}</p></div>
        <button type="button" disabled={planLoading} onClick={() => void runPreview()}>다시 시도</button>
      </div>}
      {planLoading && !plan && <div className="rm-org-table-skeleton" aria-label="자동편성 미리보기 로딩 중" role="status"><i /><i /><i /></div>}
      {plan && selected && <FormationPlanPanel key={plan.snapshot_id} nodeId={selected.id} plan={plan}
        working={planLoading}
        onRefreshPreview={() => void runPreview()}
        onClose={() => setPlan(null)}
        onConfirmed={confirmed => { setPlan(null); setConfirmResult(confirmed); refresh() }} />}
      {confirmResult && <div className="rm-org-result-banner" role="status">
        <strong>자동편성 확정</strong><span>{planSummary('confirmed', confirmResult.new_assignments, confirmResult.vacancies)}
          {confirmResult.review_warnings.length > 0 && ` · 고발 검토 대상 ${confirmResult.review_warnings.length}명 포함`}</span>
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

      {selected && activePool === 'vacancies' && <section className="rm-org-gap-panel" aria-label="빈자리 현황">
        <header><div><span>분대별 자리 현황</span><h2>빈자리 현황</h2></div><p>서버가 계산한 분대별 정원·현재 인원·자동편성 제안 인원입니다.</p></header>
        {overviewLoading && <div className="rm-org-table-skeleton" aria-label="빈자리 현황 로딩 중"><i /><i /><i /></div>}
        {!overviewLoading && overview?.squads.length ? <div className="rm-org-gap-scroll"><table>
          <thead><tr><th>분대</th><th>분대 구분</th><th>정원</th><th>현재</th><th>제안</th><th>남은 자리</th></tr></thead>
          <tbody>{overview.squads.map(squad => <tr key={squad.squad_id}>
            <td>{squad.path}</td><td>{squad.category_label ?? '미지정'}</td>
            <td>{squad.capacity}</td><td>{squad.current_count}</td><td>{squad.proposed_count}</td>
            <td>{squad.remaining_seats}</td>
          </tr>)}</tbody>
        </table></div> : !overviewLoading && <div className="rm-org-empty-state">
          <strong>표시할 분대가 없습니다.</strong><p>편제와 정원을 확인하거나 다른 단위를 선택하세요.</p>
        </div>}
      </section>}

      {selected && activePool === 'eligible' && selected.kind === 'squad' && <section className="rm-org-candidates" aria-label="분대 편성 대상 추천">
        <header><div><h2>{selected.name} 편성 대상</h2>
          <span>현재 {currentCandidateState.data?.current_count ?? selected.person_count}/{currentCandidateState.data?.capacity ?? selected.planned_strength ?? '—'}명
            {currentCandidateState.data ? ` · 남은 자리 ${currentCandidateState.data.remaining_seats}` : ''}</span></div>
          <small>공유 편성 규칙 · 순위 기준 {currentCandidateState.data ? rulesLabel(currentCandidateState.data.ranking_rules) : '—'} · 그룹별 최대 3명</small>
        </header>
        {assignError && <p className="rm-org-error" role="alert">{assignError}</p>}
        {currentCandidateState.loading && <div className="rm-org-table-skeleton" aria-label="편성 대상 추천 로딩 중" role="status"><i /><i /><i /></div>}
        {!currentCandidateState.loading && currentCandidateState.error && <div className="rm-org-empty-state is-error" role="alert">
          <strong>편성 대상 추천을 불러오지 못했습니다.</strong><p>{currentCandidateState.error}</p>
          <button type="button" onClick={() => setCandidateRefresh(value => value + 1)}>다시 시도</button>
        </div>}
        {!currentCandidateState.loading && !currentCandidateState.error && currentCandidateState.data?.groups.length
          ? <div className="rm-org-candidate-groups">
            {currentCandidateState.data.reason && <p className="rm-org-candidate-note" role="note">{currentCandidateState.data.reason}</p>}
            {currentCandidateState.data.groups.map(group => <section key={`${group.category}-${group.branch_group}-${group.personnel_category}`}>
              <h3>{group.category_label ?? '분대 구분 미지정'} · {group.branch_group} · {group.personnel_category}</h3>
              {group.priorities.every(priority => priority.candidates.length === 0)
                && <p className="rm-org-candidate-note">이 그룹에 추천 후보가 없습니다.</p>}
              {group.priorities.map(priority => priority.candidates.length > 0 && <div key={priority.priority}>
                <ol>{priority.candidates.map(candidate => <li key={candidate.military_number}>
                  <span className="rm-org-candidate-rank">{candidate.priority_label}</span>
                  <span><strong>{candidate.name}</strong>
                    <small>{candidate.military_number} · {candidate.specialty ?? '주특기 미등록'} · {candidate.rank ?? '계급 미등록'} · {candidate.branch}
                      {candidate.category_label ? ` · ${candidate.category_label}` : ''}
                      {candidate.remaining_hours != null ? ` · 잔여 ${candidate.remaining_hours}시간` : ''}</small>
                    <small className="rm-org-candidate-reason">{candidate.reason}</small></span>
                  <button type="button" className="rm-org-candidate-assign" disabled={assignBusyId !== null || working}
                    onClick={() => void assignCandidate(candidate.military_number, false)}>
                    {assignBusyId === candidate.military_number ? '편성 중…' : '편성'}</button>
                </li>)}</ol>
              </div>)}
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
                    const review = label === '고발 검토 대상' || label === '편성 확인 필요'
                    const tone = label === '편성 완료' ? 'complete'
                      : review ? 'warning'
                      : label === '동원미지정' ? 'info'
                      : person.assignment_state === 'excluded' ? 'blocking'
                      : label === '편성 대상' ? 'target' : 'neutral'
                    return <span key={label} className={`rm-org-status-chip is-${tone}`} title={label}>
                      {review && <span aria-hidden="true">⚠ </span>}{label}</span>
                  })}
                  {labels.length > 2 && <span className="rm-org-status-chip is-overflow" title={labels.join(' · ')}>+{labels.length - 2}</span>}
                </div></td>
                <td>{person.assignment_state === 'excluded'
                  ? <span className="rm-org-squad-pill is-excluded" title={person.exclusion_reason ?? undefined}>
                    {person.exclusion_reason ?? '제외 사유 확인 필요'}</span>
                  : <span className="rm-org-squad-pill">{person.squadName || '편성 대상'}</span>}</td>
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
          {selected.kind === 'squad' && <>
            <label>분대 구분
              <select value={selected.category ?? ''} disabled={working || categoryBusy}
                onChange={event => void changeCategory(event.target.value || null)}>
                <option value="">미지정</option>
                {SQUAD_CATEGORY_OPTIONS.map(option =>
                  <option key={option.value} value={option.value}>{option.label}</option>)}
              </select>
            </label>
            {categoryBusy && <p role="status">분대 구분 저장 중…</p>}
            {categoryError && <p className="rm-org-error" role="alert">{categoryError}</p>}
            {categoryNotice && categoryNotice.count > 0 && <div className="rm-org-alert is-compact" role="alert">
              <span aria-hidden="true">⚠</span>
              <div><strong>분대 구분과 불일치 {categoryNotice.count}명</strong>
                <p>{categoryNotice.mismatched.map(id => {
                  const name = roster.find(person => person.military_number === id)?.name
                  return name ? `${name} (${id})` : id
                }).join(', ')} — 해제되지 않고 편성 확인 필요로 표시됩니다.</p></div>
            </div>}
          </>}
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
    {reviewPrompt && <ReviewWarningDialog names={reviewPrompt.names} message={reviewPrompt.message}
      busy={assignBusyId !== null}
      onConfirm={() => void assignCandidate(reviewPrompt.personId, true)}
      onCancel={() => setReviewPrompt(null)} />}
    {rulesOpen && selected && <RankingRulesPanel nodeId={selected.id}
      onSaved={rulesSaved} onClose={() => setRulesOpen(false)} />}
  </div>
}
