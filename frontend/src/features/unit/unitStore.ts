// 점검·지적사항·장비·양식 저장소. 지금은 localStorage(부대 공용, 이 브라우저)입니다. 부대 일정은 서버 저장(scheduleApi.ts).
// 개인 일정(dashboard/scheduleStore)과 달리 아이디로 나누지 않습니다.
import { useState } from 'react'
import { mockEquipment, mockFindings, mockForms, mockRounds } from './mockData'
import type { Equipment, Finding, FormDocument, InspectionRound } from './types'

const storageKey = (name: string) => `project-ai-tf.unit.${name}`

function load<T>(name: string): T[] | null {
  try {
    const data: unknown = JSON.parse(window.localStorage.getItem(storageKey(name)) ?? 'null')
    return Array.isArray(data) && data.every(item => item && typeof item === 'object' && typeof item.id === 'number') ? data as T[] : null
  } catch { return null }
}

/** save는 저장에 실패하면(용량 초과 등) false를 돌려주고 화면 상태를 바꾸지 않습니다. */
function useStored<T>(name: string, seed: () => T[]) {
  const [items, setItems] = useState<T[]>(() => load<T>(name) ?? seed())
  const save = (change: (current: T[]) => T[]): boolean => {
    const next = change(load<T>(name) ?? items)
    try { window.localStorage.setItem(storageKey(name), JSON.stringify(next)) } catch { return false }
    setItems(next)
    return true
  }
  return [items, save] as const
}

export const useInspectionRounds = () => useStored<InspectionRound>('inspection-rounds', mockRounds)
export const useFindings = () => useStored<Finding>('findings', mockFindings)
export const useEquipment = () => useStored<Equipment>('equipment', mockEquipment)
export const useForms = () => useStored<FormDocument>('forms', mockForms)

export const nextId = (items: { id: number }[]) => Math.max(0, ...items.map(item => item.id)) + 1
