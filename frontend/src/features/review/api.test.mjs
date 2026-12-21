import { test, beforeEach, afterEach } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

// Compile the data adapters and shared transport helpers; HTTP responses below are explicit fixtures.
function compile(name, imports = {}) {
  const source = readFileSync(new URL(`./${name}.ts`, import.meta.url), 'utf8').replaceAll('import.meta.env', '({})')
  let js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText
  for (const [name, url] of Object.entries(imports)) js = js.replaceAll(`'${name}'`, `'${url}'`).replaceAll(`"${name}"`, `'${url}'`)
  return `data:text/javascript;base64,${Buffer.from(js).toString('base64')}`
}
const classifierUrl = compile('classifierApi', { '../../shared/http': compile('../../shared/http'), '../auth/auth': compile('../auth/auth') })
const api = await import(compile('api', { './classifierApi': classifierUrl }))
const classifier = await import(classifierUrl)
const originalFetch = globalThis.fetch
const hadWindow = Object.hasOwn(globalThis, 'window')
const originalWindow = globalThis.window
const originalDateNow = Date.now
afterEach(() => {
  globalThis.fetch = originalFetch
  Date.now = originalDateNow
  if (hadWindow) globalThis.window = originalWindow
  else delete globalThis.window
})
let calls, events, rows
const person = { military_number: '22-1', name: 'DB 대상자', service_year: 3, branch: '육군', position: '행정병', operational_statuses: ['보류', '편성 가능'] }
const submission = (id, status = 'pending') => ({ id, filename: 'fixture.pdf', military_number: '22-1', applicant_name: '문서 대상자',
  application_type: 'policy.school_student', reason_category: '각급학교 학생', status, context: {}, created_at: '2026-05-01T00:00:00Z',
  review_revision: 7, review_checks: { identity: true }, extraction: { fields: { document_title: { value: '재학증명서' } } }, verification: { result: 'insufficient', result_label: '근거 부족', checks: [], related_provisions: [] } })
const scope = { start_date: '2026-05-11', end_date: '2026-05-13', education_record_id: 12 }
beforeEach(() => {
  calls = []; events = 0
  rows = [submission('qwen_pending'), { ...submission('qwen_confirmation'), confirmation_requested: true }, submission('qwen_approved', 'approved')]
  globalThis.window = { dispatchEvent: () => { events++ }, localStorage: { getItem: () => null } }
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, ...options })
    if (url === '/api/postponements' && options.method === 'POST') return Response.json({ id: rows.findIndex(row => row.id === JSON.parse(options.body).classifier_submission_id) + 1 })
    if (options.method) return Response.json({ ok: true })
    if (url === '/classifier-api/submissions?summary=true') return Response.json(rows.map(({ extraction, verification, context, ...summary }) => ({ ...summary,
      document_title: extraction.fields.document_title?.value ?? null,
      occupation: extraction.fields.job_title?.status === 'observed' ? extraction.fields.job_title.value : null,
    })))
    if (url.startsWith('/classifier-api/submissions/')) return Response.json(rows.find(row => url === `/classifier-api/submissions/${row.id}`))
    if (url === '/api/postponements') return Response.json(rows.map((row, i) => ({ id: i + 1, person_id: '22-1', classifier_submission_id: row.id, status: row.status, category: row.application_type, reason: '학생 신청', type: 'hold', start_date: '2020-01-01', end_date: '2099-12-31' })))
    if (url === '/api/persons/roster') return Response.json([person])
    if (url === '/api/travel-records/roster') return Response.json([])
    throw new Error(`Unexpected request: ${url}`)
  }
})

test('PDF upload sends the received date separately and rejects missing or future dates', async () => {
  const file = new File(['%PDF'], 'proof.pdf', { type: 'application/pdf' })
  await classifier.uploadSubmission(file, rows[0].application_type, '2020-03-02', person)
  const sent = calls[0]
  assert.equal(sent.url, '/classifier-api/submissions')
  assert.equal(sent.method, 'POST')
  assert.equal(sent.body.get('file').name, file.name)
  assert.equal(sent.body.get('received_on'), '2020-03-02')
  assert.equal(sent.body.get('military_number'), person.military_number)
  assert.equal(sent.body.has('created_at'), false)
  for (const invalid of ['', '9999-12-31']) {
    await assert.rejects(classifier.uploadSubmission(file, rows[0].application_type, invalid, null), /신청 접수일/)
  }
  assert.equal(calls.length, 1)
})

