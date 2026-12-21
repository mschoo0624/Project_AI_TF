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
      <header><span className="logout-guard-icon" aria-hidden="true">!</span><h2 id="logout-guard-title">로그아웃 전 확인하세요</h2></header>
      {current.items.length > 0 && <>
        <ul>{current.items.map(item => <li key={item.prompt}>{item.text}</li>)}</ul>
        <p>확인하지 않은 업무가 {current.items.length}건 있습니다. 로그아웃하면 미확인 업무가 감사 기록에 남습니다.</p>
      </>}
      {current.drafts.length > 0 && <ul>{current.drafts.map(draft => <li key={draft}>{draft}</li>)}</ul>}
      <p id="logout-guard-note">로그아웃하면 아직 처리하지 않은 보류·연기 검토 내용과 작성 중인 고발장·첨부파일의 저장하지 않은 변경사항이 사라집니다.</p>
      <footer>
        <button type="button" className="is-primary" autoFocus onClick={cancelLogoutPrompt}>돌아가서 확인하기</button>
        <button type="button" className="is-danger" onClick={current.proceed}>그래도 로그아웃</button>
      </footer>
    </div>
  </div>
}
