import assert from 'node:assert/strict'
import test from 'node:test'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const stored = (id, version = 3) => ({ id, version, fields: { name: `인원 ${id}`, number: '2026-01호' }, training_snapshot: [], updated_at: '2026-01-01T00:00:00Z' })
const tick = () => new Promise(resolve => setImmediate(resolve))
function harness(t, request, options = {}) {
  const slots = [], effects = [], calls = [], confirmations = [], registry = new Map(), listeners = new Map()
  let cursor = 0, changed = false, disposed = false
  const attachments = {
    items: [], dirty: false, ready: true, openCalls: [], saveCalls: [], resets: 0,
    reset() { attachments.items = []; attachments.dirty = false; attachments.resets++ },
    async open(id) { attachments.reset(); attachments.openCalls.push(id); attachments.items = [{ id: `${id}-file` }] },
    async save(...args) { attachments.saveCalls.push(args); attachments.dirty = false; return { version: args[1] + 1, attachments: [] } },
  }
  const react = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial
      return [slots[index], value => { if (disposed) return; const next = typeof value === 'function' ? value(slots[index]) : value; if (!Object.is(next, slots[index])) { slots[index] = next; changed = true } }]
    },
    useRef(initial) { return slots[cursor++] ??= { current: initial } },
    useMemo(calculate, deps) {
      const index = cursor++, previous = slots[index]
      if (!previous || !deps.every((value, i) => Object.is(value, previous.deps[i]))) slots[index] = { deps, value: calculate() }
      return slots[index].value
    },
    useEffect(effect, deps) {
      const index = cursor++, previous = slots[index]
      if (previous && deps.every((value, i) => Object.is(value, previous.deps[i]))) return
      const next = { deps }; slots[index] = next
      effects.push(() => { previous?.cleanup?.(); next.cleanup = effect() })
    },
  }
  const window = {
    confirm: message => { confirmations.push(message); return options.confirm !== false },
    addEventListener(name, callback) { if (!listeners.has(name)) listeners.set(name, new Set()); listeners.get(name).add(callback) },
    removeEventListener(name, callback) { listeners.get(name)?.delete(callback) },
  }
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window')
  Object.defineProperty(globalThis, 'window', { configurable: true, value: window })
  const hook = loadTypescript(new URL('./useSavedProsecutionDocuments.ts', import.meta.url), { dependencies: {
    react,
    './api': { errorMessage: cause => cause.message, prosecutionRequest: async (path, init = {}) => { calls.push({ path, init }); return request(path, init) } },
    '../auth/unsavedWork': { setUnsavedWork: (key, value) => value ? registry.set(key, value) : registry.delete(key) },
    './useProsecutionAttachments': { __esModule: true, default: () => attachments },
  } }).default
  const render = () => {
    for (let i = 0; i < 30; i++) {
      changed = false; cursor = 0
      const state = hook(options.active ?? true, options.revision ?? 0, options.focusId ?? '')
      effects.splice(0).forEach(effect => effect())
      if (!changed) return state
    }
    throw new Error('Effects did not settle')
  }
  const dispose = () => { if (disposed) return; disposed = true; slots.forEach(slot => slot?.cleanup?.()) }
  t.after(() => { dispose(); if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow); else delete globalThis.window })
  return { render, attachments, calls, confirmations, registry, listeners, dispose, async flush() { for (let i = 0; i < 5; i++) { render(); await tick() } return render() } }
}

test('hidden saved tab does not load; reentry keeps unsaved attachments and refreshes the list', async t => {
  const options = { active: false, focusId: 'a' }
  const h = harness(t, async path => path === '/prosecution-documents' ? [stored('a')] : stored('a'), options)
  await h.flush(); assert.equal(h.calls.length, 0)
  options.active = true
  let state = await h.flush()
  assert.equal(state.document.id, 'a'); assert.deepEqual(h.attachments.openCalls, ['a'])
  h.attachments.items.push({ id: 'local-file' }); h.attachments.dirty = true
  state = await h.flush()
  assert.equal(h.registry.has('prosecution-saved-attachments'), true)
  options.active = false; await h.flush()
  const count = h.calls.length
  options.active = true; state = await h.flush()
  assert.equal(h.calls.length, count + 1)
  assert.deepEqual(h.attachments.items.map(item => item.id), ['a-file', 'local-file'])
  assert.equal(state.document.id, 'a')
})

