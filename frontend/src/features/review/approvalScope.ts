import type { ApprovalScope, PeriodSuggestion, ReviewContext } from './classifierApi'

export type ApprovalDraft = ApprovalScope & { initialSuggestion: PeriodSuggestion | null }

export function applyApprovalContext(current: ApprovalDraft | null, profile: Pick<ReviewContext, 'application' | 'period_suggestion'>): ApprovalDraft {
  // A context refresh only updates comparison data. A draft is initialized once,
  // including unknown dates and the evidence that produced its initial suggestion.
  if (current) return current
  const application = profile.application
  const period = application?.start_date || application?.end_date ? application : profile.period_suggestion
  const ongoing = profile.period_suggestion?.end_condition === 'employment_ends'
    && (period === application ? !!application?.start_date && application.end_date === null : profile.period_suggestion.ongoing)
  return {
    start_date: period?.start_date ?? '',
    end_date: ongoing ? null : period?.end_date ?? '',
    education_record_id: application?.education_record_id ?? null,
    initialSuggestion: profile.period_suggestion ? structuredClone(profile.period_suggestion) : null,
  }
}

export function editApprovalScope(current: ApprovalDraft | null, changes: Partial<ApprovalScope>): ApprovalDraft {
  return {
    ...current ?? applyApprovalContext(null, {}), ...changes,
  }
}
