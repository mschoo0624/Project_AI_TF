import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ApiError, confirmFormation, errorText, isAbort, saveCadrePriority, validateFormation,
  type ConfirmResult, type FormationPlan, type PlanPerson, type SquadPool,
} from './formationApi'
import {
  applyDrop, blockedSummary, exclusionChips, initialPlacements, moveCriterion, planSummary,
  planVacancies, requestPlacements, samePlacements, seatedSquadIds, type DropTarget, type Placement,
} from './planEdit'

/** Display line for one planned person; every value comes from the backend row. */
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

function PlanPersonCard({ person, dragging, onBeginDrag, onEndDrag, onDropOn, onUnseat, onSeat, seatDisabled }: {
  person: PlanPerson
  dragging: boolean
  onBeginDrag: () => void
  onEndDrag: () => void
  onDropOn: () => void
  onUnseat?: () => void
  onSeat?: () => void
  seatDisabled?: boolean
}) {
  return <li className={`rm-org-plan-person${dragging ? ' is-dragging' : ''}`} draggable
    onDragStart={event => { event.dataTransfer.effectAllowed = 'move'; onBeginDrag() }}
    onDragEnd={onEndDrag}
    onDragOver={event => event.preventDefault()}
    onDrop={event => { event.preventDefault(); event.stopPropagation(); onDropOn() }}>
    <span className="rm-org-plan-person-main"><b>{person.name}</b><small>{person.military_number}</small>
      {onUnseat && <button type="button" aria-label={`${person.name} 배치 해제`} title="배치 가능 인원 목록으로 되돌리기"
        onClick={onUnseat}>↩</button>}
      {onSeat && <button type="button" className="rm-org-plan-seat-btn" disabled={seatDisabled}
        aria-label={`${person.name} 이 분대에 배치`} onClick={onSeat}>배치</button>}
    </span>
    <small className="rm-org-plan-person-meta">{personMeta(person)}</small>
    {person.reason && <small className="rm-org-plan-person-reason">{person.reason}</small>}
    {person.review_warning && <small className="rm-org-plan-person-warning">⚠ {person.review_warning}</small>}
  </li>
}

/** One 1/2/3순위 group of the per-squad assignable pool. */
function PoolGroup({ label, people, dragId, seatDisabled, onBeginDrag, onEndDrag, onDropOnPerson, onSeat }: {
  label: string
  people: PlanPerson[]
  dragId: string | null
  seatDisabled: boolean
  onBeginDrag: (personId: string) => void
  onEndDrag: () => void
  onDropOnPerson: (personId: string) => void
  onSeat: (personId: string) => void
}) {
  return <div className="rm-org-plan-pool-group">
    <h4>{label} <b>{people.length}명</b></h4>
    <ul>{people.map(person => <PlanPersonCard key={person.military_number} person={person}
      dragging={dragId === person.military_number}
      onBeginDrag={() => onBeginDrag(person.military_number)} onEndDrag={onEndDrag}
      onDropOn={() => onDropOnPerson(person.military_number)}
      onSeat={() => onSeat(person.military_number)}
      seatDisabled={seatDisabled} />)}</ul>
  </div>
}

/**
 * Dry-run plan editor shown one squad at a time: each step shows a single squad with only
 * the people the backend says may join it (`focus_squad` validation), then a final summary
 * step confirms the reviewed plan. Eligibility, the per-squad pool and every rejection
 * reason come from the backend (`/auto-fill/validate`).
 */
