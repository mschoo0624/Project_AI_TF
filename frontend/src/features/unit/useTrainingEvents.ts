<<<<<<< HEAD
// 교육훈련의 훈련일정을 읽어 부대 일정·홈에 함께 보여줍니다.
=======
// 교육훈련의 훈련일정을 읽어 부대 일정·홈 화면에 함께 보여줍니다.
>>>>>>> frontend
// 복사해 두지 않으므로 등록·수정·취소는 교육훈련 화면에서만 합니다. 훈련일정은 동대 구분이 없는 전체 공용입니다.
import { useEffect, useState } from 'react'
import { apiBase, authenticatedFetch } from '../auth/auth'
import { hasTrainingRounds } from '../training/trainingRounds'

type ScheduleResponse = {
  id: number
  title: string
  training_type: string
  training_round: number
  service_year: number
  status: string
  sessions: { session_date: string }[]
}

export type TrainingEvent = {
  scheduleId: number
  title: string
  /** 훈련종류 · 연차 (· 차수) */
  typeLabel: string
  completed: boolean
  /** 세션 날짜(YYYY-MM-DD), 빠른 순 */
  dates: string[]
}

function toEvent(item: ScheduleResponse): TrainingEvent {
  return {
    scheduleId: item.id,
    title: item.title,
    typeLabel: `${item.training_type} · ${item.service_year}년차${hasTrainingRounds(item.training_type) ? ` · ${item.training_round}차` : ''}`,
    completed: item.status === 'completed',
    dates: item.sessions.map(session => session.session_date.slice(0, 10)).sort(),
  }
}

export function useTrainingEvents() {
  const [events, setEvents] = useState<TrainingEvent[]>([])
  const [error, setError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    authenticatedFetch(`${apiBase()}/reservists/training-schedules`, { signal: controller.signal, cache: 'no-store' })
      .then(async response => {
        if (!response.ok) throw new Error('훈련일정을 불러오지 못했습니다.')
        const items = await response.json() as ScheduleResponse[]
        // 취소된 훈련은 부대 일정에 표시하지 않습니다.
        if (!controller.signal.aborted) setEvents(items.filter(item => item.status !== 'canceled' && item.sessions.length > 0).map(toEvent))
      })
      .catch(() => { if (!controller.signal.aborted) setError('훈련일정을 불러오지 못했습니다.') })
    return () => controller.abort()
  }, [])

  return { events, error }
}
