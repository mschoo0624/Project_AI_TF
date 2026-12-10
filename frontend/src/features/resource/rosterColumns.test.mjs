import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('./rosterColumns.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
})
const module = { exports: {} }
new Function('module', 'exports', outputText)(module, module.exports)
const { DEFAULT_ROSTER_COLUMNS, normalizeRosterColumns, readRosterColumns,
  resetRosterColumns, rosterColumnsStorageKey, writeRosterColumns } = module.exports

function makeStorage() {
  const values = new Map()
  return {
    values,
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  }
}

test('default roster columns are the four requested columns', () => {
  assert.deepEqual(DEFAULT_ROSTER_COLUMNS, ['name', 'military_number', 'training_remaining', 'status'])
})

test('optional visibility persists per user while required columns remain visible', () => {
  const storage = makeStorage()
  writeRosterColumns('alpha', ['service_year', 'position'], storage)
  assert.deepEqual(readRosterColumns('alpha', storage),
    ['name', 'military_number', 'training_remaining', 'status', 'service_year', 'position'])
  assert.deepEqual(readRosterColumns('beta', storage), [...DEFAULT_ROSTER_COLUMNS])
  resetRosterColumns('alpha', storage)
  assert.deepEqual(readRosterColumns('alpha', storage), [...DEFAULT_ROSTER_COLUMNS])
})

test('invalid saved values fall back to defaults and ignore unknown columns', () => {
  const storage = makeStorage()
  storage.setItem(rosterColumnsStorageKey('alpha'), '{')
  assert.deepEqual(readRosterColumns('alpha', storage), [...DEFAULT_ROSTER_COLUMNS])
  assert.deepEqual(normalizeRosterColumns(['branch', 'unknown', 4]),
    [...DEFAULT_ROSTER_COLUMNS])
  assert.deepEqual(normalizeRosterColumns(['branch', 'unknown']),
    [...DEFAULT_ROSTER_COLUMNS, 'branch'])
})
