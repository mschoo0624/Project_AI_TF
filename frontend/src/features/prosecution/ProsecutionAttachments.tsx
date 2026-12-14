import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { errorMessage, prosecutionRequest } from './api'
import type { ProsecutionAttachmentsState } from './useProsecutionAttachments'
import './attachments.css'

type PersonOption = { military_number: string; name: string }

function FormationCardPicker({ onClose, onSelect }: {
  onClose: () => void; onSelect: (personId: string, name: string) => Promise<void>
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [people, setPeople] = useState<PersonOption[]>([])
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState(0)
  const live = useRef(true)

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
    setBusy(true)
    setError('')
    try {
      await onSelect(person.military_number, person.name)
      if (live.current) onClose()
    } catch (cause) {
      if (live.current) setError(errorMessage(cause))
    } finally {
      if (live.current) setBusy(false)
    }
  }
  const filtered = people.filter(person => `${person.name} ${person.military_number}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()))

  return createPortal(<dialog ref={dialog} className="prosecution-modal prosecution-card-picker" aria-labelledby="prosecution-card-picker-title"
    onCancel={event => { event.preventDefault(); if (!busy) onClose() }}>
    <header><h2 id="prosecution-card-picker-title">편성카드 첨부</h2><button type="button" disabled={busy} onClick={onClose}>닫기</button></header>
    <div className="prosecution-saved-search">
      <input aria-label="편성카드를 첨부할 인원 검색" placeholder="성명 또는 군번 검색" value={query} disabled={busy} onChange={event => setQuery(event.target.value)} />
      <button type="button" disabled={loading || busy} onClick={() => { setLoading(true); setError(''); setRevision(value => value + 1) }}>새로고침</button>
    </div>
    {error && <p role="alert" className="rm-org-error">{error}</p>}
    {busy && <p role="status" className="prosecution-picker-status">편성카드를 첨부하는 중…</p>}
    <div className="prosecution-saved-table">
      {loading ? <p role="status">인원 목록을 불러오는 중…</p> : <table>
        <thead><tr><th>성명</th><th>군번</th><th>선택</th></tr></thead>
        <tbody>{filtered.map(person => <tr key={person.military_number}>
          <td>{person.name}</td><td>{person.military_number}</td>
          <td><button type="button" disabled={busy} aria-label={`${person.name} ${person.military_number} 편성카드 첨부`} onClick={() => void select(person)}>첨부</button></td>
        </tr>)}
          {!filtered.length && <tr><td colSpan={3}>{query ? '검색 결과가 없습니다.' : '등록된 인원이 없습니다.'}</td></tr>}
        </tbody>
      </table>}
    </div>
  </dialog>, document.body)
}

export default function ProsecutionAttachments({ attachments, disabled = false }: {
  attachments: ProsecutionAttachmentsState; disabled?: boolean
}) {
  const fileInput = useRef<HTMLInputElement>(null)
  const [pickerOpen, setPickerOpen] = useState(false)
  const locked = disabled || !attachments.ready
  return <section className="prosecution-attachments" aria-labelledby="prosecution-attachments-title">
    <h3 id="prosecution-attachments-title">증거자료</h3>
    <div className="prosecution-attachments-body">
      {attachments.loading && <p role="status">증거자료를 불러오는 중…</p>}
      {attachments.busy && <p role="status">증거자료를 처리하는 중…</p>}
      <ul className="prosecution-attachment-list">
        {attachments.items.map(item => <li key={item.id}>
          <span className="prosecution-attachment-name" title={item.filename}>{item.filename}</span>
          <button type="button" disabled={disabled || attachments.loading || Boolean(attachments.downloadingId)} onClick={() => void attachments.download(item.id)}>
            {attachments.downloadingId === item.id ? '준비 중…' : '다운로드'}
          </button>
          <button type="button" className="prosecution-attachment-remove" aria-label={`${item.filename} 삭제`} title="첨부 삭제" disabled={locked} onClick={() => attachments.remove(item.id)}>×</button>
        </li>)}
      </ul>
      {!attachments.loading && !attachments.items.length && !attachments.loadError && <p className="prosecution-attachments-empty">첨부된 증거자료가 없습니다.</p>}
      {attachments.error && <div role="alert" className="prosecution-attachment-error"><p>{attachments.error}</p>
        {attachments.loadError && <button type="button" disabled={attachments.loading || disabled} onClick={() => void attachments.retryOpen().catch(() => {})}>다시 불러오기</button>}
      </div>}
      <div className="prosecution-attachment-actions">
        <button type="button" disabled={locked} onClick={() => setPickerOpen(true)}>편성카드 첨부</button>
        <button type="button" disabled={locked} onClick={() => fileInput.current?.click()}>파일 업로드</button>
        <input ref={fileInput} type="file" multiple hidden aria-label="증거자료 파일 업로드" onChange={event => {
          attachments.addFiles(Array.from(event.target.files ?? []))
          event.target.value = ''
        }} />
      </div>
    </div>
    {pickerOpen && <FormationCardPicker onClose={() => setPickerOpen(false)} onSelect={attachments.ensureFormationCard} />}
  </section>
}
