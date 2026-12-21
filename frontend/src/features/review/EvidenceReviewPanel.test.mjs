import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const compile = file => ts.transpileModule(readFileSync(new URL(file, import.meta.url), 'utf8'), {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText
function load(code, dependencies, browser = Object.assign(new EventTarget(), { confirm: () => true })) {
  const module = { exports: {} }
  new Function('require', 'module', 'exports', 'window', code)(name => dependencies[name] ?? require(name), module, module.exports, browser)
  return module.exports
}
const helpers = load(compile('./approvalScope.ts'), {})
const scopeValidation = load(compile('./classifierApi.ts').replaceAll('import.meta.env', '({})'), {
  '../../shared/http': {}, '../auth/auth': {},
})
const birthHelpers = load(compile('./birthInformation.ts'), {})
const draftSession = () => load(compile('./reviewDrafts.ts'), {
  '../auth/unsavedWork': { setUnsavedWork() {} }, '../auth/auth': { readAuth: () => ({ token: 'session-one' }) },
})
const panelCode = compile('./EvidenceReviewPanel.tsx')
const source = (overrides = {}) => ({
  id: 'one', applicant_name: '검토 대상자', military_number: '22-1', application_type: 'policy.school_student',
  reason_category: '학생', status: 'pending', analysis_state: 'completed', analysis_completed_at: '2026-12-10T01:00:00Z',
  extraction: { fields: {} }, review_revision: 1, review_items: [{ id: 'identity', label: '본인확인', fields: [] }], review_checks: {}, ...overrides,
})
const profile = (overrides = {}) => ({
  person: null, application: null,
  trainings: [{ id: 7, training_type: '기본훈련', start_date: '2026-05-04', end_date: '2026-05-06' }],
  period_suggestion: { start_date: '2026-03-02', end_date: '2026-08-31', status: 'suggested', basis: '문서 기간', warnings: [], sources: [], provision: '' }, ...overrides,
})
function nodes(node) {
  if (Array.isArray(node)) return node.flatMap(nodes)
  return node && typeof node === 'object' ? [node, ...nodes(node.props?.children)] : []
}
function label(node) {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(label).join('')
  return label(node?.props?.children ?? '')
}
function harness(submission = source(), context = profile(), handleContext, extraProps = {}, overlaps = false, session = draftSession()) {
  let cursor = 0, changed = false, disposed = false, active = true
  const slots = [], effects = [], requests = [], highlights = [], corrections = [], decisions = []
  const browser = new EventTarget()
  browser.confirm = () => true
  const react = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial
      return [slots[index], value => {
        if (disposed) return
        const next = typeof value === 'function' ? value(slots[index]) : value
        if (!Object.is(next, slots[index])) { slots[index] = next; changed = true }
      }]
    },
    useEffect(effect, deps) {
      const index = cursor++, previous = slots[index]
      if (previous && deps.every((value, offset) => Object.is(value, previous.deps[offset]))) return
      const next = { deps, cleanup: null }; slots[index] = next
      effects.push(() => { previous?.cleanup?.(); next.cleanup = effect() })
    },
  }
  const Panel = load(panelCode, {
    react, './approvalScope': helpers, './birthInformation': birthHelpers, './reviewDrafts': session, './ProvisionDialog': { default: () => null },
    './classifierApi': {
      allowsOngoingHold: scopeValidation.allowsOngoingHold, validApprovalScope: scopeValidation.validApprovalScope,
      API_BASE: '/api', CLASSIFIER_BASE: '/classifier-api', analysisComplete: item => item.analysis_state === 'completed',
      submissionDates: item => item.received_on,
      loadCatalog: async () => ({}), fieldValue: () => '—', jsonRequest: (method, body) => ({ method, body: JSON.stringify(body) }),
      correctDecision: async (...args) => { corrections.push(args); return { ...submission, review_revision: submission.review_revision + 1 } },
      decide: async (...args) => { decisions.push(args) },
      request: async (url, init = {}) => {
        requests.push({ url, ...init })
        if (url.endsWith('/review-context')) return handleContext ? handleContext(url, init, context) : context
        if (url.includes('/training-overlap?')) return { overlaps }
        if (url.endsWith('/review-checks')) return { ...submission, extraction: { ...submission.extraction }, review_checks: JSON.parse(init.body).checks, review_revision: submission.review_revision + 1 }
        throw new Error(`Unexpected request ${url}`)
      },
    },
  }, browser).default
  function render() {
    for (let i = 0; i < 50; i += 1) {
      cursor = 0; changed = false
      const tree = Panel({ submission, active, onHighlight(proofs) { highlights.push(proofs) }, onDone() {}, onOpenAnalysis() {}, ...extraProps })
      effects.splice(0).forEach(effect => effect())
      if (!changed) return tree
    }
    throw new Error('Render did not settle')
  }
  return {
    render, requests, highlights, corrections, decisions, session, browser, setSubmission(value) { submission = value }, setContext(value) { context = value }, setActive(value) { active = value },
    field(name) { return nodes(render()).find(node => node.props?.['aria-label'] === name) },
    dateLabel(name) { return nodes(render()).find(node => node.type === 'label' && nodes(node).some(child => child.type === 'input' && child.props['aria-label'] === name)) },
    tooltip(name) { return nodes(render()).find(node => node.props?.id === this.field(name).props['aria-describedby']) },
    button(name) { return nodes(render()).find(node => node.type === 'button' && label(node) === name) },
    async flush() { for (let i = 0; i < 12; i += 1) { render(); await Promise.resolve() } return render() },
    dispose() { disposed = true; slots.forEach(slot => slot?.cleanup?.()) },
  }
}

