import { useEffect, useState } from 'react'
import { errorMessage, prosecutionRequest } from './api'

export type ProsecutionQueryState<T> = {
  data: T | null
  loading: boolean
  error: string
  reload: () => void
}

export function useProsecutionQuery<T>(path: string, revision = 0): ProsecutionQueryState<T> {
  const [data, setData] = useState<T | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [retryRevision, setRetryRevision] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    prosecutionRequest<T>(path, { signal: controller.signal })
      .then(result => { if (!controller.signal.aborted) setData(result) })
      .catch(cause => { if (!controller.signal.aborted) setError(errorMessage(cause)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [path, revision, retryRevision])

  return { data, loading, error, reload: () => setRetryRevision(value => value + 1) }
}
