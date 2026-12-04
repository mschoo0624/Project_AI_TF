// 법령 챗봇(RAG) 공용 부분(통신·질문 분류): 우측 패널(LegalChatbot)과 전체 화면(온누리 AI)이 같이 씁니다.
// 예비군 법령 RAG 서버 (통합 백엔드의 /rag-api). vite.config.ts의 프록시를 거칩니다.
export const RAG_API_BASE = import.meta.env.VITE_RAG_API_BASE_URL ?? '/rag-api'

export type Hit = {
  id: string
  title: string
  law_type: string
  promulgation_no: string
  effective_date: string
  status: string
  chapter: string | null
  text: string
  via: string
}

export type RagStatus = { ready: boolean; error: string | null; llm?: string | null; articles?: number; reference_date?: string }

type StreamEvent =
  | { type: 'hits'; hits: Hit[] }
  | { type: 'token'; text: string }
  | { type: 'error'; text: string }

export async function fetchRagStatus(signal?: AbortSignal): Promise<RagStatus> {
  const response = await fetch(`${RAG_API_BASE}/api/status`, { cache: 'no-store', signal })
  if (!response.ok) throw new Error(response.statusText)
  return await response.json() as RagStatus
}

/** 법령 질문을 보내고 조문(hits)과 답변 조각(token)을 오는 대로 넘깁니다. 오류는 throw합니다. */
export async function streamLegalAnswer(question: string, signal: AbortSignal, on: {
  hits: (hits: Hit[]) => void
  token: (text: string) => void
  error: (text: string) => void
}): Promise<void> {
  const response = await fetch(`${RAG_API_BASE}/api/ask/stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question }),
    signal,
  })
  if (!response.ok || !response.body) {
    const detail = await response.json().then(body => body.detail as string).catch(() => response.statusText)
    throw new Error(detail || `HTTP ${response.status}`)
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let newline: number
    while ((newline = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, newline).trim()
      buffer = buffer.slice(newline + 1)
      if (!line) continue
      const event = JSON.parse(line) as StreamEvent
      if (event.type === 'hits') on.hits(event.hits)
      else if (event.type === 'token') on.token(event.text)
      else on.error(event.text)
    }
  }
}

// 질문이 법령 질문인지 가려 업무봇·법령봇 중 어디로 보낼지 정합니다(전체 화면의 '자동').
// 업무 명령(보여줘·목록·편성·승인 …)이 있으면 업무로, 없고 법령 말투나 방법을 묻는 말투가 있으면 법령으로 보냅니다.
// 출국·전입·서류 같은 주제어만으로는 업무로 보내지 않습니다(“출국한 예비군은 어떻게 처리하나요?”는 법령 질문).
const ARTICLE_WORDS = /제\s*\d+\s*조|시행령|시행규칙|국방부령/
const WORK_COMMANDS = /보여|조회|목록|명단|편성|해제|결재|승인|반려|현황|미달|엑셀|csv|보고서|수정한|변경\s*기록|이상\s*데이터|점검|확정/i
const LAW_WORDS = /예비군법|법령|법률|조문|처벌|벌금|과태료|벌칙|징역|불이익|며칠|몇\s*일|의무|법적|법으로|규정|근거|기준/
const HOW_TO = /어떻게|어떤\s*경우|해야\s*(?:하|할|되)|처리해야|할\s*수\s*있(?:나|는지)|되나요|인가요\?|하나요\?/

export type ChatRoute = 'work' | 'legal'

export function routeQuestion(question: string): ChatRoute {
  if (ARTICLE_WORDS.test(question)) return 'legal'
  if (WORK_COMMANDS.test(question)) return 'work'
  if (LAW_WORDS.test(question) || HOW_TO.test(question)) return 'legal'
  return 'work'
}
