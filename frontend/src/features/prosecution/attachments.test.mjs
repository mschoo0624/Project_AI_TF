import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const { outputText } = ts.transpileModule(readFileSync(new URL('./attachments.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
})
const helpers = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)
const { attachmentFilename, attachmentLimitError, attachmentSaveBody, attachmentSignature, reconcileAttachments } = helpers
const mib = 1024 * 1024
const item = (id, filename = '증거자료.pdf') => ({ id, filename, kind: 'manual', content_type: 'application/pdf', size: 3 })

test('attachment batches reject excess count, individual size, total size and empty files atomically', () => {
  assert.match(attachmentLimitError(Array.from({ length: 20 }, () => ({ size: 1 })), [{ filename: '증거', size: 1 }]), /20개/)
  assert.match(attachmentLimitError([], [{ filename: '큰 파일', size: 10 * mib + 1 }]), /큰 파일.*10 MiB/)
  assert.match(attachmentLimitError([{ size: 45 * mib }], [{ filename: '추가', size: 6 * mib }]), /50 MiB/)
  assert.match(attachmentLimitError([], [{ filename: '빈 파일', size: 0 }]), /빈 파일.*비어/)
  assert.equal(attachmentLimitError([{ size: 40 * mib }], [{ filename: '경계값', size: 10 * mib }]), '')
})

test('saved metadata is retained while manual and formation-card files preserve their original bytes', async () => {
  const manual = { ...item('local-1', '사진.png'), content_type: 'image/png', blob: new Blob([new Uint8Array([0, 255, 9])], { type: 'image/png' }) }
  const card = { ...item('local-2', '편성카드.pdf'), kind: 'formation_card', blob: new Blob([new Uint8Array([37, 80, 68])], { type: 'application/pdf' }) }
  const body = attachmentSaveBody([{ ...item('saved-row'), persistedId: 'stored-id' }, manual, card], 7)
  assert.equal(body.get('version'), '7')
  assert.deepEqual(JSON.parse(body.get('keep_ids')), ['stored-id'])
  assert.deepEqual(JSON.parse(body.get('kinds')), ['manual', 'formation_card'])
  const files = body.getAll('files')
  assert.deepEqual(files.map(file => file.name), ['사진.png', '편성카드.pdf'])
  assert.deepEqual(new Uint8Array(await files[0].arrayBuffer()), new Uint8Array([0, 255, 9]))
  assert.deepEqual(new Uint8Array(await files[1].arrayBuffer()), new Uint8Array([37, 80, 68]))
})

test('save reconciliation handles duplicate filenames and keeps local blobs and person card identity', () => {
  const first = { ...item('local-a'), blob: new Blob(['one']) }
  const second = { ...item('local-b'), blob: new Blob(['two']), personId: 'test-person' }
  const saved = [item('server-a'), item('server-b')]
  const result = reconcileAttachments([first, second], saved)
  assert.deepEqual(result.map(value => value.persistedId), ['server-a', 'server-b'])
  assert.deepEqual(result.map(value => value.id), ['local-a', 'local-b'])
  assert.equal(result[0].blob, first.blob)
  assert.equal(result[1].blob, second.blob)
  assert.equal(result[1].personId, 'test-person')
  assert.equal(attachmentSignature(result), '["server-a","server-b"]')
  assert.notEqual(attachmentSignature(result.slice(1)), attachmentSignature(result))
  const retained = { ...item('existing-row'), persistedId: 'server-a' }
  const reordered = reconcileAttachments([first, retained], saved)
  assert.deepEqual(reordered.map(value => value.persistedId), ['server-b', 'server-a'])
})

test('missing local content and mismatched saved metadata fail without silently losing attachments', () => {
  assert.throws(() => attachmentSaveBody([item('local')], 1), /파일을 찾을 수 없습니다/)
  assert.throws(() => reconcileAttachments([item('local')], []), /목록이 일치하지 않습니다/)
})

test('download filenames remove paths, sanitize unsafe characters and keep extensions in long names', () => {
  assert.equal(attachmentFilename('C:\\fakepath\\통지서.png'), '통지서.png')
  assert.equal(attachmentFilename('../경로/첨부\u0000자료.pdf'), '첨부_자료.pdf')
  assert.equal(attachmentFilename('자료:사본?.pdf'), '자료_사본_.pdf')
  assert.equal(attachmentFilename(`${'가'.repeat(210)}.pdf`), `${'가'.repeat(196)}.pdf`)
  assert.equal(attachmentFilename(''), '첨부자료')
})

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
