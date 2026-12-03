import { useState } from 'react'
import { isDateKey, shortDate, thisMonthKey, toDateKey, toMonthKey, todayKey } from './dates'
import { unitPermissions } from './permissions'
import { UnitModal, UnitPage } from './UnitLayout'
import { MonthCalendar, MonthList } from './ScheduleBoard'
import type { CalendarEvent, ListItem } from './ScheduleBoard'
import { createSchedule, ScheduleApiError, updateSchedule } from './scheduleApi'
import type { ScheduleInput } from './scheduleApi'
import { nextId } from './unitStore'
import { useUnitSchedules, useViewedUnit } from './useUnitSchedules'
import { useTrainingEvents } from './useTrainingEvents'
import type { TrainingEvent } from './useTrainingEvents'
import { readDevUser } from '../training/auth'
import type { ScheduleSource, ScheduleStatus, UnitSchedule } from './types'
import './UnitSchedulePage.css'

const statuses: ScheduleStatus[] = ['예정', '준비 중', '준비 완료']
const statusTone: Record<ScheduleStatus, string> = { '예정': '', '준비 중': 'orange', '준비 완료': 'green' }
const sourceTone: Record<ScheduleSource, string> = { '상급부대': 'blue', '동대 자체': 'teal' }
type Draft = Pick<UnitSchedule, 'date' | 'title' | 'status' | 'manager'>