test('switching documents aborts the old detail request and ignores its late response', async t => {
  let complete
  const h = harness(t, async path => path === '/prosecution-documents' ? [] : path.endsWith('/a') ? new Promise(resolve => { complete = resolve }) : stored('b'))
  ;(await h.flush()).select('a'); await h.flush()
  const old = h.calls.at(-1)
  h.render().select('b')
  let state = await h.flush()
  assert.equal(old.init.signal.aborted, true)
  complete(stored('a')); state = await h.flush()
  assert.equal(state.document.id, 'b')
  assert.deepEqual(h.attachments.openCalls, ['b'])
})

test('attachment save uses the saved version and original body without a document PUT', async t => {
  const h = harness(t, async path => path === '/prosecution-documents' ? [stored('a')] : stored('a'), { focusId: 'a' })
  let state = await h.flush()
  h.attachments.dirty = true
  await h.render().saveAttachments()
  state = await h.flush()
  assert.deepEqual(h.attachments.saveCalls, [['a', 3, stored('a').fields]])
  assert.equal(state.document.version, 4)
  assert.equal(state.attachments.dirty, false)
  assert.ok(h.calls.every(call => !call.init.method))
  assert.equal(h.registry.has('prosecution-saved-attachments'), false)
})

test('failed attachment save and refused navigation retain local files and version', async t => {
  const options = { focusId: 'a', confirm: false }
  const h = harness(t, async path => path === '/prosecution-documents' ? [stored('a')] : stored('a'), options)
  await h.flush()
  h.attachments.items.push({ id: 'local-file' }); h.attachments.dirty = true
  h.attachments.save = async () => { throw new Error('버전 충돌') }
  await h.render().saveAttachments()
  let state = await h.flush()
  assert.match(state.error, /버전 충돌/); assert.equal(state.document.version, 3)
  state.select('b'); state = await h.flush()
  assert.equal(state.selectedId, 'a'); assert.equal(state.attachments.dirty, true)
  assert.ok(h.calls.every(call => call.init.method !== 'DELETE'))
})

test('confirmed deletion sends the supplied version once and clears the selected document and attachments without another prompt', async t => {
  let complete
  const h = harness(t, async (path, init) => init.method === 'DELETE' ? new Promise(resolve => { complete = resolve }) : path === '/prosecution-documents' ? [stored('a')] : stored('a'), { focusId: 'a', confirm: false })
  const state = await h.flush()
  const first = state.remove({ id: 'a', version: 3 })
  assert.equal(await state.remove({ id: 'a', version: 3 }), false)
  assert.equal(h.calls.filter(call => call.init.method === 'DELETE').length, 1)
  assert.equal(h.calls.at(-1).path, '/prosecution-documents/a?version=3')
  assert.equal(h.confirmations.length, 0)
  complete({ id: 'a', version: 3, deleted: true }); assert.equal(await first, true)
  const removed = await h.flush()
  assert.equal(removed.document, null); assert.equal(removed.selectedId, '')
  assert.deepEqual(h.attachments.items, [])
})

test('a stale confirmed version is not replaced or retried and failure preserves the selected document and unsaved attachments', async t => {
  const h = harness(t, async (path, init) => { if (init.method === 'DELETE') throw Object.assign(new Error('고발장이 변경되었습니다.'), { status: 409 }); return path === '/prosecution-documents' ? [stored('a', 6)] : stored('a', 6) }, { focusId: 'a' })
  await h.flush()
  h.attachments.items.push({ id: 'local-file' }); h.attachments.dirty = true
  const state = await h.flush(), resetCount = h.attachments.resets
  assert.equal(await state.remove({ id: 'a', version: 3 }), false)
  const failed = await h.flush()
  assert.equal(failed.document, state.document); assert.equal(failed.document.version, 6)
  assert.equal(failed.selectedId, 'a'); assert.equal(failed.attachments.dirty, true)
  assert.equal(h.attachments.resets, resetCount)
  assert.deepEqual(h.attachments.items, [{ id: 'a-file' }, { id: 'local-file' }])
  assert.deepEqual(failed.items.map(item => item.id), ['a'])
  assert.deepEqual(h.calls.filter(call => call.init.method === 'DELETE').map(call => call.path), ['/prosecution-documents/a?version=3'])
  assert.equal(h.calls.length, 3)
  assert.equal(h.registry.has('prosecution-saved-attachments'), true)
  assert.match(failed.error, /변경/)
})

