import { useCallback, useEffect, useRef, useState } from 'react'
import { localTodoStore } from './todoStore'
import type { Todo } from './todoStore'

// 저장소를 바꾸려면(예: 백엔드) 여기의 store만 교체합니다.
const store = localTodoStore

export function useTodos(userKey: string) {
  const [todos, setTodosState] = useState<Todo[]>(() => store.load(userKey) ?? [])
  const dirty = useRef(false)
  const setTodos = useCallback((change: (current: Todo[]) => Todo[]) => {
    dirty.current = true
    setTodosState(change)
  }, [])
  useEffect(() => {
    if (dirty.current) store.save(userKey, todos)
  }, [userKey, todos])
  return [todos, setTodos] as const
}
