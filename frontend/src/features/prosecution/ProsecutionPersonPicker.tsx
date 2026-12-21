import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { errorMessage, prosecutionRequest } from './api'
import './attachments.css'

type PersonOption = { military_number: string; name: string }

export default function ProsecutionPersonPicker({ onClose, onSelect, purpose = 'identity' }: {
  onClose: () => void; onSelect: (personId: string, name: string) => Promise<void>; purpose?: 'identity' | 'attachment'
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [people, setPeople] = useState<PersonOption[]>([])
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState(0)
  const live = useRef(true)
  const attachment = purpose === 'attachment'
  const title = attachment ? '편성카드 첨부' : '등록 인원 선택'
  useEffect(() => {
    live.current = true
    dialog.current?.showModal()
    return () => { live.current = false }
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    prosecutionRequest<PersonOption[]>('/persons/roster', { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setPeople(data.map(({ military_number, name }) => ({ military_number, name }))) })
      .catch(cause => { if (!controller.signal.aborted) setError(errorMessage(cause)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [revision])
  const select = async (person: PersonOption) => {
    if (busy) return
    setBusy(true); setError('')
    try {
      await onSelect(person.military_number, person.name)
      if (live.current) onClose()
    } catch (cause) {
      if (live.current) setError(errorMessage(cause))
    } finally { if (live.current) setBusy(false) }
  }
  const filtered = people.filter(person => `${person.name} ${person.military_number}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()))
  return createPortal(<dialog ref={dialog} className="prosecution-modal prosecution-card-picker" aria-labelledby="prosecution-person-picker-title"
    onCancel={event => { event.preventDefault(); if (!busy) onClose() }}>
    <header><h2 id="prosecution-person-picker-title">{title}</h2><button type="button" disabled={busy} onClick={onClose}>닫기</button></header>
    <div className="prosecution-saved-search">
      <input aria-label={attachment ? '편성카드를 첨부할 인원 검색' : '고발장에 입력할 인원 검색'} placeholder="성명 또는 군번 검색" value={query} disabled={busy} onChange={event => setQuery(event.target.value)} />
      <button type="button" disabled={loading || busy} onClick={() => { setLoading(true); setError(''); setRevision(value => value + 1) }}>새로고침</button>
    </div>
    {error && <p role="alert" className="rm-org-error">{error}</p>}
    {busy && <p role="status" className="prosecution-picker-status">{attachment ? '편성카드를 첨부하는 중…' : '인적사항을 불러오는 중…'}</p>}
    <div className="prosecution-saved-table">{loading ? <p role="status">인원 목록을 불러오는 중…</p> : <table>
      <thead><tr><th>성명</th><th>군번</th><th>선택</th></tr></thead>
      <tbody>{filtered.map(person => <tr key={person.military_number}><td>{person.name}</td><td>{person.military_number}</td>
        <td><button type="button" disabled={busy} aria-label={`${person.name} ${person.military_number} ${attachment ? '편성카드 첨부' : '선택'}`} onClick={() => void select(person)}>{attachment ? '첨부' : '선택'}</button></td>
      </tr>)}{!filtered.length && <tr><td colSpan={3}>{query ? '검색 결과가 없습니다.' : '등록된 인원이 없습니다.'}</td></tr>}</tbody>
    </table>}</div>
  </dialog>, document.body)
}
