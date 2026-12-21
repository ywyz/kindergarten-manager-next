/**
 * Vue regression baseline runner.
 *
 * Discovers every *.test.mjs under frontend/src, runs each file in its own
 * Node process from the frontend directory, forwards stdout/stderr verbatim
 * while recording it, and fails on nonzero/abnormal exits, any [Vue warn]
 * output, or test code that hides warnings.
 */
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'

const scriptDir = path.dirname(fileURLToPath(import.meta.url))
const frontendDir = path.resolve(scriptDir, '..')
const srcDir = path.join(frontendDir, 'src')
const VUE_WARN_PATTERN = /\[Vue\s+warn\]/
const GLOBAL_CONSOLE_OWNERS = new Set(['globalThis', 'window', 'self', 'global'])
const ASSIGNMENT_KINDS = new Set([
  ts.SyntaxKind.EqualsToken,
  ts.SyntaxKind.PlusEqualsToken,
  ts.SyntaxKind.MinusEqualsToken,
  ts.SyntaxKind.AsteriskEqualsToken,
  ts.SyntaxKind.AsteriskAsteriskEqualsToken,
  ts.SyntaxKind.SlashEqualsToken,
  ts.SyntaxKind.PercentEqualsToken,
  ts.SyntaxKind.LessThanLessThanEqualsToken,
  ts.SyntaxKind.GreaterThanGreaterThanEqualsToken,
  ts.SyntaxKind.GreaterThanGreaterThanGreaterThanEqualsToken,
  ts.SyntaxKind.AmpersandEqualsToken,
  ts.SyntaxKind.BarEqualsToken,
  ts.SyntaxKind.CaretEqualsToken,
  ts.SyntaxKind.BarBarEqualsToken,
  ts.SyntaxKind.AmpersandAmpersandEqualsToken,
  ts.SyntaxKind.QuestionQuestionEqualsToken,
])

function toPosix(value) {
  return value.split(path.sep).join('/')
}

function compareText(left, right) {
  if (left < right) return -1
  if (left > right) return 1
  return 0
}

function discoverTestFiles() {
  const files = []

  function walk(directory) {
    const entries = fs.readdirSync(directory, { withFileTypes: true })
    entries.sort((left, right) => compareText(left.name, right.name))
    for (const entry of entries) {
      const fullPath = path.join(directory, entry.name)
      if (entry.isDirectory()) {
        walk(fullPath)
      } else if (entry.isFile() && entry.name.endsWith('.test.mjs')) {
        files.push({
          file: fullPath,
          rel: toPosix(path.relative(frontendDir, fullPath)),
        })
      }
    }
  }

  walk(srcDir)
  files.sort((left, right) => compareText(left.rel, right.rel))
  return files
}

function unwrapParentheses(node) {
  let current = node
  while (current && ts.isParenthesizedExpression(current)) {
    current = current.expression
  }
  return current
}

function staticString(node) {
  const expression = unwrapParentheses(node)
  if (!expression) return null
  if (ts.isStringLiteral(expression) || ts.isNoSubstitutionTemplateLiteral(expression)) {
    return expression.text
  }
  return null
}

function staticPropertyName(name) {
  if (!name) return null
  if (ts.isIdentifier(name) || ts.isPrivateIdentifier(name)) return name.text
  if (ts.isStringLiteral(name) || ts.isNoSubstitutionTemplateLiteral(name)) return name.text
  if (ts.isComputedPropertyName(name)) return staticString(name.expression)
  return null
}

function staticMemberName(node) {
  const expression = unwrapParentheses(node)
  if (!expression) return null
  if (ts.isPropertyAccessExpression(expression)) {
    return ts.isIdentifier(expression.name) || ts.isPrivateIdentifier(expression.name)
      ? expression.name.text
      : null
  }
  if (ts.isElementAccessExpression(expression)) {
    return staticString(expression.argumentExpression)
  }
  return null
}

function memberObject(node) {
  const expression = unwrapParentheses(node)
  if (ts.isPropertyAccessExpression(expression) || ts.isElementAccessExpression(expression)) {
    return unwrapParentheses(expression.expression)
  }
  return null
}

