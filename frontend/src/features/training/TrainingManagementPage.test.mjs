import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
function load(path, extraExports = '', dependencies = {}) {
  const source = readFileSync(new URL(path, import.meta.url), 'utf8') + extraExports
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  })
  const module = { exports: {} }
  new Function('require', 'module', 'exports', outputText)(id =>
    dependencies[id] ?? (id.startsWith('.') ? {} : require(id)), module, module.exports)
  return module.exports
}
const rounds = load('./trainingRounds.ts')
const { toEvent } = load('../unit/useTrainingEvents.ts', '\nexport { toEvent }', {
  '../training/trainingRounds': rounds,
})

function nodes(node) {
  if (Array.isArray(node)) return node.flatMap(nodes)
  return node && typeof node === 'object' ? [node, ...nodes(node.props?.children)] : []
}
function text(node) {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(text).join('')
  return text(node?.props?.children ?? '')
}
function formHarness(trainingType) {
  let cursor = 0
  const state = [], requests = [], saved = []
  const { ScheduleFormModal, scheduleTypeLabel } = load('./TrainingManagementPage.tsx',
    '\nexport { ScheduleFormModal, scheduleTypeLabel }', {
      react: {
        ...require('react'),
        useState(initial) {
          const index = cursor++
          if (!(index in state)) state[index] = typeof initial === 'function' ? initial() : initial
          return [state[index], value => { state[index] = typeof value === 'function' ? value(state[index]) : value }]
        },
      },
      './trainingRounds': rounds,
      '../auth/auth': {
        apiBase: () => '',
        authenticatedFetch: async (url, options) => {
          requests.push({ url, ...options, body: JSON.parse(options.body) })
          return { ok: true }
        },
      },
    })
  const schedule = { id: 12, title: '보충훈련', training_type: trainingType, service_year: 3,
    training_round: rounds.hasTrainingRounds(trainingType) ? 3 : 1, version: 2,
    status: 'scheduled', sessions: [{ day_number: 1, session_date: '2027-02-10', credited_hours: 8 }] }
  return {
    requests, saved, schedule,
    label: () => scheduleTypeLabel(schedule),
    render() {
      cursor = 0
      return ScheduleFormModal({ schedule, canWrite: true, onClose() {}, onSaved: message => saved.push(message) })
    },
  }
}

for (const type of ['동원훈련Ⅱ형', '기본훈련', '작계훈련(전·후반기)', '학생예비군']) {
  test(`${type} preserves its round and submits the chosen supplementary round`, async () => {
    const harness = formHarness(type)
    const roundLabel = nodes(harness.render()).find(node => node.type === 'label' && text(node).startsWith('훈련 차수'))
    assert.ok(roundLabel, 'The form must expose the training round')
    const select = nodes(roundLabel).find(node => node.type === 'select')
    assert.equal(select.props.value, 3)
    select.props.onChange({ target: { value: '2' } })
    const form = nodes(harness.render()).find(node => node.type === 'form')
    form.props.onSubmit({ preventDefault() {} })
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(harness.requests.length, 1)
    assert.equal(harness.requests[0].body.training_round, 2)
    assert.equal(harness.requests[0].body.training_type, type)
    assert.equal(harness.saved.length, 1)
    assert.match(harness.label(), /3차$/)
    assert.match(toEvent(harness.schedule).typeLabel, /3차$/)
  })
}

test('Type I has no supplementary-round selector and submits first round', async () => {
  const harness = formHarness('동원훈련Ⅰ형')
  const tree = harness.render()
  assert.equal(nodes(tree).some(node => node.type === 'label' && text(node).startsWith('훈련 차수')), false)
  nodes(tree).find(node => node.type === 'form').props.onSubmit({ preventDefault() {} })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(harness.requests[0].body.training_round, 1)
  assert.doesNotMatch(harness.label(), / · \d차$/)
  assert.doesNotMatch(toEvent(harness.schedule).typeLabel, / · \d차$/)
})
