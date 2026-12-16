import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const code = ts.transpileModule(readFileSync(new URL('./rankingRules.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const rules = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)

const tab = tiers => ({ label: '', rest_tier: 2, rest_label: '', tiers })
const loaded = rules.draftFromTabs({
  병사: tab([[{ kind: 'position', value: '보병', sub_order: 'year_desc', label: '보병 (병장만)' }],
    [{ kind: 'position', value: '운전병', sub_order: 'license_desc' }], [], []]),
  부사관: tab([[], [], [], []]),
  장교: tab([[], [], [], []]),
})

test('an item sits in only one tier and keeps its sub-order when moved between tiers', () => {
  const moved = rules.addItem(loaded, '병사', 3, 'position', '운전병')
  assert.deepEqual(moved.병사.map(tier => tier.map(item => item.value)), [['보병'], [], [], ['운전병']])
  assert.equal(moved.병사[3][0].sub_order, 'license_desc')
  assert.equal(rules.tierOf(moved, '병사', 'position', '운전병'), 3)
  assert.equal(rules.tierOf(moved, '부사관', 'position', '운전병'), -1)
  assert.deepEqual(loaded.병사[1].map(item => item.value), ['운전병'], 'the original draft is not mutated')
  const added = rules.addItem(loaded, '부사관', 0, 'specialty', '411101')
  assert.equal(added.부사관[0][0].sub_order, 'fit')
  assert.equal(rules.addItem(loaded, '병사', 4, 'position', '행정병'), loaded)
})

test('reorder, sub-order, remove and payload round trip', () => {
  let draft = rules.addItem(loaded, '병사', 0, 'position', '행정병')
  draft = rules.moveItem(draft, '병사', 'position', '행정병', -1)
  assert.deepEqual(draft.병사[0].map(item => item.value), ['행정병', '보병'])
  assert.equal(rules.moveItem(draft, '병사', 'position', '행정병', -1), draft)
  draft = rules.setSubOrder(draft, '병사', 'position', '보병', 'year_asc')
  assert.equal(draft.병사[0][1].sub_order, 'year_asc')
  draft = rules.removeItem(draft, '병사', 'position', '행정병')
  assert.equal(rules.tierOf(draft, '병사', 'position', '행정병'), -1)
  const payload = rules.toPayload(draft)
  assert.deepEqual(Object.keys(payload), ['병사', '부사관', '장교'])
  assert.equal(payload.병사.tiers.length, 4)
  assert.ok(!('label' in payload.병사.tiers[0][0]))
  assert.ok(rules.sameDraft(loaded, rules.draftFromTabs({ 병사: tab(loaded.병사), 부사관: tab(loaded.부사관), 장교: tab(loaded.장교) })))
  assert.ok(!rules.sameDraft(loaded, draft))
})

test('catalog search and labels', () => {
  const entries = [{ value: '411101', text: '의무병 의무' }, { value: '241102', text: '운전병' }, { value: '행정병' }]
  assert.deepEqual(rules.searchCatalog(entries, '의무').map(entry => entry.value), ['411101'])
  assert.deepEqual(rules.searchCatalog(entries, ' 2411 ').map(entry => entry.value), ['241102'])
  assert.equal(rules.searchCatalog(entries, '').length, 3)
  assert.equal(rules.rulesLabel({ version: 0, source: 'default', fingerprint: 'x' }), '기본값')
  assert.equal(rules.rulesLabel({ version: 3, source: 'saved', fingerprint: 'x' }), '동대 저장 기준 · v3')
})
