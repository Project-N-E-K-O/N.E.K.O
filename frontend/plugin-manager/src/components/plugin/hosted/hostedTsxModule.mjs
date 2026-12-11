// Shared hosted-TSX module compiler, dependency resolver, and contract guard.
//
// Imported by BOTH:
//   - the browser runtime (tsxRuntime.ts), which calls compileHostedTsxBundle,
//   - the Node check gate (scripts/check-hosted-tsx.mjs), which smoke-compiles
//     surfaces through compileHostedTsxBundle alongside its TypeScript AST checks.
//
// Every module is compiled on its own by Sucrase (`['typescript', 'jsx', 'imports']`,
// or without `jsx` for `.ts`/`.js`) and linked as a CommonJS-style factory.
//
// Module analysis (which relative modules a file imports, whether an import is
// type-only, which export forms it uses) reads the token stream of Sucrase's own
// parser instead of scanning the text. Strings, comments, regular expressions,
// templates and JSX are already whole tokens there, so `/` (division vs regex),
// `<` (JSX vs generic vs comparison) and contextual keywords never have to be
// guessed from the previous character. The backend (`/hosted-ui/source`) only
// over-approximates which files to send; this module is the authority on which
// dependencies a surface really has, and it reports missing files, cycles and
// contract violations with `file:line:column`.
//
// Runtime module contract, enforced before Sucrase compiles anything (installed
// third-party plugins never run `check-hosted-tsx.mjs`):
//   - only `@neko/plugin-ui` (`neko:ui`) and in-plugin relative modules,
//   - no dynamic `import()`,
//   - no `export namespace`, destructured value exports, or multi-declarator
//     `export const a = 1, b = 2` (the export forms that Sucrase 3.x either
//     erases or miscompiles under strict CJS),
//   - no top-level runtime binding named `require`, `exports` or `module`
//     (the linker's factory parameters).

import { transform as sucraseTransform } from 'sucrase'
// Sucrase's own parser (CJS build: the ESM build uses extensionless internal
// imports that Node cannot load). Not a public API: `sucrase` is pinned to a
// patch range in package.json, and the tests below exercise every field used.
import { parse as sucraseParse } from 'sucrase/dist/parser/index.js'
import { isDeclaration, isTopLevelDeclaration } from 'sucrase/dist/parser/tokenizer/index.js'
import { TokenType as tt } from 'sucrase/dist/parser/tokenizer/types.js'

const HOSTED_CODE_EXTENSIONS = ['.tsx', '.ts', '.jsx', '.js']
const NEKO_UI_SPECIFIERS = new Set(['@neko/plugin-ui', 'neko:ui'])

// The linker runs every module as `function(exports, require, module) { ... }`
// and Sucrase's output writes `exports.x` / calls `require(...)`. A top-level
// binding with one of these names would shadow (or, for `module`, redeclare)
// the linker parameter, so it is rejected before compiling.
const LINKER_RESERVED_BINDINGS = new Set(['require', 'exports', 'module'])

const OPEN_TOKEN_TYPES = new Set([tt.braceL, tt.dollarBraceL, tt.parenL, tt.bracketL])
const CLOSE_TOKEN_TYPES = new Set([tt.braceR, tt.parenR, tt.bracketR])
// Tokens that can only start a new top-level statement, so a declaration scan
// never runs on into the next declaration.
const STATEMENT_BOUNDARY_TYPES = new Set([tt.semi, tt.eof, tt._const, tt._let, tt._var, tt._import, tt._export])

const LINE_SEPARATOR = String.fromCharCode(0x2028)
const PARAGRAPH_SEPARATOR = String.fromCharCode(0x2029)

function isJsxHostedPath(path) {
  const clean = String(path || '').split('?', 1)[0]?.split('#', 1)[0] || ''
  if (/\.[jt]s$/i.test(clean)) return false
  return true
}

function isRelativeSpecifier(specifier) {
  return typeof specifier === 'string' && (specifier.startsWith('./') || specifier.startsWith('../'))
}

