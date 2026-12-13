import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('./formationReview.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
})
const module = { exports: {} }
new Function('module', 'exports', outputText)(module, module.exports)
const { parseFormationError, reviewWarningNames } = module.exports

test('409 review warning asks for confirmation with the flagged people', () => {
  const result = parseFormationError(409, {
    detail: { code: 'review_warning_unacknowledged', message: '고발 검토 대상', people: ['24-1', '24-2'] },
  }, 'fallback')
  assert.deepEqual(result.review, { message: '고발 검토 대상', people: ['24-1', '24-2'] })
  assert.deepEqual(reviewWarningNames(result.review.people, new Map([['24-1', '홍길동']])), ['홍길동 (24-1)', '24-2'])
})

test('other errors show the backend detail text', () => {
  assert.deepEqual(parseFormationError(409, { detail: '분대 구분 불일치: 1분대' }, 'fallback'),
    { review: null, message: '분대 구분 불일치: 1분대' })
  assert.deepEqual(parseFormationError(400, { detail: { code: 'x', message: '정원 초과' } }, 'fallback'),
    { review: null, message: '정원 초과' })
  assert.deepEqual(parseFormationError(500, null, 'fallback'), { review: null, message: 'fallback' })
})
