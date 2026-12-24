/**
 * 2026-11-29 school activity library: pure projection and REST contract.
 *
 * No network, database or real teacher data: the local proxy is replaced by a
 * synthetic fetch, and all content is produced here.
 */
import assert from 'node:assert/strict'
import {
  LIBRARY_BASE,
  activitySourcesForSave,
  applyLibrarySectionToForm,
  createLibraryApi,
  defaultLibraryTitle,
  libraryTitleFromSelectedSections,
  finalizeLibraryFacilityChoices,
  librarySectionHasContent,
  librarySectionPlainText,
  mapLibraryFacilities,
  parseLibraryTags,
  projectLibrarySectionContent,
  redactLibrarySectionNames,
} from './library.ts'
import { emptyContentForm, serverToForm } from '../daily-plan-content.ts'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

const ADOPTED = {
  morning_exercise_label: '体能大循环',
  morning_games: [
    {
      group_id: 'sender-group-morning',
      group_kind: 'collective',
      games: [
        { game_id: 'sender-game-1', name: '圈圈乐', private_note: '不可发布' },
      ],
      focus_guidance: '圈圈乐',
      shared_objectives: '一起合作',
      guidance_points: '注意间距',
      teacher_only: '不可发布',
    },
    {
      group_id: 'sender-group-free',
      group_kind: 'free_choice',
      games: [{ game_id: 'sender-game-2', name: '沙水池' }],
      focus_guidance: '',
      shared_objectives: '自选目标',
      guidance_points: '',
    },
  ],
  morning_talk: { topic: '今天的天气', questions: '你看到了什么？', private_note: 'x' },
  group_activity: {
    theme: '科学：会吸的铁',
    objectives: '发现磁铁能吸铁。',
    preparation: '磁铁、铁钉、木片。',
    key_points: '观察吸引现象。',
    difficult_points: '记录发现。',
    process: '1. 猜一猜\n2. 试一试',
    child_name: '不可发布',
  },
  post_group_games: [
    {
      group_id: 'sender-post',
      context_kind: 'area',
      area: '美工区、建构区',
      games: [{ game_id: 'sender-post-game', name: '搭桥' }],
      focus_guidance: '美工区',
      objectives: '合作搭建。',
      guidance: '观察连接方式。',
      support_strategy: '提供辅助材料。',
    },
  ],
  afternoon_outdoor: {
    group_id: 'sender-afternoon',
    area: '骑行、沙水池',
    games: [{ game_id: 'sender-afternoon-game', name: '骑行' }],
    observation_focus: '骑行',
    objectives: '安全骑行。',
    guidance: '观察路线。',
    support_strategy: '增设路标。',
  },
  reflection: '反思不应离开本机',
}

// --- public projection ------------------------------------------------------
{
  const morning = projectLibrarySectionContent('morning_games', ADOPTED)
  assert.equal(Array.isArray(morning), true)
  assert.deepEqual(Object.keys(morning[0]).sort(), [
    'focus_guidance',
    'games',
    'group_kind',
    'guidance_points',
    'shared_objectives',
  ])
  assert.equal(morning[0].games[0].name, '圈圈乐')
  assert.equal('game_id' in morning[0].games[0], false)
  assert.equal('group_id' in morning[0], false)
  assert.equal(JSON.stringify(morning).includes('不可发布'), false)

  const talk = projectLibrarySectionContent('morning_talk', ADOPTED)
  assert.deepEqual(talk, { topic: '今天的天气', questions: '你看到了什么？' })
  const group = projectLibrarySectionContent('group_activity', ADOPTED)
  assert.equal(group.theme, '科学：会吸的铁')
  assert.equal('child_name' in group, false)
  const post = projectLibrarySectionContent('post_group_games', ADOPTED)
  assert.equal(post[0].context_kind, 'area')
  assert.equal('group_id' in post[0], false)
  assert.equal('game_id' in post[0].games[0], false)
  const afternoon = projectLibrarySectionContent('afternoon_outdoor', ADOPTED)
  assert.equal(afternoon.area, '骑行、沙水池')
  assert.equal('group_id' in afternoon, false)
  assert.equal(
    JSON.stringify({ morning, talk, group, post, afternoon }).includes('sender-'),
    false,
    'sender local ids never reach the share payload',
  )
  assert.equal(
    JSON.stringify({ morning, talk, group, post, afternoon }).includes('反思不应'),
    false,
    'reflection is not part of any shareable section',
  )
  ok('library projection: exactly the five public section shapes, no ids/private fields/reflection')
}

