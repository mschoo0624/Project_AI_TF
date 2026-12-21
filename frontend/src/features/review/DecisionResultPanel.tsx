import { useState } from 'react'
import { analysisComplete, formatApprovalTime, submissionDates, type Proof, type Submission } from './classifierApi'
import { decisionActionLabels, decisionHistoryRows, decisionLabels } from './decisionHistory'
import EvidenceReviewPanel from './EvidenceReviewPanel'

export default function DecisionResultPanel({ submission, loading, error, onRefresh, onHighlight, onOpenAnalysis, active = true }: {
  submission: Submission; loading: boolean; error?: string; onRefresh: () => void;
  onHighlight: (proofs: Proof[]) => void; onOpenAnalysis: (id: string) => void; active?: boolean
}) {
  const [editing, setEditing] = useState<Submission | null>(null)
  const [saved, setSaved] = useState<Submission | null>(null)
  const current = saved && saved.review_revision > submission.review_revision ? saved : submission
  const cancel = () => { setEditing(null); onHighlight([]); onRefresh() }
  if (editing) return <>
    {(loading || current.review_revision !== editing.review_revision || current.analysis_state !== editing.analysis_state) &&
      <p className="review-evidence-warning" role="status">최신 처리 상태를 확인하고 있습니다. 다른 변경이 있었다면 수정 취소 후 다시 열어 주세요.</p>}
    <EvidenceReviewPanel submission={editing} active={active} onHighlight={onHighlight} onDone={() => {}} onOpenAnalysis={onOpenAnalysis}
      onCancel={cancel} onCorrected={result => { setSaved(result); setEditing(null); onRefresh() }} />
  </>
  return <div className="review-decision-result">
    <header className="review-decision-heading"><strong className={current.status}>{decisionLabels[current.status]}</strong>
      <button type="button" className="review-document-link" disabled={loading || !!error || !analysisComplete(current)} onClick={() => setEditing(current)}>결과 수정</button>
    </header>
    <p>{submissionDates(current)}</p>
    <p>처리 일시: {formatApprovalTime(current.status === 'revoked' ? current.revoked_at : current.decided_at)} (한국시간)</p>
    {current.note && <p>{current.note}</p>}
    {error && <p role="alert" className="review-action-error">{error}<button type="button" onClick={onRefresh}>다시 불러오기</button></p>}
    {!analysisComplete(current) && <p role="status">문서 분석이 완료된 후 결과를 수정할 수 있습니다.</p>}
    <section className="review-decision-history" aria-label="처리 이력"><h3>처리 이력</h3>
      {current.decision_history?.length ? current.decision_history.map((entry, index) => {
        const rows = decisionHistoryRows(entry, current.review_items, current.application_type)
        const comparing = entry.action !== 'initial' && !!entry.before
        return <details key={index} open>
          <summary>{decisionActionLabels[entry.action]} · {formatApprovalTime(entry.at)}</summary>
          <p>처리자: {entry.actor || '기록 없음'}</p>
          {entry.reason && <p>수정 사유: {entry.reason}</p>}
          {entry.legacy && <p className="review-muted">기존 기록에서 확인 가능한 처리 정보입니다.</p>}
          {rows.length > 0 ? <table aria-label={`${index + 1}번째 처리 내용`}>
            <thead><tr><th scope="col">항목</th>{comparing && <th scope="col">변경 전</th>}<th scope="col">{comparing ? '변경 후' : '처리 내용'}</th></tr></thead>
            <tbody>{rows.map(row => <tr key={row.label}><th scope="row">{row.label}</th>{comparing && <td>{row.before}</td>}<td>{row.after}</td></tr>)}</tbody>
          </table> : <p>처리 내용 변경 없음</p>}
        </details>
      }) : <p>저장된 처리 이력이 없습니다.</p>}
    </section>
  </div>
}