test('public-service approval explicitly chooses an ongoing hold and can record its end', async t => {
  const h = harness(source({ application_type: 'statutory.firefighter' }), profile({ period_suggestion: {
    start_date: '2021-03-01', end_date: null, status: 'suggested', basis: '재직 기간', warnings: [], sources: [], provision: '',
    end_condition: 'employment_ends', ongoing: true,
  } }))
  t.after(() => h.dispose())
  await h.flush()
  const check = nodes(h.render()).find(node => node.type === 'input' && node.props.type === 'checkbox')
  check.props.onChange({ target: { checked: true } })
  assert.equal(h.field('적용 시작일').props.value, '2021-03-01')
  assert.equal(h.field('재직 중 보류').props.checked, true)
  assert.equal(h.field('적용 종료일').props.disabled, true)
  assert.equal(h.button('최종승인').props.disabled, false)
  h.button('최종승인').props.onClick()
  await h.flush()
  assert.deepEqual(h.decisions[0][3], { start_date: '2021-03-01', end_date: null, education_record_id: null })
  h.field('재직 중 보류').props.onChange({ target: { checked: false } })
  assert.equal(h.button('최종승인').props.disabled, true)
  h.field('적용 종료일').props.onChange({ target: { value: '2026-12-21' } })
  assert.equal(h.button('최종승인').props.disabled, false)
})

test('review boxes retain the yellow visible field warnings even when checked', async t => {
  const h = harness(source({
    extraction: { fields: {
      diagnosis: { value: '진단', status: 'unresolved', evidence: [] },
      document_title: { value: '진단서', status: 'conflicting', evidence: [] },
      subject_name: { value: '대상자', status: 'observed', evidence: [] },
    } },
    review_items: [
      { id: 'injury', label: '질병', fields: ['diagnosis'] },
      { id: 'document_type', label: '서류', fields: ['document_title'] },
      { id: 'issuer', label: '발급기관', fields: [] },
      { id: 'normal', label: '정상', fields: ['subject_name'] },
    ],
    review_checks: { injury: true, document_type: true },
  }))
  t.after(() => h.dispose())
  const boxes = nodes(await h.flush()).filter(node => node.type === 'section')
  assert.match(boxes[0].props.className, /--warning/)
  assert.match(boxes[1].props.className, /--warning/)
  assert.match(boxes[2].props.className, /--warning/)
  assert.equal(boxes[3].props.className, 'review-evidence-check')
})

