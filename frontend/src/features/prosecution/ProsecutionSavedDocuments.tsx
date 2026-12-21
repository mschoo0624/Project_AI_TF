import { useEffect, useRef, useState } from 'react'
import { documentTime, errorMessage, prosecutionBundleRequest } from './api'
import PanelDialog from '../../components/PanelDialog'
import type { SavedDocumentSummary } from './types'
import ProsecutionAttachments from './ProsecutionAttachments'
import ProsecutionAttachmentViewer from './ProsecutionAttachmentViewer'
import useProsecutionPdf from './useProsecutionPdf'
import useSavedProsecutionDocuments from './useSavedProsecutionDocuments'

export default function ProsecutionSavedDocuments({ active, revision, focusId, onDeleted }: {
  active: boolean; revision: number; focusId: string; onDeleted?: () => void
}) {
  const state = useSavedProsecutionDocuments(active, revision, focusId)
  const { document: saved, attachments } = state
  const [query, setQuery] = useState('')
  const [deleteTarget, setDeleteTarget] = useState<SavedDocumentSummary | null>(null)
  const [fileSelection, setFileSelection] = useState({ documentId: '', id: '' })
  const selectedFile = (fileSelection.documentId === saved?.id
    ? attachments.items.find(item => item.id === fileSelection.id) : undefined) ?? attachments.items[0]
  const [bundling, setBundling] = useState(false)
  const [downloadError, setDownloadError] = useState('')
  const sessionKey = `${active}:${saved?.id ?? ''}`
  const [downloadSession, setDownloadSession] = useState(sessionKey)
  if (downloadSession !== sessionKey) {
    setDownloadSession(sessionKey); setBundling(false); setDownloadError(''); setDeleteTarget(null)
  }
  const request = useRef<AbortController | null>(null)
  const downloads = useRef(new Map<string, number>())
  const pdf = useProsecutionPdf(active && saved ? `/prosecution-documents/${encodeURIComponent(saved.id)}/pdf` : null)
  useEffect(() => {
    const urls = downloads.current
    return () => {
      request.current?.abort(); request.current = null
      urls.forEach((timer, url) => { window.clearTimeout(timer); URL.revokeObjectURL(url) }); urls.clear()
    }
  }, [active, saved?.id])
  const downloadAll = async () => {
    if (!pdf.blob || !saved || !attachments.ready || attachments.dirty || request.current) return
    const controller = new AbortController()
    request.current = controller; setBundling(true); setDownloadError('')
    try {
      const files = await attachments.blobsForBundle(controller.signal)
      const blob = await prosecutionBundleRequest(pdf.blob, files, controller.signal)
      if (controller.signal.aborted) return
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url; link.download = `고발장_${saved.fields.number}_${saved.fields.name || '수동작성'}_첨부자료.zip`
      document.body.append(link); link.click(); link.remove()
      downloads.current.set(url, window.setTimeout(() => { URL.revokeObjectURL(url); downloads.current.delete(url) }, 1000))
    } catch (cause) { if (!controller.signal.aborted) setDownloadError(errorMessage(cause)) }
    finally { if (!controller.signal.aborted) { request.current = null; setBundling(false) } }
  }
  const requestDelete = (item: SavedDocumentSummary) => {
    if (state.busy || bundling) return
    setDeleteTarget({ ...item, version: item.id === saved?.id ? saved.version : item.version })
  }
  const cancelDelete = () => { if (!state.busy) setDeleteTarget(null) }
  const confirmDelete = async () => {
    if (!deleteTarget || state.busy) return
    if (await state.remove(deleteTarget)) onDeleted?.()
    setDeleteTarget(null)
  }
  const filtered = state.items.filter(item => `${item.name} ${item.military_number ?? item.person_id ?? ''} ${item.document_number}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()))
  return <main className="prosecution-draft prosecution-saved-page">
    <header><div><h1>저장된 고발장</h1><p>저장된 본문을 확인하고 고발장과 증거자료를 내려받습니다. 첨부자료는 변경할 수 있습니다.</p></div>
      <button type="button" disabled={state.loading || state.busy || bundling} onClick={state.reload}>새로고침</button>
    </header>
    {state.error && <p role="alert" className="rm-org-error">{state.error}</p>}
    {state.notice && <p role="status" className="prosecution-save-notice">{state.notice}</p>}
    <div className="prosecution-saved-layout">
      <section className="prosecution-saved-list" aria-label="저장된 고발장 목록">
        <div className="prosecution-saved-search"><input aria-label="저장된 고발장 검색" placeholder="성명, 군번, 문서번호 검색" value={query} onChange={event => setQuery(event.target.value)} /></div>
        {state.loading && <p role="status" className="prosecution-list-status">목록을 불러오는 중…</p>}
        <div className="prosecution-saved-list-scroll">{filtered.map(item => <div key={item.id}
          className={`prosecution-saved-item${item.id === state.selectedId ? ' is-selected' : ''}`}>
          <button type="button" className="prosecution-saved-select" aria-pressed={item.id === state.selectedId}
            aria-label={`${item.document_number} ${item.name || '성명 미입력'} 고발장 열람`}
            disabled={state.busy || bundling} onClick={() => state.select(item.id)}>
            <span><strong>{item.name || '성명 미입력'}</strong><span>{item.document_number}</span></span>
            <small>{item.military_number ?? item.person_id ?? '군번 미입력'}</small><small>저장 {documentTime(item.updated_at)}</small>
          </button>
          <button type="button" className="prosecution-danger prosecution-saved-delete"
            aria-label={`${item.document_number} ${item.name || '성명 미입력'} 고발장 삭제`}
            disabled={state.busy || bundling || state.loading || (item.id === state.selectedId && (state.opening || !attachments.ready))}
            onClick={() => requestDelete(item)}>삭제</button>
        </div>)}{!state.loading && !filtered.length && <p className="prosecution-list-status">{query ? '검색 결과가 없습니다.' : '저장된 고발장이 없습니다.'}</p>}</div>
      </section>
      <section className="prosecution-draft-preview" aria-label="저장된 고발장 열람">
        {state.opening ? <p role="status" className="prosecution-draft-empty">고발장과 첨부자료를 불러오는 중…</p>
          : !saved ? <p className="prosecution-draft-empty">목록에서 고발장을 선택하세요.</p> : <>
            <div className="prosecution-preview-toolbar"><div><strong>{saved.fields.number} · {saved.fields.name || '성명 미입력'}</strong><small>본문은 저장 당시 내용으로 보존됩니다.</small></div>
            </div>
            <div className="prosecution-preview-content">
              {pdf.loading && <p role="status" className="prosecution-draft-empty">고발장 PDF를 불러오는 중…</p>}
              {pdf.error && <div role="alert" className="prosecution-pdf-error"><p>{pdf.error}</p><button type="button" onClick={pdf.reload}>다시 불러오기</button></div>}
              {pdf.url && <iframe key={pdf.url} title="저장된 고발장 PDF" src={`${pdf.url}#navpanes=0&view=FitH`} />}
            </div>
            <footer className="prosecution-preview-footer">
              {downloadError && <p role="alert" className="prosecution-attachment-error">{downloadError}</p>}
              <div className="prosecution-saved-downloads">
                {pdf.url && <a className="prosecution-pdf-download" href={pdf.url} download={`고발장_${saved.fields.number}_${saved.fields.name || '수동작성'}.pdf`}>고발장 PDF 다운로드</a>}
                <button type="button" className="prosecution-primary" disabled={!pdf.blob || !attachments.ready || attachments.dirty || state.busy || bundling} onClick={() => void downloadAll()}>{bundling ? '다운로드 준비 중…' : '고발장·첨부 다운로드'}</button>
              </div>
            </footer>
          </>}
      </section>
      <section className="prosecution-draft-preview prosecution-saved-attachments" aria-label="첨부파일 열람">
        {state.opening ? <p role="status" className="prosecution-draft-empty">첨부자료를 불러오는 중…</p>
          : !saved ? <p className="prosecution-draft-empty">고발장을 선택하면 첨부파일을 함께 표시합니다.</p> : <>
            <div className="prosecution-saved-attachment-content">
              {active && selectedFile ? <ProsecutionAttachmentViewer key={`${saved.id}:${selectedFile.id}`} inline
                id={selectedFile.id} filename={selectedFile.filename} readFile={attachments.readFile} />
                : <p className="prosecution-draft-empty">{attachments.loading ? '첨부자료를 불러오는 중…'
                  : attachments.loadError ? '첨부 목록을 불러오지 못했습니다. 아래에서 다시 불러오세요.' : '첨부된 파일이 없습니다.'}</p>}
            </div>
            <footer className="prosecution-preview-footer">
              {active && <ProsecutionAttachments key={saved.id} attachments={attachments} disabled={state.busy || bundling}
                selectedId={selectedFile?.id} onView={id => setFileSelection({ documentId: saved.id, id })} />}
              {attachments.dirty && <div className="prosecution-saved-attachment-save"><span>첨부 변경사항을 저장하면 다운로드에 반영됩니다.</span><button type="button" className="prosecution-primary" disabled={state.busy || bundling || !attachments.ready} onClick={() => void state.saveAttachments()}>{state.busy ? '저장 중…' : '첨부 변경 저장'}</button></div>}
            </footer>
          </>}
      </section>
    </div>
    {active && deleteTarget && <PanelDialog title="고발장을 삭제하시겠습니까?" alert
      className={`prosecution-modal prosecution-delete-dialog${state.busy ? ' is-busy' : ''}`} onClose={cancelDelete}>
      <div className="prosecution-delete-body">
        <p className="prosecution-delete-target"><strong>{deleteTarget.document_number} · {deleteTarget.name || '성명 미입력'}</strong></p>
        <p>고발장과 첨부파일이 함께 삭제되며, 삭제한 자료는 복구할 수 없습니다.</p>
        {deleteTarget.id === saved?.id && attachments.dirty && <p>저장하지 않은 첨부 변경사항도 함께 사라집니다.</p>}
      </div>
      <footer className="prosecution-delete-actions">
        <button type="button" autoFocus disabled={state.busy} onClick={cancelDelete}>취소</button>
        <button type="button" className="prosecution-delete-confirm" disabled={state.busy} onClick={() => void confirmDelete()}>{state.busy ? '삭제 중…' : '삭제'}</button>
      </footer>
    </PanelDialog>}
  </main>
}
