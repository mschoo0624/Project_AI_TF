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
const { DEFAULT_ROSTER_COLUMNS, normalizeRosterColumns, readRosterColumns, resetRosterColumns,
  rosterColumnsStorageKey, writeRosterColumns, toggleRosterColumn, moveRosterColumn,
  hasFormationMismatch } = module.exports

function makeStorage() {
  const values = new Map()
  return {
    values,
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  }
}

test('default roster columns are 이름, 군번, 훈련시간, 상태', () => {
  assert.deepEqual(DEFAULT_ROSTER_COLUMNS, ['name', 'military_number', 'training_remaining', 'status'])
})

test('storage key is per user id and falls back to anonymous', () => {
  assert.equal(rosterColumnsStorageKey(7), 'rosterTable.columns.v1.7')
  assert.equal(rosterColumnsStorageKey(undefined), 'rosterTable.columns.v1.anonymous')
  assert.equal(rosterColumnsStorageKey(''), 'rosterTable.columns.v1.anonymous')
})

test('column ids and order persist per user and reset restores defaults', () => {
  const storage = makeStorage()
  let columns = toggleRosterColumn(DEFAULT_ROSTER_COLUMNS, 'squad_category', true)
  columns = toggleRosterColumn(columns, 'training_type', true)
  columns = moveRosterColumn(columns, 'training_type', -1)
  writeRosterColumns(1, columns, storage)
  assert.equal(storage.values.get('rosterTable.columns.v1.1'),
    JSON.stringify(['name', 'military_number', 'training_remaining', 'status', 'training_type', 'squad_category']))
  assert.deepEqual(readRosterColumns(1, storage),
    ['name', 'military_number', 'training_remaining', 'status', 'training_type', 'squad_category'])
  assert.deepEqual(readRosterColumns(2, storage), [...DEFAULT_ROSTER_COLUMNS])
  assert.deepEqual(resetRosterColumns(1, storage), [...DEFAULT_ROSTER_COLUMNS])
  assert.deepEqual(readRosterColumns(1, storage), [...DEFAULT_ROSTER_COLUMNS])
})

test('required columns cannot be hidden', () => {
  assert.deepEqual(toggleRosterColumn(DEFAULT_ROSTER_COLUMNS, 'status', false), [...DEFAULT_ROSTER_COLUMNS])
})

test('invalid data falls back to defaults and unknown ids are dropped', () => {
  const storage = makeStorage()
  storage.setItem(rosterColumnsStorageKey(1), '{')
  assert.deepEqual(readRosterColumns(1, storage), [...DEFAULT_ROSTER_COLUMNS])
  storage.setItem(rosterColumnsStorageKey(1), '{"a":1}')
  assert.deepEqual(readRosterColumns(1, storage), [...DEFAULT_ROSTER_COLUMNS])
  assert.deepEqual(normalizeRosterColumns(['status', 'unknown', 4, 'branch', 'branch']),
    ['name', 'military_number', 'training_remaining', 'status', 'branch'])
})

test('blocked storage never throws', () => {
  const broken = {
    getItem() { throw new Error('blocked') },
    setItem() { throw new Error('blocked') },
    removeItem() { throw new Error('blocked') },
  }
  assert.deepEqual(readRosterColumns(1, broken), [...DEFAULT_ROSTER_COLUMNS])
  assert.doesNotThrow(() => writeRosterColumns(1, ['branch'], broken))
  assert.deepEqual(resetRosterColumns(1, broken), [...DEFAULT_ROSTER_COLUMNS])
})

test('formation mismatch only applies to assigned people with a different category', () => {
  assert.equal(hasFormationMismatch({ squad_id: 3, formation_category: 'A', squad_category: 'B' }), true)
  assert.equal(hasFormationMismatch({ squad_id: 3, formation_category: 'A', squad_category: 'A' }), false)
  assert.equal(hasFormationMismatch({ squad_id: null, formation_category: 'A', squad_category: null }), false)
})
