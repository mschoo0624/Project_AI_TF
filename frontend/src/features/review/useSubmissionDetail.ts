import { useEffect, useState } from 'react'
import { loadSubmission, type Submission, type SubmissionSummary } from './classifierApi'

export default function useSubmissionDetail(summary: SubmissionSummary | null | undefined, revision = 0, active = true) {
  const id = summary?.id
  const version = summary ? JSON.stringify([summary.review_revision, summary.analysis_state, summary.status,
    summary.military_number, summary.confirmation_requested, summary.note, summary.reanalysis]) : ''
  const [result, setResult] = useState<{ key: string; item?: Submission; error?: string } | null>(null)
  const key = `${id ?? ''}:${version}:${revision}`
  useEffect(() => {
    if (!active || !id) return
    const controller = new AbortController()
    loadSubmission(id, controller.signal).then(item => {
      if (!controller.signal.aborted) setResult({ key, item })
    }).catch(error => {
      if (!controller.signal.aborted) setResult({ key, error: error instanceof Error ? error.message : String(error) })
    })
    return () => controller.abort()
  }, [id, key, active])
  const current = result?.key === key ? result : null
  const item = result?.item && result.item.id === id ? result.item : null
  return {
    item: item && summary ? { ...item, projectPostponementId: summary.projectPostponementId,
      status: summary.status, analysis_state: summary.analysis_state, reanalysis: summary.reanalysis,
      approved_at: summary.approved_at ?? item.approved_at } : null,
    error: current?.error ?? '',
    loading: !!id && !current,
  }
}
