import { Fragment } from 'react'
import type { ReactNode } from 'react'
import type { Hit } from './legalApi'

// LLM 답변용 최소 마크다운: **굵게**, "- " 목록, 문단, ※ 안내문
function renderInline(text: string): ReactNode[] {
  return text.split(/(\*\*.+?\*\*)/g).map((part, i) =>
    part.startsWith('**') && part.endsWith('**') && part.length > 4
      ? <strong key={i}>{part.slice(2, -2)}</strong>
      : <Fragment key={i}>{part}</Fragment>)
}

function renderBlocks(text: string): ReactNode[] {
  const blocks: ReactNode[] = []
  let list: string[] = []
  const flush = () => {
    if (list.length) blocks.push(<ul key={blocks.length}>{list.map((item, i) => <li key={i}>{renderInline(item)}</li>)}</ul>)
    list = []
  }
  for (const raw of text.split('\n')) {
    const line = raw.trim()
    if (/^[-*•]\s+/.test(line)) { list.push(line.replace(/^[-*•]\s+/, '')); continue }
    flush()
    if (!line) continue
    if (line.startsWith('※')) blocks.push(<p key={blocks.length} className="legal-chat-disclaimer">{renderInline(line)}</p>)
    else blocks.push(<p key={blocks.length}>{renderInline(line.replace(/^#+\s*/, ''))}</p>)
  }
  flush()
  return blocks
}

export function HitList({ hits, open = false }: { hits: Hit[]; open?: boolean }) {
  return <details className="legal-chat-hits" open={open}>
    <summary>근거 조문 {hits.length}건</summary>
    {hits.map(hit => <details key={hit.id} className="legal-chat-hit" open={open && hits.length <= 3}>
      <summary>
        <span>{hit.title}</span>
        {hit.status === '시행 예정' && <em className="is-upcoming">시행 예정 {hit.effective_date}</em>}
        {hit.via !== '검색' && <em>{hit.via}</em>}
      </summary>
      <div className="legal-chat-hit-meta">{hit.law_type} {hit.promulgation_no} · 시행 {hit.effective_date}{hit.chapter ? ` · ${hit.chapter}` : ''}</div>
      <div className="legal-chat-hit-body">{hit.text}</div>
    </details>)}
  </details>
}


/** LLM 답변 문단(굵게·목록·※ 안내문). 패널과 전체 화면이 같이 씁니다. */
export function AnswerText({ text }: { text: string }) {
  return <>{renderBlocks(text)}</>
}
