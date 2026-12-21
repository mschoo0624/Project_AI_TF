import { useCallback, useEffect, useRef, useState } from 'react'
import { errorMessage, ProsecutionHttpError, prosecutionFileRequest, prosecutionPdfRequest, prosecutionRequest } from './api'
import { attachmentFilename, attachmentLimitError, attachmentSaveBody, attachmentSignature, reconcileAttachments } from './attachments'
import type { AttachmentDownload, AttachmentSaveResult, ProsecutionAttachment, SavedAttachment } from './attachments'
import type { DraftFields } from './types'

const storedAttachmentPath = (documentId: string, attachmentId: string) =>
  `/prosecution-documents/${encodeURIComponent(documentId)}/attachments/${encodeURIComponent(attachmentId)}`

export default function useProsecutionAttachments() {
  const [items, setItems] = useState<ProsecutionAttachment[]>([])
  const [baseline, setBaseline] = useState('[]')
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [loadError, setLoadError] = useState(false)
  const [downloadingId, setDownloadingId] = useState('')
  const current = useRef<ProsecutionAttachment[]>([])
  const documentId = useRef('')
  const session = useRef(0)
  const controllers = useRef(new Set<AbortController>())
  const operations = useRef(new Set<symbol>())
  const pendingCards = useRef(new Map<string, Promise<void>>())
  const cachedCards = useRef(new Map<string, ProsecutionAttachment>())
  const cachedFiles = useRef(new Map<string, Blob>())
  const fileReads = useRef(new Map<AbortController, string>())
  const initialCards = useRef(new Set<string>())
  const downloadUrls = useRef(new Map<string, number>())

  const replace = useCallback((next: ProsecutionAttachment[]) => {
    current.current = next
    setItems(next)
  }, [])

  const cancelRequests = useCallback(() => {
    session.current += 1
    controllers.current.forEach(controller => controller.abort())
    controllers.current.clear()
    fileReads.current.clear()
    cachedFiles.current.clear()
    operations.current.clear()
    pendingCards.current.clear()
    downloadUrls.current.forEach((timer, url) => {
      window.clearTimeout(timer)
      URL.revokeObjectURL(url)
    })
    downloadUrls.current.clear()
  }, [])

  useEffect(() => () => cancelRequests(), [cancelRequests])

  const reset = useCallback(() => {
    cancelRequests()
    documentId.current = ''
    cachedCards.current.clear()
    initialCards.current.clear()
    replace([])
    setBaseline('[]')
    setLoading(false)
    setBusy(false)
    setError('')
    setLoadError(false)
    setDownloadingId('')
  }, [cancelRequests, replace])

  const open = useCallback(async (id: string) => {
    reset()
    documentId.current = id
    const activeSession = session.current
    const controller = new AbortController()
    controllers.current.add(controller)
    setLoading(true)
    try {
      const data = await prosecutionRequest<SavedAttachment[]>(`/prosecution-documents/${encodeURIComponent(id)}/attachments`, { signal: controller.signal })
      if (controller.signal.aborted || session.current !== activeSession) return
      const next = data.map(item => ({ ...item, persistedId: item.id }))
      replace(next)
      setBaseline(attachmentSignature(next))
    } catch (cause) {
      if (controller.signal.aborted || session.current !== activeSession) return
      setError(errorMessage(cause))
      setLoadError(true)
      throw cause
    } finally {
      controllers.current.delete(controller)
      if (session.current === activeSession) setLoading(false)
    }
  }, [replace, reset])

  const ensureFormationCard = useCallback((personId: string, name: string): Promise<void> => {
    if (!personId || current.current.some(item => item.personId === personId)) return Promise.resolve()
    const pending = pendingCards.current.get(personId)
    if (pending) return pending
    const cached = cachedCards.current.get(personId)
    if (cached) {
      const limit = attachmentLimitError(current.current, [cached])
      if (limit) { setError(limit); return Promise.reject(new Error(limit)) }
      replace([...current.current, cached])
      setError('')
      return Promise.resolve()
    }
    const activeSession = session.current
    const controller = new AbortController()
    const operation = Symbol('formation-card')
    controllers.current.add(controller)
    operations.current.add(operation)
    setBusy(true)
    setError('')
    const request = (async () => {
      try {
        const blob = await prosecutionPdfRequest(`/reservists/${encodeURIComponent(personId)}/formation-card.pdf`, { signal: controller.signal })
        if (controller.signal.aborted || session.current !== activeSession) return
        const item: ProsecutionAttachment = {
          id: crypto.randomUUID(), kind: 'formation_card', personId, blob, size: blob.size,
          filename: attachmentFilename(`예비군 편성카드_${name || personId}_${personId}.pdf`), content_type: blob.type || 'application/pdf',
        }
        const limit = attachmentLimitError(current.current, [item])
        if (limit) throw new Error(limit)
        cachedCards.current.set(personId, item)
        replace([...current.current, item])
      } catch (cause) {
        if (controller.signal.aborted || session.current !== activeSession) return
        setError(errorMessage(cause))
        throw cause
      } finally {
        controllers.current.delete(controller)
        operations.current.delete(operation)
        if (session.current === activeSession) {
          pendingCards.current.delete(personId)
          setBusy(operations.current.size > 0)
        }
      }
    })()
    pendingCards.current.set(personId, request)
    return request
  }, [replace])

  const ensureInitialFormationCard = useCallback((personId: string, name: string): Promise<void> => {
    if (!personId || initialCards.current.has(personId)) return Promise.resolve()
    initialCards.current.add(personId)
    return ensureFormationCard(personId, name)
  }, [ensureFormationCard])

  const addFiles = useCallback((files: File[]) => {
    if (!files.length || operations.current.size) return
    const additions: ProsecutionAttachment[] = files.map(file => ({
      id: crypto.randomUUID(), filename: attachmentFilename(file.name), kind: 'manual',
      content_type: file.type || 'application/octet-stream', size: file.size, blob: file,
    }))
    const limit = attachmentLimitError(current.current, additions)
    if (limit) { setError(limit); return }
    replace([...current.current, ...additions])
    setError('')
  }, [replace])

  const remove = useCallback((id: string) => {
    if (operations.current.size) return
    for (const [controller, fileId] of fileReads.current) if (fileId === id) controller.abort()
    const item = current.current.find(value => value.id === id)
    if (item?.persistedId) cachedFiles.current.delete(storedAttachmentPath(documentId.current, item.persistedId))
    replace(current.current.filter(item => item.id !== id))
    setError('')
  }, [replace])

  const readBlob = useCallback(async (item: ProsecutionAttachment, signal: AbortSignal): Promise<Blob> => {
    if (signal.aborted) throw new DOMException('다운로드가 취소되었습니다.', 'AbortError')
    if (item.blob) return item.blob
    if (!documentId.current || !item.persistedId) throw new Error(`‘${item.filename}’ 파일을 찾을 수 없습니다.`)
    const path = storedAttachmentPath(documentId.current, item.persistedId)
    const cached = cachedFiles.current.get(path)
    if (cached) return cached
    const activeSession = session.current
    const blob = await prosecutionFileRequest(path, { signal })
    if (signal.aborted || session.current !== activeSession) throw new DOMException('다운로드가 취소되었습니다.', 'AbortError')
    // Persisted attachment IDs retain their original bytes within this document session.
    if (current.current.some(value => value.id === item.id && value.persistedId === item.persistedId)) cachedFiles.current.set(path, blob)
    return blob
  }, [])

  const readFile = useCallback(async (id: string, signal: AbortSignal): Promise<Blob> => {
    signal.throwIfAborted()
    const item = current.current.find(value => value.id === id)
    if (!item) throw new Error('첨부자료를 찾을 수 없습니다. 목록을 확인해 주세요.')
    const activeSession = session.current
    const controller = new AbortController()
    const abort = () => controller.abort()
    signal.addEventListener('abort', abort, { once: true })
    controllers.current.add(controller)
    fileReads.current.set(controller, id)
    try {
      const blob = await readBlob(item, controller.signal)
      if (controller.signal.aborted || session.current !== activeSession || !current.current.some(value => value.id === id)) {
        throw new DOMException('첨부자료 열람이 취소되었습니다.', 'AbortError')
      }
      return blob
    } finally {
      signal.removeEventListener('abort', abort)
      controllers.current.delete(controller)
      fileReads.current.delete(controller)
    }
  }, [readBlob])

  const download = useCallback(async (id: string) => {
    const item = current.current.find(value => value.id === id)
    if (!item) return
    const activeSession = session.current
    const controller = new AbortController()
    controllers.current.add(controller)
    setDownloadingId(id)
    setError('')
    try {
      const blob = await readBlob(item, controller.signal)
      if (controller.signal.aborted || session.current !== activeSession) return
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = item.filename
      document.body.append(link)
      link.click()
      link.remove()
      downloadUrls.current.set(url, window.setTimeout(() => {
        URL.revokeObjectURL(url)
        downloadUrls.current.delete(url)
      }, 1000))
    } catch (cause) {
      if (!controller.signal.aborted && session.current === activeSession) setError(errorMessage(cause))
    } finally {
      controllers.current.delete(controller)
      if (session.current === activeSession) setDownloadingId('')
    }
  }, [readBlob])

  const blobsForBundle = useCallback(async (signal: AbortSignal): Promise<AttachmentDownload[]> => {
    const activeSession = session.current
    const result = await Promise.all(current.current.map(async item => ({ filename: item.filename, blob: await readBlob(item, signal) })))
    if (signal.aborted || session.current !== activeSession) throw new DOMException('다운로드가 취소되었습니다.', 'AbortError')
    return result
  }, [readBlob])

  const save = useCallback(async (id: string, version: number, expectedFields?: DraftFields): Promise<AttachmentSaveResult> => {
    if (operations.current.size) throw new Error('증거자료 처리가 끝난 뒤 저장하세요.')
    const activeSession = session.current
    const controller = new AbortController()
    const operation = Symbol('save')
    let snapshot = [...current.current]
    const expectedBody = expectedFields ? { ...expectedFields } : null
    const path = `/prosecution-documents/${encodeURIComponent(id)}`
    let submitted = false
    controllers.current.add(controller)
    operations.current.add(operation)
    setBusy(true)
    setError('')
    const accept = (result: AttachmentSaveResult) => {
      if (controller.signal.aborted || session.current !== activeSession) throw new DOMException('저장이 취소되었습니다.', 'AbortError')
      const next = reconcileAttachments(snapshot, result.attachments)
      documentId.current = id
      replace(next)
      setBaseline(attachmentSignature(next))
      for (const [personId, item] of cachedCards.current) {
        if (!next.some(value => value.id === item.id)) cachedCards.current.set(personId, { ...item, persistedId: undefined })
      }
      for (const item of next) if (item.personId) cachedCards.current.set(item.personId, item)
      return result
    }
    const recover = async (): Promise<AttachmentSaveResult | null> => {
      if (!submitted || !expectedBody || controller.signal.aborted || session.current !== activeSession) return null
      const options = { signal: controller.signal, cache: 'no-store' as const }
      const matchesDocument = (document: { fields: DraftFields; version: number }) => document.version === version + 1
        && Object.keys(document.fields).length === Object.keys(expectedBody).length
        && Object.keys(expectedBody).every(key => document.fields[key] === expectedBody[key])
      const [document, metadata] = await Promise.all([
        prosecutionRequest<{ fields: DraftFields; version: number }>(path, options),
        prosecutionRequest<SavedAttachment[]>(`${path}/attachments`, options),
      ])
      if (!matchesDocument(document)) return null
      const matched = reconcileAttachments(snapshot, metadata)
      for (let index = 0; index < snapshot.length; index += 1) {
        const original = snapshot[index]
        const stored = matched[index]
        if (!original.blob || original.blob.size !== original.size || !stored.persistedId
          || stored.filename !== original.filename || stored.kind !== original.kind || stored.size !== original.size) return null
        const serverBlob = await prosecutionFileRequest(`${path}/attachments/${encodeURIComponent(stored.persistedId)}`, options)
        if (serverBlob.size !== original.blob.size) return null
        const [expected, actual] = await Promise.all([original.blob.arrayBuffer(), serverBlob.arrayBuffer()])
        const bytes = new Uint8Array(expected)
        const storedBytes = new Uint8Array(actual)
        if (!bytes.every((value, offset) => value === storedBytes[offset])) return null
      }
      // Verify again after reading the files so a concurrent edit cannot pass a mixed snapshot.
      const confirmed = await prosecutionRequest<{ fields: DraftFields; version: number }>(path, options)
      return matchesDocument(confirmed) ? { attachments: metadata, version: confirmed.version } : null
    }
    try {
      if (expectedBody) {
        // Retained IDs are immutable, but retain the original bytes as well so lost-response
        // recovery verifies every attachment against the pre-save snapshot.
        snapshot = await Promise.all(snapshot.map(async item => ({ ...item, blob: await readBlob(item, controller.signal) })))
      }
      if (controller.signal.aborted || session.current !== activeSession) throw new DOMException('저장이 취소되었습니다.', 'AbortError')
      const body = attachmentSaveBody(snapshot, version)
      submitted = true
      const result = await prosecutionRequest<AttachmentSaveResult>(`${path}/attachments`, {
        method: 'PUT', body, signal: controller.signal,
      })
      return accept(result)
    } catch (cause) {
      const rejected = cause instanceof ProsecutionHttpError && cause.status >= 400 && cause.status < 500
      if (!rejected) {
        try {
          const recovered = await recover()
          if (recovered) return accept(recovered)
        } catch { /* Keep the original failure if any recovery evidence is unavailable. */ }
      }
      if (!controller.signal.aborted && session.current === activeSession) setError(errorMessage(cause))
      throw cause
    } finally {
      controllers.current.delete(controller)
      operations.current.delete(operation)
      if (session.current === activeSession) setBusy(operations.current.size > 0)
    }
  }, [readBlob, replace])

  return {
    items, dirty: attachmentSignature(items) !== baseline,
    loading, busy, error, loadError, downloadingId, ready: !loading && !busy && !loadError,
    reset, open, ensureFormationCard, ensureInitialFormationCard, addFiles, remove, readFile, download, blobsForBundle, save,
    retryOpen: () => documentId.current ? open(documentId.current) : Promise.resolve(),
  }
}

export type ProsecutionAttachmentsState = ReturnType<typeof useProsecutionAttachments>