// --- emptiness, tags, redaction, title --------------------------------------
{
  assert.equal(librarySectionHasContent('morning_talk', projectLibrarySectionContent('morning_talk', {})), false)
  assert.equal(librarySectionHasContent('morning_talk', projectLibrarySectionContent('morning_talk', ADOPTED)), true)
  assert.equal(librarySectionHasContent('post_group_games', projectLibrarySectionContent('post_group_games', {})), false)
  assert.deepEqual(parseLibraryTags('科学，合作、科学; 材料'), ['科学', '合作', '材料'])
  assert.equal(defaultLibraryTitle(ADOPTED), '科学：会吸的铁')
  assert.equal(defaultLibraryTitle({}), '园本活动')
  const privateTheme = projectLibrarySectionContent('group_activity', ADOPTED)
  const afternoonOnly = libraryTitleFromSelectedSections([
    {
      section_code: 'afternoon_outdoor',
      content: projectLibrarySectionContent('afternoon_outdoor', ADOPTED),
    },
  ])
  assert.equal(afternoonOnly, '骑行')
  assert.equal(afternoonOnly.includes('科学：会吸的铁'), false)
  assert.equal(afternoonOnly.includes('2026-11-29'), false)
  assert.equal(
    libraryTitleFromSelectedSections([
      { section_code: 'group_activity', content: privateTheme },
    ]),
    '科学：会吸的铁',
  )
  const redacted = redactLibrarySectionNames(
    {
      ...projectLibrarySectionContent('group_activity', ADOPTED),
      objectives: '小明和小红一起发现磁铁能吸铁。',
      process: '1. 猜一猜\n2. 试一试',
    },
    ['小明', '小红'],
  )
  assert.equal(redacted.theme.includes('小明'), false)
  assert.equal(redacted.objectives, '某某和某某一起发现磁铁能吸铁。')
  assert.equal(redacted.process, '1. 猜一猜\n2. 试一试')
  ok('library helpers: empty sections, tags, redaction and default title')
}

// --- apply one section without touching the rest ----------------------------
{
  const form = serverToForm(ADOPTED)
  const beforeIds = {
    morning: form.morning_games[0].group_id,
    game: form.morning_games[0].games[0].game_id,
    post: form.post_group_games[0].group_id,
    afternoon: form.afternoon_outdoor.group_id,
    reflection: form.reflection,
  }
  const imported = projectLibrarySectionContent('morning_talk', {
    morning_talk: { topic: '新话题', questions: '新问题' },
  })
  const next = applyLibrarySectionToForm(form, 'morning_talk', imported)
  assert.deepEqual(next.morning_talk, { topic: '新话题', questions: '新问题' })
  assert.equal(next.morning_games[0].group_id, beforeIds.morning)
  assert.equal(next.morning_games[0].games[0].game_id, beforeIds.game)
  assert.equal(next.post_group_games[0].group_id, beforeIds.post)
  assert.equal(next.afternoon_outdoor.group_id, beforeIds.afternoon)
  assert.equal(next.reflection, beforeIds.reflection)
  // The original form stays untouched (dialog cancel keeps the scene).
  assert.equal(form.morning_talk.topic, '今天的天气')

  const groups = projectLibrarySectionContent('morning_games', ADOPTED)
  const withGroups = applyLibrarySectionToForm(form, 'morning_games', groups)
  assert.equal(withGroups.morning_games.length, 2)
  assert.equal('group_id' in withGroups.morning_games[0], false)
  assert.equal('game_id' in withGroups.morning_games[0].games[0], false)
  assert.equal(withGroups.post_group_games[0].group_id, beforeIds.post)
  ok('library apply: only the selected section changes; other rows/ids/reflection stay; sender ids are dropped')
}

