import { useEffect, useState } from 'react'
import { apiBase, authenticatedFetch } from '../auth/auth'
import './EligiblePeoplePanel.css'

type EligiblePerson = {
  military_number: string
  name: string
  rank: string | null
  branch: string | null
  service_year: number | null
  position: string | null
  specialty: string | null
  category: string | null
  category_label: string | null
  training_type: string | null
  required_hours: number | null
  completed_hours: number | null
  remaining_hours: number | null
  priority?: number
  priority_label?: string
  criterion?: string
  tier?: number | string
  reason?: string | null
}
type EligiblePeople = {
  schedule: {
    id: number
    training_type: string
    training_round: number
    service_year: number
    status: string
    categories: string[]
    category_labels: string[]
    session_dates: string[]
  }
  eligible: Record<string, EligiblePerson[]>
  eligible_count: number
  excluded: (EligiblePerson & { reason: string })[]
  excluded_by_reason: Record<string, number>
  notice: string | null
}

const PRIORITY_GROUPS = ['1순위', '2순위', '3순위', '기타']
const API = apiBase()

async function errorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const payload = await response.json() as { detail?: unknown }
    if (typeof payload.detail === 'string') return payload.detail
    if (payload.detail && typeof payload.detail === 'object' && 'message' in payload.detail) return String(payload.detail.message)
  } catch { /* Use the fallback below. */ }
  return fallback
}

function hours(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : `${value}시간`
}

export default function EligiblePeoplePanel({ scheduleId }: { scheduleId: string }) {
  const [state, setState] = useState<{ key: string; data: EligiblePeople | null; error: string } | null>(null)
  const [reloadKey, setReloadKey] = useState(0)
  const loading = state?.key !== `${scheduleId}:${reloadKey}`

  useEffect(() => {
    const controller = new AbortController()
    const key = `${scheduleId}:${reloadKey}`
    authenticatedFetch(`${API}/reservists/training-schedules/${encodeURIComponent(scheduleId)}/eligible-people`, { signal: controller.signal })
      .then(async response => {
        if (!response.ok) throw new Error(await errorMessage(response, '대상자를 불러오지 못했습니다.'))
        return response.json() as Promise<EligiblePeople>
      })
      .then(data => { if (!controller.signal.aborted) setState({ key, data, error: '' }) })
      .catch(cause => {
        if (!controller.signal.aborted) {
          setState({ key, data: null, error: cause instanceof Error ? cause.message : '대상자를 불러오지 못했습니다.' })
        }
      })
    return () => controller.abort()
  }, [scheduleId, reloadKey])

  if (loading) return <section className="ep-panel" aria-busy="true"><p className="ep-note" role="status">대상자를 불러오는 중입니다.</p></section>
  if (!state?.data) {
    return <section className="ep-panel"><p className="ep-note is-error" role="alert">{state?.error || '대상자를 불러오지 못했습니다.'}</p>
      <button type="button" className="ep-retry" onClick={() => setReloadKey(key => key + 1)}>다시 시도</button></section>
  }
  const { data } = state
  const reasonCounts = Object.entries(data.excluded_by_reason ?? {}).sort((a, b) => b[1] - a[1])
  return <section className="ep-panel" aria-label="대상자 보기">
    <header className="ep-header">
      <h3>대상자 {data.eligible_count}명</h3>
      <span>{data.schedule.training_type} · {data.schedule.service_year}년차
        {data.schedule.category_labels.length > 0 && ` · ${data.schedule.category_labels.join(', ')}`}</span>
    </header>
    {data.notice && <p className="ep-note">{data.notice}</p>}
    {data.eligible_count === 0 && <p className="ep-note">이 일정의 대상자가 없습니다.</p>}
    {PRIORITY_GROUPS.map(group => {
      const rows = data.eligible[group] ?? []
      if (rows.length === 0) return null
      return <section key={group} className="ep-group" aria-label={`${group} 대상자`}>
        <h4>{group} <small>{rows.length}명</small></h4>
        <div className="ep-table-wrap"><table className="ep-table">
          <thead><tr><th>이름</th><th>군번</th><th>계급</th><th>직책</th><th>구분</th><th>훈련 유형</th><th>잔여 시간</th><th>사유</th></tr></thead>
          <tbody>{rows.map(row => <tr key={row.military_number}>
            <td>{row.name}</td><td className="ep-num">{row.military_number}</td><td>{row.rank ?? '—'}</td>
            <td>{row.position ?? '—'}</td><td>{row.category_label ?? '—'}</td><td>{row.training_type ?? '—'}</td>
            <td className="ep-num">{hours(row.remaining_hours)}</td><td>{row.reason ?? '—'}</td>
          </tr>)}</tbody>
        </table></div>
      </section>
    })}
    <details className="ep-excluded">
      <summary>제외 인원 {data.excluded.length}명</summary>
      {reasonCounts.length > 0 && <ul className="ep-chips" aria-label="제외 사유별 인원">
        {reasonCounts.map(([reason, count]) => <li key={reason}>{reason} <strong>{count}</strong></li>)}
      </ul>}
      {data.excluded.length === 0 ? <p className="ep-note">제외된 인원이 없습니다.</p>
        : <div className="ep-table-wrap"><table className="ep-table">
          <thead><tr><th>이름</th><th>군번</th><th>계급</th><th>직책</th><th>구분</th><th>제외 사유</th></tr></thead>
          <tbody>{data.excluded.map(row => <tr key={row.military_number}>
            <td>{row.name}</td><td className="ep-num">{row.military_number}</td><td>{row.rank ?? '—'}</td>
            <td>{row.position ?? '—'}</td><td>{row.category_label ?? '—'}</td><td>{row.reason}</td>
          </tr>)}</tbody>
        </table></div>}
    </details>
  </section>
}
