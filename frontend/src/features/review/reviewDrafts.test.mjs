import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

function session() {
  const module = { exports: {} }, notices = new Map()
  const source = readFileSync(new URL('./reviewDrafts.ts', import.meta.url), 'utf8')
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
  new Function('require', 'module', 'exports', code)(() => ({ setUnsavedWork(key, text) { text ? notices.set(key, text) : notices.delete(key) } }), module, module.exports)
  return { ...module.exports, notices }
}
const item = (overrides = {}) => ({ id: 'one', status: 'pending', analysis_state: 'completed', review_revision: 3, ...overrides })

test('session drafts copy values and register only genuinely unfinished checks', () => {
  const store = session(), checks = { identity: true }
  store.saveReviewDraft(item(), checks); checks.identity = false
  assert.deepEqual(store.reviewDraftChecks(item()), { identity: true })
  assert.ok(store.notices.has('review'))
  const retrieved = store.reviewDraftChecks(item()); retrieved.identity = false
  assert.equal(store.reviewDraftChecks(item()).identity, true)
  store.saveReviewDraft(item(), { identity: false })
  assert.deepEqual(store.reviewDraftChecks(item()), {})
  assert.equal(store.notices.size, 0)
})

for (const latest of [[], [item({ review_revision: 4 })], [item({ status: 'approved' })], [item({ analysis_state: 'analyzing' })]]) {
  test(`polling invalidates drafts after document changes: ${JSON.stringify(latest)}`, () => {
    const store = session(); store.saveReviewDraft(item(), { identity: true })
    store.reconcileReviewDrafts(latest)
    assert.deepEqual(store.reviewDraftChecks(item()), {})
    assert.equal(store.notices.size, 0)
  })
}

test('refresh with the same revision preserves checks; successful decisions and logout clear them', () => {
  const store = session(); store.saveReviewDraft(item(), { identity: true })
  store.reconcileReviewDrafts([item()])
  assert.equal(store.reviewDraftChecks(item()).identity, true)
  store.discardReviewDraft('one'); assert.equal(store.notices.size, 0)
  store.saveReviewDraft(item(), { identity: true }); store.resetReviewDrafts()
  assert.deepEqual(store.reviewDraftChecks(item()), {})
  assert.equal(store.notices.size, 0)
  assert.deepEqual(session().reviewDraftChecks(item()), {})
})
