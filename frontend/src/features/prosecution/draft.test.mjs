import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('./draft.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const { applyManualDefaults, applySources, createBlankDraft, draftSizeError, formatTraining, isLinkedField, mergeAutomaticFields, trainingLaw, trainingPeriod, updateDraftFields } = await import(
  `data:text/javascript;base64,${Buffer.from(compiled).toString('base64')}`,
)
const record = (training_type = '기본훈련', dates = ['2026-09-15'], training_round = 3, extra = {}) => ({
  id: training_round, training_type, dates, training_round, service_year: 5,
  attendance_status: '무단불참', confirmed_by: 'test', scheduled_hours: 8, ...extra,
})
const sources = {
  person: { name: '가상대상자', military_number: 'test-001', rank: '병장', reserve_unit: '○○동대' },
  document_defaults: { number: '2026-01호', police: '광주북부경찰서', commander: '김민준',
    complainant_address: '전남광주 북구 설죽로 447', office_phone: '062-1231-2312', mobile_phone: '010-1231-2312' },
  is_target: true, reasons: [], repeat: 'first', records: [],
}
const receipt = { delivered_at: '2026-08-28T05:30:00+00:00', recipient: '가상대상자(본인)', location: '○○예비군훈련장', postponement_approved: false }
const basicLaw = '예비군법 제6조 제1항, 제15조 제9항 제1호'
const typeOneLaw = '병역법 제50조 제3항, 제90조 제1항 제1호'

test('reason text respects the manual field length limit before preview or save', () => {
  const form = { ...createBlankDraft(), reason: '가'.repeat(6000) }
  assert.equal(draftSizeError(form, []), '')
  assert.ok(draftSizeError({ ...form, reason: form.reason + '나' }, []))
})

test('laws use the requested spacing and preserve Type I jurisdiction', () => {
  for (const type of ['동원훈련Ⅰ형', '동원훈련 I 형', '동원훈련1형']) {
    const form = applySources(createBlankDraft(), sources, [record(type)])
    assert.equal(form.law, typeOneLaw)
    assert.equal(form.offense, '병역법 위반')
    assert.match(form.reason, /훈령 제18조 제4항 제1호/)
    assert.ok(!form.reason.includes('제26조'))
  }
  for (const type of ['동원훈련Ⅱ형', '동원훈련II형', '동미참훈련', '기본훈련', '작계훈련']) {
    const form = applySources(createBlankDraft(), sources, [record(type)])
    assert.equal(form.law, basicLaw)
    assert.equal(form.offense, '예비군법 위반')
    assert.match(form.reason, /훈령 제18조 제4항 제2호/)
  }
  assert.equal(trainingLaw([record('기본훈련'), record('작계훈련'), record('동원훈련Ⅰ형')]), `${basicLaw}, ${typeOneLaw}`)
  assert.equal(trainingLaw([record('미등록 훈련')]), '')
  assert.ok(!applySources(createBlankDraft(), sources, [record('미등록 훈련')]).reason.includes('훈령 제18조'))
})

test('single-day receipt is included automatically with supplied wording and spacing', () => {
  const records = [record('기본훈련', ['2026-09-15'], 3, receipt)]
  const form = applySources(createBlankDraft(), sources, records)
  assert.ok(form.reason.startsWith('피고발인은 소집통지서를 수령하고도 기본훈련 3차(2026. 9. 15.)에 불참하였음.'))
  assert.equal(form.summary, '피고발인은 ○○동대 소속 예비군대원으로, 2026. 9. 15. 실시하는 기본훈련 3차(8시간)의 소집통지서를 수령하였으나 해당 훈련에 불참하였음.')
  assert.equal(form.period, '2026. 9. 15. (8시간)')
  assert.equal(form.delivered_at, '2026. 8. 28. 14:30')
  assert.equal(form.recipient, '가상대상자(본인)')
  assert.equal(form.location, '○○예비군훈련장')
  assert.equal(form.repeat, 'first')
  assert.equal(isLinkedField('police'), true)
})

test('missing receipt, approval and hour facts stay blank instead of being inferred', () => {
  const form = applySources(createBlankDraft(), sources, [record('기본훈련', ['2026-09-15'], 3, { scheduled_hours: null })])
  assert.equal(form.period, '2026. 9. 15.')
  assert.ok(!form.summary.includes('수령하였으나'))
  assert.ok(!form.summary.includes('시간'))
  for (const text of ['소집통지서', '불참 사유', '보류·연기 승인']) assert.ok(!form.reason.includes(text))
  for (const key of ['location', 'delivered_at', 'deliverer', 'recipient']) assert.equal(form[key], '')
  for (const text of ['승인 내역은 없음', '미입력', '확인 필요']) assert.ok(!form.reason.includes(text))
})

