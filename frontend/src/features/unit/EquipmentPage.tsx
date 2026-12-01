import { useState } from 'react'
import { isDateKey, shortDate, todayKey } from './dates'
import { currentUserName, unitPermissions } from './permissions'
import { UnitModal, UnitPage } from './UnitLayout'
import { nextId, useEquipment } from './unitStore'
import type { Equipment, EquipmentCategory, EquipmentStatus } from './types'
import './EquipmentPage.css'

const categories: EquipmentCategory[] = ['통신', '전산', '기타']
const statuses: EquipmentStatus[] = ['정상', '수리', '불용']
const filters: ('전체' | EquipmentStatus)[] = ['전체', ...statuses]
const statusTone: Record<EquipmentStatus, string> = { '정상': 'green', '수리': 'orange', '불용': 'red' }
const rowClass: Record<EquipmentStatus, string> = { '정상': '', '수리': 'is-repair', '불용': 'is-disposed' }
type Draft = Omit<Equipment, 'id'>

export default function EquipmentPage() {
  const can = unitPermissions()
  const [equipment, saveEquipment] = useEquipment()
  const [filter, setFilter] = useState<typeof filters[number]>('전체')
  const [query, setQuery] = useState('')
  const [form, setForm] = useState<{ id: number | null; draft: Draft } | null>(null)
  const [error, setError] = useState('')

  const keyword = query.trim().toLowerCase()
  const shown = equipment.filter(item => (filter === '전체' || item.status === filter)
    && (!keyword || [item.name, item.category, item.location, item.checker].some(value => value.toLowerCase().includes(keyword))))

  const close = () => { setForm(null); setError('') }
  const open = (item?: Equipment) => setForm(item
    ? { id: item.id, draft: { name: item.name, category: item.category, quantity: item.quantity, status: item.status, location: item.location, checkedAt: item.checkedAt, checker: item.checker } }
    : { id: null, draft: { name: '', category: '통신', quantity: 1, status: '정상', location: '', checkedAt: todayKey(), checker: currentUserName() } })
  const setDraft = (change: Partial<Draft>) => setForm(current => current && { ...current, draft: { ...current.draft, ...change } })
  const submit = () => {
    if (!form || !can.equipment) return
    const draft = { ...form.draft, name: form.draft.name.trim(), location: form.draft.location.trim(), checker: form.draft.checker.trim() }
    if (!draft.name || !draft.location || !draft.checker || !isDateKey(draft.checkedAt)) { setError('모든 항목을 입력해 주세요.'); return }
    if (!Number.isInteger(draft.quantity) || draft.quantity < 0) { setError('수량은 0 이상의 정수로 입력해 주세요.'); return }
    const saved = saveEquipment(current => form.id === null
      ? [...current, { ...draft, id: nextId(current) }]
      : current.map(item => item.id === form.id ? { ...item, ...draft } : item))
    if (saved) close()
    else setError('저장하지 못했습니다.')
  }

  return <UnitPage title="장비·물자"
    action={can.equipment && <button type="button" className="rm-btn rm-btn-primary" onClick={() => open()}>+ 장비 등록</button>}
    cards={[
      { label: '전체 품목', value: equipment.length, detail: `총 수량 ${equipment.reduce((sum, item) => sum + item.quantity, 0)}`, icon: '▦', tone: 'blue' },
      { label: '수리 필요', value: equipment.filter(item => item.status === '수리').length, detail: '수리 상태 품목', icon: '!', tone: 'orange' },
      { label: '불용', value: equipment.filter(item => item.status === '불용').length, detail: '불용 상태 품목', icon: '×', tone: 'red' },
    ]}>
    <div className="unit-toolbar">
      {filters.map(item => <button type="button" key={item} aria-pressed={filter === item}
        className={`unit-filter ${filter === item ? 'is-active' : ''}`} onClick={() => setFilter(item)}>{item}</button>)}
      <label className="rm-query-input"><span aria-hidden="true">⌕</span><input aria-label="장비 검색" placeholder="품목, 분류, 위치, 확인자 검색" value={query} onChange={e => setQuery(e.target.value)} /></label>
    </div>
    <div className="unit-table-wrap">
      <table className="unit-table unit-equipment-table">
        <thead><tr><th>품목</th><th>분류</th><th>수량</th><th>상태</th><th>보관 위치</th><th>최근 확인일</th><th>확인자</th></tr></thead>
        <tbody>
          {shown.map(item => <tr key={item.id} className={`${rowClass[item.status]}${can.equipment ? ' is-clickable' : ''}`.trim() || undefined}
            onClick={can.equipment ? () => open(item) : undefined}>
            <td>{can.equipment ? <button type="button" className="unit-link">{item.name}</button> : <strong>{item.name}</strong>}</td>
            <td>{item.category}</td>
            <td>{item.quantity}</td>
            <td><span className={`unit-badge ${statusTone[item.status]}`}>{item.status}</span></td>
            <td>{item.location}</td>
            <td>{shortDate(item.checkedAt)}</td>
            <td>{item.checker}</td>
          </tr>)}
          {shown.length === 0 && <tr><td colSpan={7} className="unit-empty">조건에 맞는 장비가 없습니다.</td></tr>}
        </tbody>
      </table>
    </div>

    {form && <UnitModal title={form.id === null ? '장비 등록' : '장비 수정'} onClose={close} onSubmit={submit} error={error}>
      <div className="rm-create-person-grid">
        <label>품목<input required autoFocus value={form.draft.name} onChange={e => setDraft({ name: e.target.value })} /></label>
        <label>분류<select value={form.draft.category} onChange={e => setDraft({ category: e.target.value as EquipmentCategory })}>{categories.map(c => <option key={c}>{c}</option>)}</select></label>
        <label>수량<input type="number" required min={0} step={1} value={Number.isNaN(form.draft.quantity) ? '' : form.draft.quantity} onChange={e => setDraft({ quantity: e.target.valueAsNumber })} /></label>
        <label>상태<select value={form.draft.status} onChange={e => setDraft({ status: e.target.value as EquipmentStatus })}>{statuses.map(s => <option key={s}>{s}</option>)}</select></label>
        <label className="wide">보관 위치<input required value={form.draft.location} onChange={e => setDraft({ location: e.target.value })} /></label>
        <label>최근 확인일<input type="date" required value={form.draft.checkedAt} onChange={e => setDraft({ checkedAt: e.target.value })} /></label>
        <label>확인자<input required value={form.draft.checker} onChange={e => setDraft({ checker: e.target.value })} /></label>
      </div>
    </UnitModal>}
  </UnitPage>
}
