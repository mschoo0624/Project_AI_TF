import { useEffect, useRef, useState } from 'react'
import { apiBase, authenticatedFetch } from '../training/auth'

export default function FormationCardDownloadButton({ militaryNumber, name }: { militaryNumber: string; name: string }) {
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  const downloadUrls = useRef(new Set<string>())

  useEffect(() => {
    const urls = downloadUrls.current
    return () => {
      request.current?.abort()
      urls.forEach(url => URL.revokeObjectURL(url))
      urls.clear()
    }
  }, [])

  const download = async () => {
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    setLoading(true)
    setError('')
    try {
      const response = await authenticatedFetch(`${apiBase()}/reservists/${encodeURIComponent(militaryNumber)}/formation-card.pdf?download=true`, {
        signal: controller.signal, cache: 'no-store',
      })
      if (!response.ok) {
        const data: unknown = await response.json().catch(() => null)
        const detail = data && typeof data === 'object' && 'detail' in data ? data.detail : null
        throw new Error(`${typeof detail === 'string' ? detail : '편성카드를 생성하지 못했습니다.'} (HTTP ${response.status})`)
      }
      if (!response.headers.get('Content-Type')?.toLowerCase().includes('application/pdf')) {
        throw new Error('서버가 PDF를 반환하지 않았습니다. API 연결 주소를 확인하세요.')
      }
      const pdf = await response.blob()
      if (!pdf.size) throw new Error('생성된 편성카드가 비어 있습니다. 다시 시도하세요.')
      if (controller.signal.aborted) return
      const url = URL.createObjectURL(pdf)
      downloadUrls.current.add(url)
      const link = document.createElement('a')
      link.href = url
      link.download = `예비군 편성카드_${name}_${militaryNumber}.pdf`
      document.body.append(link)
      link.click()
      link.remove()
      window.setTimeout(() => {
        if (downloadUrls.current.delete(url)) URL.revokeObjectURL(url)
      }, 1000)
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '편성카드를 다운로드하지 못했습니다.')
    } finally {
      if (!controller.signal.aborted) {
        request.current = null
        setLoading(false)
      }
    }
  }

  return <div className="rm-card-export">
    <button type="button" className="rm-btn rm-btn-primary" disabled={loading} onClick={() => void download()}>
      {loading ? '생성 중…' : '편성카드 출력'}
    </button>
    {error && <p className="rm-error" role="alert">{error}</p>}
  </div>
}
