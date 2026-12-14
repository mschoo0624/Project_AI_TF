import { useState } from 'react'
import type { FormEvent } from 'react'
import { scheduleColorOrder, scheduleColors } from '../dashboard/scheduleColors'
import type { Schedule, ScheduleColor } from '../dashboard/scheduleStore'
import type { Todo } from '../dashboard/todoStore'
import { useSchedules } from '../dashboard/useSchedules'
import { useTodos } from '../dashboard/useTodos'
import './myPlanner.css'

const weekdayLabels = ['일', '월', '화', '수', '목', '금', '토']
const isDate = (value: string) => /^\d{4}-\d{2}-\d{2}$/.test(value)
const toKey = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const fromKey = (key: string) => { const [y, m, d] = key.split('-').map(Number); return new Date(y, m - 1, d) }
const dayLabel = (key: string) => { const d = fromKey(key); return `${d.getMonth() + 1}월 ${d.getDate()}일 (${weekdayLabels[d.getDay()]})` }

<<<<<<< HEAD
// 마이페이지의 달력 + 할 일. 일정은 홈과 같은 저장소(useSchedules)를 씁니다.
=======
// 마이페이지의 달력 + 할 일. 일정은 홈 화면과 같은 저장소(useSchedules)를 씁니다.
>>>>>>> frontend
export default function MyPlanner({ userKey }: { userKey: string }) {
  const [schedules, setSchedules] = useSchedules(userKey)
  const [todos, setTodos] = useTodos(userKey)
  const today = toKey(new Date())

  const [selected, setSelected] = useState(today)
  const [cursor, setCursor] = useState(() => new Date(fromKey(today).getFullYear(), fromKey(today).getMonth(), 1))
  const year = cursor.getFullYear()
  const month = cursor.getMonth()
  const leading = new Date(year, month, 1).getDay()
  const cells = Array.from({ length: 42 }, (_, i) => new Date(year, month, 1 - leading + i))

  const [editingSchedule, setEditingSchedule] = useState<number | null>(null)
  const [scheduleTitle, setScheduleTitle] = useState('')
  const [scheduleDate, setScheduleDate] = useState('')
  const [scheduleColor, setScheduleColor] = useState<ScheduleColor>('normal')
  const resetScheduleForm = () => { setEditingSchedule(null); setScheduleTitle(''); setScheduleDate(''); setScheduleColor('normal') }

  const showDate = (key: string) => {
    const d = fromKey(key)
    setSelected(key)
    setCursor(new Date(d.getFullYear(), d.getMonth(), 1))
  }
  const pickDate = (key: string) => { showDate(key); resetScheduleForm() }
  const editSchedule = (schedule: Schedule) => {
    setEditingSchedule(schedule.id)
    setScheduleTitle(schedule.title)
    setScheduleDate(schedule.date)
    setScheduleColor(schedule.color)
  }
  const saveSchedule = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const title = scheduleTitle.trim()
    const date = editingSchedule === null ? selected : scheduleDate
    if (!title || !isDate(date)) return
    if (editingSchedule === null) setSchedules(prev => [...prev, { id: Date.now(), date, title, color: scheduleColor }])
    else setSchedules(prev => prev.map(item => item.id === editingSchedule ? { ...item, date, title, color: scheduleColor } : item))
    showDate(date)
    resetScheduleForm()
  }
  const removeSchedule = (id: number) => {
    setSchedules(prev => prev.filter(item => item.id !== id))
    if (editingSchedule === id) resetScheduleForm()
  }

  const [editingTodo, setEditingTodo] = useState<number | null>(null)
  const [todoTitle, setTodoTitle] = useState('')
  const [todoDue, setTodoDue] = useState('')
  const resetTodoForm = () => { setEditingTodo(null); setTodoTitle(''); setTodoDue('') }
  const editTodo = (todo: Todo) => { setEditingTodo(todo.id); setTodoTitle(todo.title); setTodoDue(todo.due) }
  const saveTodo = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const title = todoTitle.trim()
    if (!title || (todoDue && !isDate(todoDue))) return
    if (editingTodo === null) setTodos(prev => [...prev, { id: Date.now(), title, due: todoDue, done: false }])
    else setTodos(prev => prev.map(item => item.id === editingTodo ? { ...item, title, due: todoDue } : item))
    resetTodoForm()
  }
  const toggleTodo = (id: number) => setTodos(prev => prev.map(item => item.id === id ? { ...item, done: !item.done } : item))
  const removeTodo = (id: number) => {
    setTodos(prev => prev.filter(item => item.id !== id))
    if (editingTodo === id) resetTodoForm()
  }
  // 미완료 먼저, 마감일 빠른 순(마감일 없음은 뒤)
  const sortedTodos = [...todos].sort((a, b) => Number(a.done) - Number(b.done) || (a.due || '9999').localeCompare(b.due || '9999') || a.id - b.id)
  const remaining = todos.filter(item => !item.done).length

  const daySchedules = schedules.filter(item => item.date === selected)
  const dayTodos = todos.filter(item => item.due === selected)

  return <div className="mp-planner">
    <section className="mp-card" aria-labelledby="mp-calendar-title">
      <div className="mp-card-head">
        <h2 id="mp-calendar-title">내 달력</h2>
