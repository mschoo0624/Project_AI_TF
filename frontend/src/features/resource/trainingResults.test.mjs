import assert from 'node:assert/strict'
import test from 'node:test'
import { loadTypescript } from '../../../tests/support/load-typescript.mjs'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

const loadComponent = (path, extraExports = '', dependencies = {}) => loadTypescript(new URL(path, import.meta.url), {
  extraExports, dependencies, stubRelativeImports: true,
})
const { TrainingResultsPanel, buildYearRounds } = loadComponent('./ResourceRosterPage.tsx', '\nexport { TrainingResultsPanel, buildYearRounds }')
const record = (changes = {}) => ({ id: 1, education_year: 1, training_type: '동원훈련Ⅱ형',
  training_round: 3, attendance_status: '무단불참', training_hours: 0, prosecution_trigger: false, ...changes })
const render = records => renderToStaticMarkup(createElement(TrainingResultsPanel, {
  currentYear: 2, records, progress: [],
}))

test('a third training round alone does not create a prosecution label', () => {
  const html = render([record()])
  assert.match(html, /무단불참/)
  assert.doesNotMatch(html, /고발 대상/)
})

test('a prior-year Type I first-round prosecution trigger remains visible', () => {
  const html = render([record({ education_year: 1, training_type: '동원훈련Ⅰ형', training_round: 1, prosecution_trigger: true })])
  assert.match(html, /무단불참 · 고발 대상/)
})

test('Type I uses the backend decision rather than inferring it from an absence', () => {
  assert.doesNotMatch(render([record({ training_type: '동원훈련Ⅰ형', training_round: 1 })]), /고발 대상/)
  assert.match(render([record({ education_year: 2, training_type: '동원훈련Ⅰ형', training_round: 1, prosecution_trigger: true })]), /무단불참 · 고발 대상/)
})

test('later completion does not hide an existing prosecution cause', () => {
  for (const training_type of ['동원훈련Ⅰ형', '동원훈련Ⅱ형']) {
    const html = render([record({ training_type, training_round: training_type === '동원훈련Ⅰ형' ? 1 : 3, prosecution_trigger: true }),
      record({ id: 2, training_type, attendance_status: 'completed', training_hours: 32 })])
    assert.match(html, /이수 · 무단불참 고발 사유 있음/)
  }
})

test('postponement keeps each current round without creating a higher-round waiting label', () => {
  for (const training_round of [1, 2, 3]) {
    const records = [record({ training_round, attendance_status: 'postponed' })]
    const rounds = buildYearRounds(records, 1)
    assert.equal(rounds[training_round - 1].label, `연기 (${training_round}차 유지)`)
    assert.equal(rounds[training_round - 1].kind, 'postponed')
    assert.doesNotMatch(render(records), /차로 이월|이월분 대기/)
    if (training_round < 3) assert.equal(rounds[training_round].label, '미처리')
  }
})

test('approved postponement overrides a recorded absence in results without changing the source record', () => {
  for (const training_type of ['동원훈련Ⅰ형', '동원훈련Ⅱ형', '기본훈련']) {
    const original = record({ training_type, training_round: 1, effective_attendance_status: 'postponed' })
    const html = render([original])
    assert.match(html, /연기/)
    assert.doesNotMatch(html, /무단불참|이월분 대기/)
    assert.equal(original.attendance_status, '무단불참')
    if (training_type !== '동원훈련Ⅰ형') assert.match(html, /연기 \(1차 유지\)/)
  }
})

test('an absence advances the waiting display, while postponing that round does not advance it again', () => {
  for (const training_round of [1, 2]) {
    const records = [record({ training_round })]
    assert.equal(buildYearRounds(records, 1)[training_round].label, `${training_round}차 이월분 대기`)
    records.push(record({ id: 2, training_round: training_round + 1, attendance_status: '연기' }))
    const rounds = buildYearRounds(records, 1)
    assert.equal(rounds[training_round].label, `연기 (${training_round + 1}차 유지)`)
    if (training_round === 1) assert.equal(rounds[2].label, '미처리')
  }
})

test('a repeated same-round schedule or completion replaces the postponed display in that round only', () => {
  for (const training_round of [1, 2, 3]) {
    for (const attendance_status of ['scheduled', 'completed']) {
      const records = [record({ training_round, attendance_status: 'postponed' }),
        record({ id: 2, training_round, attendance_status, training_hours: attendance_status === 'completed' ? 8 : 0 })]
      const rounds = buildYearRounds(records, 1)
      assert.equal(rounds[training_round - 1].label, attendance_status === 'completed' ? '이수' : '훈련 예정')
      assert.equal(rounds[training_round - 1].trainingHours, attendance_status === 'completed' ? 8 : 0)
      assert.doesNotMatch(render(records), /연기|이월분 대기/)
      if (training_round < 3) assert.equal(rounds[training_round].label, '미처리')
    }
  }
})
