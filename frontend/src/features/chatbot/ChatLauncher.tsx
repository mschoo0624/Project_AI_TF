import { useEffect, useState } from 'react'
import Mascot from './Mascot'
import { startTodoPolling, taskCount, useTodo } from './todoStore'

// 사이드바 맨 아래 챗봇 버튼. 오늘 확인할 일이 있으면 아이콘에 빨간 숫자가 붙고,
// 페이지를 처음 열면 말풍선이 잠깐 나타납니다.
export default function ChatLauncher({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  const [hint, setHint] = useState(false)
  const [hovered, setHovered] = useState(false)
  const { items } = useTodo()
  const count = taskCount(items)

  useEffect(() => {
    const show = window.setTimeout(() => setHint(true), 1200)
    const hide = window.setTimeout(() => setHint(false), 8000)
    return () => { window.clearTimeout(show); window.clearTimeout(hide) }
  }, [])
  useEffect(() => startTodoPolling(), [])

  return <div className="chat-launcher-area">
    {hint && !open && <button type="button" className="chat-launcher-hint" onClick={() => setHint(false)} aria-label="안내 닫기">
      {count > 0 ? <>오늘 확인할 일이<br />{count}건 있어요!</> : <>법령이 궁금하면<br />저를 눌러주세요!</>}
    </button>}
    <button type="button" className={`chat-launcher ${open ? 'is-open' : ''}`} aria-expanded={open} aria-controls="legal-chat-panel"
      aria-label={count > 0 ? `AI 온누리, 오늘 확인할 일 ${count}건` : 'AI 온누리'}
      onClick={() => { setHint(false); onToggle() }} onMouseEnter={() => setHovered(true)} onMouseLeave={() => setHovered(false)}>
      <span className="chat-launcher-mascot">
        <Mascot size={58} mood={hovered || hint ? 'wave' : 'idle'} />
        {count > 0 && <b className="chat-launcher-badge" aria-hidden="true">{count > 9 ? '9+' : count}</b>}
      </span>
      <strong>AI 온누리</strong>
      <span>{open ? '닫기' : count > 0 ? '오늘 할 일 확인하기' : '무엇이든 물어보세요'}</span>
    </button>
  </div>
}
