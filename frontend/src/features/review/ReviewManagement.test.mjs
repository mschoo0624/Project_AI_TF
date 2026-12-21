import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const compile = file => ts.transpileModule(readFileSync(new URL(file, import.meta.url), 'utf8'), {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText
function load(code, dependencies, browser = {}) {
  const module = { exports: {} }
  new Function('require', 'module', 'exports', 'window', code)(name => dependencies[name] ?? (name.endsWith('.css') ? {} : require(name)), module, module.exports, browser)
  return module.exports
}
const inboxCode = `${compile('./ReviewManagement.tsx')}\nexports.InboxView = InboxView;`
const detailCode = compile('./useSubmissionDetail.ts')
const submission = (overrides = {}) => ({
  id: 'one', review_revision: 1, status: 'pending', analysis_state: 'completed', analysis_completed_at: '2026-12-10T01:00:00Z',
  military_number: '22-1', extraction: { fields: {} }, ...overrides,
})
const row = item => ({ id: item.id, person_name: '검토 대상자', person_id: item.military_number, file_path: '/pdf', submission: item })
function nodes(node, path = 'root', ancestors = []) {
  if (Array.isArray(node)) return node.flatMap((child, index) => nodes(child, `${path}/${index}`, ancestors))
  if (!node || typeof node !== 'object') return []
  return [{ node, path, ancestors }, ...nodes(node.props?.children, `${path}/${String(node.type)}:${node.key ?? ''}`, [...ancestors, node])]
}
function harness(initial = submission()) {
  let queue = [row(initial)], cursor = 0, changed = false, disposed = false, deferred = false, active = true
  const slots = [], effects = [], requests = []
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
    useMemo: factory => factory(),
    useEffect(effect, deps) {
      const index = cursor++, previous = slots[index]
      if (previous && deps.every((value, offset) => Object.is(value, previous.deps[offset]))) return
      const next = { deps, cleanup: null }; slots[index] = next
      effects.push(() => { previous?.cleanup?.(); next.cleanup = effect() })
    },
  }
  const useSubmissionDetail = load(detailCode, {
    react, './classifierApi': {
      loadSubmission(id, signal) {
        const item = queue.find(entry => entry.id === id).submission
        const entry = { id, signal, resolve: null }; requests.push(entry)
        return deferred ? new Promise(resolve => { entry.resolve = () => resolve(item) }) : Promise.resolve(item)
      },
    },
  }).default
  const EvidenceReviewPanel = () => null
  const stub = { __esModule: true, default: () => null }
  const Inbox = load(inboxCode, {
    react, './api': { reviewReason: () => '육아휴직', reviewClassification: () => '연기자' }, './reviewDrafts': {}, '../auth/auth': {}, './useSubmissionDetail': { __esModule: true, default: useSubmissionDetail },
    './EvidenceReviewPanel': { __esModule: true, default: EvidenceReviewPanel }, './DecisionResultPanel': stub, './EvidencePdf': stub, './PostponementModule': stub,
    './classifierApi': { formatApprovalTime: value => value }, '../resource/OperationalStatusBadges': stub,
    '../../components/WorkspaceTabs': stub, '../../components/PersonnelRosterParts': {},
  }).InboxView
  function render() {
    for (let count = 0; count < 50; count += 1) {
      cursor = 0; changed = false
      const tree = Inbox({ queue, completed: [], active, onOpenAnalysis() {} })
      effects.splice(0).forEach(effect => effect())
      if (!changed) return tree
    }
    throw new Error('Inbox did not settle')
  }
  return {
    requests, render, setSubmission(item) { queue = [row(item)] }, deferRequests() { deferred = true }, setActive(value) { active = value },
    panel() { return nodes(render()).find(entry => entry.node.type === EvidenceReviewPanel) },
    toggle() { nodes(render()).find(entry => entry.node.props?.className === 'review-confirm-title').node.props.onClick() },
    async flush() { for (let count = 0; count < 8; count += 1) { render(); await Promise.resolve() } return render() },
    dispose() { disposed = true; slots.forEach(slot => slot?.cleanup?.()) },
  }
}

test('collapsing and reopening a document keeps the review component at the same keyed position', async t => {
  const h = harness(); t.after(() => h.dispose()); await h.flush()
  const initial = h.panel()
  assert.ok(initial, 'Collapsed content must remain mounted so its draft and initial evidence survive')
  assert.ok(initial.ancestors.some(node => node.props.hidden === true))
  for (const hidden of [false, true, false]) {
    h.toggle()
    const current = h.panel()
    assert.ok(current)
    assert.equal(current.node.key, initial.node.key)
    assert.equal(current.path, initial.path)
    assert.ok(current.ancestors.some(node => node.props.hidden === hidden))
  }
  assert.equal(h.requests.length, 1, 'Folding the panel must not reload the document')
})

test('same-document analysis refreshes retain the review component while details are loading', async t => {
  const h = harness(); t.after(() => h.dispose()); await h.flush(); h.toggle()
  const initial = h.panel()
  h.deferRequests()
  h.setSubmission(submission({ review_revision: 2, analysis_state: 'analyzing', reanalysis: true }))
  await h.flush()
  assert.equal(h.panel().path, initial.path)
  assert.equal(h.panel().node.key, initial.node.key)
  assert.equal(h.panel().node.props.submission.analysis_state, 'analyzing')
  const pending = h.requests.at(-1)
  h.setSubmission(submission({ review_revision: 3, reanalysis: true, analysis_completed_at: '2026-12-11T02:00:00Z' }))
  await h.flush()
  assert.equal(pending.signal.aborted, true)
  assert.equal(h.panel().path, initial.path)
  assert.equal(h.panel().node.key, initial.node.key)
  h.requests.at(-1).resolve(); await h.flush()
  assert.equal(h.panel().path, initial.path)
  assert.equal(h.panel().node.key, initial.node.key)
  assert.equal(h.panel().node.props.submission.analysis_completed_at, '2026-12-11T02:00:00Z')
})

test('switching to another document changes the review key and never displays the previous detail', async t => {
  const h = harness(); t.after(() => h.dispose()); await h.flush()
  const previous = h.panel()
  h.deferRequests(); h.setSubmission(submission({ id: 'two' }))
  h.render()
  assert.equal(h.panel(), undefined)
  h.requests.at(-1).resolve(); await h.flush()
  assert.notEqual(h.panel().node.key, previous.node.key)
  assert.equal(h.panel().node.props.submission.id, 'two')
})

test('an inactive inbox keeps the panel mounted but pauses detail requests until it returns', async t => {
  const h = harness(); t.after(() => h.dispose()); await h.flush()
  const initial = h.panel()
  h.setActive(false); await h.flush()
  assert.equal(h.requests.at(-1).signal.aborted, true)
  assert.equal(h.panel().node.props.active, false)
  h.setSubmission(submission({ review_revision: 2, analysis_completed_at: '2026-12-11T03:00:00Z' })); await h.flush()
  assert.equal(h.requests.length, 1)
  assert.equal(h.panel().path, initial.path)
  assert.equal(h.panel().node.key, initial.node.key)
  h.setActive(true); await h.flush()
  assert.equal(h.requests.length, 2)
  assert.equal(h.panel().node.props.active, true)
  assert.equal(h.panel().node.props.submission.analysis_completed_at, '2026-12-11T03:00:00Z')
})

function draftSession() {
  let token = 'session-one'
  const browser = new EventTarget()
  const registry = load(compile('../auth/unsavedWork.ts'), {}, browser)
  const drafts = load(compile('./reviewDrafts.ts'), {
    '../auth/unsavedWork': registry, '../auth/auth': { readAuth: () => token ? { token } : null },
  }, browser)
  return {
    drafts, registry,
    changeToken(value) { token = value; browser.dispatchEvent(new Event('training-auth-change')) },
    unloadWarns() {
      const event = new Event('beforeunload', { cancelable: true })
      browser.dispatchEvent(event)
      return event.defaultPrevented
    },
  }
}

function managementHarness(session = draftSession()) {
  let cursor = 0, changed = false, active = true, data = { people: [], queue: [row(submission())], completed: [] }
  let handleLoad
  const slots = [], effects = [], requests = [], reconciled = [], timers = new Map(), listeners = new Map()
  let timerId = 0
  const react = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = initial
      return [slots[index], value => { const next = typeof value === 'function' ? value(slots[index]) : value; if (!Object.is(next, slots[index])) { slots[index] = next; changed = true } }]
    },
    useEffect(effect, deps) {
      const index = cursor++, previous = slots[index]
      if (previous && deps.every((value, offset) => Object.is(value, previous.deps[offset]))) return
      const next = { deps, cleanup: null }; slots[index] = next
      effects.push(() => { previous?.cleanup?.(); next.cleanup = effect() })
    },
  }
  const stub = { __esModule: true, default: () => null }
  const module = load(inboxCode, {
    react, './api': { createReviewLoader: () => async (signal, refreshRoster) => { requests.push({ signal, refreshRoster }); return handleLoad ? handleLoad() : data } },
    './reviewDrafts': { ...session.drafts, reconcileReviewDrafts(items) { reconciled.push(items); session.drafts.reconcileReviewDrafts(items) } },
    './useSubmissionDetail': stub, './EvidenceReviewPanel': stub, './DecisionResultPanel': stub, './EvidencePdf': stub, './PostponementModule': stub,
    './classifierApi': {}, '../resource/OperationalStatusBadges': stub, '../../components/WorkspaceTabs': stub,
    '../../components/PersonnelRosterParts': {},
  }, {
    setInterval(callback) { timers.set(++timerId, callback); return timerId }, clearInterval(id) { timers.delete(id) },
    addEventListener(name, listener) { listeners.set(name, listener) }, removeEventListener(name) { listeners.delete(name) },
  })
  function render() {
    for (let count = 0; count < 50; count += 1) {
      cursor = 0; changed = false
      const tree = module.default({ active })
      effects.splice(0).forEach(effect => effect())
      if (!changed) return tree
    }
    throw new Error('Management did not settle')
  }
  return {
    requests, timers, listeners, reconciled, session, setActive(value) { active = value }, setData(value) { data = value }, setHandleLoad(value) { handleLoad = value },
    inbox() { return nodes(render()).find(entry => entry.node.type === module.InboxView) },
    setTab(tab) { nodes(render()).find(entry => entry.node.type?.name === 'Tabs').node.props.setTab(tab) },
    async flush() { for (let count = 0; count < 8; count += 1) { render(); await Promise.resolve() } return render() },
    dispose() { slots.forEach(slot => slot?.cleanup?.()) },
  }
}