test('all review views use receipt dates, falling back to the Korean upload date for older records', async () => {
  rows[0].received_on = '2026-04-27'
  rows[0].issued_on = '2026-04-01'
  rows[1].created_at = '2026-05-01T15:01:00Z'
  rows[2].received_on = '2026-04-22'
  const { people, queue, completed, as_of } = await api.fetchBootstrap()
  assert.equal(queue[0].application_date, '2026-04-27')
  assert.equal(queue[0].issued, '2026-04-01')
  const koreaToday = classifier.koreaDate(new Date(as_of))
  assert.equal(queue[0].waiting_days, Math.max(0, (Date.parse(koreaToday) - Date.parse('2026-04-27')) / 86400000))
  assert.equal(queue[1].application_date, '2026-05-02')
  assert.equal(completed[0].application_date, '2026-04-22')
  assert.deepEqual(people[0].documents.map(doc => doc.application_date), ['2026-04-27', '2026-05-02', '2026-04-22'])
  assert.match(classifier.submissionDates(rows[0]), /신청 접수일 2026-04-27.*업로드 일시 2026-05-01 09:00:00/)
})

test('all views share real submissions and pending confirmation counts', async () => {
  const data = await api.fetchBootstrap()
  assert.equal(data.people.length, 1)
  assert.equal(data.people[0].name, person.name)
  assert.equal(data.people[0].classification, '방침보류')
  assert.equal(data.people[0].total_hours, null)
  assert.equal(data.people[0].documents.length, 3)
  assert.equal(data.people[0].pending_count, 2)
  assert.equal(api.countReviewDocuments(data.queue), 2)
  assert.equal(data.queue[0].current_classification, '방침보류')
  assert.equal(data.queue[0].if_accepted_classification, '방침보류')
  assert.equal(data.queue[1].status, '확인요청')
  assert.equal(data.queue[0].file_path, '/classifier-api/submissions/qwen_pending/pdf')
  assert.equal(data.queue[0].type, '재학증명서')
  assert.equal(data.queue[0].submission.extraction, undefined)
  assert.equal(data.queue[0].submission.verification, undefined)
  assert.deepEqual(data.completed.map(document => document.id), ['qwen_approved'])
  assert.equal(calls.filter(c => c.url === '/api/persons/roster').length, 1)
  assert.ok(!calls.some(c => c.url.startsWith('/api/persons/') && c.url !== '/api/persons/roster'))
  assert.ok(!calls.some(c => c.url.includes('data.json')))
  assert.ok(calls.some(c => c.url === '/classifier-api/submissions?summary=true'))
  assert.ok(!calls.some(c => c.url === '/classifier-api/submissions'))
})

test('travel roster failure warns without losing review documents or changing their order', async () => {
  const fetchData = globalThis.fetch
  globalThis.fetch = (url, options) => url === '/api/travel-records/roster'
    ? Promise.resolve(new Response('', { status: 503 })) : fetchData(url, options)
  const { people, queue, completed } = await api.fetchBootstrap()
  assert.match(people[0].alerts.join(' '), /출입국/)
  assert.deepEqual(people[0].documents.map(doc => doc.id), rows.map(row => row.id))
  assert.deepEqual(queue.map(doc => doc.id), ['qwen_pending', 'qwen_confirmation'])
  assert.deepEqual(completed.map(doc => doc.id), ['qwen_approved'])
})

test('review polling refreshes documents while roster data is scoped and expires after one minute', async () => {
  let now = 1000
  Date.now = () => now
  const load = api.createReviewLoader()
  await load()
  rows[0].status = 'approved'
  calls.length = 0
  now += 5000
  const updated = await load()
  assert.deepEqual(calls.map(call => call.url).sort(), ['/api/postponements', '/classifier-api/submissions?summary=true'])
  assert.ok(updated.completed.some(item => item.id === rows[0].id))
  calls.length = 0
  now += 55_000
  await load()
  assert.ok(calls.some(call => call.url === '/api/persons/roster'))
  assert.ok(calls.some(call => call.url === '/api/travel-records/roster'))
  calls.length = 0
  await load(undefined, true)
  assert.equal(calls.length, 4)
  calls.length = 0
  await api.createReviewLoader()()
  assert.equal(calls.length, 4)
})

test('a failed travel load is retried on the next poll and clears its warning', async () => {
  const fetchData = globalThis.fetch
  let failed = true
  globalThis.fetch = (url, options) => failed && url === '/api/travel-records/roster'
    ? Promise.resolve(new Response('', { status: 503 })) : fetchData(url, options)
  const load = api.createReviewLoader()
  assert.match((await load()).people[0].alerts.join(' '), /출입국/)
  failed = false
  calls.length = 0
  assert.doesNotMatch((await load()).people[0].alerts.join(' '), /출입국/)
  assert.ok(calls.some(call => call.url === '/api/travel-records/roster'))
})

