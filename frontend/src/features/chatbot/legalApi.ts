// 법령 챗봇(RAG) 공용 부분(통신): 대화 저장소(chatStore)가 씁니다.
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
