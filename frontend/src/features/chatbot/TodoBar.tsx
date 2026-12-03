import { useState } from 'react'
import { refreshTodo, taskCount, useTodo } from './todoStore'

// 챗봇 창 맨 위에 고정된 "오늘 확인할 일". 대화를 해도 사라지지 않고, 접으면 한 줄만 남습니다.
const OPEN_KEY = 'copilot-todo-open'

function readOpen() {
  try { return window.localStorage.getItem(OPEN_KEY) !== 'closed' } catch { return true }
}

function writeOpen(open: boolean) {
  try { window.localStorage.setItem(OPEN_KEY, open ? 'open' : 'closed') } catch { /* 저장소를 못 쓰면 이 창에서만 유지됩니다. */ }
}

export default function TodoBar({ onAsk, disabled }: { onAsk: (prompt: string) => void; disabled: boolean }) {
  const { items, loaded, error } = useTodo()
  const [open, setOpen] = useState(readOpen)
  const [refreshing, setRefreshing] = useState(false)
  const count = taskCount(items)

  const toggle = () => { setOpen(value => { writeOpen(!value); return !value }) }
  const refresh = async () => {
    setRefreshing(true)
    try { await refreshTodo() } finally { setRefreshing(false) }
  }

  if (!loaded) return null
  // 서버에 연결하지 못했고 이전에 가져온 것도 없으면 막대를 숨깁니다(챗봇 자체가 이미 오류를 보여 줍니다).
  if (error && items.length === 0) return null

  return <section className="copilot-todo" aria-label="오늘 확인할 일">
    <div className="copilot-todo-head">
      <button type="button" className="copilot-todo-toggle" onClick={toggle} aria-expanded={open}>
        <span className="copilot-todo-title">📌 오늘 확인할 일</span>
        <span className={`copilot-todo-count ${count === 0 ? 'is-zero' : ''}`}>{count === 0 ? '없음 ✓' : `${count}건`}</span>
        <span className="copilot-todo-chevron" aria-hidden="true">{open ? '▴' : '▾'}</span>
      </button>
      <button type="button" className="copilot-todo-refresh" onClick={refresh} disabled={refreshing} title="다시 불러오기" aria-label="오늘 확인할 일 다시 불러오기">
        {refreshing ? '…' : '↻'}
      </button>
    </div>
    {open && <div className="copilot-todo-list">
      {error && <p className="is-error">최신 목록을 불러오지 못했어요. 지난번에 가져온 내용이에요.</p>}
      {items.length === 0 && <p>결재 대기도, 미편성·교육 미달 인원도 없어요.</p>}
      {items.map(item => <button key={item.prompt} type="button" disabled={disabled} onClick={() => onAsk(item.prompt)}
        className={item.task === false ? 'is-note' : undefined} title={`"${item.prompt}"`}>
        {item.task === false && <em>참고</em>}{item.text}
      </button>)}
    </div>}
  </section>
}
