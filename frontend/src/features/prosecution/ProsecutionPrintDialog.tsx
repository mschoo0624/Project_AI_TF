import { useEffect, useRef, useState } from 'react'
import { errorMessage } from './api'
import useProsecutionPdf from './useProsecutionPdf'

export default function ProsecutionPrintDialog({ documentId, documentNumber, title, savedAt, onClose }: {
  documentId: string; documentNumber: string; title: string; savedAt: string; onClose: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const frame = useRef<HTMLIFrameElement>(null)
  const pdf = useProsecutionPdf(`/prosecution-documents/${encodeURIComponent(documentId)}/pdf`)
  const [readyUrl, setReadyUrl] = useState('')
  const [error, setError] = useState('')
  useEffect(() => { dialog.current?.showModal() }, [])
  const print = () => {
    setError('')
    try {
      const documentWindow = frame.current?.contentWindow
      if (!documentWindow) throw new Error('인쇄 화면이 준비되지 않았습니다.')
      documentWindow.focus()
      documentWindow.print()
    } catch (cause) { setError(errorMessage(cause)) }
  }
  return <dialog ref={dialog} className="prosecution-modal prosecution-print-dialog" aria-labelledby="prosecution-print-title" onCancel={event => { event.preventDefault(); onClose() }}>
    <header><div><h2 id="prosecution-print-title">인쇄 미리보기 · {title}</h2><p>저장 시각: {savedAt} · A4 · PDF 미리보기의 인쇄 버튼도 사용할 수 있습니다.</p></div><div className="prosecution-print-actions">
      <button type="button" disabled={!pdf.url || readyUrl !== pdf.url} onClick={print}>인쇄</button>
      {pdf.url && <a className="prosecution-pdf-download" href={pdf.url} download={`고발장_${documentNumber || documentId}_${title}.pdf`}>PDF 다운로드</a>}
      <button type="button" onClick={onClose}>닫기</button>
    </div></header>
    {error && <p role="alert" className="rm-org-error">{error}</p>}
    {pdf.loading && <p role="status" className="prosecution-draft-empty">저장된 고발장 PDF를 불러오는 중…</p>}
    {pdf.error && <div role="alert" className="prosecution-pdf-error"><p>{pdf.error}</p><button type="button" onClick={() => { setError(''); pdf.reload() }}>다시 불러오기</button></div>}
    {pdf.url && <iframe key={pdf.url} ref={frame} title="저장된 고발장 PDF 인쇄 미리보기" src={pdf.url} onLoad={() => setReadyUrl(pdf.url)} />}
  </dialog>
}
