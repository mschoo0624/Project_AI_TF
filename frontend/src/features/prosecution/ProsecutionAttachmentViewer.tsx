import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { errorMessage } from './api'
import { attachmentPreview } from './attachmentPreview'
import type { AttachmentPreview } from './attachmentPreview'

type Props = {
  id: string; filename: string; readFile: (id: string, signal: AbortSignal) => Promise<Blob>
} & ({ inline: true; onClose?: () => void } | { inline?: false; onClose: () => void })

export default function ProsecutionAttachmentViewer({ id, filename, readFile, onClose, inline = false }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [ready, setReady] = useState<{ preview: AttachmentPreview; url: string } | null>(null)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    if (inline) return
    const trigger = document.activeElement
    const element = dialog.current
    element?.showModal()
    return () => {
      element?.close()
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({ preventScroll: true })
    }
  }, [inline])

  useEffect(() => {
    const controller = new AbortController()
    let url = ''
    void (async () => {
      try {
        const blob = await readFile(id, controller.signal)
        if (controller.signal.aborted) return
        const preview = await attachmentPreview(blob, filename)
        if (controller.signal.aborted) return
        // Only a checked PDF or raster image enters an embedded viewer. The URL
        // for other file types is used solely by the original-file download link.
        url = URL.createObjectURL(preview.kind === 'pdf' || preview.kind === 'image' ? preview.blob : blob)
        setReady({ preview, url })
      } catch (cause) {
        if (!controller.signal.aborted) setError(errorMessage(cause))
      }
    })()
    return () => {
      controller.abort()
      if (url) URL.revokeObjectURL(url)
    }
  }, [id, filename, readFile, revision])

  const retry = () => {
    setReady(null)
    setError('')
    setRevision(value => value + 1)
  }

  const content = <>
    <header>
      <div className="prosecution-attachment-viewer-heading"><h2 id="prosecution-attachment-viewer-title">{filename}</h2><p>첨부자료 보기 · 읽기 전용</p></div>
      <div className="prosecution-attachment-viewer-actions">
        {ready ? <a className="prosecution-pdf-download" href={ready.url} download={filename}>다운로드</a> : <button type="button" disabled>다운로드</button>}
        {!inline && <button type="button" autoFocus onClick={onClose}>닫기</button>}
      </div>
    </header>
    <div className="prosecution-attachment-viewer-content">
      {error ? <div role="alert" className="prosecution-pdf-error"><p>{error}</p><button type="button" onClick={retry}>다시 불러오기</button></div>
        : !ready ? <p role="status" className="prosecution-draft-empty">첨부자료를 불러오는 중…</p>
          : ready.preview.kind === 'pdf' ? <iframe title={`${filename} PDF 미리보기`} src={`${ready.url}#toolbar=0&navpanes=0&view=FitH`} />
            : ready.preview.kind === 'image' ? <div className="prosecution-attachment-image"><img src={ready.url} alt={filename}
              onError={() => setError('이미지를 표시할 수 없습니다. 원본 파일을 다운로드하여 확인하세요.')} /></div>
              : ready.preview.kind === 'text' ? <>
                {ready.preview.truncated && <p role="status" className="prosecution-attachment-text-notice">긴 파일은 앞부분만 표시합니다. 전체 내용은 다운로드하여 확인하세요.</p>}
                <pre className="prosecution-attachment-text" tabIndex={0}>{ready.preview.text}</pre>
              </> : <div className="prosecution-draft-empty"><div><p>이 형식은 화면에서 미리 볼 수 없습니다.</p><p>상단의 다운로드 버튼으로 원본 파일을 열어 확인하세요.</p></div></div>}
    </div>
  </>

  if (inline) return <section className="prosecution-attachment-viewer prosecution-attachment-viewer-inline" aria-labelledby="prosecution-attachment-viewer-title">{content}</section>

  return createPortal(<dialog ref={dialog} className="prosecution-modal prosecution-attachment-viewer" aria-labelledby="prosecution-attachment-viewer-title"
    onCancel={event => { event.preventDefault(); event.stopPropagation(); onClose?.() }}
    onKeyDown={event => event.stopPropagation()}>{content}</dialog>, document.body)
}
