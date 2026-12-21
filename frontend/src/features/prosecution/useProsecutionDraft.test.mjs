import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const compile = name => ts.transpileModule(readFileSync(new URL(name, import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText

function load(code, require, window) {
  const module = { exports: {} }
  new Function('require', 'module', 'exports', 'window', code)(require, module, module.exports, window)
  return module.exports
}

const helpers = load(compile('./draft.ts'), name => { throw new Error(`Unexpected import ${name}`) })
const http = load(compile('../../shared/http.ts'), name => { throw new Error(`Unexpected import ${name}`) })
const apiHelpers = load(compile('./api.ts'), name => {
  if (name === '../../shared/http') return http
  if (name === '../auth/auth') return { authenticatedFetch: () => { throw new Error('Live HTTP is disabled') }, apiBase: () => '' }
  throw new Error(`Unexpected import ${name}`)
})
const hookCode = compile('./useProsecutionDraft.ts')
const common = {
  number: '2026-01호', commander: '가상 동대장', police: '가상 경찰서',
  complainant_address: '가상 동대 주소', office_phone: '062-000-0000', mobile_phone: '010-0000-0000',
}
const training = id => ({
  id, training_type: '동원훈련Ⅱ형', training_round: id, service_year: 3,
  dates: [`2026-01-0${id}`], attendance_status: '무단불참', confirmed_by: '가상 확인자',
})
const source = () => ({
  person: { military_number: 'linked-1', name: '등록 대상자', rank: '병장', reserve_unit: '등록 동대' },
  document_defaults: common, repeat: 'first', is_target: true, reasons: ['확정된 불참'],
  records: [training(1), training(2)],
})
const stored = (fields = {}) => ({
  id: 'saved-manual', mode: 'manual', person_id: null, version: 4,
  fields: { ...helpers.createBlankDraft(), ...common, name: '저장된 대상자', military_number: 'saved-1',
    date: '2025년 1월 1일', repeat: 'first', reason: '저장된 수동 이유', ...fields },
  training_record_ids: [], training_snapshot: [], created_at: '2025-01-01T00:00:00Z', updated_at: '2025-01-01T00:00:00Z',
})
const savedPayload = (payload, version = 1) => ({
  ...stored(payload.fields), id: payload.id, mode: payload.mode, person_id: payload.person_id,
  version, fields: { ...payload.fields, ...common, number: '2026-09호' },
  training_record_ids: payload.training_record_ids, training_snapshot: payload.training_snapshot,
})

// Exercise the actual hook with dependency-aware effects and their cleanup.
// Timers and HTTP are controlled here so late responses can be tested without a browser.
function harness(request = async path => { throw new Error(`Unexpected request ${path}`) }, options = {}) {
  const slots = [], effects = [], calls = [], timers = new Map(), listeners = new Map()
  const registry = new Map()
  let cursor = 0, nextTimer = 0, changed = false, disposed = false
  const attachments = {
    items: [], dirty: false, ready: true, saveCalls: [], openCalls: [],
    reset() { this.items = []; this.dirty = false },
    async open(id) { this.openCalls.push(id); this.reset() },
    async save(...args) { this.saveCalls.push(args); this.dirty = false; return { version: args[1] + 1, attachments: [] } },
  }
  const window = {
    setTimeout(callback) { const id = ++nextTimer; timers.set(id, callback); return id },
    clearTimeout(id) { timers.delete(id) },
    confirm: () => options.confirm !== false,
    addEventListener(name, callback) {
      if (!listeners.has(name)) listeners.set(name, new Set())
      listeners.get(name).add(callback)
    },
    removeEventListener(name, callback) { listeners.get(name)?.delete(callback) },
  }
  const react = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial
      return [slots[index], value => {
        if (disposed) return
        const next = typeof value === 'function' ? value(slots[index]) : value
        if (!Object.is(next, slots[index])) { slots[index] = next; changed = true }
      }]
    },
    useRef(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = { current: initial }
      return slots[index]
    },
    useEffect(effect, dependencies) {
      const index = cursor++
      const previous = slots[index]
      if (previous && dependencies?.length === previous.dependencies?.length
        && dependencies.every((value, position) => Object.is(value, previous.dependencies[position]))) return
      const entry = { dependencies, cleanup: undefined }
      slots[index] = entry
      effects.push(() => { previous?.cleanup?.(); entry.cleanup = effect() })
    },
  }
  const hook = load(hookCode, name => {
    if (name === 'react') return react
    if (name === './draft') return helpers
    if (name === '../auth/unsavedWork') return { setUnsavedWork: (key, value) => value ? registry.set(key, value) : registry.delete(key) }
    if (name === './useProsecutionAttachments') return { __esModule: true, default: () => attachments }
    if (name === './api') return {
      ...apiHelpers,
      prosecutionRequest: async (path, init = {}) => {
        calls.push({ path, init })
        if (path.startsWith('/prosecution-documents/defaults?')) {
          const military = new URL(path, 'http://test.invalid').searchParams.get('military_number')
          if (options.defaults) return options.defaults(military, init)
          return { fields: { ...common, repeat: military ? 'first' : '' } }
        }
        return request(path, init)
      },
    }
    throw new Error(`Unexpected import ${name}`)
  }, window).default
  const render = () => {
    let value
    for (let turn = 0; turn < 50; turn += 1) {
      changed = false; cursor = 0
      value = hook(options.revision ?? 0, options.active)
      effects.splice(0).forEach(effect => effect())
      if (!changed) return value
    }
    throw new Error('Hook effects did not settle')
  }
  return {
    render, calls, attachments, listeners, registry,
    async flush() {
      for (let turn = 0; turn < 12; turn += 1) {
        render()
        const callbacks = [...timers.values()]
        timers.clear()
        callbacks.forEach(callback => callback())
        await Promise.resolve()
      }
      return render()
    },
    dispose() {
      disposed = true
      for (const slot of slots) slot?.cleanup?.()
      timers.clear()
    },
  }
}

test('direct writer initializes manual defaults without a roster request and blocks empty save or print', async t => {
  const h = harness(); t.after(() => h.dispose())
  assert.equal(h.render().mode, 'manual')
  assert.equal(h.render().loading, true)
  const state = await h.flush()
  assert.equal(state.personId, '')
  assert.match(state.form.date, /^\d{4}년 \d{1,2}월 \d{1,2}일$/)
  assert.equal(state.form.commander, common.commander)
  assert.equal(state.form.number, common.number)
  assert.equal(state.form.repeat, '')
  assert.equal(state.form.offense, '예비군법 위반')
  assert.equal(state.form.law, '예비군법 제6조 제1항, 제15조 제9항 제1호')
  assert.equal(state.dirty, false)
  assert.equal(state.canPreview, true)
  assert.equal(state.canSave, false)
  await state.save()
  await state.save(true)
  assert.equal(h.render().saved, null)
  assert.equal(h.render().printDocument, null)
  assert.equal(h.calls.length, 1)
  assert.ok(h.calls[0].path.startsWith('/prosecution-documents/defaults?'))
})

test('manual defaults pause while hidden, discard late responses, and refresh without losing typed fields', async t => {
  let complete
  const options = { active: false, defaults: () => new Promise(resolve => { complete = resolve }) }
  const h = harness(undefined, options); t.after(() => h.dispose())
  await h.flush()
  assert.equal(h.calls.length, 0)
  options.active = true
  let state = await h.flush()
  state.changeField('name', '유지할 입력')
  const pending = h.calls[0]
  options.active = false
  await h.flush()
  assert.equal(pending.init.signal.aborted, true)
  complete({ fields: { ...common, commander: '취소한 응답' } })
  state = await h.flush()
  assert.equal(state.form.commander, '')
  assert.equal(state.form.name, '유지할 입력')
  options.defaults = async () => ({ fields: common })
  options.active = true
  state = await h.flush()
  assert.equal(h.calls.length, 2)
  assert.equal(state.form.commander, common.commander)
  assert.equal(state.form.name, '유지할 입력')
  state.changeField('reason', '')
  options.active = false
  options.revision = 1
  await h.flush()
  assert.equal(h.calls.length, 2)
  options.active = true
  state = await h.flush()
  assert.equal(h.calls.length, 3)
  assert.equal(state.form.reason, '')
  assert.equal(state.form.name, '유지할 입력')
})

test('linked drafts retain edits and training selection while paused and resume current source reads', async t => {
  let complete, defer = false
  const options = { active: true }
  const h = harness(async path => {
    assert.ok(path.endsWith('/prosecution-draft'))
    return defer ? new Promise(resolve => { complete = resolve }) : source()
  }, options); t.after(() => h.dispose())
  ;(await h.flush()).selectPerson('linked-1')
  let state = await h.flush()
  state.toggleTraining(2, false)
  state.changeField('name', '직접 수정한 성명')
  await h.flush()
  options.active = false
  options.revision = 1
  await h.flush()
  assert.equal(h.calls.filter(call => call.path.endsWith('/prosecution-draft')).length, 1)
  defer = true
  options.active = true
  await h.flush()
  const pending = h.calls.at(-1)
  options.active = false
  await h.flush()
  assert.equal(pending.init.signal.aborted, true)
  complete({ ...source(), records: [] })
  state = await h.flush()
  assert.deepEqual(state.selected, [1])
  assert.equal(state.form.name, '직접 수정한 성명')
  defer = false
  options.active = true
  state = await h.flush()
  assert.equal(h.calls.filter(call => call.path.endsWith('/prosecution-draft')).length, 3)
  assert.equal(state.loading, false)
  assert.deepEqual(state.selected, [1])
  assert.equal(state.form.name, '직접 수정한 성명')
})

test('changing only the manual date marks the draft dirty and restoring it clears the warning', async t => {
  const h = harness(); t.after(() => h.dispose())
  const initial = await h.flush()
  const date = initial.form.date
  initial.changeField('date', '2001년 2월 3일')
  const edited = await h.flush()
  assert.equal(edited.dirty, true)
  assert.equal(edited.canSave, true)
  assert.equal(h.listeners.get('beforeunload').size, 1)
  edited.changeField('date', date)
  const restored = await h.flush()
  assert.equal(restored.dirty, false)
  assert.equal(restored.canSave, false)
  assert.equal(h.listeners.get('beforeunload').size, 0)
})

test('manual author can clear the generated reason and later edits preserve that choice without a military number', async t => {
  const h = harness(); t.after(() => h.dispose())
  ;(await h.flush()).changeField('name', '군번 없는 대상자')
  let state = await h.flush()
  assert.equal(state.form.name, '군번 없는 대상자')
  assert.equal(state.form.reason, '')
  state.changeField('period', '2026. 9. 15. (8시간)')
  state = await h.flush()
  assert.ok(state.form.reason.startsWith('피고발인은 '))
  state.changeField('reason', '')
  state = await h.flush()
  state.changeField('location', '직접 작성 훈련장')
  state = await h.flush()
  assert.equal(state.form.military_number, '')
  assert.equal(state.form.reason, '')
  assert.equal(state.canSave, true)
})

test('saved document body remains read-only without refreshing identity or historical fields', async t => {
  const document = stored({ number: '2025-07호', commander: '저장 당시 대표자' })
  const h = harness(async () => document, { defaults: async military => ({ fields: {
    ...common, repeat: military === 'existing-2' ? 'repeat' : military ? 'first' : '',
  } }) }); t.after(() => h.dispose())
  await h.flush()
  await h.render().openSaved(document.id)
  let state = await h.flush()
  assert.equal(state.dirty, false)
  const calls = h.calls.length
  state.changeField('military_number', 'existing-2')
  state.changeField('name', '변경 시도')
  state.changeField('reason', '변경 시도')
  state.changeField('repeat', 'repeat')
  state = await h.flush()
  assert.equal(state.form.repeat, 'first')
  assert.equal(state.form.number, '2025-07호')
  assert.equal(state.form.commander, '저장 당시 대표자')
  assert.deepEqual(state.form, document.fields)
  assert.equal(h.calls.length, calls)
  assert.equal(state.dirty, false)
  assert.equal(state.loading, false)
})

test('superseded defaults requests are aborted and late responses cannot change the new identity verdict', async t => {
  let resolveOld, oldSignal
  const h = harness(undefined, { defaults: (military, init) => {
    if (military === 'old-person') {
      oldSignal = init.signal
      return new Promise(resolve => { resolveOld = resolve })
    }
    return Promise.resolve({ fields: { ...common, repeat: military ? 'repeat' : '' } })
  } }); t.after(() => h.dispose())
  ;(await h.flush()).changeField('military_number', 'old-person')
  await h.flush()
  h.render().changeField('military_number', 'new-person')
  let state = await h.flush()
  assert.equal(oldSignal.aborted, true)
  assert.equal(state.form.repeat, 'repeat')
  resolveOld({ fields: { ...common, repeat: 'first' } })
  state = await h.flush()
  assert.equal(state.form.military_number, 'new-person')
  assert.equal(state.form.repeat, 'repeat')
})

test('manual save sends no person or training association and accepts the committed document number', async t => {
  let payload
  const h = harness(async (path, init) => {
    assert.equal(path, '/prosecution-documents')
    assert.equal(init.method, 'POST')
    payload = JSON.parse(init.body)
    return savedPayload(payload)
  }); t.after(() => h.dispose())
  let state = await h.flush()
  state.changeField('military_number', 'not-registered')
  state.changeField('name', '직접 입력 대상자')
  state.changeField('period', '직접 입력 훈련기간')
  state.changeField('number', '변경 시도')
  state = await h.flush()
  assert.equal(state.form.number, common.number)
  await state.save()
  state = await h.flush()
  assert.equal(payload.mode, 'manual')
  assert.equal(payload.person_id, null)
  assert.deepEqual(payload.training_record_ids, [])
  assert.deepEqual(payload.training_snapshot, [])
  assert.equal(payload.fields.military_number, 'not-registered')
  assert.equal(payload.fields.period, '직접 입력 훈련기간')
  assert.equal(state.saved.id, payload.id)
  assert.equal(state.form.number, '2026-09호')
  assert.equal(state.dirty, false)
})

test('manual repeat verdict and note persist through defaults refresh, save and reopen', async t => {
  let document
  const h = harness(async (_path, init) => {
    if (init.method === 'POST') document = savedPayload(JSON.parse(init.body))
    return document
  }); t.after(() => h.dispose())
  let state = await h.flush()
  state.changeField('military_number', 'manual-person')
  state = await h.flush()
  assert.equal(state.form.repeat, 'first')
  state.changeField('repeat', 'repeat')
  state.changeField('repeat_note', '이전 고발 이력 확인')
  state = await h.flush()
  state.reload()
  state = await h.flush()
  assert.equal(state.form.repeat, 'repeat')
  assert.equal(state.form.repeat_source, 'manual')
  await state.save()
  state = await h.flush()
  assert.equal(state.dirty, false)
  await state.openSaved(document.id)
  state = await h.flush()
  assert.equal(state.form.repeat, 'repeat')
  assert.equal(state.form.repeat_source, 'manual')
  assert.equal(state.form.repeat_note, '이전 고발 이력 확인')
  state.changeField('military_number', 'different-person')
  state = await h.flush()
  assert.equal(state.form.repeat, 'repeat')
})

test('linked name and training text edits survive selection changes while military identity stays linked', async t => {
  let payload
  const h = harness(async (path, init) => {
    if (path.startsWith('/reservists/')) return source()
    payload = JSON.parse(init.body)
    return savedPayload(payload)
  }); t.after(() => h.dispose())
  ;(await h.flush()).selectPerson('linked-1')
  let state = await h.flush()
  assert.equal(state.form.name, '등록 대상자')
  state.changeField('name', '담당자 정정 성명')
  state.changeField('period', '담당자 정정 훈련기간')
  state.changeField('summary', '담당자 정정 요약')
  state.changeField('military_number', 'different-person')
  state = await h.flush()
  state.toggleTraining(2, false)
  state = await h.flush()
  assert.equal(state.form.name, '담당자 정정 성명')
  assert.equal(state.form.period, '담당자 정정 훈련기간')
  assert.equal(state.form.summary, '담당자 정정 요약')
  assert.equal(state.form.military_number, 'linked-1')
  assert.deepEqual(state.draftRecords.map(record => record.id), [1])
  await state.save()
  assert.equal(payload.mode, 'linked')
  assert.equal(payload.person_id, 'linked-1')
  assert.deepEqual(payload.training_record_ids, [1])
  assert.equal(payload.fields.period, '담당자 정정 훈련기간')
})

test('a saved document writes only attachments and preserves them after a version conflict', async t => {
  const document = stored()
  const h = harness(async () => document); t.after(() => h.dispose())
  await h.flush()
  await h.render().openSaved(document.id)
  ;(await h.flush()).changeField('name', '로컬 정정')
  h.attachments.items = [{ id: 'local-file' }]
  h.attachments.dirty = true
  h.attachments.save = async (...args) => { h.attachments.saveCalls.push(args); throw new apiHelpers.ProsecutionHttpError('동시 수정 충돌', 409) }
  const before = h.calls.length
  await h.render().save()
  const state = await h.flush()
  assert.equal(h.calls.length, before)
  assert.equal(state.saved.version, 4)
  assert.equal(state.form.name, document.fields.name)
  assert.equal(state.dirty, true)
  assert.match(state.saveError, /동시 수정 충돌/)
  assert.equal(h.attachments.saveCalls.length, 1)
})

test('a lost creation response recovers the exact committed body with its server number', async t => {
  let document, writes = 0
  const h = harness(async (_path, init) => {
    if (init.method === 'POST') {
      writes += 1
      document = savedPayload(JSON.parse(init.body))
      throw new Error('Response lost after commit')
    }
    return document
  }); t.after(() => h.dispose())
  ;(await h.flush()).changeField('name', '저장 응답 유실 대상자')
  await h.render().save()
  const state = await h.flush()
  assert.equal(writes, 1)
  assert.equal(state.saved.id, document.id)
  assert.equal(state.form.number, '2026-09호')
  assert.equal(state.saveError, '')
  assert.equal(state.dirty, false)
})

test('network recovery rejects a later document version even when its body matches', async t => {
  let document
  const h = harness(async (_path, init) => {
    if (init.method === 'POST') { document = savedPayload(JSON.parse(init.body), 2); throw new Error('Response lost') }
    return document
  }); t.after(() => h.dispose())
  ;(await h.flush()).changeField('name', '수정할 이름')
  h.attachments.items = [{ id: 'local-file' }]
  h.attachments.dirty = true
  await h.render().save()
  const state = await h.flush()
  assert.equal(state.saved, null)
  assert.match(state.saveError, /Response lost/)
  assert.equal(h.attachments.saveCalls.length, 0)
})

test('a prior creation found after POST conflict keeps local edits as a new draft without changing the saved body', async t => {
  let previous
  const h = harness(async (_path, init) => {
    if (init.method === 'POST') {
      const payload = JSON.parse(init.body)
      previous = savedPayload({ ...payload, fields: { ...payload.fields, name: '이전 저장 이름' } })
      throw new apiHelpers.ProsecutionHttpError('이미 저장된 요청', 409)
    }
    return previous
  }); t.after(() => h.dispose())
  ;(await h.flush()).changeField('name', '응답 유실 후 수정한 이름')
  h.attachments.items = [{ id: 'new-local-evidence' }]
  h.attachments.dirty = true
  await h.render().save(true)
  const state = await h.flush()
  assert.equal(state.saved, null)
  assert.equal(previous.fields.name, '이전 저장 이름')
  assert.equal(state.form.name, '응답 유실 후 수정한 이름')
  assert.equal(state.dirty, true)
  assert.match(state.saveError, /확인한 뒤 다시 저장/)
  assert.equal(state.printDocument, null)
  assert.equal(h.attachments.saveCalls.length, 0)
})

test('an in-flight save prevents duplicate submits and edits or draft switches until its response arrives', async t => {
  let complete, submitted, writes = 0
  const h = harness(async (_path, init) => {
    writes += 1
    submitted = JSON.parse(init.body)
    return new Promise(resolve => { complete = resolve })
  }); t.after(() => h.dispose())
  ;(await h.flush()).changeField('name', '저장할 이름')
  const state = h.render()
  const pending = state.save()
  await state.save()
  state.changeField('name', '저장 중 변경 시도')
  assert.equal(state.newManual(), false)
  assert.equal(h.render().saving, true)
  assert.equal(writes, 1)
  complete(savedPayload(submitted))
  await pending
  const finished = await h.flush()
  assert.equal(finished.form.name, '저장할 이름')
  assert.equal(finished.saving, false)
  assert.equal(finished.dirty, false)
})

test('manual registered-person selection fills identity while retaining authored facts without training association', async t => {
  let payload
  const h = harness(async (path, init) => {
    if (path.endsWith('/prosecution-draft')) return { ...source(), person: { ...source().person, address: '등록 주소' } }
    payload = JSON.parse(init.body)
    return savedPayload(payload)
  }); t.after(() => h.dispose())
  let state = await h.flush()
  state.changeField('reason', '담당자가 작성한 사실')
  state.changeField('period', '직접 입력한 기간')
  state = await h.flush()
  await state.selectManualPerson('linked-1')
  state = await h.flush()
  assert.equal(state.mode, 'manual')
  assert.equal(state.form.name, '등록 대상자')
  assert.equal(state.form.military_number, 'linked-1')
  assert.equal(state.form.rank, '병장')
  assert.equal(state.form.address, '등록 주소')
  assert.equal(state.form.reserve_unit, '등록 동대')
  assert.equal(state.form.reason, '담당자가 작성한 사실')
  assert.equal(state.form.period, '직접 입력한 기간')
  assert.deepEqual(state.draftRecords, [])
  await state.save()
  assert.equal(payload.mode, 'manual')
  assert.equal(payload.person_id, null)
  assert.deepEqual(payload.training_record_ids, [])
})

test('cancel honors refusal and then clears draft, attachments, preview session and unsaved registry', async t => {
  const options = { confirm: false }
  const h = harness(undefined, options); t.after(() => h.dispose())
  let state = await h.flush()
  state.changeField('name', '취소할 초안')
  h.attachments.items = [{ id: 'temporary-evidence' }]; h.attachments.dirty = true
  state = await h.flush()
  const session = state.previewSession
  assert.equal(h.registry.has('prosecution'), true)
  assert.equal(state.cancel(), false)
  assert.equal(h.render().form.name, '취소할 초안')
  assert.equal(h.attachments.items.length, 1)
  options.confirm = true
  assert.equal(h.render().cancel(), true)
  state = await h.flush()
  assert.equal(state.form.name, '')
  assert.deepEqual(h.attachments.items, [])
  assert.equal(state.previewSession, session + 1)
  assert.equal(state.dirty, false)
  assert.equal(h.registry.has('prosecution'), false)
})
