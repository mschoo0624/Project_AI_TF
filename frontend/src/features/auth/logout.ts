import { getTodoState, refreshTodo, taskCount } from '../chatbot/todoStore'
import type { TodoItem } from '../chatbot/todoStore'
import { apiBase, authenticatedFetch, clearAuth } from './auth'

export type LogoutReason = 'manual' | 'auto'

export async function performLogout(reason: LogoutReason = 'manual'): Promise<void> {
  try {
    await authenticatedFetch(`${apiBase()}/auth/logout`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason }),
    })
  } catch { /* 서버 응답과 상관없이 로컬 로그인 정보는 지웁니다. */ }
  finally { clearAuth() }
}

type Prompt = { items: TodoItem[]; proceed: () => void } | null
let prompt: Prompt = null
const listeners = new Set<() => void>()
const setPrompt = (next: Prompt) => { prompt = next; listeners.forEach(listener => listener()) }

export const getLogoutPrompt = () => prompt
export const cancelLogoutPrompt = () => setPrompt(null)
export const subscribeLogoutPrompt = (listener: () => void) => {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** 확인할 일이 있으면 경고창을 띄우고, 없거나 목록을 못 가져오면 바로 로그아웃합니다. */
export async function requestLogout(onDone?: () => void): Promise<void> {
  const proceed = () => { setPrompt(null); void performLogout('manual').finally(() => onDone?.()) }
  await refreshTodo()
  const { items, error } = getTodoState()
  const tasks = items.filter(item => item.task !== false)
  if (error || taskCount(items) === 0) return proceed()
  setPrompt({ items: tasks, proceed })
}
