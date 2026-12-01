/**
 * 2026-11-28 inline AI progress contract.
 *
 * The teacher pages must report generation stages in a fixed lower-right card,
 * never open a progress/candidate modal on click, never render provider
 * chain-of-thought, and implement exactly one automatic retry followed by a
 * teacher-confirmed manual retry.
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
  assert.doesNotMatch(templateSource, /reasoning/i, 'provider reasoning is never rendered')
  assert.doesNotMatch(templateSource, /思考/, 'no chain-of-thought affordance')
  const source = read(inlineFile)
  assert.match(source, /position:\s*fixed/, 'the stack is a fixed page overlay')
  assert.match(source, /right:\s*18px/)
  assert.match(source, /bottom:\s*18px/)
  assert.match(source, /calc\(100vw - 32px\)/, 'narrow viewport width is bounded')
  assert.match(source, /\.ai-inline-failed \.ai-inline-phase/, 'the red failure tone overrides the shared text color')
  assert.match(source, /\.ai-inline-retry \.ai-inline-phase/, 'the yellow auto-retry tone overrides the shared text color')
  assert.match(source, /data-d1="ai-inline-progress"/)
  ok('inline progress is a fixed lower-right card without reasoning text')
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
  assert.doesNotMatch(panel, /ai-progress-text-/, 'the task history no longer renders reasoning text')
  assert.doesNotMatch(panel, /展开思考|折叠思考/, 'no chain-of-thought toggle remains')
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
    ['views/WeeklyPlanEditorView.vue', '@show-candidates'],
    ['views/ObservationEditorView.vue', 'AiInlineProgress'],
    ['views/CurriculumAiDialog.vue', 'AiInlineProgress'],
  ]) {
    const source = read(path.join(d1Dir, file))
    assert.ok(source.includes(marker), `${file} is wired to the inline progress contract (${marker})`)
  }
  for (const file of [
    'components/ListeningAiPanel.vue',
    'views/WeeklyAiPanel.vue',
    'views/ObservationEditorView.vue',
    'views/CurriculumAiDialog.vue',
  ]) {
    const source = read(path.join(d1Dir, file))
    assert.doesNotMatch(source, /progress-reasoning|progressReasoning|aiThinking/, `${file} no longer shows reasoning`)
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
  assert.doesNotMatch(observation, /obs-thinking|aiThinking/, 'observation never renders chain-of-thought')
  assert.match(observation, /aiTaskStatus\.value === 'failed'\) aiRetryAck\.value = true/, 'observation definite retry is one click')
  const listening = read(path.join(d1Dir, 'components', 'ListeningAiPanel.vue'))
  assert.doesNotMatch(listening, /progress-reasoning|progressReasoning/, 'listening never renders chain-of-thought')
  assert.match(listening, /await retryListeningAITask\(/, 'listening definite retry posts directly')
  const weeklySource = read(path.join(d1Dir, 'views', 'WeeklyAiPanel.vue'))
  assert.match(weeklySource, /retryAckByTask\.value = \{ \.\.\.retryAckByTask\.value, \[task\.task_id\]: true \}/, 'weekly risky retry is confirmed in the same click')
  const direction = read(path.join(d1Dir, 'components', 'DirectionalRevisionDialog.vue'))
  assert.match(direction, /async function retryInline\(\)[\s\S]{0,600}await submitTask\(/, 'directional retry resubmits the retained body directly')
  ok('all five teacher pages use the shared non-modal inline progress')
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
