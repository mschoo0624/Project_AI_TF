import { useEffect, useMemo, useRef, useState } from 'react'
import { errorMessage, prosecutionRequest } from './api'
import { setUnsavedWork } from '../auth/unsavedWork'
import type { SavedDocument, SavedDocumentSummary } from './types'
import useProsecutionAttachments from './useProsecutionAttachments'

export default function useSavedProsecutionDocuments(active: boolean, revision: number, focusId = '') {
  const [items, setItems] = useState<SavedDocumentSummary[]>([])
  const [selection, setSelection] = useState({ id: '', focusId: '' })
  const [detail, setDetail] = useState<SavedDocument | null>(null)
  const [finishedList, setFinishedList] = useState<object | null>(null)
  const [failedDetail, setFailedDetail] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [detailRevision, setDetailRevision] = useState(0)
  const attachments = useProsecutionAttachments()
  const { reset, open } = attachments
  const inFlight = useRef(false)
  const live = useRef(true)
  if (focusId && selection.focusId !== focusId) {
    // A newly saved document can be selected without disturbing another
    // document's pending attachment edits.
    setSelection({ id: attachments.dirty ? selection.id : focusId, focusId })
  }
  const selectedId = selection.id
  const selectedIdRef = useRef(selectedId)
  const document = detail?.id === selectedId ? detail : null
  const listRequest = useMemo(() => active ? { revision, refresh } : null, [active, revision, refresh])
  const detailKey = JSON.stringify([selectedId, detailRevision])
  const loading = Boolean(listRequest && finishedList !== listRequest)
  const opening = Boolean(active && selectedId && !document && failedDetail !== detailKey)

  useEffect(() => {
    live.current = true
    return () => { live.current = false }
  }, [])
  useEffect(() => { selectedIdRef.current = selectedId }, [selectedId])
  useEffect(() => {
    if (!listRequest) return
    const controller = new AbortController()
    prosecutionRequest<SavedDocumentSummary[]>('/prosecution-documents', { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setItems(data) })
      .catch(cause => { if (!controller.signal.aborted) setError(errorMessage(cause)) })
      .finally(() => { if (!controller.signal.aborted) setFinishedList(listRequest) })
    return () => controller.abort()
  }, [listRequest])
  useEffect(() => {
    if (!active || !selectedId || detail?.id === selectedId) return
    const controller = new AbortController()
    let completed = false
    void prosecutionRequest<SavedDocument>(`/prosecution-documents/${encodeURIComponent(selectedId)}`, { signal: controller.signal })
      .then(async data => {
        if (controller.signal.aborted) return
        try { await open(data.id) } catch { /* The attachment panel exposes its own retry. */ }
        completed = true
        if (!controller.signal.aborted) { setDetail(data); setError('') }
      })
      .catch(cause => { if (!controller.signal.aborted) { setError(errorMessage(cause)); setFailedDetail(detailKey) } })
      .finally(() => { completed = true })
    return () => { controller.abort(); if (!completed) reset() }
  }, [active, selectedId, detail?.id, detailKey, open, reset])
  useEffect(() => {
    if (!attachments.dirty && !busy) return
    setUnsavedWork('prosecution-saved-attachments', '저장된 고발장의 첨부 변경사항')
    const unload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    const leave = (event: Event) => {
      if (inFlight.current || !window.confirm('저장하지 않은 고발장 첨부 변경을 버리고 이동하시겠습니까?')) event.preventDefault()
    }
    window.addEventListener('beforeunload', unload)
    window.addEventListener('app-before-page-change', leave)
    return () => {
      setUnsavedWork('prosecution-saved-attachments', null)
      window.removeEventListener('beforeunload', unload)
      window.removeEventListener('app-before-page-change', leave)
    }
  }, [attachments.dirty, busy])

  const select = (id: string) => {
    if (inFlight.current || id === selectedId) return
    if (attachments.dirty && !window.confirm('저장하지 않은 첨부 변경을 버리고 다른 고발장을 여시겠습니까?')) return
    reset(); setDetail(null); setSelection(current => ({ ...current, id })); setError(''); setNotice('')
  }
  const saveAttachments = async () => {
    if (!document || inFlight.current || !attachments.dirty || !attachments.ready) return
    inFlight.current = true; setBusy(true); setError(''); setNotice('')
    try {
      const result = await attachments.save(document.id, document.version, document.fields)
      if (!live.current) return
      setDetail({ ...document, version: result.version, updated_at: new Date().toISOString() })
      setNotice('첨부 변경사항을 저장했습니다.'); setRefresh(value => value + 1)
    } catch (cause) { if (live.current) setError(errorMessage(cause)) }
    finally { inFlight.current = false; if (live.current) setBusy(false) }
  }
  const remove = async (target: Pick<SavedDocumentSummary, 'id' | 'version'>): Promise<boolean> => {
    const { id, version } = target
    if (inFlight.current || (id === selectedId && !attachments.ready)) return false
    inFlight.current = true; setBusy(true); setError(''); setNotice('')
    try {
      await prosecutionRequest(`/prosecution-documents/${encodeURIComponent(id)}?version=${version}`, { method: 'DELETE' })
      if (!live.current) return true
      if (id === selectedIdRef.current) {
        reset(); setDetail(null); setSelection(current => ({ ...current, id: '' }))
      }
      setItems(current => current.filter(item => item.id !== id))
      setNotice('고발장과 첨부파일을 삭제했습니다.'); setRefresh(value => value + 1)
      return true
    } catch (cause) { if (live.current) setError(errorMessage(cause)); return false }
    finally { inFlight.current = false; if (live.current) setBusy(false) }
  }
  const reload = () => {
    if (inFlight.current) return
    if (attachments.dirty && !window.confirm('저장하지 않은 첨부 변경을 버리고 다시 불러오시겠습니까?')) return
    reset(); setDetail(null); setError(''); setNotice('')
    setRefresh(value => value + 1); setDetailRevision(value => value + 1)
  }
  return { items, selectedId, document, attachments, loading, opening, busy, error, notice, select, saveAttachments, remove, reload }
}
