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
const parsed = parse(panel, { filename: panelFile })

const PROTECTED_TARGETS = ['本地数据库', '浏览器存储', '备份']
const SORTED_PROTECTED_TARGETS = [...PROTECTED_TARGETS].sort()
const REDEMPTION_ENCRYPTION_CLAUSE =
  '登录凭据由Windows当前用户DPAPI加密保存在本机'
const ALERT_ENCRYPTION_CLAUSE =
  '登录凭据由Windows当前用户加密保存在本机'
const ARCHIVE_CLAUSE = '按档案与服务地址分别保存'
const RESTORE_CLAUSE = '下次打开同一档案时只在服务端确认后恢复'

function compact(text) {
  return text.replace(/\s+/g, '')
}
function clausesOf(text) {
  return compact(text).split(/[。；，：！？;,:!?]+/).filter(Boolean)
}
function hasExactStorageNoWriteClause(text) {
  const targetClauses = clausesOf(text).filter((clause) =>
    PROTECTED_TARGETS.some((target) => clause.includes(target)),
  )
  if (targetClauses.length !== 1) return false
  const clause = targetClauses[0]
  if (!clause.startsWith('不写入')) return false
  const items = clause.slice('不写入'.length).split(/[、或]/).sort()
  return items.length === SORTED_PROTECTED_TARGETS.length
    && items.every((item, index) => item === SORTED_PROTECTED_TARGETS[index])
}
function collectStaticAlertTitles(node, titles = []) {
  if (!node || typeof node !== 'object') return titles
  if (node.tag === 'el-alert') {
    const title = (node.props || []).find(
      (prop) => prop.name === 'title' && typeof prop.value?.content === 'string',
    )
    if (title) titles.push(title.value.content)
  }
  for (const child of node.children || []) {
    collectStaticAlertTitles(child, titles)
  }
  return titles
}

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

const redeemBody = parsed.descriptor.scriptSetup?.content.match(
  /async\s+function\s+redeemWithCode\b[\s\S]*?\r?\n}/,
)?.[0] ?? ''
const successfulNotices = [
  ...redeemBody.matchAll(/noticeText\.value\s*=\s*(['"`])([\s\S]*?)\1/g),
]
  .map((match) => match[2])
  .filter((value) => value.trim() !== '')
check(
  successfulNotices.length === 1,
  'exactly one successful noticeText assignment is scoped to redeemWithCode',
)
const redemptionNotice = successfulNotices[0]

const alertTitles = collectStaticAlertTitles(parsed.descriptor.template.ast)
const storageAlertTitles = alertTitles.filter((title) =>
  PROTECTED_TARGETS.some((target) => compact(title).includes(target)),
)
check(
  storageAlertTitles.length === 1,
  'exactly one static el-alert title states the credential storage policy',
)
const securityAlertTitle = storageAlertTitles[0]

check(
  clausesOf(redemptionNotice).includes(REDEMPTION_ENCRYPTION_CLAUSE),
  'the redemption notice states affirmative Windows current-user DPAPI encryption',
)
check(
  hasExactStorageNoWriteClause(redemptionNotice),
  'the redemption notice has one 不写入 clause listing local database, browser storage and backups',
)
check(
  clausesOf(redemptionNotice).includes(ARCHIVE_CLAUSE),
  'the redemption notice isolates the saved credential by archive and service address',
)
check(
  clausesOf(redemptionNotice).includes(RESTORE_CLAUSE),
  'the redemption notice restores only after server confirmation',
)
check(
  clausesOf(securityAlertTitle).includes(ALERT_ENCRYPTION_CLAUSE),
  'the visible el-alert title states affirmative Windows current-user encryption',
)
check(
  hasExactStorageNoWriteClause(securityAlertTitle),
  'the visible el-alert title has one 不写入 clause listing local database, browser storage and backups',
)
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