test('the reanalysis tab action retains the same inbox and pauses polling until return', async t => {
  const h = managementHarness(); t.after(() => h.dispose()); await h.flush()
  const initial = h.inbox()
  assert.equal(initial.node.props.active, true)
  assert.equal(h.timers.size, 1)
  initial.node.props.onOpenAnalysis('one'); await h.flush()
  assert.equal(h.inbox().path, initial.path)
  assert.ok(h.inbox().ancestors.some(node => node.props.hidden === true))
  assert.equal(h.inbox().node.props.active, false)
  assert.equal(h.timers.size, 0)
  assert.equal(h.listeners.size, 0)
  assert.equal(h.requests.at(-1).signal.aborted, true)
  const fresh = submission({ review_revision: 4, analysis_completed_at: '2026-12-11T03:00:00Z' })
  h.setData({ people: [], queue: [row(fresh)], completed: [] })
  await h.flush(); assert.equal(h.requests.length, 1)
  h.setTab('inbox'); await h.flush()
  assert.equal(h.inbox().path, initial.path)
  assert.ok(h.inbox().ancestors.some(node => node.props.hidden === false))
  assert.equal(h.inbox().node.props.active, true)
  assert.equal(h.inbox().node.props.queue[0].submission.review_revision, 4)
  assert.equal(h.requests.length, 2)
  assert.equal(h.timers.size, 1)
})

