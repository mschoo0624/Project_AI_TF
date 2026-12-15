import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import ResourceRosterPage from '../resource/ResourceRosterPage'
import { personStatusLabel } from '../resource/personStatus'
import {
  AssignmentRequestError, assignableSelection, assignmentReason, assignmentRequest, assignmentCandidates,
  selectionIssues, validationFailure, warningLabel,
} from './assignmentSelection'
import type { AssignmentData, AssignmentFailure, AssignmentPerson, AssignmentSchedule } from './assignmentSelection'
import './AssignmentSelectionPanel.css'

type Group = 'all' | 'enlisted' | 'cadre' | 'rank' | 'branch' | 'rankYear' | 'specialty'
type Filter = 'all' | 'assignable' | 'assigned' | 'unavailable'
const groups: [Group, string][] = [
  ['all', '전체'], ['enlisted', '용사'], ['cadre', '간부'], ['rank', '계급별'],
  ['branch', '군별'], ['rankYear', '계급/연차별'], ['specialty', '주특기별'],
]
const states: [Filter, string][] = [['assignable', '부과 가능'], ['assigned', '이미 부과'], ['unavailable', '부과 불가'], ['all', '전체']]
const groupKey = (row: AssignmentPerson, group: Group) => group === 'rank' ? row.rank ?? '미등록'
  : group === 'branch' ? row.branch : group === 'rankYear' ? `${row.rank ?? '미등록'} / ${row.service_year ?? '미등록'}년차`
  : group === 'specialty' ? row.specialty ?? '미등록' : ''

function PanelDialog({ title, onClose, children, drawer = false, alert = false }: {
  title: string; onClose: () => void; children: ReactNode; drawer?: boolean; alert?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const trigger = document.activeElement
    const dialog = ref.current
    dialog?.showModal()
    return () => {
      dialog?.close()
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({ preventScroll: true })
    }
  }, [])
  return <dialog ref={ref} className={`assignment-dialog${drawer ? ' assignment-drawer' : ''}`}
    role={alert ? 'alertdialog' : 'dialog'} aria-label={title}
    onKeyDownCapture={event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); onClose() }
    }}
    onKeyDown={event => {
      event.stopPropagation()
      if (event.key !== 'Tab') return
      const buttons = [...event.currentTarget.querySelectorAll<HTMLElement>(
        'button:not(:disabled),a[href],input:not(:disabled),select:not(:disabled),textarea:not(:disabled),summary,[tabindex]:not([tabindex="-1"])',
      )].filter(element => element.getClientRects().length > 0)
      const first = buttons[0], last = buttons.at(-1)
      if (!first) { event.preventDefault(); event.currentTarget.focus(); return }
      if (!event.currentTarget.contains(document.activeElement)
        || (event.shiftKey ? document.activeElement === first : document.activeElement === last)) {
        event.preventDefault()
        const next = event.shiftKey ? last : first
        next?.focus()
      }
    }}
    onCancel={event => { event.preventDefault(); event.stopPropagation(); onClose() }}>
    {!drawer && <header><h2>{title}</h2><button type="button" aria-label="닫기" onClick={onClose}>×</button></header>}
    {children}
  </dialog>
}

function HoursBadge({ row }: { row: AssignmentPerson }) {
  return <span className={`assignment-hours is-${row.hours_state}`}>{row.hours_label}</span>
}

