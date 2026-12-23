import CopilotChat from './CopilotChat'
import './LegalChatbot.css'
import './OnnuriPage.css'

// 온누리 AI 전체 화면. 왼쪽 대화 목록, 가운데 대화, 오른쪽 결과·근거·승인 카드.
// 우측 패널과 같은 저장소(chatStore)를 보여 주므로 대화·기록·입력·진행 상태가 항상 똑같습니다.
export default function OnnuriPage({ revision }: { revision: number }) {
  return <section className="onnuri-shell" aria-label="온누리 AI">
    <CopilotChat variant="page" revision={revision} />
  </section>
}