function isGlobalOwner(node) {
  const expression = unwrapParentheses(node)
  return ts.isIdentifier(expression) && GLOBAL_CONSOLE_OWNERS.has(expression.text)
}

function isConsoleObject(node) {
  const expression = unwrapParentheses(node)
  if (!expression) return false
  if (ts.isIdentifier(expression) && expression.text === 'console') return true
  if (staticMemberName(expression) === 'console') {
    return isGlobalOwner(memberObject(expression))
  }
  return false
}

function isConsoleWarnExpression(node) {
  const expression = unwrapParentheses(node)
  if (staticMemberName(expression) !== 'warn') return false
  return isConsoleObject(memberObject(expression))
}

function isProcessEnv(node) {
  const expression = unwrapParentheses(node)
  if (!expression || staticMemberName(expression) !== 'env') return false
  const owner = memberObject(expression)
  return ts.isIdentifier(owner) && owner.text === 'process'
}

function isNullish(node) {
  const expression = unwrapParentheses(node)
  if (!expression) return true
  if (expression.kind === ts.SyntaxKind.NullKeyword) return true
  if (ts.isIdentifier(expression) && expression.text === 'undefined') return true
  if (
    ts.isVoidExpression(expression) &&
    ts.isNumericLiteral(expression.expression) &&
    expression.expression.text === '0'
  ) {
    return true
  }
  return false
}

function isFunctionValue(node, functionNames) {
  const expression = unwrapParentheses(node)
  if (!expression) return false
  if (ts.isArrowFunction(expression) || ts.isFunctionExpression(expression)) return true
  if (ts.isIdentifier(expression)) return functionNames.has(expression.text)
  return false
}

function isAssignmentOperator(kind) {
  return ASSIGNMENT_KINDS.has(kind)
}

function collectFunctionVariables(sourceFile) {
  const names = new Set()

  function visit(node) {
    if (ts.isVariableDeclaration(node)) {
      const name = unwrapParentheses(node.name)
      if (
        ts.isIdentifier(name) &&
        node.initializer &&
        (ts.isArrowFunction(unwrapParentheses(node.initializer)) ||
          ts.isFunctionExpression(unwrapParentheses(node.initializer)))
      ) {
        names.add(name.text)
      }
    } else if (ts.isFunctionDeclaration(node) && node.name) {
      names.add(node.name.text)
    } else if (
      ts.isBinaryExpression(node) &&
      isAssignmentOperator(node.operatorToken.kind)
    ) {
      const left = unwrapParentheses(node.left)
      if (
        ts.isIdentifier(left) &&
        (ts.isArrowFunction(unwrapParentheses(node.right)) ||
          ts.isFunctionExpression(unwrapParentheses(node.right)))
      ) {
        names.add(left.text)
      }
    }
    ts.forEachChild(node, visit)
  }

  ts.forEachChild(sourceFile, visit)
  return names
}

function collectSavedWarnAliases(sourceFile) {
  const aliases = new Set()

  function visit(node) {
    if (
      ts.isVariableDeclaration(node) &&
      ts.isIdentifier(node.name) &&
      node.initializer &&
      isConsoleWarnExpression(node.initializer)
    ) {
      aliases.add(node.name.text)
    } else if (
      ts.isBinaryExpression(node) &&
      isAssignmentOperator(node.operatorToken.kind)
    ) {
      const left = unwrapParentheses(node.left)
      if (ts.isIdentifier(left) && isConsoleWarnExpression(node.right)) {
        aliases.add(left.text)
      }
    }
    ts.forEachChild(node, visit)
  }

  ts.forEachChild(sourceFile, visit)
  return aliases
}

function objectLiteralHasWarnMember(node) {
  const expression = unwrapParentheses(node)
  if (!ts.isObjectLiteralExpression(expression)) return false
  return expression.properties.some((property) => {
    if (
      ts.isPropertyAssignment(property) ||
      ts.isMethodDeclaration(property) ||
      ts.isShorthandPropertyAssignment(property)
    ) {
      return staticPropertyName(property.name) === 'warn'
    }
    return false
  })
}

