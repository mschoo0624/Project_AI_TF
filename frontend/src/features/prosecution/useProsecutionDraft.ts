import { useEffect, useRef, useState } from 'react'
import { errorMessage, jsonBody, prosecutionRequest } from './api'
import { applySources, createBlankDraft, draftSizeError, fieldsEqual, isLinkedField, reconcileAuthoritativeFields, sameTraining, updateDraftFields } from './draft'
import type { DraftFields, DraftSources, SavedDocument, Training } from './types'

export default function useProsecutionDraft(revision: number) {
  const [personId, setPersonId] = useState('')
  const [sourceResult, setSourceResult] = useState<{ key: string; data: DraftSources | null; error: string } | null>(null)
  const [selected, setSelected] = useState<number[]>([])
  const [form, setForm] = useState<DraftFields>(createBlankDraft)
  const [previewFields, setPreviewFields] = useState<DraftFields | null>(null)
  const [draftRecords, setDraftRecords] = useState<Training[]>([])
  const [saved, setSaved] = useState<SavedDocument | null>(null)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [notice, setNotice] = useState('')
  const [retryRevision, setRetryRevision] = useState(0)
  const sourceKey = JSON.stringify([personId, revision, retryRevision])
  const currentSource = sourceResult?.key === sourceKey ? sourceResult : null
  const sources = currentSource?.data ?? null
  const loading = Boolean(personId && !currentSource)
  const detailError = currentSource?.error ?? ''
  const [showTemplate, setShowTemplate] = useState(false)
  const [savedListOpen, setSavedListOpen] = useState(false)
  const [printDocument, setPrintDocument] = useState<SavedDocument | null>(null)
  const clientId = useRef('')
  const appliedInputs = useRef<{ sources: DraftSources; selected: number[] } | null>(null)
  const saveInFlight = useRef(false)
  const generated = Boolean(form.military_number)
  const dirty = generated && (!saved || !fieldsEqual(form, saved.fields))
  const limitError = saved ? '' : draftSizeError(form, draftRecords)
  const canPreview = generated && !saving && !limitError && Boolean(saved || !loading)
  const canSave = generated && !saving && !limitError && Boolean(saved || (!loading && sources?.is_target && draftRecords.length))

  useEffect(() => {
    if (!dirty && !saving) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    const beforePageChange = (event: Event) => {
      if (saving) {
        event.preventDefault()
        setNotice('저장이 끝난 뒤 페이지를 이동하세요.')
      } else if (!window.confirm('저장하지 않은 고발장 변경사항이 있습니다. 변경사항을 버리고 이동하시겠습니까?')) {
        event.preventDefault()
      }
    }
    window.addEventListener('beforeunload', warn)
    window.addEventListener('app-before-page-change', beforePageChange)
    return () => {
      window.removeEventListener('beforeunload', warn)
      window.removeEventListener('app-before-page-change', beforePageChange)
    }
  }, [dirty, saving])

  useEffect(() => {
    if (!personId) return
    const controller = new AbortController()
    prosecutionRequest<DraftSources>(`/reservists/${encodeURIComponent(personId)}/prosecution-draft`, { signal: controller.signal })
      .then(data => {
        if (controller.signal.aborted) return
        setSourceResult({ key: sourceKey, data, error: '' })
        setSelected(current => clientId.current
          ? current.filter(id => data.records.some(record => record.id === id))
          : data.records.map(record => record.id))
      })
      .catch(cause => {
        if (!controller.signal.aborted) setSourceResult({ key: sourceKey, data: null, error: errorMessage(cause) })
      })
    return () => controller.abort()
  }, [personId, sourceKey])

  useEffect(() => {
    if (!sources || saved || saving || sources.person.military_number !== personId) return
    if (appliedInputs.current?.sources === sources && appliedInputs.current.selected === selected) return
    appliedInputs.current = { sources, selected }
    const records = sources.records.filter(record => selected.includes(record.id))
    setForm(current => applySources(current, sources, records))
    setDraftRecords(records)
    if (!clientId.current) clientId.current = crypto.randomUUID()
  }, [sources, selected, personId, saved, saving])

  const discard = () => !dirty || window.confirm('저장하지 않은 변경사항이 있습니다. 변경사항을 버리고 계속하시겠습니까?')

  const selectPerson = (id: string) => {
    if (saveInFlight.current) return false
    if (id && !saved && id === personId) return true
    if (!discard()) return false
    setForm(createBlankDraft())
    setPreviewFields(null)
    setSaved(null)
    setDraftRecords([])
    setSelected([])
    setSourceResult(null)
    setSaveError('')
    setNotice('')
    setShowTemplate(false)
    clientId.current = ''
    setPersonId(id)
    if (id && id === personId) setRetryRevision(value => value + 1)
    return true
  }

  const changeField = (key: string, value: string) => {
    if (saveInFlight.current || isLinkedField(key, sources, Boolean(saved))) return
    setNotice('')
    setForm(current => updateDraftFields(current, { [key]: key === 'birth_digits' ? value.replace(/\D/g, '').slice(0, 6) : value }))
  }

  const toggleTraining = (id: number, checked: boolean) => {
    setNotice('')
    setSaveError('')
    setSelected(current => checked ? [...current, id] : current.filter(value => value !== id))
  }

  const createPreview = () => {
    if (!canPreview || saveInFlight.current) return
    setPreviewFields({ ...form })
    setShowTemplate(false)
  }

  const acceptSaved = (document: SavedDocument, message: string, printAfter: boolean) => {
    setSaved(document)
    setForm(current => reconcileAuthoritativeFields(current, document.fields))
    setDraftRecords(document.training_snapshot)
    setNotice(message)
    if (printAfter) setPrintDocument(document)
  }

  const save = async (printAfter = false) => {
    if (!canSave || saveInFlight.current) return
    if (saved && !dirty) {
      if (printAfter) setPrintDocument(saved)
      return
    }
    saveInFlight.current = true
    setSaving(true)
    setSaveError('')
    setNotice('')
    try {
      const document = saved
        ? await prosecutionRequest<SavedDocument>(`/prosecution-documents/${saved.id}`, jsonBody('PUT', { fields: form, version: saved.version }))
        : await prosecutionRequest<SavedDocument>('/prosecution-documents', jsonBody('POST', {
          id: clientId.current, person_id: form.military_number, fields: form,
          training_record_ids: draftRecords.map(record => record.id), training_snapshot: draftRecords,
        }))
      acceptSaved(document, '고발장을 저장했습니다.', printAfter)
    } catch (cause) {
      // A failed response can still represent a committed save; recover without mixing training snapshots.
      try {
        const recovered = await prosecutionRequest<SavedDocument>(`/prosecution-documents/${saved?.id ?? clientId.current}`)
        const sameRecords = sameTraining(draftRecords, recovered.training_snapshot)
        if (fieldsEqual(reconcileAuthoritativeFields(form, recovered.fields), recovered.fields) && sameRecords) {
          acceptSaved(recovered, '서버에 저장된 내용을 확인했습니다.', printAfter)
          return
        }
        if (!saved && recovered.person_id === form.military_number) {
          if (!sameRecords) {
            clientId.current = crypto.randomUUID()
            setSaveError('이전 훈련 선택으로 저장된 고발장이 확인되었습니다. 현재 선택은 새 고발장으로 유지했으니 다시 저장하세요.')
          } else {
            acceptSaved(recovered, '', false)
            setSaveError('최초 저장은 완료되었습니다. 화면의 수정 내용은 유지했으니 다시 저장하세요.')
          }
          return
        }
      } catch { /* Show the original failure if recovery also fails. */ }
      setSaveError(errorMessage(cause))
    } finally {
      saveInFlight.current = false
      setSaving(false)
    }
  }

  const openSaved = async (id: string) => {
    if (!discard()) return
    const document = await prosecutionRequest<SavedDocument>(`/prosecution-documents/${id}`)
    setSaved(document)
    setForm({ ...createBlankDraft(), ...document.fields })
    setPreviewFields(null)
    setDraftRecords(document.training_snapshot)
    setShowTemplate(false)
    setSaveError('')
    setNotice('저장된 고발장을 불러왔습니다.')
    setSavedListOpen(false)
  }

  const printSaved = async (id: string) => {
    const document = await prosecutionRequest<SavedDocument>(`/prosecution-documents/${id}`)
    setSavedListOpen(false)
    setPrintDocument(document)
  }

  return {
    sources, selected, form, draftRecords, saved, generated, dirty,
    saving, loading, detailError, saveError, limitError, notice, canSave, canPreview,
    previewFields, createPreview,
    showTemplate, savedListOpen, printDocument,
    selectPerson, changeField, toggleTraining, save, openSaved, printSaved,
    reload: () => setRetryRevision(value => value + 1),
    toggleTemplate: () => setShowTemplate(value => !value),
    setSavedListOpen,
    closePrint: () => setPrintDocument(null),
  }
}

export type ProsecutionDraftState = ReturnType<typeof useProsecutionDraft>