test('deleting another list row requires no detail load and preserves the current unready attachments and selection', async t => {
  let complete, deleted = false
  const h = harness(t, async (path, init) => {
    if (init.method === 'DELETE') return new Promise(resolve => { complete = () => { deleted = true; resolve({ deleted: true }) } })
    return path === '/prosecution-documents' ? deleted ? [stored('a')] : [stored('a'), stored('b', 7)] : stored('a')
  }, { focusId: 'a', confirm: false })
  await h.flush()
  h.attachments.items.push({ id: 'local-file' }); h.attachments.dirty = true; h.attachments.ready = false
  const state = await h.flush(), files = h.attachments.items, resetCount = h.attachments.resets
  const target = { id: 'b', version: 7 }
  const pending = state.remove(target)
  target.id = 'a'; target.version = 99
  assert.equal(h.render().busy, true)
  assert.equal(await h.render().remove({ id: 'b', version: 7 }), false)
  assert.equal(h.calls.at(-1).path, '/prosecution-documents/b?version=7')
  complete(); assert.equal(await pending, true)
  const removed = await h.flush()
  assert.equal(removed.document, state.document); assert.equal(removed.selectedId, 'a')
  assert.equal(removed.attachments.items, files); assert.equal(removed.attachments.dirty, true)
  assert.equal(removed.attachments.ready, false); assert.equal(h.attachments.resets, resetCount)
  assert.deepEqual(h.attachments.openCalls, ['a'])
  assert.deepEqual(removed.items.map(item => item.id), ['a'])
  assert.equal(h.calls.some(call => call.path === '/prosecution-documents/b'), false)
  assert.equal(h.confirmations.length, 0); assert.equal(h.registry.has('prosecution-saved-attachments'), true)
})

test('deletion of the selected row waits for its attachment operation but other rows do not', async t => {
  const h = harness(t, async path => path === '/prosecution-documents' ? [stored('a'), stored('b')] : stored('a'), { focusId: 'a' })
  await h.flush(); h.attachments.ready = false
  assert.equal(await h.render().remove({ id: 'a', version: 3 }), false)
  assert.equal(h.calls.some(call => call.init.method === 'DELETE'), false)
  assert.equal(await h.render().remove({ id: 'b', version: 3 }), true)
  assert.equal(h.calls.filter(call => call.init.method === 'DELETE').length, 1)
  assert.equal(h.calls.find(call => call.init.method === 'DELETE').path, '/prosecution-documents/b?version=3')
})

test('deleting a nonselected row without any document open does not load or reset attachments', async t => {
  const h = harness(t, async path => path === '/prosecution-documents' ? [stored('b', 8)] : { deleted: true })
  const state = await h.flush()
  h.attachments.ready = false
  assert.equal(await state.remove({ id: 'b', version: 8 }), true)
  const removed = h.render()
  assert.equal(removed.document, null); assert.equal(removed.selectedId, '')
  assert.equal(h.attachments.resets, 0); assert.deepEqual(h.attachments.openCalls, [])
  assert.equal(h.calls.filter(call => call.init.method === 'DELETE')[0].path, '/prosecution-documents/b?version=8')
})

test('a failed nonselected deletion leaves both the list row and current unsaved attachment changes intact', async t => {
  const h = harness(t, async (path, init) => {
    if (init.method === 'DELETE') throw new Error('문서를 삭제할 수 없습니다.')
    return path === '/prosecution-documents' ? [stored('a'), stored('b', 8)] : stored('a')
  }, { focusId: 'a' })
  await h.flush(); h.attachments.items.push({ id: 'local-file' }); h.attachments.dirty = true
  const state = await h.flush(), files = h.attachments.items, resetCount = h.attachments.resets
  assert.equal(await state.remove({ id: 'b', version: 8 }), false)
  const failed = await h.flush()
  assert.equal(failed.document, state.document); assert.equal(failed.selectedId, 'a')
  assert.equal(failed.attachments.items, files); assert.equal(failed.attachments.dirty, true)
  assert.equal(h.attachments.resets, resetCount)
  assert.deepEqual(failed.items.map(item => item.id), ['a', 'b'])
  assert.equal(failed.busy, false); assert.match(failed.error, /삭제할 수 없습니다/)
})

test('a newly focused document survives completion of an older selected-row deletion', async t => {
  let complete
  const options = { focusId: 'a' }
  const h = harness(t, async (path, init) => {
    if (init.method === 'DELETE') return new Promise(resolve => { complete = resolve })
    return path === '/prosecution-documents' ? [stored('a'), stored('b')] : path.endsWith('/a') ? stored('a') : stored('b')
  }, options)
  const state = await h.flush()
  const pending = state.remove({ id: 'a', version: 3 })
  options.focusId = 'b'
  const next = await h.flush(), files = h.attachments.items, resetCount = h.attachments.resets
  assert.equal(next.document.id, 'b')
  complete({ deleted: true }); assert.equal(await pending, true)
  const removed = await h.flush()
  assert.equal(removed.selectedId, 'b'); assert.equal(removed.document, next.document)
  assert.equal(removed.attachments.items, files); assert.equal(h.attachments.resets, resetCount)
})