test('hidden failed checks do not override visible review warnings', async t => {
  const h = harness(source({
    extraction: { fields: { diagnosis: { value: '진단', status: 'unresolved', evidence: [] } } },
    review_items: [{ id: 'injury', label: '질병', fields: ['diagnosis'] }, { id: 'other', label: '기타', fields: ['document_title'] }],
    verification: { checks: [{ id: 'condition', status: 'fail', values: { diagnosis: '진단' } }] },
  }))
  t.after(() => h.dispose())
  const boxes = nodes(await h.flush()).filter(node => node.type === 'section')
  assert.match(boxes[0].props.className, /--warning/)
  assert.equal(boxes[1].props.className, 'review-evidence-check')
})

test('missing birth identifiers show one visible yellow warning while unrelated sections stay neutral', async t => {
  const observed = value => ({ value, status: 'observed', evidence: [] })
  const h = harness(source({
    extraction: { fields: {
      subject_name: observed('검토 대상자'), subject_birth_date: { value: null, status: 'missing', evidence: [] },
      diagnosis: observed('진단'), diagnosis_date: observed('2026-12-10'),
      admission_date: { value: null, status: 'invalid', evidence: [] },
    } },
    review_items: [
      { id: 'identity', label: '본인확인', fields: ['subject_name', 'subject_birth_date'], person_fields: ['name'] },
      { id: 'injury', label: '질병', fields: ['diagnosis'] },
      { id: 'dates', label: '날짜', fields: ['diagnosis_date', 'admission_date'] },
      { id: 'issuer', label: '발급주체', fields: [] },
    ],
    verification: { checks: [
      { id: 'patient_identity', status: 'missing', values: { subject_name: '검토 대상자' } },
      { id: 'opinion', status: 'review', values: { diagnosis: '진단' } },
      { id: 'period', status: 'missing', values: { diagnosis_date: '2026-12-10' } },
    ] },
  }), profile({ person: { name: '검토 대상자', military_number: '22-1', branch: '육군' } }), undefined, {}, true)
  t.after(() => h.dispose())
  const boxes = nodes(await h.flush()).filter(node => node.type === 'section')
  assert.match(boxes[0].props.className, /--warning/)
  assert.match(label(boxes[0]), /본인확인 정보가 부족/)
  assert.doesNotMatch(label(boxes[0]), /날짜가 불일치/)
  for (const box of boxes.slice(1, 3)) {
    assert.equal(box.props.className, 'review-evidence-check')
    assert.doesNotMatch(label(box), /확인 필요|불일치/)
  }
  assert.match(label(boxes[2]), /날짜 겹침/)
  assert.match(label(boxes[3]), /확인 필요/)
  assert.match(boxes[3].props.className, /--warning/)
})

test('visible name mismatch takes precedence over a yellow field warning', async t => {
  const h = harness(source({
    extraction: { fields: { subject_name: { value: '다른 이름', status: 'unresolved', evidence: [] } } },
    review_items: [{ id: 'identity', label: '본인확인', fields: ['subject_name'], person_fields: ['name'] }],
  }), profile({ person: { name: '검토 대상자', military_number: '22-1', branch: '육군' } }))
  t.after(() => h.dispose())
  const box = nodes(await h.flush()).find(node => node.type === 'section')
  assert.match(label(box), /불일치/)
  assert.match(label(box), /확인 필요/)
  assert.match(box.props.className, /--error/)
})

for (const [resident, expectedWarning] of [['1998. 8. 24.', false], ['980824-1******', false], ['1998. 8. 25.', true], ['1998. 2. 30.', true]]) {
  test(`birth warning follows actual birth and resident dates: ${resident}`, async t => {
    const observed = value => ({ value, status: 'observed', evidence: [], errors: [] })
    const h = harness(source({
      extraction: { fields: { subject_birth_date: observed('1998-08-24'), patient_resident_number: observed(resident) } },
      review_items: [{ id: 'identity', label: '본인확인', fields: ['subject_birth_date'] }],
      verification: { checks: [{ id: 'birth_information_link', status: 'review', message: '구형 주민번호 형식 경고' }] },
    }))
    t.after(() => h.dispose())
    const box = nodes(await h.flush()).find(node => node.type === 'section')
    assert.equal(box.props.className.includes('--warning'), expectedWarning)
    assert.equal(nodes(box).some(node => node.props?.role === 'alert'), expectedWarning)
  })
}