function lineColumnAt(source, index) {
  let line = 1
  let lineStart = 0
  for (let cursor = 0; cursor < index; cursor += 1) {
    const char = source[cursor]
    if (
      char === '\n'
      || (char === '\r' && source[cursor + 1] !== '\n')
      || char === LINE_SEPARATOR
      || char === PARAGRAPH_SEPARATOR
    ) {
      line += 1
      lineStart = cursor + 1
    }
  }
  return { line, column: index - lineStart + 1 }
}

function locationOf(source, path, index) {
  const { line, column } = lineColumnAt(source, index)
  return `${path}:${line}:${column}`
}

function isStackOverflowError(error) {
  return error instanceof RangeError && /call stack/i.test(String(error.message))
}

function tokenText(source, token) {
  return token ? source.slice(token.start, token.end) : ''
}

// Identifier name as JS sees it: `m\u006fdule` and `m\u{6f}dule` both declare
// `module`, so escapes are decoded before comparing against reserved names.
const IDENTIFIER_ESCAPE_RE = /\\u\{([0-9a-fA-F]+)\}|\\u([0-9a-fA-F]{4})/g

function identifierName(source, token) {
  const raw = tokenText(source, token)
  if (!raw.includes('\\')) return raw
  return raw.replace(IDENTIFIER_ESCAPE_RE, (match, braced, fourDigits) => {
    const codePoint = Number.parseInt(braced || fourDigits, 16)
    // An out-of-range escape cannot name `require` / `exports` / `module`; keep
    // the raw text rather than letting String.fromCodePoint throw a RangeError
    // without a source location.
    return codePoint <= 0x10ffff ? String.fromCodePoint(codePoint) : match
  })
}

function isNameToken(source, token, value) {
  return Boolean(token) && token.type === tt.name && tokenText(source, token) === value
}

function readStringToken(source, token) {
  // The token includes its quotes. Specifiers are plain paths, so only the
  // simple backslash escapes the old reader handled are undone.
  return source.slice(token.start + 1, token.end - 1).replace(/\\(.)/g, '$1')
}

function parseHostedModule(source, path, allowJsx) {
  try {
    const { tokens, scopes } = sucraseParse(source, allowJsx, true, false)
    return { tokens, scopes }
  } catch (error) {
    if (isStackOverflowError(error)) {
      throw new Error(
        `Hosted TSX module ${path} is nested too deeply to scan; flatten deeply nested literals or blocks`,
      )
    }
    const message = error instanceof Error ? error.message : String(error)
    throw new Error(`Hosted TSX syntax error in ${path}: ${message}`)
  }
}

function findMatchingClose(tokens, openIndex) {
  let depth = 0
  for (let index = openIndex; index < tokens.length; index += 1) {
    const type = tokens[index].type
    if (OPEN_TOKEN_TYPES.has(type)) depth += 1
    else if (CLOSE_TOKEN_TYPES.has(type)) {
      depth -= 1
      if (depth === 0) return index
    }
  }
  return -1
}

// Items of a `{ ... }` import/export list, each as its token range. An item is
// type-only when Sucrase marked all of its tokens as type (`type X`,
// `type as as X`, ...): Sucrase applies TypeScript's own disambiguation.
function inspectSpecifierList(tokens, openIndex, closeIndex) {
  const items = []
  let current = []
  for (let index = openIndex + 1; index < closeIndex; index += 1) {
    const token = tokens[index]
    if (token.type === tt.comma) {
      if (current.length > 0) items.push(current)
      current = []
      continue
    }
    current.push(token)
  }
  if (current.length > 0) items.push(current)
  return {
    empty: items.length === 0,
    allTypeOnly: items.length > 0 && items.every((item) => item.every((token) => token.isType)),
  }
}

