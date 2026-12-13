import { useEffect, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import {
  DATE_LABELS, KIND_LABELS, SOURCES, messageOf, toPayload, travelPermissions, travelRequest,
} from './travelApi'
import type { Draft, History, Kind, PersonHit, RecordInput, Task, TaskPreview, TaskTraining, TravelRecord } from './travelApi'

function Modal({ title, wide = false, onClose, children }: {
  title: string; wide?: boolean; onClose: () => void; children: ReactNode
}) {
  return <div className="trv-backdrop" role="presentation" onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}>
    <section className={`trv-modal${wide ? ' is-wide' : ''}`} role="dialog" aria-modal="true" aria-label={title}>
      <header><h2>{title}</h2><button type="button" aria-label="닫기" onClick={onClose}>×</button></header>
      <div className="trv-modal-body">{children}</div>
    </section>
  </div>
}

function PersonPicker({ label, onPick }: { label: string; onPick: (hit: PersonHit | null) => void }) {
  const [term, setTerm] = useState('')
  const [hits, setHits] = useState<PersonHit[] | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    const query = term.trim()
    if (!query) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      travelRequest<PersonHit[]>(`/persons?q=${encodeURIComponent(query)}`, 'GET', undefined, controller.signal)
        .then(result => { setHits(result); setError('') })
        .catch(reason => { if (!controller.signal.aborted) setError(messageOf(reason)) })
    }, 250)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [term])

  if (label) return <div className="trv-picked"><span>대상자</span><strong>{label}</strong>
    <button type="button" className="trv-button" onClick={() => { setTerm(''); setHits(null); onPick(null) }}>다시 선택</button></div>

  return <div className="trv-picker">
    <label>대상자 (인원 DB에서 검색)
      <input value={term} onChange={e => { setTerm(e.target.value); setHits(null) }} placeholder="이름 또는 군번" />
    </label>
    {error && <p className="trv-error" role="alert">{error}</p>}
    {term.trim() && hits && <ul>
      {hits.map(hit => <li key={hit.person_id}>
        <button type="button" onClick={() => onPick(hit)}>
          <strong>{hit.name}</strong><span>{hit.person_id} · {hit.branch}{hit.service_year != null && ` · ${hit.service_year}년차`}</span>
        </button>
      </li>)}
      {!hits.length && <li className="trv-note">등록된 인원이 없습니다.</li>}
    </ul>}
  </div>
}

