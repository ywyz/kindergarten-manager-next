/**
 * Remembered collaboration sign-in: page copy and contract checks only.
 *
 * No network, browser storage or real account is involved.  The page must not
 * claim the bearer is never stored now that a successful connect seals it under
 * Windows DPAPI for the same archive, and it must not imply a plaintext copy
 * lives in SQLite or browser storage.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const panelFile = path.join(d1Dir, 'views', 'CollaborationPanel.vue')
const apiFile = path.join(d1Dir, 'collaboration.ts')
const panel = fs.readFileSync(panelFile, 'utf8')
const api = fs.readFileSync(apiFile, 'utf8')

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}
function check(condition, name) {
  assert.ok(condition, name)
  ok(name)
}

{
  const parsed = parse(panel, { filename: panelFile })
  assert.deepEqual(parsed.errors, [], 'CollaborationPanel parses')
  const script = compileScript(parsed.descriptor, { id: 'collaboration-remembered' })
  const template = compileTemplate({
    source: parsed.descriptor.template.content,
    filename: panelFile,
    id: 'collaboration-remembered',
    compilerOptions: { mode: 'function', bindingMetadata: script.bindings },
  })
  assert.deepEqual(template.errors, [], 'CollaborationPanel template compiles')
  ok('panel still parses and compiles')
}

check(/Windows 当前用户加密保存/.test(panel),
  'the redeem notice states the credential is sealed for this Windows user')
check(/不写入本地数据库和浏览器存储/.test(panel),
  'the notice still tells the teacher no database/browser copy exists')
check(!/不写入本地数据库或浏览器存储/.test(panel),
  'the old claim that nothing at all is stored is gone')
check(!/localStorage|sessionStorage/.test(panel),
  'no browser storage is used for the collaboration credential')
check(/status\.message \|\|/.test(panel),
  'an offline remembered sign-in keeps its explanatory status message')
check(
  /export interface CollaborationStatus \{[\s\S]*?message: string \| null/.test(api),
  'status still carries a display-safe message',
)
check(
  !/remembered_token|bearer_token|access_token:/.test(api),
  'the local client never models a bearer field',
)

console.log(`\n${passed} checks passed`)
