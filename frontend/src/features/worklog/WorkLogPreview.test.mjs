import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const code = ts.transpileModule(readFileSync(new URL('./WorkLogPreview.tsx', import.meta.url), 'utf8'), {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
}).outputText
const props = () => ({ date: '2026-12-17', notes: '', digital: { schema_version: 1, sections: [] }, eventId: 1, version: 1, refreshKey: 0 })

function harness(initial = props()) {
  const slots = [], effects = [], timers = new Map(), calls = [], revoked = []
  let cursor = 0, timerId = 0, urlId = 0, current = initial
  const react = {
    useState(value) {
      const index = cursor++
      if (!(index in slots)) slots[index] = value
      return [slots[index], next => { slots[index] = next }]
    },
    useEffect(effect, deps) {
      const index = cursor++, previous = slots[index]
      if (previous && deps.every((value, i) => Object.is(value, previous.deps[i]))) return
      const next = { deps, cleanup: null }; slots[index] = next
      effects.push(() => { previous?.cleanup?.(); next.cleanup = effect() })
    },
  }
  const module = { exports: {} }
  new Function('require', 'module', 'exports', 'window', 'URL', code)(name => {
    if (name === 'react') return react
    if (name === './api') return { errorText: String, workLogPdf: (path, signal, init) => new Promise((resolve, reject) => {
      calls.push({ path, signal, init, resolve, reject })
    }) }
    return require(name)
  }, module, module.exports, {
    setTimeout(fn) { const id = ++timerId; timers.set(id, fn); return id },
    clearTimeout(id) { timers.delete(id) },
  }, { createObjectURL: () => `blob:${++urlId}`, revokeObjectURL: url => revoked.push(url) })
  function render(next = current) {
    current = next; cursor = 0
    const result = module.exports.default(current)
    effects.splice(0).forEach(fn => fn())
    return result
  }
  return {
    render, calls, revoked,
    tick() { const pending = [...timers.values()]; timers.clear(); pending.forEach(fn => fn()) },
    async settle() { for (let i = 0; i < 4; i++) await Promise.resolve(); return render() },
    dispose() { slots.forEach(slot => slot?.cleanup?.()); timers.clear() },
  }
}

function findIframe(tree) {
  if (!tree || typeof tree !== 'object') return undefined
  if (tree.type === 'iframe') return tree
  const children = tree.props?.children
  return (Array.isArray(children) ? children : [children]).map(findIframe).find(Boolean)
}

test('unchanged polling neither restarts an in-flight preview nor regenerates the displayed PDF', async t => {
  const initial = props(), h = harness(initial); t.after(() => h.dispose())
  h.render(); h.tick()
  for (let i = 0; i < 3; i++) { h.render(structuredClone(initial)); h.tick() }
  assert.equal(h.calls.length, 1)
  assert.equal(h.calls[0].signal.aborted, false)
  h.calls[0].resolve({})
  const url = findIframe(await h.settle()).props.src
  h.render(structuredClone(initial)); h.tick()
  assert.equal(h.calls.length, 1)
  assert.equal(findIframe(h.render()).props.src, url)
  assert.deepEqual(h.revoked, [])
})

test('content, dates, versions and explicit refresh still regenerate the preview', async t => {
  let value = props()
  const h = harness(value); t.after(() => h.dispose())
  h.render(); h.tick()
  for (const change of [
    { notes: '추가 비고' }, { digital: { schema_version: 1, sections: [{ key: 'references', rows: [] }] } },
    { eventId: 2 }, { version: 2 }, { refreshKey: 1 }, { date: '2026-12-18' },
  ]) {
    const previous = h.calls.at(-1)
    value = { ...value, ...change }
    h.render(value); h.tick()
    assert.equal(previous.signal.aborted, true)
    assert.notEqual(h.calls.at(-1), previous)
  }
  assert.equal(h.calls.length, 7)
  assert.equal(h.calls.at(-1).path, '/2026-12-18/preview')
  assert.deepEqual(JSON.parse(h.calls.at(-1).init.body), {
    notes: value.notes, digital: value.digital, expected_event_id: 2, expected_version: 2,
  })
  h.calls.at(-1).resolve({})
  const url = findIframe(await h.settle()).props.src
  h.calls[0].resolve({})
  assert.equal(findIframe(await h.settle()).props.src, url)
  h.dispose()
  assert.deepEqual(h.revoked, [url.split('#')[0]])
})
