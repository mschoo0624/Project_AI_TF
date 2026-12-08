import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('./draft.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const { applyManualDefaults, applySources, complaintReason, createBlankDraft, formatTraining, isLinkedField, mergeAutomaticFields, trainingLaw, updateDraftFields } = await import(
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
  is_target: true, reasons: [], repeat: 'first', records: [],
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
  assert.equal(form.summary, '2026.10.05 ~ 2026.10.05 동원훈련Ⅰ형 1차 무단불참.')
  assert.equal(form.period, '2026.10.05 ~ 2026.10.05')
  assert.equal(form.police, '광주북부경찰서')
  for (const key of ['location', 'delivered_at', 'deliverer', 'recipient']) assert.equal(form[key], '')
  assert.equal(isLinkedField('police'), true)
  assert.equal(form.repeat, 'first')
  assert.equal(isLinkedField('repeat'), true)
  assert.equal(isLinkedField('repeat', true), true)
  assert.equal(applySources(form, { ...sources, repeat: 'repeat' }, [record('기본훈련')]).repeat, 'repeat')
})

test('registered address is filled and missing address preserves manual input', () => {
  const withAddress = { ...sources, person: { ...sources.person, address: '서울시 시험주소' } }
  assert.equal(applySources(createBlankDraft(), withAddress, []).address, '서울시 시험주소')
  assert.equal(isLinkedField('address'), false)
  const withoutAddress = { ...sources, person: { ...sources.person, address: '' } }
  assert.equal(isLinkedField('address'), false)
  assert.equal(applySources({ ...createBlankDraft(), address: '담당자 입력 주소' }, withoutAddress, []).address, '담당자 입력 주소')
})

test('mobilization periods span first to last day for both types and aliases', () => {
  for (const type of ['동원훈련Ⅰ형', '동원훈련 I 형', '동원훈련1형', '동원훈련Ⅱ형', '동원훈련 II 형', '동원훈련2형']) {
    const selected = record(type, ['2026-10-06', '2026-10-03', '2026-10-05', '2026-10-03'])
    const form = applySources(createBlankDraft(), sources, [selected])
    assert.equal(form.period, '2026.10.03 ~ 2026.10.06')
    assert.equal(form.summary, `2026.10.03 ~ 2026.10.06 ${type} 1차 무단불참.`)
    assert.equal(formatTraining(selected), `2026.10.03 ~ 2026.10.06 / ${type} 1차 / 4년차`)
    assert.ok(form.reason.includes(form.period))
    const noDates = record(type, [])
    assert.equal(applySources(createBlankDraft(), sources, [noDates]).period, '')
    assert.ok(formatTraining(noDates).startsWith('훈련일 미확인 /'))
  }
})

test('separate mobilization rounds keep separate periods alongside other training', () => {
  const records = [
    record('동원훈련Ⅱ형', ['2025-12-31', '2026-01-02'], 1),
    record('기본훈련', ['2026-04-01'], 3),
    record('동원훈련Ⅱ형', ['2026-07-03', '2026-07-06'], 2),
  ]
  const form = applySources(createBlankDraft(), sources, records)
  assert.equal(form.period, '2025.12.31 ~ 2026.01.02, 2026.04.01, 2026.07.03 ~ 2026.07.06')
  assert.equal(form.summary, '2025.12.31 ~ 2026.01.02 동원훈련Ⅱ형 1차; 2026.04.01 기본훈련 3차; 2026.07.03 ~ 2026.07.06 동원훈련Ⅱ형 2차 무단불참.')
  assert.equal(formatTraining(records[1]), '2026-04-01 / 기본훈련 3차 / 4년차')
})

test('changing selection refreshes the clause and keeps sparse dates separate across years', () => {
  const initial = applySources(createBlankDraft(), sources, [record('동원훈련Ⅰ형')])
  const records = [record('기본훈련', ['2025-12-31', '2026-01-01', '2026-01-10'], 3)]
  const changed = applySources({ ...initial, evidence: '담당자 입력 자료' }, sources, records)
  assert.equal(changed.law, '예비군법 제15조제9항제1호')
  assert.equal(changed.period, '2025.12.31, 2026.01.01, 01.10')
  assert.equal(changed.summary, '2025.12.31, 2026.01.01, 01.10 기본훈련 3차 무단불참.')
  assert.equal(changed.evidence, '담당자 입력 자료')
  assert.ok(changed.reason.includes(changed.period))
  assert.ok(changed.reason.includes(changed.law))
  assert.ok(!changed.reason.includes(initial.law))
  const empty = applySources(changed, sources, [])
  assert.equal(empty.summary, '')
  assert.equal(empty.period, '')
  assert.equal(empty.law, '')
})

