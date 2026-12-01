// 부대 일정 API. 같은 동대(unit_code) 계정끼리 공유되며, 범위와 권한은 서버가 검사합니다.
import { apiBase, authenticatedFetch } from '../training/auth'
import type { UnitSchedule } from './types'

export type ScheduleInput = Pick<UnitSchedule, 'date' | 'title' | 'status' | 'manager' | 'tasks'>

export class ScheduleApiError extends Error {
  readonly status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await authenticatedFetch(`${apiBase()}/unit-schedules${path}`, {
    cache: 'no-store', ...init, headers: init.body ? { 'Content-Type': 'application/json' } : undefined,
  })
  if (!response.ok) {
    const detail: unknown = (await response.json().catch(() => null))?.detail
    const message = response.status === 404 && detail === 'Not Found'
      ? '부대 일정 API가 없습니다. 백엔드를 다시 시작해 주세요.'
      : typeof detail === 'string' ? detail : `부대 일정 요청에 실패했습니다. (${response.status})`
    throw new ScheduleApiError(message, response.status)
  }
  return response.json() as Promise<T>
}

export const listSchedules = (unitCode: string, signal?: AbortSignal) =>
  request<UnitSchedule[]>(`?unit_code=${encodeURIComponent(unitCode)}`, { signal })

export const createSchedule = (input: ScheduleInput) =>
  request<UnitSchedule>('', { method: 'POST', body: JSON.stringify(input) })

export const updateSchedule = (id: number, version: number, input: ScheduleInput) =>
  request<UnitSchedule>(`/${id}`, { method: 'PUT', body: JSON.stringify({ ...input, version }) })
