import { useEffect, useState } from 'react'
import { errorText, workLogPdf, type WorkLogDigital } from './api'

type Props = { date: string; notes: string; digital: WorkLogDigital; eventId: number; version: number; refreshKey: number }

export default function WorkLogPreview({ date, notes, digital, eventId, version, refreshKey }: Props) {
  const requestKey = JSON.stringify([date, notes, digital, eventId, version, refreshKey])
  const [result, setResult] = useState({ key: '', url: '', error: '' })
  const { url } = result
  const loading = result.key !== requestKey
  const error = loading ? '' : result.error

  useEffect(() => {
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      workLogPdf(`/${date}/preview`, controller.signal, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ notes, digital, expected_event_id: eventId, expected_version: version }),
      }).then(blob => {
        if (!controller.signal.aborted) setResult({ key: requestKey, url: URL.createObjectURL(blob), error: '' })
      }).catch(cause => {
        if (!controller.signal.aborted) setResult({ key: requestKey, url: '', error: errorText(cause) })
      })
    }, 500)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [date, notes, digital, eventId, version, requestKey])

  useEffect(() => () => { if (url) URL.revokeObjectURL(url) }, [url])

  return <div className="worklog-live-preview" aria-busy={loading}>
    {error && <p className="worklog-error" role="alert">{error}</p>}
    {loading && <p className="worklog-preview-loading" role="status">PDF 미리보기를 갱신하는 중입니다…</p>}
    {!loading && url && <iframe src={`${url}#view=Fit`} title="업무일지 PDF 미리보기" className="worklog-pdf" />}
  </div>
}
