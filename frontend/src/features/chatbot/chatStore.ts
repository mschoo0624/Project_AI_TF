import { useSyncExternalStore } from 'react'
import { refreshTodo } from './todoStore'
import { fetchRagStatus, streamLegalAnswer } from './legalApi'
import type { Hit } from './legalApi'
import { assignmentReviewWarning, confirmProsecutionReview, transferReviewWarning } from '../resource/personStatus'
import { authenticatedFetch } from '../auth/auth'

// 온누리 AI 대화의 "한 곳" 저장소. 우측 패널과 전체 화면은 이 저장소를 보여 주기만 합니다.
//  - 어느 쪽에서 묻고 승인해도 다른 쪽에 똑같이 보입니다(대화·입력 중인 글·진행 상태·모드·대화 목록 모두).
//  - 질문과 답변 받기는 화면(컴포넌트)이 아니라 여기서 실행하므로, 창을 닫거나 다른 화면으로 가도 답변을 계속 받습니다.
// Copilot은 조회·제안만 하고, 저장은 제안 카드의 [승인]을 눌렀을 때 이 저장소가 기존 API를 직접 호출합니다.
const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api'

export type CopilotAction = {
  type: 'navigate' | 'filter' | 'highlight'
  tab: string
  subtab: 'people' | 'transfers' | null
  label: string | null
  ids: string[]
}