test('inactive management pauses polling and propagates inactivity without removing its inbox', async t => {
  const h = managementHarness(); t.after(() => h.dispose()); await h.flush()
  const initial = h.inbox()
  h.setActive(false); await h.flush()
  assert.equal(h.inbox().path, initial.path)
  assert.equal(h.inbox().node.props.active, false)
  assert.equal(h.timers.size, 0)
  assert.equal(h.listeners.size, 0)
  assert.equal(h.requests.length, 1)
  h.setActive(true); await h.flush()
  assert.equal(h.inbox().path, initial.path)
  assert.equal(h.inbox().node.props.active, true)
  assert.equal(h.requests.length, 2)
  assert.equal(h.timers.size, 1)
})

test('polling uses a light refresh while focus, changes and tab entry refresh the roster', async t => {
  const h = managementHarness(); t.after(() => h.dispose()); await h.flush()
  const initial = h.inbox()
  h.timers.values().next().value(); await h.flush()
  assert.equal(h.requests.at(-1).refreshRoster, false)
  for (const event of ['focus', 'review-data-changed']) {
    h.listeners.get(event)(); await h.flush()
    assert.equal(h.requests.at(-1).refreshRoster, true)
    assert.equal(h.inbox().path, initial.path)
  }
  const previous = h.requests.at(-1)
  h.setTab('roster'); await h.flush()
  assert.equal(previous.signal.aborted, true)
  assert.equal(h.inbox().path, initial.path)
})

