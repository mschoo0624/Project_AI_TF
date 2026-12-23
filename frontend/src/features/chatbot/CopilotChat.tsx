import { useEffect, useState } from 'react'
import type { FormEvent, KeyboardEvent } from 'react'
import Mascot from './Mascot'
import TodoBar from './TodoBar'
import { useTodo } from './todoStore'
import ResultTable from './ResultTable'
import { AnswerText, HitList } from './LegalAnswer'
import FeedbackButton from './FeedbackButton'
import { useStickToBottom } from './useStickToBottom'
import {
  approveProposal, askChat, cancelProposal, closeUndo, confirmUndo, downloadFile, isAssistant, isDecision, isProsecutionDraft,
  loadBriefing, loadHistory, openConversation, picksOneSquad, removeConversation, runActions, selectMessage, selectSquad, setDraft,
  setChatViewing, setMode, showHistory, startChatStore, startNewChat, startUndo, stopChat, toggleFavorite, useChat,
} from './chatStore'
import type {
  AnswerList, Assistant, ChatMode, ConversationSummary, CopilotAction, Message, PlannedAssignment, Proposal, ProposalState, UndoSkip, UndoState,
} from './chatStore'

export type { CopilotAction }

// 업무 Copilot (main app /copilot/chat) + 법령 챗봇. 상태와 요청은 모두 chatStore에 있고, 이 파일은 보여 주기만 합니다.
// 우측 패널(variant="panel")과 전체 화면(variant="page")이 같은 저장소를 보므로 어느 쪽에서 해도 똑같이 보입니다.

const EXAMPLES = [
  '오늘 현황',
  '미편성 인원들 편성해줘',
  '0년차 편성된 사람 빼줘',
  '교육 미달자 보여줘',
  '이상 데이터 점검해줘',
  '최근 변경 기록',
]