function makeClause(source, statementToken, specToken, { typeOnly, emptyNamed }) {
  return {
    start: statementToken.start,
    end: specToken.end,
    specifier: readStringToken(source, specToken),
    specStart: specToken.start,
    specEnd: specToken.end,
    specIndex: specToken.start,
    typeOnly,
    emptyNamed,
  }
}

// `import ...` at tokens[index]. Returns { clause } for a static import,
// { dynamic: true } for `import(...)`, or null.
function readImportStatement(source, tokens, index) {
  const importToken = tokens[index]
  const next = tokens[index + 1]
  if (!next) return null
  if (next.type === tt.parenL) return { dynamic: true }

  // TypeScript `import x = require('./y')`, compiled by Sucrase to a require().
  if (next.type === tt.name && tokens[index + 2]?.type === tt.eq) {
    const [requireName, paren, spec] = [tokens[index + 3], tokens[index + 4], tokens[index + 5]]
    if (isNameToken(source, requireName, 'require') && paren?.type === tt.parenL && spec?.type === tt.string) {
      return { clause: makeClause(source, importToken, spec, { typeOnly: false, emptyNamed: false }) }
    }
    return null
  }

  // `import type X from` / `import type { ... } from` / `import type * as ns from`
  // are erased. `import type from './x'` and `import type, { a } from './x'`
  // import a value binding named `type`.
  let statementTypeOnly = false
  if (isNameToken(source, next, 'type')) {
    const after = tokens[index + 2]
    const afterIsFromClause = isNameToken(source, after, 'from') && tokens[index + 3]?.type === tt.string
    statementTypeOnly = Boolean(after)
      && (after.type === tt.braceL || after.type === tt.star || (after.type === tt.name && !afterIsFromClause))
  }

  let hasBinding = false
  let list = null
  for (let cursor = index + 1; cursor < tokens.length; cursor += 1) {
    const token = tokens[cursor]
    if (token.type === tt.string) {
      const typeOnly = statementTypeOnly || (Boolean(list?.allTypeOnly) && !hasBinding)
      // `import type {} from './x'` is erased, not a side-effect import.
      const emptyNamed = !typeOnly && Boolean(list?.empty) && !hasBinding
      return { clause: makeClause(source, importToken, token, { typeOnly, emptyNamed }) }
    }
    if (token.type === tt.braceL) {
      const close = findMatchingClose(tokens, cursor)
      if (close < 0) return null
      list = inspectSpecifierList(tokens, cursor, close)
      cursor = close
      continue
    }
    if (STATEMENT_BOUNDARY_TYPES.has(token.type)) return null
    if (token.type === tt.star) hasBinding = true
    else if (token.type === tt.name) {
      // `from` is the clause separator only right before the specifier string;
      // in `import from, { type T } from './x'` the first `from` is a default binding.
      const isSeparator = isNameToken(source, token, 'from') && tokens[cursor + 1]?.type === tt.string
      if (!isSeparator && !(statementTypeOnly && cursor === index + 1)) hasBinding = true
    }
  }
  return null
}

function findFromSpecifier(source, tokens, index) {
  const fromToken = tokens[index]
  const spec = tokens[index + 1]
  return isNameToken(source, fromToken, 'from') && spec?.type === tt.string ? spec : null
}

