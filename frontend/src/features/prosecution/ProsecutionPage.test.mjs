import assert from 'node:assert/strict'
import test from 'node:test'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const nodes = node => Array.isArray(node) ? node.flatMap(nodes)
  : node && typeof node === 'object' ? [node, ...nodes(node.props?.children)] : []
const SAVED_PATH = '/prosecution-documents'
const TARGETS_PATH = '/reservists/prosecution-targets'

function harness(initial = {}) {
  const slots = [], queryCalls = [], draftCalls = [], selections = []
  let cursor = 0, changed = false
  const props = { revision: 7, active: true, ...initial }
  const queries = Object.fromEntries([SAVED_PATH, TARGETS_PATH].map(path => [path, {
    data: [], loading: false, error: '', reloads: 0,
    reload() { queries[path].reloads++ },
  }]))
  const draftState = { saving: false, selectPerson(id) { selections.push(id); return true } }
  const Tabs = () => null
  const Roster = () => null
  const Draft = () => null
  const Saved = () => null
  const Page = loadTypescript(new URL('./ProsecutionPage.tsx', import.meta.url), {
    stubRelativeImports: true, dependencies: {
      react: { useState(initialValue) {
        const index = cursor++
        if (!(index in slots)) slots[index] = typeof initialValue === 'function' ? initialValue() : initialValue
        return [slots[index], value => {
          const next = typeof value === 'function' ? value(slots[index]) : value
          if (!Object.is(next, slots[index])) { slots[index] = next; changed = true }
        }]
      } },
      '../../components/WorkspaceTabs': { __esModule: true, default: Tabs },
      './ProsecutionRoster': { __esModule: true, default: Roster },
      './ProsecutionDraft': { __esModule: true, default: Draft },
      './ProsecutionSavedDocuments': { __esModule: true, default: Saved },
      './useProsecutionDraft': { __esModule: true, default: (...args) => { draftCalls.push(args); return draftState } },
      './useProsecutionQuery': { useProsecutionQuery(path, revision, enabled) {
        assert.ok(Object.hasOwn(queries, path), `Unexpected query ${path}`)
        queryCalls.push({ path, revision, enabled })
        return queries[path]
      } },
    },
  }).default
  function render() {
    for (let attempt = 0; attempt < 10; attempt++) {
      cursor = 0; changed = false
      const tree = Page(props)
      if (!changed) return tree
    }
    throw new Error('Prosecution page did not settle')
  }
  const child = (type, tree = render()) => nodes(tree).find(node => node.type === type)
  return {
    props, queries, queryCalls, draftCalls, selections, render,
    tabs: () => child(Tabs), roster: () => child(Roster), draft: () => child(Draft), saved: () => child(Saved),
    setTab(value) { child(Tabs).props.onChange(value); return render() },
    lastQuery(path = SAVED_PATH) { return queryCalls.filter(call => call.path === path).at(-1) },
  }
}

test('saved-document history is queried only for an active target-list tab', () => {
  const h = harness({ active: false })
  h.render()
  assert.deepEqual(h.lastQuery(), { path: SAVED_PATH, revision: 7, enabled: false })
  h.props.active = true; h.render()
  assert.deepEqual(h.lastQuery(), { path: SAVED_PATH, revision: 7, enabled: true })
  assert.equal(h.roster().props.savedDocumentsQuery, h.queries[SAVED_PATH])
  for (const tab of ['draft', 'saved']) {
    h.setTab(tab)
    assert.equal(h.lastQuery().enabled, false)
  }
  h.setTab('targets')
  assert.equal(h.lastQuery().enabled, true)
  h.props.active = false; h.render()
  assert.equal(h.lastQuery().enabled, false)
  assert.equal(h.lastQuery(TARGETS_PATH).enabled, false)
  assert.deepEqual(h.draftCalls.at(-1), [7, false])
})

test('saving a document advances the history revision and focuses it in the saved tab before refreshing the roster', () => {
  const h = harness()
  h.roster().props.onWrite('person-one')
  assert.deepEqual(h.selections, ['person-one'])
  assert.equal(h.tabs().props.value, 'draft')
  assert.equal(h.lastQuery().revision, 7, 'Opening a draft alone is not a completed document')
  h.draft().props.onSaved('saved-one')
  assert.equal(h.tabs().props.value, 'saved')
  assert.equal(h.saved().props.active, true)
  assert.equal(h.saved().props.focusId, 'saved-one')
  assert.equal(h.saved().props.revision, 8)
  assert.deepEqual(h.lastQuery(), { path: SAVED_PATH, revision: 8, enabled: false })
  const refreshed = [{ id: 'saved-one', military_number: 'person-one', name: '합성 인원' }]
  h.queries[SAVED_PATH].data = refreshed
  h.setTab('targets')
  assert.deepEqual(h.lastQuery(), { path: SAVED_PATH, revision: 8, enabled: true })
  assert.equal(h.roster().props.savedDocumentsQuery.data, refreshed)
  h.props.revision = 10; h.render()
  assert.equal(h.lastQuery().revision, 11, 'External business revisions and saved revisions both refresh the history')
})

test('successful deletion reloads saved history and the returned target list receives the refreshed documents', () => {
  const h = harness()
  h.queries[SAVED_PATH].data = [{ id: 'saved-one', military_number: 'person-one' }]
  h.setTab('saved')
  assert.equal(h.lastQuery().enabled, false)
  h.saved().props.onDeleted()
  assert.equal(h.queries[SAVED_PATH].reloads, 1)
  assert.equal(h.queries[TARGETS_PATH].reloads, 0)
  assert.equal(h.tabs().props.value, 'saved', 'Deleting does not interrupt the saved-document workspace')
  h.queries[SAVED_PATH].data = []
  h.setTab('targets')
  assert.equal(h.lastQuery().enabled, true)
  assert.equal(h.roster().props.savedDocumentsQuery, h.queries[SAVED_PATH])
  assert.deepEqual(h.roster().props.savedDocumentsQuery.data, [])
})