export function RecordForm({ initial, today, onClose, onSaved }: {
  initial: Draft; today: string; onClose: () => void; onSaved: () => void
}) {
  const [draft, setDraft] = useState(initial)
  const [error, setError] = useState('')
  const [working, setWorking] = useState(false)
  const values = draft.values
  const job = values.kind !== 'stay'
  const [startLabel, endLabel] = DATE_LABELS[values.kind]
  const set = <K extends keyof RecordInput>(key: K, value: RecordInput[K]) =>
    setDraft(previous => ({ ...previous, values: { ...previous.values, [key]: value } }))
  const checkbox = (key: 'intl_confirmed' | 'doc_confirmed' | 'dual_national' | 'mma_checked', text: string) =>
    <label className="trv-check"><input type="checkbox" checked={values[key]} onChange={e => set(key, e.target.checked)} />{text}</label>

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (working) return
    if (!values.person_id) { setError('대상자를 검색해서 선택하세요.'); return }
    setWorking(true); setError('')
    try {
      await travelRequest(draft.id === null ? '' : `/${draft.id}`, draft.id === null ? 'POST' : 'PUT',
        toPayload({ ...values, role: values.kind === 'aircrew' ? values.role : '' }))
      onSaved()
    } catch (reason) {
      setError(messageOf(reason))
      setWorking(false)
    }
  }

  return <Modal title={draft.id === null ? '기록 등록' : '기록 수정'} onClose={onClose}>
    <form className="trv-form" onSubmit={submit}>
      <fieldset className="trv-kinds"><legend>구분</legend>
        {(Object.keys(KIND_LABELS) as Kind[]).map(kind => <label key={kind} className="trv-check">
          <input type="radio" name="trv-kind" checked={values.kind === kind} onChange={() => set('kind', kind)} />{KIND_LABELS[kind]}
        </label>)}
      </fieldset>
      {draft.id === null
        ? <PersonPicker label={draft.personLabel} onPick={hit => setDraft(previous => ({
          ...previous, personLabel: hit ? `${hit.name} (${hit.person_id})` : '',
          values: { ...previous.values, person_id: hit?.person_id ?? '' },
        }))} />
        : <div className="trv-picked"><span>대상자</span><strong>{draft.personLabel}</strong></div>}
      {values.kind === 'aircrew' && <div className="trv-row">
        <label>직책<select required value={values.role} onChange={e => set('role', e.target.value)}>
          <option value="">선택</option><option>조종사</option><option>승무원</option>
        </select></label>
        <label>소속<input maxLength={100} value={values.organization} onChange={e => set('organization', e.target.value)} /></label>
      </div>}
      <div className="trv-row">
        <label>{startLabel}<input type="date" required value={values.start_date} onChange={e => set('start_date', e.target.value)} /></label>
        <label>{endLabel} (진행 중이면 비움)
          <input type="date" min={values.start_date || undefined} max={today} value={values.end_date ?? ''} onChange={e => set('end_date', e.target.value || null)} />
        </label>
      </div>
      <div className="trv-row">
        {values.kind === 'stay'
          ? <><label>출국 국가<input required maxLength={50} value={values.country} onChange={e => set('country', e.target.value)} /></label>
            <label>귀국 예정일 (모르면 비움)<input type="date" min={values.start_date || undefined} value={values.expected_return_date ?? ''}
              onChange={e => set('expected_return_date', e.target.value || null)} /></label></>
          : values.kind === 'seaman' && <label>소속(선사)<input maxLength={100} value={values.organization} onChange={e => set('organization', e.target.value)} /></label>}
        <label>자료 출처<select value={values.source} onChange={e => set('source', e.target.value)}>
          {SOURCES.map(source => <option key={source}>{source}</option>)}
        </select></label>
      </div>
      {values.kind === 'aircrew' && checkbox('intl_confirmed', '국제선(국외를 왕래하는 항공기) 업무 확인 — 체크해야 보류할 수 있습니다.')}
      {job && <>
        {checkbox('doc_confirmed', '재직증명서 등 확인 서류 있음')}
        <label>서류 메모<input maxLength={200} value={values.doc_memo} onChange={e => set('doc_memo', e.target.value)} placeholder="예: 재직증명서 (발행일)" /></label>
      </>}
      {values.kind === 'stay' && <>
        {checkbox('dual_national', '복수국적자 (외국 여권 사용 시 명부에 나오지 않을 수 있음)')}
        {values.dual_national && checkbox('mma_checked', '지방병무청에 출·귀국 사항 확인함')}
      </>}
      {error && <p className="trv-error" role="alert">{error}</p>}
      <div className="trv-actions">
        <button type="button" className="trv-button" onClick={onClose}>취소</button>
        <button type="submit" className="trv-button is-primary" disabled={working}>{working ? '저장 중…' : '저장'}</button>
      </div>
    </form>
  </Modal>
}

const STATUS_TEXT: Record<string, string> = { scheduled: '훈련 예정', overdue: '결과 미입력', completed: '이수', unexcused_absence: '무단불참' }

function TrainingList({ items }: { items: TaskTraining[] }) {
  return <ul className="trv-trainings">{items.map(item => <li key={item.education_id}>
    <strong>{item.training_type} {item.round}차</strong>
    <span>{item.start === item.end ? item.start : `${item.start} ~ ${item.end}`} · {STATUS_TEXT[item.status] ?? item.status}</span>
  </li>)}</ul>
}