test('an aborted load cannot seed the next request with cached roster data', async () => {
  const controller = new AbortController()
  const fetchData = globalThis.fetch
  globalThis.fetch = (url, options) => {
    if (url === '/api/persons/roster') controller.abort()
    return fetchData(url, options)
  }
  const load = api.createReviewLoader()
  await assert.rejects(load(controller.signal), error => error.name === 'AbortError')
  globalThis.fetch = fetchData
  calls.length = 0
  await load()
  assert.equal(calls.length, 4)
})

test('a failed forced roster refresh is retried rather than silently reusing invalidated names', async () => {
  const load = api.createReviewLoader()
  await load()
  const fetchData = globalThis.fetch
  globalThis.fetch = (url, options) => url === '/api/persons/roster'
    ? Promise.resolve(new Response('', { status: 503 })) : fetchData(url, options)
  await assert.rejects(load(undefined, true), /503/)
  globalThis.fetch = (url, options) => url === '/api/persons/roster'
    ? Promise.resolve(Response.json([{ ...person, name: '수정된 이름' }])) : fetchData(url, options)
  const refreshed = await load()
  assert.equal(refreshed.people[0].name, '수정된 이름')
  assert.equal(refreshed.queue[0].person_name, '수정된 이름')
})

test('manual applications and travel treatments follow current roster status without inventing review PDFs', async () => {
  rows = []
  const applications = [
    { id: 1, person_id: 'held', status: 'approved', type: 'hold', reason: '수동 보류', classifier_submission_id: null },
    { id: 2, person_id: 'expired', status: 'approved', type: 'hold', reason: '종료된 보류', classifier_submission_id: 'old-id' },
    { id: 3, person_id: 'pending', status: 'pending', type: 'delay', reason: '수동 신청', classifier_submission_id: null },
    { id: 4, person_id: 'student', status: 'pending', type: 'delay', reason: '수동 신청', classifier_submission_id: null },
  ]
  const roster = applications.map(row => ({ military_number: row.person_id, name: row.person_id,
    branch: '육군', service_year: 2, operational_statuses: row.person_id === 'held' ? ['보류']
      : row.person_id === 'student' ? ['학생예비군'] : ['편성 가능'] }))
  roster.push({ military_number: 'travel-only', name: 'travel-only', branch: '육군',
    service_year: 2, operational_statuses: ['연기', '동원미지정'] })
  const original = globalThis.fetch
  globalThis.fetch = async (url, options) => {
    if (url === '/api/postponements') return Response.json(applications)
    if (url === '/api/persons/roster') return Response.json(roster)
    if (url === '/api/travel-records/roster') return Response.json([
      { person_id: 'travel-only', name: 'travel-only', branch: '육군', service_year: 2,
        classification: '연기', decisions: [] },
    ])
    return original(url, options)
  }
  const data = await api.fetchBootstrap()
  const people = Object.fromEntries(data.people.map(row => [row.person_id, row]))
  assert.equal(data.people.length, 5)
  assert.equal(people.held.classification, '보류')
  assert.equal(people.expired.classification, '해당없음')
  assert.equal(people.pending.pending_count, 1)
  assert.deepEqual(people.student.operational_statuses, ['학생예비군'])
  assert.equal(people.student.classification, '해당없음')
  assert.deepEqual(people['travel-only'].operational_statuses, ['연기', '동원미지정'])
  assert.equal(people['travel-only'].classification, '연기')
  assert.ok(data.people.every(person => person.documents.length === 0))
  assert.deepEqual(data.queue, [])
  assert.deepEqual(data.completed, [])
  assert.ok(!calls.some(c => c.url.includes('data.json')))
})

test('unlinked PDFs can be verified but cannot be approved', async () => {
  const item = { ...rows[0], military_number: '' }
  await classifier.verifySubmission(item, {})
  assert.ok(calls.some(c => c.url === `/classifier-api/submissions/${item.id}/verify`))
  await assert.rejects(classifier.decide(item, 'approved'), /대상자/)
})
test('human approval stays possible despite insufficient verification', async () => {
  await classifier.decide(await classifier.loadSubmission('qwen_pending'), 'approved', undefined, scope)
  const sent = calls.find(c => c.url === '/api/postponements/1/approve' && c.method === 'PATCH')
  assert.deepEqual(JSON.parse(sent.body), { ...scope, review_revision: 7, review_checks: { identity: true } })
  assert.ok(calls.some(c => c.url === '/classifier-api/submissions/qwen_pending'))
  assert.ok(!calls.some(c => c.url.includes('?summary=') || c.url === '/classifier-api/submissions'))
  assert.equal(events, 2)
})