export default function AssignmentSelectionPanel({ schedules, initialScheduleId, lockSchedule = false, canWrite, onAssigned }: {
  schedules: AssignmentSchedule[]; initialScheduleId?: string; lockSchedule?: boolean
  canWrite: boolean; onAssigned: () => void
}) {
  const [scheduleId, setScheduleId] = useState(initialScheduleId || String(schedules[0]?.id ?? ''))
  const [data, setData] = useState<AssignmentData | null>(null)
  const [loading, setLoading] = useState(Boolean(initialScheduleId || schedules[0]))
  const [selected, setSelected] = useState<Set<string>>(() => new Set())
  const [filter, setFilter] = useState<Filter>('assignable')
  const [reason, setReason] = useState('')
  const [group, setGroup] = useState<Group>('all')
  const [groupValue, setGroupValue] = useState('')
  const [query, setQuery] = useState('')
  const [failure, setFailure] = useState<AssignmentFailure | null>(null)
  const [review, setReview] = useState<{ ids: string[]; version: number } | null>(null)
  const [busy, setBusy] = useState(false)
  const [detailId, setDetailId] = useState<string | null>(null)
  const [toast, setToast] = useState('')
  const [copied, setCopied] = useState(false)
  const [copyError, setCopyError] = useState('')
  const [uncertainIds, setUncertainIds] = useState<string[]>([])
  const panelRef = useRef<HTMLElement>(null)
  const requestGeneration = useRef(0)
  const path = `/reservists/training-schedules/${encodeURIComponent(scheduleId)}`
  const showError = (error: unknown) => {
    setCopied(false)
    setCopyError('')
    setFailure(error instanceof AssignmentRequestError ? error.failure : {
      kind: 'server', title: '응답을 확인하지 못했습니다',
      message: '서버에서 받은 처리 결과를 확인하지 못했습니다.',
      next: '현재 명단을 새로고침한 뒤 다시 검토해 주세요.', requestId: '', issues: [],
    })
  }
  useEffect(() => {
    const controller = new AbortController()
    const generation = ++requestGeneration.current
    if (!scheduleId) return
    assignmentCandidates(path, { signal: controller.signal })
      .then(result => { if (!controller.signal.aborted && generation === requestGeneration.current) { setData(result); setFailure(null) } })
      .catch(error => { if (!controller.signal.aborted) showError(error) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [path, scheduleId])

  const load = async (keepValid = false) => {
    setLoading(true)
    try {
      const result = await assignmentCandidates(path)
      setData(result)
      if (keepValid) setSelected(current => assignableSelection(result, current))
      setFailure(null)
      return result
    } catch (error) { showError(error); return null }
    finally { setLoading(false) }
  }
  const searchRows = (data?.people ?? []).filter(row => {
    if (filter !== 'all' && row.assignment_state !== filter) return false
    if (reason && row.assignment_reason !== reason) return false
    if (group === 'enlisted' && row.personnel_category !== '병사') return false
    if (group === 'cadre' && !['장교', '부사관'].includes(row.personnel_category)) return false
    const needle = query.trim().toLocaleLowerCase()
    return !needle || `${row.name} ${row.military_number}`.toLocaleLowerCase().includes(needle)
  })
  const values = [...new Set(searchRows.map(row => groupKey(row, group)))].filter(Boolean).sort((a, b) => a.localeCompare(b, 'ko'))
  const visible = searchRows.filter(row => !groupValue || groupKey(row, group) === groupValue)
  const selectable = visible.filter(row => row.assignment_state === 'assignable')
  const allChecked = selectable.length > 0 && selectable.every(row => selected.has(row.military_number))
  const toggle = (id: string) => {
    if (busy || loading || !canWrite || !data?.people.some(row => row.military_number === id && row.assignment_state === 'assignable')) return
    setSelected(current => { const next = new Set(current); if (!next.delete(id)) next.add(id); return next })
  }
  const startReview = async (ids = selected) => {
    if (!ids.size || busy) return
    setBusy(true)
    setUncertainIds([])
    try {
      const fresh = await assignmentCandidates(path)
      setData(fresh)
      const issues = selectionIssues(fresh, ids)
      if (issues.length) { setFailure(validationFailure(issues)); return }
      setReview({ ids: [...ids], version: fresh.schedule.version })
      setFailure(null)
    } catch (error) { showError(error) }
    finally { setBusy(false) }
  }
  const confirmedSuccess = async (ids: string[]) => {
    setSelected(current => new Set([...current].filter(id => !ids.includes(id))))
    setReview(null); setUncertainIds([]); setFailure(null)
    setToast(`${ids.length}명에게 훈련을 부과했습니다.`)
    await load()
    onAssigned()
  }
  const checkOutcome = async () => {
    setBusy(true)
    try {
      const roster = await assignmentRequest<{ roster: { military_number: string }[] }>(`${path}/roster`)
      const assigned = uncertainIds.filter(id => roster.roster.some(row => row.military_number === id))
      if (assigned.length === uncertainIds.length && assigned.length) { await confirmedSuccess(assigned); return }
      if (assigned.length) {
        setFailure({
          kind: 'outcome', title: '현재 부과 결과를 확인해 주세요',
          message: '연결이 끊긴 동안 일부 인원의 부과가 확인되었습니다. 다른 담당자의 변경이 포함되었을 수 있습니다.',
          next: '현재 명단 기준 결과이며, 미부과 인원만 다시 검토할 수 있습니다. 자동으로 재전송하지 않습니다.',
          assigned, issues: uncertainIds.filter(id => !assigned.includes(id)).map(person_id => ({ person_id, reason: '현재 명단에 부과가 확인되지 않음' })),
          requestId: failure?.requestId ?? '',
        })
        return
      }
      const fresh = await load()
      if (fresh) { setReview(null); setUncertainIds([]); setToast('현재 명단에서 부과가 확인되지 않았습니다. 선택 인원을 다시 검토해 주세요.') }
    } catch (error) { showError(error) }
    finally { setBusy(false) }
  }
  const confirm = async () => {
    if (!review || busy) return
    setBusy(true)
    try {
      const fresh = await assignmentCandidates(path)
      setData(fresh)
      if (fresh.schedule.version !== review.version) {
        setFailure({ kind: 'stale', title: '목록이 변경되었습니다', message: '검토 이후 훈련일정이 변경되었습니다.',
          next: '새로고침한 뒤 변경된 일정을 다시 검토해 주세요.', issues: [], requestId: '' })
        return
      }
      const issues = selectionIssues(fresh, new Set(review.ids))
      if (issues.length) { setFailure(validationFailure(issues)); return }
      setUncertainIds(review.ids)
      const result = await assignmentRequest<{ assigned: { military_number: string }[] }>(`${path}/roster`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ person_ids: review.ids }),
      })
      const assigned = result.assigned.map(row => row.military_number)
      if (assigned.length !== review.ids.length || review.ids.some(id => !assigned.includes(id))) {
        setFailure({ kind: 'outcome', title: '부과 결과를 확인해 주세요',
          message: '요청한 인원과 서버가 반환한 부과 결과가 다릅니다.', next: '명단을 다시 확인한 뒤 미부과 인원만 검토해 주세요.',
          assigned, issues: review.ids.filter(id => !assigned.includes(id)).map(person_id => ({ person_id, reason: '부과가 확인되지 않음' })), requestId: '' })
        return
      }
      await confirmedSuccess(assigned)
    } catch (error) { showError(error) }
    finally { setBusy(false) }
  }
  const people = new Map(data?.people.map(row => [row.military_number, row]))
  const issueGroups = new Map<string, string[]>()
  failure?.issues.forEach(issue => {
    const names = issueGroups.get(issue.reason) ?? []
    names.push(`${people.get(issue.person_id)?.name ?? '인원'} (${issue.person_id})`)
    issueGroups.set(issue.reason, names)
  })
  const validAfterErrors = data ? new Set([...assignableSelection(data, selected)].filter(id => !failure?.issues.some(issue => issue.person_id === id))) : new Set<string>()
  const continueValid = () => {
    setSelected(validAfterErrors); setReview(null); setFailure(null)
    void startReview(validAfterErrors)
  }
  const copyRequestId = async () => {
    if (!failure) return
    try {
      await navigator.clipboard.writeText(failure.requestId)
      setCopied(true); setCopyError('')
    } catch { setCopyError('복사하지 못했습니다. 요청 번호를 직접 선택해 복사해 주세요.') }
  }

  return <section ref={panelRef} className="assignment-panel" aria-label="훈련부과 인원 선택">
    <header className="assignment-heading"><div><h2>훈련부과 대상 선택</h2><p>부과 조건과 시간은 서버의 최신 답변을 표시합니다.</p></div>
      <button type="button" disabled={busy || loading} onClick={() => void load(true)}>새로고침</button></header>
    {!lockSchedule && <label className="training-field">일정<select value={scheduleId} disabled={busy || loading} onChange={event => {
      setScheduleId(event.target.value); setData(null); setLoading(true); setSelected(new Set()); setReview(null); setFailure(null)
      setFilter('assignable'); setReason(''); setGroup('all'); setGroupValue(''); setToast(''); setUncertainIds([])
    }}>{schedules.map(schedule => <option key={schedule.id} value={schedule.id}>{schedule.title}</option>)}</select></label>}
    {data && <div className="assignment-session"><strong>{data.schedule.training_type} · {data.schedule.training_round}차 · {data.schedule.service_year}년차</strong>
      <span>{data.schedule.sessions[0]?.session_date} ~ {data.schedule.sessions.at(-1)?.session_date}</span>
      <small>조회 기준 {new Date(data.as_of).toLocaleString('ko-KR')}</small></div>}
    <nav className="assignment-filter-chips" aria-label="부과 상태 필터">{states.map(([key, label]) =>
      <button type="button" key={key} aria-pressed={filter === key} onClick={() => { setFilter(key); setReason(''); setGroupValue('') }}>
        {label} <strong>{data?.counts[key] ?? '—'}</strong></button>)}</nav>
    {filter === 'unavailable' && data && <nav className="assignment-reasons" aria-label="부과 불가 사유">
      <button type="button" aria-pressed={!reason} onClick={() => setReason('')}>모든 사유</button>
      {Object.entries(data.unavailable_by_reason).map(([key, count]) => <button type="button" key={key} aria-pressed={reason === key}
        onClick={() => { setReason(key); setGroupValue('') }}>{assignmentReason(key)} {count}</button>)}</nav>}
    <div className="assignment-controls"><nav className="assignment-segments" aria-label="대상자 분류">
      {groups.map(([key, label]) => <button type="button" key={key} aria-pressed={group === key} onClick={() => { setGroup(key); setGroupValue('') }}>{label}</button>)}
    </nav><label>이름·군번 검색<input type="search" value={query} onChange={event => { setQuery(event.target.value); setGroupValue('') }} placeholder="이름 또는 군번" /></label></div>
    {values.length > 0 && <nav className="assignment-values" aria-label="분류 값">
      <button type="button" aria-pressed={!groupValue} onClick={() => setGroupValue('')}>전체</button>
      {values.map(value => <button type="button" key={value} aria-pressed={groupValue === value} onClick={() => setGroupValue(value)}>{value}</button>)}</nav>}
    {toast && <p className="assignment-toast" role="status">{toast}</p>}
    {loading ? <div className="assignment-skeleton" aria-busy="true" role="status" aria-label="부과 대상자를 불러오는 중입니다">
      {Array.from({ length: 7 }, (_, index) => <div key={index}><span /><span /><span /><span /></div>)}
    </div> : !data ? <div className="assignment-empty"><strong>{scheduleId ? '대상자를 불러오지 못했습니다.' : '선택할 훈련일정이 없습니다.'}</strong>
      {scheduleId && <button type="button" onClick={() => void load()}>다시 시도</button>}</div>
      : <div className="assignment-table-scroll"><table className="assignment-table"><thead><tr>
        <th><input type="checkbox" aria-label="현재 목록의 부과 가능한 인원 전체 선택" checked={allChecked}
          ref={node => { if (node) node.indeterminate = !allChecked && selectable.some(row => selected.has(row.military_number)) }}
          disabled={!canWrite || busy || !selectable.length} onChange={() => setSelected(current => {
            const next = new Set(current)
            selectable.forEach(row => { if (allChecked) next.delete(row.military_number); else next.add(row.military_number) })
            return next
          })} /></th><th>이름</th><th>군번</th><th>군별</th><th>계급</th><th>연차 / 대상 차수</th><th>주특기</th><th>잔여시간</th><th>상태</th>
      </tr></thead><tbody>{visible.map(row => <tr key={row.military_number} data-person={row.military_number}
        className={`is-${row.assignment_state}${selected.has(row.military_number) ? ' is-selected' : ''}`}
        tabIndex={row.assignment_state === 'assignable' ? 0 : -1}
        onKeyDown={event => { if (event.key === ' ' && event.target === event.currentTarget) { event.preventDefault(); toggle(row.military_number) } }}>
        <td>{row.assignment_state === 'assignable' ? <input type="checkbox" aria-label={`${row.name} 선택`}
          checked={selected.has(row.military_number)} disabled={!canWrite || busy} onChange={() => toggle(row.military_number)} />
          : <span className="assignment-no-select" aria-label="선택 불가">—</span>}</td>
        <td><button type="button" className="assignment-person-link" onClick={() => setDetailId(row.military_number)}>{row.name}</button></td>
        <td><button type="button" className="assignment-person-link assignment-number" aria-label={`${row.name} 군번 ${row.military_number} 상세`}
          onClick={() => setDetailId(row.military_number)}>{row.military_number}</button></td>
        <td>{row.branch}</td><td>{row.rank ?? '미등록'}</td><td>{row.service_year ?? '미등록'}년차 / {row.training_round ?? '미확인'}차</td>
        <td>{row.specialty ?? '미등록'}</td><td><HoursBadge row={row} /></td>
        <td><span className={`assignment-state is-${row.assignment_state}`}>{states.find(([key]) => key === row.assignment_state)?.[1]}</span>
          <span className="assignment-row-reason" title={row.assignment_reason ? assignmentReason(row.assignment_reason) : personStatusLabel(row.registration_status)}>
            {row.assignment_reason ? assignmentReason(row.assignment_reason) : personStatusLabel(row.registration_status)}</span></td>
      </tr>)}</tbody></table>
      {!visible.length && <div className="assignment-empty"><strong>{filter === 'assignable' ? '부과 가능한 인원이 없습니다' : '조건에 맞는 인원이 없습니다'}</strong>
        <p>부과 가능 {data.counts.assignable}명 · 이미 부과 {data.counts.assigned}명 · 부과 불가 {data.counts.unavailable}명</p>
        {Object.entries(data.unavailable_by_reason).map(([key, count]) => <p key={key}>{assignmentReason(key)}: {count}명</p>)}</div>}
    </div>}
    <footer className="assignment-action-bar"><strong>{selected.size}명 선택</strong>
      <button type="button" disabled={busy || !selected.size} onClick={() => setSelected(new Set())}>선택 해제</button>
      <span title={!selected.size ? '부과할 인원을 먼저 선택해 주세요.' : undefined} tabIndex={!selected.size ? 0 : undefined}>
        <button type="button" className="training-primary" disabled={!canWrite || busy || loading || !selected.size}
          onClick={() => void startReview()}>{busy ? '확인 중…' : `부과 검토 (${selected.size})`}</button></span></footer>
    {detailId && <PanelDialog title="대상자 상세 정보" drawer onClose={() => setDetailId(null)}>
      <ResourceRosterPage key={detailId} revision={0} onDataChanged={() => {}} detailPersonId={detailId}
        detailReadOnly onCloseDetail={() => setDetailId(null)} />
    </PanelDialog>}
    {review && !failure && <PanelDialog title="훈련부과 검토" onClose={() => { if (!busy) setReview(null) }}>
      <div className="assignment-dialog-body"><h3>{data?.schedule.title}</h3>
        <p>{data?.schedule.training_type} · {data?.schedule.training_round}차 · {data?.schedule.sessions[0]?.session_date} ~ {data?.schedule.sessions.at(-1)?.session_date}</p>
        <p>선택한 {review.ids.length}명 전체를 한 번에 부과합니다. 확인 사유는 자격을 새로 제한하지 않습니다.</p>
        <ul className="assignment-review-people">{review.ids.map(id => { const row = people.get(id); return <li key={id}>
          <strong>{row?.name} <small>{id}</small></strong>{row && <HoursBadge row={row} />}
          {!!row?.warnings.length && <ul>{row.warnings.map(code => <li key={code}>{warningLabel(code)}</li>)}</ul>}
        </li> })}</ul></div>
      <footer><button type="button" disabled={busy} onClick={() => setReview(null)}>취소</button>
        <button type="button" className="training-primary" disabled={busy} onClick={() => void confirm()}>{busy ? '부과 중…' : '부과 확정'}</button></footer>
    </PanelDialog>}
    {failure && <PanelDialog title={failure.title} alert onClose={() => { if (!busy) setFailure(null) }}>
      <div className="assignment-dialog-body"><p>{failure.message}</p><p>{failure.next}</p>
        {!!failure.assigned?.length && <section><h3>부과 확인 {failure.assigned.length}명</h3><ul>{failure.assigned.map(id => <li key={id}>{people.get(id)?.name ?? '인원'} ({id})</li>)}</ul></section>}
        {[...issueGroups].map(([key, names]) => <section key={key}><h3>{key} · {names.length}명</h3><ul>{names.map(name => <li key={name}>{name}</li>)}</ul></section>)}
        {failure.requestId && <div className="assignment-request-id"><span>요청 번호 {failure.requestId}</span>
          <button type="button" onClick={() => void copyRequestId()}>{copied ? '복사됨' : '복사'}</button>
          {copyError && <small role="alert">{copyError}</small>}
          {failure.kind === 'network' && <small>연결 실패 시 서버 수신 여부는 확인되지 않을 수 있습니다.</small>}</div>}
      </div><footer><button type="button" disabled={busy} onClick={() => setFailure(null)}>닫기</button>
        {failure.kind === 'validation' && validAfterErrors.size > 0 && <button type="button" className="training-primary" disabled={busy} onClick={continueValid}>제외하고 계속</button>}
        {failure.kind === 'stale' && <button type="button" className="training-primary" disabled={busy} onClick={() => { setReview(null); void load(true) }}>새로고침</button>}
        {['network', 'server'].includes(failure.kind) && <button type="button" className="training-primary" disabled={busy}
          onClick={() => { if (uncertainIds.length) void checkOutcome(); else void load() }}>다시 시도</button>}
        {failure.kind === 'outcome' && <button type="button" className="training-primary" disabled={busy} onClick={() => {
          setSelected(new Set(failure.issues.map(issue => issue.person_id))); setReview(null); setFailure(null); setUncertainIds([]); void load(true)
        }}>미부과 인원 다시 검토</button>}
      </footer>
    </PanelDialog>}
  </section>
}
