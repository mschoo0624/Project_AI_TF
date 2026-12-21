import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const { outputText } = ts.transpileModule(readFileSync(new URL('./attachments.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
})
const helpers = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)
const item = (id, filename = '증거자료.pdf') => ({ id, filename, kind: 'manual', content_type: 'application/pdf', size: 3 })

const hookCode = ts.transpileModule(readFileSync(new URL('./useProsecutionAttachments.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText

class ProsecutionHttpError extends Error {
  constructor(message, status) { super(message); this.status = status }
}

function attachmentHarness(api) {
  const slots = []
  const cleanups = []
  let index = 0
  const react = {
    useState(initial) {
      const position = index++
      if (!(position in slots)) slots[position] = typeof initial === 'function' ? initial() : initial
      return [slots[position], value => { slots[position] = typeof value === 'function' ? value(slots[position]) : value }]
    },
    useRef(initial) {
      const position = index++
      if (!(position in slots)) slots[position] = { current: initial }
      return slots[position]
    },
    useCallback: callback => callback,
    useEffect(effect) {
      const position = index++
      if (!(position in slots)) { slots[position] = true; cleanups.push(effect()) }
    },
  }
  const module = { exports: {} }
  new Function('require', 'module', 'exports', hookCode)(name => {
    if (name === 'react') return react
    if (name === './attachments') return helpers
    if (name === './api') return { errorMessage: cause => cause.message, ProsecutionHttpError, ...api }
    throw new Error(`Unexpected module ${name}`)
  }, module, module.exports)
  return {
    render() { index = 0; return module.exports.default() },
    dispose() { cleanups.forEach(cleanup => cleanup?.()) },
  }
}

test('one formation card request is shared and its bytes are reused after remove and reattach', async () => {
  let calls = 0
  let resolve
  const request = new Promise(complete => { resolve = complete })
  const harness = attachmentHarness({ prosecutionPdfRequest: () => { calls += 1; return request } })
  let state = harness.render()
  const first = state.ensureFormationCard('test-person', '가상인원')
  const duplicate = state.ensureFormationCard('test-person', '가상인원')
  assert.equal(first, duplicate)
  const bytes = new Blob(['original-pdf'], { type: 'application/pdf' })
  resolve(bytes)
  await first
  state = harness.render()
  assert.equal(state.items.length, 1)
  assert.equal(state.dirty, true)
  assert.equal(state.busy, false)
  state.remove(state.items[0].id)
  await state.ensureFormationCard('test-person', '가상인원')
  state = harness.render()
  assert.equal(calls, 1)
  assert.equal(state.items[0].blob, bytes)
  harness.dispose()
})

test('late card completion cannot add evidence to a newly selected draft', async () => {
  let resolve
  let signal
  const harness = attachmentHarness({ prosecutionPdfRequest: (_path, init) => {
    signal = init.signal
    return new Promise(complete => { resolve = complete })
  } })
  const state = harness.render()
  const pending = state.ensureFormationCard('old-person', '이전인원')
  state.reset()
  assert.equal(signal.aborted, true)
  resolve(new Blob(['old-pdf'], { type: 'application/pdf' }))
  await pending
  assert.equal(harness.render().items.length, 0)
  assert.equal(harness.render().dirty, false)
  harness.dispose()
})

test('an intentionally removed automatic card stays removed when the preview is reopened', async () => {
  let calls = 0
  const harness = attachmentHarness({ prosecutionPdfRequest: async () => { calls += 1; return new Blob(['card']) } })
  await harness.render().ensureInitialFormationCard('person', '가상인원')
  const initial = harness.render()
  initial.remove(initial.items[0].id)
  await harness.render().ensureInitialFormationCard('person', '가상인원')
  assert.equal(harness.render().items.length, 0)
  assert.equal(calls, 1)
  await harness.render().ensureFormationCard('person', '가상인원')
  assert.equal(harness.render().items.length, 1)
  assert.equal(calls, 1)
  harness.dispose()
})

test('failed automatic generation allows explicit formation-card retry without duplicate rows', async () => {
  let calls = 0
  const harness = attachmentHarness({ prosecutionPdfRequest: async () => {
    if (++calls === 1) throw new Error('Temporary card failure')
    return new Blob(['retried-card'])
  } })
  await assert.rejects(harness.render().ensureInitialFormationCard('person', '가상인원'), /Temporary card failure/)
  assert.equal(harness.render().ready, true)
  await harness.render().ensureInitialFormationCard('person', '가상인원')
  assert.equal(calls, 1)
  await harness.render().ensureFormationCard('person', '가상인원')
  assert.equal(calls, 2)
  assert.equal(harness.render().items.length, 1)
  assert.equal(harness.render().error, '')
  harness.dispose()
})

test('reopened attachments download stored bytes for the bundle without generating a card', async () => {
  const bytes = new Blob(['stored-original'], { type: 'application/pdf' })
  const metadata = { ...item('stored-card', '저장된 편성카드.pdf'), kind: 'formation_card', size: bytes.size }
  const calls = []
  const harness = attachmentHarness({
    prosecutionRequest: async path => { calls.push(path); return [metadata] },
    prosecutionFileRequest: async path => { calls.push(path); return bytes },
    prosecutionPdfRequest: async () => { throw new Error('Stored evidence must not regenerate') },
  })
  await harness.render().open('saved-document')
  const state = harness.render()
  assert.equal(state.dirty, false)
  assert.equal(state.ready, true)
  const result = await state.blobsForBundle(new AbortController().signal)
  assert.equal(result[0].blob, bytes)
  assert.equal(result[0].filename, metadata.filename)
  assert.deepEqual(calls, ['/prosecution-documents/saved-document/attachments', '/prosecution-documents/saved-document/attachments/stored-card'])
  harness.dispose()
})

test('readFile reuses local uploads and generated cards without changing attachment state', async t => {
  const card = new Blob(['card'], { type: 'application/pdf' })
  const upload = new File(['image'], '사진.png', { type: 'image/png' })
  let cardCalls = 0
  const harness = attachmentHarness({
    prosecutionPdfRequest: async () => { cardCalls += 1; return card },
    prosecutionFileRequest: async () => { throw new Error('Local files must not be fetched') },
  }); t.after(() => harness.dispose())
  await harness.render().ensureFormationCard('person', '가상인원')
  harness.render().addFiles([upload])
  const before = harness.render()
  const signal = new AbortController().signal
  assert.equal(await before.readFile(before.items[0].id, signal), card)
  assert.equal(await before.readFile(before.items[1].id, signal), upload)
  const after = harness.render()
  assert.equal(cardCalls, 1)
  assert.equal(after.items, before.items)
  assert.equal(after.dirty, before.dirty)
  assert.equal(after.busy, false)
  assert.equal(after.error, '')
  assert.equal(after.downloadingId, '')
})

test('readFile caches saved original bytes for repeated viewing and bundle reads within one document session', async t => {
  const blobs = [new Blob(['first original']), new Blob(['reopened original'])]
  const calls = []
  const harness = attachmentHarness({
    prosecutionRequest: async () => [item('stored')],
    prosecutionFileRequest: async path => { calls.push(path); return blobs[calls.length - 1] },
  }); t.after(() => harness.dispose())
  await harness.render().open('document / 1')
  const before = harness.render()
  const signal = new AbortController().signal
  assert.equal(await before.readFile('stored', signal), blobs[0])
  assert.equal(await before.readFile('stored', signal), blobs[0])
  assert.equal((await before.blobsForBundle(signal))[0].blob, blobs[0])
  assert.deepEqual(calls, ['/prosecution-documents/document%20%2F%201/attachments/stored'])
  assert.equal(harness.render().items, before.items)
  assert.equal(harness.render().dirty, false)
  assert.equal(harness.render().ready, true)
  await harness.render().open('document / 1')
  assert.equal(await harness.render().readFile('stored', signal), blobs[1])
  assert.equal(calls.length, 2)
})

test('readFile aborts the request and rejects late original bytes when viewing ends', async t => {
  for (const ending of ['close', 'remove', 'reset', 'switch document', 'unmount']) await t.test(ending, async t => {
    let complete, requestSignal
    const harness = attachmentHarness({
      prosecutionRequest: async () => [item('stored')],
      prosecutionFileRequest: (_path, init) => {
        requestSignal = init.signal
        return new Promise(resolve => { complete = resolve })
      },
    }); t.after(() => harness.dispose())
    await harness.render().open('old-document')
    const external = new AbortController()
    const pending = harness.render().readFile('stored', external.signal)
    const rejected = assert.rejects(pending, { name: 'AbortError' })
    if (ending === 'close') external.abort()
    else if (ending === 'remove') harness.render().remove('stored')
    else if (ending === 'reset') harness.render().reset()
    else if (ending === 'switch document') await harness.render().open('new-document')
    else harness.dispose()
    assert.equal(requestSignal.aborted, true)
    complete(new Blob(['late original']))
    await rejected
    assert.equal(harness.render().error, '')
    if (ending === 'close' || ending === 'switch document') {
      const fresh = new Blob(['fresh original'])
      const retry = harness.render().readFile('stored', new AbortController().signal)
      complete(fresh)
      assert.equal(await retry, fresh)
    }
  })
})

test('removing one attachment cancels its readers without interrupting another attachment', async t => {
  const requests = new Map()
  const harness = attachmentHarness({
    prosecutionRequest: async () => [item('first'), item('second')],
    prosecutionFileRequest: (path, init) => new Promise(resolve => { requests.set(path.split('/').at(-1), { ...init, resolve }) }),
  }); t.after(() => harness.dispose())
  await harness.render().open('document')
  const signal = new AbortController().signal
  const first = harness.render().readFile('first', signal)
  const second = harness.render().readFile('second', signal)
  const rejected = assert.rejects(first, { name: 'AbortError' })
  harness.render().remove('first')
  assert.equal(requests.get('first').signal.aborted, true)
  assert.equal(requests.get('second').signal.aborted, false)
  requests.get('first').resolve(new Blob(['removed']))
  const kept = new Blob(['kept'])
  requests.get('second').resolve(kept)
  await rejected
  assert.equal(await second, kept)
})

test('readFile rejects missing files and aborted local reads without changing the draft', async t => {
  const harness = attachmentHarness({}); t.after(() => harness.dispose())
  harness.render().addFiles([new File(['local'], '증거.txt')])
  const state = harness.render()
  const external = new AbortController()
  external.abort()
  await assert.rejects(state.readFile(state.items[0].id, external.signal), { name: 'AbortError' })
  await assert.rejects(state.readFile('missing', new AbortController().signal), /첨부자료를 찾을 수 없습니다/)
  const pending = state.readFile(state.items[0].id, new AbortController().signal)
  state.remove(state.items[0].id)
  await assert.rejects(pending, { name: 'AbortError' })
  assert.equal(harness.render().error, '')
})

test('failed saved-file reads remain retryable and only successful bytes are reused', async t => {
  let attempts = 0
  const bytes = new Blob(['retry original'])
  const harness = attachmentHarness({
    prosecutionRequest: async () => [item('stored')],
    prosecutionFileRequest: async () => {
      if (++attempts === 1) throw new Error('Temporary file failure')
      return bytes
    },
  }); t.after(() => harness.dispose())
  await harness.render().open('document')
  const signal = new AbortController().signal
  await assert.rejects(harness.render().readFile('stored', signal), /Temporary file failure/)
  assert.equal(harness.render().error, '')
  assert.equal(harness.render().dirty, false)
  assert.equal(harness.render().ready, true)
  assert.equal(await harness.render().readFile('stored', signal), bytes)
  assert.equal(await harness.render().readFile('stored', signal), bytes)
  assert.equal(attempts, 2)
})

test('a saved deletion clears the cached server ID before the card is reattached', async () => {
  const requests = []
  let serverSequence = 0
  const harness = attachmentHarness({
    prosecutionPdfRequest: async () => new Blob(['card-bytes'], { type: 'application/pdf' }),
    prosecutionRequest: async (_path, init) => {
      requests.push(init.body)
      return { version: Number(init.body.get('version')) + 1, attachments: init.body.getAll('files').map(file => ({
        id: `server-${++serverSequence}`, filename: file.name, size: file.size, content_type: file.type, kind: 'formation_card',
      })) }
    },
  })
  await harness.render().ensureFormationCard('person', '이름')
  await harness.render().save('document', 1)
  let state = harness.render()
  assert.equal(state.dirty, false)
  state.remove(state.items[0].id)
  await harness.render().save('document', 2)
  await harness.render().ensureFormationCard('person', '이름')
  state = harness.render()
  assert.equal(state.items[0].persistedId, undefined)
  await state.save('document', 3)
  assert.deepEqual(JSON.parse(requests[2].get('keep_ids')), [])
  assert.equal(requests[2].getAll('files').length, 1)
  harness.dispose()
})

test('failed metadata loads keep save readiness disabled until retry succeeds', async () => {
  let attempts = 0
  const harness = attachmentHarness({ prosecutionRequest: async () => {
    if (++attempts === 1) throw new Error('Temporary metadata failure')
    return [item('stored')]
  } })
  await assert.rejects(harness.render().open('document'), /Temporary metadata failure/)
  assert.equal(harness.render().ready, false)
  assert.equal(harness.render().loadError, true)
  await harness.render().retryOpen()
  assert.equal(harness.render().ready, true)
  assert.equal(harness.render().items.length, 1)
  harness.dispose()
})

function lostResponseHarness({ fields = { name: '가상인원' }, version = 8, bytes = 'abc', metadataChange, finalVersion, error = new Error('Lost response') } = {}) {
  let metadata = []
  const requests = []
  let documentReads = 0
  const harness = attachmentHarness({
    prosecutionRequest: async (path, init = {}) => {
      requests.push({ path, method: init.method ?? 'GET' })
      if (init.method === 'PUT') {
        metadata = init.body.getAll('files').map((file, index) => ({
          id: `persisted-${index}`, filename: file.name, kind: 'manual', content_type: file.type, size: file.size,
        }))
        if (metadataChange) metadata = metadataChange(metadata)
        throw error
      }
      if (path.endsWith('/attachments')) return metadata
      documentReads += 1
      return { fields, version: documentReads > 1 && finalVersion !== undefined ? finalVersion : version }
    },
    prosecutionFileRequest: async path => { requests.push({ path, method: 'FILE' }); return new Blob([bytes]) },
  })
  harness.render().addFiles([new File(['abc'], '증거.txt', { type: 'text/plain' })])
  return { harness, requests, error }
}

test('lost attachment-save response recovers only after exact body, version, metadata and all bytes match', async () => {
  const { harness, requests } = lostResponseHarness()
  const result = await harness.render().save('document', 7, { name: '가상인원' })
  assert.equal(result.version, 8)
  assert.equal(harness.render().dirty, false)
  assert.equal(harness.render().items[0].persistedId, 'persisted-0')
  assert.equal(harness.render().error, '')
  assert.equal(requests.filter(request => request.path === '/prosecution-documents/document').length, 2)
  assert.equal(requests.filter(request => request.method === 'FILE').length, 1)
  assert.equal(requests.filter(request => request.method === 'PUT').length, 1)
  harness.dispose()
})

test('same-size different bytes, changed body, version, metadata or concurrent edits cannot recover another save', async t => {
  for (const [name, options] of [
    ['different bytes', { bytes: 'xyz' }],
    ['changed body', { fields: { name: '다른인원' } }],
    ['additional body field', { fields: { name: '가상인원', unexpected: 'changed' } }],
    ['wrong version', { version: 9 }],
    ['different filename', { metadataChange: values => values.map(value => ({ ...value, filename: '다른파일.txt' })) }],
    ['different kind', { metadataChange: values => values.map(value => ({ ...value, kind: 'formation_card' })) }],
    ['extra attachment', { metadataChange: values => [...values, { ...values[0], id: 'extra' }] }],
    ['concurrent edit while reading bytes', { finalVersion: 9 }],
  ]) {
    await t.test(name, async () => {
      const { harness, error } = lostResponseHarness(options)
      const local = harness.render().items[0]
      await assert.rejects(harness.render().save('document', 7, { name: '가상인원' }), cause => cause === error)
      const state = harness.render()
      assert.equal(state.dirty, true)
      assert.equal(state.items[0].blob, local.blob)
      assert.equal(state.items[0].persistedId, undefined)
      assert.equal(state.error, error.message)
      harness.dispose()
    })
  }
})

test('definitive HTTP 4xx errors and calls without an expected body never attempt recovery', async t => {
  for (const [name, error, expectedFields] of [
    ['conflict', new ProsecutionHttpError('Concurrent edit', 409), { name: '가상인원' }],
    ['validation', new ProsecutionHttpError('Invalid attachment', 422), { name: '가상인원' }],
    ['no expected body', new Error('Lost response'), undefined],
  ]) {
    await t.test(name, async () => {
      const { harness, requests } = lostResponseHarness({ error })
      await assert.rejects(harness.render().save('document', 7, expectedFields), cause => cause === error)
      assert.equal(requests.length, 1)
      assert.equal(harness.render().dirty, true)
      harness.dispose()
    })
  }
})

test('a 5xx response can recover a committed attachment save through the same complete verification', async () => {
  const { harness } = lostResponseHarness({ error: new ProsecutionHttpError('Server failed after commit', 500) })
  assert.equal((await harness.render().save('document', 7, { name: '가상인원' })).version, 8)
  assert.equal(harness.render().dirty, false)
  harness.dispose()
})

test('recovery verifies retained original bytes fetched before PUT, not just newly added files', async () => {
  const existing = { id: 'existing', filename: '이전.txt', kind: 'manual', content_type: 'text/plain', size: 3 }
  const added = { id: 'added', filename: '추가.txt', kind: 'manual', content_type: 'text/plain', size: 3 }
  let submitted = false
  let originalReads = 0
  const failure = new Error('Lost response')
  const harness = attachmentHarness({
    prosecutionRequest: async (path, init = {}) => {
      if (init.method === 'PUT') { submitted = true; throw failure }
      if (path.endsWith('/attachments')) return submitted ? [existing, added] : [existing]
      return { version: 8, fields: { name: '가상인원' } }
    },
    prosecutionFileRequest: async path => {
      if (path.endsWith('/existing')) {
        originalReads += 1
        return new Blob([submitted ? 'xyz' : 'abc'])
      }
      return new Blob(['def'])
    },
  })
  await harness.render().open('document')
  harness.render().addFiles([new File(['def'], '추가.txt', { type: 'text/plain' })])
  await assert.rejects(harness.render().save('document', 7, { name: '가상인원' }), cause => cause === failure)
  assert.equal(originalReads, 2)
  assert.equal(harness.render().dirty, true)
  assert.equal(harness.render().items.length, 2)
  harness.dispose()
})