test('partial checks survive document switches and inactive tabs without a server write', async t => {
  const session = draftSession()
  const first = harness(source(), profile(), undefined, {}, false, session)
  const checkbox = h => nodes(h.render()).find(node => node.type === 'input' && node.props.type === 'checkbox')
  await first.flush()
  checkbox(first).props.onChange({ target: { checked: true } })
  first.setActive(false); await first.flush(); first.setActive(true); await first.flush()
  assert.equal(checkbox(first).props.checked, true)
  assert.ok(first.requests.every(request => !request.method))
  first.dispose()
  const second = harness(source({ id: 'two' }), profile(), undefined, {}, false, session)
  await second.flush(); assert.equal(checkbox(second).props.checked, false); second.dispose()
  const restored = harness(source(), profile(), undefined, {}, false, session)
  t.after(() => restored.dispose()); await restored.flush()
  assert.equal(checkbox(restored).props.checked, true)
  restored.setSubmission(source({ review_revision: 2 })); await restored.flush()
  assert.equal(checkbox(restored).props.checked, false)
})

test('logout and a new program session ignore persisted pending checks', async t => {
  const h = harness(source({ review_checks: { identity: true } }))
  t.after(() => h.dispose()); await h.flush()
  const checkbox = () => nodes(h.render()).find(node => node.type === 'input' && node.props.type === 'checkbox')
  assert.equal(checkbox().props.checked, false)
  checkbox().props.onChange({ target: { checked: true } })
  h.browser.dispatchEvent(new Event('training-auth-change'))
  assert.equal(checkbox().props.checked, true, 'Display-only auth events must not discard the draft')
  h.session.resetReviewDrafts(); h.browser.dispatchEvent(new Event('review-drafts-reset'))
  assert.equal(checkbox().props.checked, false)
  const restarted = harness(source()); t.after(() => restarted.dispose()); await restarted.flush()
  assert.deepEqual(restarted.session.reviewDraftChecks(source()), {})
})

test('completed corrections preserve saved and manually edited dates while period suggestions refresh', async t => {
  const original = source({ status: 'approved', review_checks: { identity: true } })
  const context = profile({ application: { start_date: '2026-05-01', end_date: '2026-05-03', education_record_id: 7 } })
  let saved
  const h = harness(original, context, undefined, { onCorrected: result => { saved = result }, onCancel() {} })
  t.after(() => h.dispose()); await h.flush()
  assert.equal(h.field('적용 시작일').props.value, '2026-05-01')
  assert.equal(h.field('적용 종료일').props.value, '2026-05-03')
  h.field('적용 종료일').props.onChange({ target: { value: '2026-05-10' } })
  const reason = nodes(h.render()).find(node => node.props?.className === 'review-decision-note review-correction-reason')
  nodes(reason).find(node => node.type === 'textarea').props.onChange({ target: { value: '치료 기간 재확인' } })
  h.setActive(false); await h.flush()
  h.setContext(profile({ application: { ...context.application, end_date: '2026-06-01' } }))
  h.setActive(true); await h.flush()
  assert.equal(h.field('적용 종료일').props.value, '2026-05-10')
  assert.equal(h.button('수정 저장').props.disabled, false)
  h.button('수정 저장').props.onClick(); await h.flush()
  assert.equal(h.corrections.length, 1)
  assert.equal(h.corrections[0][0].review_revision, original.review_revision)
  assert.equal(h.corrections[0][2], '치료 기간 재확인')
  assert.deepEqual(h.corrections[0][4], { start_date: '2026-05-01', end_date: '2026-05-10', education_record_id: 7 })
  assert.equal(saved.review_revision, original.review_revision + 1)
})