function dayGroup(iso: string) {
  const day = new Date(iso)
  const today = new Date()
  const startOf = (date: Date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()
  const days = Math.round((startOf(today) - startOf(day)) / 86_400_000)
  if (days <= 0) return '오늘'
  if (days === 1) return '어제'
  if (days < 7) return '지난 7일'
  return '이전'
}

const formatTime = (iso: string) =>
  new Date(iso).toLocaleString('ko-KR', { month: 'long', day: 'numeric', hour: '2-digit', minute: '2-digit' })

function approveLabel(proposal: Proposal) {
  if (isDecision(proposal)) {
    const verb = proposal.decision === 'reject' ? '반려' : proposal.decision === 'revoke' ? '승인 취소' : proposal.kind === 'decide_transfer' ? '확정' : '승인'
    return `${proposal.decisions.length}건 ${verb}`
  }
  if (isProsecutionDraft(proposal)) return '초안 저장'
  if (proposal.kind === 'assign_bulk') return `${proposal.assignments.length}명 승인`
  if (proposal.kind === 'release') return `${proposal.assignments.length}명 해제`
  if (proposal.kind === 'move') return '옮기기 승인'
  return '승인'
}

// 대기 표시: 규칙으로 처리되는 질문은 바로 끝나므로 3초가 지나서야 "AI 해석 중" 안내와 경과 시간을 보여 준다.
function PendingStatus() {
  const [seconds, setSeconds] = useState(0)
  useEffect(() => {
    const timer = window.setInterval(() => setSeconds(value => value + 1), 1000)
    return () => window.clearInterval(timer)
  }, [])
  return <p className="legal-chat-pending">
    <span className="legal-chat-dots" aria-hidden="true"><i /><i /><i /></span>
    {seconds < 3 ? '확인하는 중' : `AI가 질문을 해석하는 중이에요… ${seconds}초 (최대 2분 정도 걸릴 수 있어요)`}
  </p>
}

function BulkPlan({ proposal }: { proposal: Proposal }) {
  const bySquad = new Map<string, PlannedAssignment[]>()
  proposal.assignments.forEach(item => bySquad.set(item.squad_name, [...(bySquad.get(item.squad_name) ?? []), item]))
  return <div className="copilot-bulk">
    {[...bySquad.entries()].map(([squad, items]) => <details key={squad}>
      <summary>{squad} <small>{proposal.kind === 'release' ? '-' : '+'}{items.length}명</small></summary>
      <p>{items.map(item => `${item.name}(${item.person_id})`).join(', ')}</p>
    </details>)}
    {proposal.notes.map(note => <p key={note} className="copilot-bulk-note">{note}</p>)}
  </div>
}

function DecisionList({ proposal }: { proposal: Proposal }) {
  return <div className="copilot-bulk">
    <ul className="copilot-undo-steps">
      {proposal.decisions.map(item => <li key={item.id}>{item.name}({item.person_id}) <small>{item.label}</small></li>)}
    </ul>
    {proposal.notes.map(note => <p key={note} className="copilot-bulk-note">{note}</p>)}
  </div>
}

function SkippedList({ skipped }: { skipped: UndoSkip[] }) {
  if (!skipped.length) return null
  return <details className="copilot-undo-skipped">
    <summary>그대로 두는 인원 {skipped.length}명</summary>
    <ul>{skipped.map(item => <li key={item.person_id}>{item.name}({item.person_id}): {item.reason}</li>)}</ul>
  </details>
}

// 승인한 카드 아래: [되돌리기] → 무엇이 바뀌는지 미리 보여 주고 확인을 받은 뒤에만 실행합니다.
function UndoBox({ undo, onStart, onConfirm, onClose }: {
  undo?: UndoState
  onStart: () => void
  onConfirm: () => void
  onClose: () => void
}) {
  if (!undo) return <div className="copilot-proposal-actions">
    <button type="button" onClick={onStart}>↩ 되돌리기</button>
  </div>
  if (undo.status === 'done') return <div className="copilot-undo is-done">
    <p>↩ 되돌림{undo.at && <small> · {formatTime(undo.at)}</small>}</p>
    {undo.message && <p>{undo.message}</p>}
    <SkippedList skipped={undo.skipped ?? []} />
    {/* 건너뛴 인원이 있으면 마저 되돌릴 수 있습니다. 다시 연 대화에는 명단이 없어 안내 문구로 판단합니다. */}
    {(undo.skipped?.length || undo.message?.includes('건너뛰었습니다')) && <div className="copilot-proposal-actions">
      <button type="button" onClick={onStart}>↩ 남은 인원 마저 되돌리기</button>
    </div>}
  </div>
  if (undo.status === 'loading') return <p className="copilot-undo">되돌릴 내용을 확인하는 중…</p>
  const steps = undo.preview?.steps ?? []
  return <div className="copilot-undo">
    {undo.error && <p className="is-error">{undo.error}</p>}
    {steps.length > 0 ? <>
      <p><b>되돌리면 {steps.length}명이 이렇게 바뀌어요.</b></p>
      <ul className="copilot-undo-steps">
        {steps.map(step => <li key={step.person_id}>{step.name}({step.person_id}) <small>{step.now} → {step.after}</small></li>)}
      </ul>
    </> : <p><b>되돌릴 수 있는 인원이 없어요.</b> 모두 이후에 다시 바뀌었거나 원래 분대가 없어졌어요.</p>}
    <SkippedList skipped={undo.preview?.skipped ?? []} />
    <div className="copilot-proposal-actions">
      <button type="button" onClick={onClose} disabled={undo.status === 'saving'}>{steps.length ? '취소' : '닫기'}</button>
      {steps.length > 0 && <button type="button" className="is-primary" onClick={onConfirm} disabled={undo.status === 'saving'}>
        {undo.status === 'saving' ? '되돌리는 중…' : `${steps.length}명 되돌리기`}
      </button>}
    </div>
  </div>
}

function ProposalCard({ proposal, state, onSelect, onApprove, onCancel, onUndoStart, onUndoConfirm, onUndoClose }: {
  proposal: Proposal
  state: ProposalState
  onSelect: (squadId: number) => void
  onApprove: () => void
  onCancel: () => void
  onUndoStart: () => void
  onUndoConfirm: () => void
  onUndoClose: () => void
}) {
  const chosen = proposal.options.find(option => option.squad_id === state.selected)
  // 다시 연 대화에서는 어느 분대를 골랐는지 모르므로 서버가 저장한 결과 문장을 씁니다.
  const doneText = chosen && proposal.kind === 'assign_squad' ? `${chosen.squad_name}에 편성했습니다.`
    : chosen && proposal.kind === 'move' ? `${chosen.squad_name}(으)로 옮겼습니다.` : state.done?.message
  return <div className="copilot-proposal">
    <strong>{proposal.title}</strong>
    {isDecision(proposal) || isProsecutionDraft(proposal) ? <DecisionList proposal={proposal} /> : !picksOneSquad(proposal) ? <BulkPlan proposal={proposal} /> : <fieldset disabled={state.status !== 'open'}>
      <legend hidden>편성할 분대</legend>
      {proposal.options.map((option, index) => <label key={option.squad_id}>
        <input type="radio" name={`proposal-${proposal.person_id}`} checked={state.selected === option.squad_id}
          onChange={() => onSelect(option.squad_id)} />
        <span>{index === 0 && <em>추천</em>}{option.squad_name} <small>현재 {option.current_count}명 · {option.reason}</small></span>
      </label>)}
    </fieldset>}
    {state.error && <p className="is-error">{state.error}</p>}
    {state.status === 'approved' && <p className="copilot-proposal-done">
      ✓ {doneText}{state.doneAt && <small> · {formatTime(state.doneAt)}</small>}
    </p>}
    {state.status === 'approved' && !isDecision(proposal) && !isProsecutionDraft(proposal) && <UndoBox undo={state.undo} onStart={onUndoStart} onConfirm={onUndoConfirm} onClose={onUndoClose} />}
    {state.status === 'cancelled' && <p className="copilot-proposal-done">취소했습니다. 변경된 내용은 없습니다.</p>}
    {state.status === 'expired' && <p className="copilot-proposal-done">승인하지 않은 제안이에요. 지금 데이터로 다시 요청해 주세요.</p>}
    {(state.status === 'open' || state.status === 'saving') && <div className="copilot-proposal-actions">
      <button type="button" onClick={onCancel} disabled={state.status === 'saving'}>취소</button>
      <button type="button" className="is-primary" onClick={onApprove} disabled={state.status === 'saving'}>
        {state.status === 'saving' ? '저장 중…' : approveLabel(proposal)}
      </button>
    </div>}
  </div>
}

function HistoryPanel({ items, error, currentId, onOpen, onDelete, onClose }: {
  items: ConversationSummary[] | null
  error: string | null
  currentId: string | null
  onOpen: (id: string) => void
  onDelete: (id: string) => Promise<void>
  onClose: () => void
}) {
  // 휴지통을 누른 대화. 한 번 더 확인한 뒤에 지웁니다.
  const [confirming, setConfirming] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  const remove = async (id: string) => {
    setDeleting(true)
    try {
      await onDelete(id)
      setConfirming(null)
    } finally {
      setDeleting(false)
    }
  }
  const groups = new Map<string, ConversationSummary[]>()
  items?.forEach(item => groups.set(dayGroup(item.updated_at), [...(groups.get(dayGroup(item.updated_at)) ?? []), item]))
  return <div className="copilot-history" role="dialog" aria-label="지난 대화">
    <div className="copilot-history-head">
      <strong>지난 대화</strong>
      <button type="button" onClick={onClose} aria-label="지난 대화 닫기">✕</button>
    </div>
    {error && <p className="is-error">{error}</p>}
    {!error && items === null && <p className="copilot-history-empty">불러오는 중…</p>}
    {items?.length === 0 && <p className="copilot-history-empty">아직 대화가 없어요.</p>}
    {[...groups.entries()].map(([group, conversations]) => <section key={group}>
      <h4>{group}</h4>
      {conversations.map(item => confirming === item.id
        ? <div key={item.id} className="copilot-history-confirm">
          <p><b>“{item.title}”</b> 대화를 지울까요?</p>
          {item.changes > 0 && <p className="copilot-history-warn">승인한 변경은 변경 기록에 남지만, 이 대화에서 되돌리기는 더 이상 할 수 없어요.</p>}
          <div>
            <button type="button" onClick={() => setConfirming(null)} disabled={deleting}>취소</button>
            <button type="button" className="is-danger" onClick={() => remove(item.id)} disabled={deleting}>
              {deleting ? '지우는 중…' : '지우기'}
            </button>
          </div>
        </div>
        : <div key={item.id} className="copilot-history-row" aria-current={item.id === currentId ? 'true' : undefined}>
          <button type="button" className="copilot-history-open" onClick={() => onOpen(item.id)} title={formatTime(item.updated_at)}>
            <span>{item.title}</span>
            {item.changes > 0 && <em title="승인해서 데이터를 바꾼 횟수">변경 {item.changes}건</em>}
            {item.undone > 0 && <em className="is-undone" title="되돌린 횟수">되돌림 {item.undone}</em>}
          </button>
          <button type="button" className="copilot-history-delete" onClick={() => setConfirming(item.id)}
            aria-label={`“${item.title}” 대화 지우기`} title="대화 지우기">🗑</button>
        </div>)}
    </section>)}
    <p className="copilot-history-note">대화는 이 브라우저에만 보이고, 90일 뒤 지워져요. 직접 지울 수도 있어요. 데이터 변경은 변경 기록에 계속 남아요.</p>
  </div>
}

// '보류·연기 결재 대기 10건' → 큰 숫자 '10건'과 설명. 숫자가 없으면 설명만 보여 줍니다.
function splitCount(text: string) {
  const found = text.match(/\d[\d,]*\s*[건명]/)
  return found ? { big: found[0].replace(/\s+/g, ''), label: text.replace(found[0], '').replace(/\s+/g, ' ').trim() } : { big: '', label: text }
}

const todoCount = (tasks: unknown[]) => tasks.length > 0 ? `오늘 확인할 일이 ${tasks.length}건 있어요. 눌러서 바로 확인하세요.` : '오늘 확인할 일은 없어요. 궁금한 걸 물어보세요.'

const LAW_EXAMPLES = ['예비군 훈련은 1년에 최대 며칠까지 받을 수 있나요?', '훈련 소집에 응하지 않으면 처벌이 있나요?', '예비군법 시행령 제14조 내용 알려줘']


export default function CopilotChat({ variant = 'panel', revision = 0 }: {
  // panel: 우측 패널(대화 + 인라인 카드). page: 전체 화면(대화 목록·대화·결과 3단)
  variant?: 'panel' | 'page'
  revision?: number
}) {
  const page = variant === 'page'
  const origin = page ? 'page' : 'panel'
  const { messages, draft, busy, mode, selectedId, conversationId, title, historyItems, historyError, favorites, favoriteNote, briefing } = useChat()
  const todo = useTodo()
  // 지난 대화 팝업은 패널에서만 여닫는 화면 부품이라 저장소가 아니라 여기에 둡니다.
  const [historyOpen, setHistoryOpen] = useState(false)
  const { ref: logRef, onScroll: onLogScroll, follow: followLog } = useStickToBottom(messages)

  useEffect(() => { startChatStore() }, [])
  // 전체 화면이 열려 있는 동안은 대화 목록이 보이는 상태라는 걸 알립니다(안 읽은 답변 표시를 지우기 위해).
  useEffect(() => {
    if (!page) return
    setChatViewing('page', true)
    return () => setChatViewing('page', false)
  }, [page])
  // 전체 화면은 대화 목록이 늘 보이므로, 대화가 바뀌거나 답이 끝날 때마다 다시 가져옵니다.
  useEffect(() => {
    if (page && !busy) void loadHistory()
  }, [page, busy, conversationId])
  // 빈 화면(새 대화)일 때마다 오늘 확인할 일을 새로 가져옵니다.
  const isEmpty = messages.length === 0
  useEffect(() => { if (isEmpty) loadBriefing() }, [isEmpty])

  const ask = (question: string, force?: ChatMode) => { followLog(); void askChat(question, origin, force) }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (busy) stopChat()
    else ask(draft.trim())
  }
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // 한글 조합 중 Enter는 무시해야 마지막 글자가 중복 전송되지 않습니다.
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); if (!busy) ask(draft.trim()) }
  }

  const openFromHistory = async (id: string) => {
    setHistoryOpen(false)
    if (await openConversation(id)) setHistoryOpen(true)
  }

  const proposalCard = (message: Assistant) => message.proposal && message.proposalState && <ProposalCard
    proposal={message.proposal}
    state={message.proposalState}
    onSelect={squadId => selectSquad(message.id, squadId)}
    onApprove={() => void approveProposal(message.id, message.proposal!, message.proposalState!, message.traceId)}
    onCancel={() => cancelProposal(message.id)}
    onUndoStart={() => void startUndo(message.id, message.traceId)}
    onUndoConfirm={() => void confirmUndo(message.id, message.proposalState!.undo!, message.traceId)}
    onUndoClose={() => closeUndo(message.id)}
  />

  const favoritesBlock = (favorites.length > 0 || favoriteNote) && <div className="copilot-favorites" aria-label="즐겨찾기 질문">
    {favorites.map(item => <span key={item} className="copilot-favorite">
      <button type="button" disabled={busy} onClick={() => ask(item)} title={`"${item}" 보내기`}>★ {item}</button>
      <button type="button" onClick={() => toggleFavorite(item)} aria-label={`즐겨찾기에서 ${item} 지우기`} title="즐겨찾기에서 빼기">✕</button>
    </span>)}
    {favoriteNote && <small>{favoriteNote}</small>}
  </div>

  // 목록 화면(편성인원목록)으로 보냅니다. 전체 화면에서는 이 버튼을 눌렀을 때만 화면이 옮겨집니다.
  const openList = (list: AnswerList) => runActions([
    { type: 'navigate', tab: 'roster', subtab: 'people', label: null, ids: [] },
    { type: 'filter', tab: 'roster', subtab: 'people', label: list.label, ids: list.ids },
  ])

  // 👎를 누르면 이 답변을 낳은 질문(바로 앞 사용자 말풍선)과 함께 실패 기록에 남깁니다.
  const questionOf = (message: Message) => {
    const index = messages.findIndex(item => item.id === message.id)
    for (let i = index - 1; i >= 0; i -= 1) if (messages[i].role === 'user') return messages[i].text
    return ''
  }

  const renderMessage = (message: Message) => message.role === 'user'
    ? <div key={message.id} className="legal-chat-bubble is-user">
      {message.text}
      <button type="button" className={`copilot-star ${favorites.includes(message.text) ? 'is-on' : ''}`}
        onClick={() => toggleFavorite(message.text)} aria-pressed={favorites.includes(message.text)}
        title={favorites.includes(message.text) ? '즐겨찾기에서 빼기' : '즐겨찾기에 추가'}
        aria-label={favorites.includes(message.text) ? '즐겨찾기에서 빼기' : '즐겨찾기에 추가'}>
        {favorites.includes(message.text) ? '★' : '☆'}
      </button>
    </div>
    : <div key={message.id} className={`legal-chat-row${page && selectedId === message.id ? ' is-selected' : ''}`}>
      <span className="legal-chat-avatar"><Mascot size={30} mood={message.pending || (message.legal && message.legal.phase !== 'done') ? 'thinking' : 'idle'} /></span>
      <div className="legal-chat-bubble is-assistant">
        {message.route && <div className="onnuri-route">
          <span className={`is-${message.route}`}>{message.route === 'legal' ? '법령봇' : '업무봇'}</span>
        </div>}
        {(message.conditions?.length || message.unparsed?.length) ? <div className="copilot-conditions" aria-label="적용한 조건">
          <span>조건</span>
          {message.conditions?.map(condition => <b key={condition}>{condition}</b>)}
          {message.unparsed?.map(word => <b key={word} className="is-unparsed" title="이해하지 못한 말">{word}?</b>)}
        </div> : null}
        {message.legal ? <AnswerText text={message.text} /> : message.text.split('\n').map((line, index) => <p key={index}>{line}</p>)}
        {message.download && <button type="button" className="copilot-download"
          onClick={() => void downloadFile(message.id, message.download!)}>
          ⬇ 내려받기 · {message.download.filename} ({message.download.rows}건)
        </button>}
        {message.suggestions && message.suggestions.length > 0 && <div className="copilot-suggestions" aria-label="이어서 할 수 있는 일">
          {message.suggestions.map(item => <button key={item.prompt} type="button" disabled={busy} onClick={() => ask(item.prompt, 'work')}
            title={`"${item.prompt}"`}>{item.label}</button>)}
        </div>}
        {message.error && <p className="is-error">{message.error}</p>}
        {!message.pending && (message.text || message.error) && (!message.legal || message.legal.phase === 'done') && questionOf(message)
          && <FeedbackButton bot={message.route === 'legal' || message.legal ? 'law' : 'work'} question={questionOf(message)}
            answer={message.text || message.error || ''} traceId={message.traceId} />}
        {message.pending && <PendingStatus />}
        {message.legal && message.legal.phase !== 'done' && !message.text && <p className="legal-chat-pending">
          <span className="legal-chat-dots" aria-hidden="true"><i /><i /><i /></span>
          {message.legal.phase === 'searching' ? '조문 찾는 중' : '답변 쓰는 중'}
        </p>}
        {page ? <>
          {message.legal && message.legal.hits.length > 0 && <button type="button" className="onnuri-peek" onClick={() => selectMessage(message.id)}>근거 조문 {message.legal.hits.length}건 · 오른쪽에서 보기</button>}
          {message.list && message.list.ids.length > 0 && <button type="button" className="onnuri-peek" onClick={() => selectMessage(message.id)}>명단 {message.list.ids.length}명 · 표로 보기</button>}
          {message.proposal && message.proposalState && <button type="button" className="onnuri-peek" onClick={() => selectMessage(message.id)}>
            {message.proposalState.status === 'open' || message.proposalState.status === 'saving' ? '승인 대기 제안 · 오른쪽에서 확인' : '제안 처리 결과 · 오른쪽에서 보기'}
          </button>}
        </> : <>
          {message.legal && message.legal.hits.length > 0 && <HitList hits={message.legal.hits} />}
          {message.actions && message.actions.length > 0 && <button type="button" className="copilot-download"
            onClick={() => runActions(message.actions!)}>목록 화면에서 보기</button>}
          {proposalCard(message)}
        </>}
      </div>
    </div>

  const form = (className: string) => <form className={className} onSubmit={submit}>
    <textarea value={draft} onChange={event => setDraft(event.target.value)} onKeyDown={onKeyDown} rows={2} maxLength={mode === 'legal' ? 2000 : 500}
      placeholder={mode === 'legal' ? '예비군 법령에 대해 물어보세요 (Shift+Enter 줄바꿈)'
        : page ? '업무나 예비군 법령에 대해 물어보세요 (Shift+Enter 줄바꿈)' : '예: 2소대 해군 병사 보여줘 (Shift+Enter 줄바꿈)'}
      aria-label={mode === 'legal' ? '법령 질문' : '업무 요청'} />
    <button type="submit" disabled={!busy && !draft.trim()} aria-label={busy ? '답변 멈추기' : '보내기'}
      title={busy ? '답변 받기를 멈춥니다' : undefined}>{busy ? '■' : '➤'}</button>
  </form>

  if (page) {
    const assistants = messages.filter(isAssistant)
    const selected = assistants.find(item => item.id === selectedId) ?? assistants.at(-1) ?? null
    const waiting = assistants.filter(item => item.proposal && item.proposalState && (item.proposalState.status === 'open' || item.proposalState.status === 'saving'))
    const finished = assistants.filter(item => item.proposal && item.proposalState?.status === 'approved').reverse()
    const selectedOnly = selected && selected.proposal && selected.proposalState
      && !waiting.includes(selected) && !finished.includes(selected) ? selected : null
    const tasks = todo.items.filter(item => item.task !== false)
    const notes = todo.items.filter(item => item.task === false)
    const hasRight = waiting.length > 0 || finished.length > 0 || selectedOnly
      || (selected?.legal && selected.legal.hits.length > 0) || (selected?.list && selected.list.ids.length > 0)
    return <div className="onnuri-page">
      <aside className="onnuri-left" aria-label="대화 목록">
        <button type="button" className="onnuri-new" onClick={startNewChat} disabled={busy || (messages.length === 0 && !conversationId)}>+ 새 대화</button>
        <HistoryPanel items={historyItems} error={historyError} currentId={conversationId}
          onOpen={id => void openConversation(id)} onDelete={removeConversation} onClose={() => undefined} />
        {favoritesBlock}
      </aside>

      <section className="onnuri-center" aria-label="대화">
        <header className="onnuri-center-head">
          <Mascot size={38} mood={busy ? 'thinking' : 'idle'} />
          <strong title={title ?? undefined}>{title ?? '새 대화'}</strong>
          <nav className="onnuri-modes" aria-label="답변 방식">
            {([['work', '업무'], ['legal', '법령']] as const).map(([value, label]) =>
              <button key={value} type="button" aria-pressed={mode === value} onClick={() => setMode(value)}
                title={value === 'work' ? '업무봇에게 묻기 (인원·결재·편성)' : '법령봇에게 묻기 (예비군법·시행령·시행규칙)'}>{label}</button>)}
          </nav>
        </header>
        <div className="legal-chat-log onnuri-log" ref={logRef} onScroll={onLogScroll} aria-live="polite">
          {messages.length === 0 ? <div className="onnuri-home">
            <Mascot size={96} mood="wave" />
            <h2>안녕하세요, 온누리예요</h2>
            <p>{todo.loaded && !todo.error
              ? todoCount(tasks) : '인원 조회, 결재 처리, 현황 점검, 예비군 법령 질문까지 도와드려요.'}</p>
            {tasks.length > 0 && <div className="onnuri-cards" aria-label="오늘 확인할 일">
              {tasks.map(item => { const { big, label } = splitCount(item.text); return <button key={item.prompt} type="button" disabled={busy}
                onClick={() => ask(item.prompt, 'work')} title={`"${item.prompt}"`}>
                <strong>{big || '확인'}</strong><span>{label}</span>
              </button> })}
            </div>}
            {notes.length > 0 && <p className="onnuri-notes">{notes.map(item => item.text).join(' · ')}</p>}
            {([['지난번에 하다 만 일', briefing.unfinished], ['자주 쓰는 요청', briefing.frequent]] as const).map(([heading, list]) => list.length > 0 &&
              <div key={heading} className="onnuri-chip-group" aria-label={heading}>
                <b>{heading}</b>
                <div>{list.map(item => <button key={item.prompt} type="button" disabled={busy} onClick={() => ask(item.prompt, 'work')}>{item.text}</button>)}</div>
              </div>)}
            <div className="onnuri-chip-group" aria-label="예시 질문">
              <b>이런 걸 물어보세요</b>
              <div>
                {EXAMPLES.map(example => <button key={example} type="button" disabled={busy} onClick={() => ask(example, 'work')}>{example}</button>)}
                {LAW_EXAMPLES.map(example => <button key={example} type="button" className="is-law" disabled={busy} onClick={() => ask(example, 'legal')}>⚖ {example}</button>)}
              </div>
            </div>
          </div> : messages.map(renderMessage)}
        </div>
        {form('legal-chat-form onnuri-form')}
      </section>

      <aside className="onnuri-right" aria-label="결과와 근거">
        <h3>결과 · 근거</h3>
        {waiting.length > 0 && <section className="onnuri-block">
          <h4>승인 대기 제안 <b>{waiting.length}</b></h4>
          {waiting.map(item => <div key={item.id} className="onnuri-proposal">
            <p className="onnuri-ctx">“{item.question}”</p>
            {proposalCard(item)}
          </div>)}
        </section>}
        {selected?.legal && selected.legal.hits.length > 0 && <section className="onnuri-block">
          <h4>근거 조문</h4>
          <p className="onnuri-ctx">“{selected.question}”</p>
          <HitList hits={selected.legal.hits} open />
        </section>}
        {selected?.list && selected.list.ids.length > 0 && <section className="onnuri-block">
          <h4>답변 명단</h4>
          <p className="onnuri-ctx">“{selected.question}”</p>
          <ResultTable label={selected.list.label} ids={selected.list.ids} revision={revision}
            onOpenList={() => openList(selected.list!)}
            onOpenPerson={(id, name) => openList({ label: name, ids: [id] })} />
        </section>}
        {selectedOnly && <section className="onnuri-block">
          <h4>선택한 제안</h4>
          <p className="onnuri-ctx">“{selectedOnly.question}”</p>
          {proposalCard(selectedOnly)}
        </section>}
        {finished.length > 0 && <section className="onnuri-block">
          <h4>처리한 변경 <b>{finished.length}</b></h4>
          {finished.map(item => <div key={item.id} className="onnuri-proposal">
            <p className="onnuri-ctx">“{item.question}”</p>
            {proposalCard(item)}
          </div>)}
          <p className="onnuri-muted">승인한 변경은 변경 기록에 남아요.</p>
        </section>}
        {!hasRight && <p className="onnuri-muted onnuri-empty">답변에 명단·근거 조문·승인할 제안이 있으면 여기에 크게 보여 드려요.</p>}
        <p className="onnuri-muted onnuri-footnote">법령봇 답변은 이 브라우저 화면에만 남고 대화 목록에는 저장되지 않아요. 법령 정보 제공 목적이며 법률 자문이 아닙니다.</p>
      </aside>
    </div>
  }

  return <>
    <div className="copilot-bar">
      <button type="button" onClick={() => { if (historyOpen) setHistoryOpen(false); else { setHistoryOpen(true); void showHistory() } }} aria-expanded={historyOpen}
        title="지난 대화">☰ 지난 대화</button>
      <span title={title ?? undefined}>{title ?? '새 대화'}</span>
      <button type="button" onClick={startNewChat} disabled={busy || (messages.length === 0 && !conversationId)} title="새 대화 시작">+ 새 대화</button>
    </div>
    {mode === 'work' && <TodoBar onAsk={question => ask(question, 'work')} disabled={busy} />}
    <div className="copilot-main">
    {historyOpen && <HistoryPanel items={historyItems} error={historyError} currentId={conversationId}
      onOpen={id => void openFromHistory(id)} onDelete={removeConversation} onClose={() => setHistoryOpen(false)} />}
    <div className="legal-chat-log" ref={logRef} onScroll={onLogScroll} aria-live="polite">
      {messages.length === 0 && (mode === 'legal' ? <div className="legal-chat-empty">
        <Mascot size={88} mood="wave" />
        <h3>안녕하세요! 예비군 법령 도우미예요</h3>
        <p>예비군법·시행령·시행규칙 조문을 찾아서 알려드려요.<br />질문마다 따로 답하니 필요한 내용을 한 번에 적어 주세요.</p>
        <div className="legal-chat-chips">
          {[...LAW_EXAMPLES, '훈련 소집에 응하지 않으면 처벌이 있나요?'].filter((item, index, all) => all.indexOf(item) === index)
            .map(example => <button key={example} type="button" disabled={busy} onClick={() => ask(example, 'legal')}>{example}</button>)}
        </div>
      </div> : <div className="legal-chat-empty">
        <Mascot size={88} mood="wave" />
        <h3>업무 Chatbot이에요.</h3>
        <p>인원 조회, 편성·해제·결재 처리 제안, 현황·교육 미달·이상 데이터 점검을 도와드려요.<br />자주 쓰는 질문은 말풍선의 ☆를 눌러 즐겨찾기로 두세요.<br />데이터 변경은 [승인]을 눌렀을 때만 일어나고, 변경 기록에 남아요.</p>
        {([
          // '오늘 확인할 일'은 대화를 해도 사라지지 않게 창 맨 위 고정 막대(TodoBar)에 있습니다.
          ['지난번에 하다 만 일', briefing.unfinished],
          ['자주 쓰는 요청', briefing.frequent],
        ] as const).map(([heading, list]) => list.length > 0 && <div key={heading} className="copilot-briefing" aria-label={heading}>
          <b>{heading}</b>
          <div className="legal-chat-chips">
            {list.map(item => <button key={item.prompt} type="button" disabled={busy} onClick={() => ask(item.prompt, 'work')}>{item.text}</button>)}
          </div>
        </div>)}
        <div className="legal-chat-chips">
          {EXAMPLES.map(example => <button key={example} type="button" disabled={busy} onClick={() => ask(example, 'work')}>{example}</button>)}
        </div>
      </div>)}
      {messages.map(renderMessage)}
    </div>
    </div>

    {favoritesBlock}
    {form('legal-chat-form')}
  </>
}