// --- facility mapping -------------------------------------------------------
{
  const locations = [
    { kind: 'area', name: '美工区', guidance: null },
    { kind: 'area', name: '建构区', guidance: null },
    { kind: 'outdoor', name: '沙水池', guidance: null },
    { kind: 'outdoor', name: '骑行', guidance: null },
    { kind: 'special_room', name: '音体室', guidance: null },
  ]
  const post = projectLibrarySectionContent('post_group_games', ADOPTED)
  const mapped = mapLibraryFacilities('post_group_games', post, locations)
  assert.equal(mapped.content[0].area, '美工区、建构区')
  assert.equal(mapped.choices[0].names.join('、'), '美工区、建构区')
  assert.equal(mapped.warnings.length, 0)

  const partial = mapLibraryFacilities(
    'post_group_games',
    post,
    [{ kind: 'area', name: '美工区', guidance: null }],
  )
  assert.equal(partial.content[0].area, '美工区')
  assert.deepEqual(partial.warnings[0].unmatched, ['建构区'])
  assert.match(partial.warnings[0].message, /不在本班可选场地/)
  assert.deepEqual(partial.warnings[0].available, ['美工区'])

  const noOptions = mapLibraryFacilities('post_group_games', post, [])
  assert.equal(noOptions.content[0].area, '美工区、建构区', 'no options keeps text rather than deleting it')
  assert.equal(noOptions.warnings.length, 1)
  assert.match(noOptions.warnings[0].message, /重新选取/)

  const afternoon = projectLibrarySectionContent('afternoon_outdoor', ADOPTED)
  const afternoonMapped = mapLibraryFacilities('afternoon_outdoor', afternoon, [
    { kind: 'outdoor', name: '沙水池', guidance: null },
    { kind: 'outdoor', name: '骑行', guidance: null },
  ])
  assert.equal(afternoonMapped.content.area, '骑行、沙水池')
  const reselected = finalizeLibraryFacilityChoices(
    'afternoon_outdoor',
    afternoonMapped.content,
    [{ ...afternoonMapped.choices[0], names: ['沙水池'] }],
  )
  assert.equal(reselected.area, '沙水池')
  assert.match(
    librarySectionPlainText('afternoon_outdoor', reselected),
    /沙水池/,
  )
  ok('facility mapping: target-class match, unmatched warning, no-option text kept, reselection')
}

// --- source overlay only for actual sections --------------------------------
{
  const form = emptyContentForm()
  form.morning_talk = { topic: '话题', questions: '' }
  const sources = {
    morning_talk: { activity_id: 'a1', version_no: 2 },
    group_activity: { activity_id: 'a2', version_no: 3 },
  }
  assert.deepEqual(activitySourcesForSave(form, sources), {
    morning_talk: { activity_id: 'a1', version_no: 2 },
  })
  form.morning_talk = { topic: '', questions: '' }
  assert.deepEqual(activitySourcesForSave(form, sources), {})
  assert.deepEqual(parseLibraryTags('  '), [])
  ok('activity sources: only sections with saved content keep their source')
}

