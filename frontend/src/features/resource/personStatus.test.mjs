import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ts from 'typescript'

const require = createRequire(import.meta.url)
function load(name) {
  const source = readFileSync(new URL(`./${name}`, import.meta.url), 'utf8')
    .replace("import.meta.env.VITE_API_BASE_URL", 'undefined')
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  })
  const module = { exports: {} }
  new Function('require', 'module', 'exports', outputText)(id =>
    id === './personStatus' ? load('personStatus.ts')
      : id === './OperationalStatusBadges' ? load('OperationalStatusBadges.tsx') : require(id),
  module, module.exports)
  return module.exports
}

test('readonly profile displays actual operational status rather than active registration', () => {
  const Profile = load('PersonProfileFields.tsx').default
  for (const statuses of [['학생예비군'], ['동원미지정', '편성 가능'], ['보류', '동원미지정'], ['편성 완료']]) {
    const html = renderToStaticMarkup(React.createElement(Profile, {
      person: { military_number: 'TEST', name: 'test', branch: '육군', rank: '병장', status: 'active',
        unit: null, mobilization_status: statuses.includes('학생예비군') ? '학생예비군'
          : statuses.includes('편성 완료') ? '동원지정' : '동원미지정', position: '소총수', specialty: null,
        service_year: 1, operational_statuses: statuses },
      squadName: statuses.includes('편성 완료') ? 'test분대' : '미편성', onSaved: () => {},
    }))
    const statusField = html.match(/<dt>상태<\/dt><dd>(.*?)<\/dd>/)[1]
    for (const label of load('personStatus.ts').operationalStatusLabels(statuses)) assert.ok(statusField.includes(label))
    assert.doesNotMatch(statusField, /복무 중|활성|편성 가능/)
  }
})

test('designation information and conflicts coexist with formation eligibility', () => {
  const Badges = load('OperationalStatusBadges.tsx').default
  for (const formation of ['편성 가능', '편성 완료']) {
    const html = renderToStaticMarkup(React.createElement(Badges, {
      statuses: ['동원미지정', '동원 상태 확인 필요', formation],
    }))
    assert.match(html, /rm-status info/)
    assert.match(html, /편성 자격을 제한하지 않습니다/)
    assert.match(html, /이 경고만으로 편성을 차단하지 않습니다/)
    assert.match(html, formation === '편성 가능' ? /편성 대상/ : /편성 완료/)
  }
})

test('automatic assignment feedback separates candidates from empty places', () => {
  const helpers = load('personStatus.ts')
  const result = { total_assigned: 2, total_shortfall: 9, eligible_candidates: 3, remaining_eligible: 1, excluded_candidates: 4 }
  const message = helpers.automaticAssignmentSummary(result)
  assert.match(message, /2명 새로 편성 · 남은 빈자리 9명 · 미편성 편성 대상 1명 · 편성 제외 4명/)
  assert.match(message, /군별·인원 구분·직책에 맞는 빈자리/)
  assert.throws(() => helpers.automaticAssignmentSummary({ ...result, remaining_eligible: 2 }), /집계 응답/)
  assert.throws(() => helpers.automaticAssignmentSummary({ total_assigned: 0, total_shortfall: 435 }), /백엔드 재시작/)
})

test('missing derived status is an explicit warning, never a claim of eligibility', () => {
  const Badges = load('OperationalStatusBadges.tsx').default
  for (const statuses of [[], undefined]) {
    const html = renderToStaticMarkup(React.createElement(Badges, { statuses }))
    assert.match(html, /rm-status warning/)
    assert.match(html, /상태 확인 필요/)
    assert.doesNotMatch(html, /복무 중|편성 가능/)
  }
})

test('human labels change without changing status keys and review remains a warning', () => {
  const helpers = load('personStatus.ts')
  const keys = ['편성 가능', '고발대상자']
  assert.deepEqual(helpers.operationalStatusKeys(keys), keys)
  assert.deepEqual(helpers.operationalStatusLabels(keys), ['편성 대상', '고발 검토 대상'])
  const Badges = load('OperationalStatusBadges.tsx').default
  const html = renderToStaticMarkup(React.createElement(Badges, { statuses: keys }))
  assert.match(html, /편성 대상/)
  assert.match(html, /고발 검토 대상/)
  assert.doesNotMatch(html, /편성 가능|고발대상자/)
  const prompts = []
  assert.equal(helpers.confirmProsecutionReview(true, 'test', message => { prompts.push(message); return false }), false)
  assert.match(prompts[0], /편성 자격·우선순위에는 영향을 주지 않습니다/)
  assert.equal(helpers.confirmProsecutionReview(false, 'test', () => { throw new Error('Unexpected confirmation') }), true)
})

test('manual assignment reads the current review flag and rejects missing warning responses', async t => {
  const helpers = load('personStatus.ts')
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    requests.push([url, init])
    return { ok: true, json: async () => ({ flagged: true }) }
  })
  assert.equal(await helpers.assignmentReviewWarning('/api', ['TEST']), true)
  assert.equal(requests[0][0], '/api/squads/assignments/review-warning')
  assert.deepEqual(JSON.parse(requests[0][1].body), ['TEST'])
  assert.equal(await helpers.transferReviewWarning('/api', 1), true)
  t.mock.method(globalThis, 'fetch', async () => ({ ok: true, json: async () => ({}) }))
  await assert.rejects(helpers.assignmentReviewWarning('/api', ['TEST']), /경고 응답/)
  t.mock.method(globalThis, 'fetch', async () => ({ ok: true, json: async () => null }))
  await assert.rejects(helpers.assignmentReviewWarning('/api', ['TEST']), /경고 응답/)
  t.mock.method(globalThis, 'fetch', async () => ({ ok: false, status: 503 }))
  await assert.rejects(helpers.assignmentReviewWarning('/api', ['TEST']), /HTTP 503/)
})
