import WorkLogPopulationTable from './WorkLogPopulationTable'
import { useState } from 'react'
import type { WorkLogDigital, WorkLogSectionKey } from './api'

type Props = {
  digital: WorkLogDigital; readOnly: boolean; disabled?: boolean
  onChange: (key: WorkLogSectionKey, id: string, field: 'item' | 'content', value: string) => void
  onAdd: (key: WorkLogSectionKey) => void; onRemove: (key: WorkLogSectionKey, id: string) => void
}

export default function WorkLogDigitalEditor({ digital, readOnly, disabled = false, onChange, onAdd, onRemove }: Props) {
  const [active, setActive] = useState<WorkLogSectionKey>('resource_status')
  const [editing, setEditing] = useState(false)
  const section = digital.sections.find(item => item.key === active) ?? digital.sections[0]
  const stats = section.key === 'resource_status' || section.key === 'unavailable'
  const showStats = stats && (readOnly || !editing)
  const select = (key: WorkLogSectionKey) => {
    if (key === section.key) return
    document.getElementById('worklog-panel')?.closest('.worklog-digital-scroll')?.scrollTo(0, 0)
    setActive(key)
    setEditing(false)
  }
  return <div className="worklog-digital-sections">
    <div className="worklog-section-tabs" role="tablist" aria-label="업무일지 항목">
      {digital.sections.map((item, index) => <button key={item.key} type="button" role="tab"
        id={`worklog-tab-${item.key}`} aria-selected={item.key === section.key} aria-controls="worklog-panel"
        tabIndex={item.key === section.key ? 0 : -1} onClick={() => select(item.key)}
        onKeyDown={event => {
          const size = digital.sections.length
          const next = { ArrowRight: (index + 1) % size, ArrowLeft: (index + size - 1) % size, Home: 0, End: size - 1 }
          if (!(event.key in next)) return
          event.preventDefault()
          const target = digital.sections[next[event.key as keyof typeof next]]
          select(target.key)
          document.getElementById(`worklog-tab-${target.key}`)?.focus()
        }}>{item.title}</button>)}
    </div>
    <section key={section.key} id="worklog-panel" className="worklog-digital-section" role="tabpanel" aria-labelledby={`worklog-tab-${section.key}`}>
      <header><h3>{section.title}</h3>
        {!readOnly && stats && <button type="button" className="worklog-btn" disabled={disabled}
          onClick={() => setEditing(value => !value)}>{showStats ? '내역 수정' : '집계표 보기'}</button>}
        {!readOnly && !showStats && <button type="button" className="worklog-btn" disabled={disabled || section.rows.length >= 300}
          onClick={() => onAdd(section.key)} aria-label={`${section.title} 행 추가`}>행 추가</button>}
      </header>
      {stats && !showStats && <p className="worklog-population-note">항목에 군별과 {section.key === 'unavailable' ? '상태' : '계급'}을 ‘ · ’로 구분하고, 내용에 인원수를 입력하세요.</p>}
      {showStats ? <WorkLogPopulationTable rows={section.rows} unavailable={section.key === 'unavailable'} /> :
    <table className="worklog-digital-table"><colgroup><col style={{ width: '28%' }} /><col />{!readOnly && <col style={{ width: '44px' }} />}</colgroup>
      <thead><tr><th scope="col">항목</th><th scope="col">내용</th>{!readOnly && <th scope="col"><span className="worklog-sr-only">삭제</span></th>}</tr></thead>
      <tbody>{section.rows.map((row, index) => <tr key={row.id}>
        <td>{readOnly ? row.item : <textarea aria-label={`${section.title} ${index + 1}행 항목`} rows={2} maxLength={200} value={row.item} disabled={disabled}
          onChange={event => onChange(section.key, row.id, 'item', event.target.value)} />}</td>
        <td>{readOnly ? row.content : <textarea aria-label={`${section.title} ${index + 1}행 내용`} rows={Math.min(7, Math.max(2, row.content.split('\n').length))} maxLength={6000} value={row.content} disabled={disabled}
          onChange={event => onChange(section.key, row.id, 'content', event.target.value)} />}</td>
        {!readOnly && <td><button type="button" className="worklog-delete-row" disabled={disabled} aria-label={`${section.title} ${index + 1}행 삭제`} onClick={() => onRemove(section.key, row.id)}>×</button></td>}
      </tr>)}{!section.rows.length && <tr><td colSpan={readOnly ? 2 : 3} className="worklog-digital-empty">기록된 내용이 없습니다.</td></tr>}</tbody>
    </table>}
    </section>
  </div>
}