export default function FormationPlanPanel({ nodeId, plan, working, onRefreshPreview, onConfirmed, onClose }: {
  nodeId: number
  plan: FormationPlan
  working: boolean
  onRefreshPreview: (cadrePriority: string[]) => void
  onConfirmed: (result: ConfirmResult) => void
  onClose: () => void
}) {
  const [placements, setPlacements] = useState<Placement[]>(() => initialPlacements(plan.squads, plan.available))
  const [cadreOrder, setCadreOrder] = useState<string[]>(plan.cadre_priority)
  const [step, setStep] = useState(0)
  const [poolResult, setPoolResult] = useState<{ key: string; pool: SquadPool | null; error: string } | null>(null)
  const [poolRetry, setPoolRetry] = useState(0)
  const [dragId, setDragId] = useState<string | null>(null)
  const [dragTargets, setDragTargets] = useState<Set<number> | null>(null)
  const [dropError, setDropError] = useState('')
  const [staleMessage, setStaleMessage] = useState('')
  const [confirmBusy, setConfirmBusy] = useState(false)
  const [saveBusy, setSaveBusy] = useState(false)
  const [saveNotice, setSaveNotice] = useState('')
  const [cadreError, setCadreError] = useState('')
  const dragAbort = useRef<AbortController | null>(null)
  const editSeq = useRef(0)

  const summaryIndex = plan.squads.length
  const onSummary = step >= summaryIndex
  const activeSquad = onSummary ? null : plan.squads[step]
  const activeSquadId = activeSquad?.squad_id ?? null

  // One key per (squad, edited placements, retry); the fetched pool is only shown while
  // its key still matches, so the loading state is derived instead of set in the effect.
  const poolKey = useMemo(() => activeSquadId === null ? null
    : JSON.stringify([nodeId, activeSquadId, requestPlacements(placements), poolRetry]),
  [nodeId, activeSquadId, placements, poolRetry])
  useEffect(() => {
    if (poolKey === null || activeSquadId === null) return
    const controller = new AbortController()
    validateFormation(nodeId, requestPlacements(placements), null, activeSquadId, controller.signal)
      .then(result => {
        if (controller.signal.aborted) return
        setPoolResult({ key: poolKey, pool: result.squad_pool ?? null, error: '' })
      })
      .catch(cause => {
        if (controller.signal.aborted || isAbort(cause)) return
        setPoolResult({ key: poolKey, pool: null, error: errorText(cause, '배치 가능한 인원을 불러오지 못했습니다.') })
      })
    return () => controller.abort()
  }, [nodeId, poolKey, activeSquadId, placements])
  const poolFresh = poolKey !== null && poolResult !== null && poolResult.key === poolKey
  const pool = poolFresh ? poolResult.pool : null
  const poolError = poolFresh ? poolResult.error : ''
  const poolLoading = poolKey !== null && !poolFresh

  const people = useMemo(() => {
    const map = new Map<string, PlanPerson>()
    for (const squad of plan.squads) for (const person of squad.proposed) map.set(person.military_number, person)
    for (const group of plan.available) for (const person of group.people) {
      if (!map.has(person.military_number)) map.set(person.military_number, person)
    }
    return map
  }, [plan])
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
  const squadsWithPeople = useMemo(() => seatedSquadIds(placements), [placements])
  const seatedCount = useMemo(() => requestPlacements(placements).length, [placements])
  const vacancies = useMemo(() => planVacancies(plan.squads, placements), [plan.squads, placements])
  const reasonChips = useMemo(() => exclusionChips(plan.excluded_by_reason), [plan.excluded_by_reason])
  const poolGroups = useMemo(() => {
    const groups: { label: string; people: PlanPerson[] }[] = []
    for (const person of pool?.assignable ?? []) {
      const label = person.priority_label ?? `${person.priority ?? 3}순위`
      const group = groups.find(item => item.label === label)
      if (group) group.people.push(person)
      else groups.push({ label, people: [person] })
    }
    return groups
  }, [pool])
  const blockedLine = useMemo(() => blockedSummary(pool?.blocked_by_reason), [pool])
  const orderChanged = cadreOrder.join('|') !== plan.cadre_priority.join('|')
  const sourceLabel = plan.cadre_priority_source === 'saved' ? '저장된 기본값'
    : plan.cadre_priority_source === 'request' ? '이번 실행 지정' : '기본 순서'

  const seatedHere = (activeSquad && seatedBySquad.get(activeSquad.squad_id)) || []
  const remainingHere = activeSquad
    ? Math.max(0, activeSquad.capacity - activeSquad.current_count - seatedHere.length) : 0
  const highlighting = dragId !== null && dragTargets !== null
  const squadIsTarget = highlighting && activeSquad !== null && dragTargets.has(activeSquad.squad_id)
  const noSeats = (pool ? pool.remaining_seats : remainingHere) === 0

  const beginDrag = (personId: string) => {
    setDragId(personId)
    setDragTargets(null)
    setDropError('')
    dragAbort.current?.abort()
    const controller = new AbortController()
    dragAbort.current = controller
    validateFormation(nodeId, requestPlacements(placements), personId, null, controller.signal)
      .then(result => {
        if (!controller.signal.aborted) setDragTargets(new Set(result.targets?.valid_squad_ids ?? []))
      })
      .catch(cause => { if (!isAbort(cause) && !controller.signal.aborted) setDragTargets(null) })
  }
  const endDrag = () => {
    dragAbort.current?.abort()
    setDragId(null)
    setDragTargets(null)
  }
  const moveTo = (personId: string, target: DropTarget) => {
    const previous = placements
    const next = applyDrop(previous, personId, target)
    if (samePlacements(previous, next)) return
    const seq = ++editSeq.current
    setPlacements(next)
    setDropError('')
    setStaleMessage('')
    validateFormation(nodeId, requestPlacements(next), personId).then(result => {
      if (seq !== editSeq.current || result.valid) return
      setPlacements(previous)
      const failure = result.errors.find(error => error.military_number === personId) ?? result.errors[0]
      if (failure) {
        const name = failure.name ?? people.get(failure.military_number)?.name ?? failure.military_number
        setDropError(`${name}: ${failure.reason}`)
      } else setDropError('편성안이 유효하지 않아 이동을 되돌렸습니다.')
    }).catch(cause => {
      if (seq !== editSeq.current || isAbort(cause)) return
      setPlacements(previous)
      setDropError(errorText(cause, '편성안을 검증하지 못해 이동을 되돌렸습니다.'))
    })
  }
  const handleDrop = (target: DropTarget) => {
    const personId = dragId
    endDrag()
    if (personId) moveTo(personId, target)
  }
  const seatPerson = (personId: string) => {
    if (activeSquadId !== null) moveTo(personId, { kind: 'squad', squadId: activeSquadId })
  }
  const confirm = async () => {
    if (confirmBusy || seatedCount === 0) return
    setConfirmBusy(true)
    setDropError('')
    setStaleMessage('')
    try {
      const result = await confirmFormation(nodeId, plan.snapshot_id, requestPlacements(placements), plan.cadre_priority)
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

  return <section className="rm-org-plan" aria-label="자동편성 미리보기" aria-busy={working || confirmBusy}>
    <header className="rm-org-plan-header">
      <div>
        <h2>자동편성 미리보기</h2>
        <p>확정 전에는 아무것도 저장되지 않습니다. 분대별로 배치 가능한 인원을 확인하며 한 분대씩 편성하세요.</p>
      </div>
      <div className="rm-org-plan-actions">
        <button type="button" className="rm-org-primary-action" disabled={confirmBusy || working || seatedCount === 0}
          onClick={() => void confirm()}>{confirmBusy ? '확정 중…' : `편성 확정 (${seatedCount}명)`}</button>
        <button type="button" disabled={confirmBusy || working}
          onClick={() => onRefreshPreview(cadreOrder)}>{working ? '미리보기 작성 중…' : '새 미리보기'}</button>
        <button type="button" disabled={confirmBusy} onClick={onClose}>닫기</button>
      </div>
    </header>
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
          onClick={() => setStep(current => Math.max(0, current - 1))}>← 이전</button>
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
          onClick={() => setStep(current => Math.min(summaryIndex, current + 1))}>
          {step === summaryIndex - 1 ? '요약 →' : '다음 →'}</button>
      </nav>
      <ol className="rm-org-plan-dots">
        {plan.squads.map((squad, index) => <li key={squad.squad_id}>
          <button type="button"
            className={`rm-org-plan-dot${index === step ? ' is-current' : ''}${squadsWithPeople.has(squad.squad_id) ? ' has-people' : ''}`}
            aria-label={`${squad.name}${squadsWithPeople.has(squad.squad_id) ? ' (배치 인원 있음)' : ''}`}
            aria-current={index === step ? 'step' : undefined} title={squad.name}
            onClick={() => setStep(index)}>{index + 1}</button>
        </li>)}
        <li>
          <button type="button" className={`rm-org-plan-dot is-summary-dot${onSummary ? ' is-current' : ''}`}
            aria-label="확정 요약" aria-current={onSummary ? 'step' : undefined} title="확정 요약"
            onClick={() => setStep(summaryIndex)}>✓</button>
        </li>
      </ol>
      {activeSquad && <div className="rm-org-plan-step">
        <article
          className={`rm-org-plan-squad is-focused${squadIsTarget ? ' is-valid-target' : ''}${highlighting && !squadIsTarget ? ' is-dimmed' : ''}`}
          onDragOver={event => event.preventDefault()}
          onDrop={event => { event.preventDefault(); handleDrop({ kind: 'squad', squadId: activeSquad.squad_id }) }}>
          <header>
            <div><strong>{activeSquad.name}</strong><small>{activeSquad.category_label ?? '분대 구분 미지정'}</small></div>
            <span>정원 {activeSquad.capacity} · 기존 {activeSquad.current_count} · 배치 {seatedHere.length} · 빈자리 {remainingHere}</span>
          </header>
          {activeSquad.members.length > 0 && <ul className="rm-org-plan-members" aria-label={`${activeSquad.name} 기존 인원`}>
            {activeSquad.members.map(member => <li key={member.military_number}>
              <b>{member.name}</b><small>{personMeta(member)}</small></li>)}
          </ul>}
          <ul className="rm-org-plan-seats" aria-label={`${activeSquad.name} 배치 인원`}>
            {seatedHere.map(person => <PlanPersonCard key={person.military_number} person={person}
              dragging={dragId === person.military_number}
              onBeginDrag={() => beginDrag(person.military_number)} onEndDrag={endDrag}
              onDropOn={() => handleDrop({ kind: 'person', personId: person.military_number })}
              onUnseat={() => moveTo(person.military_number, { kind: 'squad', squadId: null })} />)}
            {seatedHere.length === 0 && <li className="rm-org-plan-empty-seat">배치 인원 없음 — 배치 가능한 인원 목록에서 배치하세요.</li>}
          </ul>
        </article>
        <section className="rm-org-plan-pool" aria-label="이 분대에 배치 가능한 인원" aria-busy={poolLoading}
          onDragOver={event => event.preventDefault()}
          onDrop={event => { event.preventDefault(); handleDrop({ kind: 'squad', squadId: null }) }}>
          <h3>이 분대에 배치 가능한 인원 <small>배치 버튼을 누르거나 끌어서 배치합니다. 배치 인원은 이곳으로 되돌릴 수 있습니다.</small></h3>
          {poolLoading && <p className="rm-org-plan-pool-empty" role="status">배치 가능한 인원을 불러오는 중…</p>}
          {!poolLoading && poolError && <p className="rm-org-error" role="alert">{poolError}
            <button type="button" onClick={() => setPoolRetry(count => count + 1)}>다시 시도</button></p>}
          {!poolLoading && !poolError && pool && <>
            {noSeats && <p className="rm-org-plan-pool-full" role="status">빈자리가 없습니다 — 먼저 배치 인원을 되돌리세요.</p>}
            {pool.assignable.length === 0
              ? <p className="rm-org-plan-pool-empty">이 분대에 배치할 수 있는 남은 인원이 없습니다.</p>
              : poolGroups.map(group => <PoolGroup key={group.label} label={group.label} people={group.people}
                dragId={dragId} seatDisabled={noSeats || confirmBusy}
                onBeginDrag={beginDrag} onEndDrag={endDrag}
                onDropOnPerson={personId => handleDrop({ kind: 'person', personId })}
                onSeat={seatPerson} />)}
            {blockedLine && <p className="rm-org-plan-blocked">{blockedLine}</p>}
          </>}
        </section>
      </div>}
      {onSummary && <div className="rm-org-plan-step is-summary">
        <div className="rm-org-plan-chips" aria-label="미리보기 요약">
          <span className="rm-org-plan-chip is-primary">{planSummary('expected', seatedCount, vacancies)}</span>
          <span className="rm-org-plan-chip">빈자리 {vacancies}개</span>
          {reasonChips.map(chip => <span key={chip.reason} className="rm-org-plan-chip is-muted">
            {chip.reason} {chip.count}명</span>)}
        </div>
        <table className="rm-org-plan-summary-table">
          <thead><tr><th scope="col">분대</th><th scope="col">구분</th><th scope="col">배치/정원</th></tr></thead>
          <tbody>{plan.squads.map((squad, index) => {
            const seatedThere = seatedBySquad.get(squad.squad_id)?.length ?? 0
            return <tr key={squad.squad_id}>
              <td><button type="button" className="rm-org-plan-summary-link"
                onClick={() => setStep(index)}>{squad.name}</button></td>
              <td>{squad.category_label ?? '분대 구분 미지정'}</td>
              <td>{squad.current_count + seatedThere} / {squad.capacity}{seatedThere > 0 && <small> (+{seatedThere})</small>}</td>
            </tr>
          })}</tbody>
        </table>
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
          <button type="button" className="rm-org-primary-action" disabled={confirmBusy || working || seatedCount === 0}
            onClick={() => void confirm()}>{confirmBusy ? '확정 중…' : `편성 확정 (${seatedCount}명)`}</button>
        </div>
      </div>}
    </>}
  </section>
}
