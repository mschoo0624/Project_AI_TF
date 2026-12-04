import { useEffect, useMemo, useState } from 'react'
import { personStatusLabel } from '../resource/personStatus'

// 전체 화면의 오른쪽 '결과' 칸: 답변이 보여 준 명단을 정렬되는 표로 보여 주고, 같은 표를 CSV로 내보냅니다.
// 명단 정보는 인원 목록 API(/persons/roster)를 한 번 가져와 군번으로 걸러 씁니다. 챗봇이 만든 문장에서 값을 뽑지 않습니다.
const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api'
const MAX_ROWS = 500

type RosterPerson = {
  military_number: string; name: string; branch: string; rank?: string | null; unit?: string | null; position: string
  service_year: number; mobilization_status: string; status: string; operational_statuses?: string[]
  training_hours_summary?: { counted_hours: number; required_hours: number; remaining_hours: number } | null
}

type Column = { key: string; label: string; value: (person: RosterPerson) => string | number }
const COLUMNS: Column[] = [
  { key: 'military_number', label: '군번', value: person => person.military_number },
  { key: 'name', label: '이름', value: person => person.name },
  { key: 'branch', label: '군', value: person => person.branch },
  { key: 'rank', label: '계급', value: person => person.rank ?? '' },
  { key: 'position', label: '직책', value: person => person.position },
  { key: 'service_year', label: '연차', value: person => person.service_year },
  { key: 'mobilization_status', label: '동원', value: person => person.mobilization_status },
  { key: 'status', label: '상태', value: person => personStatusLabel(person.status) },
  { key: 'operational', label: '운영 구분', value: person => (person.operational_statuses ?? []).join(', ') },
  { key: 'hours', label: '이수 시간', value: person => person.training_hours_summary
    ? `${person.training_hours_summary.counted_hours}/${person.training_hours_summary.required_hours}` : '' },
]

let cache: { revision: number; people: RosterPerson[] } | null = null

async function loadRoster(revision: number, signal: AbortSignal): Promise<RosterPerson[]> {
  if (cache && cache.revision === revision) return cache.people
  const response = await fetch(`${API_BASE}/persons/roster`, { signal })
  if (!response.ok) throw new Error(`인원 목록을 불러오지 못했어요 (HTTP ${response.status})`)
  const people = await response.json() as RosterPerson[]
  cache = { revision, people }
  return people
}

const csvCell = (value: string | number) => `"${String(value).replace(/"/g, '""')}"`

function downloadCsv(filename: string, people: RosterPerson[]) {
  const lines = [COLUMNS.map(column => csvCell(column.label)).join(','), ...people.map(person => COLUMNS.map(column => csvCell(column.value(person))).join(','))]
  // 맨 앞의 BOM이 있어야 Excel에서 한글이 깨지지 않습니다.
  const href = URL.createObjectURL(new Blob(['﻿' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = href
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(href), 10_000)
}

export default function ResultTable({ label, ids, revision, onOpenList, onOpenPerson }: {
  label: string
  ids: string[]
  revision: number
  onOpenList: () => void
  onOpenPerson: (id: string, name: string) => void
}) {
  // 불러온 결과에 어느 revision 것인지 함께 적어 두면, revision이 바뀐 동안은 effect에서 상태를 비우지 않아도 '불러오는 중'으로 보입니다.
  const [loaded, setLoaded] = useState<{ revision: number; people: RosterPerson[] | null; error: string | null } | null>(null)
  const current = loaded?.revision === revision ? loaded : null
  const people = current?.people ?? null
  const error = current?.error ?? null
  const [sort, setSort] = useState<{ key: string; desc: boolean } | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    loadRoster(revision, controller.signal)
      .then(all => { if (!controller.signal.aborted) setLoaded({ revision, people: all, error: null }) })
      .catch(cause => { if (!controller.signal.aborted) setLoaded({ revision, people: null, error: cause instanceof Error ? cause.message : String(cause) }) })
    return () => controller.abort()
  }, [revision])

  const rows = useMemo(() => {
    if (!people) return []
    const wanted = new Set(ids)
    const found = people.filter(person => wanted.has(person.military_number)).slice(0, MAX_ROWS)
    const column = COLUMNS.find(item => item.key === sort?.key)
    if (!column) return found
    return [...found].sort((a, b) => {
      const left = column.value(a), right = column.value(b)
      const order = typeof left === 'number' && typeof right === 'number' ? left - right : String(left).localeCompare(String(right), 'ko')
      return sort!.desc ? -order : order
    })
  }, [people, ids, sort])

  const toggleSort = (key: string) => setSort(current => current?.key !== key ? { key, desc: false } : current.desc ? null : { key, desc: true })
  const today = new Date().toISOString().slice(0, 10)

  return <section className="onnuri-table" aria-label="답변 명단">
    <div className="onnuri-table-head">
      <strong>{label}</strong>
      <span>{ids.length}명</span>
    </div>
    {error && <p className="is-error">{error}</p>}
    {!error && people === null && <p className="onnuri-muted">명단을 불러오는 중…</p>}
    {people && <>
      <div className="onnuri-table-actions">
        <button type="button" onClick={() => downloadCsv(`온누리_명단_${today}.csv`, rows)} disabled={rows.length === 0}>⬇ CSV 내려받기 ({rows.length}명)</button>
        <button type="button" onClick={onOpenList}>인원 목록에서 보기</button>
      </div>
      {rows.length < ids.length && <p className="onnuri-muted">
        {ids.length - rows.length}명은 인원 목록에서 찾지 못했거나 {MAX_ROWS}명 표시 한도를 넘었어요.
      </p>}
      <div className="onnuri-table-scroll">
        <table>
          <thead><tr>{COLUMNS.map(column => <th key={column.key} scope="col" aria-sort={sort?.key === column.key ? (sort.desc ? 'descending' : 'ascending') : 'none'}>
            <button type="button" onClick={() => toggleSort(column.key)}>{column.label}{sort?.key === column.key ? (sort.desc ? ' ▾' : ' ▴') : ''}</button>
          </th>)}</tr></thead>
          <tbody>{rows.map(person => <tr key={person.military_number}>
            {COLUMNS.map(column => <td key={column.key}>{column.key === 'name'
              ? <button type="button" className="onnuri-person" onClick={() => onOpenPerson(person.military_number, person.name)}
                title="인원 목록에서 이 사람 보기">{person.name}</button>
              : column.value(person)}</td>)}
          </tr>)}</tbody>
        </table>
      </div>
    </>}
  </section>
}
