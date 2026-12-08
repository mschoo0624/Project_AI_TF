import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import ts from 'typescript'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

const require = createRequire(import.meta.url)
const source = readFileSync(new URL('./TrainingHoursBar.tsx', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
})
const module = { exports: {} }
// Exercise the real component without adding a DOM/test runner or loading its stylesheet.
new Function('require', 'module', 'exports', outputText)(
  id => id.endsWith('.css') ? {} : require(id), module, module.exports,
)
const TrainingHoursBar = module.exports.default
const base = {
  required_hours: 20, counted_hours: 20, credited_hours: 0, recognized_hours: 20,
  carryover_hours: 112, unmet_required_hours: 0, remaining_hours: 112,
  training_status: '훈련 미이수', is_incomplete: true,
}
const render = (summary, size = 'compact') => renderToStaticMarkup(createElement(TrainingHoursBar, {
  summary, size, onActivate: () => {}, statusLabel: summary.training_status,
}))

test('compact roster shows current completion, not historical debt, in text and accessible labels', () => {
  const html = render(base)
  assert.match(html, /올해 20\/20시간 · 잔여 0시간/)
  assert.match(html, /훈련 이수/)
  assert.match(html, /width:100%/)
  assert.doesNotMatch(html, /누적|이월|112|훈련 미이수|segment--carryover/)
})

test('compact zero obligation and review do not leak cumulative hours', () => {
  const html = render({ ...base, required_hours: 0, counted_hours: 0, recognized_hours: 0 })
  assert.match(html, /올해 훈련 의무 없음/)
  assert.match(html, /훈련 대상 아님/)
  assert.doesNotMatch(html, /누적|이월|112|segment--carryover/)
  const review = render({ ...base, training_status: 'NEEDS_REVIEW', needs_review_reason: '자료 확인 필요' })
  assert.match(review, /자료 확인 필요/)
  assert.doesNotMatch(review, /누적|이월|112|width:100%/)
})

test('current partial and hold credits use the current-year denominator and unmet hours', () => {
  const html = render({ ...base, counted_hours: 4, credited_hours: 8, recognized_hours: 12,
    unmet_required_hours: 8, remaining_hours: 120 })
  assert.match(html, /올해 12\/20시간 · 잔여 8시간/)
  assert.match(html, /width:60%/)
  assert.match(html, /보류 인정 8/)
  assert.match(html, /훈련 미이수/)
  assert.doesNotMatch(html, /누적|이월|120시간/)
  assert.match(render({ ...base, counted_hours: 24, recognized_hours: 24, over_limit: true }), /width:100%/)
})

test('full profile still exposes historical carryover', () => {
  const html = render(base, 'full')
  assert.match(html, /이월 112시간/)
  assert.match(html, /잔여112시간/)
})

test('scheduled training stays scheduled even while its hours remain outstanding', () => {
  const html = render({ ...base, counted_hours: 0, recognized_hours: 0,
    unmet_required_hours: 20, training_status: '훈련 예정' })
  assert.match(html, /올해 0\/20시간 · 잔여 20시간/)
  assert.match(html, /훈련 예정/)
  assert.doesNotMatch(html, /훈련 미이수/)
})
