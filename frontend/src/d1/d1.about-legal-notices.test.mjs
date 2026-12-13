/**
 * Settings → 「关于本软件」 legal-page regression: the historical
 * 「个人数据安全」 route/selectors/controls stay intact, the new legal page has
 * its own destination, and the two native disclosures bake the canonical root
 * LICENSE / THIRD_PARTY_NOTICES.md at compile time.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import * as vue from 'vue'
import { renderToString } from 'vue/server-renderer'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const frontendDir = path.resolve(d1Dir, '..', '..')
const repoDir = path.resolve(frontendDir, '..')
const componentFile = path.join(d1Dir, 'views', 'AboutLegalNotices.vue')

function read(file) {
  return fs.readFileSync(file, 'utf8')
}
function normalize(value) {
  return value.replace(/\r\n/g, '\n')
}
function decodeEntities(value) {
  const map = {
    amp: '&',
    lt: '<',
    gt: '>',
    quot: '"',
    '#39': "'",
    '#x27': "'",
  }
  return value.replace(/&(amp|lt|gt|quot|#39|#x27);/g, (_, key) => map[key])
}

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

const licenseText = normalize(read(path.join(repoDir, 'LICENSE')))
const thirdPartyText = normalize(read(path.join(repoDir, 'THIRD_PARTY_NOTICES.md')))
const settings = read(path.join(d1Dir, 'views', 'SettingsView.vue'))
const component = read(componentFile)

assert.match(licenseText, /^MIT License\n\nCopyright \(c\) 2026 ywyz/)
assert.match(licenseText, /THE SOFTWARE IS PROVIDED "AS IS"/)
assert.doesNotMatch(
  licenseText,
  /Copyright © 2026 ywyz/,
  'the canonical root MIT copyright line stays unmodified',
)
ok('root LICENSE remains the canonical, unmodified MIT text')

const aboutText = [
  '幼儿园信息管理系统',
  'Copyright © 2026 ywyz',
  '版权与许可',
  '本项目的原创代码和文档采用 MIT 许可证。你可以依照许可证使用、复制、修改和分发本软件。分发本软件的副本或实质性部分时，请保留版权声明和许可声明。第三方组件和资源适用各自的许可条款。教师录入的幼儿记录、照片及其他教学资料不属于本软件的开源许可范围。',
  '免责声明',
  '本软件按现状提供。在适用法律允许的范围内，作者和版权人不作任何明示或默示的保证，包括对适销性、特定用途适用性或不侵权的保证，也不对因使用本软件而产生的索赔、损害或其他责任承担责任。',
  '软件生成的教学建议和 AI 草稿可能出现错误或遗漏。请教师结合实际观察核对内容后再采用，并定期备份重要记录。',
]
for (const text of aboutText) {
  assert.ok(component.includes(text), `about notice includes: ${text.slice(0, 24)}`)
}

assert.match(component, /import licenseText from '\.\.\/\.\.\/\.\.\/\.\.\/LICENSE\?raw'/)
assert.match(
  component,
  /import thirdPartyNotices from '\.\.\/\.\.\/\.\.\/\.\.\/THIRD_PARTY_NOTICES\.md\?raw'/,
)
assert.doesNotMatch(component, /https?:\/\//, 'the About UI has no remote content request')
assert.match(component, /data-d1="settings-legal-notices"/)
assert.match(component, /<details class="legal-disclosure" data-d1="settings-legal-license">/)
assert.match(
  component,
  /<summary[^>]*>\s*MIT 许可证全文\s*<\/summary>/,
)
assert.match(component, /<details class="legal-disclosure" data-d1="settings-legal-third-party">/)
assert.match(
  component,
  /<summary[^>]*>\s*第三方组件与资源说明\s*<\/summary>/,
)
assert.match(component, /<pre class="legal-text" tabindex="0">\{\{ licenseText \}\}<\/pre>/)
assert.match(component, /<pre class="legal-text" tabindex="0">\{\{ thirdPartyNotices \}\}<\/pre>/)
ok('About component declares the exact notice and two offline disclosure controls')

function navButton(selector) {
  const start = settings.indexOf(`data-d1="${selector}"`)
  const end = settings.indexOf('</el-button>', start)
  assert.ok(start >= 0 && end > start, `settings nav has ${selector}`)
  return settings.slice(start, end)
}

const personalNav = navButton('settings-page-about')
assert.match(personalNav, /个人数据安全/)
assert.doesNotMatch(personalNav, /关于本软件/)
assert.match(personalNav, /activeSettingsPage === 'about' \? 'primary'/)
assert.match(personalNav, /activeSettingsPage === 'about'[\s\S]*kgm-page-nav-active|kgm-page-nav-active[\s\S]*activeSettingsPage === 'about'/)
assert.match(
  personalNav,
  /aria-current="activeSettingsPage === 'about' \? 'page' : undefined"/,
)
assert.match(personalNav, /setSettingsPage\('about'\)/)

const softwareNav = navButton('settings-page-software')
assert.match(softwareNav, /关于本软件/)
assert.doesNotMatch(softwareNav, /个人数据安全/)
assert.match(softwareNav, /activeSettingsPage === 'software' \? 'primary'/)
assert.match(softwareNav, /activeSettingsPage === 'software'[\s\S]*kgm-page-nav-active|kgm-page-nav-active[\s\S]*activeSettingsPage === 'software'/)
assert.match(
  softwareNav,
  /aria-current="activeSettingsPage === 'software' \? 'page' : undefined"/,
)
assert.match(softwareNav, /setSettingsPage\('software'\)/)
assert.ok(
  settings.indexOf('data-d1="settings-page-about"')
    < settings.indexOf('data-d1="settings-page-software"'),
  'the historical personal-data destination stays before the new legal destination',
)
const settingsPageType = settings.slice(
  settings.indexOf('type SettingsPage ='),
  settings.indexOf('type BackupSection ='),
)
for (const page of [
  'identity',
  'terms',
  'ai',
  'games',
  'backup',
  'update',
  'feedback',
  'about',
  'software',
]) {
  assert.match(
    settingsPageType,
    new RegExp(`'${page}'`),
    `SettingsPage keeps ${page}`,
  )
}

const personalStart = settings.indexOf(
  '<section v-show="activeSettingsPage === \'about\'"',
)
const softwareStart = settings.indexOf(
  '<section v-show="activeSettingsPage === \'software\'"',
)
const railStart = settings.indexOf('data-d1="settings-page-rail"', softwareStart)
assert.ok(personalStart >= 0 && softwareStart > personalStart && railStart > softwareStart)
const personalPage = settings.slice(personalStart, softwareStart)
const softwarePage = settings.slice(softwareStart, railStart)
assert.doesNotMatch(personalPage, /<AboutLegalNotices/)
for (const marker of [
  '使用偏好',
  '本机与在线数据边界',
  '删除本人所有数据，重新开始',
  '个人数据安全',
  '配置版本',
  'settings-desktop-preferences',
  'settings-data-boundary',
  'settings-start-over',
  'settings-group-about',
]) {
  assert.ok(personalPage.includes(marker), `existing personal-data content stays: ${marker}`)
}
assert.match(softwarePage, /v-show="activeSettingsPage === 'software'"/)
assert.match(softwarePage, /data-d1="settings-software-legal"/)
assert.match(softwarePage, /<AboutLegalNotices/)
assert.doesNotMatch(softwarePage, /settings-desktop-preferences|settings-start-over|settings-group-about/)
ok('personal-data keeps its old destination/selectors while a distinct legal page holds About')

const parsed = parse(component, { filename: componentFile })
assert.deepEqual(parsed.errors, [])
const descriptor = parsed.descriptor
const script = compileScript(descriptor, { id: 'AboutLegalNotices.vue' })
const template = compileTemplate({
  source: descriptor.template.content,
  filename: componentFile,
  id: 'AboutLegalNotices.vue',
  compilerOptions: {
    mode: 'function',
    bindingMetadata: script.bindings,
  },
})
assert.deepEqual(template.errors, [])
const render = new Function('Vue', template.code)(vue)
const scriptCode = ts.transpileModule(script.content, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
    esModuleInterop: true,
  },
  fileName: componentFile,
}).outputText
const module = { exports: {} }
vm.runInNewContext(
  scriptCode,
  {
    module,
    exports: module.exports,
    require: (spec) => {
      if (spec === 'vue') return vue
      if (spec === '../../../../LICENSE?raw') return licenseText
      if (spec === '../../../../THIRD_PARTY_NOTICES.md?raw') return thirdPartyText
      throw new Error(`unexpected import ${spec}`)
    },
    console,
  },
  { filename: componentFile },
)
const about = module.exports.default
about.render = render
const html = await renderToString(vue.createSSRApp(about))
const renderedText = normalize(decodeEntities(html))

assert.ok(renderedText.includes(licenseText), 'the complete MIT LICENSE is rendered offline')
assert.ok(
  renderedText.includes(thirdPartyText),
  'the complete THIRD_PARTY_NOTICES.md is rendered offline',
)
assert.match(html, /<summary[^>]*>\s*MIT 许可证全文\s*<\/summary>/)
assert.match(html, /<summary[^>]*>\s*第三方组件与资源说明\s*<\/summary>/)
assert.equal((html.match(/<details /g) ?? []).length, 2)
assert.equal((html.match(/<pre class="legal-text" tabindex="0">/g) ?? []).length, 2)
assert.match(html, /data-d1="settings-app-title"/)
assert.match(renderedText, /幼儿园信息管理系统/)
ok('compiled About component bakes both whole canonical files into native details')

const stableHtml = decodeEntities(
  await renderToString(
    vue.createSSRApp(about, { version: '1.0.3', channel: 'stable' }),
  ),
)
assert.match(stableHtml, /幼儿园信息管理系统 v1\.0\.3/)
assert.doesNotMatch(stableHtml, /（预览版）/)
const previewHtml = decodeEntities(
  await renderToString(
    vue.createSSRApp(about, {
      version: 'v1.0.4-test.20261212v1',
      channel: 'preview',
    }),
  ),
)
assert.match(
  previewHtml,
  /幼儿园信息管理系统（预览版） v1\.0\.4-test\.20261212v1/,
)
ok('About title shows the real installed version and marks previews only')

console.log(`about-legal-notices: ${passed} checks passed`)
