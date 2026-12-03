import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

test('hold roster includes manual applications and follows shared current statuses, not expired approvals', async t => {
  const source = readFileSync(new URL('./api.ts', import.meta.url), 'utf8')
  const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } })
  const records = [
    { id: 1, person_id: 'held', status: 'approved', type: 'hold', reason: 'test', classifier_submission_id: null },
    { id: 2, person_id: 'expired', status: 'approved', type: 'hold', reason: 'past', classifier_submission_id: null },
    { id: 3, person_id: 'pending', status: 'pending', type: 'delay', reason: 'test', classifier_submission_id: null },
  ]
  const roster = records.map(row => ({ military_number: row.person_id, name: row.person_id,
    branch: '육군', service_year: 2, operational_statuses: row.person_id === 'held' ? ['보류', '편성 가능'] : ['편성 가능'] }))
  const requests = []
  const module = { exports: {} }
  new Function('require', 'module', 'exports', outputText)(() => ({
    API_BASE: '/api', loadSubmissionData: async () => ({ submissions: [], postponements: records }),
    request: async url => { requests.push(url); return roster },
  }), module, module.exports)
  t.mock.method(globalThis, 'fetch', async () => ({ ok: true, json: async () => [] }))
  const result = await module.exports.fetchBootstrap()
  assert.deepEqual(requests, ['/api/persons/roster'])
  assert.equal(result.people.length, 3)
  assert.equal(result.people.find(row => row.person_id === 'held').classification, '보류')
  assert.equal(result.people.find(row => row.person_id === 'expired').classification, '일반')
  assert.equal(result.people.find(row => row.person_id === 'pending').pending_count, 1)
  assert.deepEqual(result.queue, [])
})