function findHiddenWarningBehavior(fileName, source) {
  const sourceFile = ts.createSourceFile(
    fileName,
    source,
    ts.ScriptTarget.Latest,
    true,
    ts.ScriptKind.JS,
  )
  const violations = []
  const functionNames = collectFunctionVariables(sourceFile)
  const savedWarnAliases = collectSavedWarnAliases(sourceFile)
  const suppressedStubObjects = new WeakSet()

  function report(node, message) {
    const position = sourceFile.getLineAndCharacterOfPosition(node.getStart(sourceFile))
    violations.push({ line: position.line + 1, message })
  }

  function isRestoredWarnValue(node) {
    const expression = unwrapParentheses(node)
    if (isConsoleWarnExpression(expression)) return true
    return ts.isIdentifier(expression) && savedWarnAliases.has(expression.text)
  }

  function checkAssignment(node) {
    if (!isAssignmentOperator(node.operatorToken.kind)) return
    const left = unwrapParentheses(node.left)
    const targetName = staticMemberName(left)

    if (targetName === 'warn' && isConsoleObject(memberObject(left))) {
      if (!isRestoredWarnValue(node.right)) {
        report(node, 'console.warn is reassigned, hiding Vue warnings')
      }
      return
    }

    if (targetName === 'warnHandler') {
      if (!isNullish(node.right)) {
        report(node, 'config.warnHandler is reassigned, hiding Vue warnings')
      }
      return
    }

    if (targetName === 'NODE_ENV' && isProcessEnv(memberObject(left))) {
      if (staticString(node.right)?.trim().toLowerCase() === 'production') {
        report(node, 'NODE_ENV is forced to production inside a test')
      }
    }
  }

  function checkCall(node) {
    const callee = unwrapParentheses(node.expression)
    if (!ts.isPropertyAccessExpression(callee)) return
    const receiver = unwrapParentheses(callee.expression)
    if (!ts.isIdentifier(receiver)) return
    const method = callee.name.text
    const args = node.arguments

    if (receiver.text === 'Object' || receiver.text === 'Reflect') {
      if (
        method === 'defineProperty' &&
        args.length >= 2 &&
        isConsoleObject(args[0]) &&
        staticString(args[1]) === 'warn'
      ) {
        report(node, 'console.warn is redefined, hiding Vue warnings')
        return
      }
      if (
        method === 'defineProperties' &&
        args.length >= 2 &&
        isConsoleObject(args[0]) &&
        objectLiteralHasWarnMember(args[1])
      ) {
        report(node, 'console.warn is redefined, hiding Vue warnings')
        suppressedStubObjects.add(unwrapParentheses(args[1]))
        return
      }
      if (
        method === 'assign' &&
        receiver.text === 'Object' &&
        args.length >= 2 &&
        isProcessEnv(args[0])
      ) {
        for (let index = 1; index < args.length; index += 1) {
          const argument = unwrapParentheses(args[index])
          if (!ts.isObjectLiteralExpression(argument)) continue
          const forcesProduction = argument.properties.some((property) => {
            if (!ts.isPropertyAssignment(property)) return false
            return (
              staticPropertyName(property.name) === 'NODE_ENV' &&
              staticString(property.initializer)?.trim().toLowerCase() === 'production'
            )
          })
          if (forcesProduction) {
            report(node, 'NODE_ENV is forced to production inside a test')
            return
          }
        }
      }
    }
  }

  function checkObjectLiteral(node) {
    const suppressWarnStub = suppressedStubObjects.has(node)
    for (const property of node.properties) {
      if (ts.isPropertyAssignment(property)) {
        const name = staticPropertyName(property.name)
        if (name === 'warnHandler') {
          if (!isNullish(property.initializer)) {
            report(property, 'warnHandler is configured, hiding Vue warnings')
          }
        } else if (name === 'warn' && !suppressWarnStub) {
          if (isFunctionValue(property.initializer, functionNames)) {
            report(property, 'custom console.warn stub hides Vue warnings')
          }
        } else if (name === 'console') {
          const inner = unwrapParentheses(property.initializer)
          if (ts.isObjectLiteralExpression(inner) && objectLiteralHasWarnMember(inner)) {
            report(property, 'custom console.warn stub hides Vue warnings')
            suppressedStubObjects.add(inner)
          }
        }
      } else if (ts.isMethodDeclaration(property)) {
        const name = staticPropertyName(property.name)
        if (name === 'warnHandler') {
          report(property, 'warnHandler method is configured, hiding Vue warnings')
        } else if (name === 'warn' && !suppressWarnStub) {
          report(property, 'custom console.warn stub hides Vue warnings')
        }
      } else if (ts.isShorthandPropertyAssignment(property)) {
        const name = property.name.text
        if (name === 'warn' && !suppressWarnStub && functionNames.has(name)) {
          report(property, 'custom console.warn stub hides Vue warnings')
        } else if (name === 'warnHandler' && functionNames.has(name)) {
          report(property, 'warnHandler is configured, hiding Vue warnings')
        }
      }
    }
  }

  function visit(node) {
    if (ts.isBinaryExpression(node)) {
      checkAssignment(node)
    } else if (ts.isDeleteExpression(node)) {
      if (isConsoleWarnExpression(node.expression)) {
        report(node, 'console.warn is deleted, hiding Vue warnings')
      }
    } else if (ts.isCallExpression(node)) {
      checkCall(node)
    } else if (ts.isObjectLiteralExpression(node)) {
      checkObjectLiteral(node)
    }
    ts.forEachChild(node, visit)
  }

  ts.forEachChild(sourceFile, visit)
  return violations
}