test('only police and firefighter approvals accept an explicit ongoing end', async () => {
  for (const application_type of ['statutory.police', 'statutory.firefighter']) {
    const item = { ...await classifier.loadSubmission('qwen_pending'), application_type }
    await classifier.decide(item, 'approved', undefined, { ...scope, end_date: null })
    const sent = calls.filter(c => c.url === '/api/postponements/1/approve' && c.method === 'PATCH').at(-1)
    assert.equal(JSON.parse(sent.body).end_date, null)
    await assert.rejects(classifier.decide(item, 'approved', undefined, { ...scope, end_date: '' }), /시작일과 종료일/)
  }
  const other = await classifier.loadSubmission('qwen_pending')
  await assert.rejects(classifier.decide(other, 'approved', undefined, { ...scope, end_date: null }), /시작일과 종료일/)
})
test('approval requires explicit dates and never infers the demo comparison dates', async () => {
  await assert.rejects(classifier.decide(rows[0], 'approved'), /실제 적용/)
  await assert.rejects(classifier.decide(rows[0], 'approved', '', { ...scope, start_date: '2026-05-14' }), /실제 적용/)
  assert.equal(calls.length, 0)
  await classifier.decide({ ...rows[0], projectPostponementId: 1 }, 'approved', '범위 확인', { ...scope, education_record_id: null })
  assert.deepEqual(JSON.parse(calls[0].body), { ...scope, education_record_id: null, note: '범위 확인', review_revision: 7, review_checks: { identity: true } })
})
test('rejection and confirmation notes are persisted', async () => {
  await classifier.decide(await classifier.loadSubmission('qwen_pending'), 'declined', '기간 불일치')
  assert.deepEqual(JSON.parse(calls.find(c => c.method === 'PATCH').body), { note: '기간 불일치', review_revision: 7, review_checks: { identity: true } })
  await classifier.requestConfirmation('qwen_confirmation', '발급기관 확인')
  const sent = calls.find(c => c.url.endsWith('/request-confirmation'))
  assert.deepEqual(JSON.parse(sent.body), { note: '발급기관 확인' })
})
test('verification uses persisted submission and business DB identity route', async () => {
  await classifier.verifySubmission(rows[0], { training_end: { value: '2026-05-10', source: '일정 확인' } })
  const sent = calls.find(c => c.url === '/api/postponements/verify')
  assert.equal(JSON.parse(sent.body).submission_id, rows[0].id)
  assert.equal(JSON.parse(sent.body).person_id, person.military_number)
})
test('backend failure is surfaced instead of falling back to demo records', async () => {
  globalThis.fetch = async () => new Response('Unavailable', { status: 503 })
  await assert.rejects(api.fetchBootstrap(), /503/)
})
test('incomplete decision synchronization stays retryable in the business workflow', async () => {
  const fetchOriginal = globalThis.fetch
  globalThis.fetch = async (url, options) => url === '/api/postponements'
    ? Response.json([{ id: 3, classifier_submission_id: 'qwen_approved', status: 'pending' }])
    : fetchOriginal(url, options)
  const loaded = await classifier.loadSubmissions()
  assert.equal(loaded.find(s => s.id === 'qwen_approved').status, 'pending')
})
test('revoked approvals remain completed documents and cannot be shown as rejected or pending', async () => {
  const original = globalThis.fetch
  globalThis.fetch = async (url, options) => url === '/api/postponements'
    ? Response.json([{ id: 3, person_id: person.military_number, classifier_submission_id: 'qwen_approved', status: 'revoked', type: 'hold' }])
    : original(url, options)
  const data = await api.fetchBootstrap()
  assert.equal(data.completed[0].status, '승인 취소')
  assert.equal(data.completed[0].submission.status, 'revoked')
  assert.ok(!data.queue.some(item => item.id === 'qwen_approved'))
})
test('occupation uses observed civilian occupation and never the military position', async () => {
  let data = await api.fetchBootstrap()
  assert.equal(data.people[0].occupation, null)
  assert.equal(data.queue[0].occupation, null)
  rows[0].extraction.fields.job_title = { value: '교사', status: 'observed' }
  data = await api.fetchBootstrap()
  assert.equal(data.people[0].occupation, '교사')
  assert.equal(data.queue[0].occupation, '교사')
  rows[0].extraction.fields.job_title.status = 'unresolved'
  assert.equal((await api.fetchBootstrap()).people[0].occupation, null)
})
test('hold subtypes use only active approvals and remain subordinate to current operational status', async () => {
  const original = globalThis.fetch
  globalThis.fetch = async (url, options) => url === '/api/postponements'
    ? Response.json([
      { id: 1, person_id: '22-1', status: 'approved', type: 'hold', category: 'statutory.police', start_date: '2020-01-01', end_date: '2020-12-31' },
      { id: 2, person_id: '22-1', status: 'approved', type: 'hold', category: 'policy.school_student', start_date: '2020-01-01', end_date: '2099-12-31' },
    ]) : original(url, options)
  assert.equal((await api.fetchBootstrap()).people[0].classification, '방침보류')
  const previous = globalThis.fetch
  globalThis.fetch = async (url, options) => url === '/api/postponements'
    ? Response.json([{ id: 1, person_id: '22-1', status: 'approved', type: 'hold', category: 'statutory.police', training_year: 2000 }])
    : previous(url, options)
  assert.equal((await api.fetchBootstrap()).people[0].classification, '보류')
  globalThis.fetch = async (url, options) => url === '/api/persons/roster'
    ? Response.json([{ ...person, operational_statuses: ['편성 가능'] }]) : previous(url, options)
  assert.equal((await api.fetchBootstrap()).people[0].classification, '해당없음')
})
test('static catalog requests are shared and failed requests remain retryable', async () => {
  let requests = 0
  globalThis.fetch = async () => { requests++; return Response.json({ subject_name: { label: '성명', type: 'string' } }) }
  const [first, second] = await Promise.all([classifier.loadCatalog('field-definitions'), classifier.loadCatalog('field-definitions')])
  assert.equal(requests, 1)
  assert.deepEqual(first, second)
  let fail = true
  globalThis.fetch = async () => { requests++; return fail ? new Response('', { status: 503 }) : Response.json([]) }
  await assert.rejects(classifier.loadCatalog('application-types'), /503/)
  fail = false
  assert.deepEqual(await classifier.loadCatalog('application-types'), [])
})

