export type ReviewWarning = { message: string; people: string[] }
export type FormationError = { review: ReviewWarning | null; message: string }

export const REVIEW_WARNING_CODE = 'review_warning_unacknowledged'
export const REVIEW_CONFIRM_QUESTION = '고발 검토 대상입니다. 편성을 계속할까요?'

/** Turns a backend error body into a message, flagging the 409 고발 검토 confirmation case. */
export function parseFormationError(status: number, data: unknown, fallback: string): FormationError {
  const detail = data && typeof data === 'object' && 'detail' in data ? (data as { detail: unknown }).detail : undefined
  if (typeof detail === 'string') return { review: null, message: detail || fallback }
  if (Array.isArray(detail)) {
    const messages = detail.map(item => item && typeof item === 'object' && 'msg' in item ? String(item.msg) : String(item))
    return { review: null, message: messages.join('; ') || fallback }
  }
  if (detail && typeof detail === 'object') {
    const record = detail as { code?: unknown; message?: unknown; people?: unknown }
    const message = typeof record.message === 'string' && record.message ? record.message : fallback
    if (status === 409 && record.code === REVIEW_WARNING_CODE) {
      const people = Array.isArray(record.people) ? record.people.map(String) : []
      return { review: { message, people }, message }
    }
    return { review: null, message }
  }
  return { review: null, message: fallback }
}

export async function readFormationError(response: Response, fallback: string): Promise<FormationError> {
  try {
    return parseFormationError(response.status, await response.json(), fallback)
  } catch {
    return { review: null, message: fallback }
  }
}

/** Names for the people in a review warning, falling back to the military number. */
export function reviewWarningNames(people: readonly string[], names: ReadonlyMap<string, string>): string[] {
  return people.map(id => {
    const name = names.get(id)
    return name ? `${name} (${id})` : id
  })
}
