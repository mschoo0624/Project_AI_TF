import { useEffect, useMemo, useState } from 'react'
import { errorMessage, jsonBody, prosecutionPdfRequest } from './api'
import type { DraftFields } from './types'

type PdfRequest = { path: string; fields?: DraftFields; revision: number }
type PdfState = { request: PdfRequest | null; url: string; blob: Blob | null; error: string }

export default function useProsecutionPdf(path: string | null, fields?: DraftFields) {
  const [revision, setRevision] = useState(0)
  const request = useMemo(() => path ? { path, fields, revision } : null, [path, fields, revision])
  const [state, setState] = useState<PdfState>({ request: null, url: '', blob: null, error: '' })

  useEffect(() => {
    if (!request) return
    const controller = new AbortController()
    let url = ''
    const timer = window.setTimeout(() => {
      void prosecutionPdfRequest(request.path, {
        ...(request.fields ? jsonBody('POST', { fields: request.fields }) : {}),
        signal: controller.signal,
      }).then(pdf => {
        if (controller.signal.aborted) return
        url = URL.createObjectURL(pdf)
        setState({ request, url, blob: pdf, error: '' })
      }).catch(cause => {
        if (!controller.signal.aborted) setState({ request, url: '', blob: null, error: errorMessage(cause) })
      })
    }, request.fields ? 300 : 0)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
      if (url) URL.revokeObjectURL(url)
    }
  }, [request])

  // Hide the previous document immediately when the requested values change.
  const current = state.request === request
  return {
    url: current ? state.url : '',
    blob: current ? state.blob : null,
    error: current ? state.error : '',
    loading: Boolean(request && (!current || (!state.url && !state.error))),
    reload: () => setRevision(value => value + 1),
  }
}
