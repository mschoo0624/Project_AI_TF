import { useState } from 'react'
import { isDateKey, shortDate, thisMonthKey, todayKey } from './dates'
import { inspectionTemplates } from './mockData'
import { currentUserName, unitPermissions } from './permissions'
import { UnitModal, UnitPage } from './UnitLayout'
import { nextId, useFindings, useInspectionRounds } from './unitStore'
import type { Finding, FindingCategory, FindingStatus, InspectionItem, InspectionRound, InspectionTemplateId } from './types'
import './InspectionPage.css'

const categories: FindingCategory[] = ['사이버보안', '서류', '장비', '시설', '기타']
const findingStatuses: FindingStatus[] = ['미조치', '조치 중', '완료']
const findingTone: Record<FindingStatus, string> = { '미조치': 'red', '조치 중': 'orange', '완료': 'green' }
const percent = (done: number, total: number) => total ? Math.round(done / total * 100) : 0
const doneCount = (round: InspectionRound) => round.items.filter(item => item.checked).length
type FindingDraft = Omit<Finding, 'id'>

export default function InspectionPage() {
  const can = unitPermissions()
  const month = thisMonthKey()
  const today = todayKey()
  const [rounds, saveRounds] = useInspectionRounds()
  const [findings, saveFindings] = useFindings()
  const [tab, setTab] = useState<'regular' | 'findings'>('regular')
  const [templateId, setTemplateId] = useState<InspectionTemplateId | null>(null)
  const [itemForm, setItemForm] = useState<{ index: number; item: InspectionItem } | null>(null)
  const [findingForm, setFindingForm] = useState<{ id: number | null; draft: FindingDraft } | null>(null)
  const [error, setError] = useState('')

  const template = inspectionTemplates.find(item => item.id === templateId)
  const round = rounds.find(item => item.templateId === templateId && item.month === month)
  const history = rounds.filter(item => item.templateId === templateId && item.month < month).sort((a, b) => b.month.localeCompare(a.month))
  // 이번 달 완료율은 네 가지 점검 전체를 합산합니다(아직 시작하지 않은 점검은 미완료).
  const totalItems = inspectionTemplates.reduce((sum, item) => sum + item.items.length, 0)
  const checkedItems = rounds.filter(item => item.month === month).reduce((sum, item) => sum + doneCount(item), 0)
  const isOverdue = (finding: Finding) => finding.status !== '완료' && finding.due < today

  const selectTemplate = (id: InspectionTemplateId) => {
    setTemplateId(id)
    setError('')
    const found = inspectionTemplates.find(item => item.id === id)
    if (!can.inspectionCheck || !found) return
    // 이번 달 회차가 없으면 체크리스트를 만듭니다.
    const saved = saveRounds(current => current.some(item => item.templateId === id && item.month === month) ? current
      : [...current, { id: nextId(current), templateId: id, month, items: found.items.map(label => ({ label, checked: false, checkedAt: '', checker: '' })) }])
    if (!saved) setError('저장하지 못했습니다.')
  }
  const updateItem = (index: number, change: Partial<InspectionItem>) => {
    if (!round || !can.inspectionCheck) return false
    const saved = saveRounds(current => current.map(item => item.id === round.id
      ? { ...item, items: item.items.map((entry, i) => i === index ? { ...entry, ...change } : entry) } : item))
    setError(saved ? '' : '저장하지 못했습니다.')
    return saved
  }
  const toggleItem = (index: number, checked: boolean) =>
    updateItem(index, checked ? { checked, checkedAt: today, checker: currentUserName() } : { checked, checkedAt: '', checker: '' })

  const closeItemForm = () => { setItemForm(null); setError('') }
  const closeFindingForm = () => { setFindingForm(null); setError('') }
  const submitItem = () => {
    if (!itemForm) return
    const checker = itemForm.item.checker.trim()
    if (!checker || !isDateKey(itemForm.item.checkedAt)) { setError('점검일과 점검자를 입력해 주세요.'); return }
    if (updateItem(itemForm.index, { checkedAt: itemForm.item.checkedAt, checker })) closeItemForm()
  }

  const openFinding = (finding?: Finding) => {
    setError('')
    setFindingForm(finding
      ? { id: finding.id, draft: { category: finding.category, content: finding.content, action: finding.action, due: finding.due, status: finding.status } }
      : { id: null, draft: { category: '서류', content: '', action: '', due: today, status: '미조치' } })
  }
  const setDraft = (change: Partial<FindingDraft>) => setFindingForm(current => current && { ...current, draft: { ...current.draft, ...change } })
  const submitFinding = () => {
    if (!findingForm || !(findingForm.id === null ? can.findingCreate : can.findingEdit)) return
    const draft = { ...findingForm.draft, content: findingForm.draft.content.trim(), action: findingForm.draft.action.trim() }
    if (!draft.content || !isDateKey(draft.due)) { setError('지적 내용과 완료 기한을 입력해 주세요.'); return }
    const saved = saveFindings(current => findingForm.id === null
      ? [...current, { ...draft, id: nextId(current) }]
      : current.map(item => item.id === findingForm.id ? { ...item, ...draft } : item))
    if (saved) closeFindingForm()
    else setError('저장하지 못했습니다.')
  }

  return <UnitPage title="점검·감사"
    action={tab === 'findings' && can.findingCreate && <button type="button" className="rm-btn rm-btn-primary" onClick={() => openFinding()}>+ 지적사항 등록</button>}
    cards={[
      { label: '이번 달 점검 완료율', value: `${percent(checkedItems, totalItems)}%`, detail: `${checkedItems} / ${totalItems}개 항목`, icon: '✓', tone: 'green' },
      { label: '미조치 지적사항', value: findings.filter(item => item.status === '미조치').length, detail: '상태가 미조치', icon: '!', tone: 'orange' },
      { label: '기한 초과', value: findings.filter(isOverdue).length, detail: '완료 전 · 기한 지남', icon: '×', tone: 'red' },
    ]}>
    <nav className="rm-transfer-filters" aria-label="점검 구분">
      <button type="button" className={tab === 'regular' ? 'is-active' : ''} onClick={() => setTab('regular')}>정기 점검</button>
      <button type="button" className={tab === 'findings' ? 'is-active' : ''} onClick={() => setTab('findings')}>지적사항</button>
    </nav>

    {tab === 'regular' ? <>
      <div className="unit-toolbar" role="group" aria-label="점검 템플릿 선택">
        {inspectionTemplates.map(item => <button type="button" key={item.id} aria-pressed={templateId === item.id}
          className={`unit-filter ${templateId === item.id ? 'is-active' : ''}`} onClick={() => selectTemplate(item.id)}>{item.label}</button>)}
      </div>
      {!template ? <p className="unit-card unit-empty">점검 템플릿을 선택하면 이번 회차 체크리스트가 표시됩니다.</p>
        : <div className="unit-inspection-layout">
          <section className="unit-card" aria-label="이번 회차 체크리스트">
            <h2>{template.label} · {Number(month.slice(5))}월 회차</h2>
            {!round ? <p className="unit-empty">이번 회차 점검이 아직 시작되지 않았습니다.</p> : <>
              <div className="unit-progress">
                <div className="unit-progress-bar" role="progressbar" aria-label="점검 진행률" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent(doneCount(round), round.items.length)}><i style={{ width: `${percent(doneCount(round), round.items.length)}%` }} /></div>
                <strong>{doneCount(round)}/{round.items.length} · {percent(doneCount(round), round.items.length)}%</strong>
              </div>
              <ul className="unit-check-list">
                {round.items.map((item, index) => <li key={item.label}>
                  <label><input type="checkbox" checked={item.checked} disabled={!can.inspectionCheck} onChange={e => toggleItem(index, e.target.checked)} />{item.label}</label>
                  <span>{item.checked ? `${shortDate(item.checkedAt)} · ${item.checker}` : '미점검'}</span>
                  {can.inspectionCheck && item.checked && <button type="button" aria-label={`${item.label} 점검 정보 수정`} onClick={() => { setError(''); setItemForm({ index, item }) }}>수정</button>}
                </li>)}
              </ul>
            </>}
            {error && !itemForm && <p className="rm-create-person-error" role="alert">{error}</p>}
          </section>
          <aside className="unit-card" aria-label="지난 회차 이력">
            <h2>지난 회차 이력</h2>
            <ul className="unit-history">
              {history.map(item => <li key={item.id}>
                <span>{item.month.replace('-', '.')}</span>
                <div className="unit-progress-bar"><i style={{ width: `${percent(doneCount(item), item.items.length)}%` }} /></div>
                <strong>{percent(doneCount(item), item.items.length)}%</strong>
              </li>)}
            </ul>
            {history.length === 0 && <p className="unit-empty">지난 이력이 없습니다.</p>}
          </aside>
        </div>}
    </> : <div className="unit-table-wrap">
      <table className="unit-table">
        <thead><tr><th>번호</th><th>구분</th><th>지적 내용</th><th>조치 내역</th><th>완료 기한</th><th>상태</th></tr></thead>
        <tbody>
          {findings.map(item => <tr key={item.id}
            className={[item.status === '미조치' && item.due < today ? 'is-overdue' : '', can.findingEdit ? 'is-clickable' : ''].join(' ').trim() || undefined}
            onClick={can.findingEdit ? () => openFinding(item) : undefined}>
            <td>{item.id}</td>
            <td>{item.category}</td>
            <td className="is-long">{can.findingEdit ? <button type="button" className="unit-link">{item.content}</button> : item.content}</td>
            <td className="is-long">{item.action || '-'}</td>
            <td>{shortDate(item.due)}</td>
            <td><span className={`unit-badge ${findingTone[item.status]}`}>{item.status}</span></td>
          </tr>)}
          {findings.length === 0 && <tr><td colSpan={6} className="unit-empty">등록된 지적사항이 없습니다.</td></tr>}
        </tbody>
      </table>
    </div>}

    {itemForm && <UnitModal title="점검 정보 수정" onClose={closeItemForm} onSubmit={submitItem} error={error}>
      <p>{itemForm.item.label}</p>
      <div className="rm-create-person-grid">
        <label>점검일<input type="date" required value={itemForm.item.checkedAt} onChange={e => setItemForm({ ...itemForm, item: { ...itemForm.item, checkedAt: e.target.value } })} /></label>
        <label>점검자<input required value={itemForm.item.checker} onChange={e => setItemForm({ ...itemForm, item: { ...itemForm.item, checker: e.target.value } })} /></label>
      </div>
    </UnitModal>}

    {findingForm && <UnitModal title={findingForm.id === null ? '지적사항 등록' : '지적사항 수정'} onClose={closeFindingForm} onSubmit={submitFinding} error={error}>
      <div className="rm-create-person-grid">
        <label>구분<select value={findingForm.draft.category} onChange={e => setDraft({ category: e.target.value as FindingCategory })}>{categories.map(c => <option key={c}>{c}</option>)}</select></label>
        <label>완료 기한<input type="date" required value={findingForm.draft.due} onChange={e => setDraft({ due: e.target.value })} /></label>
        <label className="wide">지적 내용<textarea required rows={3} value={findingForm.draft.content} onChange={e => setDraft({ content: e.target.value })} /></label>
        {/* 조치 내역·상태는 수정 권한(동대장)만 다룹니다. 신규 등록은 항상 미조치로 시작합니다. */}
        {can.findingEdit && <>
          <label className="wide">조치 내역<textarea rows={3} value={findingForm.draft.action} onChange={e => setDraft({ action: e.target.value })} /></label>
          <label>상태<select value={findingForm.draft.status} onChange={e => setDraft({ status: e.target.value as FindingStatus })}>{findingStatuses.map(s => <option key={s}>{s}</option>)}</select></label>
        </>}
      </div>
    </UnitModal>}
  </UnitPage>
}
