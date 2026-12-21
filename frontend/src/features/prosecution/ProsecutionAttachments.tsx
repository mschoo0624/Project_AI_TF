import { useRef, useState } from 'react'
import type { ProsecutionAttachmentsState } from './useProsecutionAttachments'
import ProsecutionAttachmentViewer from './ProsecutionAttachmentViewer'
import ProsecutionPersonPicker from './ProsecutionPersonPicker'
import './attachments.css'

export default function ProsecutionAttachments({ attachments, disabled = false, readOnly = false, onView, selectedId }: {
  attachments: ProsecutionAttachmentsState; disabled?: boolean; readOnly?: boolean
  onView?: (id: string) => void; selectedId?: string
}) {
  const fileInput = useRef<HTMLInputElement>(null)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [viewingId, setViewingId] = useState('')
  const viewing = attachments.items.find(item => item.id === viewingId)
  if (viewingId && !viewing) setViewingId('')
  const locked = disabled || !attachments.ready
  return <section className="prosecution-attachments" aria-labelledby="prosecution-attachments-title">
    <h3 id="prosecution-attachments-title">증거자료</h3>
    <div className="prosecution-attachments-body">
      {attachments.loading && <p role="status">증거자료를 불러오는 중…</p>}
      {attachments.busy && <p role="status">증거자료를 처리하는 중…</p>}
      <ul className="prosecution-attachment-list">
        {attachments.items.map(item => <li key={item.id} className={item.id === selectedId ? 'prosecution-attachment-selected' : undefined}>
          <span className="prosecution-attachment-name" title={item.filename}>{item.filename}</span>
          <span className="prosecution-attachment-file-actions">
            <button type="button" aria-label={`${item.filename} 보기`} aria-pressed={onView ? item.id === selectedId : undefined}
              disabled={disabled || attachments.loading} onClick={() => onView ? onView(item.id) : setViewingId(item.id)}>보기</button>
            <button type="button" aria-label={`${item.filename} 다운로드`} disabled={disabled || attachments.loading || Boolean(attachments.downloadingId)} onClick={() => void attachments.download(item.id)}>
              {attachments.downloadingId === item.id ? '준비 중…' : '다운로드'}
            </button>
          </span>
          {!readOnly && <button type="button" className="prosecution-attachment-remove" aria-label={`${item.filename} 삭제`} title="첨부 삭제" disabled={locked} onClick={() => attachments.remove(item.id)}>×</button>}
        </li>)}
      </ul>
      {!attachments.loading && !attachments.items.length && !attachments.loadError && <p className="prosecution-attachments-empty">첨부된 증거자료가 없습니다.</p>}
      {attachments.error && <div role="alert" className="prosecution-attachment-error"><p>{attachments.error}</p>
        {attachments.loadError && <button type="button" disabled={attachments.loading || disabled} onClick={() => void attachments.retryOpen().catch(() => {})}>다시 불러오기</button>}
      </div>}
      {!readOnly && <div className="prosecution-attachment-actions">
        <button type="button" disabled={locked} onClick={() => setPickerOpen(true)}>편성카드 첨부</button>
        <button type="button" disabled={locked} onClick={() => fileInput.current?.click()}>파일 업로드</button>
        <input ref={fileInput} type="file" multiple hidden aria-label="증거자료 파일 업로드" onChange={event => {
          attachments.addFiles(Array.from(event.target.files ?? []))
          event.target.value = ''
        }} />
      </div>}
    </div>
    {pickerOpen && <ProsecutionPersonPicker purpose="attachment" onClose={() => setPickerOpen(false)} onSelect={attachments.ensureFormationCard} />}
    {!onView && viewing && <ProsecutionAttachmentViewer key={viewing.id} id={viewing.id} filename={viewing.filename}
      readFile={attachments.readFile} onClose={() => setViewingId('')} />}
  </section>
}