export function ConfirmDialog({ task, onClose, onDone }: { task: Task; onClose: () => void; onDone: () => void }) {
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [working, setWorking] = useState(false)
  const [preview, setPreview] = useState<TaskPreview | null>(null)
  const [previewError, setPreviewError] = useState('')
  const cancelling = task.type === 'recheck'
  const label = task.type === 'hold' ? '보류 전환' : task.type === 'defer' ? '연기 전환' : task.action

  useEffect(() => {
    const controller = new AbortController()
    travelRequest<TaskPreview>('/tasks/preview', 'POST', { key: task.key, signature: task.signature }, controller.signal)
      .then(result => { setPreview(result); setPreviewError('') })
      .catch(reason => { if (!controller.signal.aborted) setPreviewError(messageOf(reason)) })
    return () => controller.abort()
  }, [task.key, task.signature])

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (working) return
    setWorking(true); setError('')
    try {
      await travelRequest('/tasks/confirm', 'POST', { key: task.key, signature: task.signature, note })
      onDone()
    } catch (reason) {
      setError(messageOf(reason))
      setWorking(false)
    }
  }

  return <Modal title={`${task.name} · ${task.title}`} onClose={onClose}>
    <form className="trv-form" onSubmit={submit}>
      <p className="trv-reason"><span>{KIND_LABELS[task.kind]}</span>{task.reason}</p>
      <div className="trv-squad-preview" aria-live="polite">
        {previewError
          ? <p className="trv-error" role="alert">분대 영향 확인 실패: {previewError}</p>
          : !preview
            ? <p className="trv-note">현재 분대와 해제 여부를 확인하는 중…</p>
            : <>
              <p className="trv-squad">{preview.squad_label ? `현재 분대: ${preview.squad_label}` : '현재 편성된 분대가 없습니다.'}</p>
              {preview.will_release && <p className="trv-warning" role="alert">
                확정하면 {preview.squad_label}에서 해제됩니다.{preview.release_reason && ` (${preview.release_reason})`}</p>}
            </>}
      </div>
      {task.trainings.length > 0
        ? <><h3>{task.type === 'release' ? '연기로 바꿀 훈련' : '대상 훈련'} {task.trainings.length}건</h3><TrainingList items={task.trainings} /></>
        : (task.type === 'hold' || task.type === 'hold_apply') && <p className="trv-note">지금 적용할 훈련은 없습니다. 이후 훈련이 부과되면 &lsquo;보류 적용&rsquo; 항목으로 알려드립니다.</p>}
      {task.type === 'release' && <p className="trv-note">해소일 이후의 훈련은 다시 부과 대상이 됩니다. 선원은 하선 후 90일 안의 훈련을 연기로 바꿉니다.</p>}
      {task.warning && <p className="trv-warning">{task.warning}</p>}
      {!cancelling && (task.type === 'hold' || task.type === 'release') && <p className="trv-note">본인(또는 훈련소집통지서 대리수령 가능한 사람) 통보와 증빙 보관, 국방동원정보체계 입력은 별도로 해야 합니다.</p>}
      <label>메모 (통보·증빙 확인 내용)<textarea rows={2} maxLength={300} value={note} onChange={e => setNote(e.target.value)} /></label>
      {error && <p className="trv-error" role="alert">{error}</p>}
      <div className="trv-actions">
        <button type="button" className="trv-button" onClick={onClose}>닫기</button>
        <button type="submit" className="trv-button is-primary" disabled={working || !!previewError}>{working ? '처리 중…' : `${label} 확정`}</button>
      </div>
    </form>
  </Modal>
}

const DECISION_STATUS = { active: '적용 중', released: '해소', cancelled: '취소' }
const koreaTime = (value: string) => new Date(`${value}Z`).toLocaleString('ko-KR', { timeZone: 'Asia/Seoul' })

