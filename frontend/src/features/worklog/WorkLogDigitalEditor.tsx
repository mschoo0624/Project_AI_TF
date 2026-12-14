import type { WorkLogDigital, WorkLogSectionKey } from './api'

type Props = {
  digital: WorkLogDigital; readOnly: boolean; disabled?: boolean
  onChange: (key: WorkLogSectionKey, id: string, field: 'item' | 'content', value: string) => void
  onAdd: (key: WorkLogSectionKey) => void; onRemove: (key: WorkLogSectionKey, id: string) => void
}

export default function WorkLogDigitalEditor({ digital, readOnly, disabled = false, onChange, onAdd, onRemove }: Props) {
  return <div className="worklog-digital-sections">{digital.sections.map(section => <section key={section.key} className="worklog-digital-section" aria-labelledby={`worklog-${section.key}`}>
    <header><h3 id={`worklog-${section.key}`}>{section.title}</h3>
      {!readOnly && <button type="button" className="worklog-btn" disabled={disabled || section.rows.length >= 300} onClick={() => onAdd(section.key)} aria-label={`${section.title} 행 추가`}>행 추가</button>}
    </header>
    <table className="worklog-digital-table"><colgroup><col style={{ width: '28%' }} /><col />{!readOnly && <col style={{ width: '44px' }} />}</colgroup>
      <thead><tr><th scope="col">항목</th><th scope="col">내용</th>{!readOnly && <th scope="col"><span className="worklog-sr-only">삭제</span></th>}</tr></thead>
      <tbody>{section.rows.map((row, index) => <tr key={row.id}>
        <td>{readOnly ? row.item : <textarea aria-label={`${section.title} ${index + 1}행 항목`} rows={2} maxLength={200} value={row.item} disabled={disabled}
          onChange={event => onChange(section.key, row.id, 'item', event.target.value)} />}</td>
        <td>{readOnly ? row.content : <textarea aria-label={`${section.title} ${index + 1}행 내용`} rows={Math.min(7, Math.max(2, row.content.split('\n').length))} maxLength={6000} value={row.content} disabled={disabled}
          onChange={event => onChange(section.key, row.id, 'content', event.target.value)} />}</td>
        {!readOnly && <td><button type="button" className="worklog-delete-row" disabled={disabled} aria-label={`${section.title} ${index + 1}행 삭제`} onClick={() => onRemove(section.key, row.id)}>×</button></td>}
      </tr>)}{!section.rows.length && <tr><td colSpan={readOnly ? 2 : 3} className="worklog-digital-empty">기록된 내용이 없습니다.</td></tr>}</tbody>
    </table>
  </section>)}</div>
}