test('ranges include hours without zero-padding and handle crossing years', () => {
  for (const type of ['동원훈련Ⅰ형', '동원훈련 I 형', '동원훈련1형', '동원훈련Ⅱ형', '동원훈련 II 형', '동원훈련2형']) {
    const selected = record(type, ['2026-09-17', '2026-09-14', '2026-09-16', '2026-09-14'], 1, { scheduled_hours: 32 })
    assert.equal(trainingPeriod(selected), '2026. 9. 14. ~ 9. 17. (32시간)')
    assert.equal(formatTraining(selected), `2026. 9. 14. ~ 9. 17. (32시간) / ${type} 1차 / 5년차`)
  }
  assert.equal(trainingPeriod(record('동원훈련Ⅱ형', ['2025-12-31', '2026-01-02'], 1, { scheduled_hours: 16 })), '2025. 12. 31. ~ 2026. 1. 2. (16시간)')
  assert.equal(trainingPeriod(record('기본훈련', ['2025-12-31', '2026-01-01', '2026-01-10'])), '2025. 12. 31., 2026. 1. 1., 1. 10. (8시간)')
  assert.equal(trainingPeriod(record('동원훈련Ⅰ형', [], 1, { scheduled_hours: null })), '')
})

test('compact reason retains every absence date while the table carries repeated details', () => {
  const records = [
    record('기본훈련', ['2026-03-10'], 1, { ...receipt, delivered_at: '2026-02-17T05:30:00Z', absence_reason: '개인 사정' }),
    record('기본훈련', ['2026-06-16'], 2, { ...receipt, delivered_at: '2026-05-26T05:30:00Z' }),
    record('기본훈련', ['2026-09-15'], 3, receipt),
  ]
  const form = applySources(createBlankDraft(), sources, records)
  assert.equal(form.period, '2026. 9. 15. (8시간)')
  assert.ok(!form.summary.includes('1차'))
  assert.ok(!form.summary.includes('2차'))
  assert.equal(form.reason, '피고발인은 소집통지서를 수령하고도 기본훈련 1차(2026. 3. 10.), 2차(2026. 6. 16.), 3차(2026. 9. 15.)에 불참하였음. 보류·연기 승인 내역은 없으며, 불참 사유는 개인 사정임. 위 적용법조 및 예비군 교육훈련 훈령 제18조 제4항 제2호에 따라 고발함.')
  assert.equal(form.law, basicLaw)
  assert.equal(form.location, receipt.location)
  assert.equal(form.delivered_at, '2026. 8. 28. 14:30')
  assert.equal(form.recipient, receipt.recipient)
  const typeOne = applySources(createBlankDraft(), sources, [record('동원훈련Ⅰ형', ['2026-09-15'], 1, receipt)])
  assert.ok(!typeOne.reason.includes('2차'))
  assert.ok(!typeOne.reason.includes('3차'))
})

test('mixed kinds never borrow another training receipt or location', () => {
  const records = [record('기본훈련', ['2026-09-15'], 3, { id: 1 }), record('작계훈련', ['2026-10-20'], 3, { ...receipt, id: 2, scheduled_hours: 6 })]
  const form = applySources(createBlankDraft(), sources, records)
  const summaries = form.summary.split('\n')
  assert.ok(!summaries[0].includes('수령하였으나'))
  assert.ok(summaries[1].includes('수령하였으나'))
  assert.ok(form.reason.includes('기본훈련 3차(2026. 9. 15.); 작계훈련 3차(2026. 10. 20.)'))
  assert.ok(!form.reason.includes('소집통지서'))
  assert.ok(!form.reason.includes('○○예비군훈련장'))
})

test('receipt wording follows edited facts and training without an extra confirmation', () => {
  const records = [record('기본훈련', ['2026-09-15'], 3, receipt)]
  const automatic = applySources(createBlankDraft(), sources, records)
  for (const [key, value] of Object.entries({ recipient: '다른 수령자', deliverer: '다른 전달자',
    period: '2026. 10. 20. (8시간)', location: '다른 훈련장', name: '다른 대상자' })) {
    const edited = updateDraftFields(automatic, { [key]: value }, records)
    assert.ok(edited.reason.includes('수령하고도'))
    assert.ok(edited.summary.includes('수령하였으나'))
  }
  const replacement = [record('기본훈련', ['2026-10-20'], 3, { ...receipt, id: 12 })]
  const updated = mergeAutomaticFields(automatic, automatic, applySources(createBlankDraft(), sources, replacement), replacement, records)
  assert.ok(updated.summary.includes('2026. 10. 20.'))
  assert.ok(updated.summary.includes('수령하였으나'))
  const cleared = updateDraftFields(updated, { recipient: '' }, replacement)
  assert.ok(!cleared.reason.includes('소집통지서'))
  assert.ok(!cleared.summary.includes('수령하였으나'))
})