test('changes received during a request trigger one full refresh after it finishes', async t => {
  const h = managementHarness(); t.after(() => h.dispose())
  let finish
  const pending = new Promise(resolve => { finish = resolve })
  h.setHandleLoad(() => pending)
  await h.flush()
  h.listeners.get('review-data-changed')()
  h.listeners.get('focus')()
  assert.equal(h.requests.length, 1)
  h.setHandleLoad(undefined)
  finish({ people: [], queue: [row(submission())], completed: [] })
  await h.flush()
  assert.equal(h.requests.length, 2)
  assert.equal(h.requests[1].refreshRoster, true)
})

test('main-menu unmount and return preserve checks and the logout warning in the same session', async () => {
  const session = draftSession()
  const h = managementHarness(session); await h.flush()
  session.drafts.saveReviewDraft(submission(), { identity: true })
  h.dispose()
  assert.deepEqual(session.drafts.reviewDraftChecks(submission()), { identity: true })
  assert.equal(session.registry.getUnsavedWork().length, 1)
  assert.equal(session.unloadWarns(), true)
  session.changeToken('session-one')
  const reopened = managementHarness(session); await reopened.flush()
  assert.deepEqual(session.drafts.reviewDraftChecks(submission()), { identity: true })
  reopened.dispose()
  assert.equal(session.registry.getUnsavedWork().length, 1)
})

for (const nextToken of [null, 'session-two']) {
  test(`session changes clear drafts immediately while the review page is unmounted: ${nextToken}`, async () => {
    const session = draftSession()
    const h = managementHarness(session); await h.flush()
    session.drafts.saveReviewDraft(submission(), { identity: true })
    h.dispose()
    session.changeToken(nextToken)
    assert.deepEqual(session.drafts.reviewDraftChecks(submission()), {})
    assert.deepEqual(session.registry.getUnsavedWork(), [])
    assert.equal(session.unloadWarns(), false)
    if (nextToken === null) session.changeToken('new-login')
    const reopened = managementHarness(session); await reopened.flush()
    assert.deepEqual(session.drafts.reviewDraftChecks(submission()), {})
    reopened.dispose()
  })
}

test('the inbox separates classification from the detailed review reason', async t => {
  const h = harness(); t.after(() => h.dispose())
  const tree = await h.flush()
  const headers = nodes(tree).filter(({ node }) => node.type === 'th').map(({ node }) => node.props.children)
  assert.deepEqual(headers.slice(1), ['No.', '이름', '분류', '검토 사유', '신청 접수일'])
  const cells = nodes(tree).filter(({ node }) => node.type === 'td').map(({ node }) => node.props.children)
  assert.equal(cells[3], '연기자')
  assert.equal(cells[4], '육아휴직')
})
