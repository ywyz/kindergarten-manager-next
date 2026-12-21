/**
 * 2026-11-28 inline AI progress contract.
 *
 * The teacher pages must report generation stages in a fixed lower-right card,
 * never open a progress/candidate modal on click, and implement exactly one
 * automatic retry followed by a teacher-confirmed manual retry. Provider
 * reasoning is shown only when the module supplies the provider-returned
 * displayable snapshot; it is escaped plain text, never hidden
 * chain-of-thought and never requested or fabricated by the UI.
 *
 * No network, database, real credential or provider call is involved.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import * as vue from 'vue'
import { mountSetup } from './test-support/vue-lifecycle.mjs'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(d1Dir, '..', '..', '..')
const read = (file) => fs.readFileSync(file, 'utf8')
const progressFile = path.join(d1Dir, 'ai-progress.ts')
const inlineFile = path.join(d1Dir, 'ai-inline-progress.vue')

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

function loadProgress() {
  const source = read(progressFile)
  const js = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const module = { exports: {} }
  vm.runInNewContext(js, {
    module,
    exports: module.exports,
    require: () => ({}),
    console,
    Date,
    Math,
  })
  return module.exports
}

/**
 * Execute the real SFC script so helper behavior (positive text, stale
 * suppression, absent/expired and truncation states) is pinned, not just the
 * source text. No DOM and no network are involved.
 */
function loadSfcComponent(file, id, requireStub) {
  const source = read(file)
  const descriptor = parse(source, { filename: file }).descriptor
  const compiled = compileScript(descriptor, { id, inlineTemplate: false }).content
  const js = ts.transpileModule(compiled, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
    fileName: file,
  }).outputText
  const module = { exports: {} }
  vm.runInNewContext(js, {
    module,
    exports: module.exports,
    require: requireStub,
    console,
    Date,
    JSON,
    Math,
    Promise,
    Set,
    Map,
    Object,
    Array,
    String,
    Boolean,
    setTimeout,
    clearTimeout,
  }, { filename: file })
  return module.exports.default
}

/**
 * Mount the real template with a tiny in-memory renderer. The dialog uses
 * slots, which cannot run outside a component instance; this keeps the test
 * DOM-free while exercising the actual slot content.
 */
function renderSfcHost(file, id, component, props) {
  const source = read(file)
  const descriptor = parse(source, { filename: file }).descriptor
  const script = compileScript(descriptor, { id })
  const template = compileTemplate({
    source: descriptor.template.content,
    filename: file,
    id,
    compilerOptions: { mode: 'function', bindingMetadata: script.bindings },
  })
  assert.deepEqual(template.errors, [], `${path.basename(file)} template compiles`)
  const render = new Function('Vue', template.code)(vue)
  const makeNode = (type) => ({ type, props: {}, children: [], parent: null })
  const host = {
    patchProp(el, key, _prev, next) { el.props[key] = next },
    insert(child, parent, anchor) {
      child.parent = parent
      if (anchor) {
        const index = parent.children.indexOf(anchor)
        parent.children.splice(index < 0 ? parent.children.length : index, 0, child)
      } else {
        parent.children.push(child)
      }
    },
    remove(child) {
      const parent = child.parent
      if (!parent) return
      const index = parent.children.indexOf(child)
      if (index >= 0) parent.children.splice(index, 1)
      child.parent = null
    },
    createElement(type) { return makeNode(type) },
    createText(text) {
      const node = makeNode('#text')
      node.text = text
      return node
    },
    createComment(text) {
      const node = makeNode('#comment')
      node.text = text
      return node
    },
    setText(node, text) { node.text = text },
    setElementText(node, text) {
      node.children = [{ ...makeNode('#text'), text, parent: node }]
    },
    parentNode(node) { return node.parent ?? null },
    nextSibling(node) {
      const parent = node.parent
      if (!parent) return null
      return parent.children[parent.children.indexOf(node) + 1] ?? null
    },
    querySelector() { return null },
    setScopeId() {},
    cloneNode(node, _deep) {
      return {
        ...node,
        props: { ...node.props },
        children: node.children.map((child) => host.cloneNode(child, true)),
      }
    },
    insertStaticContent() { return [null, null] },
  }
  const renderer = vue.createRenderer(host)
  const slotOnly = {
    inheritAttrs: false,
    emits: ['click', 'update:modelValue'],
    setup(_props, { slots }) {
      return () => (slots.default ? slots.default() : null)
    },
  }
  const app = renderer.createApp({
    render: () => vue.h({ ...component, render }, props),
  })
  app.component('el-dialog', slotOnly)
  app.component('el-button', slotOnly)
  app.component('el-alert', { inheritAttrs: false, setup() { return () => null } })
  const root = makeNode('root')
  app.mount(root)
  return { template, root, unmount: () => app.unmount() }
}

