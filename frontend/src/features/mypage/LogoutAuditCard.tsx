import { useEffect, useState } from 'react'
import { apiBase, authenticatedFetch } from '../training/auth'
import { dongdaesOfAudit, unitName } from './orgData'

// 감사실용: 확인할 일이 남은 채 로그아웃한 기록. 서버가 로그아웃 때 남긴 audit_log를 보여 줍니다.
type LogoutAudit = {
  id: number
  created_at: string
  username: string
  unit_code: string
  position: string
  reason: string
  reason_label: string
  pending_count: number
  items: string[]
}

// 서버는 UTC로 저장하므로 한국 시간으로 보여 줍니다.
const formatTime = (value: string) => new Date(`${value}Z`).toLocaleString('ko-KR', { timeZone: 'Asia/Seoul', hour12: false, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })

export default function LogoutAuditCard({ auditCode }: { auditCode: string }) {
  const dongdaes = dongdaesOfAudit(auditCode)
  const [unit, setUnit] = useState('all')  // 'all' | 동대 코드 | 'other'(담당 동대에 없는 소속)
  const [rows, setRows] = useState<LogoutAudit[] | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    authenticatedFetch(`${apiBase()}/auth/logout-audit`, { signal: controller.signal })
      .then(response => response.ok ? response.json() as Promise<LogoutAudit[]> : Promise.reject(new Error(`HTTP ${response.status}`)))
      .then(data => { setRows(data); setError('') })
      .catch(cause => { if (!controller.signal.aborted) setError(cause instanceof Error ? '기록을 불러오지 못했습니다.' : '') })
    return () => controller.abort()
  }, [])

  const known = new Set(dongdaes.map(item => item.code))
  const countOf = (code: string) => (rows ?? []).filter(row => code === 'all' ? true : code === 'other' ? !known.has(row.unit_code) : row.unit_code === code).length
  const shown = (rows ?? []).filter(row => unit === 'all' ? true : unit === 'other' ? !known.has(row.unit_code) : row.unit_code === unit)
  const options = [
    { code: 'all', label: '전체 동대' },
    ...dongdaes.map(item => ({ code: item.code, label: item.info?.shortName ?? item.name })),
    ...(rows?.some(row => !known.has(row.unit_code)) ? [{ code: 'other', label: '기타 소속' }] : []),
  ]

  return <section className="mp-card" aria-labelledby="mp-logout-audit-title">
    <div className="mp-card-head">
      <div className="mp-card-head is-column">
        <h2 id="mp-logout-audit-title">로그아웃 시 미확인 업무</h2>
        <span>확인할 일이 남은 채 로그아웃한 기록입니다. 최신순으로 최대 100건을 보여 줍니다.</span>
      </div>
      <label className="mp-select">동대
        <select value={unit} onChange={event => setUnit(event.target.value)}>
          {options.map(option => <option key={option.code} value={option.code}>{option.label} ({rows ? countOf(option.code) : '-'})</option>)}
        </select>
      </label>
    </div>
    <div className="mp-table-wrap">
      <table className="mp-table">
        <thead><tr><th scope="col">일시</th><th scope="col">계정</th><th scope="col">소속</th><th scope="col">방식</th><th scope="col">남긴 업무</th></tr></thead>
        <tbody>
          {shown.map(row => <tr key={row.id}>
            <td>{formatTime(row.created_at)}</td>
            <td>{row.username}{row.position && ` (${row.position})`}</td>
            <td>{unitName(row.unit_code)}</td>
            <td className={row.reason === 'auto' ? 'is-warn' : undefined}>{row.reason_label}</td>
            <td><strong>{row.pending_count}건</strong> · {row.items.join(', ')}</td>
          </tr>)}
          {error && <tr><td colSpan={5} className="mp-empty" role="alert">{error}</td></tr>}
          {!error && rows === null && <tr><td colSpan={5} className="mp-empty">불러오는 중입니다.</td></tr>}
          {!error && rows !== null && shown.length === 0 && <tr><td colSpan={5} className="mp-empty">기록이 없습니다.</td></tr>}
        </tbody>
      </table>
    </div>
  </section>
}