// --- REST paths and payloads ------------------------------------------------
{
  const calls = []
  const originalFetch = globalThis.fetch
  globalThis.fetch = async (url, init = {}) => {
    calls.push({
      method: (init.method || 'GET').toUpperCase(),
      url: String(url),
      body: init.body ? JSON.parse(init.body) : undefined,
    })
    const detail = {
      id: 'act-1',
      version_no: 2,
      title: '活动',
      age_band: 'middle',
      summary: null,
      tags: [],
      author_teacher_id: 't1',
      author_name: '王老师',
      section_codes: ['group_activity'],
      updated_at: '2026-11-29T01:00:00',
      snippet: '磁铁',
      teaching_tip: null,
      sections: [],
    }
    return new Response(JSON.stringify(detail), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    })
  }
  try {
    const api = createLibraryApi()
    await api.list({ q: '磁铁', age_band: 'middle', section_code: 'group_activity', offset: 0, limit: 20 })
    assert.equal(
      calls[0].url,
      `${LIBRARY_BASE}?q=%E7%A3%81%E9%93%81&age_band=middle&section_code=group_activity&offset=0&limit=20`,
    )
    await api.detail('act/1', 2)
    assert.equal(calls[1].url, `${LIBRARY_BASE}/act%2F1?version_no=2`)
    const payload = {
      title: '新的活动',
      age_band: 'middle',
      summary: null,
      tags: ['科学'],
      teaching_tip: null,
      sections: [
        {
          section_code: 'group_activity',
          content_schema_version: 1,
          content: { theme: '主题' },
        },
      ],
    }
    await api.create(payload)
    assert.equal(calls[2].method, 'POST')
    assert.equal(calls[2].url, LIBRARY_BASE)
    assert.deepEqual(calls[2].body, payload)
    await api.update('act-1', { ...payload, expected_version_no: 2 })
    assert.equal(calls[3].method, 'PUT')
    assert.equal(calls[3].url, `${LIBRARY_BASE}/act-1`)
    assert.equal(calls[3].body.expected_version_no, 2)
    await api.autoShare({ ...payload, plan_id: 'p1', share_rev: 3 })
    assert.equal(calls[4].method, 'POST')
    assert.equal(calls[4].url, `${LIBRARY_BASE}/auto-share`)
    assert.equal(calls[4].body.plan_id, 'p1')
    assert.equal(calls[4].body.share_rev, 3)
    await api.withdraw('act-1')
    assert.equal(calls[5].method, 'POST')
    assert.equal(calls[5].url, `${LIBRARY_BASE}/act-1/withdraw`)
  } finally {
    globalThis.fetch = originalFetch
  }
  ok('library REST: documented collection/detail/update/auto-share/withdraw paths and bodies')
}


// --- F1-RESET online nullable author_teacher_id ------------------------------
function typeDiagnostics(probeName, source) {
  const virtualFile = path.join(d1Dir, probeName)
  const options = {
    target: ts.ScriptTarget.ES2022,
    module: ts.ModuleKind.ESNext,
    moduleResolution: ts.ModuleResolutionKind.Bundler,
    allowImportingTsExtensions: true,
    lib: ['lib.es2022.d.ts', 'lib.dom.d.ts', 'lib.dom.iterable.d.ts'],
    strict: true,
    skipLibCheck: true,
    isolatedModules: true,
    verbatimModuleSyntax: true,
    noEmit: true,
    types: [],
  }
  const host = ts.createCompilerHost(options)
  const virtual = path.resolve(virtualFile)
  const isVirtual = (file) => path.resolve(file).toLowerCase() === virtual.toLowerCase()
  const getSourceFile = host.getSourceFile.bind(host)
  const fileExists = host.fileExists.bind(host)
  const readFile = host.readFile.bind(host)
  host.getSourceFile = (file, languageVersion, onError, shouldCreate) => {
    if (isVirtual(file)) return ts.createSourceFile(file, source, languageVersion, true, ts.ScriptKind.TS)
    return getSourceFile(file, languageVersion, onError, shouldCreate)
  }
  host.fileExists = (file) => (isVirtual(file) ? true : fileExists(file))
  host.readFile = (file) => (isVirtual(file) ? source : readFile(file))
  const program = ts.createProgram([virtualFile], options, host)
  return ts.getPreEmitDiagnostics(program).map((diagnostic) => {
    const line = diagnostic.file && diagnostic.start !== undefined
      ? diagnostic.file.getLineAndCharacterOfPosition(diagnostic.start).line + 1
      : 0
    return { line, message: ts.flattenDiagnosticMessageText(diagnostic.messageText, '\n') }
  })
}

