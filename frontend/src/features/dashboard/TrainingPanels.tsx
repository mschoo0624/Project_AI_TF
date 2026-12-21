import { useEffect, useState } from 'react'
import { apiBase, authenticatedFetch } from '../auth/auth'

export type TrainingSummary = { training_targets: number; training_completed: number; absent_people: number }

const format = (value: number | undefined) => value?.toLocaleString('ko-KR') ?? '—'

/** 훈련 이수 현황: 홈에서 이미 조회한 /dashboard/summary 값을 그대로 보여줍니다. */
export function TrainingStatusPanel({ data, error, onOpen }: { data: TrainingSummary | null; error: string; onOpen: () => void }) {
  const targets = data?.training_targets
  const completed = data?.training_completed
  // 반올림으로 미완료자가 남았는데 100%로 보이지 않도록 내림합니다.
  const rate = targets && completed !== undefined ? Math.floor(completed / targets * 100) : null
  return <section className="home-panel is-notify is-training-status" aria-label="훈련 이수 현황" aria-busy={!data && !error}>
    <span className="home-panel-chip">훈련 이수 현황</span>
    <div className="home-training-body">
      <div className="home-training-rate"><span>이수율</span><strong>{rate === null ? '—' : `${rate}%`}</strong></div>
      <div className="home-training-track" role="progressbar" aria-label="훈련 이수율" aria-valuemin={0} aria-valuemax={100} aria-valuenow={rate ?? undefined}><i style={{ width: `${rate ?? 0}%` }} /></div>
      <dl className="home-training-counts">
        <div title="현재 연차 훈련 대상 인원"><dt>대상</dt><dd>{format(targets)}<small>명</small></dd></div>
        <div title="현재 연차 필요시간 이수 인원"><dt>완료</dt><dd>{format(completed)}<small>명</small></dd></div>
        <div title="현재 연차 무단불참 기록 인원"><dt>미응소</dt><dd className={data?.absent_people ? 'is-alert' : undefined}>{format(data?.absent_people)}<small>명</small></dd></div>
      </dl>
      {!data && <p className="home-data-note" role={error ? 'alert' : 'status'}>{error || '불러오는 중입니다.'}</p>}
      {targets === 0 && <p className="home-data-note">올해 훈련 대상자가 없습니다.</p>}
    </div>
    <button type="button" className="home-panel-more is-link" onClick={onOpen}>교육훈련 열기 ›</button>
  </section>
}

// 훈련결과 화면의 '결과 확인 목록'과 같은 항목입니다.
const worklistRows = [
  ['missing_results', '결과 미입력'],
  ['absences_scheduler_can_confirm', '무단불참 확인'],
  ['absences_needing_approver', '무단불참 승인 대기'],
  ['import_review', '가져오기 검토'],
  ['late_deferral_review', '연기·보류 검토'],
  ['small_remainder_reviews', '소액 잔여시간 확인'],
] as const
type WorklistCounts = Record<typeof worklistRows[number][0], number>

/** 훈련 결과 처리: 0건인 항목은 숨기고, 누르면 훈련결과 화면을 엽니다. */
export function TrainingResultsPanel({ dataRevision, onOpen }: { dataRevision: number; onOpen: () => void }) {
  const [counts, setCounts] = useState<WorklistCounts | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    const load = async () => {
      try {
        const response = await authenticatedFetch(`${apiBase()}/reservists/training-results/worklists`, { signal, cache: 'no-store' })
        if (!response.ok) throw new Error('훈련 결과 목록을 불러오지 못했습니다.')
        const payload = await response.json()
        if (!worklistRows.every(([key]) => Array.isArray(payload?.[key]))) throw new Error('훈련 결과 목록 응답을 확인해 주세요.')
        if (signal.aborted) return
        setCounts(Object.fromEntries(worklistRows.map(([key]) => [key, payload[key].length])) as WorklistCounts)
        setError('')
      } catch (cause) {
        if (signal.aborted) return
        setCounts(null)
        setError(cause instanceof Error ? cause.message : '훈련 결과 조회 오류')
      }
    }
    void load()
    return () => controller.abort()
  }, [dataRevision])

  const rows = counts ? worklistRows.filter(([key]) => counts[key] > 0) : []
  const total = rows.reduce((sum, [key]) => sum + (counts?.[key] ?? 0), 0)
  return <section className="home-panel is-notify is-todo is-training-results" aria-label="훈련 결과 처리" aria-busy={!counts && !error}>
    <span className="home-panel-chip">훈련 결과 처리{counts ? ` ${total.toLocaleString('ko-KR')}건` : ''}</span>
    <div className="home-bubble-list">
      {rows.map(([key, label]) => <button type="button" className="home-bubble home-todo" key={key} title="훈련결과에서 열기" onClick={onOpen}>
        <span className="home-todo-label">{label}</span>
        <span className="home-todo-count"><b>{format(counts?.[key])}</b><small>건</small></span>
        <i className="home-todo-arrow" aria-hidden="true">›</i>
      </button>)}
      {counts && rows.length === 0 && <p className="home-data-note">처리할 훈련 결과가 없습니다.</p>}
      {!counts && <p className="home-data-note" role={error ? 'alert' : 'status'}>{error || '불러오는 중입니다.'}</p>}
    </div>
    <button type="button" className="home-panel-more is-link" onClick={onOpen}>전체 보기 ›</button>
  </section>
}