test('panel preserves document dates on training selection and only copies dates after the explicit action', async t => {
  const h = harness(); t.after(() => h.dispose()); await h.flush()
  h.field('대상 훈련').props.onChange({ target: { value: '7' } })
  assert.equal(h.field('적용 시작일').props.value, '2026-03-02')
  assert.equal(h.field('적용 종료일').props.value, '2026-08-31')
  h.button('선택한 훈련 일정으로 입력').props.onClick()
  assert.equal(h.field('적용 시작일').props.value, '2026-05-04')
  assert.equal(h.field('적용 종료일').props.value, '2026-05-06')
})

test('completed reanalysis refreshes comparison data while leaving the initial dates unchanged', async t => {
  const h = harness(); t.after(() => h.dispose()); await h.flush()
  const next = profile(); next.period_suggestion.end_date = '2026-06-30'; h.setContext(next)
  h.setSubmission(source({ review_revision: 3, analysis_completed_at: '2026-12-11T01:00:00Z' }))
  await h.flush()
  assert.equal(h.requests.filter(request => request.url.endsWith('/review-context')).length, 2)
  assert.equal(h.field('적용 종료일').props.value, '2026-08-31')
})

test('manual dates and empty endpoints survive checkbox changes, applicant linking and reanalysis', async t => {
  const h = harness(source({ military_number: '' })); t.after(() => h.dispose()); await h.flush()
  h.field('적용 시작일').props.onChange({ target: { value: '2026-04-01' } })
  h.field('적용 종료일').props.onChange({ target: { value: '' } })
  nodes(h.render()).find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } })
  await h.flush()
  assert.equal(h.requests.filter(request => request.url.endsWith('/review-context')).length, 1)
  h.setSubmission(source({ review_revision: 3 })); await h.flush()
  h.setSubmission(source({ review_revision: 4, analysis_state: 'analyzing', reanalysis: true })); await h.flush()
  const next = profile(); next.period_suggestion.end_date = '2026-06-30'; h.setContext(next)
  h.setSubmission(source({ review_revision: 5, analysis_completed_at: '2026-12-11T02:00:00Z', reanalysis: true })); await h.flush()
  assert.equal(h.field('적용 시작일').props.value, '2026-04-01')
  assert.equal(h.field('적용 종료일').props.value, '')
  assert.equal(h.requests.filter(request => request.url.endsWith('/review-context')).length, 3)
})

test('reanalysis cancels an older context request and ignores its late response', async t => {
  let resolveOld, calls = 0
  const old = new Promise(resolve => { resolveOld = resolve })
  const h = harness(source(), profile(), () => ++calls === 1 ? old : profile({ period_suggestion: { ...profile().period_suggestion, start_date: '2026-04-01' } }))
  t.after(() => h.dispose()); await h.flush()
  const request = h.requests.find(request => request.url.endsWith('/review-context'))
  h.setSubmission(source({ review_revision: 2, analysis_state: 'analyzing', reanalysis: true })); await h.flush()
  assert.equal(request.signal.aborted, true)
  h.setSubmission(source({ review_revision: 3, analysis_completed_at: '2026-12-11T01:00:00Z' })); await h.flush()
  resolveOld(profile()); await h.flush()
  assert.equal(h.field('적용 시작일').props.value, '2026-04-01')
})

test('switching keyed document panels aborts the old request and initializes a separate period', async t => {
  let resolveOld
  const old = harness(source(), profile(), () => new Promise(resolve => { resolveOld = resolve }))
  await old.flush(); const request = old.requests.find(request => request.url.endsWith('/review-context')); old.dispose()
  assert.equal(request.signal.aborted, true)
  const next = profile(); next.period_suggestion.start_date = '2027-03-02'; next.period_suggestion.end_date = null
  const h = harness(source({ id: 'two' }), next); t.after(() => h.dispose()); await h.flush()
  resolveOld(profile()); await h.flush()
  assert.equal(h.field('적용 시작일').props.value, '2027-03-02')
  assert.equal(h.field('적용 종료일').props.value, '')
})

