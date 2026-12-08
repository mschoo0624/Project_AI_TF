import { useEffect, useState } from 'react'
import { errorText, workLogPdf } from './api'

export default function WorkLogPdfView({ path, filename }: { path: string; filename: string }) {
  const [result, setResult] = useState({ path: '', url: '', error: '' })
  const url = result.path === path ? result.url : ''
  const error = result.path === path ? result.error : ''
  useEffect(() => {
    const controller = new AbortController()
    let objectUrl = ''
    workLogPdf(path, controller.signal).then(blob => {
      if (controller.signal.aborted) return
      objectUrl = URL.createObjectURL(blob)
      setResult({ path, url: objectUrl, error: '' })
    }).catch(cause => {
      if (!controller.signal.aborted) setResult({ path, url: '', error: errorText(cause) })
    })
    return () => { controller.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl) }
  }, [path])
  return <div className="worklog-pdf-view">
    {error ? <p className="worklog-error" role="alert">{error}</p>
      : !url ? <p className="worklog-message">PDF를 불러오는 중입니다…</p>
        : <><div className="worklog-pdf-actions"><a className="worklog-btn" href={url} download={filename}>PDF 다운로드</a></div>
          <iframe title={filename} className="worklog-pdf" src={`${url}#view=Fit`} /></>}
  </div>
}
