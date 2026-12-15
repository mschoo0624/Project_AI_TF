import { useEffect, useRef, useState } from 'react'
import type { FormEvent, KeyboardEvent } from 'react'
import Mascot from './Mascot'
import TodoBar from './TodoBar'
import { refreshTodo, useTodo } from './todoStore'
import ResultTable from './ResultTable'
import { fetchRagStatus, routeQuestion, streamLegalAnswer } from './legalApi'
import type { ChatRoute, Hit } from './legalApi'
import { AnswerText, HitList } from './LegalAnswer'
import FeedbackButton from './FeedbackButton'
import { useStickToBottom } from './useStickToBottom'
import { assignmentReviewWarning, confirmProsecutionReview, transferReviewWarning } from '../resource/personStatus'
import { authenticatedFetch } from '../auth/auth'

// 업무 Copilot (main app /copilot/chat). Copilot은 조회·제안만 하고,
// 저장은 제안 카드의 [승인]을 눌렀을 때 이 화면이 기존 API를 직접 호출합니다.
const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api'

const EXAMPLES = [
  '오늘 현황',
  '미편성 인원들 편성해줘',
  '0년차 편성된 사람 빼줘',
  '교육 미달자 보여줘',
  '이상 데이터 점검해줘',
  '최근 변경 기록',
]

export type CopilotAction = {
  type: 'navigate' | 'filter' | 'highlight'
  tab: string
  subtab: 'people' | 'transfers' | null
  label: string | null
  ids: string[]
}

type SquadOption = { squad_id: number; squad_name: string; current_count: number; reason: string }
type PlannedAssignment = { person_id: string; name: string; squad_id: number; squad_name: string }
type PlannedDecision = { id: number; person_id: string; name: string; label: string }
type Proposal = {
  kind: 'assign_squad' | 'assign_bulk' | 'release' | 'move' | 'decide_postponement' | 'decide_transfer' | 'draft_prosecution'
  title: string
  decision: 'approve' | 'reject' | 'revoke' | null
  decisions: PlannedDecision[]
  person_id: string | null
  options: SquadOption[]
  assignments: PlannedAssignment[]
  notes: string[]
}
// 내보내기: 서버가 만든 CSV를 받는 링크. 파일은 서버가 15분만 보관합니다.
type Download = { url: string; filename: string; rows: number }
// 답변 아래의 "이어서 할 수 있는 일" 버튼. 누르면 prompt를 그대로 보내므로 직접 입력한 것과 같은 경로(제안 카드·[승인])를 탑니다.
type Suggestion = { label: string; prompt: string }
// 채팅을 열면 먼저 보여 주는 "오늘 확인할 일". prompt는 누르면 보낼 문장입니다.
type BriefingItem = { text: string; prompt: string }
// items=DB 현황, unfinished=지난 대화에서 승인하지 않고 둔 제안, frequent=자주 쓰는 요청 (둘은 이 브라우저의 대화 기록에서)
type Briefing = { items: BriefingItem[]; unfinished: BriefingItem[]; frequent: BriefingItem[] }
const NO_BRIEFING: Briefing = { items: [], unfinished: [], frequent: [] }
type ChatResponse = {
  message: string
  ui_actions: CopilotAction[]
  proposal: Proposal | null
  download?: Download | null
  suggestions?: Suggestion[]
  conditions: string[]
  unparsed: string[]
  trace_id: string
  conversation_id: string | null
}
type ApplyResponse = { message: string }
// expired: 다시 연 대화에서 승인하지 않았던 카드. 그사이 데이터가 바뀌었을 수 있어 다시 요청하게 합니다.
type ProposalState = {
  status: 'open' | 'saving' | 'approved' | 'cancelled' | 'expired'
  selected: number
  error?: string
  done?: ApplyResponse
  doneAt?: string
  undo?: UndoState
}
type UndoSkip = { person_id: string; name: string; reason: string }
type UndoPreview = { steps: { person_id: string; name: string; now: string; after: string }[]; skipped: UndoSkip[]; review_warning?: boolean }
// 되돌리기: [되돌리기] → 미리 보기(loading → preview) → [확인] → saving → done
type UndoState = {
  status: 'loading' | 'preview' | 'saving' | 'done'
  preview?: UndoPreview
  error?: string
  message?: string
  at?: string
  skipped?: UndoSkip[]
}
type ConversationSummary = { id: string; title: string; updated_at: string; changes: number; undone: number }
type ConversationDetail = {
  id: string
  title: string
  messages: {
    question: string; response: ChatResponse; created_at: string
    applied_at: string | null; applied_summary: string | null; undone_at: string | null; undone_summary: string | null
  }[]
}

