/**
 * #21 process alignment regression: per-step before/after rows, insertion and
 * renumber handling, multiline teacher speech, unnumbered history and empty
 * text. Executes the real process-compare.ts source.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const source = fs.readFileSync(path.join(d1Dir, 'process-compare.ts'), 'utf8')
const js = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText
const module = { exports: {} }
vm.runInNewContext(js, { module, exports: module.exports, console })
const {
  alignProcess,
  splitProcessSteps,
  inlineDiff,
  splitProcessUnits,
  buildProcessRevisionInstruction,
  parseProcessRevisionInstruction,
  processRedline,
  processTargetRedline,
  processDisplayRedline,
  matchProcessUnitIndex,
} = module.exports

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

function joined(segments) {
  return segments.map((segment) => segment.text).join('')
}

function changedText(segments) {
  return segments.filter((segment) => segment.changed).map((segment) => segment.text).join('')
}

function longProcess() {
  const lines = []
  for (let i = 1; i <= 60; i += 1) {
    lines.push(`第${i}环节：教师引导幼儿观察材料并尝试操作，记录发现，交流想法。`)
  }
  const text = lines.join('\n')
  assert.ok(text.length >= 1858, 'fixture is a long 1858+ character process')
  return text
}

function testInsertionKeepsLaterStepsUnchanged() {
  const before = '1. 导入活动\n师：早上好\n2. 探索环节\n3. 原过程三'
  const after = '1. 导入活动\n师：早上好\n2. 新增安全提示\n3. 探索环节（适龄）\n4. 原过程三'
  const rows = alignProcess(before, after)
  assert.equal(rows.map((row) => row.change).join(','), 'unchanged,added,modified,unchanged')
  assert.equal(rows[0].before, '1. 导入活动\n师：早上好', 'multiline teacher speech is preserved')
  assert.equal(rows[0].after, '1. 导入活动\n师：早上好')
  assert.equal(rows[1].before, null)
  assert.equal(rows[1].after, '2. 新增安全提示')
  assert.equal(rows[1].label, '环节 2')
  assert.equal(rows[2].before, '2. 探索环节')
  assert.equal(rows[2].after, '3. 探索环节（适龄）')
  assert.equal(rows[2].label, '环节 3')
  assert.equal(rows[3].before, '3. 原过程三', 'the later step number changed but the text did not')
  assert.equal(rows[3].after, '4. 原过程三')
  assert.equal(rows[3].change, 'unchanged', 'renumbering alone never marks a step modified')
  ok('#21 insertion: middle add, one modified step and later renumbered steps stay unchanged')
}

function testLeadingUnnumberedIntro() {
  const before = '导入：今天观察树叶\n1. 活动一\n2. 活动二'
  const after = '导入：今天观察树叶的颜色\n1. 活动一\n2. 活动二'
  const rows = alignProcess(before, after)
  assert.equal(rows.length, 3)
  assert.equal(rows[0].change, 'modified')
  assert.equal(rows[0].label, '段落 1')
  assert.equal(rows[0].before, '导入：今天观察树叶')
  assert.equal(rows[0].after, '导入：今天观察树叶的颜色')
  assert.equal(rows[1].change, 'unchanged')
  assert.equal(rows[2].change, 'unchanged')
  ok('#21 leading non-numbered intro is its own aligned paragraph')
}

function testUnnumberedHistoryParagraphs() {
  const before = '师：请小朋友观察。\n幼：看到了。\n\n师：现在洗手。'
  const after = '师：请小朋友观察。\n幼：看到了。\n\n师：请排队。\n幼：好。\n\n师：现在洗手。'
  const rows = alignProcess(before, after)
  assert.equal(rows.map((row) => row.change).join(','), 'unchanged,added,unchanged')
  assert.equal(rows[0].before, '师：请小朋友观察。\n幼：看到了。')
  assert.equal(rows[1].before, null)
  assert.equal(rows[1].after, '师：请排队。\n幼：好。')
  assert.equal(rows[2].after, '师：现在洗手。')
  ok('#21 unnumbered history aligns paragraphs, not renumbering')
}

function testEndInsertionAndEmptyText() {
  const rows = alignProcess('1. 活动一\n2. 活动二', '1. 活动一\n2. 活动二\n3. 活动三')
  assert.equal(rows.map((row) => row.change).join(','), 'unchanged,unchanged,added')
  assert.equal(rows[2].after, '3. 活动三')

  const added = alignProcess('', '1. 活动一\n2. 活动二')
  assert.equal(added.map((row) => row.change).join(','), 'added,added')
  assert.equal(added[0].before, null)

  const removed = alignProcess('1. 活动一', '')
  assert.equal(removed.map((row) => row.change).join(','), 'removed')
  assert.equal(removed[0].after, null)

  assert.equal(alignProcess('', '').length, 0)
  ok('#21 end insertion and empty before/after are explicit')
}

function testNumberOnlyChangeIsUnchanged() {
  const rows = alignProcess('1. 活动一\n2. 活动二', '2. 活动一\n3. 活动二')
  assert.equal(rows.map((row) => row.change).join(','), 'unchanged,unchanged')
  ok('#21 a pure renumber pair never shows as modified')
}

function testLowSimilarityFallsBackToParagraph() {
  const rows = alignProcess('完全不同的甲内容', '另一套乙内容')
  assert.equal(rows.length, 1)
  assert.equal(rows[0].change, 'modified')
  assert.equal(rows[0].before, '完全不同的甲内容')
  assert.equal(rows[0].after, '另一套乙内容')
  assert.equal(rows[0].label, '段落 1')
  ok('#21 low-similarity unnumbered text falls back to one explainable paragraph')
}

function testSplitPreservesBodyAndNumber() {
  const steps = splitProcessSteps('前言\n1. 活动一\n师：说话\n幼：回应\n2. 活动二')
  assert.equal(steps.length, 3)
  assert.equal(steps[0].number, null)
  assert.equal(steps[1].number, '1')
  assert.equal(steps[1].body, '活动一\n师：说话\n幼：回应')
  ok('#21 step split keeps numbering, body and internal newlines')
}

function testSameTitleSpeechRewriteIsModified() {
  const before = '1. 热身\n师：先一起伸展。\n2. 探索\n师：请比较不同颜色和大小的形状，把它们按照规律分成几组，并说说你这样做的理由。\n3. 回顾\n师：说说发现。'
  const after = '1. 热身\n师：先一起伸展。\n2. 探索\n师：拿一个圆形，跟我摆到红篮子里。试一试吧！\n3. 回顾\n师：说说发现。'
  const rows = alignProcess(before, after)
  assert.equal(rows.map((row) => row.change).join(','), 'unchanged,modified,unchanged')
  assert.equal(rows[1].label, '环节 2')
  assert.equal(rows[1].before, '2. 探索\n师：请比较不同颜色和大小的形状，把它们按照规律分成几组，并说说你这样做的理由。')
  assert.equal(rows[1].after, '2. 探索\n师：拿一个圆形，跟我摆到红篮子里。试一试吧！')
  ok('#21 same-title speech rewrite stays one side-by-side modified row')
}

function testDecimalIsNotAStepStart() {
  const steps = splitProcessSteps('1. 介绍材料\n1.5 米外摆一个圆圈。\n2. 试一试')
  assert.equal(steps.length, 2)
  assert.equal(steps[0].number, '1')
  assert.equal(steps[0].raw, '1. 介绍材料\n1.5 米外摆一个圆圈。')
  assert.equal(steps[1].number, '2')
  ok('#21 a decimal like 1.5 is body text, never a new step')
}

function testInsertionBeforeSameTitleRenumbers() {
  const before = '1. 热身\n师：伸展。\n2. 探索\n师：观察形状。\n3. 回顾\n师：说说发现。'
  const after = '1. 热身\n师：伸展。\n2. 新环节\n师：先排好队。\n3. 探索\n师：观察形状。\n4. 回顾\n师：说说发现。'
  const rows = alignProcess(before, after)
  assert.equal(rows.map((row) => row.change).join(','), 'unchanged,added,unchanged,unchanged')
  assert.equal(rows[2].before, '2. 探索\n师：观察形状。')
  assert.equal(rows[2].after, '3. 探索\n师：观察形状。')
  ok('#21 insertion before a titled step renumbers it but keeps it unchanged')
}

function testLongIdenticalProcessHasNoRed() {
  const before = longProcess()
  const result = inlineDiff(before, before)
  assert.equal(joined(result.after), before, 'identical current text is preserved exactly')
  assert.equal(changedText(result.after), '', 'identical long text has no changed current segment')
  assert.equal(changedText(result.before), '', 'identical long text has no changed baseline segment')
  ok('long process: identical text is a direct unchanged fast path')
}

function testLongShortInsertOnlyMarksInsertion() {
  const before = longProcess()
  const marker = '新增安全提示。'
  const firstNewline = before.indexOf('\n')
  const after = before.slice(0, firstNewline + 1) + marker + before.slice(firstNewline + 1)
  const result = inlineDiff(before, after)
  assert.equal(joined(result.after), after, 'the full current long process is preserved exactly')
  assert.equal(changedText(result.after), marker, 'only the inserted sentence is red')
  assert.equal(changedText(result.before), '', 'a pure insertion deletes no baseline text')
  assert.ok(changedText(result.after).length < after.length / 20, 'one short insert never marks the whole process')
  ok('long process: one short insert after the first newline stays local')
}

function testLongDistantEditsKeepMiddleUnchanged() {
  const before = longProcess()
  const after = before
    .replace('第2环节', '第2环节（修改甲）')
    .replace('第30环节', '第30环节（修改乙）')
    .replace('第58环节', '第58环节（修改丙）')
  const result = inlineDiff(before, after)
  assert.equal(joined(result.after), after, 'the current text survives distant edits exactly')
  assert.equal(
    changedText(result.after),
    '（修改甲）（修改乙）（修改丙）',
    'only the three edited fragments are red',
  )
  const middleLine = before.split('\n')[31]
  assert.ok(
    result.after.some((segment) => !segment.changed && segment.text.includes(middleLine)),
    'an unchanged middle line is still rendered as normal text',
  )
  ok('long process: multiple distant edits keep the middle unchanged')
}

function testLongRemovalHidesDeletedTextFromCurrent() {
  const before = longProcess()
  const lines = before.split('\n')
  const removed = lines[30]
  const after = lines.filter((_, index) => index !== 30).join('\n')
  const result = inlineDiff(before, after)
  assert.equal(joined(result.after), after, 'the current text excludes the removed line exactly')
  assert.ok(!joined(result.after).includes(removed), 'deleted baseline text never appears inline as current')
  assert.equal(changedText(result.after), '', 'a pure removal leaves the remaining current text normal')
  assert.ok(changedText(result.before).includes(removed), 'the baseline side still identifies the removal')
  ok('long process: removal only marks the deleted baseline line')
}

function testChineseFirstLevelUnitsKeepNestedDialogue() {
  const process = [
    '一、导入',
    '1. 出示图片',
    '师：请看看这是什么？',
    '幼：是树叶。',
    '2. 摸一摸',
    '（1）轻轻摸一摸',
    '（2）说说感觉',
    '小结：树叶有不同形状。',
    '',
    '二、探索',
    '1. 找一找',
    '师：请找一片相同的叶子。',
    '幼：我找到了。',
    '三、结束',
    '师：把叶子放回篮子。',
  ].join('\n')
  const units = splitProcessUnits(process)
  assert.equal(units.length, 3)
  assert.equal(units[0].index, 1)
  assert.equal(units[0].number, '一')
  assert.equal(units[0].title, '导入')
  assert.match(units[0].raw, /1\. 出示图片[\s\S]*（1）轻轻摸一摸[\s\S]*小结：树叶有不同形状。/)
  assert.equal(units[1].number, '二')
  assert.equal(units[1].title, '探索')
  assert.match(units[1].raw, /1\. 找一找\n师：请找一片相同的叶子。\n幼：我找到了。/)
  assert.equal(units[2].number, '三')
  assert.equal(matchProcessUnitIndex(units, units[1].body), 2)
  assert.equal(matchProcessUnitIndex(units, '不存在的环节'), null)
  ok('process units: 一、二 keeps nested 1./（1）/师：幼：小结 inside each first-level unit')
}

function testArabicFallbackAndWholeUnnumberedProcess() {
  const arabic = [
    '导入：先看图片。',
    '1. 出示图片',
    '师：这是什么？',
    '2. 探索',
    '（1）摸一摸',
    '小结：树叶有很多种。',
  ].join('\n')
  const units = splitProcessUnits(arabic)
  assert.equal(units.length, 2)
  assert.equal(units[0].number, '1')
  assert.equal(units[0].title, '出示图片')
  assert.equal(
    units[0].raw.startsWith('1. 出示图片'),
    true,
    'leading unnumbered text is not a selectable stage, matching the backend stage parser',
  )
  assert.match(units[0].raw, /师：这是什么？/, 'between-step dialogue belongs to the preceding unit')
  assert.equal(units[1].number, '2')
  assert.match(units[1].raw, /（1）摸一摸\n小结：树叶有很多种。/)

  const plain = '师：请看图片。\n幼：看到了。\n\n小结：今天我们认识了树叶。'
  const whole = splitProcessUnits(plain)
  assert.equal(whole.length, 1)
  assert.equal(whole[0].index, 1)
  assert.equal(whole[0].raw, plain, 'the whole non-empty unnumbered process is one unit')
  ok('process units: Arabic fallback skips the unnumbered intro, keeps dialogue/children; a wholly unnumbered process is one unit')
}

function testTargetPrefixRoundTrip() {
  assert.equal(
    buildProcessRevisionInstruction({ mode: 'modify', index: 2 }, '请精简一些'),
    '【修改环节:2】请精简一些',
  )
  assert.equal(
    buildProcessRevisionInstruction({ mode: 'insert', index: 0 }, '先排队'),
    '【新增环节:0】先排队',
  )
  assert.equal(
    buildProcessRevisionInstruction({ mode: 'insert', index: 3 }, ''),
    '【新增环节:3】',
  )
  assert.equal(buildProcessRevisionInstruction(null, '普通要求'), '普通要求')

  const modify = JSON.parse(JSON.stringify(
    parseProcessRevisionInstruction('【修改环节:2】请精简一些'),
  ))
  assert.deepEqual(modify, {
    target: { mode: 'modify', index: 2 },
    requirement: '请精简一些',
  })
  const insert = JSON.parse(JSON.stringify(
    parseProcessRevisionInstruction('【新增环节:0】先排队'),
  ))
  assert.deepEqual(insert, {
    target: { mode: 'insert', index: 0 },
    requirement: '先排队',
  })
  assert.equal(parseProcessRevisionInstruction('普通要求'), null)
  assert.equal(
    parseProcessRevisionInstruction('【修改环节:0】无效'),
    null,
    'modify index starts at 1',
  )
  const spaced = JSON.parse(JSON.stringify(
    parseProcessRevisionInstruction('【 修改环节 ： 2 】 请精简'),
  ))
  assert.deepEqual(spaced, {
    target: { mode: 'modify', index: 2 },
    requirement: '请精简',
  }, 'the reader accepts the backend explicit-prefix whitespace convention')
  ok('process target prefix: fixed 修改/新增 prefix round-trips directly before the requirement')
}

function testProcessRedlineMarksWholeChangedRow() {
  const before = [
    '一、导入',
    '1. 出示图片',
    '师：请看看。',
    '幼：看到了。',
    '二、探索',
    '1. 摸一摸',
    '师：摸一摸。',
    '三、结束',
    '师：收好。',
  ].join('\n')
  const after = before.replace(
    '师：摸一摸。',
    '师：请轻轻摸一摸再放下。',
  )
  const segments = processRedline(before, after)
  assert.equal(joined(segments), after, 'the current process is preserved byte for byte')
  assert.equal(
    changedText(segments),
    '1. 摸一摸\n师：请轻轻摸一摸再放下。',
    'the whole changed row is red, not only the replaced characters',
  )
  assert.equal(
    segments.filter((segment) => segment.changed).map((segment) => segment.text)
      .join('').includes('二、探索'),
    false,
    'the unchanged parent heading is not red',
  )
  ok('process redline: one changed row is red as a whole and unchanged text stays normal')
}

function testProcessRedlineInsertDoesNotRedRenumberedRows() {
  const before = [
    '一、导入',
    '1. 看',
    '二、探索',
    '1. 摸',
    '三、结束',
    '1. 收',
  ].join('\n')
  const after = [
    '一、导入',
    '1. 看',
    '二、新增',
    '1. 排队',
    '三、探索',
    '1. 摸',
    '四、结束',
    '1. 收',
  ].join('\n')
  const segments = processRedline(before, after)
  assert.equal(joined(segments), after)
  const changed = segments.filter((segment) => segment.changed).map((segment) => segment.text).join('')
  assert.equal(changed, '二、新增1. 排队', 'only the inserted unit is red')
  const unchanged = segments.filter((segment) => !segment.changed).map((segment) => segment.text).join('')
  assert.match(unchanged, /三、探索\n1\. 摸/, 'the renumbered unchanged unit stays normal')
  assert.match(unchanged, /四、结束\n1\. 收/, 'a later purely renumbered unit stays normal')
  ok('process redline: insertion reds only the new unit; renumbered unchanged units stay normal')
}

function testExplicitTargetRedsWholeFirstLevelUnit() {
  const before = [
    '一、导入',
    '1. 看图片',
    '师：请看。',
    '二、探索',
    '1. 摸一摸',
    '师：摸一摸。',
    '小结：树叶有不同的形状。',
    '三、结束',
    '1. 收好',
  ].join('\n')
  const after = before.replace('师：摸一摸。', '师：请轻轻摸一摸再放下。')
  const segments = processTargetRedline(
    before,
    after,
    { mode: 'modify', index: 2 },
  )
  assert.equal(joined(segments), after, 'the current text is preserved exactly')
  assert.equal(
    changedText(segments),
    '二、探索\n1. 摸一摸\n师：请轻轻摸一摸再放下。\n小结：树叶有不同的形状。',
    'the selected first-level unit and all of its children are red as one block',
  )
  assert.equal(
    segments.filter((segment) => !segment.changed).map((segment) => segment.text).join('')
      .includes('三、结束\n1. 收好'),
    true,
    'the later unchanged unit stays normal',
  )
  ok('explicit target redline: one selected 一、unit is red as a whole including children/dialogue')
}

function testExplicitTargetInsertRedsOnlyTheNewUnit() {
  const before = [
    '一、导入',
    '1. 看图片',
    '二、探索',
    '1. 摸一摸',
    '三、结束',
    '1. 收好',
  ].join('\n')
  const after = [
    '一、导入',
    '1. 看图片',
    '二、安全提示',
    '1. 先排队',
    '三、探索',
    '1. 摸一摸',
    '四、结束',
    '1. 收好',
  ].join('\n')
  const segments = processTargetRedline(
    before,
    after,
    { mode: 'insert', index: 1 },
  )
  assert.equal(joined(segments), after)
  assert.equal(
    changedText(segments),
    '二、安全提示\n1. 先排队',
    'the inserted unit is red as a whole',
  )
  const unchanged = segments.filter((segment) => !segment.changed).map((segment) => segment.text).join('')
  assert.match(unchanged, /三、探索\n1\. 摸一摸/, 'the renumbered old unit stays normal')
  assert.match(unchanged, /四、结束\n1\. 收好/, 'later renumbering stays normal')
  ok('explicit target redline: insert reds only its new unit; shifted units stay normal')
}

function testExplicitFirstStageWithTwoChildrenRedsWholeStage() {
  const before = [
    '一、看图',
    '1. 找颜色',
    '师：是什么颜色？',
    '幼：白色。',
    '小结：很淡。',
    '2. 数一数',
    '师：有几片？',
    '幼：五片。',
    '小结：五瓣。',
    '二、体验',
    '1. 试试',
    '师：请摸一摸。',
    '幼：软软的。',
  ].join('\n')
  const after = before.replace(
    '师：是什么颜色？',
    '师：请说说你看到了什么颜色？',
  )
  const explicit = processTargetRedline(
    before,
    after,
    { mode: 'modify', index: 1 },
  )
  assert.equal(joined(explicit), after)
  assert.equal(
    changedText(explicit),
    [
      '一、看图',
      '1. 找颜色',
      '师：请说说你看到了什么颜色？',
      '幼：白色。',
      '小结：很淡。',
      '2. 数一数',
      '师：有几片？',
      '幼：五片。',
      '小结：五瓣。',
    ].join('\n'),
    'one changed sentence reds the whole first stage from 一、看图 through 2.数一数/小结',
  )
  assert.equal(
    changedText(explicit).includes('二、体验'),
    false,
    'the next first-level stage is not included',
  )

  // The same edited text in the ordinary/manual path keeps character-level
  // comparison: it must not turn the complete stage red.
  const manual = processDisplayRedline(before, after)
  assert.equal(joined(manual), after)
  assert.equal(
    changedText(manual).includes('一、看图'),
    false,
    'ordinary editing never reds the stage heading',
  )
  assert.equal(
    changedText(manual).includes('2. 数一数'),
    false,
    'ordinary editing never reds an unchanged child step',
  )
  assert.ok(
    changedText(manual).length < changedText(explicit).length,
    'ordinary editing keeps the original narrow text diff',
  )
  ok('explicit stage: two children, one changed sentence => whole 一、unit red; manual edit stays narrow')
}

function testExplicitTargetUsesOffsetsForRepeatedText() {
  const before = [
    '一、看图',
    '1. 找颜色',
    '师：是什么颜色？',
    '幼：白色。',
    '二、看图',
    '1. 找颜色',
    '师：是什么颜色？',
    '幼：白色。',
  ].join('\n')
  const after = before.replace(
    '二、看图\n1. 找颜色\n师：是什么颜色？\n幼：白色。',
    '二、看图\n1. 找颜色\n师：请说说你看到了什么颜色？\n幼：白色。',
  )
  const segments = processTargetRedline(
    before,
    after,
    { mode: 'modify', index: 2 },
  )
  assert.equal(joined(segments), after, 'repeated text is never duplicated or reordered')
  assert.equal(
    changedText(segments),
    '二、看图\n1. 找颜色\n师：请说说你看到了什么颜色？\n幼：白色。',
    'the second repeated stage is selected by its real offset, not the first indexOf',
  )
  assert.equal(
    segments.filter((segment) => !segment.changed).map((segment) => segment.text).join('')
      .includes('一、看图\n1. 找颜色\n师：是什么颜色？\n幼：白色。'),
    true,
    'the identical first stage stays normal',
  )
  ok('explicit stage: repeated identical text still targets the requested occurrence')
}

function testReopenInsertOnlyRedsNewUnit() {
  const before = [
    '一、导入',
    '1. 看图片',
    '二、探索',
    '1. 摸一摸',
    '三、结束',
    '1. 收好',
  ].join('\n')
  const after = [
    '一、导入',
    '1. 看图片',
    '二、安全提示',
    '1. 先排队',
    '三、探索',
    '1. 摸一摸',
    '四、结束',
    '1. 收好',
  ].join('\n')
  const reopened = processDisplayRedline(before, after)
  assert.equal(joined(reopened), after)
  assert.equal(
    changedText(reopened),
    '二、安全提示\n1. 先排队',
    'reopening with the stored baseline reds only the inserted stage',
  )
  assert.equal(
    reopened.filter((segment) => !segment.changed).map((segment) => segment.text).join('')
      .includes('四、结束\n1. 收好'),
    true,
    'pure number reflow after insert stays normal on reopen',
  )
  ok('reopen: inserted stage is found from the stored baseline; renumbered stages stay normal')
}

function testProcessRedlinePreservesCrlf() {
  const before = '一、导入\r\n1. 看\r\n二、探索\r\n1. 摸一摸\r\n师：摸一摸。\r\n三、结束\r\n1. 收\r\n'
  const after = before.replace('师：摸一摸。', '师：请轻轻摸一摸再放下。')
  const segments = processRedline(before, after)
  assert.equal(joined(segments), after, 'CRLF and the trailing newline are preserved exactly')
  assert.equal(
    changedText(segments),
    '1. 摸一摸\r\n师：请轻轻摸一摸再放下。',
    'the changed CRLF row is red as a whole without inventing LF-only text',
  )
  assert.ok(!changedText(segments).includes('\n\r'))
  const explicit = processTargetRedline(
    before,
    after,
    { mode: 'modify', index: 2 },
  )
  assert.equal(joined(explicit), after, 'CRLF explicit stage text also stays byte-exact')
  assert.equal(
    changedText(explicit),
    '二、探索\r\n1. 摸一摸\r\n师：请轻轻摸一摸再放下。',
    'CRLF whole-stage redline uses the real offsets',
  )
  ok('process redline: CRLF input keeps its original newline bytes')
}

const tests = [
  testInsertionKeepsLaterStepsUnchanged,
  testLeadingUnnumberedIntro,
  testUnnumberedHistoryParagraphs,
  testEndInsertionAndEmptyText,
  testNumberOnlyChangeIsUnchanged,
  testLowSimilarityFallsBackToParagraph,
  testSplitPreservesBodyAndNumber,
  testSameTitleSpeechRewriteIsModified,
  testDecimalIsNotAStepStart,
  testInsertionBeforeSameTitleRenumbers,
  testLongIdenticalProcessHasNoRed,
  testLongShortInsertOnlyMarksInsertion,
  testLongDistantEditsKeepMiddleUnchanged,
  testLongRemovalHidesDeletedTextFromCurrent,
  testChineseFirstLevelUnitsKeepNestedDialogue,
  testArabicFallbackAndWholeUnnumberedProcess,
  testTargetPrefixRoundTrip,
  testProcessRedlineMarksWholeChangedRow,
  testProcessRedlineInsertDoesNotRedRenumberedRows,
  testExplicitTargetRedsWholeFirstLevelUnit,
  testExplicitTargetInsertRedsOnlyTheNewUnit,
  testExplicitFirstStageWithTwoChildrenRedsWholeStage,
  testExplicitTargetUsesOffsetsForRepeatedText,
  testReopenInsertOnlyRedsNewUnit,
  testProcessRedlinePreservesCrlf,
]
for (const test of tests) test()
console.log(`process-compare: ${passed} checks passed`)