function runTestFile(testCase) {
  return new Promise((resolve) => {
    const stdoutChunks = []
    const stderrChunks = []
    let spawnError = null
    let settled = false

    const finish = (code, signal) => {
      if (settled) return
      settled = true
      resolve({
        code,
        signal,
        error: spawnError,
        stdout: Buffer.concat(stdoutChunks).toString('utf8'),
        stderr: Buffer.concat(stderrChunks).toString('utf8'),
      })
    }

    let child
    try {
      child = spawn(process.execPath, [testCase.rel], {
        cwd: frontendDir,
        env: { ...process.env, NODE_ENV: 'development' },
        stdio: ['ignore', 'pipe', 'pipe'],
        windowsHide: true,
      })
    } catch (error) {
      spawnError = error
      finish(null, null)
      return
    }

    child.on('error', (error) => {
      spawnError = error
      if (child.pid === undefined) finish(null, null)
    })

    const forward = (source, target, chunks) => {
      source.on('data', (chunk) => {
        const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)
        chunks.push(buffer)
        if (!target.write(buffer)) {
          source.pause()
          target.once('drain', () => source.resume())
        }
      })
    }

    forward(child.stdout, process.stdout, stdoutChunks)
    forward(child.stderr, process.stderr, stderrChunks)

    child.on('close', (code, signal) => {
      finish(code, signal)
    })
  })
}

const REQUIRED_SUCCESS_OUTPUT = new Map([
  [
    'src/d1/workbench-calendar-authoritative.test.mjs',
    {
      marker: 'workbench-calendar-authoritative: 73049 daily rows and selected boundaries passed',
      missingReason:
        'missing authoritative success output "workbench-calendar-authoritative: 73049 daily rows and selected boundaries passed" (set HKO_CALENDAR_SOURCE_DIR to the complete 200-file HKO raw cache; SKIP is not an authoritative pass)',
    },
  ],
  [
    'src/d1/workbench-calendar.test.mjs',
    {
      marker: 'workbench-calendar: 7 checks passed',
      missingReason:
        'missing final success output "workbench-calendar: 7 checks passed" (KGM_CALENDAR_TZ_PROBE=1 exits early with probe JSON; run the full test without KGM_CALENDAR_TZ_PROBE=1)',
    },
  ],
])

