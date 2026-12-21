import test from 'node:test'
import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const testDir = path.dirname(fileURLToPath(import.meta.url))
const frontendDir = path.resolve(testDir, '../../frontend')

function readFrontend(relativePath) {
  return readFileSync(path.join(frontendDir, relativePath), 'utf8')
}

function walkFiles(dir) {
  const results = []
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) results.push(...walkFiles(full))
    else if (/\.(ts|vue|css)$/.test(entry.name)) results.push(full)
  }
  return results
}

test('Vite 配置仅保留独立回环 strictPort，不使用 P1 端口或任何代理', () => {
  const config = readFrontend('vite.config.ts')
  assert.equal(config.includes('5178'), false)
  assert.equal(config.includes('8018'), false)
  assert.equal(config.includes('proxy'), false)
  assert.equal(config.includes('http://'), false)
  assert.equal(config.includes("target:"), false)
  assert.match(config, /host:\s*'127\.0\.0\.1'/)
  assert.equal((config.match(/port:\s*5180/g) || []).length, 2)
  assert.equal((config.match(/strictPort:\s*true/g) || []).length, 2)
})

test('index.html 不包含硬编码园所/班级，标题与描述明确隔离试用', () => {
  const html = readFrontend('index.html')
  for (const banned of ['向日葵', '中一班', '林老师', '陈老师']) {
    assert.equal(html.includes(banned), false, `index.html 不应包含 ${banned}`)
  }
  assert.match(html, /<title>[^<]*隔离试用[^<]*<\/title>/)
  const description = /<meta\s+name="description"\s+content="([^"]+)"/.exec(html)
  assert.ok(description)
  assert.match(description[1], /模拟数据/)
  assert.match(description[1], /隔离试用/)
  assert.match(description[1], /真实信息|正式凭据/)
})

test('前端源码不含旧身份、固定周次/园所/班级、P1 端口或持久存储与日志', () => {
  const files = walkFiles(path.join(frontendDir, 'src'))
  assert.ok(files.length > 20)
  const banned = [
    '向日葵',
    '中一班',
    '林老师',
    '陈老师',
    '2026-12-21',
    '2026-12-25',
    'sun-1',
    'autumn-26',
    '5178',
    '8018',
    '本机模拟',
    '选择你的身份',
    '切换身份',
    'localStorage',
    'sessionStorage',
    'console.',
    'Authorization',
    'Bearer ',
  ]
  for (const file of files) {
    const content = readFileSync(file, 'utf8')
    for (const word of banned) {
      assert.equal(content.includes(word), false, `${path.basename(file)} 不应包含 ${word}`)
    }
  }
})

