import { useEffect, useRef, useState } from 'react'
import type { FormEvent, KeyboardEvent } from 'react'
import Mascot from './Mascot'
import CopilotChat from './CopilotChat'
import type { CopilotAction } from './CopilotChat'
import './LegalChatbot.css'
import { useStickToBottom } from './useStickToBottom'
import { fetchRagStatus, streamLegalAnswer } from './legalApi'
import type { Hit, RagStatus } from './legalApi'
import { AnswerText, HitList } from './LegalAnswer'
import FeedbackButton from './FeedbackButton'

const EXAMPLES = [
  '예비군 훈련은 1년에 최대 며칠까지 받을 수 있나요?',
  '훈련 소집에 응하지 않으면 처벌이 있나요?',
  '예비군 훈련 때문에 회사에서 불이익을 받으면 어떻게 하나요?',
  '예비군법 시행령 제14조 내용 알려줘',
]

type Message =
  | { id: number; role: 'user'; text: string }
  | { id: number; role: 'assistant'; text: string; hits: Hit[]; phase: 'searching' | 'writing' | 'done'; error?: string }

let nextMessageId = 1

export default function LegalChatbot({ open, onClose, onOpenFull, onCopilotAction, onDataChanged }: {
  open: boolean
  onClose: () => void
  onOpenFull?: () => void
  onCopilotAction: (action: CopilotAction) => void
  onDataChanged: () => void
}) {
  const [mode, setMode] = useState<'copilot' | 'legal'>('copilot')
  const [status, setStatus] = useState<RagStatus | null>(null)
  const [statusError, setStatusError] = useState(false)
  const [messages, setMessages] = useState<Message[]>([])
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const abortRef = useRef<AbortController | null>(null)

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

  useEffect(() => () => abortRef.current?.abort(), [])

  const { ref: logRef, onScroll: onLogScroll, follow: followLog } = useStickToBottom(messages)

  const updateAssistant = (id: number, update: (message: Extract<Message, { role: 'assistant' }>) => Partial<Extract<Message, { role: 'assistant' }>>) =>
    setMessages(current => current.map(message => message.id === id && message.role === 'assistant' ? { ...message, ...update(message) } : message))

  const ask = async (question: string) => {
    if (!question || busy || !ready) return
    const answerId = nextMessageId + 1
    nextMessageId += 2
    followLog()
    setMessages(current => [...current,
      { id: answerId - 1, role: 'user', text: question },
      { id: answerId, role: 'assistant', text: '', hits: [], phase: 'searching' }])
    setDraft('')
    setBusy(true)
    const controller = new AbortController()
    abortRef.current = controller
    try {
      await streamLegalAnswer(question, controller.signal, {
        hits: hits => updateAssistant(answerId, () => ({ hits, phase: 'writing' })),
        token: text => updateAssistant(answerId, message => ({ text: message.text + text })),
        error: text => updateAssistant(answerId, () => ({ error: text })),
      })
    } catch (error) {
      if (!controller.signal.aborted) updateAssistant(answerId, () => ({ error: `오류: ${error instanceof Error ? error.message : String(error)}` }))
    } finally {
      updateAssistant(answerId, () => ({ phase: 'done' }))
      if (abortRef.current === controller) abortRef.current = null
      setBusy(false)
    }
  }

  const submit = (event: FormEvent) => { event.preventDefault(); ask(draft.trim()) }
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // 한글 조합 중 Enter는 무시해야 마지막 글자가 중복 전송되지 않습니다.
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); ask(draft.trim()) }
  }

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
          <button type="button" aria-pressed={mode === 'copilot'} onClick={() => setMode('copilot')}>업무</button>
          <button type="button" aria-pressed={mode === 'legal'} onClick={() => setMode('legal')}>법령</button>
        </nav>
        {mode === 'legal' && <p className={statusError || status?.error ? 'is-error' : undefined}>{statusText}</p>}
      </div>
      <div className="legal-chat-header-actions">
        {mode === 'legal' && messages.length > 0 && <button type="button" onClick={() => { abortRef.current?.abort(); setMessages([]) }}>새 대화</button>}
        {onOpenFull && <button type="button" onClick={onOpenFull} aria-label="온누리 AI 전체 화면으로 열기" title="전체 화면으로 열기">⤢ 전체 화면</button>}
        <button type="button" onClick={onClose} aria-label="챗봇 닫기" title="닫기">✕</button>
      </div>
    </header>

    {mode === 'copilot' ? <CopilotChat onAction={onCopilotAction} onDataChanged={onDataChanged} /> : <>
    <div className="legal-chat-log" ref={logRef} onScroll={onLogScroll} aria-live="polite">
      {messages.length === 0 && <div className="legal-chat-empty">
        <Mascot size={88} mood="wave" />
        <h3>안녕하세요! 예비군 법령 도우미예요</h3>
        <p>예비군법·시행령·시행규칙 조문을 찾아서 알려드려요.<br />질문마다 따로 답하니 필요한 내용을 한 번에 적어 주세요.</p>
        <div className="legal-chat-chips">
          {EXAMPLES.map(example => <button key={example} type="button" disabled={!ready || busy} onClick={() => ask(example)}>{example}</button>)}
        </div>
      </div>}
      {messages.map((message, index) => message.role === 'user'
        ? <div key={message.id} className="legal-chat-bubble is-user">{message.text}</div>
        : <div key={message.id} className="legal-chat-row">
          <span className="legal-chat-avatar"><Mascot size={30} mood={message.phase === 'done' ? 'idle' : 'thinking'} /></span>
          <div className="legal-chat-bubble is-assistant">
            {message.text && <AnswerText text={message.text} />}
            {message.error && <p className="is-error">{message.error}</p>}
            {message.phase !== 'done' && !message.text && <p className="legal-chat-pending">
              <span className="legal-chat-dots" aria-hidden="true"><i /><i /><i /></span>
              {message.phase === 'searching' ? '조문 찾는 중' : '답변 쓰는 중'}
            </p>}
            {message.hits.length > 0 && <HitList hits={message.hits} />}
            {message.phase === 'done' && (message.text || message.error) && messages[index - 1]?.role === 'user'
              && <FeedbackButton bot="law" question={messages[index - 1].text} answer={message.text || message.error || ''} />}
          </div>
        </div>)}
    </div>

    <form className="legal-chat-form" onSubmit={submit}>
      <textarea value={draft} onChange={event => setDraft(event.target.value)} onKeyDown={onKeyDown} rows={2} maxLength={2000}
        placeholder={ready ? '궁금한 걸 물어보세요 (Shift+Enter 줄바꿈)' : '도우미 준비 중…'} disabled={!ready} aria-label="질문" />
      <button type="submit" disabled={!ready || busy || !draft.trim()} aria-label="질문 보내기">{busy ? '…' : '➤'}</button>
    </form>
    </>}
  </aside>
}