{
  const online = `import type { LibraryActivitySummary, LibraryActivityDetail } from './library'
const summary: LibraryActivitySummary = {
  id: 'act-1', version_no: 2, title: '匿名活动', age_band: 'middle', summary: null, tags: [],
  author_teacher_id: null, author_name: '已重置的教师', section_codes: ['group_activity'],
  updated_at: '2026-12-22T00:00:00', snippet: '',
}
const detail: LibraryActivityDetail = { ...summary, teaching_tip: null, sections: [] }
const own: LibraryActivitySummary = { ...summary, author_teacher_id: 'teacher-1', author_name: '王老师' }
void detail; void own
`
  assert.deepEqual(typeDiagnostics('__cc_library_online_probe__.ts', online), [])
  const missing = `import type { LibraryActivitySummary } from './library'
const missingField: LibraryActivitySummary = {
  id: 'act-1', version_no: 2, title: '匿名活动', age_band: 'middle', summary: null, tags: [],
  author_name: '已重置的教师', section_codes: ['group_activity'],
  updated_at: '2026-12-22T00:00:00', snippet: '',
}
void missingField
`
  const missingDiagnostics = typeDiagnostics('__cc_library_missing_probe__.ts', missing)
  assert.equal(missingDiagnostics.length, 1)
  assert.match(missingDiagnostics[0].message, /Property 'author_teacher_id' is missing/)
  const wrongAuthorName = `import type { LibraryActivitySummary } from './library'
const bad: LibraryActivitySummary = {
  id: 'act-1', version_no: 2, title: '匿名活动', age_band: 'middle', summary: null, tags: [],
  author_teacher_id: null, author_name: null, section_codes: ['group_activity'],
  updated_at: '2026-12-22T00:00:00', snippet: '',
}
void bad
`
  const wrongDiagnostics = typeDiagnostics('__cc_library_name_probe__.ts', wrongAuthorName)
  assert.equal(wrongDiagnostics.length, 1)
  assert.match(wrongDiagnostics[0].message, /null/)
  ok('online LibraryActivitySummary/Detail accept explicit null author_teacher_id without widening author_name or dropping the field')
}

// --- mixed normal and anonymous online list/detail --------------------------
{
  const calls = []
  const originalFetch = globalThis.fetch
  const normal = {
    id: 'act-normal', version_no: 2, title: '正常活动', age_band: 'middle', summary: null, tags: [],
    author_teacher_id: 't1', author_name: '王老师', section_codes: ['group_activity'],
    updated_at: '2026-12-22T01:00:00', snippet: '',
  }
  const anonymous = {
    id: 'act-anon', version_no: 1, title: '匿名活动', age_band: 'middle', summary: null, tags: [],
    author_teacher_id: null, author_name: '已重置的教师', section_codes: ['group_activity'],
    updated_at: '2026-12-22T01:00:00', snippet: '',
  }
  const reply = (body) => new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  })
  globalThis.fetch = async (url, init = {}) => {
    const method = (init.method || 'GET').toUpperCase()
    const text = String(url)
    const pathOnly = text.split('?')[0]
    calls.push({ method, url: text, path: pathOnly })
    if (pathOnly === LIBRARY_BASE) return reply({ items: [normal, anonymous], total: 2 })
    if (pathOnly === `${LIBRARY_BASE}/act-anon`) return reply({ ...anonymous, teaching_tip: null, sections: [] })
    return new Response(JSON.stringify({ error: { code: 'NOT_FOUND', message: 'no route' } }), { status: 404, headers: { 'content-type': 'application/json' } })
  }
  try {
    const api = createLibraryApi()
    const listed = await api.list({ age_band: 'middle' })
    assert.equal(listed.items.length, 2)
    assert.equal(listed.items[0].author_teacher_id, 't1')
    assert.equal(listed.items[0].author_name, '王老师')
    assert.equal('author_teacher_id' in listed.items[1], true)
    assert.equal(listed.items[1].author_teacher_id, null)
    assert.equal(listed.items[1].author_name, '已重置的教师')
    const detail = await api.detail('act-anon', 1)
    assert.equal('author_teacher_id' in detail, true)
    assert.equal(detail.author_teacher_id, null)
    assert.equal(detail.author_name, '已重置的教师')
    assert.equal(calls[0].path, LIBRARY_BASE)
    assert.equal(calls[1].url, `${LIBRARY_BASE}/act-anon?version_no=1`)
  } finally {
    globalThis.fetch = originalFetch
  }
  ok('library REST: mixed normal/anonymous list page and anonymous detail preserve explicit null author_teacher_id')
}

console.log(`school-activity-library: ${passed} checks passed`)