function hasOutputLine(text, line) {
  const escaped = line.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return new RegExp(`(?:^|\\r?\\n)${escaped}(?:\\r?\\n|$)`).test(text)
}

function describeFailure(testCase, violations, run) {
  const reasons = []
  for (const violation of violations) {
    reasons.push(`hidden warning behavior at line ${violation.line}: ${violation.message}`)
  }
  if (run.error) {
    reasons.push(`failed to start: ${run.error.message}`)
  } else if (run.signal) {
    reasons.push(`terminated by signal ${run.signal}`)
  } else if (run.code !== 0) {
    reasons.push(run.code === null ? 'did not exit normally' : `exited with code ${run.code}`)
  }
  const warnStreams = []
  if (VUE_WARN_PATTERN.test(run.stdout)) warnStreams.push('stdout')
  if (VUE_WARN_PATTERN.test(run.stderr)) warnStreams.push('stderr')
  if (warnStreams.length > 0) {
    reasons.push(`[Vue warn] detected in ${warnStreams.join(' and ')}`)
  } else if (
    VUE_WARN_PATTERN.test(run.stdout + run.stderr) ||
    VUE_WARN_PATTERN.test(run.stderr + run.stdout)
  ) {
    reasons.push('[Vue warn] detected across stdout and stderr')
  }
  const requiredOutput = REQUIRED_SUCCESS_OUTPUT.get(testCase.rel)
  if (requiredOutput && !hasOutputLine(run.stdout, requiredOutput.marker)) {
    reasons.push(requiredOutput.missingReason)
  }
  return reasons
}

async function main() {
  let testCases
  try {
    testCases = discoverTestFiles()
  } catch (error) {
    console.error(`Vue baseline: failed to discover tests under ${toPosix(path.relative(process.cwd(), srcDir)) || srcDir}: ${error.message}`)
    process.exitCode = 1
    return
  }

  if (testCases.length === 0) {
    process.stdout.write('=== Vue baseline summary ===\n')
    process.stdout.write('No *.test.mjs files discovered under frontend/src.\n')
    process.stdout.write('Discovered 0 test files: 0 passed, 0 failed.\n')
    process.stdout.write('Vue baseline result: FAIL\n')
    process.exitCode = 1
    return
  }

  process.stdout.write(`Vue baseline: discovered ${testCases.length} test files under frontend/src\n`)

  const results = []
  for (const testCase of testCases) {
    let violations = []
    try {
      const source = fs.readFileSync(testCase.file, 'utf8')
      violations = findHiddenWarningBehavior(testCase.rel, source)
    } catch (error) {
      violations = [{ line: 1, message: `failed to read test source: ${error.message}` }]
    }

    process.stdout.write(`\n[baseline] ${testCase.rel}\n`)
    const run = await runTestFile(testCase)
    const reasons = describeFailure(testCase, violations, run)
    results.push({ rel: testCase.rel, reasons })
  }

  const failed = results.filter((result) => result.reasons.length > 0)
  process.stdout.write('\n=== Vue baseline summary ===\n')
  for (const result of results) {
    if (result.reasons.length === 0) {
      process.stdout.write(`PASS ${result.rel}\n`)
    } else {
      process.stdout.write(`FAIL ${result.rel}\n`)
      for (const reason of result.reasons) {
        process.stdout.write(`     - ${reason}\n`)
      }
    }
  }
  process.stdout.write(
    `\nDiscovered ${results.length} test files: ${results.length - failed.length} passed, ${failed.length} failed.\n`,
  )
  if (failed.length > 0) {
    process.stdout.write('Vue baseline result: FAIL\n')
    process.exitCode = 1
  } else {
    process.stdout.write('Vue baseline result: PASS\n')
  }
}

const nodeEnv = String(process.env.NODE_ENV ?? '').trim().toLowerCase()
if (nodeEnv === 'production') {
  console.error('Vue baseline: refusing to run with NODE_ENV=production; tests must use the development Vue build.')
  process.exitCode = 1
} else {
  await main()
}
