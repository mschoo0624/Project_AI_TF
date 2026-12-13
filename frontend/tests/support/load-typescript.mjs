import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import ts from 'typescript'

// Run the actual TS/TSX module with explicit mocks, without adding a browser runner.
export function loadTypescript(url, { extraExports = '', dependencies = {}, stubRelativeImports = false } = {}) {
  const require = createRequire(url)
  const source = readFileSync(url, 'utf8')
    .replace(/import\.meta\.env\.[A-Z_]+/g, 'undefined') + extraExports
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  })
  const module = { exports: {} }
  new Function('require', 'module', 'exports', outputText)(id => {
    if (Object.hasOwn(dependencies, id)) return dependencies[id]
    if (stubRelativeImports && id.startsWith('.')) return {}
    return require(id)
  }, module, module.exports)
  return module.exports
}
