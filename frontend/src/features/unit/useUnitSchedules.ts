// 부대 일정 상태. 화면에 들어올 때(그리고 동대를 바꿀 때) 서버에서 새로 불러옵니다.
import { useCallback, useEffect, useState } from 'react'
import { dongdaesOfAudit } from '../mypage/orgData'
import { readAuth } from '../training/auth'
import { listSchedules } from './scheduleApi'
import type { UnitSchedule } from './types'

const selectedKey = (username: string) => `project-ai-tf.unit.selected-dongdae.${username}`

/** 일정을 볼 동대. 감사실은 담당 동대 중에서 고르고(선택은 기억), 나머지는 자기 동대입니다. */
export function useViewedUnit() {
  const user = readAuth()?.user
  const options = user?.role === 'viewer' ? dongdaesOfAudit(user.unit_code).map(unit => ({ code: unit.code, name: unit.info?.shortName ?? unit.name })) : []
  const [selected, setSelected] = useState(() => {
    try { return window.localStorage.getItem(selectedKey(user?.username ?? '')) ?? '' } catch { return '' }
  })
  const unitCode = user?.role === 'viewer'
    ? (options.some(option => option.code === selected) ? selected : options[0]?.code ?? '')
    : user?.unit_code ?? ''
  const select = (code: string) => {
    setSelected(code)
    try { window.localStorage.setItem(selectedKey(user?.username ?? ''), code) } catch { /* 선택 기억 실패는 무시 */ }
  }
  return { unitCode, options, select }
}

type Loaded = { unitCode: string; items: UnitSchedule[]; error: string }

export function useUnitSchedules(unitCode: string) {
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    if (!unitCode) return
    const controller = new AbortController()
    listSchedules(unitCode, controller.signal)
      .then(items => { if (!controller.signal.aborted) setLoaded({ unitCode, items, error: '' }) })
      .catch(cause => {
        if (!controller.signal.aborted) setLoaded({ unitCode, items: [], error: cause instanceof Error ? cause.message : '부대 일정을 불러오지 못했습니다.' })
      })
    return () => controller.abort()
  }, [unitCode, revision])

  // 동대를 바꾸는 동안 이전 동대의 일정이 보이지 않게 합니다.
  const current = loaded?.unitCode === unitCode ? loaded : null
  const reload = useCallback(() => setRevision(value => value + 1), [])
  /** 저장 응답을 목록에 반영합니다. */
  const put = useCallback((item: UnitSchedule) => setLoaded(state => state && {
    ...state, items: [...state.items.filter(other => other.id !== item.id), item],
  }), [])

  return {
    schedules: current?.items ?? [],
    loading: Boolean(unitCode) && !current,
    error: unitCode ? current?.error ?? '' : '계정에 소속 동대가 없어 부대 일정을 볼 수 없습니다.',
    reload,
    put,
  }
}