test('completed decision correction sends one atomic request with original revision, checks and authenticated actor token', async () => {
  const item = { ...submission('qwen_done', 'declined'), review_checks: { identity: true, dates: true } }
  globalThis.window.localStorage.getItem = key => key.endsWith('access-token') ? 'actual-login-token'
    : key.endsWith('auth-user') ? JSON.stringify({ username: 'actual-user' }) : null
  const saved = { ...item, status: 'approved', review_revision: 8 }
  globalThis.fetch = async (url, init) => { calls.push({ url, ...init }); return Response.json(saved) }
  assert.deepEqual(await classifier.correctDecision(item, 'approved', '  적용 기간 확인  ', '수정 비고', scope), saved)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, '/api/postponements/submissions/qwen_done/decision')
  assert.equal(calls[0].method, 'PATCH')
  assert.equal(calls[0].headers.get('Authorization'), 'Bearer actual-login-token')
  assert.deepEqual(JSON.parse(calls[0].body), {
    decision: 'approved', note: '수정 비고', change_reason: '적용 기간 확인', review_revision: 7,
    review_checks: item.review_checks, ...scope,
  })
  assert.equal(events, 1)
})

test('unlinked completed rejection can correct its note, but cannot silently create a new approval', async () => {
  const item = { ...submission('qwen_unlinked', 'declined'), military_number: '', review_checks: {} }
  await assert.rejects(classifier.correctDecision(item, 'approved', '변경', '', scope), /연결되지 않은/)
  await assert.rejects(classifier.correctDecision(item, 'declined', '  ', ''), /수정 사유/)
  assert.equal(calls.length, 0)
  await classifier.correctDecision(item, 'declined', '사유 보완', '보완된 반려 의견')
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, '/api/postponements/submissions/qwen_unlinked/decision')
  assert.equal(JSON.parse(calls[0].body).decision, 'declined')
  assert.equal(JSON.parse(calls[0].body).start_date, undefined)
})

test('stale correction errors remain visible without notifying the UI of an unsaved decision', async () => {
  globalThis.fetch = async () => Response.json({ detail: '검토 기록이 변경되었습니다.' }, { status: 409 })
  await assert.rejects(classifier.correctDecision({ ...submission('qwen_done'), review_checks: {} }, 'declined', '사유', ''), /검토 기록이 변경/)
  assert.equal(events, 0)
})