// Scan an `export const|let|var` declaration (tokens after the keyword) for a
// second declarator: a top-level comma followed by a declared binding. Type
// tokens (annotations, `as T<A, B>`, `f<A, B>(...)` type arguments) are skipped.
function hasMultipleDeclarators(tokens, startIndex) {
  let depth = 0
  for (let index = startIndex; index < tokens.length; index += 1) {
    const token = tokens[index]
    if (token.isType) continue
    if (OPEN_TOKEN_TYPES.has(token.type)) {
      depth += 1
      continue
    }
    if (CLOSE_TOKEN_TYPES.has(token.type)) {
      depth -= 1
      if (depth < 0) return false
      continue
    }
    if (depth > 0) continue
    if (STATEMENT_BOUNDARY_TYPES.has(token.type)) return false
    if (token.type !== tt.comma) continue
    let nextIndex = index + 1
    while (nextIndex < tokens.length && tokens[nextIndex].isType) nextIndex += 1
    const next = tokens[nextIndex]
    if (!next) return false
    if (isTopLevelDeclaration(next)) return true
    // A destructuring declarator (`, { a } = o` / `, [b] = o`) declares bindings
    // inside the brackets; a bracket that declares nothing belongs to a later
    // expression statement (`export const v = 1` + newline + `f(), [2]`).
    if (next.type === tt.braceL || next.type === tt.bracketL) {
      const close = findMatchingClose(tokens, nextIndex)
      const end = close < 0 ? tokens.length : close
      for (let inner = nextIndex + 1; inner < end; inner += 1) {
        if (isTopLevelDeclaration(tokens[inner])) return true
      }
    }
  }
  return false
}

// `export ...` at tokens[index]. Returns { clause } for a re-export with a
// specifier, { violation: { reason } } for a rejected form, or null.
function readExportStatement(source, tokens, index) {
  const exportToken = tokens[index]
  const next = tokens[index + 1]
  if (!next) return null

  if (exportToken.isType) {
    // `export declare ...` is ambient and erased. Sucrase also erases a value
    // `export namespace`, so its members would silently be undefined.
    if (isNameToken(source, next, 'declare')) return null
    if (isNameToken(source, next, 'namespace') || isNameToken(source, next, 'module')) {
      return { violation: { reason: 'exported namespaces are not supported; export plain values instead' } }
    }
    return null
  }

  // TypeScript `export import Foo = require('./x')` / `export import A = B.C`:
  // Sucrase's CJS transform does not emit a working export for it.
  if (next.type === tt._import) {
    return {
      violation: {
        reason: '`export import ... =` is not supported; import the module, then `export { name }` separately',
      },
    }
  }

  // `export type { ... } [from]` / `export type * [as ns] from`
  if (isNameToken(source, next, 'type')) {
    const after = tokens[index + 2]
    if (after?.type === tt.braceL) {
      const close = findMatchingClose(tokens, index + 2)
      const spec = close >= 0 ? findFromSpecifier(source, tokens, close + 1) : null
      return spec ? { clause: makeClause(source, exportToken, spec, { typeOnly: true, emptyNamed: false }) } : null
    }
    if (after?.type === tt.star) {
      for (let cursor = index + 3; cursor < tokens.length; cursor += 1) {
        const spec = findFromSpecifier(source, tokens, cursor)
        if (spec) return { clause: makeClause(source, exportToken, spec, { typeOnly: true, emptyNamed: false }) }
        if (STATEMENT_BOUNDARY_TYPES.has(tokens[cursor].type)) break
      }
    }
    return null
  }

  // `export * [as ns] from './x'`
  if (next.type === tt.star) {
    for (let cursor = index + 2; cursor < tokens.length; cursor += 1) {
      const spec = findFromSpecifier(source, tokens, cursor)
      if (spec) return { clause: makeClause(source, exportToken, spec, { typeOnly: false, emptyNamed: false }) }
      if (STATEMENT_BOUNDARY_TYPES.has(tokens[cursor].type)) break
    }
    return null
  }

  // `export { ... } [from './x']`
  if (next.type === tt.braceL) {
    const close = findMatchingClose(tokens, index + 1)
    const spec = close >= 0 ? findFromSpecifier(source, tokens, close + 1) : null
    if (!spec) return null
    const list = inspectSpecifierList(tokens, index + 1, close)
    return {
      clause: makeClause(source, exportToken, spec, {
        typeOnly: list.allTypeOnly,
        emptyNamed: list.empty && !list.allTypeOnly,
      }),
    }
  }

  if (next.type === tt._const || next.type === tt._let || next.type === tt._var) {
    const keyword = tokenText(source, next)
    const after = tokens[index + 2]
    if (after?.type === tt._enum) return null
    if (after?.type === tt.braceL || after?.type === tt.bracketL) {
      return { violation: { reason: 'destructured exports are not supported; export a single named binding' } }
    }
    if (hasMultipleDeclarators(tokens, index + 2)) {
      return {
        violation: {
          reason: `multiple declarators in one \`export ${keyword}\` are not supported; split them into separate statements`,
        },
      }
    }
  }
  return null
}

