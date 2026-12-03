import { useEffect, useSyncExternalStore } from 'react'
import { getTodoState, refreshTodo, taskCount } from '../chatbot/todoStore'
import type { TodoItem } from '../chatbot/todoStore'
import { apiBase, authenticatedFetch, clearAuth } from './auth'
import './LogoutGuard.css'

// 로그아웃할 때 "오늘 확인할 일"이 남아 있으면 경고창을 먼저 띄웁니다. 없으면 바로 로그아웃합니다.
// 확인할 일이 남은 채 로그아웃한 기록은 서버(/auth/logout)가 감사 로그에 남기므로, 어느 경로로 나가든 빠지지 않습니다.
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

/** 로그아웃 버튼이 부르는 함수. 확인할 일이 있으면 경고창을 띄우고, 없거나 목록을 못 가져오면 바로 로그아웃합니다. */
export async function requestLogout(onDone?: () => void): Promise<void> {
  const proceed = () => { setPrompt(null); void performLogout('manual').finally(() => onDone?.()) }
  await refreshTodo()
  const { items, error } = getTodoState()
  const tasks = items.filter(item => item.task !== false)
  if (error || taskCount(items) === 0) return proceed()
  setPrompt({ items: tasks, proceed })
}

export default function LogoutGuard() {
  const current = useSyncExternalStore(
    listener => { listeners.add(listener); return () => { listeners.delete(listener) } },
    () => prompt,
  )
  useEffect(() => {
    if (!current) return
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') setPrompt(null) }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [current])
  if (!current) return null

  return <div className="logout-guard-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) setPrompt(null) }}>
    <div className="logout-guard" role="alertdialog" aria-modal="true" aria-labelledby="logout-guard-title" aria-describedby="logout-guard-note">
      <header><span className="logout-guard-icon" aria-hidden="true">!</span><h2 id="logout-guard-title">확인하지 않은 일이 {current.items.length}건 있어요</h2></header>
      <ul>{current.items.map(item => <li key={item.prompt}>{item.text}</li>)}</ul>
      <p id="logout-guard-note">확인하지 않고 로그아웃하면 이 내용이 감사 기록에 남습니다.</p>
      <footer>
        <button type="button" className="is-primary" autoFocus onClick={() => setPrompt(null)}>돌아가서 확인하기</button>
        <button type="button" className="is-danger" onClick={current.proceed}>그래도 로그아웃</button>
      </footer>
    </div>
  </div>
}
