import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('./rosterColumns.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
})
const module = { exports: {} }
new Function('module', 'exports', outputText)(module, module.exports)
const { DEFAULT_ROSTER_COLUMNS, normalizeRosterColumns, readRosterLayout, resetRosterLayout, writeRosterLayout,
  rosterColumnsStorageKey, toggleRosterColumn, moveRosterColumn, hasFormationMismatch, clampRosterColumnWidth,
  autoFitRosterColumnWidth, defaultRosterColumnWidth, rosterColumnWidth,
  ROSTER_COLUMN_MIN_WIDTH, ROSTER_COLUMN_MAX_WIDTH } = module.exports

function makeStorage() {
  const values = new Map()
  return {
    values,
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  }
}

const defaults = () => ({ columns: [...DEFAULT_ROSTER_COLUMNS], widths: {} })

test('default roster columns are 이름, 군번, 훈련시간, 상태', () => {
  assert.deepEqual(DEFAULT_ROSTER_COLUMNS, ['name', 'military_number', 'training_remaining', 'status'])
})

test('storage key is orgTable.columns.v1.<userId> and falls back to anonymous', () => {
  assert.equal(rosterColumnsStorageKey(7), 'orgTable.columns.v1.7')
  assert.equal(rosterColumnsStorageKey(undefined), 'orgTable.columns.v1.anonymous')
  assert.equal(rosterColumnsStorageKey(''), 'orgTable.columns.v1.anonymous')
})

test('column ids, order and widths persist per user and screen; reset restores defaults', () => {
  const storage = makeStorage()
  let columns = toggleRosterColumn(DEFAULT_ROSTER_COLUMNS, 'squad_category', true)
  columns = toggleRosterColumn(columns, 'training_type', true)
  columns = moveRosterColumn(columns, 'training_type', -1)
  writeRosterLayout(1, { columns, widths: { military_number: 210, status: 90 } }, storage)
  const order = ['name', 'military_number', 'training_remaining', 'status', 'training_type', 'squad_category']
  assert.deepEqual(JSON.parse(storage.values.get('orgTable.columns.v1.1')),
    { roster: { columns: order, widths: { military_number: 210, status: 90 } } })
  assert.deepEqual(readRosterLayout(1, storage), { columns: order, widths: { military_number: 210, status: 90 } })
  assert.deepEqual(readRosterLayout(2, storage), defaults())
  assert.deepEqual(resetRosterLayout(1, storage), defaults())
  assert.deepEqual(readRosterLayout(1, storage), defaults())
  assert.equal(storage.values.has('orgTable.columns.v1.1'), false)
})

test('reset keeps other screens stored under the same user key', () => {
  const storage = makeStorage()
  storage.setItem('orgTable.columns.v1.1', JSON.stringify({ other: { columns: ['x'], widths: {} } }))
  writeRosterLayout(1, { columns: [...DEFAULT_ROSTER_COLUMNS], widths: { name: 300 } }, storage)
  resetRosterLayout(1, storage)
  assert.deepEqual(JSON.parse(storage.values.get('orgTable.columns.v1.1')), { other: { columns: ['x'], widths: {} } })
})

test('legacy rosterTable key is migrated on read and cleared on reset', () => {
  const storage = makeStorage()
  storage.setItem('rosterTable.columns.v1.5', JSON.stringify(['name', 'branch']))
  assert.deepEqual(readRosterLayout(5, storage),
    { columns: ['military_number', 'training_remaining', 'status', 'name', 'branch'], widths: {} })
  resetRosterLayout(5, storage)
  assert.equal(storage.values.has('rosterTable.columns.v1.5'), false)
})

test('widths are clamped to min/max and invalid widths are dropped', () => {
  assert.equal(clampRosterColumnWidth(10), ROSTER_COLUMN_MIN_WIDTH)
  assert.equal(clampRosterColumnWidth(5000), ROSTER_COLUMN_MAX_WIDTH)
  const storage = makeStorage()
  storage.setItem('orgTable.columns.v1.1', JSON.stringify({ roster: {
    columns: ['status', 'unknown'], widths: { name: 5, status: 9999, unknown: 100, branch: 'wide', rank: null } } }))
  assert.deepEqual(readRosterLayout(1, storage), {
    columns: ['name', 'military_number', 'training_remaining', 'status'],
    widths: { name: ROSTER_COLUMN_MIN_WIDTH, status: ROSTER_COLUMN_MAX_WIDTH },
  })
  assert.equal(rosterColumnWidth({}, 'status'), defaultRosterColumnWidth('status'))
})

test('double-click auto-fits, and a second double-click returns to the default width', () => {
  assert.equal(autoFitRosterColumnWidth('military_number', 130, 171.4), 171)
  assert.equal(autoFitRosterColumnWidth('military_number', 171, 171.4), defaultRosterColumnWidth('military_number'))
  assert.equal(autoFitRosterColumnWidth('name', 150, 2), ROSTER_COLUMN_MIN_WIDTH)
})

test('required columns cannot be hidden', () => {
  assert.deepEqual(toggleRosterColumn(DEFAULT_ROSTER_COLUMNS, 'status', false), [...DEFAULT_ROSTER_COLUMNS])
})

test('invalid data falls back to defaults and unknown ids are dropped', () => {
  const storage = makeStorage()
  storage.setItem(rosterColumnsStorageKey(1), '{')
  assert.deepEqual(readRosterLayout(1, storage), defaults())
  storage.setItem(rosterColumnsStorageKey(1), '[1,2]')
  assert.deepEqual(readRosterLayout(1, storage), defaults())
  storage.setItem(rosterColumnsStorageKey(1), '{"roster":7}')
  assert.deepEqual(readRosterLayout(1, storage), defaults())
  assert.deepEqual(normalizeRosterColumns(['status', 'unknown', 4, 'branch', 'branch']),
    ['name', 'military_number', 'training_remaining', 'status', 'branch'])
})

test('corrupt stored data is replaced on the next write', () => {
  const storage = makeStorage()
  storage.setItem(rosterColumnsStorageKey(1), '{')
  writeRosterLayout(1, { columns: [...DEFAULT_ROSTER_COLUMNS], widths: { name: 200 } }, storage)
  assert.deepEqual(readRosterLayout(1, storage).widths, { name: 200 })
})

test('blocked storage never throws', () => {
  const broken = {
    getItem() { throw new Error('blocked') },
    setItem() { throw new Error('blocked') },
    removeItem() { throw new Error('blocked') },
  }
  assert.deepEqual(readRosterLayout(1, broken), defaults())
  assert.doesNotThrow(() => writeRosterLayout(1, { columns: ['branch'], widths: {} }, broken))
  assert.deepEqual(resetRosterLayout(1, broken), defaults())
})

test('formation mismatch only applies to assigned people with a different category', () => {
  assert.equal(hasFormationMismatch({ squad_id: 3, formation_category: 'A', squad_category: 'B' }), true)
  assert.equal(hasFormationMismatch({ squad_id: 3, formation_category: 'A', squad_category: 'A' }), false)
  assert.equal(hasFormationMismatch({ squad_id: null, formation_category: 'A', squad_category: null }), false)
})
