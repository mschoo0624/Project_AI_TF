import { useEffect, useRef, useState } from 'react'
import { errorMessage, jsonBody, ProsecutionHttpError, prosecutionRequest } from './api'
import { applyManualDefaults, applySources, complaintReason, createBlankDraft, draftSizeError, fieldsEqual, isLinkedField, manualTextDefaults, mergeAutomaticFields, reconcileAuthoritativeFields, sameTraining, suggestRepeat, updateDraftFields } from './draft'
import type { DraftFields, DraftSources, SavedDocument, Training } from './types'
import useProsecutionAttachments from './useProsecutionAttachments'
import { setUnsavedWork } from '../auth/unsavedWork'

function blankManual() {
  const parts = new Intl.DateTimeFormat('ko-KR', { timeZone: 'Asia/Seoul', year: 'numeric', month: 'numeric', day: 'numeric' }).formatToParts(new Date())
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find(item => item.type === type)?.value ?? ''
  const form = { ...createBlankDraft(), ...manualTextDefaults, date: `${part('year')}년 ${part('month')}월 ${part('day')}일` }
  return { ...form, reason: complaintReason(form) }
}

export default function useProsecutionDraft(revision: number, active = true) {
  const [mode, setMode] = useState<'manual' | 'linked'>('manual')
  const [personId, setPersonId] = useState('')
  const [sourceResult, setSourceResult] = useState<{ key: string; data: DraftSources | null; error: string } | null>(null)
  const [defaultsResult, setDefaultsResult] = useState<{ key: string; error: string } | null>(null)
  const [selected, setSelected] = useState<number[]>([])
  const [form, setForm] = useState<DraftFields>(blankManual)
  const [initialManualDate, setInitialManualDate] = useState(form.date)
  const [previewSession, setPreviewSession] = useState(0)
  const [draftRecords, setDraftRecords] = useState<Training[]>([])
  const [saved, setSaved] = useState<SavedDocument | null>(null)
  const [saving, setSaving] = useState(false)
  const [opening, setOpening] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [notice, setNotice] = useState('')
  const [retryRevision, setRetryRevision] = useState(0)
  const [showTemplate, setShowTemplate] = useState(false)
  const [savedListOpen, setSavedListOpen] = useState(false)
  const [printDocument, setPrintDocument] = useState<SavedDocument | null>(null)
  const attachments = useProsecutionAttachments()
  const clientId = useRef('')
  const appliedInputs = useRef<{ sources: DraftSources; selected: number[] } | null>(null)
  const automaticFields = useRef<DraftFields | null>(null)
  const automaticRecords = useRef<Training[]>([])
  const saveInFlight = useRef(false)
  const identityRequest = useRef<AbortController | null>(null)
  const sourceKey = JSON.stringify([personId, revision, retryRevision])
  const defaultsKey = JSON.stringify([mode, form.military_number, retryRevision, previewSession, saved?.id])
  const currentSource = sourceResult?.key === sourceKey ? sourceResult : null
  const sources = mode === 'linked' ? currentSource?.data ?? null : null
  const defaultsCurrent = defaultsResult?.key === defaultsKey
  const needsDefaults = mode === 'manual' && !saved
  const loading = needsDefaults ? !defaultsCurrent : !saved && mode === 'linked' && Boolean(personId && !currentSource)
  const detailError = needsDefaults ? (defaultsCurrent ? defaultsResult.error : '') : !saved && mode === 'linked' ? currentSource?.error ?? '' : ''
  const generated = mode === 'manual' || Boolean(form.military_number)
  const hasManualContent = form.date !== initialManualDate || Object.entries(form).some(([key, value]) => {
    if (isLinkedField(key, true) || key === 'date') return false
    if (['repeat', 'repeat_source'].includes(key) && form.repeat_source !== 'manual') return false
    if (key === 'reason') return value !== complaintReason(form)
    if (key in manualTextDefaults) return value !== manualTextDefaults[key as keyof typeof manualTextDefaults]
    return Boolean(value.trim())
  })
  const bodyDirty = !saved && (mode === 'linked' ? generated : hasManualContent)
  const dirty = bodyDirty || attachments.dirty
  const limitError = draftSizeError(form, draftRecords)
  const canPreview = generated && !saving && !opening && !loading && !detailError && !limitError
  const canSave = canPreview && attachments.ready && (Boolean(saved) || (mode === 'manual'
    ? Boolean(hasManualContent || attachments.items.length) : Boolean(sources?.is_target && draftRecords.length)))

  useEffect(() => {
    if (!active || mode !== 'manual') return
    if (saved && !needsDefaults) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      prosecutionRequest<{ fields: DraftFields }>('/prosecution-documents/defaults?military_number=' + encodeURIComponent(form.military_number), { signal: controller.signal })
        .then(data => {
          if (controller.signal.aborted) return
          setForm(current => saved ? { ...current, ...suggestRepeat(current, data.fields.repeat) } : applyManualDefaults(current, data.fields))
          setDefaultsResult({ key: defaultsKey, error: '' })
        })
        .catch(cause => { if (!controller.signal.aborted) setDefaultsResult({ key: defaultsKey, error: errorMessage(cause) }) })
    }, form.military_number ? 250 : 0)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [active, mode, saved, needsDefaults, form.military_number, defaultsKey])

  useEffect(() => {
    if (!dirty && !saving) return
    setUnsavedWork('prosecution', '작성 중인 고발장과 첨부파일')
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    const beforePageChange = (event: Event) => {
      if (saving) { event.preventDefault(); setNotice('저장이 끝난 뒤 페이지를 이동하세요.') }
      else if (!window.confirm('저장하지 않은 고발장 또는 첨부파일이 있습니다. 변경사항을 버리고 이동하시겠습니까?')) event.preventDefault()
    }
    window.addEventListener('beforeunload', warn)
    window.addEventListener('app-before-page-change', beforePageChange)
    return () => {
      setUnsavedWork('prosecution', null)
      window.removeEventListener('beforeunload', warn)
      window.removeEventListener('app-before-page-change', beforePageChange)
    }
  }, [dirty, saving])

  useEffect(() => () => identityRequest.current?.abort(), [])

  useEffect(() => {
    if (!active || !personId || mode !== 'linked' || saved) return
    const controller = new AbortController()
    prosecutionRequest<DraftSources>('/reservists/' + encodeURIComponent(personId) + '/prosecution-draft', { signal: controller.signal })
      .then(data => {
        if (controller.signal.aborted) return
        setSourceResult({ key: sourceKey, data, error: '' })
        setSelected(current => clientId.current ? current.filter(id => data.records.some(record => record.id === id)) : data.records.map(record => record.id))
      })
      .catch(cause => { if (!controller.signal.aborted) setSourceResult({ key: sourceKey, data: null, error: errorMessage(cause) }) })
    return () => controller.abort()
  }, [active, personId, mode, saved, sourceKey])

  useEffect(() => {
    if (!sources || saved || saving || sources.person.military_number !== personId) return
    if (appliedInputs.current?.sources === sources && appliedInputs.current.selected === selected) return
    appliedInputs.current = { sources, selected }
    const records = sources.records.filter(record => selected.includes(record.id))
    const next = applySources(createBlankDraft(), sources, records)
    const previous = automaticFields.current
    const previousRecords = automaticRecords.current
    setForm(current => mergeAutomaticFields(current, previous, next, records, previousRecords))
    automaticFields.current = next
    automaticRecords.current = records
    setDraftRecords(records)
    if (!clientId.current) clientId.current = crypto.randomUUID()
  }, [sources, selected, personId, saved, saving])

  const discard = () => !dirty || window.confirm('저장하지 않은 고발장 또는 첨부파일이 있습니다. 변경사항을 버리고 계속하시겠습니까?')
  const selectPerson = (id: string) => {
    if (saveInFlight.current || opening) return false
    if (id && !saved && id === personId) return true
    if (!discard()) return false
    attachments.reset()
    setMode(id ? 'linked' : 'manual')
    const nextForm = id ? createBlankDraft() : blankManual()
    setInitialManualDate(nextForm.date)
    setForm(nextForm)
    setPreviewSession(value => value + 1)
    setSaved(null); setDraftRecords([]); setSelected([]); setSourceResult(null); setDefaultsResult(null)
    setSaveError(''); setNotice(''); setShowTemplate(false)
    setPrintDocument(null); setSavedListOpen(false)
    clientId.current = ''
    automaticFields.current = null
    automaticRecords.current = []
    appliedInputs.current = null
    setPersonId(id)
    if (id && id === personId) setRetryRevision(value => value + 1)
    return true
  }

  const changeField = (key: string, value: string) => {
    if (saved || saveInFlight.current || opening || isLinkedField(key, mode === 'manual')) return
    setNotice('')
    setForm(current => {
      const next = updateDraftFields(current, {
        [key]: key === 'birth_digits' ? value.replace(/\D/g, '').slice(0, 6) : value,
      }, draftRecords)
      return next
    })
  }
  const toggleTraining = (id: number, checked: boolean) => {
    if (saved || saveInFlight.current || opening) return
    setNotice(''); setSaveError('')
    setSelected(current => checked ? [...current, id] : current.filter(value => value !== id))
  }
  const selectManualPerson = async (id: string) => {
    if (mode !== 'manual' || saved || saveInFlight.current || opening) return
    if ((form.name || form.military_number) && !window.confirm('입력된 피고발인 인적사항을 선택한 등록 인원으로 바꾸시겠습니까?')) return
    const controller = new AbortController()
    identityRequest.current?.abort()
    identityRequest.current = controller
    setOpening(true)
    try {
      const data = await prosecutionRequest<DraftSources>(`/reservists/${encodeURIComponent(id)}/prosecution-draft`, { signal: controller.signal })
      if (controller.signal.aborted) return
      setForm(current => updateDraftFields(current, {
        name: data.person.name, military_number: data.person.military_number,
        rank: data.person.rank || '', reserve_unit: data.person.reserve_unit || '', address: data.person.address || '',
        birth_digits: '', phone: '', home_phone: '', work_phone: '',
      }))
      setNotice('등록 인원의 인적사항을 입력했습니다. 훈련 내용과 나머지 항목을 확인하세요.')
    } finally {
      if (!controller.signal.aborted) setOpening(false)
      if (identityRequest.current === controller) identityRequest.current = null
    }
  }
  const acceptSaved = (document: SavedDocument) => {
    setSaved(document)
    setForm(current => reconcileAuthoritativeFields(current, document.fields))
    setDraftRecords(document.training_snapshot)
  }

  const save = async (printAfter = false) => {
    if (!canSave || saveInFlight.current) return
    if (saved && !dirty) { if (printAfter) setPrintDocument(saved); return saved }
    saveInFlight.current = true
    setSaving(true); setSaveError(''); setNotice('')
    let committed = saved
    let bodyCommitted = false
    try {
      if (!saved) {
        if (!clientId.current) clientId.current = crypto.randomUUID()
        try {
          committed = await prosecutionRequest<SavedDocument>('/prosecution-documents', jsonBody('POST', {
              id: clientId.current, mode, person_id: mode === 'linked' ? personId : null, fields: form,
              training_record_ids: draftRecords.map(record => record.id), training_snapshot: draftRecords,
            }))
        } catch (cause) {
          if (cause instanceof ProsecutionHttpError && cause.status < 500) {
            // A previous creation may have committed before the user edited and retried.
            // Adopt it for explicit review, but never write attachments over a conflict.
            if (!saved && cause.status === 409) {
              const existing = await prosecutionRequest<SavedDocument>('/prosecution-documents/' + clientId.current).catch(() => null)
              if (existing?.version === 1 && existing.mode === mode && existing.person_id === (mode === 'linked' ? personId : null)) {
                if (sameTraining(draftRecords, existing.training_snapshot)) {
                  clientId.current = crypto.randomUUID()
                  setSaveError('이전 저장이 완료된 문서가 확인되었습니다. 저장본은 수정할 수 없습니다. 현재 입력과 첨부는 새 고발장으로 유지했으니 확인한 뒤 다시 저장하세요.')
                } else {
                  clientId.current = crypto.randomUUID()
                  setSaveError('이전 훈련 선택으로 저장된 고발장이 확인되었습니다. 현재 선택은 새 고발장으로 유지했으니 다시 저장하세요.')
                }
                return
              }
            }
            throw cause
          }
          const recovered = await prosecutionRequest<SavedDocument>('/prosecution-documents/' + clientId.current).catch(() => null)
          if (!recovered || recovered.version !== 1 || !sameTraining(draftRecords, recovered.training_snapshot)
            || !fieldsEqual(reconcileAuthoritativeFields(form, recovered.fields), recovered.fields)) throw cause
          committed = recovered
        }
        acceptSaved(committed)
      }
      if (!committed) throw new Error('저장할 고발장을 확인하세요.')
      bodyCommitted = true
      if (attachments.dirty) {
        const result = await attachments.save(committed.id, committed.version, committed.fields)
        committed = { ...committed, version: result.version, updated_at: new Date().toISOString() }
        acceptSaved(committed)
      }
      setNotice('고발장과 첨부파일을 저장했습니다.')
      if (printAfter) setPrintDocument(committed)
      return committed
    } catch (cause) {
      setSaveError((bodyCommitted ? '본문은 저장되어 있습니다. 남은 변경사항을 확인하고 다시 저장하세요.\n' : '') + errorMessage(cause))
    } finally {
      saveInFlight.current = false
      setSaving(false)
    }
  }

  const openSaved = async (id: string) => {
    if (saveInFlight.current || opening || !discard()) return
    setOpening(true)
    try {
      const document = await prosecutionRequest<SavedDocument>('/prosecution-documents/' + id)
      setSaved(document)
      setMode(document.mode ?? (document.person_id ? 'linked' : 'manual'))
      setPersonId(document.person_id ?? '')
      setForm({ ...createBlankDraft(), ...document.fields })
      setPreviewSession(value => value + 1)
      setDraftRecords(document.training_snapshot)
      setShowTemplate(false); setSaveError(''); setNotice('저장된 고발장을 불러왔습니다.')
      setSavedListOpen(false)
      await attachments.open(id)
    } finally { setOpening(false) }
  }
  const printSaved = async (id: string) => {
    const document = await prosecutionRequest<SavedDocument>('/prosecution-documents/' + id)
    setSavedListOpen(false)
    setPrintDocument(document)
  }

  return {
    mode, personId, sources, selected, form, draftRecords, saved, generated, dirty, attachments,
    saving, opening, loading, detailError, saveError, limitError, notice, canSave, canPreview, previewSession,
    showTemplate, savedListOpen, printDocument,
    selectPerson, selectManualPerson, newManual: () => selectPerson(''), cancel: () => selectPerson(''), changeField, toggleTraining, save, openSaved, printSaved,
    reload: () => setRetryRevision(value => value + 1),
    toggleTemplate: () => setShowTemplate(value => !value), showPreview: () => setShowTemplate(false),
    setSavedListOpen, closePrint: () => setPrintDocument(null),
  }
}

export type ProsecutionDraftState = ReturnType<typeof useProsecutionDraft>
