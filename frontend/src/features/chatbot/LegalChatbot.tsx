import { useEffect, useState } from 'react'
import Mascot from './Mascot'
import CopilotChat from './CopilotChat'
import type { CopilotAction } from './CopilotChat'
import './LegalChatbot.css'
import { fetchRagStatus } from './legalApi'
import type { RagStatus } from './legalApi'
import { configureChat, setChatViewing, setMode, useChat } from './chatStore'

// 우측 패널. 대화·입력·진행 상태는 전부 chatStore에 있어서 전체 화면(온누리 AI 메뉴)과 항상 같은 화면이고,
// 패널을 닫아도 답변은 뒤에서 계속 받습니다. 이 컴포넌트는 앱에 늘 떠 있으므로 화면 이동·새로고침 함수도 여기서 저장소에 등록합니다.
export default function LegalChatbot({ open, onClose, onOpenFull, onCopilotAction, onDataChanged }: {
  open: boolean
  onClose: () => void
  onOpenFull?: () => void
  onCopilotAction: (action: CopilotAction) => void
  onDataChanged: () => void
}) {
  const { mode, busy } = useChat()
  const [status, setStatus] = useState<RagStatus | null>(null)
  const [statusError, setStatusError] = useState(false)

  useEffect(() => { configureChat({ onAction: onCopilotAction, onDataChanged }) }, [onCopilotAction, onDataChanged])
  useEffect(() => {
    setChatViewing('panel', open)
    return () => setChatViewing('panel', false)
  }, [open])

  // 패널이 열려 있는 동안 모델 로딩이 끝날 때까지 상태를 확인합니다.
  const ready = status?.ready === true
  useEffect(() => {
    if (!open || ready || mode !== 'legal') return
    let cancelled = false
    let timer: number | undefined
    const check = async () => {
      try {
        const next = await fetchRagStatus()
        if (cancelled) return
        setStatus(next)
        setStatusError(false)
        if (!next.ready && !next.error) timer = window.setTimeout(check, 2000)
      } catch {
        if (cancelled) return
        setStatusError(true)
        timer = window.setTimeout(check, 3000)
      }
    }
    check()
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [open, ready, mode])

  const statusText = statusError ? '법령 챗봇 서버에 연결할 수 없습니다. (backend/RAG 실행 확인)'
    : !status ? '연결 중…'
    : status.error ? `로드 실패: ${status.error}`
    : !status.ready ? '모델을 불러오는 중… (처음 실행 시 1~2분)'
    : `${status.articles}개 조문 · 기준일 ${status.reference_date} · ${status.llm ? `LLM ${status.llm}` : 'LLM 없음 (조문 검색만)'}`

  return <aside id="legal-chat-panel" className="legal-chat" aria-label="예비군 법령 도우미" hidden={!open}>
    <header className="legal-chat-header">
      <Mascot size={42} mood={busy ? 'thinking' : 'idle'} />
      <div className="legal-chat-title">
        <nav className="legal-chat-modes" aria-label="도우미 종류">
          <button type="button" aria-pressed={mode === 'work'} onClick={() => setMode('work')}>업무</button>
          <button type="button" aria-pressed={mode === 'legal'} onClick={() => setMode('legal')}>법령</button>
        </nav>
        {mode === 'legal' && <p className={statusError || status?.error ? 'is-error' : undefined}>{statusText}</p>}
      </div>
      <div className="legal-chat-header-actions">
        {onOpenFull && <button type="button" onClick={onOpenFull} aria-label="온누리 AI 전체 화면으로 열기" title="전체 화면으로 열기">⤢ 전체 화면</button>}
        <button type="button" onClick={onClose} aria-label="챗봇 닫기" title="닫기">✕</button>
      </div>
    </header>
    <CopilotChat />
  </aside>
}