export function PersonHistory({ personId, notes, revision, onEdit, onChanged, onClose }: {
  personId: string; notes: Task[]; revision: number; onEdit: (record: TravelRecord) => void; onChanged: () => void; onClose: () => void
}) {
  const [data, setData] = useState<History | null>(null)
  const [error, setError] = useState('')
  const [cancelling, setCancelling] = useState<{ id: number; note: string } | null>(null)
  const [working, setWorking] = useState(false)
  const permissions = travelPermissions()

  useEffect(() => {
    const controller = new AbortController()
    travelRequest<History>(`/people/${encodeURIComponent(personId)}`, 'GET', undefined, controller.signal)
      .then(result => { setData(result); setError('') })
      .catch(reason => { if (!controller.signal.aborted) setError(messageOf(reason)) })
    return () => controller.abort()
  }, [personId, revision])

  const run = async (action: () => Promise<unknown>) => {
    if (working) return
    setWorking(true); setError('')
    try {
      await action()
      setCancelling(null)
      onChanged()
    } catch (reason) {
      setError(messageOf(reason))
    } finally {
      setWorking(false)
    }
  }

  return <Modal title={data ? `${data.name} (${data.person_id})` : '출입국 이력'} wide onClose={onClose}>
    {error && <p className="trv-error" role="alert">{error}</p>}
    {!data ? !error && <p className="trv-note">불러오는 중입니다…</p> : <>
      {notes.map(task => <div key={task.key} className="trv-warning">
        <strong>{task.title}:</strong> {task.reason}{task.trainings.length > 0 && <TrainingList items={task.trainings} />}
      </div>)}
      <h3>기록</h3>
      <table className="trv-table">
        <thead><tr><th>구분</th><th>시작</th><th>종료</th><th>출처</th><th>관리</th></tr></thead>
        <tbody>{data.records.map(record => <tr key={record.id}>
          <td>{KIND_LABELS[record.kind]}{record.country && ` · ${record.country}`}{record.role && ` · ${record.role}`}</td>
          <td><small>{DATE_LABELS[record.kind][0]}</small>{record.start_date}</td>
          <td><small>{DATE_LABELS[record.kind][1]}</small>{record.end_date ?? '진행 중'}</td>
          <td>{record.source}</td>
          <td>{permissions.edit && <div className="trv-actions is-left">
            <button type="button" className="trv-button" onClick={() => onEdit(record)}>{record.end_date ? '정정' : `${DATE_LABELS[record.kind][1]} 입력·정정`}</button>
            <button type="button" className="trv-button is-danger" disabled={working} onClick={() => {
              if (window.confirm('이 기록을 삭제할까요?')) void run(() => travelRequest(`/${record.id}`, 'DELETE'))
            }}>삭제</button>
          </div>}</td>
        </tr>)}
        {!data.records.length && <tr><td colSpan={5} className="trv-note">기록이 없습니다.</td></tr>}</tbody>
      </table>

      <h3>연기·보류 처리</h3>
      {data.decisions.map(decision => <article key={decision.id} className={`trv-decision is-${decision.status}`}>
        <header>
          <span className="trv-badge">{decision.type === 'hold' ? '보류' : '연기'} · {DECISION_STATUS[decision.status]}</span>
          <strong>{decision.start_date} ~ {decision.end_date ?? '진행 중'}</strong>
          <span>{koreaTime(decision.decided_at)} · {decision.decided_by}</span>
          {permissions.confirm && decision.status !== 'cancelled' && cancelling?.id !== decision.id &&
            <button type="button" className="trv-button is-danger" onClick={() => setCancelling({ id: decision.id, note: '' })}>처리 취소</button>}
        </header>
        {decision.trainings.length > 0 && <p>{decision.trainings.map(item =>
          `${item.training_type} ${item.round ?? ''}차 ${item.date ?? ''}${item.applied ? '' : ' (해제됨)'}`).join(' / ')}</p>}
        {decision.note && <p>메모: {decision.note}</p>}
        {cancelling?.id === decision.id && <p className="trv-warning">귀국·하선·업무 종료는 취소가 아니라 <b>기록의 날짜를 입력</b>한 뒤 &lsquo;보류 해소&rsquo;를 확정하세요. 취소는 잘못 확정했을 때만 사용하며, 훈련 계산이 이전 결과로 돌아가지는 않을 수 있습니다.</p>}
        {cancelling?.id === decision.id && <form className="trv-cancel" onSubmit={e => {
          e.preventDefault()
          void run(() => travelRequest(`/decisions/${decision.id}/cancel`, 'POST', { note: cancelling.note }))
        }}>
          <input required maxLength={300} aria-label="취소 사유" placeholder="취소 사유 (필수)" value={cancelling.note}
            onChange={e => setCancelling({ id: decision.id, note: e.target.value })} />
          <button type="submit" className="trv-button is-danger" disabled={working}>취소 확정</button>
          <button type="button" className="trv-button" onClick={() => setCancelling(null)}>그만두기</button>
        </form>}
      </article>)}
      {!data.decisions.length && <p className="trv-note">확정한 처리가 없습니다.</p>}

      <details className="trv-logs"><summary>변경 이력 {data.logs.length}건</summary>
        <ol>{data.logs.map(log => <li key={log.id}><time>{koreaTime(log.changed_at)} · {log.actor}</time>{log.summary}</li>)}</ol>
      </details>
    </>}
  </Modal>
}
