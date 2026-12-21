import { setUnsavedWork } from '../auth/unsavedWork'
import { readAuth } from '../auth/auth'
import type { Submission, SubmissionSummary } from './classifierApi'

type ReviewVersion = Pick<Submission, 'id' | 'status' | 'analysis_state' | 'review_revision'>
const drafts = new Map<string, { revision: number; checks: Record<string, boolean> }>()
const updateNotice = () => setUnsavedWork('review', drafts.size ? '아직 처리하지 않은 보류·연기 검토 내용' : null)

export function reviewDraftChecks(item: ReviewVersion): Record<string, boolean> {
  const draft = drafts.get(item.id)
  return item.status === 'pending' && (!item.analysis_state || item.analysis_state === 'completed')
    && draft?.revision === item.review_revision ? { ...draft.checks } : {}
}

export function saveReviewDraft(item: ReviewVersion, checks: Record<string, boolean>): void {
  if (item.status === 'pending' && Object.values(checks).some(Boolean)) {
    drafts.set(item.id, { revision: item.review_revision, checks: { ...checks } })
  } else drafts.delete(item.id)
  updateNotice()
}

export function discardReviewDraft(id: string): void {
  drafts.delete(id)
  updateNotice()
}

export function resetReviewDrafts(): void {
  drafts.clear()
  updateNotice()
  if (typeof window !== 'undefined') window.dispatchEvent(new Event('review-drafts-reset'))
}

// This module has the lifetime of the running app, unlike the review page.
// Keep observing logout/account changes even while another main menu is open.
if (typeof window !== 'undefined') {
  let token = readAuth()?.token
  window.addEventListener('training-auth-change', () => {
    const next = readAuth()?.token
    if (next !== token) { token = next; resetReviewDrafts() }
  })
}

export function reconcileReviewDrafts(items: SubmissionSummary[]): void {
  const current = new Map(items.map(item => [item.id, item]))
  for (const [id, draft] of drafts) {
    const item = current.get(id)
    if (!item || item.status !== 'pending' || item.review_revision !== draft.revision
        || (item.analysis_state && item.analysis_state !== 'completed')) drafts.delete(id)
  }
  updateNotice()
}
