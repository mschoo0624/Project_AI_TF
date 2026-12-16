import assert from 'node:assert/strict'
import test from 'node:test'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'

const { readRosterRoute, rosterDetailUrl, navigateRosterDetail } = loadTypescript(new URL('./rosterNavigation.ts', import.meta.url))

test('roster links select the requested person and tab, with training as the safe default', () => {
  assert.deepEqual(readRosterRoute(new URL('http://local/roster?person=TEST-001&tab=card')), { person: 'TEST-001', tab: 'card' })
  for (const suffix of ['', '&tab=training', '&tab=unknown']) {
    assert.deepEqual(readRosterRoute(new URL(`http://local/roster?person=TEST-001${suffix}`)), { person: 'TEST-001', tab: 'training' })
  }
  assert.deepEqual(readRosterRoute(new URL('http://local/roster')), { person: null, tab: 'training' })
  assert.equal(readRosterRoute(new URL('http://local/?person=TEST-001')), null)
  const person = 'TEST-?&=# /'
  assert.equal(readRosterRoute(new URL(rosterDetailUrl(person, 'card'), 'http://local')).person, person)
  assert.equal(rosterDetailUrl(null), '/roster')
})

test('person navigation pushes history but tab selection replaces it and preserves existing history state', () => {
  const previous = globalThis.window
  const calls = []
  const historyState = { assignmentReturn: 'synthetic-only' }
  const location = new URL('http://local/')
  const record = (operation, state, _, url) => { calls.push({ operation, state, url }); location.href = new URL(url, location).href }
  globalThis.window = {
    location,
    history: { state: historyState, pushState: (...args) => record('push', ...args), replaceState: (...args) => record('replace', ...args) },
    dispatchEvent: event => { assert.equal(event.type, 'roster-route-change') },
  }
  try {
    navigateRosterDetail('TEST-001', 'training')
    navigateRosterDetail('TEST-001', 'card', true)
    navigateRosterDetail('TEST-001', 'card', true)
    navigateRosterDetail(null, 'training')
    assert.deepEqual(calls.map(call => call.operation), ['push', 'replace', 'push'])
    assert.ok(calls.every(call => call.state === historyState))
    assert.equal(location.pathname, '/roster')
    assert.equal(location.search, '')
  } finally { globalThis.window = previous }
})
