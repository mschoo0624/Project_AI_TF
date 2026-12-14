import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const compile = file => ts.transpileModule(readFileSync(new URL(file, import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText
function load(code, require, window, document) {
  const module = { exports: {} }
  new Function('require', 'module', 'exports', 'window', 'document', code)(require, module, module.exports, window, document)
  return module.exports
}
const helpers = load(compile('./digital.ts'), name => { throw new Error(name) })
const http = load(compile('../../shared/http.ts'), name => { throw new Error(name) })
const api = load(compile('./api.ts'), name => name === '../../shared/http' ? http
  : ({ authenticatedFetch() { throw new Error('Live HTTP disabled') }, apiBase: () => '' }))
const hookCode = compile('./useWorkLogEditor.ts')
const day = (overrides = {}) => ({
  date: '2026-12-08', notes: '', version: 1, status: 'draft', last_event_id: 4, events: [], revisions: [], has_unconfirmed_changes: true,
  digital: { schema_version: 1, sections: [{ key: 'references', title: '주요참고사항', rows: [{ id: 'r1', item: '보류 승인', content: '가상 대상자' }] }] },
  permissions: { can_edit: true, can_approve: true }, population_captured_at: '2026-12-08T09:00:00+09:00',
  approved_revision: null, approved_at: null, approved_by: null, ...overrides,
})
const stored = () => day({ has_unconfirmed_changes: false, revisions: [{ revision: 1, confirmed_at: '2026-12-08T09:01:00+09:00', confirmed_by: '작성자', event_count: 0, last_event_id: 4 }] })

function harness(initial = day(), handle) {
  const slots = [], effects = [], calls = [], listeners = new Map(), intervals = new Map()
  let cursor = 0, nextTimer = 0, changed = false, disposed = false, source = initial, confirmAnswer = true
  const window = {
    setInterval(callback) { const id = ++nextTimer; intervals.set(id, callback); return id },
    clearInterval(id) { intervals.delete(id) },
    confirm() { return confirmAnswer },
    addEventListener(name, fn) { if (!listeners.has(name)) listeners.set(name, new Set()); listeners.get(name).add(fn) },
    removeEventListener(name, fn) { listeners.get(name)?.delete(fn) },
  }
  const react = {
    useState(initialValue) {
      const index = cursor++
      if (!(index in slots)) slots[index] = typeof initialValue === 'function' ? initialValue() : initialValue
      return [slots[index], value => {
        if (disposed) return
        const next = typeof value === 'function' ? value(slots[index]) : value
        if (!Object.is(next, slots[index])) { slots[index] = next; changed = true }
      }]
    },
    useRef(initialValue) { const index = cursor++; if (!(index in slots)) slots[index] = { current: initialValue }; return slots[index] },
    useCallback(callback, deps) {
      const index = cursor++
      if (!slots[index] || deps.some((value, offset) => !Object.is(value, slots[index].deps[offset]))) slots[index] = { callback, deps }
      return slots[index].callback
    },
    useEffect(effect, deps) {
      const index = cursor++, previous = slots[index]
      if (previous && deps?.length === previous.deps?.length && deps.every((value, offset) => Object.is(value, previous.deps[offset]))) return
      const next = { deps, cleanup: null }; slots[index] = next
      effects.push(() => { previous?.cleanup?.(); next.cleanup = effect() })
    },
  }
  const hook = load(hookCode, name => {
    if (name === 'react') return react
    if (name === './digital') return helpers
    if (name === './api') return { ...api, workLogRequest: async (path, init = {}) => {
      calls.push({ path, init })
      if (handle) {
        const value = await handle(path, init, () => source, value => { source = value })
        if (value !== undefined) return value
      }
      if (init.method === 'POST') throw new Error(`Unexpected write ${path}`)
      if (path === '') return [{ ...source, event_count: source.events.length, revision: source.revisions[0]?.revision ?? 0, confirmed_at: null }]
      if (path === '/today') return source
      return { ...source, date: path.slice(1) }
    } }
    throw new Error(name)
  }, window, { hidden: false }).default
  const render = () => {
    for (let i = 0; i < 50; i += 1) {
      cursor = 0; changed = false
      const state = hook()
      effects.splice(0).forEach(effect => effect())
      if (!changed) return state
    }
    throw new Error('Effects did not settle')
  }
  return {
    render, calls, listeners, setSource(value) { source = value }, answer(value) { confirmAnswer = value },
    async flush() { for (let i = 0; i < 24; i += 1) { render(); await Promise.resolve() } return render() },
    async poll() { listeners.get('focus')?.forEach(fn => fn()); return this.flush() },
    dispose() { disposed = true; slots.forEach(slot => slot?.cleanup?.()); intervals.clear() },
  }
}

test('saving submits edited digital content and notes together against the original version and event boundary', async t => {
  const h = harness(day(), async (path, init, get, set) => {
    if (path.endsWith('/confirm') && init.method === 'POST') {
      const payload = JSON.parse(init.body)
      assert.equal(payload.expected_version, 1)
      assert.equal(payload.expected_event_id, 4)
      assert.equal(payload.notes, '직접 비고')
      assert.equal(payload.digital.sections[0].rows[0].content, '직접 수정')
      const value = { ...stored(), version: 2, digital: payload.digital, notes: payload.notes }; set(value); return value
    }
  }); t.after(() => h.dispose())
  let state = await h.flush()
  assert.equal(state.canEdit, true)
  assert.equal(state.canApprove, false)
  state.changeRow('references', 'r1', 'content', '직접 수정')
  h.render().changeNotes('직접 비고')
  await h.render().save()
  state = await h.flush()
  assert.equal(state.dirty, false)
  assert.equal(state.detail.version, 2)
  assert.equal(state.canApprove, true)
  assert.equal(h.calls.filter(call => call.init.method === 'POST').length, 1)
})

test('new work arriving while editing keeps local changes and the expected version until explicit refresh', async t => {
  const h = harness(); t.after(() => h.dispose())
  ;(await h.flush()).changeNotes('미저장 비고')
  h.setSource(day({ version: 2, notes: '새 서버 비고', last_event_id: 5 }))
  let state = await h.poll()
  assert.equal(state.editor.notes, '미저장 비고')
  assert.equal(state.detail.version, 1)
  assert.equal(state.stale, true)
  assert.equal(state.canSave, false)
  await state.save()
  assert.equal(h.calls.filter(call => call.init.method === 'POST').length, 0)
  h.answer(false); assert.equal(state.reload(), false)
  assert.equal(h.render().editor.notes, '미저장 비고')
  h.answer(true); assert.equal(h.render().reload(), true)
  state = await h.flush()
  assert.equal(state.editor.notes, '새 서버 비고')
  assert.equal(state.detail.version, 2)
  assert.equal(state.stale, false)
})

test('approval requires the actual server permission and a saved unchanged document', async t => {
  const h = harness(stored(), async (path, init, get, set) => {
    if (path.endsWith('/approve') && init.method === 'POST') {
      assert.deepEqual(JSON.parse(init.body), { expected_version: 1, expected_event_id: 4 })
      const value = { ...get(), version: 2, status: 'approved', approved_revision: 1, approved_at: '2026-12-08T10:00:00+09:00', approved_by: '동대장' }
      set(value); return value
    }
  }); t.after(() => h.dispose())
  let state = await h.flush()
  assert.equal(state.canApprove, true)
  h.answer(false); await state.approve()
  assert.equal(h.calls.filter(call => call.init.method === 'POST').length, 0)
  h.answer(true); await h.render().approve()
  state = await h.flush()
  assert.equal(state.approved, true)
  assert.equal(state.canEdit, false)
  assert.equal(state.canSave, false)
  state.changeNotes('결재 후 변경 시도')
  assert.equal(h.render().editor.notes, '')
  assert.equal(h.render().canApprove, false)
})

test('viewer and scheduler permissions cannot be promoted by client-side role assumptions', async t => {
  const h = harness(stored()); t.after(() => h.dispose())
  h.setSource({ ...stored(), permissions: { can_edit: true, can_approve: false } })
  let state = await h.flush()
  assert.equal(state.canEdit, true)
  assert.equal(state.canApprove, false)
  await state.approve()
  h.setSource({ ...stored(), permissions: { can_edit: false, can_approve: false } })
  state = await h.poll()
  assert.equal(state.canEdit, false)
  state.changeNotes('권한 없는 수정')
  assert.equal(h.render().editor.notes, '')
  assert.equal(h.calls.filter(call => call.init.method === 'POST').length, 0)
})

test('remote approval locks local edits while keeping the approved snapshot separately available', async t => {
  const h = harness(stored()); t.after(() => h.dispose())
  ;(await h.flush()).changeNotes('미승인 로컬 비고')
  h.setSource({ ...stored(), version: 2, status: 'approved', notes: '서버 확정 비고', approved_revision: 1 })
  const state = await h.poll()
  assert.equal(state.editor.notes, '미승인 로컬 비고')
  assert.equal(state.current.notes, '서버 확정 비고')
  assert.equal(state.approved, true)
  assert.equal(state.canEdit, false)
  assert.equal(state.canSave, false)
})

test('conflicts preserve local fields and do not retry against a newer version', async t => {
  const h = harness(day(), async (path, init, get, set) => {
    if (init.method === 'POST') { set(day({ version: 2, notes: '다른 화면의 변경' })); throw new api.WorkLogError('다른 화면에서 수정했습니다.', 409) }
  }); t.after(() => h.dispose())
  ;(await h.flush()).changeNotes('내 변경')
  await h.render().save()
  const state = await h.flush()
  assert.equal(state.editor.notes, '내 변경')
  assert.equal(state.detail.version, 1)
  assert.equal(state.current.version, 2)
  assert.equal(state.stale, true)
  assert.match(state.actionError, /다른 화면/)
  assert.equal(h.calls.filter(call => call.init.method === 'POST').length, 1)
})

test('dirty date changes require confirmation and saving blocks duplicate requests or edits', async t => {
  let complete
  const pending = new Promise(resolve => { complete = resolve })
  const h = harness(day(), async (path, init) => init.method === 'POST' ? pending : undefined); t.after(() => h.dispose())
  ;(await h.flush()).changeNotes('미저장')
  h.answer(false)
  assert.equal(h.render().selectDate('2026-12-07'), false)
  const active = h.render()
  const saving = active.save()
  await active.save()
  active.changeNotes('중복 수정')
  assert.equal(active.selectDate('2026-12-07'), false)
  assert.equal(h.render().editor.notes, '미저장')
  assert.equal(h.calls.filter(call => call.init.method === 'POST').length, 1)
  complete({ ...stored(), version: 2, notes: '미저장' })
  await saving
  assert.equal(h.render().busy, null)
})

test('late polling responses cannot replace the newly selected date', async t => {
  let delayNext = false, finish
  const pending = new Promise(resolve => { finish = resolve })
  const h = harness(day(), async path => {
    if (path === '/today' && delayNext) { delayNext = false; return pending }
  }); t.after(() => h.dispose())
  await h.flush()
  delayNext = true
  await h.poll()
  assert.equal(h.render().selectDate('2026-12-07'), true)
  let state = await h.flush()
  assert.equal(state.detail.date, '2026-12-07')
  finish(day({ version: 10, notes: '이전 날짜의 늦은 응답' }))
  state = await h.flush()
  assert.equal(state.selectedDate, '2026-12-07')
  assert.equal(state.detail.date, '2026-12-07')
  assert.notEqual(state.editor.notes, '이전 날짜의 늦은 응답')
})
