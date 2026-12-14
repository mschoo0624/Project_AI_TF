import { useRef } from 'react'
import { ROSTER_COLUMN_MAX_WIDTH, ROSTER_COLUMN_MIN_WIDTH, clampRosterColumnWidth } from './rosterColumns'

const STEP = 10
const LARGE_STEP = 40

/** Header border that resizes a column by pointer drag, double-click (auto-fit/reset) or keyboard. */
export default function ColumnResizeHandle({ label, width, onPreview, onCommit, onAutoFit, onReset }: {
  label: string
  width: number
  onPreview: (width: number) => void
  onCommit: (width: number) => void
  onAutoFit: () => void
  onReset: () => void
}) {
  const drag = useRef<{ startX: number; startWidth: number; latest: number } | null>(null)

  return <span
    className="rm-col-resizer"
    role="separator"
    aria-orientation="vertical"
    aria-label={`${label} 열 너비`}
    aria-valuemin={ROSTER_COLUMN_MIN_WIDTH}
    aria-valuemax={ROSTER_COLUMN_MAX_WIDTH}
    aria-valuenow={width}
    aria-valuetext={`${width}px`}
    title="드래그하여 너비 조절 · 더블클릭: 내용에 맞춤/기본값 · 키보드 ←/→, Home/End, Enter: 기본값"
    tabIndex={0}
    onClick={event => event.stopPropagation()}
    onPointerDown={event => {
      if (event.button !== 0) return
      event.preventDefault()
      event.stopPropagation()
      event.currentTarget.setPointerCapture(event.pointerId)
      drag.current = { startX: event.clientX, startWidth: width, latest: width }
    }}
    onPointerMove={event => {
      if (!drag.current) return
      const next = clampRosterColumnWidth(drag.current.startWidth + event.clientX - drag.current.startX)
      drag.current.latest = next
      onPreview(next)
    }}
    onPointerUp={event => {
      if (!drag.current) return
      const { latest, startWidth } = drag.current
      drag.current = null
      event.currentTarget.releasePointerCapture(event.pointerId)
      if (latest !== startWidth) onCommit(latest)
    }}
    onPointerCancel={() => {
      if (!drag.current) return
      onPreview(drag.current.startWidth)
      drag.current = null
    }}
    onDoubleClick={event => { event.stopPropagation(); onAutoFit() }}
    onKeyDown={event => {
      const step = event.shiftKey ? LARGE_STEP : STEP
      let next: number | null = null
      if (event.key === 'ArrowLeft') next = width - step
      else if (event.key === 'ArrowRight') next = width + step
      else if (event.key === 'Home') next = ROSTER_COLUMN_MIN_WIDTH
      else if (event.key === 'End') next = ROSTER_COLUMN_MAX_WIDTH
      else if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault()
        event.stopPropagation()
        onReset()
        return
      }
      if (next === null) return
      event.preventDefault()
      event.stopPropagation()
      onCommit(clampRosterColumnWidth(next))
    }}
  />
}