/**
 * Analyze one hosted module from Sucrase's token stream: its static
 * import/re-export clauses, dynamic `import()` positions, export-contract
 * violations, and top-level bindings that would shadow the linker.
 */
// For each token, whether it sits inside a function nested in the module (a
// function body or parameter list). Everything else, including blocks at the
// top of the module, runs in the linker factory's own scope, where a `var`
// is hoisted next to the `exports` / `require` / `module` parameters.
// Linear: a difference array over Sucrase's scope ranges.
function nestedFunctionMask(tokens, scopes) {
  const delta = new Int32Array(tokens.length + 1)
  for (const scope of scopes) {
    if (!scope.isFunctionScope) continue
    if (scope.startTokenIndex === 0 && scope.endTokenIndex >= tokens.length) continue // the module itself
    delta[scope.startTokenIndex] += 1
    delta[Math.min(scope.endTokenIndex, tokens.length)] -= 1
  }
  const inside = new Uint8Array(tokens.length)
  let depth = 0
  for (let index = 0; index < tokens.length; index += 1) {
    depth += delta[index]
    inside[index] = depth > 0 ? 1 : 0
  }
  return inside
}

function analyzeHostedModule(source, path, allowJsx = isJsxHostedPath(path)) {
  const text = String(source ?? '')
  const { tokens, scopes } = parseHostedModule(text, path, allowJsx)
  const inNestedFunction = nestedFunctionMask(tokens, scopes)
  const clauses = []
  const dynamicImports = []
  const exportViolations = []
  const reservedBindings = []

  for (let index = 0; index < tokens.length; index += 1) {
    const token = tokens[index]
    if (token.type === tt._import) {
      if (token.isType) continue // inside `declare module` / ambient code
      const result = readImportStatement(text, tokens, index)
      if (result?.dynamic) dynamicImports.push(token.start)
      else if (result?.clause) clauses.push(result.clause)
      continue
    }
    if (token.type === tt._export) {
      const result = readExportStatement(text, tokens, index)
      if (result?.clause) clauses.push(result.clause)
      else if (result?.violation) exportViolations.push({ ...result.violation, index: token.start })
      continue
    }
    if (
      !token.isType
      && !inNestedFunction[index]
      && (isTopLevelDeclaration(token) || isDeclaration(token))
    ) {
      const name = identifierName(text, token)
      if (LINKER_RESERVED_BINDINGS.has(name)) reservedBindings.push({ name, index: token.start })
    }
  }
  return { source: text, path, clauses, dynamicImports, exportViolations, reservedBindings }
}

function assertNoReservedBindings(analysis) {
  const binding = analysis.reservedBindings[0]
  if (!binding) return
  throw new Error(
    `Unsupported hosted TSX binding: ${locationOf(analysis.source, analysis.path, binding.index)} declares a top-level \`${binding.name}\`. `
    + '`require`, `exports` and `module` are reserved by the hosted module linker; '
    + `rename it (for example \`${binding.name}Value\`).`,
  )
}

function assertNoExportViolations(analysis) {
  const violation = analysis.exportViolations[0]
  if (!violation) return
  throw new Error(
    `Unsupported hosted TSX export at ${locationOf(analysis.source, analysis.path, violation.index)}: ${violation.reason}`,
  )
}

function assertNoDynamicImports(analysis) {
  const index = analysis.dynamicImports[0]
  if (index === undefined) return
  throw new Error(
    `Dynamic import is not supported in hosted TSX (${locationOf(analysis.source, analysis.path, index)}); use a static relative import`,
  )
}