test('登录页文案精简且不重复：突出测试码输入与进入按钮，只用模拟数据并禁止正式凭据', () => {
  const vue = readFrontend('src/components/LoginScreen.vue')
  assert.equal((vue.match(/隔离试用 · 仅使用模拟数据/g) || []).length, 1)
  for (const banned of ['合成身份', '联调', '同源服务', '合成数据', '部署方']) {
    assert.equal(vue.includes(banned), false, `登录页不应包含技术词 ${banned}`)
  }
  assert.match(vue, /隔离试用 · 仅使用模拟数据/)
  assert.match(vue, /禁止填写真实信息或正式凭据/)
  assert.match(vue, /测试码 \/ 恢复码/)
  assert.match(vue, /进入共享周计划/)
  assert.match(vue, /@submit\.prevent="submit"/)
  assert.match(vue, /@media \(max-width: 760px\)/)
  const mobileChunk = vue.slice(vue.indexOf('@media (max-width: 760px)'))
  assert.match(mobileChunk, /\.intro-art,\s*\n\s*\.intro-brand,\s*\n\s*\.intro-desc-secondary \{\s*\n\s*display: none;/)
  assert.match(mobileChunk, /\.panel-head \{\s*\n\s*display: none;/)
  assert.match(mobileChunk, /\.login-page \{[^}]*align-items: flex-start;/)
})

test('选班页使用教师用语且同一隔离/绑定提示只出现一次', () => {
  const vue = readFrontend('src/components/ClassBindingScreen.vue')
  assert.equal((vue.match(/隔离试用 · 仅使用模拟数据/g) || []).length, 1)
  assert.equal((vue.match(/不能更换/g) || []).length, 1)
  for (const banned of ['合成数据', '合成身份', '联调', '同源服务', '部署方', '换班', '升班', 'bind-hint']) {
    assert.equal(vue.includes(banned), false, `选班页不应包含 ${banned}`)
  }
  assert.match(vue, /确认并进入/)
  assert.match(vue, /请联系园所管理员/)
})

test('退出与恢复核验界面挂载：旧内容在注销/核验期间被遮挡，失败提供重试', () => {
  const app = readFrontend('src/App.vue')
  assert.match(app, /LogoutScreen/)
  assert.match(app, /state\.logoutState !== 'idle'/)
  assert.match(app, /state\.revalidating/)
  assert.match(app, /state\.revalidateError/)
  assert.match(app, /addEventListener\('pageshow', onPageShow\)/)
  assert.match(app, /event\.persisted/)
  assert.match(app, /controller\.revalidateSession\(\)/)
  assert.match(app, /controller\.retryLogout\(\)/)
  assert.match(app, /controller\.retryRevalidate\(\)/)

  const logout = readFrontend('src/components/LogoutScreen.vue')
  assert.match(logout, /正在退出登录/)
  assert.match(logout, /退出尚未确认/)
  assert.match(logout, /本机可能仍处于登录状态/)
  assert.match(logout, /重试退出/)
})

test('计划页窄屏：周次显示简短周号不截断，完整日期保留在下方，压缩首屏仍可操作', () => {
  const vue = readFrontend('src/components/PlanScreen.vue')
  assert.match(vue, /label: `第\$\{index \+ 1\}周`/)
  assert.equal(vue.includes('label: `第${index + 1}周 ·'), false)
  assert.match(vue, /<select[\s\S]*?aria-label="选择周次"[\s\S]*?<option v-for="opt in weekOptions"/)
  assert.match(vue, /<span>\{\{ range \}\}<\/span>/)
  assert.match(vue, /隔离试用 · 仅使用模拟数据，请勿填写真实信息。/)
  assert.match(vue, /保存后搭班老师需主动刷新（无实时推送）。/)
  assert.match(vue, /教师：\{\{ teacherName \}\}/)

  const mobile = vue.slice(vue.indexOf('@media (max-width: 720px)'))
  assert.ok(mobile.length > 0)
  assert.match(mobile, /\.plan-main \{\s*\n\s*padding: 10px 14px 20px;/)
  assert.match(mobile, /\.week-heading \{\s*\n\s*margin-bottom: 8px;/)
  assert.match(
    mobile,
    /\.heading-row \{\s*\n\s*flex-direction: row;\s*\n\s*flex-wrap: nowrap;\s*\n\s*align-items: center;[\s\S]*?margin-top: 2px;/,
  )
  assert.match(mobile, /\.week-title \{\s*\n\s*flex: 1 1 auto;[\s\S]*?font-size: 20px;/)
  assert.match(mobile, /\.seg-btn \{\s*\n\s*flex: none;\s*\n\s*min-height: 44px;/)
  assert.match(mobile, /\.control-label \{\s*\n\s*display: none;/)
  assert.match(mobile, /\.control-select \{\s*\n\s*height: 46px;\s*\n\s*font-size: 16px;/)
  assert.match(mobile, /\.week-stepper \.step-btn \{\s*\n\s*width: 46px;\s*\n\s*height: 46px;/)
  assert.match(mobile, /\.heading-meta \{\s*\n\s*margin-top: 6px;\s*\n\s*font-size: 12px;/)
  assert.match(
    mobile,
    /\.sim-note \{\s*\n\s*margin-top: 4px;\s*\n\s*font-size: 11\.5px;\s*\n\s*line-height: 1\.5;/,
  )
})
