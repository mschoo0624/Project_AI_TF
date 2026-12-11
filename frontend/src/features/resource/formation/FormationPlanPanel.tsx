import { useEffect, useMemo, useRef, useState, type DragEvent } from 'react'
import {
  ApiError, confirmFormation, errorText, isAbort, saveCadrePriority, validateFormation,
  type ConfirmResult, type FormationPlan, type PlanPerson, type SquadPool,
} from './formationApi'
import {
  blockedSummary, changedSeats, exclusionChips, filterPool, initialPlacements, moveCriterion, movePerson,
  planSummary, planVacancies, releasedMembers, requestPlacements, seatedSquadIds, specialtyOptions,
  squadOccupancy, substitute, type Placement,
} from './planEdit'

/** Display line for one seated person; every value comes from the backend row. */
function personMeta(person: PlanPerson): string {
  const parts = [
    person.specialty ?? '주특기 미등록',
    person.rank ?? '계급 미등록',
    person.branch,
    person.category_label ?? '구분 미지정',
  ]
  if (person.remaining_hours != null) parts.push(`잔여 ${person.remaining_hours}시간`)
  return parts.join(' · ')
}

type Selection = { kind: 'member' | 'candidate'; id: string }

const allowDrop = (event: DragEvent) => { event.preventDefault() }

/**
 * Dry-run plan editor shown one squad at a time. Each step shows the squad (saved members and
 * proposed seats) next to the people the backend says may legally join it (`focus_squad`),
 * even when the squad is full: a candidate replaces a member by drag-and-drop or by clicking
 * the member and then the candidate (either order). Every swap is validated by the backend
 * before it is kept; nothing is saved until the plan is confirmed.
 */
