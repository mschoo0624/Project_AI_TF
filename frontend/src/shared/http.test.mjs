import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const code = ts.transpileModule(readFileSync(new URL('./http.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const { HttpError, readErrorDetail, jsonRequest } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)

test('shared error parsing preserves server detail and tolerates empty or proxy responses', async () => {
  const validation = [{ loc: ['body', 'name'], msg: '필수 항목입니다.' }]
  assert.equal(await readErrorDetail(Response.json({ detail: '충돌' })), '충돌')
  assert.deepEqual(await readErrorDetail(Response.json({ detail: validation })), validation)
  for (const response of [new Response('<html>proxy</html>'), new Response(null), Response.json(null), Response.json({})]) {
    assert.equal(await readErrorDetail(response), null)
  }
})

test('HTTP status survives feature-specific subclasses and JSON bodies preserve intentional blanks', () => {
  class FeatureError extends HttpError {}
  const error = new FeatureError('수정 충돌', 409)
  assert.ok(error instanceof Error)
  assert.ok(error instanceof FeatureError)
  assert.equal(error.status, 409)
  assert.equal(error.message, '수정 충돌')
  const request = jsonRequest('PUT', { name: '', hours: 0, check: false, note: null })
  assert.equal(request.method, 'PUT')
  assert.equal(new Headers(request.headers).get('Content-Type'), 'application/json')
  assert.deepEqual(JSON.parse(request.body), { name: '', hours: 0, check: false, note: null })
})