test('manual first or repeat choices and notes survive defaults and source refresh', () => {
  for (const repeat of ['first', 'repeat']) {
    const initial = applySources(createBlankDraft(), sources, [])
    const selected = updateDraftFields(initial, { repeat, repeat_note: '담당자 확인 내용' })
    assert.equal(selected.repeat_source, 'manual')
    const refreshed = mergeAutomaticFields(selected, initial, { ...initial, repeat: 'repeat' })
    const manual = applyManualDefaults(refreshed, { repeat: 'first' })
    assert.equal(manual.repeat, repeat)
    assert.equal(manual.repeat_source, 'manual')
    assert.equal(manual.repeat_note, '담당자 확인 내용')
  }
})

test('field edits refresh untouched prose and preserve custom or deliberately blank text', () => {
  const records = [record('기본훈련', ['2026-09-15'], 3, receipt)]
  const initial = applySources(createBlankDraft(), sources, records)
  const edited = updateDraftFields(initial, { reserve_unit: '수정동대', period: '2026. 9. 16. (4시간)', recipient: '수정수령자', location: '수정훈련장' }, records)
  assert.ok(edited.summary.includes('수정동대'))
  assert.ok(edited.summary.includes('2026. 9. 16.'))
  assert.equal(edited.recipient, '수정수령자')
  assert.equal(edited.location, '수정훈련장')
  assert.ok(edited.summary.includes('기본훈련 3차(4시간)'))
  assert.ok(edited.reason.includes('기본훈련 3차(2026. 9. 16.)'))
  assert.ok(!edited.summary.includes('8시간'))
  for (const text of ['', '담당자 직접 작성']) {
    const custom = updateDraftFields(initial, { reason: text, summary: text }, records)
    const changed = updateDraftFields(custom, { location: '다른 장소' }, records)
    assert.equal(changed.reason, text)
    assert.equal(changed.summary, text)
    const nextRecords = [record('동원훈련Ⅰ형', ['2026-10-01'], 1, receipt)]
    const next = applySources(createBlankDraft(), sources, nextRecords)
    const merged = mergeAutomaticFields(changed, initial, next, nextRecords, records)
    assert.equal(merged.reason, text)
    assert.equal(merged.summary, text)
    assert.equal(merged.location, '다른 장소')
    assert.equal(applySources(changed, sources, nextRecords).reason, text)
  }
})

test('selection changes regenerate automatic prose using preserved field edits', () => {
  const previousRecords = [record('기본훈련', ['2026-09-15'], 3, receipt)]
  const initial = applySources(createBlankDraft(), sources, previousRecords)
  const edited = updateDraftFields(initial, { name: '수정 성명', reserve_unit: '수정동대' }, previousRecords)
  const records = [record('작계훈련', ['2026-10-20'], 3, { ...receipt, scheduled_hours: 6 })]
  const next = applySources(createBlankDraft(), sources, records)
  const result = mergeAutomaticFields(edited, initial, next, records, previousRecords)
  assert.equal(result.name, '수정 성명')
  assert.ok(result.summary.includes('수정동대'))
  assert.ok(result.reason.startsWith('피고발인은 소집통지서를 수령하고도'))
  assert.ok(result.reason.includes('작계훈련 3차(2026. 10. 20.)'))
  assert.ok(!result.reason.includes('기본훈련'))
})

test('registered address and common defaults preserve manual entries', () => {
  const withAddress = { ...sources, person: { ...sources.person, address: '서울시 시험주소' } }
  assert.equal(applySources(createBlankDraft(), withAddress, []).address, '서울시 시험주소')
  const withoutAddress = { ...sources, person: { ...sources.person, address: '' } }
  assert.equal(applySources({ ...createBlankDraft(), address: '담당자 입력 주소' }, withoutAddress, []).address, '담당자 입력 주소')
  const typed = { ...createBlankDraft(), name: '직접 입력', military_number: 'unregistered', reason: '직접 사유' }
  const result = applyManualDefaults(typed, { ...sources.document_defaults, name: '덮어쓰면 안 됨', repeat: 'first' })
  assert.equal(result.name, typed.name)
  assert.equal(result.military_number, typed.military_number)
  assert.equal(result.reason, typed.reason)
  assert.equal(isLinkedField('military_number', true), false)
  assert.equal(isLinkedField('military_number'), true)
})