export default function FormationPlanPanel({ nodeId, plan, working, onRefreshPreview, onConfirmed, onClose }: {
  nodeId: number
  plan: FormationPlan
  working: boolean
  onRefreshPreview: (cadrePriority: string[]) => void
  onConfirmed: (result: ConfirmResult) => void
  onClose: () => void
}) {
  const [initial] = useState<Placement[]>(() => initialPlacements(plan.squads, plan.available))
  const [placements, setPlacements] = useState<Placement[]>(initial)
  const [history, setHistory] = useState<Placement[][]>([])
  const [cadreOrder, setCadreOrder] = useState<string[]>(plan.cadre_priority)
  const [step, setStep] = useState(0)
  const [poolResult, setPoolResult] = useState<{ key: string; pool: SquadPool | null; error: string } | null>(null)
  const [poolRetry, setPoolRetry] = useState(0)
  const [selection, setSelection] = useState<Selection | null>(null)
  const [dragging, setDragging] = useState<Selection | null>(null)
  const [query, setQuery] = useState('')
  const [specialty, setSpecialty] = useState('')
  const [extraPeople, setExtraPeople] = useState<Map<string, PlanPerson>>(() => new Map())
  const [swapBusy, setSwapBusy] = useState(false)
  const [dropError, setDropError] = useState('')
  const [notice, setNotice] = useState('')
  const [staleMessage, setStaleMessage] = useState('')
  const [confirmBusy, setConfirmBusy] = useState(false)
  const [saveBusy, setSaveBusy] = useState(false)
  const [saveNotice, setSaveNotice] = useState('')
  const [cadreError, setCadreError] = useState('')
  const editSeq = useRef(0)

  const summaryIndex = plan.squads.length
  const onSummary = step >= summaryIndex
  const activeSquad = onSummary ? null : plan.squads[step]
  const activeSquadId = activeSquad?.squad_id ?? null
  const newSeats = useMemo(() => requestPlacements(placements), [placements])
  const releases = useMemo(() => releasedMembers(placements), [placements])

  // One key per (squad, edited plan, retry); the fetched pool is only shown while its key still
  // matches, so the loading state is derived instead of set in the effect.
  const poolKey = useMemo(() => activeSquadId === null ? null
    : JSON.stringify([nodeId, activeSquadId, newSeats, releases, plan.cadre_priority, poolRetry]),
  [nodeId, activeSquadId, newSeats, releases, plan.cadre_priority, poolRetry])
  useEffect(() => {
    if (poolKey === null || activeSquadId === null) return
    const controller = new AbortController()
    validateFormation(nodeId, newSeats, null, activeSquadId, controller.signal,
      { releases, cadrePriority: plan.cadre_priority })
      .then(result => {
        if (controller.signal.aborted) return
        setPoolResult({ key: poolKey, pool: result.squad_pool ?? null, error: '' })
      })
      .catch(cause => {
        if (controller.signal.aborted || isAbort(cause)) return
        setPoolResult({ key: poolKey, pool: null, error: errorText(cause, '배치 가능한 인원을 불러오지 못했습니다.') })
      })
    return () => controller.abort()
  }, [nodeId, poolKey, activeSquadId, newSeats, releases, plan.cadre_priority])
  const poolFresh = poolKey !== null && poolResult !== null && poolResult.key === poolKey
  const pool = poolFresh ? poolResult.pool : null
  const poolError = poolFresh ? poolResult.error : ''
  const poolLoading = poolKey !== null && !poolFresh

  const people = useMemo(() => {
    const map = new Map<string, PlanPerson>(extraPeople)
    for (const squad of plan.squads) {
      for (const person of squad.members) map.set(person.military_number, person)
      for (const person of squad.proposed) map.set(person.military_number, person)
    }
    for (const group of plan.available) for (const person of group.people) {
      if (!map.has(person.military_number)) map.set(person.military_number, person)
    }
    return map
  }, [plan, extraPeople])
  const origins = useMemo(() => new Map(placements.map(item => [item.military_number, item.origin])), [placements])
  const seatedBySquad = useMemo(() => {
    const map = new Map<number, PlanPerson[]>()
    for (const item of placements) {
      if (item.squad_id === null) continue
      const person = people.get(item.military_number)
      if (!person) continue
      const list = map.get(item.squad_id)
      if (list) list.push(person)
      else map.set(item.squad_id, [person])
    }
    return map
  }, [placements, people])
  const squadsWithPeople = useMemo(() => seatedSquadIds(newSeats), [newSeats])
  const changes = useMemo(() => changedSeats(initial, placements), [initial, placements])
  const vacancies = useMemo(() => planVacancies(plan.squads, placements), [plan.squads, placements])
  const reasonChips = useMemo(() => exclusionChips(plan.excluded_by_reason), [plan.excluded_by_reason])
  const candidates = useMemo(() => new Map((pool?.assignable ?? []).map(person => [person.military_number, person])), [pool])
  const specialties = useMemo(() => specialtyOptions(pool?.assignable ?? []), [pool])
  const poolGroups = useMemo(() => {
    const groups: { label: string; people: PlanPerson[] }[] = []
    for (const person of filterPool(pool?.assignable ?? [], query, specialty)) {
      const label = person.priority_label ?? `${person.priority ?? 3}순위`
      const group = groups.find(item => item.label === label)
      if (group) group.people.push(person)
      else groups.push({ label, people: [person] })
    }
    return groups.sort((left, right) => left.label.localeCompare(right.label, 'ko'))
  }, [pool, query, specialty])
  const shownCount = poolGroups.reduce((total, group) => total + group.people.length, 0)
  const blockedLine = useMemo(() => blockedSummary(pool?.blocked_by_reason), [pool])
  const orderChanged = cadreOrder.join('|') !== plan.cadre_priority.join('|')
  const sourceLabel = plan.cadre_priority_source === 'saved' ? '저장된 기본값'
    : plan.cadre_priority_source === 'request' ? '이번 실행 지정' : '기본 순서'

  const seatedHere = (activeSquad && seatedBySquad.get(activeSquad.squad_id)) || []
  const occupiedHere = activeSquad ? squadOccupancy(activeSquad, placements) : 0
  const remainingHere = activeSquad ? Math.max(0, activeSquad.capacity - occupiedHere) : 0

  // Valid targets come only from the backend pool rows (`substitutes_for`, `vacancy_ok`).
  const focus = dragging ?? selection
  const focusCandidate = focus?.kind === 'candidate' ? candidates.get(focus.id) ?? null : null
  const memberTargets = new Set(focusCandidate?.substitutes_for ?? [])
  const squadIsTarget = focusCandidate?.vacancy_ok === true && remainingHere > 0
  const candidateIsTarget = (person: PlanPerson) =>
    focus?.kind === 'member' && (person.substitutes_for ?? []).includes(focus.id)

  const nameOf = (personId: string) => people.get(personId)?.name ?? candidates.get(personId)?.name ?? personId

  const applyEdit = (next: Placement[], personId: string, success: string) => {
    const previous = placements
    const seq = ++editSeq.current
    setSwapBusy(true)
    setDropError('')
    setNotice('')
    setStaleMessage('')
    const row = candidates.get(personId)
    validateFormation(nodeId, requestPlacements(next), null, null, undefined,
      { releases: releasedMembers(next), cadrePriority: plan.cadre_priority }).then(result => {
      if (seq !== editSeq.current) return
      if (!result.valid) {
        const failure = result.errors.find(error => error.military_number === personId) ?? result.errors[0]
        setDropError(failure ? `${failure.name ?? nameOf(failure.military_number)}: ${failure.reason}`
          : '편성안이 유효하지 않아 변경하지 않았습니다.')
        return
      }
      if (row) setExtraPeople(current => new Map(current).set(personId, row))
      setHistory(stack => [...stack, previous])
      setPlacements(next)
      setNotice(success)
    }).catch(cause => {
      if (seq !== editSeq.current || isAbort(cause)) return
      setDropError(errorText(cause, '편성안을 검증하지 못해 변경하지 않았습니다.'))
    }).finally(() => { if (seq === editSeq.current) setSwapBusy(false) })
  }
  const trySwap = (candidateId: string, memberId: string) => {
    setSelection(null)
    const next = substitute(placements, candidateId, memberId)
    if (next.length === placements.length && next.every((item, index) => item === placements[index])) return
    applyEdit(next, candidateId, `${nameOf(candidateId)} ↔ ${nameOf(memberId)} 교체했습니다. 교체된 인원은 배치 가능 목록으로 돌아갑니다.`)
  }
  const trySeat = (candidateId: string) => {
    setSelection(null)
    if (activeSquadId === null) return
    const base = placements.some(item => item.military_number === candidateId)
      ? placements : [...placements, { military_number: candidateId, squad_id: null }]
    applyEdit(movePerson(base, candidateId, activeSquadId), candidateId, `${nameOf(candidateId)}을(를) 빈자리에 배치했습니다.`)
  }
  const pickMember = (memberId: string) => {
    if (swapBusy) return
    if (selection?.kind === 'candidate') trySwap(selection.id, memberId)
    else setSelection(current => current?.kind === 'member' && current.id === memberId ? null : { kind: 'member', id: memberId })
  }
  const pickCandidate = (candidateId: string) => {
    if (swapBusy) return
    if (selection?.kind === 'member') trySwap(candidateId, selection.id)
    else setSelection(current => current?.kind === 'candidate' && current.id === candidateId ? null : { kind: 'candidate', id: candidateId })
  }
  const dropOnMember = (memberId: string) => {
    const source = dragging
    setDragging(null)
    if (source?.kind === 'candidate') trySwap(source.id, memberId)
  }
  const dropOnCandidate = (candidateId: string) => {
    const source = dragging
    setDragging(null)
    if (source?.kind === 'member') trySwap(candidateId, source.id)
  }
  const dropOnSquad = () => {
    const source = dragging
    setDragging(null)
    if (source?.kind === 'candidate') trySeat(source.id)
  }
  const undoLast = () => {
    if (history.length === 0 || swapBusy) return
    ++editSeq.current
    setPlacements(history[history.length - 1])
    setHistory(stack => stack.slice(0, -1))
    setSelection(null)
    setDropError('')
    setNotice('마지막 변경을 되돌렸습니다.')
  }
  const undoAll = () => {
    if (history.length === 0 || swapBusy) return
    ++editSeq.current
    setPlacements(initial)
    setHistory([])
    setSelection(null)
    setDropError('')
    setNotice('미리보기 변경을 모두 되돌렸습니다.')
  }
  const goTo = (index: number) => {
    setSelection(null)
    setStep(index)
  }
  const confirm = async () => {
    if (confirmBusy || swapBusy || newSeats.length + releases.length === 0) return
    setConfirmBusy(true)
    setDropError('')
    setStaleMessage('')
    try {
      const result = await confirmFormation(nodeId, plan.snapshot_id, newSeats, plan.cadre_priority, releases)
      onConfirmed(result)
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        setStaleMessage(errorText(cause, '미리보기 후 자료가 변경되었습니다. 다시 미리보기해 주세요.'))
      } else setDropError(errorText(cause, '자동편성을 확정하지 못했습니다.'))
    } finally { setConfirmBusy(false) }
  }
  const saveDefault = async () => {
    if (saveBusy) return
    setSaveBusy(true)
    setSaveNotice('')
    setCadreError('')
    try {
      const result = await saveCadrePriority(nodeId, cadreOrder)
      setSaveNotice(`기본값으로 저장했습니다: ${result.cadre_priority.join(' → ')}`)
    } catch (cause) {
      setCadreError(errorText(cause, '부사관·장교 순위 기준을 저장하지 못했습니다.'))
    } finally { setSaveBusy(false) }
  }

  const confirmLabel = confirmBusy ? '확정 중…'
    : `자동편성 확정 (${newSeats.length}명${releases.length ? ` · 교체 해제 ${releases.length}명` : ''})`
  const confirmDisabled = confirmBusy || working || swapBusy || newSeats.length + releases.length === 0
  const withoutDriver = plan.squads_without_driver ?? []

  return <section className="rm-org-plan" aria-label="자동편성 미리보기" aria-busy={working || confirmBusy || swapBusy}
    onKeyDown={event => { if (event.key === 'Escape') setSelection(null) }}>
    <header className="rm-org-plan-header">
      <div>
        <h2>자동편성 미리보기</h2>
        <p>확정 전에는 아무것도 저장되지 않습니다. 분대원과 배치 가능한 인원을 교체하며 한 분대씩 편성하세요.</p>
      </div>
      <div className="rm-org-plan-actions">
        <button type="button" className="rm-org-primary-action" disabled={confirmDisabled}
          onClick={() => void confirm()}>{confirmLabel}</button>
        <button type="button" disabled={confirmBusy || working}
          onClick={() => onRefreshPreview(cadreOrder)}>{working ? '미리보기 작성 중…' : '새 미리보기'}</button>
        <button type="button" disabled={confirmBusy} onClick={onClose}>닫기</button>
      </div>
    </header>
    <div className="rm-org-plan-edit-bar" role="group" aria-label="미리보기 변경">
      <span className="rm-org-plan-chip is-primary" aria-live="polite">변경 {changes}건</span>
      <button type="button" disabled={history.length === 0 || swapBusy || confirmBusy} onClick={undoLast}>되돌리기</button>
      <button type="button" disabled={history.length === 0 || swapBusy || confirmBusy} onClick={undoAll}>모두 되돌리기</button>
      {swapBusy && <span role="status">교체 검증 중…</span>}
      {!swapBusy && notice && <span role="status">{notice}</span>}
    </div>
    {staleMessage && <div className="rm-org-error" role="alert">
      <div><strong>미리보기가 더 이상 유효하지 않습니다.</strong><p>{staleMessage}</p></div>
      <button type="button" disabled={working} onClick={() => onRefreshPreview(cadreOrder)}>새 미리보기</button>
    </div>}
    {dropError && <p className="rm-org-error" role="alert">{dropError}</p>}
    {plan.squads.length === 0 && <div className="rm-org-empty-state">
      <strong>미리보기 범위에 분대가 없습니다.</strong><p>분대를 추가하거나 다른 편제 단위를 선택하세요.</p>
    </div>}
    {plan.squads.length > 0 && <>
      <nav className="rm-org-plan-progress" aria-label="편성 단계">
        <button type="button" className="rm-org-plan-progress-nav" disabled={step === 0}
          onClick={() => goTo(Math.max(0, step - 1))}>← 이전</button>
        <div className="rm-org-plan-progress-title">
          {activeSquad ? <>
            <strong>분대 {step + 1} / {plan.squads.length}</strong>
            <span>{activeSquad.name} · {activeSquad.category_label ?? '분대 구분 미지정'}</span>
          </> : <>
            <strong>확정 요약</strong>
            <span>편성안을 확인한 뒤 확정하세요.</span>
          </>}
        </div>
        <button type="button" className="rm-org-plan-progress-nav" disabled={onSummary}
          onClick={() => goTo(Math.min(summaryIndex, step + 1))}>
          {step === summaryIndex - 1 ? '요약 →' : '다음 →'}</button>
      </nav>
      <ol className="rm-org-plan-dots">
        {plan.squads.map((squad, index) => <li key={squad.squad_id}>
          <button type="button"
            className={`rm-org-plan-dot${index === step ? ' is-current' : ''}${squadsWithPeople.has(squad.squad_id) ? ' has-people' : ''}`}
            aria-label={`${squad.name}${squadsWithPeople.has(squad.squad_id) ? ' (배치 인원 있음)' : ''}`}
            aria-current={index === step ? 'step' : undefined} title={squad.name}
            onClick={() => goTo(index)}>{index + 1}</button>
        </li>)}
        <li>
          <button type="button" className={`rm-org-plan-dot is-summary-dot${onSummary ? ' is-current' : ''}`}
            aria-label="확정 요약" aria-current={onSummary ? 'step' : undefined} title="확정 요약"
            onClick={() => goTo(summaryIndex)}>✓</button>
        </li>
      </ol>
      {activeSquad && <div className="rm-org-plan-step">
        <article
          className={`rm-org-plan-squad is-focused${squadIsTarget ? ' is-valid-target' : ''}`}
          onDragOver={allowDrop}
          onDrop={event => { event.preventDefault(); dropOnSquad() }}>
          <header>
            <div><strong>{activeSquad.name}</strong><small>{activeSquad.category_label ?? '분대 구분 미지정'}</small></div>
            <span>정원 {activeSquad.capacity} · 편성 {occupiedHere} · 빈자리 {remainingHere}</span>
          </header>
          {pool && pool.driver_count === 0 && <p className="rm-org-plan-driver-note" role="note">
            운전병 없음 — 이 분대에 배치 가능한 운전병 {pool.driver_candidates ?? 0}명</p>}
          <ul className="rm-org-plan-seats" aria-label={`${activeSquad.name} 분대원`}>
            {seatedHere.map(person => {
              const id = person.military_number
              const saved = origins.get(id) === activeSquad.squad_id
              const selected = selection?.kind === 'member' && selection.id === id
              const target = memberTargets.has(id)
              const dimmed = focusCandidate !== null && !target
              return <li key={id}
                className={`rm-org-plan-person${selected ? ' is-selected' : ''}${target ? ' is-valid-target' : ''}${dimmed ? ' is-dimmed' : ''}${dragging?.id === id ? ' is-dragging' : ''}`}
                draggable={!swapBusy}
                onDragStart={event => { event.dataTransfer.effectAllowed = 'move'; setDragging({ kind: 'member', id }) }}
                onDragEnd={() => setDragging(null)}
                onDragOver={allowDrop}
                onDrop={event => { event.preventDefault(); event.stopPropagation(); dropOnMember(id) }}>
                <button type="button" className="rm-org-plan-person-pick" aria-pressed={selected} disabled={swapBusy}
                  aria-label={`${person.name} ${target ? '교체 대상으로 선택' : '분대원 선택'}`}
                  onClick={() => pickMember(id)}>
                  <span className="rm-org-plan-person-main"><b>{person.name}</b><small>{id}</small>
                    <span className={`rm-org-plan-badge${saved ? ' is-saved' : ''}`}>{saved ? '기존' : '자동편성'}</span>
                  </span>
                  <small className="rm-org-plan-person-meta">{personMeta(person)}</small>
                  {person.review_warning && <small className="rm-org-plan-person-warning">⚠ {person.review_warning}</small>}
                </button>
              </li>
            })}
            {Array.from({ length: remainingHere }, (_, index) => <li key={`empty-${index}`}
              className={`rm-org-plan-empty-seat${squadIsTarget ? ' is-valid-target' : ''}`}>빈자리</li>)}
          </ul>
        </article>
        <section className="rm-org-plan-pool" aria-label="이 분대에 배치 가능한 인원" aria-busy={poolLoading}>
          <h3>이 분대에 배치 가능한 인원
            {pool && <b> {pool.assignable.length}명</b>}
            <small>분대원을 선택한 뒤 후보를 선택하거나(또는 그 반대), 후보를 분대원 위로 끌어 교체합니다. 교체된 분대원은 이 목록으로 돌아옵니다.</small>
          </h3>
          <div className="rm-org-plan-pool-tools">
            <input type="search" value={query} placeholder="이름·군번 검색" aria-label="배치 가능 인원 검색"
              onChange={event => setQuery(event.target.value)} />
            <select value={specialty} aria-label="주특기 필터" onChange={event => setSpecialty(event.target.value)}>
              <option value="">주특기 전체</option>
              {specialties.map(value => <option key={value || 'none'} value={value}>{value || '주특기 미등록'}</option>)}
            </select>
            {pool && <span className="rm-org-plan-pool-drivers">운전병 후보 {pool.driver_candidates ?? 0}명</span>}
          </div>
          {poolLoading && <p className="rm-org-plan-pool-empty" role="status">배치 가능한 인원을 불러오는 중…</p>}
          {!poolLoading && poolError && <p className="rm-org-error" role="alert">{poolError}
            <button type="button" onClick={() => setPoolRetry(count => count + 1)}>다시 시도</button></p>}
          {!poolLoading && !poolError && pool && <>
            {pool.assignable.length === 0
              ? <p className="rm-org-plan-pool-empty">이 분대에 배치할 수 있는 인원이 없습니다.</p>
              : shownCount === 0
                ? <p className="rm-org-plan-pool-empty">검색 조건에 맞는 인원이 없습니다.</p>
                : <div className="rm-org-plan-pool-scroll"><table className="rm-org-plan-pool-table">
                  <thead><tr>
                    <th scope="col">이름</th><th scope="col">군번</th><th scope="col">계급</th><th scope="col">군별</th>
                    <th scope="col">주특기</th><th scope="col">연차</th><th scope="col">잔여 시간</th><th scope="col">순위 사유</th>
                  </tr></thead>
                  {poolGroups.map(group => <tbody key={group.label}>
                    <tr className="rm-org-plan-pool-group-row"><th scope="rowgroup" colSpan={8}>{group.label} <b>{group.people.length}명</b></th></tr>
                    {group.people.map(person => {
                      const id = person.military_number
                      const selected = selection?.kind === 'candidate' && selection.id === id
                      const target = candidateIsTarget(person)
                      const dimmed = focus?.kind === 'member' && !target
                      const replaceable = person.substitutes_for ?? []
                      return <tr key={id}
                        className={`${selected ? 'is-selected' : ''}${target ? ' is-valid-target' : ''}${dimmed ? ' is-dimmed' : ''}${dragging?.id === id ? ' is-dragging' : ''}`}
                        draggable={!swapBusy}
                        onDragStart={event => { event.dataTransfer.effectAllowed = 'move'; setDragging({ kind: 'candidate', id }) }}
                        onDragEnd={() => setDragging(null)}
                        onDragOver={allowDrop}
                        onDrop={event => { event.preventDefault(); dropOnCandidate(id) }}>
                        <td>
                          <button type="button" className="rm-org-plan-person-pick" aria-pressed={selected} disabled={swapBusy}
                            aria-label={`${person.name} ${target ? '교체 후보로 선택' : '후보 선택'}`}
                            onClick={() => pickCandidate(id)}><b>{person.name}</b></button>
                          {person.released && <span className="rm-org-plan-badge">교체됨</span>}
                          {person.review_warning && <span className="rm-org-plan-person-warning" title={person.review_warning}>⚠ {person.review_warning}</span>}
                        </td>
                        <td>{id}</td>
                        <td>{person.rank ?? '-'}</td>
                        <td>{person.branch}</td>
                        <td>{person.specialty ?? '-'}</td>
                        <td>{person.service_year != null ? `${person.service_year}년차` : '-'}</td>
                        <td>{person.remaining_hours != null ? `${person.remaining_hours}시간` : '-'}</td>
                        <td className="rm-org-plan-pool-reason">
                          <span>{person.reason ?? person.priority_label}</span>
                          <small>{replaceable.length > 0 ? `교체 가능 ${replaceable.length}명` : ''}
                            {person.vacancy_ok ? `${replaceable.length ? ' · ' : ''}빈자리 배치 가능` : ''}</small>
                          {person.vacancy_ok && remainingHere > 0 && <button type="button" className="rm-org-plan-seat-btn"
                            disabled={swapBusy} aria-label={`${person.name} 빈자리에 배치`}
                            onClick={() => trySeat(id)}>빈자리에 배치</button>}
                        </td>
                      </tr>
                    })}
                  </tbody>)}
                </table></div>}
            {blockedLine && <p className="rm-org-plan-blocked">{blockedLine}</p>}
          </>}
        </section>
      </div>}
      {onSummary && <div className="rm-org-plan-step is-summary">
        <div className="rm-org-plan-chips" aria-label="미리보기 요약">
          <span className="rm-org-plan-chip is-primary">{planSummary('expected', newSeats.length, vacancies)}</span>
          <span className="rm-org-plan-chip">빈자리 {vacancies}개</span>
          <span className="rm-org-plan-chip">미리보기 변경 {changes}건</span>
          {releases.length > 0 && <span className="rm-org-plan-chip">교체 해제 {releases.length}명</span>}
          {reasonChips.map(chip => <span key={chip.reason} className="rm-org-plan-chip is-muted">
            {chip.reason} {chip.count}명</span>)}
        </div>
        <table className="rm-org-plan-summary-table">
          <thead><tr><th scope="col">분대</th><th scope="col">구분</th><th scope="col">편성/정원</th></tr></thead>
          <tbody>{plan.squads.map((squad, index) => {
            const occupied = squadOccupancy(squad, placements)
            return <tr key={squad.squad_id}>
              <td><button type="button" className="rm-org-plan-summary-link"
                onClick={() => goTo(index)}>{squad.name}</button></td>
              <td>{squad.category_label ?? '분대 구분 미지정'}</td>
              <td>{occupied} / {squad.capacity}{occupied !== squad.current_count && <small> ({occupied > squad.current_count ? '+' : ''}{occupied - squad.current_count})</small>}</td>
            </tr>
          })}</tbody>
        </table>
        <section className="rm-org-plan-driver-report" aria-label="운전병 없는 분대">
          <h3>운전병 없는 분대 <small>(최초 미리보기 기준 · 확인용이며 편성 조건이 아닙니다)</small></h3>
          {withoutDriver.length === 0
            ? <p>모든 분대에 운전병이 배치되어 있습니다.</p>
            : <ul>{withoutDriver.map(item => <li key={item.squad_id}>
              <button type="button" className="rm-org-plan-summary-link"
                onClick={() => goTo(plan.squads.findIndex(squad => squad.squad_id === item.squad_id))}>{item.path || item.name}</button>
              <small> 배치 가능한 운전병 {item.driver_candidates}명</small>
            </li>)}</ul>}
        </section>
        <section className="rm-org-cadre" aria-label="부사관·장교 순위 기준">
          <h3>부사관·장교 1·2·3순위 기준 <small>({sourceLabel})</small></h3>
          <ol>{cadreOrder.map((criterion, index) => <li key={criterion}>
            <span>{index + 1}순위 · {criterion}</span>
            <span className="rm-org-cadre-move">
              <button type="button" aria-label={`${criterion} 순위 올리기`} disabled={index === 0}
                onClick={() => setCadreOrder(order => moveCriterion(order, index, -1))}>↑</button>
              <button type="button" aria-label={`${criterion} 순위 내리기`} disabled={index === cadreOrder.length - 1}
                onClick={() => setCadreOrder(order => moveCriterion(order, index, 1))}>↓</button>
            </span>
          </li>)}</ol>
          <div className="rm-org-cadre-actions">
            {orderChanged && <button type="button" disabled={working || confirmBusy}
              onClick={() => onRefreshPreview(cadreOrder)}>이 순서로 다시 미리보기</button>}
            <button type="button" disabled={saveBusy}
              onClick={() => void saveDefault()}>{saveBusy ? '저장 중…' : '기본값으로 저장'}</button>
            {saveNotice && <span role="status">{saveNotice}</span>}
            {cadreError && <span className="rm-org-cadre-error" role="alert">{cadreError}</span>}
          </div>
          {orderChanged && <p className="rm-org-cadre-note">변경한 순서는 미리보기를 다시 실행해야 계획에 반영됩니다.</p>}
        </section>
        <div className="rm-org-plan-summary-confirm">
          <button type="button" className="rm-org-primary-action" disabled={confirmDisabled}
            onClick={() => void confirm()}>{confirmLabel}</button>
        </div>
      </div>}
    </>}
  </section>
}
