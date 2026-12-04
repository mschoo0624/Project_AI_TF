import { useSyncExternalStore } from 'react'

// 오늘 확인할 일. 사이드바의 챗봇 아이콘(배지)과 챗봇 창의 고정 막대가 같은 데이터를 보도록 한곳에서 가져옵니다.
// 서버(/copilot/briefing)가 DB 현황으로 계산하므로, 처리하거나 승인한 뒤에는 refreshTodo()로 다시 가져옵니다.
const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api'
const POLL_MS = 2 * 60 * 1000

export type TodoItem = {
  text: string
  prompt: string  // 누르면 챗봇에 보낼 문장
  task?: boolean  // false면 처리할 일이 아니라 참고 정보 (배지 숫자에 세지 않음)
}

type TodoState = { items: TodoItem[]; loaded: boolean; error: boolean }

let state: TodoState = { items: [], loaded: false, error: false }
const listeners = new Set<() => void>()
let inflight: Promise<void> | null = null

function set(next: TodoState) {
  state = next
  listeners.forEach(listener => listener())
}

export function refreshTodo(): Promise<void> {
  if (inflight) return inflight
  inflight = fetch(`${API_BASE}/copilot/briefing`)
    .then(response => response.ok ? response.json() as Promise<{ items?: TodoItem[] }> : Promise.reject(new Error(`HTTP ${response.status}`)))
    .then(body => set({ items: body.items ?? [], loaded: true, error: false }))
    // 서버가 꺼져 있어도 챗봇은 계속 쓸 수 있습니다. 이전에 가져온 목록은 그대로 두고 오류만 표시합니다.
    .catch(() => set({ ...state, loaded: true, error: true }))
    .finally(() => { inflight = null })
  return inflight
}

/** 처음 한 번, 이후 2분마다와 창으로 돌아왔을 때 목록을 새로 가져옵니다. 쓰는 곳은 정리 함수를 꼭 부르세요. */
export function startTodoPolling(): () => void {
  void refreshTodo()
  const timer = window.setInterval(() => { void refreshTodo() }, POLL_MS)
  const onFocus = () => { void refreshTodo() }
  window.addEventListener('focus', onFocus)
  return () => { window.clearInterval(timer); window.removeEventListener('focus', onFocus) }
}

export function useTodo(): TodoState {
  return useSyncExternalStore(
    listener => { listeners.add(listener); return () => { listeners.delete(listener) } },
    () => state,
  )
}

export const taskCount = (items: TodoItem[]) => items.filter(item => item.task !== false).length

export const getTodoState = (): TodoState => state
