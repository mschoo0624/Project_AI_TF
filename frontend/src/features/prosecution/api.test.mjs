import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('./api.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
})
const sharedModule = { exports: {} }
new Function('module', 'exports', ts.transpileModule(readFileSync(new URL('../../shared/http.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText)(sharedModule, sharedModule.exports)

function loadApi(authenticatedFetch) {
  const module = { exports: {} }
  new Function('require', 'module', 'exports', outputText)(name => {
    if (name === '../../shared/http') return sharedModule.exports
    assert.equal(name, '../auth/auth')
    return { authenticatedFetch, apiBase: () => '/api' }
  }, module, module.exports)
  return module.exports
}

const complaintBytes = new Uint8Array([37, 80, 68, 70, 45, 49, 0, 255])
const cardBytes = new Uint8Array([37, 80, 68, 70, 45, 50, 128, 0])
const documents = () => [
  new Blob([complaintBytes], { type: 'application/pdf' }),
  [{ filename: '홍길동 편성카드.pdf', blob: new Blob([cardBytes], { type: 'application/pdf' }) },
    { filename: '통지서 수령증.png', blob: new Blob([new Uint8Array([0, 255])], { type: 'image/png' }) }],
]

test('bundle sends the existing PDFs once through authenticated multipart upload and preserves response bytes', async () => {
  const controller = new AbortController()
  const zipBytes = new Uint8Array([80, 75, 3, 4, 0, 255, 128])
  const requests = []
  const api = loadApi(async (url, init) => {
    requests.push(url)
    assert.equal(init.method, 'POST')
    assert.equal(init.signal, controller.signal)
    assert.equal(init.cache, 'no-store')
    assert.ok(init.body instanceof FormData)
    // The browser must supply the multipart boundary rather than a JSON header.
    assert.equal(new Headers(init.headers).get('Content-Type'), null)
    assert.deepEqual([...init.body.keys()], ['complaint', 'attachments', 'attachments'])
    for (const [file, filename, type, expected] of [
      [init.body.get('complaint'), 'prosecution.pdf', 'application/pdf', complaintBytes],
      [init.body.getAll('attachments')[0], '홍길동 편성카드.pdf', 'application/pdf', cardBytes],
      [init.body.getAll('attachments')[1], '통지서 수령증.png', 'image/png', new Uint8Array([0, 255])],
    ]) {
      assert.equal(file.name, filename)
      assert.equal(file.type, type)
      assert.deepEqual(new Uint8Array(await file.arrayBuffer()), expected)
    }
    return new Response(zipBytes, { headers: { 'Content-Type': 'application/zip' } })
  })
  const result = await api.prosecutionBundleRequest(...documents(), controller.signal)
  assert.deepEqual(requests, ['/api/prosecution-documents/download-bundle'])
  assert.deepEqual(new Uint8Array(await result.arrayBuffer()), zipBytes)
})

test('manual complaint without attachments can be downloaded alone', async () => {
  const api = loadApi(async (_url, init) => {
    assert.deepEqual([...init.body.keys()], ['complaint'])
    return new Response('zip-bytes', { headers: { 'Content-Type': 'application/zip' } })
  })
  await api.prosecutionBundleRequest(documents()[0], [], new AbortController().signal)
})

test('bundle rejects a successful response that is not a ZIP download', async t => {
  for (const type of ['text/html', 'application/json', 'application/pdf', null]) {
    await t.test(String(type), async () => {
      const api = loadApi(async () => new Response(new Uint8Array([1]), {
        headers: type ? { 'Content-Type': type } : {},
      }))
      await assert.rejects(api.prosecutionBundleRequest(...documents(), new AbortController().signal),
        /서버가 다운로드할 ZIP 파일을 반환하지 않았습니다/)
    })
  }
})

test('bundle rejects an empty ZIP response', async () => {
  const api = loadApi(async () => new Response(null, { headers: { 'Content-Type': 'application/zip' } }))
  await assert.rejects(api.prosecutionBundleRequest(...documents(), new AbortController().signal),
    /다운로드할 ZIP 파일이 비어 있습니다/)
})

test('bundle surfaces the server validation error', async () => {
  const api = loadApi(async () => Response.json({ detail: '예비군 편성카드 파일이 손상되었습니다.' }, { status: 422 }))
  await assert.rejects(api.prosecutionBundleRequest(...documents(), new AbortController().signal), {
    message: '예비군 편성카드 파일이 손상되었습니다. (HTTP 422)',
  })
})

test('bundle cancellation reaches the request and preserves the abort error', async () => {
  const controller = new AbortController()
  const abortError = new DOMException('Tab left', 'AbortError')
  const api = loadApi((_url, init) => new Promise((_resolve, reject) => {
    init.signal.addEventListener('abort', () => reject(abortError), { once: true })
  }))
  const result = api.prosecutionBundleRequest(...documents(), controller.signal)
  controller.abort()
  await assert.rejects(result, error => error === abortError)
})

test('bundle reports a network failure without disguising it as a ZIP response', async () => {
  const cause = new TypeError('Failed to fetch')
  const api = loadApi(async () => { throw cause })
  await assert.rejects(api.prosecutionBundleRequest(...documents(), new AbortController().signal), error => {
    assert.match(error.message, /서버에 연결할 수 없습니다/)
    assert.equal(error.cause, cause)
    return true
  })
})
