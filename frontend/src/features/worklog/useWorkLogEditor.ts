import { useCallback, useEffect, useRef, useState } from 'react'
import { errorText, WorkLogError, workLogRequest, type WorkLogDetail, type WorkLogSectionKey, type WorkLogSummary } from './api'
import { addDigitalRow, digitalSizeError, editorDirty, editorFrom, receiveWorkLog, removeDigitalRow, updateDigitalRow, type WorkLogEditor } from './digital'

export default function useWorkLogEditor() {
  const [today, setToday] = useState('')
  const [index, setIndex] = useState<WorkLogSummary[]>([])
  const [selectedDate, setSelectedDate] = useState('')
  const [editor, setEditor] = useState<WorkLogEditor | null>(null)
  const [loadingError, setLoadingError] = useState('')
  const [actionError, setActionError] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState<'save' | 'approve' | null>(null)
  const [refreshKey, setRefreshKey] = useState(0)
  const operation = useRef(false)
  const alive = useRef(true)
  const selectedRef = useRef(selectedDate)
  const queryGeneration = useRef(0)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])

  const detail = editor?.detail ?? null
  const current = editor?.remote ?? detail
  const dirty = editorDirty(editor)
  const stale = Boolean(editor?.remote)
  const approved = current?.status === 'approved'
  const canEdit = Boolean(current?.permissions.can_edit && !approved)
  const limitError = digitalSizeError(editor?.digital ?? null)
  const canSave = Boolean(editor && canEdit && !stale && !busy && !limitError && (dirty || detail?.has_unconfirmed_changes || !detail?.revisions.length))
  const canApprove = Boolean(detail && current?.permissions.can_approve && !approved && !stale && !busy && !dirty && !detail.has_unconfirmed_changes && detail.revisions.length)

  useEffect(() => {
    if (busy) return
    const controller = new AbortController()
    const generation = ++queryGeneration.current
    let running = false
    const refresh = async () => {
      if (running || operation.current) return
      running = true
      try {
        const [currentDay, days] = await Promise.all([
          workLogRequest<WorkLogDetail>('/today', { signal: controller.signal }),
          workLogRequest<WorkLogSummary[]>('', { signal: controller.signal }),
        ])
        const value = selectedDate && selectedDate !== currentDay.date
          ? await workLogRequest<WorkLogDetail>(`/${selectedDate}`, { signal: controller.signal }) : currentDay
        if (controller.signal.aborted || !alive.current || operation.current || generation !== queryGeneration.current
          || (selectedRef.current && selectedRef.current !== value.date)) return
        setToday(currentDay.date); setIndex(days)
        if (!selectedDate) { selectedRef.current = value.date; setSelectedDate(value.date) }
        setEditor(previous => receiveWorkLog(previous, value))
        setLoadingError('')
      } catch (cause) { if (!controller.signal.aborted && generation === queryGeneration.current) setLoadingError(errorText(cause)) }
      finally { running = false }
    }
    void refresh()
    const timer = window.setInterval(() => { if (!document.hidden) void refresh() }, 8000)
    window.addEventListener('focus', refresh)
    return () => { controller.abort(); window.clearInterval(timer); window.removeEventListener('focus', refresh) }
  }, [selectedDate, refreshKey, busy])

  useEffect(() => {
    const guard = (event: Event) => {
      if (operation.current || (dirty && !window.confirm('저장하지 않은 업무일지 내용이 있습니다. 변경사항을 버리고 이동하시겠습니까?'))) event.preventDefault()
    }
    const unload = (event: BeforeUnloadEvent) => { if (dirty || operation.current) { event.preventDefault(); event.returnValue = '' } }
    window.addEventListener('app-before-page-change', guard)
    window.addEventListener('beforeunload', unload)
    return () => { window.removeEventListener('app-before-page-change', guard); window.removeEventListener('beforeunload', unload) }
  }, [dirty])

  const selectDate = (date: string) => {
    if (operation.current || date === selectedDate) return false
    if (dirty && !window.confirm('저장하지 않은 업무일지 내용이 있습니다. 변경사항을 버리고 다른 날짜를 열겠습니까?')) return false
    selectedRef.current = date
    queryGeneration.current += 1
    setSelectedDate(date); setEditor(null); setLoadingError(''); setActionError(''); setMessage('')
    return true
  }
  const reload = () => {
    if (operation.current) return false
    if (dirty && !window.confirm('작성 중인 내용을 버리고 서버의 최신 업무일지를 불러오시겠습니까?')) return false
    queryGeneration.current += 1
    setEditor(null); setActionError(''); setMessage(''); setRefreshKey(value => value + 1)
    return true
  }
  const edit = (change: (currentEditor: WorkLogEditor) => WorkLogEditor) => {
    if (operation.current || !canEdit) return
    setEditor(previous => previous ? change(previous) : previous)
    setMessage(''); setActionError('')
  }
  const changeRow = (key: WorkLogSectionKey, id: string, field: 'item' | 'content', value: string) =>
    edit(previous => ({ ...previous, digital: updateDigitalRow(previous.digital, key, id, field, value) }))
  const addRow = (key: WorkLogSectionKey) => {
    const id = crypto.randomUUID()
    edit(previous => ({ ...previous, digital: addDigitalRow(previous.digital, key, id) }))
  }
  const removeRow = (key: WorkLogSectionKey, id: string) =>
    edit(previous => ({ ...previous, digital: removeDigitalRow(previous.digital, key, id) }))
  const changeNotes = (value: string) => edit(previous => ({ ...previous, notes: value }))

  const submit = async (kind: 'save' | 'approve') => {
    if (!editor || !detail || detail.date !== selectedRef.current || operation.current || (kind === 'save' ? !canSave : !canApprove)) return
    if (kind === 'approve' && !window.confirm(`${detail.date} 업무일지를 결재하시겠습니까? 결재한 디지털 기록과 PDF는 더 이상 수정할 수 없습니다.`)) return
    const day = detail.date
    operation.current = true
    setBusy(kind); setActionError(''); setMessage('')
    try {
      const expected = { expected_event_id: detail.last_event_id, expected_version: detail.version }
      const value = await workLogRequest<WorkLogDetail>(`/${day}/${kind === 'save' ? 'confirm' : 'approve'}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(kind === 'save' ? { ...expected, digital: editor.digital, notes: editor.notes } : expected),
      })
      if (!alive.current || selectedRef.current !== day) return
      setEditor(editorFrom(value))
      setMessage(kind === 'save' ? '디지털 기록과 PDF를 함께 저장했습니다.' : '결재가 완료되었습니다. 디지털 기록과 PDF는 수정할 수 없습니다.')
    } catch (cause) {
      if (!alive.current || selectedRef.current !== day) return
      setActionError(errorText(cause))
      if (cause instanceof WorkLogError && cause.status === 409) {
        try {
          const value = await workLogRequest<WorkLogDetail>(`/${day}`)
          if (alive.current && selectedRef.current === day) setEditor(previous => previous ? { ...previous, remote: value } : editorFrom(value))
        } catch { /* Keep local changes and the original conflict message. */ }
      }
    } finally {
      operation.current = false
      if (alive.current) setBusy(null)
    }
  }

  const clearMessage = useCallback(() => setMessage(''), [])
  return {
    today, index, selectedDate, editor, detail, current, dirty, stale, approved, canEdit, canSave, canApprove,
    busy, loadingError, actionError, message, limitError, refreshKey,
    selectDate, reload, changeRow, addRow, removeRow, changeNotes, clearMessage,
    save: () => submit('save'), approve: () => submit('approve'),
  }
}