export default function UnitSchedulePage({ onOpenTraining }: { onOpenTraining?: (scheduleId: number) => void }) {
  const can = unitPermissions()
  const { unitCode, options, select } = useViewedUnit()
  const { schedules, loading, error: loadError, reload, put } = useUnitSchedules(unitCode)
  const { events: trainings, error: trainingError } = useTrainingEvents()
  const [saving, setSaving] = useState(false)
  const [cursor, setCursor] = useState(() => new Date(new Date().getFullYear(), new Date().getMonth(), 1))
  const [detailId, setDetailId] = useState<number | null>(null)
  const [form, setForm] = useState<{ id: number | null; draft: Draft } | null>(null)
  const [newTask, setNewTask] = useState('')
  const [error, setError] = useState('')

  const month = thisMonthKey()
  const thisMonth = schedules.filter(item => item.date.startsWith(month))
  const shownMonth = toMonthKey(cursor)
  const inMonth = (training: TrainingEvent, key: string) => training.dates.some(date => date.startsWith(key))
  const monthTrainings = trainings.filter(item => inMonth(item, month))
  const shown = [
    ...schedules.filter(item => item.date.startsWith(shownMonth)).map(item => ({ date: item.date, item, training: null })),
    ...trainings.filter(item => inMonth(item, shownMonth)).map(training => ({ date: training.dates.find(date => date.startsWith(shownMonth)) ?? '', item: null, training })),
  ].sort((a, b) => a.date.localeCompare(b.date))
  const monthIndex = cursor.getMonth()
  const detail = schedules.find(item => item.id === detailId)

  const closeDetail = () => { setDetailId(null); setNewTask(''); setError('') }
  const closeForm = () => { setForm(null); setError('') }
  const canCreate = can.schedule && Boolean(unitCode)
  const openCreate = (date = shownMonth === month ? todayKey() : toDateKey(cursor)) => setForm({ id: null, draft: { date, title: '', status: '예정', manager: '' } })
  const eventsOn = (key: string): CalendarEvent[] => [
    ...schedules.filter(item => item.date === key).map(item => ({
      key: `unit-${item.id}`, title: item.title, detail: `${item.status} · ${item.manager}`,
      tooltip: `${item.title} · ${item.source} · ${item.status}`, className: item.source === '상급부대' ? 'is-upper' : '',
      onClick: () => setDetailId(item.id),
    })),
    ...trainings.filter(training => training.dates.includes(key)).map(training => ({
      key: `training-${training.scheduleId}`, title: training.title,
      detail: `${training.typeLabel}${training.dates.length > 1 ? ` · ${training.dates.indexOf(key) + 1}/${training.dates.length}일차` : ''}`,
      tooltip: `${training.title} · ${training.typeLabel} — 교육훈련에서 열기`, className: 'is-training',
      onClick: () => onOpenTraining?.(training.scheduleId),
    })),
  ]
  const listItems: ListItem[] = shown.flatMap(({ date, item, training }): ListItem[] => training
    ? [{
      key: `training-${training.scheduleId}`, date, title: training.title,
      badges: [{ label: '교육훈련', tone: 'purple' }, { label: training.completed ? '완료' : '예정', tone: training.completed ? 'green' : 'blue' }],
      detail: `${training.typeLabel}${training.dates.length > 1 ? ` · ${shortDate(training.dates[0])}~${shortDate(training.dates[training.dates.length - 1])}` : ''}`,
      onClick: () => onOpenTraining?.(training.scheduleId),
    }]
    : item ? [{
      key: `unit-${item.id}`, date: item.date, title: item.title,
      badges: [{ label: item.source, tone: sourceTone[item.source] }, { label: item.status, tone: statusTone[item.status] }],
      detail: `담당 ${item.manager}`, onClick: () => setDetailId(item.id),
    }] : [])
  const openEdit = (item: UnitSchedule) => {
    closeDetail()
    setForm({ id: item.id, draft: { date: item.date, title: item.title, status: item.status, manager: item.manager } })
  }
  const setDraft = (change: Partial<Draft>) => setForm(current => current && { ...current, draft: { ...current.draft, ...change } })

  const inputOf = (item: UnitSchedule): ScheduleInput =>
    ({ date: item.date, title: item.title, status: item.status, manager: item.manager, tasks: item.tasks })

  /** 서버에 저장하고 성공하면 true. 다른 사람이 먼저 고쳤으면 최신 목록을 다시 불러옵니다. */
  const save = async (request: () => Promise<UnitSchedule>) => {
    if (!can.schedule || saving) return false
    setSaving(true)
    setError('')
    try {
      put(await request())
      return true
    } catch (cause) {
      if (cause instanceof ScheduleApiError && cause.status === 409) reload()
      setError(cause instanceof Error ? cause.message : '저장하지 못했습니다.')
      return false
    } finally {
      setSaving(false)
    }
  }
  const submit = async () => {
    if (!form) return
    const draft = { ...form.draft, title: form.draft.title.trim(), manager: form.draft.manager.trim() }
    if (!draft.title || !draft.manager || !isDateKey(draft.date)) { setError('날짜, 제목, 담당자를 입력해 주세요.'); return }
    const target = schedules.find(item => item.id === form.id)
    const saved = await save(() => target
      ? updateSchedule(target.id, target.version, { ...inputOf(target), ...draft })
      : createSchedule({ ...draft, tasks: [] }))
    if (!saved) return
    const [y, m] = draft.date.split('-').map(Number)
    setCursor(new Date(y, m - 1, 1))
    closeForm()
  }
  const updateDetail = (change: (item: UnitSchedule) => UnitSchedule) => {
    if (!detail) return Promise.resolve(false)
    return save(() => updateSchedule(detail.id, detail.version, inputOf(change(detail))))
  }
  const addTask = async () => {
    const label = newTask.trim()
    if (!label) return
    if (await updateDetail(item => ({ ...item, tasks: [...item.tasks, { id: nextId(item.tasks), label, done: false }] }))) setNewTask('')
  }

  return <UnitPage title="부대 일정"
    action={<div className="unit-heading-actions">
      {options.length > 0 && <label>동대 선택<select value={unitCode} onChange={e => select(e.target.value)}>{options.map(option => <option key={option.code} value={option.code}>{option.name}</option>)}</select></label>}
      {canCreate && <button type="button" className="rm-btn rm-btn-primary" onClick={() => openCreate()}>+ 일정 등록</button>}
    </div>}
    cards={[
      { label: '이번 달 일정', value: thisMonth.length + monthTrainings.length, detail: `교육훈련 ${monthTrainings.length}건 포함`, icon: '▦', tone: 'blue' },
      { label: '상급부대 지시', value: thisMonth.filter(item => item.source === '상급부대').length, detail: '일괄 등록 보류 중', icon: '▲', tone: 'blue' },
      { label: '동대 자체', value: thisMonth.filter(item => item.source === '동대 자체').length, detail: '이번 달 동대 일정', icon: '●', tone: 'green' },
      { label: '준비 중', value: thisMonth.filter(item => item.status === '준비 중').length, detail: '이번 달 준비 중', icon: '!', tone: 'orange' },
    ]}>
    {loading && <p className="unit-note" role="status">부대 일정을 불러오는 중입니다…</p>}
    {loadError && <p className="rm-transfer-error" role="alert">{loadError} <button type="button" className="unit-link" onClick={reload}>다시 시도</button></p>}
    {trainingError && <p className="rm-transfer-error" role="alert">{trainingError}</p>}
    {readDevUser() && <p className="unit-note">DEV 계정 전환은 화면에만 적용됩니다. 일정은 실제 로그인 계정의 동대와 권한으로 조회·저장됩니다.</p>}
    <div className="unit-schedule-layout">
      <MonthCalendar cursor={cursor} onCursorChange={setCursor} eventsOn={eventsOn} addLabel="일정 등록"
        onAddDate={canCreate ? openCreate : undefined}
        legend={[{ label: '상급부대', color: '#2670ed' }, { label: '동대 자체', color: '#0d9488' }, { label: '교육훈련', color: '#7c5cd6' }]} />
      <MonthList title={`${shownMonth === month ? '이번 달' : `${monthIndex + 1}월`} 일정 목록`} items={listItems}
        empty={!loading && !loadError ? '등록된 일정이 없습니다.' : undefined}
        note="동대 일정은 같은 동대끼리 공유됩니다. 교육훈련 일정은 교육훈련에서 등록·수정하며, 누르면 해당 화면으로 이동합니다." />
    </div>

    {detail && <UnitModal title={detail.title} onClose={closeDetail} error={error}
      extraActions={can.schedule && <button type="button" onClick={() => openEdit(detail)}>일정 수정</button>}>
      <dl className="unit-detail">
        <div><dt>날짜</dt><dd>{shortDate(detail.date)}</dd></div>
        <div><dt>구분</dt><dd><span className={`unit-badge ${sourceTone[detail.source]}`}>{detail.source}</span></dd></div>
        <div><dt>담당자</dt><dd>{detail.manager}</dd></div>
        <div><dt>상태</dt><dd>{can.schedule
          ? <select aria-label="상태 변경" value={detail.status} disabled={saving} onChange={e => void updateDetail(item => ({ ...item, status: e.target.value as ScheduleStatus }))}>
            {statuses.map(status => <option key={status}>{status}</option>)}
          </select>
          : <span className={`unit-badge ${statusTone[detail.status]}`}>{detail.status}</span>}</dd></div>
      </dl>
      <h3 className="unit-detail-title">준비사항 체크리스트</h3>
      <ul className="unit-task-list">
        {detail.tasks.map(task => <li key={task.id}>
          <label className={task.done ? 'is-done' : undefined}>
            <input type="checkbox" checked={task.done} disabled={!can.schedule || saving}
              onChange={() => void updateDetail(item => ({ ...item, tasks: item.tasks.map(t => t.id === task.id ? { ...t, done: !t.done } : t) }))} />
            {task.label}
          </label>
          {can.schedule && <button type="button" aria-label={`${task.label} 삭제`} disabled={saving}
            onClick={() => void updateDetail(item => ({ ...item, tasks: item.tasks.filter(t => t.id !== task.id) }))}>×</button>}
        </li>)}
      </ul>
      {detail.tasks.length === 0 && <p className="unit-empty">등록된 준비사항이 없습니다.</p>}
      {can.schedule && <div className="unit-task-add">
        <input aria-label="준비사항 입력" placeholder="준비사항 추가" value={newTask} onChange={e => setNewTask(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); if (!e.nativeEvent.isComposing) void addTask() } }} />
        <button type="button" disabled={saving} onClick={() => void addTask()}>추가</button>
      </div>}
    </UnitModal>}

    {form && <UnitModal title={form.id === null ? '일정 등록' : '일정 수정'} onClose={closeForm} onSubmit={() => void submit()} submitLabel={saving ? '저장 중…' : '저장'} error={error}>
      <div className="rm-create-person-grid">
        <label className="wide">제목<input required autoFocus value={form.draft.title} onChange={e => setDraft({ title: e.target.value })} /></label>
        <label>날짜<input type="date" required value={form.draft.date} onChange={e => setDraft({ date: e.target.value })} /></label>
        <label>구분<input value="동대 자체" readOnly /></label>
        <label>담당자<input required value={form.draft.manager} onChange={e => setDraft({ manager: e.target.value })} /></label>
        <label>상태<select value={form.draft.status} onChange={e => setDraft({ status: e.target.value as ScheduleStatus })}>{statuses.map(s => <option key={s}>{s}</option>)}</select></label>
      </div>
    </UnitModal>}
  </UnitPage>
}