test('reason uses the table values and leaves missing values empty', () => {
  const initial = applySources(createBlankDraft(), sources, [record('기본훈련', ['2026-10-05'], 3)])
  const filled = updateDraftFields(initial, {
    delivered_at: '2026.09.01 14:00', deliverer: '가상전달자', recipient: '가상수령자', location: '가상훈련장',
  })
  assert.equal(filled.reason,
    '피고발인 가상대상자(군번: test-001)은 가상동대 소속으로, '
    + '2026.09.01 14:00 전달자 가상전달자가 수령자 가상수령자에게 전달한 소집통지서에 따른 '
    + '2026.10.05 가상훈련장에서 실시한 훈련에 무단불참하였습니다.\n'
    + '이에 예비군법 제15조제9항제1호 위반(예비군 훈련 불참)으로 고발합니다.')
  const cleared = updateDraftFields(filled, { delivered_at: '', deliverer: '', recipient: '', location: '' })
  assert.ok(cleared.reason.includes('전달자 가 수령자 에게'))
  assert.ok(cleared.reason.includes('2026.10.05 에서'))
  for (const value of ['2026.09.01', '가상전달자', '가상수령자', '가상훈련장', '미입력', '확인 필요', '보완하십시오']) {
    assert.ok(!cleared.reason.includes(value))
  }
  assert.equal(complaintReason(createBlankDraft()),
    '피고발인 (군번: )은  소속으로,  전달자 가 수령자 에게 전달한 소집통지서에 따른 '
    + ' 에서 실시한 훈련에 무단불참하였습니다.\n이에  위반()으로 고발합니다.')
})

test('manual and intentionally cleared reasons survive table and training changes', () => {
  const initial = applySources(createBlankDraft(), sources, [record('기본훈련')])
  for (const reason of ['담당자가 직접 작성한 고발이유', '']) {
    const manual = updateDraftFields(initial, { reason })
    const edited = updateDraftFields(manual, { location: '변경한 훈련장' })
    const changed = applySources(edited, sources, [record('동원훈련Ⅰ형', ['2026-11-01'])])
    assert.equal(changed.reason, reason)
    assert.equal(changed.location, '변경한 훈련장')
  }
})

test('manual drafts keep typed fields when unit defaults arrive and allow unregistered identities', () => {
  const typed = { ...createBlankDraft(), name: '직접 입력', military_number: 'unregistered', address: '직접 주소', reason: '직접 사유' }
  const result = applyManualDefaults(typed, { ...sources.document_defaults, name: '덮어쓰면 안 됨', repeat: 'first' })
  assert.equal(result.name, typed.name)
  assert.equal(result.military_number, typed.military_number)
  assert.equal(result.address, typed.address)
  assert.equal(result.reason, typed.reason)
  assert.equal(result.commander, sources.document_defaults.commander)
  assert.equal(isLinkedField('military_number', true), false)
  assert.equal(isLinkedField('military_number'), true)
  for (const key of ['name', 'rank', 'address', 'reserve_unit', 'period', 'summary']) assert.equal(isLinkedField(key), false)
})

test('linked selection changes refresh untouched fields and preserve deliberate edits', () => {
  const initial = applySources(createBlankDraft(), sources, [record('기본훈련')])
  const edited = updateDraftFields(initial, { name: '수정 성명', address: '수정 주소', period: '직접 기간', reason: '' })
  const next = applySources(createBlankDraft(), sources, [record('동원훈련Ⅰ형')])
  const result = mergeAutomaticFields(edited, initial, next)
  for (const key of ['name', 'address', 'period', 'reason']) assert.equal(result[key], edited[key])
  assert.equal(result.law, next.law)
  assert.equal(result.summary, next.summary)
})

test('intentionally blank manual reason stays blank even without a military number', () => {
  const initial = { ...createBlankDraft(), name: '수동 성명' }
  const edited = updateDraftFields(initial, { address: '새 주소' })
  assert.equal(edited.reason, '')
})