function collectHostNodes(node, out = []) {
  if (!node || typeof node !== 'object') return out
  out.push(node)
  if (Array.isArray(node.children)) {
    for (const child of node.children) collectHostNodes(child, out)
  }
  return out
}

function hostText(node) {
  if (!node) return ''
  if (typeof node.text === 'string') return node.text
  if (Array.isArray(node.children)) return node.children.map(hostText).join('')
  return ''
}

function nodeByClass(nodes, className) {
  return nodes.find((node) => {
    const value = node.props?.class
    if (typeof value === 'string') return value.split(/\s+/).includes(className)
    return false
  })
}

{
  const progress = loadProgress()
  assert.equal(progress.progressToneFor('retry_wait', 'thinking'), 'retry')
  assert.equal(progress.progressToneFor('failed', 'failed'), 'failed')
  assert.equal(progress.progressToneFor('outcome_unknown', 'unknown'), 'unknown')
  assert.equal(progress.progressToneFor('pending', 'waiting'), 'active')
  assert.match(
    progress.progressRetryMessage('retry_wait', 1, 'thinking'),
    /自动重试/,
    'first failure is labelled as an automatic retry',
  )
  assert.match(
    progress.progressRetryMessage('failed', 2, 'failed'),
    /第二次生成失败/,
    'the second failure is terminal',
  )
  assert.match(progress.progressRetryMessage('outcome_unknown', 2), /不会自动重发/)
  assert.equal(progress.progressRetryMessage('pending', null, 'waiting'), '排队等待处理')
  assert.equal(progress.progressRetryMessage('claimed', null, 'waiting'), '准备连接供应商')
  assert.equal(progress.progressRetryMessage('dispatching', null, 'waiting'), '等待服务响应')
  assert.equal(progress.isAutomaticRetryStatus('retry_wait'), true)
  assert.equal(progress.isAutomaticRetryStatus('failed'), false)
  assert.equal(progress.manualRetryRequired('failed'), true)
  assert.equal(progress.manualRetryRequired('retry_wait'), false)
  ok('one automatic retry, second failure manual, unknown never auto-resends')
}

