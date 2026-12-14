// 양식 자료실 미리보기 팝업. 브라우저가 열 수 있는 PDF·이미지·텍스트만 보여주고, 나머지는 다운로드를 안내합니다.
import { useEffect, useState } from 'react'
import { UnitModal } from './UnitLayout'
import type { FormDocument } from './types'
import './FormPreview.css'

type Preview = { kind: 'loading' } | { kind: 'pdf' | 'image'; url: string } | { kind: 'text'; text: string } | { kind: 'none' }

const extensionOf = (name: string) => name.split('.').pop()?.toLowerCase() ?? ''
const SAMPLE = (item: FormDocument) => `${item.title}\n\n예시 양식입니다. 실제 파일은 업로드해 주세요.\n`

function kindOf(item: FormDocument): 'pdf' | 'image' | 'text' | 'none' {
  const mime = item.fileData?.match(/^data:([^;,]+)/)?.[1] ?? ''
  const ext = extensionOf(item.fileName)
  if (!item.fileData) return 'text'
  if (mime === 'application/pdf' || ext === 'pdf') return 'pdf'
  if (mime.startsWith('image/') || ['png', 'jpg', 'jpeg', 'gif', 'webp'].includes(ext)) return 'image'
  if (mime.startsWith('text/') || ['txt', 'csv', 'md'].includes(ext)) return 'text'
  return 'none'
}

export default function FormPreview({ item, onClose, onDownload }: { item: FormDocument; onClose: () => void; onDownload: () => void }) {
  const [preview, setPreview] = useState<Preview>({ kind: 'loading' })

  useEffect(() => {
    const kind = kindOf(item)
    let objectUrl = ''
    let cancelled = false
    const show = (next: Preview) => { if (!cancelled) setPreview(next) }
    if (kind === 'none') show({ kind: 'none' })
    else if (!item.fileData) show({ kind: 'text', text: SAMPLE(item) })
    else fetch(item.fileData).then(async response => {
      if (kind === 'text') return show({ kind: 'text', text: await response.text() })
      // data: 주소를 직접 iframe에 넣으면 막히는 브라우저가 있어 Blob 주소로 바꿉니다.
      objectUrl = URL.createObjectURL(await response.blob())
      show({ kind, url: objectUrl })
    }).catch(() => show({ kind: 'none' }))
    return () => { cancelled = true; if (objectUrl) URL.revokeObjectURL(objectUrl) }
  }, [item])

  return <UnitModal title={`${item.title} 미리보기`} onClose={onClose}
    extraActions={<button type="button" onClick={onDownload}>다운로드</button>}>
    <div className="unit-preview">
      {preview.kind === 'loading' && <p className="unit-empty" role="status">불러오는 중…</p>}
      {preview.kind === 'pdf' && <iframe title={`${item.title} 미리보기`} src={preview.url} />}
      {preview.kind === 'image' && <img src={preview.url} alt={`${item.title} 미리보기`} />}
      {preview.kind === 'text' && <pre>{preview.text}</pre>}
      {preview.kind === 'none' && <p className="unit-empty">이 형식({extensionOf(item.fileName).toUpperCase() || '알 수 없음'})은 브라우저에서 미리 볼 수 없습니다.<br />다운로드해서 확인해 주세요.</p>}
    </div>
  </UnitModal>
}
