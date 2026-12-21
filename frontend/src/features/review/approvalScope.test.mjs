import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('./approvalScope.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext } })
const { applyApprovalContext, editApprovalScope } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)
const suggestion = { start_date: '2026-03-02', end_date: '2026-08-31', status: 'suggested' }
const automatic = (scope, initialSuggestion = suggestion) => ({ ...scope, initialSuggestion })

test('current public service explicitly represents an open end and preserves manual changes', () => {
  const current = { ...suggestion, start_date: '2021-03-01', end_date: null, end_condition: 'employment_ends', ongoing: true }
  const draft = applyApprovalContext(null, { period_suggestion: current })
  assert.equal(draft.end_date, null)
  assert.equal(draft.start_date, '2021-03-01')
  const closed = editApprovalScope(draft, { end_date: '2026-12-01' })
  assert.equal(applyApprovalContext(closed, { period_suggestion: current }).end_date, '2026-12-01')
  const unknown = applyApprovalContext(null, { period_suggestion: { ...current, ongoing: false } })
  assert.equal(unknown.end_date, '')
  const stored = applyApprovalContext(null, { application: { start_date: '2021-03-01', end_date: null }, period_suggestion: { ...current, ongoing: false } })
  assert.equal(stored.end_date, null)
})

test('new applications fill document suggestions without choosing a training', () => {
  assert.deepEqual(applyApprovalContext(null, { period_suggestion: suggestion }), automatic({
    start_date: '2026-03-02', end_date: '2026-08-31', education_record_id: null,
  }))
})

test('stored application dates take precedence, including a missing endpoint', () => {
  const application = { start_date: '2026-03-10', end_date: '2026-06-30', education_record_id: 8 }
  assert.deepEqual(applyApprovalContext(null, { application, period_suggestion: suggestion }), automatic(application))
  assert.deepEqual(applyApprovalContext(null, { application: { ...application, end_date: null }, period_suggestion: suggestion }), automatic({
    ...application, end_date: '',
  }))
  assert.deepEqual(applyApprovalContext(null, { application: { ...application, start_date: null }, period_suggestion: suggestion }), automatic({
    ...application, start_date: '',
  }))
})

test('an application without stored dates can use suggestions while keeping its selected training', () => {
  const scope = applyApprovalContext(null, { application: { start_date: null, end_date: null, education_record_id: 8 }, period_suggestion: suggestion })
  assert.deepEqual(scope, automatic({ start_date: suggestion.start_date, end_date: suggestion.end_date, education_record_id: 8 }))
})

test('partial and absent suggestions leave unknown dates empty without defaulting to training dates', () => {
  const partial = { ...suggestion, end_date: null, status: 'partial' }
  assert.deepEqual(applyApprovalContext(null, { period_suggestion: partial }), automatic({
    start_date: suggestion.start_date, end_date: '', education_record_id: null,
  }, partial))
  for (const profile of [{}, { period_suggestion: { ...suggestion, start_date: null, end_date: null, status: 'needs_review' } }]) {
    assert.deepEqual(applyApprovalContext(null, profile), automatic({ start_date: '', end_date: '', education_record_id: null }, profile.period_suggestion ?? null))
  }
})

test('refetches preserve the entire initial draft as well as manual dates and deliberate blanks', () => {
  const initial = applyApprovalContext(null, { period_suggestion: suggestion })
  const refetched = { application: { start_date: '2026-01-01', end_date: '2026-12-31', education_record_id: 99 }, period_suggestion: suggestion }
  assert.strictEqual(applyApprovalContext(initial, refetched), initial)
  const edited = editApprovalScope(initial, { start_date: '2026-03-15', end_date: '', education_record_id: 7 })
  assert.deepEqual(applyApprovalContext(edited, refetched), edited)
  const cleared = editApprovalScope(edited, { start_date: '', end_date: '', education_record_id: null })
  assert.deepEqual(applyApprovalContext(cleared, refetched), cleared)
})

test('reanalysis retains initial dates and initial missing dates when suggestions change', () => {
  const initial = applyApprovalContext(null, { period_suggestion: suggestion })
  const next = applyApprovalContext(initial, { period_suggestion: { ...suggestion, start_date: '2026-03-05', end_date: null } })
  assert.strictEqual(next, initial)
  const empty = applyApprovalContext(null, {})
  assert.strictEqual(applyApprovalContext(empty, { period_suggestion: suggestion }), empty)
  const editedStart = editApprovalScope(initial, { start_date: '2026-03-15' })
  assert.deepEqual(applyApprovalContext(editedStart, { period_suggestion: { ...suggestion, end_date: '2026-06-30' } }), editedStart)
})

test('training selection stays independent from document dates and survives context refresh', () => {
  const initial = applyApprovalContext(null, { period_suggestion: suggestion })
  const selected = editApprovalScope(initial, { education_record_id: 7 })
  assert.equal(selected.start_date, suggestion.start_date)
  assert.equal(selected.end_date, suggestion.end_date)
  const refreshed = applyApprovalContext(selected, { period_suggestion: { ...suggestion, end_date: '2026-06-30' } })
  assert.equal(refreshed.education_record_id, 7)
  assert.equal(refreshed.end_date, '2026-08-31')
  const copied = editApprovalScope(refreshed, { start_date: '2026-05-04', end_date: '2026-05-06' })
  assert.deepEqual(applyApprovalContext(copied, { period_suggestion: suggestion }), copied)
})

test('the initial suggestion and date evidence are snapshots independent of later response changes', () => {
  const evidence = { value: suggestion.start_date, basis: '진단일 기준', fields: ['diagnosed_on'], evidence: [{ page: 1, bbox: [10, 20, 30, 40] }] }
  const original = { ...suggestion, date_evidence: { start_date: evidence } }
  const initial = applyApprovalContext(null, { period_suggestion: original })
  original.date_evidence.start_date.evidence[0].bbox[0] = 999
  original.date_evidence.start_date.basis = '재분석한 근거'
  assert.equal(initial.initialSuggestion.date_evidence.start_date.basis, '진단일 기준')
  assert.equal(initial.initialSuggestion.date_evidence.start_date.evidence[0].bbox[0], 10)
})
