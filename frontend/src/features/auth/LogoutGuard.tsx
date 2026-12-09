import { useEffect, useSyncExternalStore } from 'react'
import { cancelLogoutPrompt, getLogoutPrompt, subscribeLogoutPrompt } from './logout'
import './LogoutGuard.css'

export default function LogoutGuard() {
  const current = useSyncExternalStore(subscribeLogoutPrompt, getLogoutPrompt)
  useEffect(() => {
    if (!current) return
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') cancelLogoutPrompt() }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [current])
  if (!current) return null

  return <div className="logout-guard-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) cancelLogoutPrompt() }}>
    <div className="logout-guard" role="alertdialog" aria-modal="true" aria-labelledby="logout-guard-title" aria-describedby="logout-guard-note">
      <header><span className="logout-guard-icon" aria-hidden="true">!</span><h2 id="logout-guard-title">확인하지 않은 일이 {current.items.length}건 있어요</h2></header>
      <ul>{current.items.map(item => <li key={item.prompt}>{item.text}</li>)}</ul>
      <p id="logout-guard-note">확인하지 않고 로그아웃하면 이 내용이 감사 기록에 남습니다.</p>
      <footer>
        <button type="button" className="is-primary" autoFocus onClick={cancelLogoutPrompt}>돌아가서 확인하기</button>
        <button type="button" className="is-danger" onClick={current.proceed}>그래도 로그아웃</button>
      </footer>
    </div>
  </div>
}
