import { getTodoState, refreshTodo, taskCount } from '../chatbot/todoStore'
import type { TodoItem } from '../chatbot/todoStore'
import { apiBase, authenticatedFetch, clearAuth } from './auth'
import { clearUnsavedWork, getUnsavedWork } from './unsavedWork'

export type LogoutReason = 'manual' | 'auto'

export async function performLogout(reason: LogoutReason = 'manual'): Promise<void> {
  try {
    await authenticatedFetch(`${apiBase()}/auth/logout`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason }),
    })
  } catch { /* 서버 응답과 상관없이 로컬 로그인 정보는 지웁니다. */ }
  finally { clearUnsavedWork(); clearAuth() }
}

type Prompt = { items: TodoItem[]; drafts: string[]; proceed: () => void } | null
let prompt: Prompt = null
const listeners = new Set<() => void>()
const setPrompt = (next: Prompt) => { prompt = next; listeners.forEach(listener => listener()) }

export const getLogoutPrompt = () => prompt
export const cancelLogoutPrompt = () => setPrompt(null)
export const subscribeLogoutPrompt = (listener: () => void) => {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** 미확인 업무 또는 세션에만 남은 작성·검토 내용이 있으면 먼저 알립니다. */
export async function requestLogout(onDone?: () => void): Promise<void> {
  const proceed = () => { setPrompt(null); void performLogout('manual').finally(() => onDone?.()) }
  await refreshTodo()
  const { items, error } = getTodoState()
  const tasks = error ? [] : items.filter(item => item.task !== false)
  const drafts = getUnsavedWork()
  if ((!tasks.length || taskCount(tasks) === 0) && !drafts.length) return proceed()
  setPrompt({ items: tasks, drafts, proceed })
}