{
  const parsed = parse(read(inlineFile), { filename: inlineFile })
  assert.deepEqual(parsed.errors, [], 'inline progress SFC parses')
  const script = compileScript(parsed.descriptor, { id: 'AiInlineProgress' })
  const template = compileTemplate({
    source: parsed.descriptor.template.content,
    filename: inlineFile,
    id: 'AiInlineProgress',
    compilerOptions: { mode: 'function', bindingMetadata: script.bindings },
  })
  assert.deepEqual(template.errors, [], 'inline progress template compiles')
  const templateSource = parsed.descriptor.template.content
  const source = read(inlineFile)
  assert.match(source, /reasoning\?: string/, 'inline item accepts provider reasoning')
  assert.match(source, /reasoningTruncated\?: boolean/, 'inline item accepts truncation state')
  assert.match(source, /reasoningUnavailable\?: boolean/, 'inline item accepts expired/unavailable state')
  assert.match(templateSource, /供应商思考过程/, 'the label is visible without a click')
  assert.match(templateSource, /\{\{\s*reasoningText\(item\)\s*\}\}/, 'reasoning is interpolated as plain text')
  assert.doesNotMatch(templateSource, /v-html/, 'provider text is never rendered as HTML')
  assert.doesNotMatch(source, /localStorage|sessionStorage|indexedDB|console\./, 'provider text is not persisted or logged')
  assert.match(source, /max-height:\s*9em/, 'reasoning text is bounded')
  assert.match(source, /overflow:\s*auto/, 'reasoning text scrolls')
  assert.match(source, /white-space:\s*pre-wrap/, 'line breaks stay readable')
  assert.match(source, /overflow-wrap:\s*anywhere/, 'long provider text wraps')
  assert.match(templateSource, /tabindex="0"/, 'the scrollable text is keyboard reachable')
  assert.match(templateSource, /aria-label="供应商思考过程/, 'the text block has an accessible name')
  const lifecycle = source.match(/function isCompletedSuccess[\s\S]*?watch\(/)?.[0] ?? ''
  assert.ok(lifecycle.length > 0)
  assert.doesNotMatch(lifecycle, /reasoning/, 'provider text never resets the auto-hide timer')
  assert.match(source, /item\.status === 'succeeded'/, 'only completed success starts auto-hide')
  const emits = source.match(/const emit = defineEmits<\{[\s\S]*?\}>\(\)/)?.[0] ?? ''
  assert.doesNotMatch(emits, /reasoning/, 'provider text never travels through component events')
  assert.match(template.code, /_toDisplayString\([^)]*reasoningText/, 'compiled output escapes reasoning text')
  assert.doesNotMatch(source, /查看候选/, 'the normal inline progress has no candidate shortcut')
  assert.match(source, /position:\s*fixed/, 'the stack is a fixed page overlay')
  assert.match(source, /right:\s*18px/)
  assert.match(source, /bottom:\s*18px/)
  assert.match(source, /calc\(100vw - 32px\)/, 'narrow viewport width is bounded')
  assert.match(source, /\.ai-inline-failed \.ai-inline-phase/, 'the red failure tone overrides the shared text color')
  assert.match(source, /\.ai-inline-retry \.ai-inline-phase/, 'the yellow auto-retry tone overrides the shared text color')
  assert.match(source, /data-d1="ai-inline-progress"/)
  ok('inline progress is a fixed lower-right card with escaped, bounded provider reasoning')
}

{
  const component = loadSfcComponent(inlineFile, 'AiInlineProgress', (spec) => {
    if (spec === 'vue') return vue
    if (spec === './ai-progress') {
      return {
        progressToneFor: () => 'active',
        progressRetryMessage: (status) => status,
      }
    }
    throw new Error(`unexpected import ${spec}`)
  })
  const { state, unmount } = mountSetup(component, { items: [] }, { expose() {}, emit() {} })
  assert.equal(typeof state.reasoningText, 'function', 'reasoning helpers execute')
  assert.equal(state.hasReasoning({ key: 't1', status: 'running' }), false, 'no block without provider fields')
  assert.equal(state.hasReasoning({ key: 't1', status: 'running', reasoning: '' }), true, 'empty provider text still reports a state')
  const actual = '供应商实际思考：先核对已保存材料\n第二行 <b>仍是纯文本</b>'
  assert.equal(
    state.reasoningText({ key: 't1', status: 'running', phase: 'thinking', reasoning: actual }),
    actual,
    'actual provider text is shown unchanged',
  )
  assert.match(state.reasoningText({ key: 't1', status: 'running', reasoning: '' }), /尚未返回/)
  assert.match(
    state.reasoningText({ key: 't1', status: 'failed', reasoning: '', reasoningUnavailable: true }),
    /暂无思考过程/,
  )
  assert.equal(
    state.reasoningText({ key: 't1', status: 'pending', reasoning: '旧尝试思考' }),
    '供应商尚未返回内容。',
    'pending never shows stale reasoning',
  )
  assert.equal(
    state.reasoningText({ key: 't1', status: 'retry_wait', reasoning: '旧尝试思考' }),
    '供应商尚未返回内容。',
    'the automatic retry never shows the failed attempt text as current',
  )
  assert.equal(
    state.reasoningText({ key: 't1', status: 'failed', reasoning: '失败前最后思考' }),
    '失败前最后思考',
    'a terminal failure keeps its last valid matching text',
  )
  const streaming = '供应商流式思考：正在核对 <img src=x onerror=alert(1)>'
  assert.equal(
    state.reasoningText({ key: 't1', status: 'dispatching', phase: 'thinking', reasoning: streaming }),
    streaming,
    'dispatching is the live streaming status and must show its matching text',
  )
  assert.match(
    state.reasoningNote({ key: 't1', status: 'dispatching', phase: 'thinking', reasoningTruncated: true }),
    /已截断/,
    'a truncated live stream still explains the cut',
  )
  assert.match(state.reasoningNote({ key: 't1', status: 'running', reasoningTruncated: true }), /已截断/)
  assert.equal(state.reasoningNote({ key: 't1', status: 'retry_wait', reasoningTruncated: true }), '')
  unmount()
  ok('provider reasoning helper: actual text, dispatching stream, stale suppression, absent/expired and truncation')
}

{
  const streaming = '供应商流式思考：正在核对 <img src=x onerror=alert(1)>\n第二行'
  const requireInline = (spec) => {
    if (spec === 'vue') return vue
    if (spec === './ai-progress') {
      return {
        progressToneFor: () => 'active',
        progressRetryMessage: (status) => status,
      }
    }
    throw new Error(`unexpected import ${spec}`)
  }
  const component = loadSfcComponent(inlineFile, 'AiInlineProgressRender', requireInline)
  const items = vue.reactive([{
    key: 'stream-1',
    title: '生成',
    phase: 'thinking',
    status: 'dispatching',
    summary: '',
    detail: '',
    attemptNo: 1,
    actions: [],
    dismissible: false,
    reasoning: streaming,
    reasoningTruncated: true,
  }])
  const { root, template, unmount } = renderSfcHost(inlineFile, 'AiInlineProgressRender', component, { items })
  const nodes = collectHostNodes(root)
  const reasoning = nodeByClass(nodes, 'ai-inline-reasoning-text')
  assert.ok(reasoning, 'dispatching reasoning block renders without waiting for completion')
  assert.equal(hostText(reasoning), streaming, 'the actual streaming text reaches the render tree')
  assert.match(hostText(nodeByClass(nodes, 'ai-inline-reasoning-note')), /已截断/)
  assert.match(template.code, /_toDisplayString\([^)]*reasoningText/, 'reasoning reaches the DOM through text interpolation')
  assert.equal(nodes.some((node) => node.props && 'innerHTML' in node.props), false, 'no node injects provider HTML')
  unmount()
  ok('inline card renders live dispatching reasoning and its truncation state')
}

{
  const panel = read(path.join(d1Dir, 'views', 'AiTaskPanel.vue'))
  assert.match(panel, /AiInlineProgress/, 'daily task panel renders the shared inline card')
  assert.match(
    panel,
    /task\.status === 'outcome_unknown' \|\| task\.retry_requires_ack/,
    'only unknown/risky retries require a second acknowledgement',
  )
  assert.match(
    panel,
    /actions\.push\(\{\s*key: 'retry',[\s\S]{0,400}kind: 'danger'/,
    'definite failures expose a one-click manual retry',
  )
  assert.match(panel, /供应商思考过程/, 'the task history labels provider reasoning')
  assert.match(panel, /\{\{\s*progressTextFor\(task\)\s*\}\}/, 'task-history reasoning is interpolated as plain text')
  assert.doesNotMatch(panel, /v-html/, 'task-history reasoning is never rendered as HTML')
  assert.doesNotMatch(panel, /展开思考|折叠思考/, 'reasoning needs no chain-of-thought toggle')
  assert.match(panel, /inlineTasks/, 'live/concurrent tasks feed the inline stack')
  assert.match(panel, /AiInlineProgress/, 'retry tone comes from the shared inline component')
  const editor = read(path.join(d1Dir, 'views', 'EditorView.vue'))
  assert.equal((editor.match(/aiTaskDialogOpen\.value = true/g) ?? []).length, 1, 'only the explicit 任务 entry opens the task modal')
  assert.doesNotMatch(editor, /function onAiActionStart[\s\S]{0,200}aiTaskDialogOpen\.value = true/, 'generation start never opens the task modal')
  assert.match(editor, /data-d1="layout-generate-reflection"/, 'the material editor carries the explicit reflection button')
  ok('daily generation never force-opens the task/history modal')
}

{
  for (const [file, marker] of [
    ['views/ListeningEditorView.vue', 'ListeningAiPanel'],
    ['components/ListeningAiPanel.vue', 'AiInlineProgress'],
    ['views/WeeklyAiPanel.vue', 'AiInlineProgress'],
    ['views/WeeklyPlanEditorView.vue', 'WeeklyAiPanel'],
    ['views/ObservationEditorView.vue', 'AiInlineProgress'],
    ['views/CurriculumAiDialog.vue', 'AiInlineProgress'],
  ]) {
    const source = read(path.join(d1Dir, file))
    assert.ok(source.includes(marker), `${file} is wired to the inline progress contract (${marker})`)
  }
  const weekly = read(path.join(d1Dir, 'views', 'WeeklyPlanEditorView.vue'))
  assert.doesNotMatch(
    weekly,
    /async function startAi[\s\S]{0,400}activeSection\.value = 'ai'/,
    'weekly generation keeps the current section instead of switching panes',
  )
  const curriculum = read(path.join(d1Dir, 'views', 'CurriculumAiDialog.vue'))
  assert.match(curriculum, /minimized\.value = true[\s\S]{0,120}emit\('update:open', false\)/, 'accepted curriculum tasks close the input dialog')
  assert.match(curriculum, /resumeWithoutReset\.value = true/, 'candidate review reopens only on an explicit click')
  const observation = read(path.join(d1Dir, 'views', 'ObservationEditorView.vue'))
  assert.match(observation, /aiTaskStatus\.value === 'failed'\) aiRetryAck\.value = true/, 'observation definite retry is one click')
  const listening = read(path.join(d1Dir, 'components', 'ListeningAiPanel.vue'))
  assert.match(listening, /await retryListeningAITask\(/, 'listening definite retry posts directly')
  const weeklySource = read(path.join(d1Dir, 'views', 'WeeklyAiPanel.vue'))
  assert.match(weeklySource, /retryAckByTask\.value = \{ \.\.\.retryAckByTask\.value, \[task\.task_id\]: true \}/, 'weekly risky retry is confirmed in the same click')
  const direction = read(path.join(d1Dir, 'components', 'DirectionalRevisionDialog.vue'))
  assert.match(direction, /async function retryInline\(\)[\s\S]{0,600}await submitTask\(/, 'directional retry resubmits the retained body directly')
  ok('all five teacher pages use the shared non-modal inline progress')
}

{
  const dialogFile = path.join(d1Dir, 'components', 'RecordTasksDialog.vue')
  const source = read(dialogFile)
  assert.match(source, /reasoning\?: string/, 'record task row accepts provider reasoning')
  assert.match(source, /reasoningTruncated\?: boolean/, 'record task row accepts truncation state')
  assert.match(source, /reasoningUnavailable\?: boolean/, 'record task row accepts expired/unavailable state')
  assert.match(source, /供应商思考过程/, 'the task row labels provider reasoning')
  assert.match(source, /\{\{\s*reasoningText\(task\)\s*\}\}/, 'task-row reasoning is interpolated as plain text')
  assert.doesNotMatch(source, /v-html/, 'provider text is never rendered as HTML')
  assert.doesNotMatch(source, /localStorage|sessionStorage|indexedDB|console\./, 'provider text is not persisted or logged')
  assert.match(source, /max-height:\s*8em/, 'task-row reasoning is bounded')
  assert.match(source, /overflow:\s*auto/, 'task-row reasoning scrolls')
  assert.match(source, /white-space:\s*pre-wrap/, 'task-row line breaks stay readable')
  assert.doesNotMatch(source, /查看候选/, 'the task history has no candidate shortcut')

  const component = loadSfcComponent(dialogFile, 'RecordTasksDialogRender', (spec) => {
    if (spec === 'vue') return vue
    throw new Error(`unexpected import ${spec}`)
  })
  const state = component.setup({
    open: false,
    disabled: false,
    tasks: [],
    versions: [],
    selectedVersion: null,
  }, { expose() {}, emit() {} })
  const streaming = '供应商流式思考：任务历史实况 <i>仍是纯文本</i>'
  assert.equal(
    state.reasoningText({ key: 't1', status: 'dispatching', reasoning: streaming }),
    streaming,
    'a dispatching task row shows its real streaming snapshot',
  )
  assert.equal(
    state.reasoningText({ key: 't1', status: 'pending', reasoning: '旧尝试思考' }),
    '供应商尚未返回内容。',
    'a pending task row never shows stale reasoning',
  )
  assert.match(
    state.reasoningNote({ key: 't1', status: 'dispatching', reasoningTruncated: true }),
    /已截断/,
  )

  const props = vue.reactive({
    open: false,
    disabled: false,
    tasks: [{
      key: 't1',
      typeLabel: '生成',
      status: 'dispatching',
      statusLabel: '等待服务响应',
      createdAt: '2026-12-07 12:00',
      reasoning: streaming,
      reasoningTruncated: true,
    }],
    versions: [],
    selectedVersion: null,
  })
  const { root, template, unmount } = renderSfcHost(dialogFile, 'RecordTasksDialogRender', component, props)
  const nodes = collectHostNodes(root)
  const reasoning = nodeByClass(nodes, 'task-reasoning-text')
  assert.ok(reasoning, 'a dispatching task row renders its reasoning without completion')
  assert.equal(hostText(reasoning), streaming, 'the actual streaming text reaches the task row render tree')
  assert.match(hostText(nodeByClass(nodes, 'task-reasoning-note')), /已截断/)
  assert.match(template.code, /_toDisplayString\([^)]*reasoningText/, 'task-row reasoning reaches the DOM through text interpolation')
  assert.equal(nodes.some((node) => node.props && 'innerHTML' in node.props), false, 'no task row injects provider HTML')
  unmount()
  ok('task history renders live dispatching reasoning and its truncation state')
}

{
  const service = read(path.join(root, 'backend', 'app', 'local', 'ai_task_service.py'))
  assert.match(service, /^MAX_ATTEMPTS = 2$/m, 'backend permits exactly one automatic retry')
  const test = read(path.join(root, 'backend', 'tests', 'local', 'test_d2_w3_tasks.py'))
  assert.match(test, /test_transient_not_sent_retries_once_then_fails/, 'backend test pins the one-retry budget')
  assert.match(test, /assertIsNone\(self\._claim\(result\["id"\]\)\)/, 'no automatic third attempt is claimable')
  ok('backend auto-retry budget matches the UI contract')
}

console.log(`ai-inline-progress: ${passed} checks passed`)