function assertNoBareImports(analysis) {
  for (const clause of analysis.clauses) {
    const specifier = clause.specifier
    if (clause.typeOnly) continue
    if (isRelativeSpecifier(specifier) || NEKO_UI_SPECIFIERS.has(specifier)) continue
    const what = specifier ? `bare module '${specifier}'` : 'an empty module specifier'
    throw new Error(
      `Unsupported hosted TSX import at ${locationOf(analysis.source, analysis.path, clause.specIndex)}: `
      + `${what} cannot resolve inside the surface iframe; import only relative helpers and '@neko/plugin-ui'`,
    )
  }
}

function normalizeHostedPath(path) {
  const parts = []
  for (const segment of String(path || '').replace(/\\/g, '/').split('/')) {
    if (!segment || segment === '.') continue
    if (segment === '..') {
      if (parts.length === 0) {
        throw new Error(`Hosted TSX path escapes root: ${path}`)
      }
      parts.pop()
      continue
    }
    parts.push(segment)
  }
  return parts.join('/')
}

function dirnameHostedPath(path) {
  const normalized = normalizeHostedPath(path)
  const index = normalized.lastIndexOf('/')
  return index >= 0 ? normalized.slice(0, index) : ''
}

function resolveHostedImport(analysis, clause, modulesByPath) {
  const specifier = clause.specifier
  const cleanSpecifier = specifier.split('?', 1)[0]?.split('#', 1)[0] || ''
  const dir = dirnameHostedPath(analysis.path)
  const base = normalizeHostedPath(dir ? `${dir}/${cleanSpecifier}` : cleanSpecifier)
  const candidates = [
    base,
    ...HOSTED_CODE_EXTENSIONS.map((extension) => `${base}${extension}`),
    ...HOSTED_CODE_EXTENSIONS.map((extension) => `${base}/index${extension}`),
  ]
  const resolved = candidates.find((candidate) => modulesByPath.has(candidate))
  if (!resolved) {
    throw new Error(
      `Missing hosted TSX dependency: ${specifier} (from ${locationOf(analysis.source, analysis.path, clause.specIndex)}); `
      + `no ${HOSTED_CODE_EXTENSIONS.join('/')} file or index file at '${base}' inside the plugin`,
    )
  }
  return resolved
}

