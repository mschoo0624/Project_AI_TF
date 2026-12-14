import CopilotChat from './CopilotChat'
import type { CopilotAction } from './CopilotChat'
import './LegalChatbot.css'
import './OnnuriPage.css'

// AI 온누리 전체 화면. 왼쪽 대화 목록, 가운데 대화(업무봇·법령봇 자동 구분), 오른쪽 결과·근거·승인 카드.
// 우측 패널과 같은 업무 대화(서버에 저장)를 이어서 쓰므로, 한쪽에서 하던 대화를 다른 쪽에서 열 수 있습니다.
export default function OnnuriPage({ onCopilotAction, onDataChanged, revision }: {
  onCopilotAction: (action: CopilotAction) => void
  onDataChanged: () => void
  revision: number
}) {
  return <section className="onnuri-shell" aria-label="AI 온누리">
    <CopilotChat variant="page" onAction={onCopilotAction} onDataChanged={onDataChanged} revision={revision} />
  </section>
}
