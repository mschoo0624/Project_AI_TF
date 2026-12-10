import { useMemo, useRef, useState } from 'react'
import {
  ApiError, confirmFormation, errorText, isAbort, saveCadrePriority, validateFormation,
  type ConfirmResult, type FormationPlan, type PlanPerson,
} from './formationApi'
import {
  applyDrop, exclusionChips, initialPlacements, moveCriterion, planSummary, planVacancies,
  requestPlacements, samePlacements, type DropTarget, type Placement,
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

function PlanPersonCard({ person, dragging, inPool, onBeginDrag, onEndDrag, onDropOn, onUnseat }: {
  person: PlanPerson
  dragging: boolean
  inPool?: boolean
  onBeginDrag: () => void
  onEndDrag: () => void
  onDropOn: () => void
  onUnseat?: () => void
}) {
  return <li className={`rm-org-plan-person${dragging ? ' is-dragging' : ''}`} draggable
    onDragStart={event => { event.dataTransfer.effectAllowed = 'move'; onBeginDrag() }}
    onDragEnd={onEndDrag}
    onDragOver={event => event.preventDefault()}
    onDrop={event => { event.preventDefault(); event.stopPropagation(); onDropOn() }}>
    <span className="rm-org-plan-person-main"><b>{person.name}</b><small>{person.military_number}</small>
      {onUnseat && <button type="button" aria-label={`${person.name} 배치 해제`} title="편성 대상 풀로 되돌리기"
        onClick={onUnseat}>↩</button>}
    </span>
    <small className="rm-org-plan-person-meta">{personMeta(person)}</small>
    {person.reason && <small className="rm-org-plan-person-reason">{person.reason}</small>}
    {person.review_warning && <small className="rm-org-plan-person-warning">⚠ {person.review_warning}</small>}
    {inPool && person.unplaced_reason && <small className="rm-org-plan-person-warning">{person.unplaced_reason}</small>}
  </li>
}

/**
 * Dry-run plan editor: shows the previewed placements, lets the user drag to move or
 * swap people, and confirms the reviewed plan. Eligibility, target highlighting and
 * every rejection reason come from the backend (`/auto-fill/validate`).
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
  const poolGroups = useMemo(() => {
    const unplaced = placements.filter(item => item.squad_id === null)
      .map(item => people.get(item.military_number))
      .filter((person): person is PlanPerson => person !== undefined)
    return [1, 2, 3].map(priority => ({
      priority,
      label: plan.available.find(group => group.priority === priority)?.label ?? `${priority}순위`,
      people: unplaced.filter(person => (person.priority ?? 3) === priority),
    }))
  }, [placements, people, plan.available])
  const seatedCount = useMemo(() => requestPlacements(placements).length, [placements])
  const vacancies = useMemo(() => planVacancies(plan.squads, placements), [plan.squads, placements])
  const reasonChips = useMemo(() => exclusionChips(plan.excluded_by_reason), [plan.excluded_by_reason])
  const orderChanged = cadreOrder.join('|') !== plan.cadre_priority.join('|')
  const sourceLabel = plan.cadre_priority_source === 'saved' ? '저장된 기본값'
    : plan.cadre_priority_source === 'request' ? '이번 실행 지정' : '기본 순서'

  const beginDrag = (personId: string) => {
    setDragId(personId)
    setDragTargets(null)
    setDropError('')
    dragAbort.current?.abort()
    const controller = new AbortController()
    dragAbort.current = controller
    validateFormation(nodeId, requestPlacements(placements), personId, controller.signal)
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
        <p>확정 전에는 아무것도 저장되지 않습니다. 인원을 끌어 분대로 옮기거나 두 인원을 서로 바꿀 수 있습니다.</p>
      </div>
      <div className="rm-org-plan-actions">
        <button type="button" className="rm-org-primary-action" disabled={confirmBusy || working || seatedCount === 0}
          onClick={() => void confirm()}>{confirmBusy ? '확정 중…' : `편성 확정 (${seatedCount}명)`}</button>
        <button type="button" disabled={confirmBusy || working}
          onClick={() => onRefreshPreview(cadreOrder)}>{working ? '미리보기 작성 중…' : '새 미리보기'}</button>
        <button type="button" disabled={confirmBusy} onClick={onClose}>닫기</button>
      </div>
    </header>
    <div className="rm-org-plan-chips" aria-label="미리보기 요약">
      <span className="rm-org-plan-chip is-primary">{planSummary('expected', seatedCount, vacancies)}</span>
      <span className="rm-org-plan-chip">빈자리 {vacancies}개</span>
      {reasonChips.map(chip => <span key={chip.reason} className="rm-org-plan-chip is-muted">
        {chip.reason} {chip.count}명</span>)}
    </div>
    {staleMessage && <div className="rm-org-error" role="alert">
      <div><strong>미리보기가 더 이상 유효하지 않습니다.</strong><p>{staleMessage}</p></div>
      <button type="button" disabled={working} onClick={() => onRefreshPreview(cadreOrder)}>새 미리보기</button>
    </div>}
    {dropError && <p className="rm-org-error" role="alert">{dropError}</p>}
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
    <div className="rm-org-plan-squads">
      {plan.squads.map(squad => {
        const seatedHere = seatedBySquad.get(squad.squad_id) ?? []
        const remaining = Math.max(0, squad.capacity - squad.current_count - seatedHere.length)
        const highlighting = dragId !== null && dragTargets !== null
        const valid = highlighting && dragTargets.has(squad.squad_id)
        return <article key={squad.squad_id}
          className={`rm-org-plan-squad${valid ? ' is-valid-target' : ''}${highlighting && !valid ? ' is-dimmed' : ''}`}
          onDragOver={event => event.preventDefault()}
          onDrop={event => { event.preventDefault(); handleDrop({ kind: 'squad', squadId: squad.squad_id }) }}>
          <header>
            <div><strong>{squad.name}</strong><small>{squad.category_label ?? '분대 구분 미지정'}</small></div>
            <span>정원 {squad.capacity} · 기존 {squad.current_count} · 배치 {seatedHere.length} · 빈자리 {remaining}</span>
          </header>
          {squad.members.length > 0 && <ul className="rm-org-plan-members" aria-label={`${squad.name} 기존 인원`}>
            {squad.members.map(member => <li key={member.military_number}>
              <b>{member.name}</b><small>{personMeta(member)}</small></li>)}
          </ul>}
          <ul className="rm-org-plan-seats" aria-label={`${squad.name} 배치 인원`}>
            {seatedHere.map(person => <PlanPersonCard key={person.military_number} person={person}
              dragging={dragId === person.military_number}
              onBeginDrag={() => beginDrag(person.military_number)} onEndDrag={endDrag}
              onDropOn={() => handleDrop({ kind: 'person', personId: person.military_number })}
              onUnseat={() => moveTo(person.military_number, { kind: 'squad', squadId: null })} />)}
            {seatedHere.length === 0 && <li className="rm-org-plan-empty-seat">배치 인원 없음 — 인원을 끌어다 놓으세요.</li>}
          </ul>
        </article>
      })}
      {plan.squads.length === 0 && <div className="rm-org-empty-state">
        <strong>미리보기 범위에 분대가 없습니다.</strong><p>분대를 추가하거나 다른 편제 단위를 선택하세요.</p>
      </div>}
    </div>
    <section className="rm-org-plan-pool" aria-label="남은 편성 대상"
      onDragOver={event => event.preventDefault()}
      onDrop={event => { event.preventDefault(); handleDrop({ kind: 'squad', squadId: null }) }}>
      <h3>남은 편성 대상 <small>끌어서 분대에 배치하거나, 배치 인원을 이곳으로 되돌릴 수 있습니다.</small></h3>
      {poolGroups.map(group => <div key={group.priority} className="rm-org-plan-pool-group">
        <h4>{group.label} <b>{group.people.length}명</b></h4>
        {group.people.length === 0 ? <p className="rm-org-plan-pool-empty">해당 순위의 남은 인원이 없습니다.</p>
          : <ul>{group.people.map(person => <PlanPersonCard key={person.military_number} person={person} inPool
            dragging={dragId === person.military_number}
            onBeginDrag={() => beginDrag(person.military_number)} onEndDrag={endDrag}
            onDropOn={() => handleDrop({ kind: 'person', personId: person.military_number })} />)}</ul>}
      </div>)}
    </section>
  </section>
}
