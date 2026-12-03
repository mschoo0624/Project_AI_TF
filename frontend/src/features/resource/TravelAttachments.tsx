import { useRef, useState } from 'react'
import { FILE_ACCEPT, downloadAttachment, messageOf, travelPermissions, travelRequest, uploadAttachment } from './travelApi'
import type { TravelRecord } from './travelApi'

/** 현황표의 첨부파일 칸. 새 파일은 그 줄의 최신 기록에 붙입니다. */
export function AttachmentCell({ record, onChanged }: { record: TravelRecord; onChanged: () => void }) {
  const input = useRef<HTMLInputElement>(null)
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const { edit } = travelPermissions()
  // 백엔드를 재시작하기 전의 응답에는 첨부 목록이 없습니다.
  const files = record.attachments ?? []

  const run = async (action: () => Promise<void>) => {
    setWorking(true); setError('')
    try {
      await action()
    } catch (reason) {
      setError(messageOf(reason))
    } finally {
      setWorking(false)
    }
  }
  const upload = (files: File[]) => run(async () => {
    let saved = 0
    try {
      for (const file of files) { await uploadAttachment(record.id, file); saved += 1 }
    } finally {
      // 중간에 실패해도 이미 저장한 파일은 보여줍니다.
      if (saved) onChanged()
    }
  })

  return <div className="trv-files">
    {files.length > 0 && <ul>{files.map(item => <li key={item.id}>
      <button type="button" className="trv-file" title={`${item.filename} 내려받기`} disabled={working}
        onClick={() => void run(() => downloadAttachment(item))}>{item.filename}</button>
      {edit && <button type="button" className="trv-file-delete" aria-label={`${item.filename} 삭제`} disabled={working}
        onClick={() => {
          if (window.confirm(`'${item.filename}' 파일을 삭제할까요? 삭제하면 되돌릴 수 없습니다.`)) {
            void run(async () => { await travelRequest(`/attachments/${item.id}`, 'DELETE'); onChanged() })
          }
        }}>×</button>}
    </li>)}</ul>}
    {edit ? <>
      <input ref={input} type="file" multiple hidden accept={FILE_ACCEPT} onChange={event => {
        const files = Array.from(event.target.files ?? [])
        event.target.value = ''
        if (files.length) void upload(files)
      }} />
      <button type="button" className="trv-button" disabled={working} title="PDF, 이미지, 한글, 워드, 엑셀 (10MB 이하)"
        onClick={() => input.current?.click()}>{working ? '처리 중…' : '+ 파일'}</button>
    </> : !files.length && <small>없음</small>}
    {error && <p className="trv-error" role="alert">{error}</p>}
  </div>
}
