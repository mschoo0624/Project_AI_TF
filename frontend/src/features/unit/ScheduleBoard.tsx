// 일정 화면 공용 구성: breadcrumb·제목·버튼, 요약 카드, 월간 달력, 월간 일정 목록.
// 부대관리 > 부대 일정과 교육훈련 > 훈련일정이 함께 씁니다. 한쪽 모양을 바꾸면 둘 다 바뀝니다.
// 다른 화면의 버튼 스타일이 섞이지 않도록 이 컴포넌트들은 .sb 안에 둡니다.
import type { ReactNode } from 'react'
import '../resource/ResourceManagement.css'
import './UnitManagement.css'
import './UnitSchedulePage.css'
import { shortDate, toDateKey, todayKey } from './dates'

export type SummaryCard = { label: string; value: string | number; detail: string; icon: string; tone: 'blue' | 'orange' | 'green' | 'red'; onClick?: () => void; ariaLabel?: string }
export type CalendarEvent = { key: string; title: string; detail: string; tooltip: string; className?: string; onClick: () => void }
export type ListItem = { key: string; date: string; title: string; badges: { label: string; tone: string }[]; detail: string; onClick: () => void }

const weekdayLabels = ['일', '월', '화', '수', '목', '금', '토']

export function PageHeading({ section, title, action }: { section: string; title: string; action?: ReactNode }) {
  return <header className="unit-heading">
    <div>
      <p className="unit-breadcrumb">{section} › {title}</p>
      <h1>{title}</h1>
    </div>
    {action}
  </header>
}

export function SummaryCards({ cards }: { cards: SummaryCard[] }) {
  return <div className="rm-summary-grid unit-summary" style={{ gridTemplateColumns: `repeat(${cards.length},minmax(0,1fr))` }}>
    {cards.map(card => {
      const body = <>
        <h2><span className={`rm-summary-icon ${card.tone}`} aria-hidden="true">{card.icon}</span>{card.label}</h2>
        <strong>{card.value}</strong>
        <p>{card.detail}</p>
      </>
      return card.onClick
        ? <article className="rm-summary-card is-clickable" key={card.label} role="button" tabIndex={0} aria-label={card.ariaLabel} onClick={card.onClick}
          onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); card.onClick?.() } }}>{body}</article>
        : <article className="rm-summary-card" key={card.label}>{body}</article>
    })}
  </div>
}

/** cursor는 보여줄 달의 1일. onAddDate가 있으면 날짜 칸을 눌러 등록할 수 있습니다. */
export function MonthCalendar({ cursor, onCursorChange, legend, eventsOn, onAddDate, addLabel }: {
  cursor: Date
  onCursorChange: (next: Date) => void
  legend: { label: string; color: string }[]
  eventsOn: (dateKey: string) => CalendarEvent[]
  onAddDate?: (dateKey: string) => void
  addLabel: string
}) {
  const year = cursor.getFullYear()
  const month = cursor.getMonth()
  const leading = new Date(year, month, 1).getDay()
  const weeks = Math.ceil((leading + new Date(year, month + 1, 0).getDate()) / 7)
  const cells = Array.from({ length: weeks * 7 }, (_, i) => new Date(year, month, 1 - leading + i))
  const goToday = () => { const now = new Date(); onCursorChange(new Date(now.getFullYear(), now.getMonth(), 1)) }

  return <section className="unit-card" aria-label="월간 달력">
    <div className="unit-cal-nav">
      <button type="button" aria-label="이전 달" onClick={() => onCursorChange(new Date(year, month - 1, 1))}>‹</button>
      <strong>{year}년 {month + 1}월</strong>
      <button type="button" aria-label="다음 달" onClick={() => onCursorChange(new Date(year, month + 1, 1))}>›</button>
      <button type="button" className="unit-cal-today" onClick={goToday}>오늘</button>
      <span className="unit-cal-legend">{legend.map(item => <span key={item.label}><i style={{ background: item.color }} />{item.label}</span>)}</span>
    </div>
    <div className="unit-cal">
      <div className="unit-cal-weekdays">
        {weekdayLabels.map((label, i) => <span key={label} className={i === 0 ? 'is-sun' : i === 6 ? 'is-sat' : undefined}>{label}</span>)}
      </div>
      <div className="unit-cal-grid">
        {cells.map(d => {
          const key = toDateKey(d)
          const classes = ['unit-cal-day', d.getMonth() !== month ? 'is-other' : '', key === todayKey() ? 'is-today' : '', d.getDay() === 0 ? 'is-sun' : d.getDay() === 6 ? 'is-sat' : '', onAddDate ? 'is-clickable' : '']
          return <div key={key} className={classes.filter(Boolean).join(' ')} onClick={onAddDate ? () => onAddDate(key) : undefined}>
            <div className="unit-cal-daybar">
              <span className="unit-cal-daynum">{d.getDate()}</span>
              {onAddDate && <button type="button" className="unit-cal-add" aria-label={`${key} ${addLabel}`} onClick={event => { event.stopPropagation(); onAddDate(key) }}>＋</button>}
            </div>
            {eventsOn(key).map(item => <button type="button" key={item.key} title={item.tooltip} className={`unit-chip ${item.className ?? ''}`}
              onClick={event => { event.stopPropagation(); item.onClick() }}>
              <strong>{item.title}</strong>
              <small>{item.detail}</small>
            </button>)}
          </div>
        })}
      </div>
    </div>
  </section>
}

export function MonthList({ title, items, empty, note }: { title: string; items: ListItem[]; empty?: string; note?: string }) {
  return <section className="unit-card" aria-label="월간 일정 목록">
    <h2>{title}</h2>
    <ul className="unit-schedule-list">
      {items.map(item => <li key={item.key}>
        <button type="button" onClick={item.onClick}>
          <time dateTime={item.date}>{shortDate(item.date)}</time>
          <strong>{item.title}</strong>
          {item.badges.map(badge => <span key={badge.label} className={`unit-badge ${badge.tone}`}>{badge.label}</span>)}
          <small>{item.detail}</small>
        </button>
      </li>)}
    </ul>
    {empty && items.length === 0 && <p className="unit-empty">{empty}</p>}
    {note && <p className="unit-note">{note}</p>}
  </section>
}
