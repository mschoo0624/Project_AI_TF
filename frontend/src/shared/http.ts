export class HttpError extends Error {
  readonly status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

/** Read FastAPI's error body once; proxy HTML and empty responses have no detail. */
export async function readErrorDetail(response: Response): Promise<unknown> {
  const body: unknown = await response.json().catch(() => null)
  return body && typeof body === 'object' && 'detail' in body ? body.detail : null
}

export const jsonRequest = (method: string, body: unknown): RequestInit => ({
  method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})
