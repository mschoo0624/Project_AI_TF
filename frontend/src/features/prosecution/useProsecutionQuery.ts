import { useEffect, useState } from 'react'
import { errorMessage, prosecutionRequest } from './api'

export type ProsecutionQueryState<T> = {
  data: T | null
  loading: boolean
  error: string
  reload: () => void
}

export function useProsecutionQuery<T>(path: string, revision = 0, enabled = true): ProsecutionQueryState<T> {
  const [retryRevision, setRetryRevision] = useState(0)
  const queryKey = JSON.stringify([path, revision, retryRevision])
  const [result, setResult] = useState<{ key: string; data: T | null; error: string } | null>(null)
  const current = result?.key === queryKey ? result : null

  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    prosecutionRequest<T>(path, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setResult({ key: queryKey, data, error: '' }) })
      .catch(cause => {
        if (!controller.signal.aborted) setResult({ key: queryKey, data: null, error: errorMessage(cause) })
      })
    return () => controller.abort()
  }, [path, queryKey, enabled])

  return { data: current?.data ?? null, loading: enabled && current === null, error: current?.error ?? '', reload: () => setRetryRevision(value => value + 1) }
}
