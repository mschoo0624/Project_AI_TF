// 할 일 저장소. 일정(scheduleStore)과 같이 localStorage(아이디별)이고, 백엔드 저장으로 바꿀 때 이 객체만 교체하면 됩니다.
// due는 마감일(YYYY-MM-DD)이며, 마감일이 없으면 빈 문자열입니다.
export type Todo = { id: number; title: string; due: string; done: boolean }

export type TodoStore = {
  load(userKey: string): Todo[] | null
  save(userKey: string, todos: Todo[]): void
}
const storageKey = (userKey: string) => `project-ai-tf.todos.${userKey}`

function sanitize(raw: unknown): Todo[] | null {
  if (!Array.isArray(raw)) return null
  return raw.flatMap((item): Todo[] => {
    if (!item || typeof item !== 'object') return []
    const { id, title, due, done } = item as Partial<Todo>
    if (typeof id !== 'number' || typeof title !== 'string') return []
    return [{ id, title, due: typeof due === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(due) ? due : '', done: done === true }]
  })
}

export const localTodoStore: TodoStore = {
  load(userKey) {
    try {
      const text = window.localStorage.getItem(storageKey(userKey))
      return text ? sanitize(JSON.parse(text)) : null
    } catch { return null }
  },
  save(userKey, todos) {
    try { window.localStorage.setItem(storageKey(userKey), JSON.stringify(todos)) } catch { /* 저장 실패는 무시 */ }
  },
}
