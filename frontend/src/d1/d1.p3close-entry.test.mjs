import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import ts from 'typescript'

const read = name => readFileSync(new URL(name, import.meta.url), 'utf8')
const compile = source => ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText
const view = read('./views/SettingsView.vue')
const start = view.match(/async function startOver\(\): Promise<void> \{[\s\S]*?\r?\n\}/)[0]

for (const [status, code] of [
  [409, 'GARDEN_LINKED'],
  [503, 'GARDEN_PROTECTION_UNAVAILABLE'],
  [409, 'GARDEN_GENERATION_MISMATCH'],
]) {
  test(`settings keeps the current archive on ${code}`, async () => {
    const calls = []
    const message = `${code}：本机数据未删除，请联系园方管理员。`
    const context = vm.createContext({
      exports: {},
      fetch: async (path, options) => {
        calls.push([path, options.method, JSON.parse(options.body)])
        return { ok: false, status, json: async () => ({ error: { code, message } }) }
      },
      props: { frozen: false, reloadContext: () => calls.push('reload') },
      ElMessageBox: { confirm: async () => {} },
      ElMessage: { success: () => calls.push('success') },
      resetError: { value: '' }, resetBusy: { value: false },
      newRequestId: () => 'synthetic',
    })
    vm.runInContext(compile(read('./client.ts')), context)
    Object.assign(context, context.exports)
    vm.runInContext(compile(start), context)
    await context.startOver()
    assert.deepEqual(calls, [['/api/local/reset-self', 'POST', { confirm: true, request_id: 'synthetic' }]])
    assert.equal(context.resetBusy.value, false)
    assert.equal(context.resetError.value, message)
    assert.match(view, /:title="resetError"/)
  })
}