test('application receipt dates without PDF evidence do not create empty highlight buttons', async t => {
  const context = profile(); context.period_suggestion.sources = [
    { field: 'received_on', label: '신청 접수일', evidence: [] },
    { field: 'enrolled_on', label: '입학일', evidence: [{ page: 1, bbox: [10, 10, 20, 20] }] },
  ]
  const h = harness(source(), context); t.after(() => h.dispose()); await h.flush()
  assert.equal(h.button('신청 접수일 근거'), undefined)
  assert.ok(h.button('입학일 근거'))
})

test('each date shows its own original calculation on hover and focus and highlights only its PDF evidence', async t => {
  const diagnosis = { page: 1, bbox: [10, 10, 100, 30], quote: '진단일 2026-03-02' }
  const opinion = { page: 1, bbox: [10, 40, 100, 80], quote: '진단일부터 2주간 안정' }
  const context = profile()
  context.period_suggestion.end_date = '2026-03-15'
  context.period_suggestion.date_evidence = {
    start_date: { value: '2026-03-02', basis: '진단일부터 안정이 필요하므로 진단일을 시작일로 계산', fields: ['diagnosed_on', 'doctor_opinion'], evidence: [diagnosis, opinion] },
    end_date: { value: '2026-03-15', basis: '진단일 + 2주 - 1일', fields: ['diagnosed_on', 'doctor_opinion'], evidence: [diagnosis, opinion] },
  }
  const h = harness(source(), context); t.after(() => h.dispose()); await h.flush()
  for (const name of ['적용 시작일', '적용 종료일']) {
    assert.equal(h.tooltip(name).props.hidden, true)
    h.dateLabel(name).props.onMouseEnter()
    assert.equal(h.tooltip(name).props.hidden, false)
    assert.deepEqual(h.highlights.at(-1), [diagnosis, opinion])
    const text = label(h.tooltip(name))
    assert.ok(text.includes(name === '적용 시작일' ? '진단일부터 안정이 필요하므로 진단일을 시작일로 계산' : '진단일 + 2주 - 1일'))
    h.dateLabel(name).props.onFocus()
    h.dateLabel(name).props.onMouseLeave()
    assert.equal(h.tooltip(name).props.hidden, false)
    assert.deepEqual(h.highlights.at(-1), [diagnosis, opinion])
    h.dateLabel(name).props.onBlur({ currentTarget: { contains: () => false }, relatedTarget: null })
    assert.equal(h.tooltip(name).props.hidden, true)
    assert.deepEqual(h.highlights.at(-1), [])
  }
  h.dateLabel('적용 종료일').props.onFocus()
  h.dateLabel('적용 종료일').props.onKeyDown({ key: 'Escape' })
  assert.equal(h.tooltip('적용 종료일').props.hidden, true)
  assert.deepEqual(h.highlights.at(-1), [])
})

test('date tooltips retain initial evidence after manual editing and completed reanalysis', async t => {
  const context = profile()
  const originalProof = { page: 1, bbox: [10, 20, 30, 40] }
  context.period_suggestion.date_evidence = {
    start_date: { value: '2026-03-02', basis: '최초 입학일 기준', fields: ['enrolled_on'], evidence: [originalProof] },
    end_date: { value: '2026-08-31', basis: '최초 학기 종료일 기준', fields: ['semester_end'], evidence: [] },
  }
  const h = harness(source(), context); t.after(() => h.dispose()); await h.flush()
  h.field('적용 시작일').props.onChange({ target: { value: '2026-04-01' } })
  h.field('적용 종료일').props.onChange({ target: { value: '' } })
  h.field('대상 훈련').props.onChange({ target: { value: '7' } })
  const next = profile()
  next.period_suggestion.date_evidence = { ...context.period_suggestion.date_evidence, start_date: { value: '2026-04-10', basis: '새 분석 근거', fields: ['enrolled_on'], evidence: [{ page: 2 }] } }
  h.setContext(next); h.setSubmission(source({ review_revision: 4, analysis_completed_at: '2026-12-11T02:00:00Z' })); await h.flush()
  h.dateLabel('적용 시작일').props.onFocus()
  const text = label(h.tooltip('적용 시작일'))
  assert.ok(text.includes('최초 추천 시작일: 2026-03-02'))
  assert.ok(text.includes('최초 입학일 기준'))
  assert.ok(text.includes('현재 입력: 2026-04-01 · 최초 추천과 다릅니다.'))
  assert.ok(!text.includes('새 분석 근거'))
  assert.deepEqual(h.highlights.at(-1), [originalProof])
  assert.equal(h.field('적용 종료일').props.value, '')
  assert.ok(label(h.tooltip('적용 종료일')).includes('현재 입력: 미입력'))
  assert.equal(h.field('대상 훈련').props.value, 7)
})