// 전체 화면(온누리 AI)에서는 한 대화에 업무봇 답변과 법령봇 답변이 섞입니다. 법령 답변(legal)은 서버에 저장되지 않아 이 화면에만 남습니다.
type AnswerList = { label: string; ids: string[] }
type Message =
  | { id: number; role: 'user'; text: string }
  | {
    id: number; role: 'assistant'; text: string; pending: boolean; error?: string
    proposal?: Proposal; proposalState?: ProposalState; traceId?: string
    conditions?: string[]; unparsed?: string[]; download?: Download; suggestions?: Suggestion[]
    route?: ChatRoute; auto?: boolean; question?: string; list?: AnswerList | null
    legal?: { hits: Hit[]; phase: 'searching' | 'writing' | 'done' }
  }
type Assistant = Extract<Message, { role: 'assistant' }>
const isAssistant = (message: Message): message is Assistant => message.role === 'assistant'

// 로그인이 생기기 전까지 대화는 브라우저별 무작위 ID로 구분합니다. 저장소를 못 쓰면 이 창에서만 유지됩니다.
const CLIENT_KEY = 'copilot-client-id'
const CONVERSATION_KEY = 'copilot-conversation-id'

function readStorage(key: string) {
  try { return window.localStorage.getItem(key) } catch { return null }
}

function writeStorage(key: string, value: string | null) {
  try {
    if (value === null) window.localStorage.removeItem(key)
    else window.localStorage.setItem(key, value)
  } catch { /* 저장소를 못 쓰면 새로고침 때 대화가 이어지지 않을 뿐입니다. */ }
}

// 즐겨찾기 질문: 자주 쓰는 문장을 눌러 한 번에 보냅니다. 이 브라우저에만 저장됩니다.
const FAVORITES_KEY = 'copilot-favorites'
const MAX_FAVORITES = 8

function readFavorites(): string[] {
  try {
    const parsed: unknown = JSON.parse(readStorage(FAVORITES_KEY) ?? '[]')
    return Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === 'string').slice(0, MAX_FAVORITES) : []
  } catch { return [] }
}

let memoryClientId: string | null = null
function clientId() {
  const saved = readStorage(CLIENT_KEY) ?? memoryClientId
  if (saved) return saved
  // crypto.randomUUID는 https에서만 되므로, 내부망 http에서도 되는 getRandomValues를 씁니다.
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  const created = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  memoryClientId = created
  writeStorage(CLIENT_KEY, created)
  return created
}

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

// 답변의 명단: "저 인원들 편성해줘"가 가리키는 대상
function listOf(result: ChatResponse) {
  const action = [...result.ui_actions].reverse().find(item => item.type !== 'navigate' && item.ids.length > 0)
  return action ? { label: action.label ?? action.ids.join(', '), ids: action.ids } : null
}

async function errorDetail(response: Response) {
  try {
    const body = await response.json() as { detail?: unknown }
    return typeof body.detail === 'string' ? body.detail : `HTTP ${response.status}`
  } catch {
    return `HTTP ${response.status}`
  }
}

// 없거나 다른 브라우저의 대화면 null
async function fetchConversation(id: string) {
  const response = await fetch(`${API_BASE}/copilot/conversations/${encodeURIComponent(id)}?client_id=${clientId()}`)
  if (response.status === 404) return null
  if (!response.ok) throw new Error(await errorDetail(response))
  return await response.json() as ConversationDetail
}

// 결재 카드(보류·연기 승인/반려, 전입 확정/반려): 분대 편성과 달리 되돌리기가 없고, 승인 권한이 있어야 하는 API로 보냅니다.
const isDecision = (proposal: Proposal) => proposal.kind === 'decide_postponement' || proposal.kind === 'decide_transfer'

// 고발장 초안 카드: 목록(근거 훈련 요약)만 보여 주고, 승인하면 서버가 초안을 저장합니다. 되돌리기는 없습니다.
const isProsecutionDraft = (proposal: Proposal) => proposal.kind === 'draft_prosecution'

