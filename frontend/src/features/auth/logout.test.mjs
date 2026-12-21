import test from 'node:test'
import assert from 'node:assert/strict'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

function setup({ items = [], error = false, failLogout = false } = {}) {
  const drafts = loadTypescript(new URL('./unsavedWork.ts', import.meta.url))
  let clears = 0
  const requests = []
  const logout = loadTypescript(new URL('./logout.ts', import.meta.url), { dependencies: {
    './unsavedWork': drafts,
    './auth': { apiBase: () => '/api', clearAuth: () => { clears++ }, authenticatedFetch: async (...args) => {
      requests.push(args)
      if (failLogout) throw new Error('offline')
    } },
    '../chatbot/todoStore': { refreshTodo: async () => {}, getTodoState: () => ({ items, error }),
      taskCount: rows => rows.filter(row => row.task !== false).length },
  } })
  return { drafts, logout, requests, get clears() { return clears } }
}

test('unsaved work still prompts when pending-task lookup fails; cancelling preserves drafts', async () => {
  const h = setup({ error: true })
  h.drafts.setUnsavedWork('review', '미완료 보류·연기 검토')
  h.drafts.setUnsavedWork('prosecution', '작성 중인 고발장')
  await h.logout.requestLogout()
  assert.deepEqual(h.logout.getLogoutPrompt().drafts, ['미완료 보류·연기 검토', '작성 중인 고발장'])
  assert.equal(h.requests.length, 0)
  h.logout.cancelLogoutPrompt()
  assert.equal(h.logout.getLogoutPrompt(), null)
  assert.equal(h.drafts.getUnsavedWork().length, 2)
})

test('confirmed logout clears local drafts even when the server is unavailable', async () => {
  const h = setup({ failLogout: true })
  h.drafts.setUnsavedWork('prosecution', '작성 중인 고발장')
  await h.logout.requestLogout()
  h.logout.getLogoutPrompt().proceed()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(h.clears, 1)
  assert.deepEqual(h.drafts.getUnsavedWork(), [])
  assert.equal(h.logout.getLogoutPrompt(), null)
  assert.equal(JSON.parse(h.requests[0][1].body).reason, 'manual')
})

test('saved or cancelled drafts no longer block logout, while existing task warnings remain', async () => {
  const h = setup()
  h.drafts.setUnsavedWork('prosecution', '작성 중인 고발장')
  h.drafts.setUnsavedWork('prosecution', null)
  await h.logout.requestLogout()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(h.clears, 1)
  const withTasks = setup({ items: [{ text: '처리 대기', prompt: '조회' }] })
  await withTasks.logout.requestLogout()
  assert.equal(withTasks.logout.getLogoutPrompt().items.length, 1)
  assert.equal(withTasks.requests.length, 0)
})

test('browser close protection remains until every unsaved feature has been cleared', () => {
  const original = globalThis.window
  const listeners = new Set()
  globalThis.window = { addEventListener: (_name, fn) => listeners.add(fn), removeEventListener: (_name, fn) => listeners.delete(fn) }
  try {
    const h = setup()
    h.drafts.setUnsavedWork('review', '미완료 검토')
    h.drafts.setUnsavedWork('prosecution', '고발장')
    assert.equal(listeners.size, 1)
    let prevented = false
    for (const warn of listeners) warn({ preventDefault() { prevented = true } })
    assert.equal(prevented, true)
    h.drafts.setUnsavedWork('review', null)
    assert.equal(listeners.size, 1)
    h.drafts.clearUnsavedWork()
    assert.equal(listeners.size, 0)
  } finally { globalThis.window = original }
})
