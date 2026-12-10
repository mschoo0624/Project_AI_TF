import { REVIEW_CONFIRM_QUESTION } from './formationReview'
import './formationReview.css'

export default function ReviewWarningDialog({ names, message, busy = false, onConfirm, onCancel }: {
  names: string[]
  message?: string
  busy?: boolean
  onConfirm: () => void
  onCancel: () => void
}) {
  return <div className="fr-review-backdrop" onMouseDown={event => {
    if (event.target === event.currentTarget && !busy) onCancel()
  }}>
    <section className="fr-review-dialog" role="alertdialog" aria-modal="true"
      aria-labelledby="fr-review-title" aria-describedby="fr-review-description">
      <h2 id="fr-review-title">{REVIEW_CONFIRM_QUESTION}</h2>
      <div id="fr-review-description">
        {message && <p>{message}</p>}
        {names.length > 0 && <ul className="fr-review-names">{names.map(name => <li key={name}>{name}</li>)}</ul>}
        <p className="fr-review-note">검토용 표시이며 편성 자격과 우선순위에는 영향을 주지 않습니다.</p>
      </div>
      <footer>
        <button type="button" disabled={busy} onClick={onCancel}>취소</button>
        <button type="button" className="fr-review-confirm" disabled={busy} onClick={onConfirm}>
          {busy ? '처리 중…' : '계속 편성'}
        </button>
      </footer>
    </section>
  </div>
}