// 분대를 하나 고르는 카드: 한 사람 편성, 재편성(이동)
const picksOneSquad = (proposal: Proposal) => proposal.kind === 'assign_squad' || proposal.kind === 'move'

// 승인 시 보낼 내용: 편성·재편성은 (인원, 분대) 목록, 해제는 인원 목록
function applyBody(proposal: Proposal, state: ProposalState, traceId?: string) {
  const assignments = picksOneSquad(proposal)
    ? [{ person_id: proposal.person_id!, squad_id: state.selected }]
    : proposal.kind === 'assign_bulk' ? proposal.assignments.map(item => ({ person_id: item.person_id, squad_id: item.squad_id })) : []
  return {
    kind: proposal.kind,
    decision: proposal.decision,
    decision_ids: proposal.decisions.map(item => item.id),
    trace_id: traceId ?? null,
    assignments,
    person_ids: proposal.kind === 'release' ? proposal.assignments.map(item => item.person_id)
      : isProsecutionDraft(proposal) && proposal.person_id ? [proposal.person_id] : [],
  }
}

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

export default function CopilotChat({ onAction, onDataChanged, variant = 'panel', revision = 0 }: {
  onAction: (action: CopilotAction) => void
  onDataChanged: () => void
  // panel: 우측 패널(업무봇만). page: 전체 화면(대화 목록·대화·결과 3단, 업무/법령 자동 구분)
  variant?: 'panel' | 'page'
  revision?: number
}) {
  const page = variant === 'page'
  const [routeMode, setRouteMode] = useState<'auto' | ChatRoute>('auto')
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const todo = useTodo()
  const legalAbort = useRef<AbortController | null>(null)
  useEffect(() => () => legalAbort.current?.abort(), [])
  const [messages, setMessages] = useState<Message[]>([])
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const nextMessageId = useRef(1)
  // 직전 답변이 보여준 명단. "저 인원들 편성해줘"가 이 명단을 가리킵니다.
  const lastList = useRef<{ label: string; ids: string[] } | null>(null)
  // 지금 대화. 새로고침하거나 법령 탭에 다녀와도 이어서 보이도록 브라우저에 기억합니다.
  const [conversationId, setConversationId] = useState<string | null>(() => readStorage(CONVERSATION_KEY))
  const [title, setTitle] = useState<string | null>(null)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [historyItems, setHistoryItems] = useState<ConversationSummary[] | null>(null)
  const [historyError, setHistoryError] = useState<string | null>(null)
  const [favorites, setFavorites] = useState<string[]>(readFavorites)
  const [favoriteNote, setFavoriteNote] = useState<string | null>(null)

  const toggleFavorite = (question: string) => {
    const exists = favorites.includes(question)
    if (!exists && favorites.length >= MAX_FAVORITES) {
      setFavoriteNote(`즐겨찾기는 ${MAX_FAVORITES}개까지예요. 하나를 지우고 다시 눌러 주세요.`)
      return
    }
    setFavoriteNote(null)
    const next = exists ? favorites.filter(item => item !== question) : [...favorites, question]
    setFavorites(next)
    writeStorage(FAVORITES_KEY, JSON.stringify(next))
  }

  const { ref: logRef, onScroll: onLogScroll, follow: followLog } = useStickToBottom(messages)

  const remember = (id: string | null) => {
    setConversationId(id)
    writeStorage(CONVERSATION_KEY, id)
  }

  const reset = () => {
    remember(null)
    setTitle(null)
    setMessages([])
    lastList.current = null
    setHistoryOpen(false)
  }
  const startNew = () => { if (!busy) reset() }

  // 저장된 대화를 화면 메시지로 바꿉니다. 화면 이동(ui_actions)은 다시 실행하지 않습니다.
  const show = (detail: ConversationDetail) => {
    const restored: Message[] = detail.messages.flatMap(item => {
      const userId = nextMessageId.current
      nextMessageId.current += 2
      const result = item.response
      const proposalState: ProposalState | undefined = result.proposal ? item.applied_at
        ? {
          status: 'approved', selected: 0, done: { message: item.applied_summary ?? '승인했습니다.' }, doneAt: item.applied_at,
          undo: item.undone_at ? { status: 'done', at: item.undone_at, message: item.undone_summary ?? undefined } : undefined,
        }
        : { status: 'expired', selected: 0 } : undefined
      return [
        { id: userId, role: 'user', text: item.question },
        {
          id: userId + 1, role: 'assistant', text: result.message, pending: false, traceId: result.trace_id,
          route: 'work', question: item.question, list: listOf(result),
          proposal: result.proposal ?? undefined, proposalState, conditions: result.conditions, unparsed: result.unparsed,
          download: result.download ?? undefined, suggestions: result.suggestions ?? [],
        },
      ]
    })
    const last = detail.messages.at(-1)
    lastList.current = last ? listOf(last.response) : null
    remember(detail.id)
    setTitle(detail.title)
    followLog()
    setMessages(restored)
  }

  const open = async (id: string) => {
    if (busy) return
    setHistoryOpen(false)
    setBusy(true)
    try {
      const detail = await fetchConversation(id)
      if (detail) show(detail)
      else reset()  // 90일이 지나 지워진 대화
    } catch (error) {
      setHistoryError(`대화를 열지 못했어요: ${error instanceof Error ? error.message : String(error)}`)
      setHistoryOpen(true)
    } finally {
      setBusy(false)
    }
  }

  const showHistory = async () => {
    setHistoryOpen(true)
    setHistoryItems(null)
    setHistoryError(null)
    await loadHistory()
  }

  const loadHistory = async () => {
    try {
      const response = await fetch(`${API_BASE}/copilot/conversations?client_id=${clientId()}`)
      if (!response.ok) throw new Error(await errorDetail(response))
      setHistoryItems(await response.json() as ConversationSummary[])
      setHistoryError(null)
    } catch (error) {
      setHistoryError(`목록을 불러오지 못했어요: ${error instanceof Error ? error.message : String(error)}`)
    }
  }

  // 전체 화면은 대화 목록이 늘 보이므로, 대화가 바뀌거나 답이 끝날 때마다 다시 가져옵니다.
  useEffect(() => {
    if (page && !busy) void loadHistory()
  }, [page, busy, conversationId])

  const remove = async (id: string) => {
    setHistoryError(null)
    try {
      const response = await fetch(`${API_BASE}/copilot/conversations/${encodeURIComponent(id)}?client_id=${clientId()}`, { method: 'DELETE' })
      if (!response.ok && response.status !== 404) throw new Error(await errorDetail(response))
      setHistoryItems(current => current?.filter(item => item.id !== id) ?? null)
      if (id === conversationId) {
        // 보고 있던 대화를 지웠으면 빈 화면으로 돌아가되 목록은 열어 둡니다.
        remember(null)
        setTitle(null)
        setMessages([])
        lastList.current = null
      }
    } catch (error) {
      setHistoryError(`대화를 지우지 못했어요: ${error instanceof Error ? error.message : String(error)}`)
    }
  }

  // 처음 열 때 지난번 대화를 이어서 보여 줍니다.
  useEffect(() => {
    const saved = readStorage(CONVERSATION_KEY)
    if (!saved) return
    let cancelled = false
    fetchConversation(saved)
      .then(detail => { if (!cancelled) { if (detail) show(detail); else reset() } })
      .catch(() => { /* 서버가 꺼져 있으면 빈 화면에서 시작합니다. 다음 질문이 대화를 이어 갑니다. */ })
    return () => { cancelled = true }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 빈 화면(새 대화)일 때마다 오늘 확인할 일을 새로 가져옵니다. 못 가져와도 채팅은 그대로 씁니다.
  const [briefing, setBriefing] = useState<Briefing>(NO_BRIEFING)
  const isEmpty = messages.length === 0
  useEffect(() => {
    if (!isEmpty) return
    let cancelled = false
    fetch(`${API_BASE}/copilot/briefing?client_id=${clientId()}`)
      .then(response => response.ok ? response.json() as Promise<Briefing> : NO_BRIEFING)
      .then(body => { if (!cancelled) setBriefing({ ...NO_BRIEFING, ...body }) })
      .catch(() => { if (!cancelled) setBriefing(NO_BRIEFING) })
    return () => { cancelled = true }
  }, [isEmpty])

  const updateAssistant = (id: number, update: Partial<Extract<Message, { role: 'assistant' }>>) =>
    setMessages(current => current.map(message => message.id === id && message.role === 'assistant' ? { ...message, ...update } : message))
  const updateProposal = (id: number, update: Partial<ProposalState>) =>
    setMessages(current => current.map(message => message.id === id && message.role === 'assistant' && message.proposalState
      ? { ...message, proposalState: { ...message.proposalState, ...update } } : message))

  const patchAssistant = (id: number, update: (message: Assistant) => Partial<Assistant>) =>
    setMessages(current => current.map(message => message.id === id && isAssistant(message) ? { ...message, ...update(message) } : message))

  // 법령 질문: 법령 챗봇(RAG)이 조문을 찾아 답합니다. 업무 대화(서버 저장)와 달리 이 화면에만 남습니다.
  const askLegal = async (question: string, auto: boolean) => {
    const answerId = nextMessageId.current + 1
    nextMessageId.current += 2
    followLog()
    setMessages(current => [...current,
      { id: answerId - 1, role: 'user', text: question },
      { id: answerId, role: 'assistant', text: '', pending: false, route: 'legal', auto, question, legal: { hits: [], phase: 'searching' } }])
    setSelectedId(answerId)
    setDraft('')
    setBusy(true)
    const controller = new AbortController()
    legalAbort.current = controller
    const phase = (value: 'searching' | 'writing' | 'done') => (message: Assistant) => ({ legal: { hits: message.legal?.hits ?? [], phase: value } })
    try {
      const status = await fetchRagStatus(controller.signal)
      if (!status.ready) throw new Error(status.error ? `법령 챗봇을 불러오지 못했어요: ${status.error}` : '법령 챗봇이 아직 준비 중이에요. 잠시 뒤 다시 물어봐 주세요.')
      await streamLegalAnswer(question, controller.signal, {
        hits: hits => patchAssistant(answerId, () => ({ legal: { hits, phase: 'writing' } })),
        token: text => patchAssistant(answerId, message => ({ text: message.text + text })),
        error: text => patchAssistant(answerId, () => ({ error: text })),
      })
    } catch (error) {
      if (!controller.signal.aborted) patchAssistant(answerId, () => ({ error: `오류: ${error instanceof Error ? error.message : String(error)}` }))
    } finally {
      patchAssistant(answerId, phase('done'))
      if (legalAbort.current === controller) legalAbort.current = null
      setBusy(false)
    }
  }

  const ask = async (question: string, force?: ChatRoute) => {
    if (!question || busy) return
    const auto = page && !force && routeMode === 'auto'
    const route: ChatRoute = force ?? (!page ? 'work' : routeMode === 'auto' ? routeQuestion(question) : routeMode)
    if (route === 'legal') return askLegal(question, auto)
    const answerId = nextMessageId.current + 1
    nextMessageId.current += 2
    followLog()
    setMessages(current => [...current,
      { id: answerId - 1, role: 'user', text: question },
      { id: answerId, role: 'assistant', text: '', pending: true, route: 'work', auto, question }])
    setSelectedId(answerId)
    setDraft('')
    setBusy(true)
    try {
      const response = await authenticatedFetch(`${API_BASE}/copilot/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: question, context: lastList.current, client_id: clientId(), conversation_id: conversationId }),
      })
      if (!response.ok) throw new Error(await errorDetail(response))
      const result = await response.json() as ChatResponse
      if (result.conversation_id && result.conversation_id !== conversationId) {
        remember(result.conversation_id)
        setTitle(question)
      }
      updateAssistant(answerId, {
        text: result.message,
        pending: false,
        proposal: result.proposal ?? undefined,
        traceId: result.trace_id,
        conditions: result.conditions,
        unparsed: result.unparsed,
        download: result.download ?? undefined,
        suggestions: result.suggestions ?? [],
        list: listOf(result),
        proposalState: result.proposal ? { status: 'open', selected: result.proposal.options[0]?.squad_id ?? 0 } : undefined,
      })
      lastList.current = listOf(result) ?? lastList.current
      // 전체 화면에서는 화면을 옮기지 않고, 오른쪽 결과 칸의 [인원 목록에서 보기]로 직접 엽니다.
      if (!page) result.ui_actions.forEach(onAction)
      void refreshTodo()  // 방금 처리한 일이 목록과 아이콘 숫자에 반영되게
    } catch (error) {
      updateAssistant(answerId, { pending: false, error: `오류: ${error instanceof Error ? error.message : String(error)}` })
    } finally {
      setBusy(false)
    }
  }

  // 내려받기: 파일은 서버가 잠깐만 보관하므로 다시 연 대화에서는 만료됐을 수 있습니다.
  const downloadFile = async (id: number, file: Download) => {
    updateAssistant(id, { error: undefined })
    try {
      const response = await authenticatedFetch(`${API_BASE}${file.url}`)
      if (!response.ok) throw new Error(await errorDetail(response))
      const href = URL.createObjectURL(await response.blob())
      const link = document.createElement('a')
      link.href = href
      link.download = file.filename
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(href), 10_000)
    } catch (error) {
      updateAssistant(id, { error: `내려받지 못했어요: ${error instanceof Error ? error.message : String(error)}` })
    }
  }

  // 승인: 사용자의 클릭으로만 /copilot/apply를 호출합니다. 서버가 기존 서비스로 검증·저장하고 변경 기록을 남깁니다.
  const approve = async (id: number, proposal: Proposal, state: ProposalState, traceId?: string) => {
    updateProposal(id, { status: 'saving', error: undefined })
    try {
      const body = applyBody(proposal, state, traceId)
      let flagged = false
      if (body.assignments.length > 0) {
        flagged = await assignmentReviewWarning(API_BASE, body.assignments.map(item => item.person_id))
      } else if (proposal.kind === 'decide_transfer' && proposal.decision === 'approve') {
        const warnings = await Promise.all(proposal.decisions.map(item => transferReviewWarning(API_BASE, item.id)))
        flagged = warnings.some(Boolean)
      }
      if (!confirmProsecutionReview(flagged, proposal.title)) {
        updateProposal(id, { status: 'open', error: undefined })
        return
      }
      const response = await authenticatedFetch(`${API_BASE}/copilot/${isDecision(proposal) ? 'apply-decision' : 'apply'}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!response.ok) throw new Error(await errorDetail(response))
      updateProposal(id, { status: 'approved', done: await response.json() as ApplyResponse, doneAt: new Date().toISOString() })
      onDataChanged()
      void refreshTodo()
    } catch (error) {
      updateProposal(id, { status: 'open', error: `실패: ${error instanceof Error ? error.message : String(error)}` })
    }
  }

  // 되돌리기 1단계: 서버가 지금 데이터로 무엇이 바뀔지 계산해 보여 줍니다. 아직 아무것도 바뀌지 않습니다.
  const startUndo = async (id: number, traceId?: string) => {
    if (!traceId) return
    updateProposal(id, { undo: { status: 'loading' } })
    try {
      const response = await fetch(`${API_BASE}/copilot/undo/${traceId}?client_id=${clientId()}`)
      if (!response.ok) throw new Error(await errorDetail(response))
      updateProposal(id, { undo: { status: 'preview', preview: await response.json() as UndoPreview } })
    } catch (error) {
      updateProposal(id, { undo: { status: 'preview', preview: { steps: [], skipped: [] },
        error: `확인하지 못했어요: ${error instanceof Error ? error.message : String(error)}` } })
    }
  }

  // 되돌리기 2단계: [N명 되돌리기]를 눌렀을 때만 실행합니다. 변경 기록에도 남습니다.
  const confirmUndo = async (id: number, undo: UndoState, traceId?: string) => {
    if (!traceId) return
    updateProposal(id, { undo: { ...undo, status: 'saving', error: undefined } })
    try {
      const previewResponse = await fetch(`${API_BASE}/copilot/undo/${traceId}?client_id=${clientId()}`)
      if (!previewResponse.ok) throw new Error(await errorDetail(previewResponse))
      const preview = await previewResponse.json() as UndoPreview
      if (typeof preview.review_warning !== 'boolean') throw new Error('고발 검토 경고를 확인할 수 없습니다.')
      if (!confirmProsecutionReview(preview.review_warning, '원래 분대 복귀')) {
        updateProposal(id, { undo: { ...undo, status: 'preview', preview } })
        return
      }
      const response = await authenticatedFetch(`${API_BASE}/copilot/undo/${traceId}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ client_id: clientId() }),
      })
      if (!response.ok) throw new Error(await errorDetail(response))
      const result = await response.json() as { message: string; undone_at: string; skipped: UndoSkip[] }
      updateProposal(id, { undo: { status: 'done', message: result.message, at: result.undone_at, skipped: result.skipped } })
      onDataChanged()
      void refreshTodo()
    } catch (error) {
      updateProposal(id, { undo: { ...undo, status: 'preview', error: `되돌리지 못했어요: ${error instanceof Error ? error.message : String(error)}` } })
    }
  }

  const submit = (event: FormEvent) => { event.preventDefault(); ask(draft.trim()) }
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // 한글 조합 중 Enter는 무시해야 마지막 글자가 중복 전송되지 않습니다.
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); ask(draft.trim()) }
  }

  const proposalCard = (message: Assistant) => message.proposal && message.proposalState && <ProposalCard
    proposal={message.proposal}
    state={message.proposalState}
    onSelect={squadId => updateProposal(message.id, { selected: squadId })}
    onApprove={() => approve(message.id, message.proposal!, message.proposalState!, message.traceId)}
    onCancel={() => updateProposal(message.id, { status: 'cancelled' })}
    onUndoStart={() => startUndo(message.id, message.traceId)}
    onUndoConfirm={() => confirmUndo(message.id, message.proposalState!.undo!, message.traceId)}
    onUndoClose={() => updateProposal(message.id, { undo: undefined })}
  />

  const favoritesBlock = (favorites.length > 0 || favoriteNote) && <div className="copilot-favorites" aria-label="즐겨찾기 질문">
    {favorites.map(item => <span key={item} className="copilot-favorite">
      <button type="button" disabled={busy} onClick={() => ask(item)} title={`"${item}" 보내기`}>★ {item}</button>
      <button type="button" onClick={() => toggleFavorite(item)} aria-label={`즐겨찾기에서 ${item} 지우기`} title="즐겨찾기에서 빼기">✕</button>
    </span>)}
    {favoriteNote && <small>{favoriteNote}</small>}
  </div>

  // 목록 화면(편성인원목록)으로 보냅니다. 전체 화면에서는 이 버튼을 눌렀을 때만 화면이 옮겨집니다.
  const openList = (list: AnswerList) => {
    onAction({ type: 'navigate', tab: 'roster', subtab: 'people', label: null, ids: [] })
    onAction({ type: 'filter', tab: 'roster', subtab: 'people', label: list.label, ids: list.ids })
  }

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
        {page && message.route && <div className="onnuri-route">
          <span className={`is-${message.route}`}>{message.route === 'legal' ? '법령봇' : '업무봇'}</span>
          {message.auto && message.question && <button type="button" disabled={busy}
            onClick={() => ask(message.question!, message.route === 'legal' ? 'work' : 'legal')}>
            {message.route === 'legal' ? '업무봇으로 다시 묻기' : '법령봇으로 다시 묻기'}
          </button>}
        </div>}
        {(message.conditions?.length || message.unparsed?.length) ? <div className="copilot-conditions" aria-label="적용한 조건">
          <span>조건</span>
          {message.conditions?.map(condition => <b key={condition}>{condition}</b>)}
          {message.unparsed?.map(word => <b key={word} className="is-unparsed" title="이해하지 못한 말">{word}?</b>)}
        </div> : null}
        {message.legal ? <AnswerText text={message.text} /> : message.text.split('\n').map((line, index) => <p key={index}>{line}</p>)}
        {message.download && <button type="button" className="copilot-download"
          onClick={() => downloadFile(message.id, message.download!)}>
          ⬇ 내려받기 · {message.download.filename} ({message.download.rows}건)
        </button>}
        {message.suggestions && message.suggestions.length > 0 && <div className="copilot-suggestions" aria-label="이어서 할 수 있는 일">
          {message.suggestions.map(item => <button key={item.prompt} type="button" disabled={busy} onClick={() => ask(item.prompt)}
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
          {message.legal && message.legal.hits.length > 0 && <button type="button" className="onnuri-peek" onClick={() => setSelectedId(message.id)}>근거 조문 {message.legal.hits.length}건 · 오른쪽에서 보기</button>}
          {message.list && message.list.ids.length > 0 && <button type="button" className="onnuri-peek" onClick={() => setSelectedId(message.id)}>명단 {message.list.ids.length}명 · 표로 보기</button>}
          {message.proposal && message.proposalState && <button type="button" className="onnuri-peek" onClick={() => setSelectedId(message.id)}>
            {message.proposalState.status === 'open' || message.proposalState.status === 'saving' ? '승인 대기 제안 · 오른쪽에서 확인' : '제안 처리 결과 · 오른쪽에서 보기'}
          </button>}
        </> : proposalCard(message)}
      </div>
    </div>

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
        <button type="button" className="onnuri-new" onClick={startNew} disabled={busy || (messages.length === 0 && !conversationId)}>+ 새 대화</button>
        <HistoryPanel items={historyItems} error={historyError} currentId={conversationId}
          onOpen={open} onDelete={remove} onClose={() => undefined} />
        {favoritesBlock}
      </aside>

      <section className="onnuri-center" aria-label="대화">
        <header className="onnuri-center-head">
          <Mascot size={38} mood={busy ? 'thinking' : 'idle'} />
          <strong title={title ?? undefined}>{title ?? '새 대화'}</strong>
          <nav className="onnuri-modes" aria-label="답변 방식">
            {([['auto', '자동'], ['work', '업무'], ['legal', '법령']] as const).map(([value, label]) =>
              <button key={value} type="button" aria-pressed={routeMode === value} onClick={() => setRouteMode(value)}
                title={value === 'auto' ? '질문을 보고 업무봇·법령봇을 골라요' : value === 'work' ? '모든 질문을 업무봇에게' : '모든 질문을 법령봇에게'}>{label}</button>)}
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
                onClick={() => ask(item.prompt)} title={`"${item.prompt}"`}>
                <strong>{big || '확인'}</strong><span>{label}</span>
              </button> })}
            </div>}
            {notes.length > 0 && <p className="onnuri-notes">{notes.map(item => item.text).join(' · ')}</p>}
            {([['지난번에 하다 만 일', briefing.unfinished], ['자주 쓰는 요청', briefing.frequent]] as const).map(([heading, list]) => list.length > 0 &&
              <div key={heading} className="onnuri-chip-group" aria-label={heading}>
                <b>{heading}</b>
                <div>{list.map(item => <button key={item.prompt} type="button" disabled={busy} onClick={() => ask(item.prompt)}>{item.text}</button>)}</div>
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
        <form className="legal-chat-form onnuri-form" onSubmit={submit}>
          <textarea value={draft} onChange={event => setDraft(event.target.value)} onKeyDown={onKeyDown} rows={2} maxLength={500}
            placeholder="업무나 예비군 법령에 대해 물어보세요 (Shift+Enter 줄바꿈)" aria-label="온누리 질문" />
          <button type="submit" disabled={busy || !draft.trim()} aria-label="질문 보내기">{busy ? '…' : '➤'}</button>
        </form>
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
        <p className="onnuri-muted onnuri-footnote">법령봇 답변은 이 화면에만 남고 대화 목록에는 저장되지 않아요. 법령 정보 제공 목적이며 법률 자문이 아닙니다.</p>
      </aside>
    </div>
  }

  return <>
    <div className="copilot-bar">
      <button type="button" onClick={() => historyOpen ? setHistoryOpen(false) : showHistory()} aria-expanded={historyOpen}
        title="지난 대화">☰ 지난 대화</button>
      <span title={title ?? undefined}>{title ?? '새 대화'}</span>
      <button type="button" onClick={startNew} disabled={busy || (messages.length === 0 && !conversationId)} title="새 대화 시작">+ 새 대화</button>
    </div>
    <TodoBar onAsk={ask} disabled={busy} />
    <div className="copilot-main">
    {historyOpen && <HistoryPanel items={historyItems} error={historyError} currentId={conversationId}
      onOpen={open} onDelete={remove} onClose={() => setHistoryOpen(false)} />}
    <div className="legal-chat-log" ref={logRef} onScroll={onLogScroll} aria-live="polite">
      {messages.length === 0 && <div className="legal-chat-empty">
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
            {list.map(item => <button key={item.prompt} type="button" disabled={busy} onClick={() => ask(item.prompt)}>{item.text}</button>)}
          </div>
        </div>)}
        <div className="legal-chat-chips">
          {EXAMPLES.map(example => <button key={example} type="button" disabled={busy} onClick={() => ask(example)}>{example}</button>)}
        </div>
      </div>}
      {messages.map(renderMessage)}
    </div>
    </div>

    {favoritesBlock}
    <form className="legal-chat-form" onSubmit={submit}>
      <textarea value={draft} onChange={event => setDraft(event.target.value)} onKeyDown={onKeyDown} rows={2} maxLength={500}
        placeholder="예: 2소대 해군 병사 보여줘 (Shift+Enter 줄바꿈)" aria-label="Copilot 요청" />
      <button type="submit" disabled={busy || !draft.trim()} aria-label="요청 보내기">{busy ? '…' : '➤'}</button>
    </form>
  </>
}
