import { memo } from 'react'
import type { WorkLogRow } from './api'

export default memo(function WorkLogPopulationTable({ rows, unavailable }: { rows: WorkLogRow[]; unavailable: boolean }) {
  const groups = new Map<string, Map<string, number>>()
  const totals = new Map<string, number>()
  const other: WorkLogRow[] = []
  for (const row of rows) {
    const parts = row.item.split(' · ').map(part => part.trim())
    const count = row.content.trim().match(/^([0-9]+)\s*명?$/)
    const [branch, category] = parts
    if (parts.length !== 2 || !branch || !category || !count || !Number.isSafeInteger(Number(count[1]))) {
      other.push(row)
      continue
    }
    const values = groups.get(category) ?? new Map<string, number>()
    const value = Number(count[1])
    values.set(branch, (values.get(branch) ?? 0) + value)
    groups.set(category, values)
    totals.set(branch, (totals.get(branch) ?? 0) + value)
  }
  const branches = [...totals.keys()]
  const cells = (values: Map<string, number>) => <>
    {branches.map(branch => <td key={branch}>{values.get(branch)?.toLocaleString('ko-KR') ?? '—'}</td>)}
    <td>{[...values.values()].reduce((sum, value) => sum + value, 0).toLocaleString('ko-KR')}</td>
  </>
  return <>
    {groups.size > 0 && <div className="worklog-matrix-wrap">
      <table className="worklog-digital-table worklog-matrix">
        <caption>{unavailable ? '군별·상태별 인원' : '군별·계급별 인원'} (명)</caption>
        <thead><tr><th scope="col">{unavailable ? '상태' : '계급'}</th>
          {branches.map(branch => <th key={branch} scope="col">{branch}</th>)}<th scope="col">합계</th>
        </tr></thead>
        <tbody>{[...groups].map(([category, values]) => <tr key={category}>
          <th scope="row">{category}</th>{cells(values)}
        </tr>)}</tbody>
        {!unavailable && <tfoot><tr><th scope="row">합계</th>{cells(totals)}</tr></tfoot>}
      </table>
    </div>}
    {unavailable && groups.size > 0 && <p className="worklog-population-note">한 사람이 여러 상태에 해당하면 각 상태에 포함됩니다.</p>}
    {other.length > 0 && <table className="worklog-digital-table">
      <caption>집계 외 기록</caption>
      <thead><tr><th scope="col">항목</th><th scope="col">내용</th></tr></thead>
      <tbody>{other.map(row => <tr key={row.id}><td>{row.item}</td><td>{row.content}</td></tr>)}</tbody>
    </table>}
    {!rows.length && <p className="worklog-digital-empty">기록된 내용이 없습니다.</p>}
  </>
})
