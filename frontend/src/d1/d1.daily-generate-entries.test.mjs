/**
 * 2026-11-26 daily-plan rail generation entries regression.
 *
 * Covers the 2026-11-26 editor changes against the real EditorView SFC:
 * - the first main action reads 填入原教案 while the raw lesson is empty and
 *   拆分教案并修改 once raw text exists (same click target, same guarded flow);
 * - 「生成其他活动内容」 submits ONE existing daily_other_activities request
 *   for ALL FOUR boards in one click (no target_section picker); individual
 *   per-board selection stays inside 修改指定内容;
 * - 「生成一日活动反思」 issues the existing reflection task directly on one
 *   click when the day's activity context is present and the teacher's single
 *   sentence is filled; the successful result is saved back into the day's
 *   reflection and the page switches to that column;
 * - after a split the collective-activity dialog raises the goals /
 *   preparation / key-points / difficult-points textareas.
 *
 * Source contract + the real gate computed evaluated in a VM. No WebView2,
 * network, database or provider call.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import ts from 'typescript'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const editorFile = path.join(d1Dir, 'views', 'EditorView.vue')
const editorSource = fs.readFileSync(editorFile, 'utf8')

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

{
  const parsed = parse(editorSource, { filename: editorFile })
  assert.equal(parsed.errors.length, 0, 'EditorView parses')
  const script = compileScript(parsed.descriptor, { id: 'EditorView' })
  const template = compileTemplate({
    source: parsed.descriptor.template.content,
    filename: editorFile,
    id: 'EditorView',
    compilerOptions: { mode: 'function', bindingMetadata: script.bindings },
  })
  assert.deepEqual(template.errors, [], 'EditorView template compiles')
  ok('EditorView SFC parses and compiles')
}

{
  const split = editorSource.indexOf('data-d1="start-split-from-rail"')
  const activities = editorSource.indexOf('data-d1="open-generate-activities"')
  const reflection = editorSource.indexOf('data-d1="open-generate-reflection"')
  const modify = editorSource.indexOf('data-d1="open-modify"')
  assert.ok(split > 0 && activities > split, '生成其他活动内容 comes after the split entry')
  assert.ok(reflection > activities, '生成一日活动反思 comes after 生成其他活动内容')
  assert.ok(modify > reflection, '修改指定内容 comes after the two generation entries')
  ok('the rail keeps the required main-action order')
}

{
  const buttonStart = editorSource.indexOf('data-d1="start-split-from-rail"')
  const buttonBlock = editorSource.slice(buttonStart, editorSource.indexOf('</el-button>', buttonStart))
  assert.match(
    buttonBlock,
    /\{\{ hasRaw \? '拆分教案并修改' : '填入原教案' \}\}/,
    'the label switches between 填入原教案 and 拆分教案并修改',
  )
  assert.match(buttonBlock, /@click="startSplitFromRail"/, 'the same guarded action handles both labels')
  assert.match(
    editorSource,
    /原始教案为空：请在弹窗中粘贴原文并“确定填回草稿”；填好后主操作会变为“拆分教案并修改”/,
    'the empty-raw click opens the input dialog and explains the label change',
  )
  ok('the first main action switches its label with the raw lesson state')
}

{
  const anchor = editorSource.indexOf('data-d1="open-generate-activities"')
  const start = editorSource.lastIndexOf('<el-button', anchor)
  const block = editorSource.slice(start, editorSource.indexOf('</el-button>', anchor))
  assert.match(block, /@click="startGenerateActivities"/, 'one click starts the full four-board request')
  assert.doesNotMatch(editorSource, /generate-activities-dialog/, 'no redundant four-choice picker dialog remains')
  assert.doesNotMatch(editorSource, /submitGenerateActivities|openGenerateActivities/, 'the picker helpers are gone')
  const fnStart = editorSource.indexOf('function startGenerateActivities')
  const fnBlock = editorSource.slice(fnStart, editorSource.indexOf('trigger?.(\'daily_other_activities\')', fnStart))
  assert.match(fnBlock, /layoutEditing\.value/, 'the dialog guard stays')
  assert.match(fnBlock, /!plan\.value/, 'a draft cannot start the generation')
  assert.match(fnBlock, /onAiActionStart\('daily_other_activities'\)/, 'the reading column and task panel open for progress')
  ok('one click submits one full daily_other_activities request (no target_section)')
}

{
  const anchor = editorSource.indexOf('data-d1="open-generate-reflection"')
  const start = editorSource.lastIndexOf('<el-button', anchor)
  const block = editorSource.slice(start, editorSource.indexOf('</el-button>', anchor))
  assert.match(block, /填写今日活动状况（生成一日活动反思）/, 'the rail entry uses the teacher-facing wording')
  assert.match(block, /@click="startGenerateReflection"/, 'the entry opens the materials editor')
  assert.doesNotMatch(block, /!reflectionGateReady/, 'materials can be filled before every board is complete')
  const fnStart = editorSource.indexOf('function startGenerateReflection')
  const fnEnd = editorSource.indexOf('function canGenerateReflectionFromLayout', fnStart)
  const fnBlock = editorSource.slice(fnStart, fnEnd)
  assert.match(fnBlock, /openLayoutEditor\('reflection'\)/, 'the entry opens the reflection materials editor')
  assert.doesNotMatch(fnBlock, /createReflectionTask/, 'the entrance does not submit the AI task by itself')
  assert.match(editorSource, /data-d1="layout-generate-reflection"/, 'the editor carries the explicit generate button')
  const generateStart = editorSource.indexOf('async function generateReflectionFromLayout')
  const generateBlock = editorSource.slice(generateStart, editorSource.indexOf('// -- 修改指定内容', generateStart))
  assert.match(generateBlock, /confirmLayoutEdit\(\)/, 'the materials are filled back before generating')
  assert.match(generateBlock, /createReflectionTask\(reflectionLayoutInstruction\.value\)/, 'the explicit button issues the existing task with retained requirements')
  assert.match(generateBlock, /reflectionGateReady\.value/, 'the all-activity gate stays enforced')
  assert.match(generateBlock, /layoutDraft\.value\.materials\.trim\(\) === ''/, 'materials stay required')
  assert.doesNotMatch(generateBlock, /aiTaskDialogOpen\.value = true/, 'no progress modal is opened')
  ok('the material entry opens first and its explicit button starts one guarded reflection task')
}

// -- 修改指定内容: column dropdown + requirement in one layer ------------------

{
  const chooser = editorSource.indexOf('data-d1="modify-dialog"')
  const chooserBlock = editorSource.slice(chooser, editorSource.indexOf('</el-dialog>', chooser))
  assert.ok(chooser > 0, 'the modify dialog stays')
  assert.match(chooserBlock, /data-d1="modify-section-select"/, 'the column is a dropdown')
  assert.match(chooserBlock, /data-d1="modify-instruction"/, 'the requirement is collected in the same dialog')
  assert.match(chooserBlock, /@click="submitModifyRequest"/, 'one explicit confirmation submits')
  assert.doesNotMatch(chooserBlock, /openSectionAi|openReflectionAi/, 'no extra AI chooser layer remains')
  const submitStart = editorSource.indexOf('function submitModifyRequest')
  const submitBlock = editorSource.slice(submitStart, editorSource.indexOf('function openTasksAi', submitStart))
  assert.match(submitBlock, /triggerOtherSection\?\.\(/, 'the selected board still uses its targeted task')
  assert.match(submitBlock, /createReflectionTask\(instruction\)/, 'reflection passes the requirement directly')
  assert.match(submitBlock, /trigger\?\.\('daily_process_adapt', \{ instruction \}\)/, 'adapt passes the requirement directly')
  ok('the modify dialog submits the selected column requirement in one confirmed step')
}

// -- the real gate computed, evaluated with representative board states -----

{
  const gateStart = editorSource.indexOf('const reflectionMissingBoard = computed<string>(() => {')
  const gateEnd = editorSource.indexOf("const reflectionGateReady = computed(() => reflectionMissingBoard.value === '')")
  assert.ok(gateStart > 0 && gateEnd > gateStart, 'the gate computed block exists')
  const block = editorSource.slice(
    gateStart,
    gateEnd + "const reflectionGateReady = computed(() => reflectionMissingBoard.value === '')".length,
  )
  const js = ts.transpileModule(block, {
    compilerOptions: { target: ts.ScriptTarget.ES2020 },
  }).outputText
  const sandbox = {
    computed: (fn) => ({ get value() { return fn() } }),
    form: { value: null },
  }
  vm.runInNewContext(
    js + '\n;globalThis.__gate = { reflectionMissingBoard, reflectionGateReady }',
    sandbox,
  )
  const missing = (form) => {
    sandbox.form.value = form
    return sandbox.__gate.reflectionMissingBoard.value
  }
  const talk = { topic: '话题', questions: '问题' }
  const group = {
    theme: '主题', objectives: '目标', preparation: '准备',
    key_points: '重点', difficult_points: '难点', process: '过程',
  }
  const morningGroup = {
    group_kind: 'collective',
    games: [{ name: '圈圈乐' }],
    focus_guidance: '', shared_objectives: '目标', guidance_points: '指导',
  }
  const postGroup = {
    context_kind: 'area', area: '美工区', games: [{ name: '搭桥' }],
    focus_guidance: '', objectives: '', guidance: '', support_strategy: '',
  }
  const afternoon = {
    area: '骑行', games: [{ name: '骑行' }], observation_focus: '',
    objectives: '', guidance: '', support_strategy: '',
  }
  const fullForm = {
    morning_games: [morningGroup],
    morning_talk: talk,
    group_activity: group,
    post_group_games: [postGroup],
    afternoon_outdoor: afternoon,
  }
  assert.equal(missing(fullForm), '', 'a fully filled day passes the gate')
  assert.equal(missing({ ...fullForm, morning_games: [] }), '晨间活动')
  assert.equal(missing({ ...fullForm, morning_talk: { topic: '', questions: '' } }), '晨间谈话')
  assert.equal(
    missing({ ...fullForm, group_activity: { theme: '', objectives: '', preparation: '', key_points: '', difficult_points: '', process: '' } }),
    '集体活动',
  )
  assert.equal(missing({ ...fullForm, post_group_games: [] }), '活动后游戏')
  assert.equal(
    missing({
      ...fullForm,
      afternoon_outdoor: { area: '', games: [], observation_focus: '', objectives: '', guidance: '', support_strategy: '' },
    }),
    '下午户外',
  )
  ok('the reflection gate matches the per-board content rule')
}

// -- 2026-12-01: one sentence is the teacher's whole material input, and the
// successful reflection is saved back into the same day's reflection --------
{
  const fillStart = editorSource.indexOf('async function fillReflectionResult')
  const fillBlock = editorSource.slice(
    fillStart,
    editorSource.indexOf('async function fillPendingReflection', fillStart),
  )
  assert.match(fillBlock, /focusLayoutSection\('reflection'\)/, 'success switches to 一日反思')
  assert.match(fillBlock, /await saveCurrent\(\)/, 'success persists through the normal guarded save')
  assert.match(fillBlock, /反思已生成并保存到今日一日反思/)
  assert.match(editorSource, /今日活动情况或调整设想（一句话即可/)
  assert.match(editorSource, /不需要抄写完整活动过程/)
  const generateStart = editorSource.indexOf('async function generateReflectionFromLayout')
  const generateBlock = editorSource.slice(generateStart, editorSource.indexOf('// -- 修改指定内容', generateStart))
  assert.match(generateBlock, /reflectionGateReady\.value/, 'the activity context gate stays')
  assert.match(generateBlock, /layoutDraft\.value\.materials\.trim\(\) === ''/, 'one teacher sentence stays required')
  ok('one sentence is enough after the activity context, and success saves the day reflection')
}

// -- split raises the collective-activity dialog textareas -------------------

{
  const rowsStart = editorSource.indexOf('const splitFieldRows = computed(')
  assert.ok(rowsStart > 0, 'the split rows computed exists')
  const rowsBlock = editorSource.slice(rowsStart, editorSource.indexOf('\n', rowsStart))
  assert.match(rowsBlock, /splitApplied\.value \? 6 : 2/, 'normal rows stay 2; a split plan raises them to 6')
  for (const field of ['objectives', 'preparation', 'key_points', 'difficult_points']) {
    const anchor = editorSource.indexOf(`layoutDraft.form.group_activity.${field}`)
    const block = editorSource.slice(anchor, anchor + 260)
    assert.match(block, /:rows="splitFieldRows"/, `${field} follows the split rows state`)
  }
  ok('split plans raise the goals/preparation/key-points/difficult-points textareas')
}

console.log(`daily-generate-entries: ${passed} checks passed`)
