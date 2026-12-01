import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('./draft.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const { applySources, createBlankDraft, isLinkedField, trainingLaw } = await import(
  `data:text/javascript;base64,${Buffer.from(compiled).toString('base64')}`,
)

const record = (training_type, dates = ['2026-10-05'], training_round = 1) => ({
  id: training_round, training_type, dates, training_round, service_year: 4,
  attendance_status: '무단불참', confirmed_by: 'test',
})
const sources = {
  person: { name: '가상대상자', military_number: 'test-001', rank: '병장', reserve_unit: '가상동대' },
  document_defaults: { number: '2026-01호', police: '광주북부경찰서', commander: '김민준',
    complainant_address: '전남광주 북구 설죽로 447', office_phone: '062-1231-2312', mobile_phone: '010-1231-2312' },
  is_target: true, reasons: [], records: [],
}

test('training selection determines the specific law, including Type I aliases', () => {
  for (const type of ['동원훈련Ⅰ형', '동원훈련 I 형', '동원훈련1형']) {
    assert.equal(trainingLaw([record(type)]), '병역법 제90조제1항제1호')
  }
  for (const type of ['동원훈련Ⅱ형', '동원훈련II형', '기본훈련', '작계훈련']) {
    assert.equal(trainingLaw([record(type)]), '예비군법 제15조제9항제1호')
  }
  assert.equal(trainingLaw([record('기본훈련'), record('작계훈련'), record('동원훈련Ⅰ형')]),
    '예비군법 제15조제9항제1호, 병역법 제90조제1항제1호')
  assert.equal(trainingLaw([record('미등록 훈련')]), '')
})

test('summary includes actual missed dates, type and round without inventing notice facts', () => {
  const form = applySources(createBlankDraft(), sources, [record('동원훈련Ⅰ형')])
  assert.equal(form.summary, '2026.10.05 동원훈련Ⅰ형 1차 무단불참.')
  assert.equal(form.period, '2026.10.05')
  assert.equal(form.police, '광주북부경찰서')
  for (const key of ['location', 'delivered_at', 'deliverer', 'recipient']) assert.equal(form[key], '')
  assert.equal(isLinkedField('police', sources, false), true)
})

test('changing selection refreshes the clause and keeps sparse dates separate across years', () => {
  const initial = applySources(createBlankDraft(), sources, [record('동원훈련Ⅰ형')])
  const records = [record('기본훈련', ['2025-12-31', '2026-01-01', '2026-01-10'], 3)]
  const changed = applySources({ ...initial, evidence: '담당자 입력 자료' }, sources, records)
  assert.equal(changed.law, '예비군법 제15조제9항제1호')
  assert.equal(changed.period, '2025.12.31, 2026.01.01, 01.10')
  assert.equal(changed.summary, '2025.12.31, 2026.01.01, 01.10 기본훈련 3차 무단불참.')
  assert.equal(changed.evidence, '담당자 입력 자료')
  const empty = applySources(changed, sources, [])
  assert.equal(empty.summary, '')
  assert.equal(empty.period, '')
  assert.equal(empty.law, '')
})