test('the receipt date initializes the editable start date without a PDF highlight', async t => {
  const context = profile()
  context.period_suggestion.date_evidence = {
    start_date: { value: '2026-03-02', basis: '신청 접수일을 시작일로 사용', fields: ['received_on'], evidence: [] },
    end_date: { value: null, basis: '문서에 종료일이 없어 직접 확인 필요', fields: [], evidence: [] },
  }
  context.period_suggestion.end_date = null
  const h = harness(source({ received_on: '2026-03-02', created_at: '2026-03-10T08:00:00Z' }), context)
  t.after(() => h.dispose()); await h.flush()
  assert.equal(h.field('적용 시작일').props.value, '2026-03-02')
  h.dateLabel('적용 시작일').props.onMouseEnter()
  assert.ok(label(h.tooltip('적용 시작일')).includes('신청 접수일을 시작일로 사용'))
  assert.deepEqual(h.highlights.at(-1), [])
  h.dateLabel('적용 종료일').props.onMouseEnter()
  assert.ok(label(h.tooltip('적용 종료일')).includes('최초 추천 종료일: 확인 필요'))
  assert.ok(label(h.tooltip('적용 종료일')).includes('문서에 종료일이 없어 직접 확인 필요'))
  assert.deepEqual(h.highlights.at(-1), [])
})

test('initial empty dates and training choices stay empty after applicant linking supplies defaults', async t => {
  const context = profile({ period_suggestion: undefined })
  const h = harness(source({ military_number: '' }), context); t.after(() => h.dispose()); await h.flush()
  h.setContext(profile({ application: { start_date: '2026-01-01', end_date: '2026-12-31', education_record_id: 7 } }))
  h.setSubmission(source({ review_revision: 2 })); await h.flush()
  assert.equal(h.field('적용 시작일').props.value, '')
  assert.equal(h.field('적용 종료일').props.value, '')
  assert.equal(h.field('대상 훈련').props.value, '')
})

test('inactive review panels pause requests and retain manual dates and initial evidence on return', async t => {
  const context = profile()
  context.period_suggestion.date_evidence = {
    start_date: { value: '2026-03-02', basis: '최초 문서의 시작일', fields: ['start_date'], evidence: [{ page: 1 }] },
    end_date: { value: '2026-08-31', basis: '최초 문서의 종료일', fields: ['end_date'], evidence: [] },
  }
  const h = harness(source(), context); t.after(() => h.dispose()); await h.flush()
  h.field('적용 시작일').props.onChange({ target: { value: '2026-04-01' } })
  h.field('적용 종료일').props.onChange({ target: { value: '' } })
  h.field('대상 훈련').props.onChange({ target: { value: '7' } })
  const before = h.requests.length
  h.setActive(false); await h.flush()
  assert.ok(h.requests.every(request => request.signal?.aborted))
  h.setSubmission(source({ review_revision: 3, analysis_completed_at: '2026-12-11T03:00:00Z' }))
  h.setContext(profile()); await h.flush()
  assert.equal(h.requests.length, before)
  h.setActive(true); await h.flush()
  assert.equal(h.requests.filter(request => request.url.endsWith('/review-context')).length, 2)
  assert.equal(h.field('적용 시작일').props.value, '2026-04-01')
  assert.equal(h.field('적용 종료일').props.value, '')
  assert.equal(h.field('대상 훈련').props.value, 7)
  h.dateLabel('적용 시작일').props.onFocus()
  assert.ok(label(h.tooltip('적용 시작일')).includes('최초 문서의 시작일'))
  assert.deepEqual(h.highlights.at(-1), [{ page: 1 }])
})