export type SquadOption = { squad_id: number; squad_name: string; current_count: number; reason: string }
export type PlannedAssignment = { person_id: string; name: string; squad_id: number; squad_name: string }
export type PlannedDecision = { id: number; person_id: string; name: string; label: string }
export type Proposal = {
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
export type Download = { url: string; filename: string; rows: number }
// 답변 아래의 "이어서 할 수 있는 일" 버튼. 누르면 prompt를 그대로 보내므로 직접 입력한 것과 같은 경로(제안 카드·[승인])를 탑니다.
export type Suggestion = { label: string; prompt: string }
export type BriefingItem = { text: string; prompt: string }
// unfinished=지난 대화에서 승인하지 않고 둔 제안, frequent=자주 쓰는 요청 (이 브라우저의 대화 기록에서)
export type Briefing = { items: BriefingItem[]; unfinished: BriefingItem[]; frequent: BriefingItem[] }
const NO_BRIEFING: Briefing = { items: [], unfinished: [], frequent: [] }
export type ChatResponse = {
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
export type ProposalState = {
  status: 'open' | 'saving' | 'approved' | 'cancelled' | 'expired'
  selected: number
  error?: string
  done?: ApplyResponse
  doneAt?: string
  undo?: UndoState
}
export type UndoSkip = { person_id: string; name: string; reason: string }
export type UndoPreview = { steps: { person_id: string; name: string; now: string; after: string }[]; skipped: UndoSkip[]; review_warning?: boolean }
// 되돌리기: [되돌리기] → 미리 보기(loading → preview) → [확인] → saving → done
export type UndoState = {
  status: 'loading' | 'preview' | 'saving' | 'done'
  preview?: UndoPreview
  error?: string
  message?: string
  at?: string
  skipped?: UndoSkip[]
}
export type ConversationSummary = { id: string; title: string; updated_at: string; changes: number; undone: number }
type ConversationDetail = {
  id: string
  title: string
  messages: {
    question: string; response: ChatResponse; created_at: string
    applied_at: string | null; applied_summary: string | null; undone_at: string | null; undone_summary: string | null
  }[]
}

// 업무봇 답변과 법령봇 답변이 한 대화에 섞입니다. 법령 답변(legal)은 서버에 저장되지 않아 이 브라우저 화면에만 남습니다.
export type ChatMode = 'work' | 'legal'
export type AnswerList = { label: string; ids: string[] }
export type Message =
  | { id: number; role: 'user'; text: string }
  | {
    id: number; role: 'assistant'; text: string; pending: boolean; error?: string
    proposal?: Proposal; proposalState?: ProposalState; traceId?: string
    conditions?: string[]; unparsed?: string[]; download?: Download; suggestions?: Suggestion[]
    route?: ChatMode; question?: string; list?: AnswerList | null
    // 패널이 닫힌 채 도착한 답변의 화면 이동. 답변의 [목록 화면에서 보기]로 직접 엽니다.
    actions?: CopilotAction[]
    legal?: { hits: Hit[]; phase: 'searching' | 'writing' | 'done' }
  }
export type Assistant = Extract<Message, { role: 'assistant' }>
export const isAssistant = (message: Message): message is Assistant => message.role === 'assistant'

export type ChatState = {
  messages: Message[]
  draft: string
  busy: boolean
  mode: ChatMode
  selectedId: number | null
  conversationId: string | null
  title: string | null
  historyItems: ConversationSummary[] | null
  historyError: string | null
  favorites: string[]
  favoriteNote: string | null
  briefing: Briefing
  // 창이 닫힌 사이 답변이 도착했는데 아직 못 본 상태(사이드바 아이콘에 표시)
  unread: boolean
}

// 로그인이 생기기 전까지 대화는 브라우저별 무작위 ID로 구분합니다. 저장소를 못 쓰면 이 창에서만 유지됩니다.
const CLIENT_KEY = 'copilot-client-id'
const CONVERSATION_KEY = 'copilot-conversation-id'
const FAVORITES_KEY = 'copilot-favorites'
const MAX_FAVORITES = 8

function readStorage(key: string) {
  try { return window.localStorage.getItem(key) } catch { return null }
}

function writeStorage(key: string, value: string | null) {
  try {
    if (value === null) window.localStorage.removeItem(key)
    else window.localStorage.setItem(key, value)
  } catch { /* 저장소를 못 쓰면 새로고침 때 대화가 이어지지 않을 뿐입니다. */ }
}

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

let state: ChatState = {
  messages: [], draft: '', busy: false, mode: 'work', selectedId: null,
  conversationId: readStorage(CONVERSATION_KEY), title: null,
  historyItems: null, historyError: null, favorites: readFavorites(), favoriteNote: null,
  briefing: NO_BRIEFING, unread: false,
}
const listeners = new Set<() => void>()

function setState(patch: Partial<ChatState> | ((current: ChatState) => Partial<ChatState>)) {
  state = { ...state, ...(typeof patch === 'function' ? patch(state) : patch) }
  listeners.forEach(listener => listener())
}

export function useChat(): ChatState {
  return useSyncExternalStore(
    listener => { listeners.add(listener); return () => { listeners.delete(listener) } },
    () => state,
  )
}

// 화면 이동·데이터 새로고침은 앱이 정합니다. 앱 맨 위에 늘 떠 있는 패널이 최신 함수를 등록합니다.
let handlers: { onAction: (action: CopilotAction) => void; onDataChanged: () => void } = { onAction: () => undefined, onDataChanged: () => undefined }
export function configureChat(next: typeof handlers) { handlers = next }

// 지금 누가 대화를 보고 있는지. 아무도 안 보는 사이에 답변이 끝나면 안 읽은 표시를 남깁니다.
const viewing = { panel: false, page: false }
export function setChatViewing(kind: 'panel' | 'page', active: boolean) {
  viewing[kind] = active
  if (active && state.unread) setState({ unread: false })
}
const someoneIsLooking = () => viewing.panel || viewing.page

let nextMessageId = 1
let lastList: AnswerList | null = null  // 직전 답변이 보여준 명단. "저 인원들 편성해줘"가 이 명단을 가리킵니다.
let controller: AbortController | null = null

// 답변의 명단: "저 인원들 편성해줘"가 가리키는 대상
export function listOf(result: ChatResponse): AnswerList | null {
  const action = [...result.ui_actions].reverse().find(item => item.type !== 'navigate' && item.ids.length > 0)
  return action ? { label: action.label ?? action.ids.join(', '), ids: action.ids } : null
}

// 명단 표·CSV에 쓰는 목록. 전입 대기는 아직 인원으로 등록되기 전이라 인원 표에서 찾을 수 없어서 뺀다.
function peopleListOf(result: ChatResponse) {
  return result.ui_actions.some(item => item.subtab === 'transfers') ? null : listOf(result)
}

async function errorDetail(response: Response) {
  try {
    const body = await response.json() as { detail?: unknown }
    return typeof body.detail === 'string' ? body.detail : `HTTP ${response.status}`
  } catch {
    return `HTTP ${response.status}`
  }
}

const reason = (error: unknown) => error instanceof Error ? error.message : String(error)

// 결재 카드(보류·연기 승인/반려, 전입 확정/반려): 분대 편성과 달리 되돌리기가 없고, 승인 권한이 있어야 하는 API로 보냅니다.
export const isDecision = (proposal: Proposal) => proposal.kind === 'decide_postponement' || proposal.kind === 'decide_transfer'
// 고발장 초안 카드: 목록(근거 훈련 요약)만 보여 주고, 승인하면 서버가 초안을 저장합니다. 되돌리기는 없습니다.
export const isProsecutionDraft = (proposal: Proposal) => proposal.kind === 'draft_prosecution'
// 분대를 하나 고르는 카드: 한 사람 편성, 재편성(이동)
export const picksOneSquad = (proposal: Proposal) => proposal.kind === 'assign_squad' || proposal.kind === 'move'

// 승인 시 보낼 내용: 편성·재편성은 (인원, 분대) 목록, 해제는 인원 목록
function applyBody(proposal: Proposal, selected: ProposalState, traceId?: string) {
  const assignments = picksOneSquad(proposal)
    ? [{ person_id: proposal.person_id!, squad_id: selected.selected }]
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

// ── 메시지 갱신 ─────────────────────────────────────────────

function patchAssistant(id: number, update: Partial<Assistant> | ((message: Assistant) => Partial<Assistant>)) {
  setState(current => ({
    messages: current.messages.map(message => message.id === id && isAssistant(message)
      ? { ...message, ...(typeof update === 'function' ? update(message) : update) } : message),
  }))
}

function updateProposal(id: number, update: Partial<ProposalState>) {
  setState(current => ({
    messages: current.messages.map(message => message.id === id && isAssistant(message) && message.proposalState
      ? { ...message, proposalState: { ...message.proposalState, ...update } } : message),
  }))
}

export const setDraft = (draft: string) => setState({ draft })
export const setMode = (mode: ChatMode) => setState({ mode })
export const selectMessage = (selectedId: number | null) => setState({ selectedId })
export const cancelProposal = (id: number) => updateProposal(id, { status: 'cancelled' })
export const selectSquad = (id: number, squadId: number) => updateProposal(id, { selected: squadId })
export const closeUndo = (id: number) => updateProposal(id, { undo: undefined })

// ── 질문 ────────────────────────────────────────────────────

/** 지금 받고 있는 답변을 멈춥니다. */
export function stopChat() { controller?.abort() }

function finishAnswer() {
  controller = null
  setState(current => ({ busy: false, unread: current.unread || !someoneIsLooking() }))
}

async function askWork(question: string, origin: 'panel' | 'page') {
  const answerId = nextMessageId + 1
  nextMessageId += 2
  setState(current => ({
    messages: [...current.messages,
      { id: answerId - 1, role: 'user', text: question },
      { id: answerId, role: 'assistant', text: '', pending: true, route: 'work', question }],
    selectedId: answerId, draft: '', busy: true,
  }))
  const mine = new AbortController()
  controller = mine
  try {
    const response = await authenticatedFetch(`${API_BASE}/copilot/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: question, context: lastList, client_id: clientId(), conversation_id: state.conversationId }),
      signal: mine.signal,
    })
    if (!response.ok) throw new Error(await errorDetail(response))
    const result = await response.json() as ChatResponse
    if (result.conversation_id && result.conversation_id !== state.conversationId) {
      writeStorage(CONVERSATION_KEY, result.conversation_id)
      setState({ conversationId: result.conversation_id, title: question })
    }
    // 패널에서 물었고 패널이 아직 열려 있으면 화면을 옮깁니다. 닫힌 사이 도착했으면 옮기지 않고 답변에 버튼을 둡니다.
    // 전체 화면에서는 화면을 옮기지 않고, 오른쪽 결과 칸의 [인원 목록에서 보기]로 직접 엽니다.
    const runNow = origin === 'panel' && viewing.panel
    patchAssistant(answerId, {
      text: result.message,
      pending: false,
      proposal: result.proposal ?? undefined,
      traceId: result.trace_id,
      conditions: result.conditions,
      unparsed: result.unparsed,
      download: result.download ?? undefined,
      suggestions: result.suggestions ?? [],
      list: peopleListOf(result),
      actions: origin === 'panel' && !runNow && result.ui_actions.length > 0 ? result.ui_actions : undefined,
      proposalState: result.proposal ? { status: 'open', selected: result.proposal.options[0]?.squad_id ?? 0 } : undefined,
    })
    lastList = listOf(result) ?? lastList
    if (runNow) result.ui_actions.forEach(handlers.onAction)
    void refreshTodo()  // 방금 처리한 일이 목록과 아이콘 숫자에 반영되게
  } catch (error) {
    patchAssistant(answerId, { pending: false, error: mine.signal.aborted ? '답변 받기를 멈췄어요.' : `오류: ${reason(error)}` })
  } finally {
    finishAnswer()
  }
}

// 법령 질문: 법령 챗봇(RAG)이 조문을 찾아 답합니다.
async function askLegal(question: string) {
  const answerId = nextMessageId + 1
  nextMessageId += 2
  setState(current => ({
    messages: [...current.messages,
      { id: answerId - 1, role: 'user', text: question },
      { id: answerId, role: 'assistant', text: '', pending: false, route: 'legal', question, legal: { hits: [], phase: 'searching' } }],
    selectedId: answerId, draft: '', busy: true,
  }))
  const mine = new AbortController()
  controller = mine
  try {
    const status = await fetchRagStatus(mine.signal)
    if (!status.ready) throw new Error(status.error ? `법령 챗봇을 불러오지 못했어요: ${status.error}` : '법령 챗봇이 아직 준비 중이에요. 잠시 뒤 다시 물어봐 주세요.')
    await streamLegalAnswer(question, mine.signal, {
      hits: hits => patchAssistant(answerId, { legal: { hits, phase: 'writing' } }),
      token: text => patchAssistant(answerId, message => ({ text: message.text + text })),
      error: text => patchAssistant(answerId, { error: text }),
    })
  } catch (error) {
    patchAssistant(answerId, { error: mine.signal.aborted ? '답변 받기를 멈췄어요.' : `오류: ${reason(error)}` })
  } finally {
    patchAssistant(answerId, message => ({ legal: { hits: message.legal?.hits ?? [], phase: 'done' } }))
    finishAnswer()
  }
}

/** 질문을 보냅니다. origin은 어느 화면에서 물었는지(화면 이동 여부를 정하는 데만 씁니다). */
export function askChat(question: string, origin: 'panel' | 'page', force?: ChatMode): Promise<void> {
  if (!question || state.busy) return Promise.resolve()
  return (force ?? state.mode) === 'legal' ? askLegal(question) : askWork(question, origin)
}

// ── 대화 목록 · 지난 대화 ───────────────────────────────────

// 저장된 대화를 화면 메시지로 바꿉니다. 화면 이동(ui_actions)은 다시 실행하지 않습니다.
function show(detail: ConversationDetail) {
  const restored: Message[] = detail.messages.flatMap(item => {
    const userId = nextMessageId
    nextMessageId += 2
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
        route: 'work', question: item.question, list: peopleListOf(result),
        proposal: result.proposal ?? undefined, proposalState, conditions: result.conditions, unparsed: result.unparsed,
        download: result.download ?? undefined, suggestions: result.suggestions ?? [],
      },
    ]
  })
  const last = detail.messages.at(-1)
  lastList = last ? listOf(last.response) : null
  writeStorage(CONVERSATION_KEY, detail.id)
  setState({ conversationId: detail.id, title: detail.title, messages: restored, selectedId: null })
}

function clearConversation() {
  writeStorage(CONVERSATION_KEY, null)
  lastList = null
  setState({ conversationId: null, title: null, messages: [], selectedId: null })
}

// 없거나 다른 브라우저의 대화면 null
async function fetchConversation(id: string) {
  const response = await fetch(`${API_BASE}/copilot/conversations/${encodeURIComponent(id)}?client_id=${clientId()}`)
  if (response.status === 404) return null
  if (!response.ok) throw new Error(await errorDetail(response))
  return await response.json() as ConversationDetail
}

/** 새 대화. 답변을 받는 중에는 하지 않습니다(먼저 멈추세요). */
export function startNewChat() {
  if (!state.busy) clearConversation()
}

export async function loadHistory() {
  try {
    const response = await fetch(`${API_BASE}/copilot/conversations?client_id=${clientId()}`)
    if (!response.ok) throw new Error(await errorDetail(response))
    setState({ historyItems: await response.json() as ConversationSummary[], historyError: null })
  } catch (error) {
    setState({ historyError: `목록을 불러오지 못했어요: ${reason(error)}` })
  }
}

export async function showHistory() {
  setState({ historyItems: null, historyError: null })
  await loadHistory()
}

/** 지난 대화 열기. 열 수 없으면 오류 문구를 돌려줍니다. */
export async function openConversation(id: string): Promise<string | null> {
  if (state.busy) return null
  setState({ busy: true })
  try {
    const detail = await fetchConversation(id)
    if (detail) show(detail)
    else clearConversation()  // 90일이 지나 지워진 대화
    return null
  } catch (error) {
    const message = `대화를 열지 못했어요: ${reason(error)}`
    setState({ historyError: message })
    return message
  } finally {
    setState({ busy: false })
  }
}

export async function removeConversation(id: string) {
  setState({ historyError: null })
  try {
    const response = await fetch(`${API_BASE}/copilot/conversations/${encodeURIComponent(id)}?client_id=${clientId()}`, { method: 'DELETE' })
    if (!response.ok && response.status !== 404) throw new Error(await errorDetail(response))
    setState(current => ({ historyItems: current.historyItems?.filter(item => item.id !== id) ?? null }))
    // 보고 있던 대화를 지웠으면 빈 화면으로 돌아갑니다.
    if (id === state.conversationId) clearConversation()
  } catch (error) {
    setState({ historyError: `대화를 지우지 못했어요: ${reason(error)}` })
  }
}

let started = false
/** 처음 한 번: 지난번에 보던 대화를 이어서 보여 줍니다. 서버가 꺼져 있으면 빈 화면에서 시작합니다. */
export function startChatStore() {
  if (started) return
  started = true
  const saved = readStorage(CONVERSATION_KEY)
  if (!saved) return
  fetchConversation(saved)
    .then(detail => {
      if (state.messages.length > 0 || state.busy) return  // 그사이 새로 묻기 시작했으면 덮어쓰지 않습니다.
      if (detail) show(detail)
      else clearConversation()
    })
    .catch(() => undefined)
}

/** 빈 화면(새 대화)일 때 보여 줄 "지난번에 하다 만 일"과 "자주 쓰는 요청". 못 가져와도 채팅은 그대로 씁니다. */
export function loadBriefing() {
  fetch(`${API_BASE}/copilot/briefing?client_id=${clientId()}`)
    .then(response => response.ok ? response.json() as Promise<Briefing> : NO_BRIEFING)
    .then(body => setState({ briefing: { ...NO_BRIEFING, ...body } }))
    .catch(() => setState({ briefing: NO_BRIEFING }))
}

// ── 즐겨찾기 ────────────────────────────────────────────────

export function toggleFavorite(question: string) {
  const { favorites } = state
  const exists = favorites.includes(question)
  if (!exists && favorites.length >= MAX_FAVORITES) {
    setState({ favoriteNote: `즐겨찾기는 ${MAX_FAVORITES}개까지예요. 하나를 지우고 다시 눌러 주세요.` })
    return
  }
  const next = exists ? favorites.filter(item => item !== question) : [...favorites, question]
  writeStorage(FAVORITES_KEY, JSON.stringify(next))
  setState({ favorites: next, favoriteNote: null })
}

// ── 승인 · 되돌리기 ─────────────────────────────────────────

// 파일은 서버가 잠깐만 보관하므로 다시 연 대화에서는 만료됐을 수 있습니다.
export async function downloadFile(id: number, file: Download) {
  patchAssistant(id, { error: undefined })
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
    patchAssistant(id, { error: `내려받지 못했어요: ${reason(error)}` })
  }
}

// 사용자의 클릭으로만 /copilot/apply를 호출합니다. 서버가 기존 서비스로 검증·저장하고 변경 기록을 남깁니다.
export async function approveProposal(id: number, proposal: Proposal, current: ProposalState, traceId?: string) {
  updateProposal(id, { status: 'saving', error: undefined })
  try {
    const body = applyBody(proposal, current, traceId)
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
    handlers.onDataChanged()
    void refreshTodo()
  } catch (error) {
    updateProposal(id, { status: 'open', error: `실패: ${reason(error)}` })
  }
}

// 되돌리기 1단계: 서버가 지금 데이터로 무엇이 바뀔지 계산해 보여 줍니다. 아직 아무것도 바뀌지 않습니다.
export async function startUndo(id: number, traceId?: string) {
  if (!traceId) return
  updateProposal(id, { undo: { status: 'loading' } })
  try {
    const response = await fetch(`${API_BASE}/copilot/undo/${traceId}?client_id=${clientId()}`)
    if (!response.ok) throw new Error(await errorDetail(response))
    updateProposal(id, { undo: { status: 'preview', preview: await response.json() as UndoPreview } })
  } catch (error) {
    updateProposal(id, { undo: { status: 'preview', preview: { steps: [], skipped: [] }, error: `확인하지 못했어요: ${reason(error)}` } })
  }
}

// 되돌리기 2단계: [N명 되돌리기]를 눌렀을 때만 실행합니다. 변경 기록에도 남습니다.
export async function confirmUndo(id: number, undo: UndoState, traceId?: string) {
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
    handlers.onDataChanged()
    void refreshTodo()
  } catch (error) {
    updateProposal(id, { undo: { ...undo, status: 'preview', error: `되돌리지 못했어요: ${reason(error)}` } })
  }
}

/** 답변에 붙은 화면 이동을 지금 실행합니다. */
export function runActions(actions: CopilotAction[]) { actions.forEach(handlers.onAction) }
