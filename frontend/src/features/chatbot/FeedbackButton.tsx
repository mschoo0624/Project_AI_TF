import { useState } from 'react'

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '/api'

// 답변 아래의 👎: 도움이 안 된 답을 실패 기록(backend/logs/failures.jsonl)에 남깁니다. 이름은 서버에서 가려집니다.
export default function FeedbackButton({ bot, question, answer, traceId }: {
  bot: 'work' | 'law'
  question: string
  answer: string
  traceId?: string
}) {
  const [state, setState] = useState<'idle' | 'sending' | 'sent' | 'failed'>('idle')
  const send = async () => {
    if (state === 'sending' || state === 'sent') return
    setState('sending')
    try {
      const response = await fetch(`${API_BASE}/copilot/feedback`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ bot, question: question.slice(0, 2000), answer: answer.slice(0, 2000), trace_id: traceId ?? null }),
      })
      setState(response.ok ? 'sent' : 'failed')
    } catch {
      setState('failed')
    }
  }
  return <button type="button" className={`legal-chat-feedback is-${state}`} onClick={send} disabled={state === 'sending' || state === 'sent'}
    title="이 답변이 도움이 안 됐어요. 개선에 참고할게요" aria-label="이 답변이 도움이 안 됐어요">
    {state === 'sent' ? '알려주셔서 고마워요' : state === 'failed' ? '보내지 못했어요 · 다시 시도' : '👎 도움이 안 됐어요'}
  </button>
}