<<<<<<< HEAD
        <span>홈의 달력·주요 일정과 연동됩니다.</span>
=======
        <span>홈 화면의 달력·주요 일정과 연동됩니다.</span>
>>>>>>> frontend
      </div>
      <div className="mp-cal-nav">
        <button type="button" aria-label="이전 달" onClick={() => setCursor(new Date(year, month - 1, 1))}>‹</button>
        <strong>{year}년 {month + 1}월</strong>
        <button type="button" aria-label="다음 달" onClick={() => setCursor(new Date(year, month + 1, 1))}>›</button>
        <button type="button" className="mp-cal-today" onClick={() => pickDate(today)}>오늘</button>
      </div>
      <div className="mp-cal-grid">
        {weekdayLabels.map((label, i) => <span key={label} className={`mp-cal-weekday ${i === 0 ? 'is-sun' : i === 6 ? 'is-sat' : ''}`}>{label}</span>)}
        {cells.map(d => {
          const key = toKey(d)
          const items = [
            ...schedules.filter(item => item.date === key).map(item => ({ id: `s${item.id}`, title: item.title, color: scheduleColors[item.color].color })),
            ...todos.filter(item => item.due === key && !item.done).map(item => ({ id: `t${item.id}`, title: item.title, color: undefined })),
          ]
          const classes = ['mp-cal-day', d.getDay() === 0 ? 'is-sun' : d.getDay() === 6 ? 'is-sat' : '', d.getMonth() !== month ? 'is-other' : '', key === today ? 'is-today' : '', key === selected ? 'is-selected' : '']
          return <button type="button" key={key} className={classes.filter(Boolean).join(' ')} aria-pressed={key === selected}
            aria-label={`${dayLabel(key)}${items.length ? `, ${items.length}건` : ''}`}
            title={items.map(item => item.title).join('\n') || undefined} onClick={() => pickDate(key)}>
            <span className="mp-cal-number">{d.getDate()}</span>
            {items.slice(0, 2).map(item => <span key={item.id} className="mp-cal-item"><i className={item.color ? undefined : 'is-todo'} style={{ background: item.color }} />{item.title}</span>)}
            {items.length > 2 && <span className="mp-cal-more">+{items.length - 2}건</span>}
          </button>
        })}
      </div>

      <div className="mp-day">
        <h3>{dayLabel(selected)}</h3>
        <ul className="mp-list">
          {daySchedules.map(item => <li key={item.id}>
            <i className="mp-dot" style={{ background: scheduleColors[item.color].color }} title={scheduleColors[item.color].label} />
            <span className="mp-list-title">{item.title}</span>
            <button type="button" className="mp-link" aria-label={`${item.title} 일정 수정`} onClick={() => editSchedule(item)}>수정</button>
            <button type="button" className="mp-link is-danger" aria-label={`${item.title} 일정 삭제`} onClick={() => removeSchedule(item.id)}>삭제</button>
          </li>)}
          {dayTodos.map(item => <li key={`todo-${item.id}`} className={item.done ? 'is-done' : undefined}>
            <input type="checkbox" checked={item.done} onChange={() => toggleTodo(item.id)} aria-label={`${item.title} 완료`} />
            <span className="mp-list-title">{item.title}</span>
            <span className="mp-list-meta">할 일</span>
          </li>)}
        </ul>
        {daySchedules.length === 0 && dayTodos.length === 0 && <p className="mp-hint">등록된 일정이 없습니다.</p>}
        <form className="mp-form" onSubmit={saveSchedule}>
          {editingSchedule !== null && <input type="date" aria-label="일정 날짜" value={scheduleDate} onChange={e => setScheduleDate(e.target.value)} required />}
          <input type="text" className="mp-form-title" aria-label="일정 내용" placeholder="일정 내용" value={scheduleTitle} onChange={e => setScheduleTitle(e.target.value)} required />
          <div className="mp-swatches" role="radiogroup" aria-label="중요도 색상">
            {scheduleColorOrder.map(color => <button type="button" key={color} role="radio" aria-checked={scheduleColor === color}
              title={scheduleColors[color].label} aria-label={scheduleColors[color].label}
              style={{ background: scheduleColors[color].color }} onClick={() => setScheduleColor(color)} />)}
          </div>
          <button type="submit" className="mp-button is-primary">{editingSchedule === null ? '일정 추가' : '저장'}</button>
          {editingSchedule !== null && <button type="button" className="mp-button" onClick={resetScheduleForm}>취소</button>}
        </form>
      </div>
    </section>

    <section className="mp-card" aria-labelledby="mp-todo-title">
      <div className="mp-card-head">
        <h2 id="mp-todo-title">할 일</h2>
        <span>남은 일 {remaining}건</span>
      </div>
      <form className="mp-form" onSubmit={saveTodo}>
        <input type="text" className="mp-form-title" aria-label="할 일 내용" placeholder="해야 할 일을 입력하세요" value={todoTitle} onChange={e => setTodoTitle(e.target.value)} required />
        <label>마감일(선택)<input type="date" value={todoDue} onChange={e => setTodoDue(e.target.value)} /></label>
        <button type="submit" className="mp-button is-primary">{editingTodo === null ? '추가' : '저장'}</button>
        {editingTodo !== null && <button type="button" className="mp-button" onClick={resetTodoForm}>취소</button>}
      </form>
      <ul className="mp-list">
        {sortedTodos.map(item => <li key={item.id} className={item.done ? 'is-done' : undefined}>
          <input type="checkbox" checked={item.done} onChange={() => toggleTodo(item.id)} aria-label={`${item.title} 완료`} />
          <span className="mp-list-title">{item.title}</span>
          {item.due && <button type="button" className={`mp-list-meta${!item.done && item.due < today ? ' is-overdue' : ''}`} title="달력에서 보기" onClick={() => pickDate(item.due)}>{item.due.slice(2).replace(/-/g, '.')}</button>}
          <button type="button" className="mp-link" aria-label={`${item.title} 할 일 수정`} onClick={() => editTodo(item)}>수정</button>
          <button type="button" className="mp-link is-danger" aria-label={`${item.title} 할 일 삭제`} onClick={() => removeTodo(item.id)}>삭제</button>
        </li>)}
      </ul>
      {todos.length === 0 && <p className="mp-hint">등록된 할 일이 없습니다.</p>}
      <p className="mp-hint">일정과 할 일은 이 브라우저에 아이디별로 저장되며 서버에는 저장되지 않습니다.</p>
    </section>
  </div>
}
