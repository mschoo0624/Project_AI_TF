import { useEffect, useState } from 'react'
import { apiBase, authenticatedFetch } from '../auth/auth'

const movements = [
  ['departure', '출국자'],
  ['arrival', '귀국자'],
  ['transfer_in', '전입자'],
  ['transfer_out', '전출자'],
] as const

type Counts = Record<typeof movements[number][0], number>
type DailyResult = { date: string; counts?: Counts; error?: string }

const dayMs = 86_400_000
const koreaDay = () => Math.floor((Date.now() + 9 * 3_600_000) / dayMs)

export default function DailyPanel({ dataRevision }: { dataRevision: number }) {
  const [today, setToday] = useState(koreaDay)
  const [offset, setOffset] = useState(0)
  const [result, setResult] = useState<DailyResult | null>(null)
  const day = new Date((today + offset) * dayMs).toISOString().slice(0, 10)
  const current = result?.date === day ? result : null

  useEffect(() => {
    const timer = window.setInterval(() => setToday(koreaDay()), 60_000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    const load = async () => {
      try {
        const response = await authenticatedFetch(`${apiBase()}/dashboard/daily?day=${day}`, { signal, cache: 'no-store' })
        if (!response.ok) throw new Error('날짜별 인원 현황을 불러오지 못했습니다.')
        const { date, counts } = await response.json()
        if (date !== day || !movements.every(([key]) => Number.isSafeInteger(counts?.[key]) && counts[key] >= 0)) {
          throw new Error('날짜별 인원 현황 응답을 확인해 주세요.')
        }
        if (!signal.aborted) setResult({ date, counts })
      } catch (error) {
        if (!signal.aborted) setResult({ date: day, error: error instanceof Error ? error.message : '조회 오류' })
      }
    }
    void load()
    return () => controller.abort()
  }, [day, dataRevision])

  return <section className="home-today" aria-label="날짜별 인원 현황" aria-busy={!current}>
    <div className="home-today-header">
      <button type="button" aria-label="이전 날짜" onClick={() => setOffset(value => value - 1)}>‹</button>
      <strong title={day}>{offset === 0 ? 'Today' : day}</strong>
      <button type="button" aria-label="다음 날짜" onClick={() => setOffset(value => value + 1)}>›</button>
    </div>
    <div className="home-today-grid">
      {movements.map(([key, label]) => <div className="home-today-tile" key={key}>
        <span>{label}</span><strong>{current?.counts?.[key].toLocaleString('ko-KR') ?? '—'}</strong>
      </div>)}
    </div>
    {current?.error && <p role="alert" className="home-data-note">{current.error}</p>}
  </section>
}