function sourceCommentPath(path) {
  return path.replace(/\*\//g, '* /')
}

function preserveLineBreaksSideEffectImport(source, clause) {
  const original = source.slice(clause.start, clause.end)
  const specLiteral = source.slice(clause.specStart, clause.specEnd)
  const replacement = `import ${specLiteral}`
  const lineBreaks = (original.match(/\r\n|\r|\n/g) || []).join('')
  return `${replacement}${lineBreaks}`
}

// Sucrase drops `import {} from './x'` / `export {} from './x'`; ESM still runs
// `./x` for its side effects, so rewrite them to `import './x'` first.
function rewriteEmptySideEffectClauses(source, moduleClauses) {
  const emptyClauses = moduleClauses.filter((clause) => clause.emptyNamed)
  if (emptyClauses.length === 0) return source
  let out = ''
  let cursor = 0
  for (const clause of emptyClauses) {
    out += source.slice(cursor, clause.start)
    out += preserveLineBreaksSideEffectImport(source, clause)
    cursor = clause.end
  }
  return out + source.slice(cursor)
}

function compileSingleHostedModule(source, modulePath, moduleClauses) {
  const allowJsx = isJsxHostedPath(modulePath)
  const preparedSource = rewriteEmptySideEffectClauses(source, moduleClauses)
  const transforms = allowJsx ? ['typescript', 'jsx', 'imports'] : ['typescript', 'imports']
  return sucraseTransform(preparedSource, {
    transforms,
    jsxPragma: 'h',
    jsxFragmentPragma: 'Fragment',
    production: true,
    filePath: modulePath,
  }).code
}

/**
 * Compile and link a hosted TSX entry and its relative dependencies into a
 * self-contained JavaScript bundle defining `__Panel` (the entry's default
 * exported component, falling back to a local `Panel` function if no default
 * export was emitted).
 *
 * `dependencies` may contain more files than the entry needs (the backend
 * over-approximates); only modules reachable through real imports are linked.
 */
export function compileHostedTsxBundle(source, dependencies = [], entryPath = 'entry.tsx') {
  const normalizedEntryPath = normalizeHostedPath(entryPath || 'entry.tsx')
  const dependenciesByPath = new Map()
  for (const dependency of dependencies) {
    if (!dependency || typeof dependency.source !== 'string') continue
    const normalizedPath = normalizeHostedPath(String(dependency.path || 'inline'))
    if (dependenciesByPath.has(normalizedPath)) {
      throw new Error(`Duplicate hosted TSX dependency path: ${normalizedPath}`)
    }
    dependenciesByPath.set(normalizedPath, dependency.source)
  }

  const allModulesByPath = new Map(dependenciesByPath)
  if (!allModulesByPath.has(normalizedEntryPath)) {
    allModulesByPath.set(normalizedEntryPath, String(source ?? ''))
  }

  const analysisByPath = new Map()
  const resolutionTable = Object.create(null)
  resolutionTable.__root__ = Object.create(null)
  resolutionTable.__root__[normalizedEntryPath] = normalizedEntryPath

  const orderedPaths = []
  const visited = new Set()
  const visiting = []

  // `importedAt` is a thunk: the location is only computed (an O(file) line
  // count) when a cycle is actually reported, not once per import.
  function inspectAndVisit(modulePath, importedAt) {
    if (visited.has(modulePath)) return
    const cycleStart = visiting.indexOf(modulePath)
    if (cycleStart >= 0) {
      const cycle = [...visiting.slice(cycleStart), modulePath].join(' -> ')
      throw new Error(`Circular hosted TSX dependency: ${cycle} (closed by the import at ${importedAt()})`)
    }
    const modSource = modulePath === normalizedEntryPath ? String(source ?? '') : allModulesByPath.get(modulePath)
    if (typeof modSource !== 'string') return

    const analysis = analyzeHostedModule(modSource, modulePath)
    assertNoReservedBindings(analysis)
    assertNoExportViolations(analysis)
    assertNoDynamicImports(analysis)
    assertNoBareImports(analysis)
    analysisByPath.set(modulePath, analysis)

    const moduleResolutions = Object.create(null)
    resolutionTable[modulePath] = moduleResolutions

    visiting.push(modulePath)
    for (const clause of analysis.clauses) {
      if (clause.typeOnly || !isRelativeSpecifier(clause.specifier)) continue
      const resolved = resolveHostedImport(analysis, clause, allModulesByPath)
      moduleResolutions[clause.specifier] = resolved
      inspectAndVisit(resolved, () => locationOf(analysis.source, modulePath, clause.specIndex))
    }
    visiting.pop()
    visited.add(modulePath)
    orderedPaths.push(modulePath)
  }

  inspectAndVisit(normalizedEntryPath, () => normalizedEntryPath)

  const factoryEntries = orderedPaths.map((modulePath) => {
    const analysis = analysisByPath.get(modulePath)
    const compiled = compileSingleHostedModule(analysis.source, modulePath, analysis.clauses)
    const isEntry = modulePath === normalizedEntryPath
    const fallbackTail = isEntry
      ? '\n  if (exports.default === undefined && typeof Panel === "function") { exports.default = Panel; }'
      : ''
    // ESM evaluates every static dependency before the importing module body,
    // while Sucrase leaves each `require()` where its `import` was. Requiring the
    // module's runtime relative dependencies up front, in source order, restores
    // that ordering; the later in-place `require()` calls hit the cache.
    // Type-only clauses are not in `resolutionTable` and are never run.
    // `"use strict"` is repeated first because the prelude would otherwise stop
    // Sucrase's own prologue from being a directive.
    // The factory parameters `exports` / `require` / `module` cannot be shadowed:
    // top-level bindings with those names are rejected above.
    const staticDependencyPrelude = Object.keys(resolutionTable[modulePath] || {})
      .map((specifier) => `require(${JSON.stringify(specifier)});\n`)
      .join('')
    return `/* hosted module: ${sourceCommentPath(modulePath)} */
__factories[${JSON.stringify(modulePath)}] = function(exports, require, module) {
"use strict";
${staticDependencyPrelude}${compiled}${fallbackTail}
};`
  })

  return `const __factories = Object.create(null);
const __cache = Object.create(null);
const __resolutionMap = ${JSON.stringify(resolutionTable)};
function __requireFrom(fromPath) {
  return function __require(specifier) {
    if (specifier === "@neko/plugin-ui" || specifier === "neko:ui") {
      return window.NekoUiKit;
    }
    const byFrom = __resolutionMap[fromPath];
    const resolved = byFrom && byFrom[specifier];
    if (!resolved || !__factories[resolved]) {
      throw new Error("Missing hosted TSX dependency: " + specifier + " (from " + fromPath + ")");
    }
    let record = __cache[resolved];
    if (!record) {
      record = { exports: {} };
      __cache[resolved] = record;
      __factories[resolved](record.exports, __requireFrom(resolved), record);
    }
    return record.exports;
  };
}
${factoryEntries.join('\n')}
const __entryExports = __requireFrom("__root__")(${JSON.stringify(normalizedEntryPath)});
const __Panel = __entryExports && typeof __entryExports.default === "function" ? __entryExports.default : null;`
}

/**
 * Compatibility alias returning a pre-compiled self-contained JS bundle.
 */
export function bundleHostedTsxSource(source, dependencies = [], entryPath = 'entry.tsx') {
  return compileHostedTsxBundle(source, dependencies, entryPath)
}

function analysisPath(path, allowJsx) {
  if (path) return path
  return allowJsx === false ? 'module.ts' : 'module.tsx'
}

/**
 * Collect a hosted module's relative import/re-export specifiers, split into
 * runtime (bundled) and type-only (erased) sets. Throws on dynamic `import()`.
 */
export function findHostedRelativeImportSpecifiers(source, { allowJsx = true, path } = {}) {
  const analysis = analyzeHostedModule(source, analysisPath(path, allowJsx), allowJsx)
  assertNoDynamicImports(analysis)
  const runtime = []
  const typeOnly = []
  for (const clause of analysis.clauses) {
    if (!isRelativeSpecifier(clause.specifier)) continue
    if (clause.typeOnly) typeOnly.push(clause.specifier)
    else runtime.push(clause.specifier)
  }
  return { runtime, typeOnly }
}

/**
 * Throw if a hosted module declares a top-level runtime binding named
 * `require`, `exports` or `module` (variables, functions, classes, enums,
 * import bindings, destructured names). Type-only declarations are erased and
 * allowed; nested scopes are unaffected.
 */
export function assertHostedReservedBindings(source, { allowJsx = true, path } = {}) {
  assertNoReservedBindings(analyzeHostedModule(source, analysisPath(path, allowJsx), allowJsx))
}

/**
 * Throw if a hosted module uses an export form that Sucrase's CJS module
 * transform erases or miscompiles under strict mode.
 */
export function assertHostedExportContract(source, { allowJsx = true, path } = {}) {
  assertNoExportViolations(analyzeHostedModule(source, analysisPath(path, allowJsx), allowJsx))
}

/**
 * Throw if a hosted module uses dynamic `import()` or imports/re-exports a bare
 * external runtime module other than `@neko/plugin-ui` / `neko:ui`.
 */
export function assertHostedImportContract(source, { allowJsx = true, path } = {}) {
  const analysis = analyzeHostedModule(source, analysisPath(path, allowJsx), allowJsx)
  assertNoDynamicImports(analysis)
  assertNoBareImports(analysis)
}
