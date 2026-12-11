// Shared hosted-TSX module compiler, dependency resolver, and contract guard.
//
// Imported by BOTH:
//   - the browser runtime (tsxRuntime.ts), which calls compileHostedTsxBundle,
//   - the Node check gate (scripts/check-hosted-tsx.mjs), which smoke-compiles
//     surfaces through compileHostedTsxBundle alongside its TypeScript AST checks.
//
// Why per-module Sucrase compilation instead of raw-TSX text rewriting:
//   1. `sucrase` is already shipped in the browser runtime. Compiling each module
//      with `['typescript', 'jsx', 'imports']` (or `['typescript', 'imports']` for
//      `.ts`/`.js`) delegates JSX text, TS generics, template interpolations,
//      regex literals, live export bindings, re-exports, and `export default` to a
//      real compiler instead of fragile regex/string surgery.
//   2. Installed third-party plugins never run `check-hosted-tsx.mjs`, and the
//      Python backend only resolves relative files on disk. Therefore this module
//      enforces the runtime module contract up front before Sucrase runs:
//        - only `@neko/plugin-ui` (`neko:ui`) and in-plugin relative modules,
//        - no dynamic `import()`,
//        - no `export namespace`, destructured value exports, or multi-declarator
//          `export const a = 1, b = 2` (the three TS/ES export forms that Sucrase
//          3.x either erases or miscompiles under strict CJS).

import { transform as sucraseTransform } from 'sucrase'
// Sucrase's own parser (CJS build: the ESM build uses extensionless internal
// imports that Node cannot load). Its identifier roles say exactly which names
// a module declares at top level, which a text scanner cannot.
import { parse as sucraseParse } from 'sucrase/dist/parser/index.js'
import { isTopLevelDeclaration } from 'sucrase/dist/parser/tokenizer/index.js'

const HOSTED_CODE_EXTENSIONS = ['.tsx', '.ts', '.jsx', '.js']

const EXPR_PREFIX_PUNCT = new Set([
  '=', '=>', '(', '[', '{', ',', ':', ';', '!', '?', '&', '|', '^', '~', '+', '-', '*', '%', '<', '>',
])
const JSX_PREFIX_PUNCT = new Set([
  '=', '=>', '(', '[', '{', ',', ':', ';', '!', '?', '&', '|', '^', '~', '+', '-', '*', '%',
])
const EXPR_PREFIX_KEYWORDS = new Set([
  'return', 'throw', 'case', 'typeof', 'void', 'delete',
  'await', 'yield', 'in', 'instanceof', 'new', 'of', 'else', 'do',
])
// `new <T>(...)` is always a TypeScript construct signature or generic `new`, never JSX.
const JSX_PREFIX_KEYWORDS = new Set([
  'return', 'throw', 'case', 'typeof', 'void', 'delete',
  'await', 'yield', 'in', 'instanceof', 'of', 'else', 'do',
])
const TYPE_CONTINUATION_PREV = new Set([
  '=', '|', '&', '=>', '?', ':', 'extends', 'keyof', 'typeof',
  'readonly', 'infer', 'is', 'asserts', 'in', 'out', 'new', '.',
])
const TYPE_BRACE_PREFIX = new Set([
  ':', '=', '=>', '|', '&', '?', '<', '(', '[', ',', 'extends', 'keyof', 'readonly',
])
const CONTINUATION_OPERATORS = new Set([
  '=', '=>', '+', '-', '*', '%', '&', '|', '^', '?', ':', '.', ',', '(', '[', '{', '!', '~',
])

// ECMAScript IdentifierStart / IdentifierPart (ID_Start / ID_Continue plus `$`,
// `_`, ZWNJ, ZWJ). Mirrors `_hosted_is_identifier_start/char` in the Python
// dependency collector (ui_query_service.py).
const IDENTIFIER_START_RE = /^[\p{ID_Start}$_]$/u
const IDENTIFIER_CHAR_RE = /^[\p{ID_Continue}$_\u200c\u200d]$/u
// ECMAScript LineTerminator: LF, CR, LS (U+2028), PS (U+2029).
const LINE_TERMINATOR_RE = /[\n\r\u2028\u2029]/

function isIdentifierStart(value) {
  return Boolean(value) && IDENTIFIER_START_RE.test(value)
}

function isIdentifierChar(value) {
  return Boolean(value) && IDENTIFIER_CHAR_RE.test(value)
}

function isLineTerminator(value) {
  return value === '\n' || value === '\r' || value === '\u2028' || value === '\u2029'
}

function isJsxHostedPath(path) {
  const clean = String(path || '').split('?', 1)[0]?.split('#', 1)[0] || ''
  if (/\.[jt]s$/i.test(clean)) return false
  return true
}

// Identifiers may contain supplementary-plane code points (e.g. U+10400), which
// are two UTF-16 code units; read whole code points, not `source[index]`.
function codePointStringAt(source, index) {
  if (index < 0 || index >= source.length) return ''
  return String.fromCodePoint(source.codePointAt(index))
}

function codePointStringBefore(source, index) {
  if (index <= 0) return ''
  const low = source.charCodeAt(index - 1)
  if (low >= 0xdc00 && low <= 0xdfff && index >= 2) {
    const high = source.charCodeAt(index - 2)
    if (high >= 0xd800 && high <= 0xdbff) return source.slice(index - 2, index)
  }
  return source[index - 1] || ''
}

function isIdentifierStartAt(source, index) {
  return isIdentifierStart(codePointStringAt(source, index))
}

function readIdentifier(source, index) {
  if (!isIdentifierStartAt(source, index)) return null
  let end = index + codePointStringAt(source, index).length
  while (end < source.length) {
    const char = codePointStringAt(source, end)
    if (!isIdentifierChar(char)) break
    end += char.length
  }
  return { value: source.slice(index, end), end }
}

function matchesKeyword(source, index, keyword) {
  const end = index + keyword.length
  if (source.slice(index, end) !== keyword) return false
  return !isIdentifierChar(codePointStringBefore(source, index))
    && !isIdentifierChar(codePointStringAt(source, end))
}

function skipLineComment(source, index) {
  for (let cursor = index + 2; cursor < source.length; cursor += 1) {
    if (isLineTerminator(source[cursor])) return cursor + 1
  }
  return source.length
}

function skipBlockComment(source, index) {
  const end = source.indexOf('*/', index + 2)
  if (end < 0) {
    return { end: source.length, sawNewline: LINE_TERMINATOR_RE.test(source.slice(index + 2)) }
  }
  return { end: end + 2, sawNewline: LINE_TERMINATOR_RE.test(source.slice(index + 2, end)) }
}

function skipTriviaWithNewline(source, index) {
  let sawNewline = false
  while (index < source.length) {
    // `\s` covers U+FEFF (BOM) and U+2028/U+2029, matching JS WhiteSpace/LineTerminator.
    while (index < source.length && /\s/.test(source[index] || '')) {
      if (isLineTerminator(source[index])) sawNewline = true
      index += 1
    }
    if (index + 1 >= source.length || source[index] !== '/') {
      return { index, sawNewline }
    }
    const nextChar = source[index + 1]
    if (nextChar === '/') {
      index = skipLineComment(source, index)
      sawNewline = true
      continue
    }
    if (nextChar === '*') {
      const skipped = skipBlockComment(source, index)
      index = skipped.end
      sawNewline = sawNewline || skipped.sawNewline
      continue
    }
    return { index, sawNewline }
  }
  return { index, sawNewline }
}

function skipTrivia(source, index) {
  return skipTriviaWithNewline(source, index).index
}

function skipQuoted(source, index) {
  const quote = source[index]
  index += 1
  while (index < source.length) {
    const char = source[index]
    if (char === '\\') {
      index += 2
      continue
    }
    index += 1
    if (char === quote) break
  }
  return index
}

function readQuoted(source, index) {
  if (index >= source.length || (source[index] !== '"' && source[index] !== "'")) return null
  const quote = source[index]
  index += 1
  let value = ''
  while (index < source.length) {
    const char = source[index]
    if (char === '\\') {
      if (index + 1 < source.length) value += source[index + 1]
      index += 2
      continue
    }
    if (char === quote) return { value, end: index + 1 }
    value += char
    index += 1
  }
  return null
}

// Token kind for the `default` of a top-level `export default` clause, which is
// followed by an expression (unlike `obj.default` or a `default` member name).
const EXPORT_DEFAULT_KIND = 'export-default'

// Token kind for an identifier-like word. `of` is a contextual keyword: it is
// the for...of operator only directly inside a `for (...)` / `for await (...)`
// header that has not turned into a classic `for (init; test; update)` header
// (`inForHeader`), and only right after a complete assignment target: an
// identifier (`x`, `o.const`) or a closing `)` / `]` / `}` (`(x)`, `[a]`,
// `{a}`), optionally with a TS non-null `!` (`x!`). Elsewhere (`const of = 4; of / 2`, `x as of / 2`, `for (i = of / 2;`,
// `const of` as a binding name) it is a plain identifier, so a following `/`
// is division, not a regex. The `for` keyword gets its own kind so a member
// call `obj.for(...)` (kind 'ident') does not open a loop header.
// Mirrors `_hosted_word_kind` in ui_query_service.py.
const FOR_KEYWORD_KIND = 'for'

function wordKind(word, prevKind, prevText, inForHeader) {
  if (prevText === '.') return 'ident'
  if (word === 'for') return FOR_KEYWORD_KIND
  if (VAR_DECLARATION_KEYWORDS.has(word)) return 'decl'
  if (word === 'of') {
    const afterTarget = prevKind === 'ident' || prevText === ')' || prevText === ']' || prevText === '}'
      || prevText === '!'
    return inForHeader && afterTarget ? 'keyword' : 'ident'
  }
  return EXPR_PREFIX_KEYWORDS.has(word) ? 'keyword' : 'ident'
}

const VAR_DECLARATION_KEYWORDS = new Set(['const', 'let', 'var'])

// Stack of open `for (` headers, by paren depth. A header that reaches a `;` or
// an `=` at its own depth is a classic for-header (`for (init; ...)`) or has an
// initializer (`for (let i = 4 as of / 2; ...)`); a for...of left-hand side has
// neither, so the header is stored negated: it still closes at that depth, but
// no longer allows the `of` operator.
function isInForHeader(forHeaderDepths, depth) {
  return forHeaderDepths.length > 0 && forHeaderDepths[forHeaderDepths.length - 1] === depth
}

function closesForHeader(forHeaderDepths, depth) {
  const top = forHeaderDepths[forHeaderDepths.length - 1]
  return forHeaderDepths.length > 0 && (top === depth || top === -depth)
}

function markClassicForHeader(forHeaderDepths, depth) {
  if (isInForHeader(forHeaderDepths, depth)) forHeaderDepths[forHeaderDepths.length - 1] = -depth
}

function canStartRegexLiteral(prevKind, prevText) {
  if (prevKind === 'start' || prevKind === EXPORT_DEFAULT_KIND) return true
  if (prevKind === 'punct' && EXPR_PREFIX_PUNCT.has(prevText)) return true
  return prevKind === 'keyword' && EXPR_PREFIX_KEYWORDS.has(prevText)
}

function canStartJsxElement(prevKind, prevText) {
  if (prevKind === 'start' || prevKind === EXPORT_DEFAULT_KIND) return true
  if (prevKind === 'punct' && JSX_PREFIX_PUNCT.has(prevText)) return true
  return prevKind === 'keyword' && JSX_PREFIX_KEYWORDS.has(prevText)
}

function skipRegexLiteral(source, index) {
  let inClass = false
  index += 1
  while (index < source.length) {
    const char = source[index]
    if (char === '\\') {
      index += 2
      continue
    }
    if (char === '[') {
      inClass = true
      index += 1
      continue
    }
    if (char === ']') {
      inClass = false
      index += 1
      continue
    }
    if (char === '/' && !inClass) {
      index += 1
      while (index < source.length && /[A-Za-z]/.test(source[index] || '')) index += 1
      return index
    }
    index += 1
  }
  return index
}

function readJsxTagName(source, index) {
  const ident = readIdentifier(source, index)
  if (!ident) return null
  let cursor = ident.end
  while (cursor < source.length) {
    if (source[cursor] === '-') {
      cursor += 1
      while (cursor < source.length && (isIdentifierChar(source[cursor]) || source[cursor] === '-')) {
        cursor += 1
      }
      continue
    }
    if (source[cursor] === '.' || source[cursor] === ':') {
      const nextIdent = readIdentifier(source, cursor + 1)
      if (!nextIdent) return null
      cursor = nextIdent.end
      continue
    }
    break
  }
  return cursor
}

function looksLikeJsxOpenAtExpr(source, index) {
  if (source[index] !== '<') return false
  const cursor = skipTrivia(source, index + 1)
  if (cursor >= source.length) return false
  if (source[cursor] === '>') return true
  if (source[cursor] === '/') return false
  const nameEnd = readJsxTagName(source, cursor)
  if (nameEnd === null) return false
  const afterName = skipTrivia(source, nameEnd)
  if (afterName >= source.length) return false
  if (source[afterName] === ',' || source[afterName] === '=') return false
  // Like the TypeScript parser, `extends` followed by `=`, `>` or `/` is a JSX
  // attribute (`extends="x"`, boolean `<W extends>` / `<W extends/>`); anything
  // else after `extends` is a generic constraint (`<T extends Foo>(...) => ...`).
  if (matchesKeyword(source, afterName, 'extends')) {
    const afterExtends = skipTrivia(source, afterName + 'extends'.length)
    const next = source[afterExtends]
    if (next !== '=' && next !== '>' && next !== '/') return false
  }
  return true
}

function skipTypeAngleArgs(source, index) {
  let angleDepth = 1
  let parenDepth = 0
  let cursor = index + 1
  while (cursor < source.length && angleDepth > 0) {
    const char = source[cursor]
    if (char === '/' && source[cursor + 1] === '/') {
      cursor = skipLineComment(source, cursor)
      continue
    }
    if (char === '/' && source[cursor + 1] === '*') {
      cursor = skipBlockComment(source, cursor).end
      continue
    }
    if (char === '"' || char === "'") {
      cursor = skipQuoted(source, cursor)
      continue
    }
    if (char === '`') {
      cursor = skipTemplate(source, cursor, { allowJsx: false })
      continue
    }
    if (char === '(' || char === '[' || char === '{') {
      parenDepth += 1
    } else if (char === ')' || char === ']' || char === '}') {
      parenDepth = Math.max(0, parenDepth - 1)
    } else if (parenDepth === 0) {
      if (char === '<') {
        angleDepth += 1
      } else if (char === '>' && source[cursor - 1] !== '=') {
        angleDepth -= 1
      }
    }
    cursor += 1
  }
  return cursor
}

// In an initializer, `name<...>(` / `name<...>\`` is an explicit generic call
// (`pair<string, number>('x', 1)`). Return the index just past the closing `>`
// if `<` at `index` opens such type arguments, else -1 (a comparison). Bails on
// tokens that cannot appear inside type arguments at depth 0.
function matchTypeArgumentsBeforeCall(source, index) {
  let angleDepth = 1
  let parenDepth = 0
  let cursor = index + 1
  while (cursor < source.length) {
    const char = source[cursor]
    if (char === '/' && source[cursor + 1] === '/') {
      cursor = skipLineComment(source, cursor)
      continue
    }
    if (char === '/' && source[cursor + 1] === '*') {
      cursor = skipBlockComment(source, cursor).end
      continue
    }
    if (char === '"' || char === "'") {
      cursor = skipQuoted(source, cursor)
      continue
    }
    if (char === '`') {
      cursor = skipTemplate(source, cursor, { allowJsx: false })
      continue
    }
    if (char === '(' || char === '[' || char === '{') {
      parenDepth += 1
    } else if (char === ')' || char === ']' || char === '}') {
      if (parenDepth === 0) return -1
      parenDepth -= 1
    } else if (parenDepth === 0) {
      if (char === ';') return -1
      if (char === '=' && source[cursor + 1] !== '>') return -1
      if ((char === '&' || char === '|') && source[cursor + 1] === char) return -1
      if (char === '<') {
        angleDepth += 1
      } else if (char === '>' && source[cursor - 1] !== '=') {
        angleDepth -= 1
        if (angleDepth === 0) {
          const after = skipTrivia(source, cursor + 1)
          return source[after] === '(' || source[after] === '`' ? cursor + 1 : -1
        }
      }
    }
    cursor += 1
  }
  return -1
}

function skipJsxTag(source, index, options) {
  let cursor = skipTrivia(source, index + 1)
  const closing = cursor < source.length && source[cursor] === '/'
  if (closing) cursor = skipTrivia(source, cursor + 1)
  const nameEnd = readJsxTagName(source, cursor)
  if (nameEnd !== null) {
    cursor = skipTrivia(source, nameEnd)
    if (!closing && cursor < source.length && source[cursor] === '<') {
      cursor = skipTypeAngleArgs(source, cursor)
    }
  }
  let lastSig = ''
  while (cursor < source.length) {
    const char = source[cursor]
    if (/\s/.test(char || '')) {
      cursor += 1
      continue
    }
    if (char === '/' && source[cursor + 1] === '/') {
      cursor = skipLineComment(source, cursor)
      continue
    }
    if (char === '/' && source[cursor + 1] === '*') {
      cursor = skipBlockComment(source, cursor).end
      continue
    }
    if (char === '"' || char === "'") {
      const endQuote = source.indexOf(char, cursor + 1)
      cursor = endQuote < 0 ? source.length : endQuote + 1
      lastSig = char
      continue
    }
    if (char === '{') {
      cursor = skipBalancedBraces(source, cursor, options)
      lastSig = '}'
      continue
    }
    if (char === '>') {
      const selfClosing = !closing && lastSig === '/'
      return { end: cursor + 1, closing, selfClosing }
    }
    lastSig = char
    cursor += 1
  }
  return { end: cursor, closing, selfClosing: false }
}

function skipJsxElement(source, index, options) {
  const first = skipJsxTag(source, index, { ...options, allowJsx: true })
  let cursor = first.end
  if (first.closing || first.selfClosing) return cursor
  let jsxDepth = 1
  while (cursor < source.length && jsxDepth > 0) {
    const char = source[cursor]
    if (char === '{') {
      cursor = skipBalancedBraces(source, cursor, { ...options, allowJsx: true })
      continue
    }
    if (char === '<') {
      const probe = skipTrivia(source, cursor + 1)
      if (
        probe < source.length
        && (source[probe] === '/' || source[probe] === '>' || isIdentifierStartAt(source, probe))
      ) {
        const tag = skipJsxTag(source, cursor, { ...options, allowJsx: true })
        cursor = tag.end
        if (tag.closing) {
          jsxDepth -= 1
        } else if (!tag.selfClosing) {
          jsxDepth += 1
        }
        continue
      }
    }
    cursor += 1
  }
  return cursor
}

function skipTemplate(source, index, options) {
  index += 1
  while (index < source.length) {
    const char = source[index]
    if (char === '\\') {
      index += 2
      continue
    }
    if (char === '$' && source[index + 1] === '{') {
      index = skipBalancedBraces(source, index + 1, options)
      continue
    }
    index += 1
    if (char === '`') break
  }
  return index
}

function isDynamicImportCallAt(source, index, prevText) {
  if (prevText === '.') return false
  const target = skipTrivia(source, index + 'import'.length)
  return target < source.length && source[target] === '('
}

function isStandaloneTernaryQuestion(source, index) {
  if (source[index] !== '?') return false
  const nextChar = source[index + 1]
  if (nextChar === '.' || nextChar === '?') return false
  const afterQ = skipTrivia(source, index + 1)
  return source[afterQ] !== ':'
}

function typeContinuesAfterNewline(source, index, prevText) {
  if (TYPE_CONTINUATION_PREV.has(prevText)) return true
  const char = source[index]
  if (char === '|' || char === '&' || char === '?' || char === ':' || char === '.') return true
  if (char === '=' && source[index + 1] === '>') return true
  return matchesKeyword(source, index, 'extends')
}

function trySkipInterfaceDeclaration(source, index, options = {}) {
  if (!matchesKeyword(source, index, 'interface')) return null
  const afterKw = skipTriviaWithNewline(source, index + 'interface'.length)
  if (afterKw.sawNewline) return null
  const nameIdent = readIdentifier(source, afterKw.index)
  if (!nameIdent) return null
  let cursor = nameIdent.end
  while (cursor < source.length) {
    cursor = skipTrivia(source, cursor)
    if (cursor >= source.length) return cursor
    const char = source[cursor]
    if (char === '{') {
      return skipBalancedBraces(source, cursor, { ...options, allowJsx: false })
    }
    if (char === '<') {
      cursor = skipTypeAngleArgs(source, cursor)
      continue
    }
    if (char === '"' || char === "'") {
      cursor = skipQuoted(source, cursor)
      continue
    }
    if (char === ';') return null
    cursor += 1
  }
  return null
}

function trySkipTypeAliasDeclaration(source, index, options = {}) {
  if (!matchesKeyword(source, index, 'type')) return null
  const afterKw = skipTriviaWithNewline(source, index + 'type'.length)
  if (afterKw.sawNewline) return null
  const nameIdent = readIdentifier(source, afterKw.index)
  if (!nameIdent) return null
  let cursor = skipTrivia(source, nameIdent.end)
  if (cursor < source.length && source[cursor] === '<') {
    cursor = skipTrivia(source, skipTypeAngleArgs(source, cursor))
  }
  if (source[cursor] !== '=' || source[cursor + 1] === '=' || source[cursor + 1] === '>') {
    return null
  }
  cursor += 1
  let parenDepth = 0
  let angleDepth = 0
  let prevText = '='
  while (cursor < source.length) {
    const skipped = skipTriviaWithNewline(source, cursor)
    const rhsNewline = skipped.sawNewline
    cursor = skipped.index
    if (cursor >= source.length) return cursor
    const char = source[cursor]
    if (parenDepth === 0 && angleDepth === 0) {
      if (char === ';') return cursor + 1
      if (rhsNewline && !typeContinuesAfterNewline(source, cursor, prevText)) {
        return cursor
      }
    }
    if (char === '"' || char === "'") {
      cursor = skipQuoted(source, cursor)
      prevText = char
      continue
    }
    if (char === '`') {
      cursor = skipTemplate(source, cursor, { ...options, allowJsx: false })
      prevText = '`'
      continue
    }
    if (char === '=' && source[cursor + 1] === '>') {
      cursor += 2
      prevText = '=>'
      continue
    }
    if (char === '{') {
      cursor = skipBalancedBraces(source, cursor, { ...options, allowJsx: false })
      prevText = '}'
      continue
    }
    if (char === '(' || char === '[') {
      parenDepth += 1
      cursor += 1
      prevText = char
      continue
    }
    if (char === ')' || char === ']') {
      parenDepth = Math.max(0, parenDepth - 1)
      cursor += 1
      prevText = char
      continue
    }
    if (char === '<') {
      angleDepth += 1
      cursor += 1
      prevText = '<'
      continue
    }
    if (char === '>') {
      angleDepth = Math.max(0, angleDepth - 1)
      cursor += 1
      prevText = '>'
      continue
    }
    if (isIdentifierStartAt(source, cursor)) {
      const ident = readIdentifier(source, cursor)
      prevText = ident.value
      cursor = ident.end
      continue
    }
    if (/[0-9]/.test(char || '')) {
      cursor += 1
      while (cursor < source.length && /[A-Za-z0-9_.]/.test(source[cursor] || '')) cursor += 1
      prevText = '0'
      continue
    }
    cursor += 1
    prevText = char
  }
  return cursor
}

function trySkipTypeOnlyStatement(source, index, options = {}) {
  let cursor = index
  if (matchesKeyword(source, cursor, 'declare')) {
    cursor = skipTriviaWithNewline(source, cursor + 'declare'.length).index
  }
  const skippedIface = trySkipInterfaceDeclaration(source, cursor, options)
  if (skippedIface !== null) return skippedIface
  return trySkipTypeAliasDeclaration(source, cursor, options)
}

function skipBalancedBraces(source, index, options = {}) {
  const allowJsx = options.allowJsx !== false
  const rejectDynamicImport = Boolean(options.rejectDynamicImport)
  const isClassBody = Boolean(options.isClassBody)
  let braceDepth = 1
  let parenDepth = 0
  let ternaryDepth = 0
  let inVarHeader = false
  let inTypeAnnotation = false
  let typeBaseParenDepth = 0
  let typeAngleDepth = 0
  let typeParenHasArrow = false
  let pendingClassBody = false
  let cursor = index + 1
  let prevKind = 'punct'
  let prevText = '{'
  const forHeaderDepths = []
  while (cursor < source.length && braceDepth > 0) {
    const skipped = skipTriviaWithNewline(source, cursor)
    const sawNewline = skipped.sawNewline
    cursor = skipped.index
    if (cursor >= source.length) break
    const char = source[cursor]
    // A `;` / `=` at a for-header's own depth rules out a for...of header (no `of`).
    if (char === ';' || char === '=') markClassicForHeader(forHeaderDepths, parenDepth)

    if (
      inTypeAnnotation
      && parenDepth === typeBaseParenDepth
      && typeAngleDepth === 0
      && parenDepth === 0
      && sawNewline
      && char !== '='
      && !typeContinuesAfterNewline(source, cursor, prevText)
    ) {
      inTypeAnnotation = false
      inVarHeader = false
    }

    const atStmtStart = (
      allowJsx
      && !inTypeAnnotation
      && parenDepth === 0
      && prevText !== '.'
      && (prevText === '{' || prevText === ';' || prevText === '}' || sawNewline)
    )
    if (atStmtStart) {
      const skippedTypeStmt = trySkipTypeOnlyStatement(source, cursor, options)
      if (skippedTypeStmt !== null) {
        cursor = skippedTypeStmt
        prevKind = 'punct'
        prevText = ';'
        inVarHeader = false
        continue
      }
    }

    if (char === '/' && !inTypeAnnotation && canStartRegexLiteral(prevKind, prevText)) {
      cursor = skipRegexLiteral(source, cursor)
      prevKind = 'literal'
      prevText = '/'
      continue
    }
    if (char === '"' || char === "'") {
      cursor = skipQuoted(source, cursor)
      prevKind = 'literal'
      prevText = char
      continue
    }
    if (char === '`') {
      cursor = skipTemplate(source, cursor, { ...options, allowJsx: allowJsx && !inTypeAnnotation })
      prevKind = 'literal'
      prevText = '`'
      continue
    }
    if (
      allowJsx
      && !inTypeAnnotation
      && char === '<'
      && canStartJsxElement(prevKind, prevText)
      && looksLikeJsxOpenAtExpr(source, cursor)
    ) {
      cursor = skipJsxElement(source, cursor, options)
      prevKind = 'literal'
      prevText = '<jsx>'
      continue
    }
    if (char === '=' && source[cursor + 1] === '>') {
      if (inTypeAnnotation) {
        if (parenDepth === typeBaseParenDepth + 1) {
          typeParenHasArrow = true
        } else if (parenDepth === typeBaseParenDepth && typeAngleDepth === 0) {
          if (prevText !== ')' || typeParenHasArrow) {
            inTypeAnnotation = false
          }
          typeParenHasArrow = false
        }
      }
      cursor += 2
      prevKind = 'punct'
      prevText = '=>'
      continue
    }
    if (char === '{') {
      if (inTypeAnnotation) {
        if (TYPE_BRACE_PREFIX.has(prevText)) {
          cursor = skipBalancedBraces(source, cursor, { ...options, allowJsx: false, isClassBody: false })
          prevKind = 'punct'
          prevText = '}'
          continue
        }
        inTypeAnnotation = false
      }
      if (prevKind === 'ident' && (prevText === 'as' || prevText === 'satisfies')) {
        cursor = skipBalancedBraces(source, cursor, { ...options, allowJsx: false, isClassBody: false })
        prevKind = 'punct'
        prevText = '}'
        continue
      }
      const childIsClass = pendingClassBody
      pendingClassBody = false
      cursor = skipBalancedBraces(source, cursor, { ...options, isClassBody: childIsClass })
      prevKind = 'punct'
      prevText = '}'
      continue
    }
    if (char === '}') {
      braceDepth -= 1
      if (braceDepth === 0) return cursor + 1
      cursor += 1
      prevKind = 'punct'
      prevText = '}'
      continue
    }
    if (char === '(' || char === '[') {
      if (inTypeAnnotation && parenDepth === typeBaseParenDepth) {
        typeParenHasArrow = false
      }
      parenDepth += 1
      if (char === '(' && prevKind === FOR_KEYWORD_KIND) forHeaderDepths.push(parenDepth)
      cursor += 1
      prevKind = 'punct'
      prevText = char
      continue
    }
    if (char === ')' || char === ']') {
      if (inTypeAnnotation && parenDepth === typeBaseParenDepth && typeAngleDepth === 0) {
        inTypeAnnotation = false
      }
      if (char === ')' && closesForHeader(forHeaderDepths, parenDepth)) forHeaderDepths.pop()
      parenDepth = Math.max(0, parenDepth - 1)
      cursor += 1
      prevKind = 'punct'
      prevText = char
      continue
    }
    if (inTypeAnnotation) {
      if (parenDepth === typeBaseParenDepth) {
        if (char === '<') {
          typeAngleDepth += 1
          cursor += 1
          prevKind = 'punct'
          prevText = '<'
          continue
        }
        if (char === '>' && typeAngleDepth > 0) {
          typeAngleDepth -= 1
          cursor += 1
          prevKind = 'punct'
          prevText = '>'
          continue
        }
        if (typeAngleDepth === 0) {
          if (char === '=' && source[cursor + 1] !== '=' && source[cursor + 1] !== '>') {
            inTypeAnnotation = false
            if (parenDepth === 0) inVarHeader = false
            cursor += 1
            prevKind = 'punct'
            prevText = '='
            continue
          }
          if (char === ',' || char === ';') {
            inTypeAnnotation = false
            if (char === ';' && parenDepth === 0) inVarHeader = false
            cursor += 1
            prevKind = 'punct'
            prevText = char
            continue
          }
        }
      }
    } else {
      if (char === '?' && isStandaloneTernaryQuestion(source, cursor)) {
        ternaryDepth += 1
        cursor += 1
        prevKind = 'punct'
        prevText = '?'
        continue
      }
      if (char === ':') {
        let shouldEnterType = false
        if (prevText === '?') {
          shouldEnterType = true
        } else if (ternaryDepth > 0) {
          ternaryDepth -= 1
        } else if (
          (inVarHeader && parenDepth === 0)
          || parenDepth > 0
          || prevText === ')'
          || (isClassBody && parenDepth === 0)
        ) {
          shouldEnterType = true
        }
        if (shouldEnterType) {
          inTypeAnnotation = true
          typeBaseParenDepth = parenDepth
          typeAngleDepth = 0
          typeParenHasArrow = false
        }
        cursor += 1
        prevKind = 'punct'
        prevText = ':'
        continue
      }
      if (parenDepth === 0) {
        if (char === ';') {
          inVarHeader = false
          pendingClassBody = false
        } else if (char === '=' && source[cursor + 1] !== '=' && source[cursor + 1] !== '>') {
          inVarHeader = false
        }
      }
    }
    if (isIdentifierStartAt(source, cursor)) {
      if (
        rejectDynamicImport
        && !inTypeAnnotation
        && matchesKeyword(source, cursor, 'import')
        && isDynamicImportCallAt(source, cursor, prevText)
      ) {
        throw new Error('Dynamic import is not supported in hosted TSX')
      }
      const ident = readIdentifier(source, cursor)
      cursor = ident.end
      if (!inTypeAnnotation && prevText !== '.') {
        if (parenDepth === 0 && (ident.value === 'const' || ident.value === 'let' || ident.value === 'var')) {
          inVarHeader = true
        } else if (ident.value === 'class') {
          pendingClassBody = true
        }
      }
      // `for await (`: keep `for` as the previous token so the header is tracked.
      if (ident.value === 'await' && prevKind === FOR_KEYWORD_KIND) continue
      prevKind = wordKind(ident.value, prevKind, prevText, isInForHeader(forHeaderDepths, parenDepth))
      prevText = ident.value
      continue
    }
    if (/[0-9]/.test(char || '')) {
      cursor += 1
      while (cursor < source.length && /[A-Za-z0-9_.]/.test(source[cursor] || '')) cursor += 1
      prevKind = 'literal'
      prevText = '0'
      continue
    }
    cursor += 1
    prevKind = 'punct'
    prevText = char
  }
  return cursor
}

function findClosingClauseBrace(source, openBrace) {
  let cursor = openBrace + 1
  while (cursor < source.length) {
    const char = source[cursor]
    if (char === '/' && source[cursor + 1] === '/') {
      cursor = skipLineComment(source, cursor)
      continue
    }
    if (char === '/' && source[cursor + 1] === '*') {
      cursor = skipBlockComment(source, cursor).end
      continue
    }
    if (char === '"' || char === "'") {
      cursor = skipQuoted(source, cursor)
      continue
    }
    if (char === '}') return cursor
    cursor += 1
  }
  return -1
}

// TypeScript's disambiguation of a leading `type` in a `{ ... }` specifier:
//   `type` -> value `type`; `type as` -> type-only `as`; `type as X` -> value
//   `type` as X; `type as as` -> value `type` as `as`; `type as as X` -> type-only
//   `as` as X. Mirrors `_hosted_is_type_only_named_item` in ui_query_service.py.
function isTypeOnlyNamedItem(rawItem) {
  const cursor = skipTrivia(rawItem, 0)
  if (!matchesKeyword(rawItem, cursor, 'type')) return false
  const afterType = skipTrivia(rawItem, cursor + 'type'.length)
  if (afterType >= rawItem.length) return false
  if (matchesKeyword(rawItem, afterType, 'as')) {
    const afterAs = skipTrivia(rawItem, afterType + 'as'.length)
    // `type as "kind"`: ES string alias for the value `type`, not a type-only item.
    if (rawItem[afterAs] === '"' || rawItem[afterAs] === "'") return false
    const ident = readIdentifier(rawItem, afterAs)
    if (!ident) return true
    if (ident.value !== 'as') return false
    const trailing = skipTrivia(rawItem, ident.end)
    return readIdentifier(rawItem, trailing) !== null
  }
  return true
}

function inspectBraceSpecifierList(source, openBrace, closeBrace) {
  const items = []
  let cursor = openBrace + 1
  let itemStart = cursor
  while (cursor < closeBrace) {
    const char = source[cursor]
    if (char === '/' && source[cursor + 1] === '/') {
      cursor = Math.min(closeBrace, skipLineComment(source, cursor))
      continue
    }
    if (char === '/' && source[cursor + 1] === '*') {
      cursor = Math.min(closeBrace, skipBlockComment(source, cursor).end)
      continue
    }
    if (char === '"' || char === "'") {
      cursor = Math.min(closeBrace, skipQuoted(source, cursor))
      continue
    }
    if (char === ',') {
      const segment = source.slice(itemStart, cursor).trim()
      if (skipTrivia(segment, 0) < segment.length) items.push(segment)
      cursor += 1
      itemStart = cursor
      continue
    }
    cursor += 1
  }
  const tail = source.slice(itemStart, closeBrace).trim()
  if (skipTrivia(tail, 0) < tail.length) items.push(tail)
  if (items.length === 0) {
    return { empty: true, typeOnly: false }
  }
  return {
    empty: false,
    typeOnly: items.every((item) => isTypeOnlyNamedItem(item)),
  }
}

function readFromSpecifier(source, index) {
  const cursor = skipTrivia(source, index)
  if (!matchesKeyword(source, cursor, 'from')) return null
  const specIndex = skipTrivia(source, cursor + 'from'.length)
  const quoted = readQuoted(source, specIndex)
  if (!quoted) return null
  return { specifier: quoted.value, specStart: specIndex, specEnd: quoted.end, end: quoted.end }
}

function readStaticImportClause(source, importIndex) {
  const cursor = skipTrivia(source, importIndex + 'import'.length)
  if (cursor >= source.length || source[cursor] === '(' || source[cursor] === '.') return null

  if (source[cursor] === '"' || source[cursor] === "'") {
    const quoted = readQuoted(source, cursor)
    if (!quoted) return null
    return {
      start: importIndex,
      end: quoted.end,
      specifier: quoted.value,
      typeOnly: false,
      emptyNamed: false,
    }
  }

  if (matchesKeyword(source, cursor, 'type')) {
    const afterType = skipTrivia(source, cursor + 'type'.length)
    const directFrom = readFromSpecifier(source, afterType)
    if (directFrom) {
      return {
        start: importIndex,
        end: directFrom.end,
        specifier: directFrom.specifier,
        typeOnly: false,
        emptyNamed: false,
      }
    }
    if (afterType < source.length && source[afterType] !== ',') {
      if (source[afterType] === '{') {
        const closeBrace = findClosingClauseBrace(source, afterType)
        if (closeBrace < 0) return null
        const fromSpec = readFromSpecifier(source, closeBrace + 1)
        if (!fromSpec) return null
        return { start: importIndex, end: fromSpec.end, specifier: fromSpec.specifier, typeOnly: true, emptyNamed: false }
      }
      if (source[afterType] === '*') {
        const afterStar = skipTrivia(source, afterType + 1)
        if (!matchesKeyword(source, afterStar, 'as')) return null
        const alias = readIdentifier(source, skipTrivia(source, afterStar + 'as'.length))
        if (!alias) return null
        const fromSpec = readFromSpecifier(source, alias.end)
        if (!fromSpec) return null
        return { start: importIndex, end: fromSpec.end, specifier: fromSpec.specifier, typeOnly: true, emptyNamed: false }
      }
      const ident = readIdentifier(source, afterType)
      if (ident) {
        const fromSpec = readFromSpecifier(source, ident.end)
        if (fromSpec) {
          return { start: importIndex, end: fromSpec.end, specifier: fromSpec.specifier, typeOnly: true, emptyNamed: false }
        }
      }
      return null
    }
  }

  if (source[cursor] === '*') {
    const afterStar = skipTrivia(source, cursor + 1)
    if (!matchesKeyword(source, afterStar, 'as')) return null
    const alias = readIdentifier(source, skipTrivia(source, afterStar + 'as'.length))
    if (!alias) return null
    const fromSpec = readFromSpecifier(source, alias.end)
    if (!fromSpec) return null
    return { start: importIndex, end: fromSpec.end, specifier: fromSpec.specifier, typeOnly: false, emptyNamed: false }
  }

  if (source[cursor] === '{') {
    const closeBrace = findClosingClauseBrace(source, cursor)
    if (closeBrace < 0) return null
    const fromSpec = readFromSpecifier(source, closeBrace + 1)
    if (!fromSpec) return null
    const inspected = inspectBraceSpecifierList(source, cursor, closeBrace)
    return {
      start: importIndex,
      end: fromSpec.end,
      specifier: fromSpec.specifier,
      specStart: fromSpec.specStart,
      specEnd: fromSpec.specEnd,
      typeOnly: inspected.typeOnly,
      emptyNamed: inspected.empty,
    }
  }

  const defaultIdent = readIdentifier(source, cursor)
  if (!defaultIdent) return null
  let afterDefault = skipTrivia(source, defaultIdent.end)
  if (afterDefault < source.length && source[afterDefault] === ',') {
    const second = skipTrivia(source, afterDefault + 1)
    if (second >= source.length) return null
    if (source[second] === '*') {
      const afterStar = skipTrivia(source, second + 1)
      if (!matchesKeyword(source, afterStar, 'as')) return null
      const alias = readIdentifier(source, skipTrivia(source, afterStar + 'as'.length))
      if (!alias) return null
      afterDefault = alias.end
    } else if (source[second] === '{') {
      const closeBrace = findClosingClauseBrace(source, second)
      if (closeBrace < 0) return null
      afterDefault = closeBrace + 1
    } else {
      return null
    }
  }
  const fromSpec = readFromSpecifier(source, afterDefault)
  if (!fromSpec) return null
  return { start: importIndex, end: fromSpec.end, specifier: fromSpec.specifier, typeOnly: false, emptyNamed: false }
}

function readReExportClause(source, exportIndex) {
  const cursor = skipTrivia(source, exportIndex + 'export'.length)
  if (cursor >= source.length) return null

  if (matchesKeyword(source, cursor, 'type')) {
    const afterType = skipTrivia(source, cursor + 'type'.length)
    if (source[afterType] === '{') {
      const closeBrace = findClosingClauseBrace(source, afterType)
      if (closeBrace < 0) return null
      const fromSpec = readFromSpecifier(source, closeBrace + 1)
      if (!fromSpec) return { start: exportIndex, end: closeBrace + 1, specifier: null, typeOnly: true, emptyNamed: false }
      return { start: exportIndex, end: fromSpec.end, specifier: fromSpec.specifier, typeOnly: true, emptyNamed: false }
    }
    if (source[afterType] === '*') {
      let afterStar = skipTrivia(source, afterType + 1)
      if (matchesKeyword(source, afterStar, 'as')) {
        const alias = readIdentifier(source, skipTrivia(source, afterStar + 'as'.length))
        if (!alias) return null
        afterStar = alias.end
      }
      const fromSpec = readFromSpecifier(source, afterStar)
      if (!fromSpec) return null
      return { start: exportIndex, end: fromSpec.end, specifier: fromSpec.specifier, typeOnly: true, emptyNamed: false }
    }
    return null
  }

  if (source[cursor] === '*') {
    let afterStar = skipTrivia(source, cursor + 1)
    if (matchesKeyword(source, afterStar, 'as')) {
      const alias = readIdentifier(source, skipTrivia(source, afterStar + 'as'.length))
      if (!alias) return null
      afterStar = alias.end
    }
    const fromSpec = readFromSpecifier(source, afterStar)
    if (!fromSpec) return null
    return { start: exportIndex, end: fromSpec.end, specifier: fromSpec.specifier, typeOnly: false, emptyNamed: false }
  }

  if (source[cursor] === '{') {
    const closeBrace = findClosingClauseBrace(source, cursor)
    if (closeBrace < 0) return null
    const fromSpec = readFromSpecifier(source, closeBrace + 1)
    if (!fromSpec) {
      return { start: exportIndex, end: closeBrace + 1, specifier: null, typeOnly: false, emptyNamed: false }
    }
    const inspected = inspectBraceSpecifierList(source, cursor, closeBrace)
    return {
      start: exportIndex,
      end: fromSpec.end,
      specifier: fromSpec.specifier,
      specStart: fromSpec.specStart,
      specEnd: fromSpec.specEnd,
      typeOnly: inspected.typeOnly,
      emptyNamed: inspected.empty,
    }
  }

  return null
}

function declarationHasMultipleDeclarators(source, afterVarKeyword, options = {}) {
  const allowJsx = options.allowJsx !== false
  const ident = readIdentifier(source, afterVarKeyword)
  if (!ident) return false
  let cursor = ident.end
  let parenDepth = 0
  let angleDepth = 0
  let inTypeAnnotation = false
  let seenInitializer = false
  let prevKind = 'ident'
  let prevText = ident.value

  while (cursor < source.length) {
    const skipped = skipTriviaWithNewline(source, cursor)
    const sawNewline = skipped.sawNewline
    cursor = skipped.index
    if (cursor >= source.length) return false
    const char = source[cursor]

    if (
      sawNewline
      && parenDepth === 0
      && angleDepth === 0
      && !inTypeAnnotation
      && (seenInitializer || char !== '=')
      && char !== ','
      && !CONTINUATION_OPERATORS.has(prevText)
      && !'+-*%&|^?:.'.includes(char)
      // Inside an initializer, a line starting with one of these never triggers
      // ASI (`= 2\n/ 2, second = 3` is still one statement). Before any `=`
      // (`export let count\n(f)()`) the declaration has ended and they start a
      // new statement.
      && !(seenInitializer && '/([`'.includes(char))
    ) {
      return false
    }

    if (seenInitializer && char === '<' && prevKind === 'ident') {
      const typeArgsEnd = matchTypeArgumentsBeforeCall(source, cursor)
      if (typeArgsEnd >= 0) {
        cursor = typeArgsEnd
        prevKind = 'punct'
        prevText = '>'
        continue
      }
    }

    if (char === '/' && canStartRegexLiteral(prevKind, prevText)) {
      cursor = skipRegexLiteral(source, cursor)
      prevKind = 'literal'
      prevText = '/'
      continue
    }
    if (char === '"' || char === "'") {
      cursor = skipQuoted(source, cursor)
      prevKind = 'literal'
      prevText = char
      continue
    }
    if (char === '`') {
      cursor = skipTemplate(source, cursor, options)
      prevKind = 'literal'
      prevText = '`'
      continue
    }
    if (
      allowJsx
      && !inTypeAnnotation
      && char === '<'
      && canStartJsxElement(prevKind, prevText)
      && looksLikeJsxOpenAtExpr(source, cursor)
    ) {
      cursor = skipJsxElement(source, cursor, options)
      prevKind = 'literal'
      prevText = '<jsx>'
      continue
    }
    if (char === '=' && source[cursor + 1] === '>') {
      cursor += 2
      prevKind = 'punct'
      prevText = '=>'
      continue
    }
    if (char === '{') {
      cursor = skipBalancedBraces(source, cursor, {
        ...options,
        allowJsx: inTypeAnnotation ? false : allowJsx,
      })
      prevKind = 'punct'
      prevText = '}'
      continue
    }
    if (char === '(' || char === '[') {
      parenDepth += 1
      cursor += 1
      prevKind = 'punct'
      prevText = char
      continue
    }
    if (char === ')' || char === ']') {
      if (parenDepth === 0) return false
      parenDepth -= 1
      cursor += 1
      prevKind = 'punct'
      prevText = char
      continue
    }
    if (parenDepth === 0 && !seenInitializer) {
      if (char === ':' && !inTypeAnnotation) {
        inTypeAnnotation = true
        cursor += 1
        prevKind = 'punct'
        prevText = ':'
        continue
      }
      if (inTypeAnnotation) {
        if (char === '<') {
          angleDepth += 1
          cursor += 1
          prevKind = 'punct'
          prevText = '<'
          continue
        }
        if (char === '>' && angleDepth > 0) {
          angleDepth -= 1
          cursor += 1
          prevKind = 'punct'
          prevText = '>'
          continue
        }
        if (char === '=' && angleDepth === 0 && source[cursor + 1] !== '>') {
          inTypeAnnotation = false
          seenInitializer = true
          cursor += 1
          prevKind = 'punct'
          prevText = '='
          continue
        }
      } else if (char === '=' && source[cursor + 1] !== '=') {
        seenInitializer = true
        cursor += 1
        prevKind = 'punct'
        prevText = '='
        continue
      }
    }
    if (parenDepth === 0 && angleDepth === 0) {
      if (char === ',') return true
      if (char === ';') return false
    }
    if (isIdentifierStartAt(source, cursor)) {
      const word = readIdentifier(source, cursor)
      cursor = word.end
      // An export initializer contains no `for` statement at this level.
      prevKind = wordKind(word.value, prevKind, prevText, false)
      prevText = word.value
      continue
    }
    if (/[0-9]/.test(char || '')) {
      cursor += 1
      while (cursor < source.length && /[A-Za-z0-9_.]/.test(source[cursor] || '')) cursor += 1
      prevKind = 'literal'
      prevText = '0'
      continue
    }
    cursor += 1
    prevKind = 'punct'
    prevText = char
  }
  return false
}

function classifyHostedExportRejection(source, start, options = {}) {
  let cursor = skipTrivia(source, start + 'export'.length)
  if (matchesKeyword(source, cursor, 'declare')) {
    cursor = skipTrivia(source, cursor + 'declare'.length)
    // Ambient type declarations (`export declare const/function/namespace`) are erased by TS.
    return null
  }
  if (matchesKeyword(source, cursor, 'namespace') || matchesKeyword(source, cursor, 'module')) {
    return 'exported namespaces are not supported; export plain values instead'
  }
  for (const keyword of ['const', 'let', 'var']) {
    if (!matchesKeyword(source, cursor, keyword)) continue
    const afterKeyword = skipTrivia(source, cursor + keyword.length)
    if (keyword === 'const' && matchesKeyword(source, afterKeyword, 'enum')) {
      return null
    }
    if (source[afterKeyword] === '{' || source[afterKeyword] === '[') {
      return 'destructured exports are not supported; export a single named binding'
    }
    if (declarationHasMultipleDeclarators(source, afterKeyword, options)) {
      return `multiple declarators in one \`export ${keyword}\` are not supported; split them into separate statements`
    }
    return null
  }
  return null
}

// The lexical scanner recurses once per nested `{ ... }` / template / JSX level.
// A pathologically nested module overflows the JS call stack; report that as a
// hosted-TSX error instead of a bare RangeError. Mirrors the
// PLUGIN_UI_DEPENDENCY_TOO_DEEP error in ui_query_service.py.
function isStackOverflowError(error) {
  return error instanceof RangeError && /call stack/i.test(String(error.message))
}

function scanHostedModule(source, options = {}) {
  try {
    return scanHostedModuleUnguarded(source, options)
  } catch (error) {
    if (isStackOverflowError(error)) {
      throw new Error('Hosted TSX module is nested too deeply to scan; flatten deeply nested literals or blocks')
    }
    throw error
  }
}

function scanHostedModuleUnguarded(source, { allowJsx = true, rejectDynamicImport = false } = {}) {
  const moduleClauses = []
  const topLevelExports = []
  let index = 0
  let depth = 0
  let ternaryDepth = 0
  let inVarHeader = false
  let inTypeAnnotation = false
  let typeBaseParenDepth = 0
  let typeAngleDepth = 0
  let typeParenHasArrow = false
  let pendingClassBody = false
  let prevKind = 'start'
  let prevText = ''
  const forHeaderDepths = []
  const scanOptions = { allowJsx, rejectDynamicImport }

  while (index < source.length) {
    const skipped = skipTriviaWithNewline(source, index)
    const sawNewline = skipped.sawNewline
    index = skipped.index
    if (index >= source.length) break
    const char = source[index]
    // A `;` / `=` at a for-header's own depth rules out a for...of header (no `of`).
    if (char === ';' || char === '=') markClassicForHeader(forHeaderDepths, depth)

    if (
      inTypeAnnotation
      && depth === typeBaseParenDepth
      && typeAngleDepth === 0
      && depth === 0
      && sawNewline
      && char !== '='
      && !typeContinuesAfterNewline(source, index, prevText)
    ) {
      inTypeAnnotation = false
      inVarHeader = false
    }

    if (char === '/' && !inTypeAnnotation && canStartRegexLiteral(prevKind, prevText)) {
      index = skipRegexLiteral(source, index)
      prevKind = 'literal'
      prevText = '/'
      continue
    }
    if (char === '"' || char === "'") {
      index = skipQuoted(source, index)
      prevKind = 'literal'
      prevText = char
      continue
    }
    if (char === '`') {
      index = skipTemplate(source, index, { ...scanOptions, allowJsx: allowJsx && !inTypeAnnotation })
      prevKind = 'literal'
      prevText = '`'
      continue
    }
    if (
      allowJsx
      && !inTypeAnnotation
      && char === '<'
      && canStartJsxElement(prevKind, prevText)
      && looksLikeJsxOpenAtExpr(source, index)
    ) {
      index = skipJsxElement(source, index, scanOptions)
      prevKind = 'literal'
      prevText = '<jsx>'
      continue
    }

    if (
      rejectDynamicImport
      && !inTypeAnnotation
      && matchesKeyword(source, index, 'import')
      && isDynamicImportCallAt(source, index, prevText)
    ) {
      throw new Error('Dynamic import is not supported in hosted TSX')
    }

    const atStatementStart = !inTypeAnnotation && depth === 0 && prevText !== '.' && (
      prevKind === 'start' || prevText === ';' || prevText === '}' || sawNewline
    )

    if (atStatementStart && matchesKeyword(source, index, 'import')) {
      const clause = readStaticImportClause(source, index)
      if (clause) {
        moduleClauses.push(clause)
        index = clause.end
        prevKind = 'punct'
        prevText = ';'
        inVarHeader = false
        continue
      }
    }

    if (atStatementStart && matchesKeyword(source, index, 'export')) {
      topLevelExports.push(index)
      const reExport = readReExportClause(source, index)
      if (reExport) {
        if (reExport.specifier !== null) moduleClauses.push(reExport)
        index = reExport.end
        prevKind = 'punct'
        prevText = ';'
        inVarHeader = false
        continue
      }
      const afterExport = skipTriviaWithNewline(source, index + 'export'.length).index
      if (allowJsx) {
        const skippedExportType = trySkipTypeOnlyStatement(source, afterExport, scanOptions)
        if (skippedExportType !== null) {
          index = skippedExportType
          prevKind = 'punct'
          prevText = ';'
          inVarHeader = false
          continue
        }
      }
      index += 'export'.length
      prevKind = 'keyword'
      prevText = 'export'
      continue
    }

    if (atStatementStart && allowJsx) {
      const skippedTypeStmt = trySkipTypeOnlyStatement(source, index, scanOptions)
      if (skippedTypeStmt !== null) {
        index = skippedTypeStmt
        prevKind = 'punct'
        prevText = ';'
        inVarHeader = false
        continue
      }
    }

    if (char === '=' && source[index + 1] === '>') {
      if (inTypeAnnotation) {
        if (depth === typeBaseParenDepth + 1) {
          typeParenHasArrow = true
        } else if (depth === typeBaseParenDepth && typeAngleDepth === 0) {
          if (prevText !== ')' || typeParenHasArrow) {
            inTypeAnnotation = false
          }
          typeParenHasArrow = false
        }
      }
      index += 2
      prevKind = 'punct'
      prevText = '=>'
      continue
    }
    if (char === '{') {
      if (inTypeAnnotation) {
        if (TYPE_BRACE_PREFIX.has(prevText)) {
          index = skipBalancedBraces(source, index, { ...scanOptions, allowJsx: false, isClassBody: false })
          prevKind = 'punct'
          prevText = '}'
          continue
        }
        inTypeAnnotation = false
      }
      if (prevKind === 'ident' && (prevText === 'as' || prevText === 'satisfies')) {
        index = skipBalancedBraces(source, index, { ...scanOptions, allowJsx: false, isClassBody: false })
        prevKind = 'punct'
        prevText = '}'
        continue
      }
      const childIsClass = pendingClassBody
      pendingClassBody = false
      index = skipBalancedBraces(source, index, { ...scanOptions, isClassBody: childIsClass })
      prevKind = 'punct'
      prevText = '}'
      continue
    }
    if (char === '(' || char === '[') {
      if (inTypeAnnotation && depth === typeBaseParenDepth) {
        typeParenHasArrow = false
      }
      depth += 1
      if (char === '(' && prevKind === FOR_KEYWORD_KIND) forHeaderDepths.push(depth)
      index += 1
      prevKind = 'punct'
      prevText = char
      continue
    }
    if (char === ')' || char === ']') {
      if (inTypeAnnotation && depth === typeBaseParenDepth && typeAngleDepth === 0) {
        inTypeAnnotation = false
      }
      if (char === ')' && closesForHeader(forHeaderDepths, depth)) forHeaderDepths.pop()
      depth = Math.max(0, depth - 1)
      index += 1
      prevKind = 'punct'
      prevText = char
      continue
    }
    if (inTypeAnnotation) {
      if (depth === typeBaseParenDepth) {
        if (char === '<') {
          typeAngleDepth += 1
          index += 1
          prevKind = 'punct'
          prevText = '<'
          continue
        }
        if (char === '>' && typeAngleDepth > 0) {
          typeAngleDepth -= 1
          index += 1
          prevKind = 'punct'
          prevText = '>'
          continue
        }
        if (typeAngleDepth === 0) {
          if (char === '=' && source[index + 1] !== '=' && source[index + 1] !== '>') {
            inTypeAnnotation = false
            if (depth === 0) inVarHeader = false
            index += 1
            prevKind = 'punct'
            prevText = '='
            continue
          }
          if (char === ',' || char === ';') {
            inTypeAnnotation = false
            if (char === ';' && depth === 0) inVarHeader = false
            index += 1
            prevKind = 'punct'
            prevText = char
            continue
          }
        }
      }
    } else {
      if (char === '?' && isStandaloneTernaryQuestion(source, index)) {
        ternaryDepth += 1
        index += 1
        prevKind = 'punct'
        prevText = '?'
        continue
      }
      if (char === ':') {
        let shouldEnterType = false
        if (prevText === '?') {
          shouldEnterType = true
        } else if (ternaryDepth > 0) {
          ternaryDepth -= 1
        } else if ((inVarHeader && depth === 0) || depth > 0 || prevText === ')') {
          shouldEnterType = true
        }
        if (shouldEnterType) {
          inTypeAnnotation = true
          typeBaseParenDepth = depth
          typeAngleDepth = 0
          typeParenHasArrow = false
        }
        index += 1
        prevKind = 'punct'
        prevText = ':'
        continue
      }
      if (depth === 0) {
        if (char === ';') {
          inVarHeader = false
          pendingClassBody = false
        } else if (char === '=' && source[index + 1] !== '=' && source[index + 1] !== '>') {
          inVarHeader = false
        }
      }
    }
    if (isIdentifierStartAt(source, index)) {
      const ident = readIdentifier(source, index)
      index = ident.end
      if (!inTypeAnnotation && prevText !== '.') {
        if (depth === 0 && (ident.value === 'const' || ident.value === 'let' || ident.value === 'var')) {
          inVarHeader = true
        } else if (ident.value === 'class') {
          pendingClassBody = true
        }
      }
      // `for await (`: keep `for` as the previous token so the header is tracked.
      if (ident.value === 'await' && prevKind === FOR_KEYWORD_KIND) continue
      if (ident.value === 'default' && prevKind === 'keyword' && prevText === 'export') {
        // `export default <jsx/>` / `export default /re/`: expression position.
        prevKind = EXPORT_DEFAULT_KIND
      } else {
        prevKind = wordKind(ident.value, prevKind, prevText, isInForHeader(forHeaderDepths, depth))
      }
      prevText = ident.value
      continue
    }
    if (/[0-9]/.test(char || '')) {
      index += 1
      while (index < source.length && /[A-Za-z0-9_.]/.test(source[index] || '')) index += 1
      prevKind = 'literal'
      prevText = '0'
      continue
    }
    index += 1
    prevKind = 'punct'
    prevText = char
  }

  return { moduleClauses, topLevelExports }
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

function resolveHostedImport(fromPath, specifier, modulesByPath) {
  const cleanSpecifier = specifier.split('?', 1)[0]?.split('#', 1)[0] || ''
  const dir = dirnameHostedPath(fromPath)
  const base = normalizeHostedPath(dir ? `${dir}/${cleanSpecifier}` : cleanSpecifier)
  const candidates = [
    base,
    ...HOSTED_CODE_EXTENSIONS.map((extension) => `${base}${extension}`),
    ...HOSTED_CODE_EXTENSIONS.map((extension) => `${base}/index${extension}`),
  ]
  const resolved = candidates.find((candidate) => modulesByPath.has(candidate))
  if (!resolved) {
    throw new Error(`Missing hosted TSX dependency: ${specifier} (from ${fromPath})`)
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

function rewriteEmptySideEffectClauses(source, moduleClauses) {
  const emptyClauses = moduleClauses.filter(
    (clause) => clause.emptyNamed && clause.specStart !== undefined && clause.specEnd !== undefined,
  )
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

  const scannedByPath = new Map()
  const resolutionTable = Object.create(null)
  resolutionTable.__root__ = Object.create(null)
  resolutionTable.__root__[normalizedEntryPath] = normalizedEntryPath

  const orderedPaths = []
  const visited = new Set()
  const visiting = []

  function inspectAndVisit(modulePath) {
    if (visited.has(modulePath)) return
    const cycleStart = visiting.indexOf(modulePath)
    if (cycleStart >= 0) {
      const cycle = [...visiting.slice(cycleStart), modulePath].join(' -> ')
      throw new Error(`Circular hosted TSX dependency: ${cycle}`)
    }
    const modSource = modulePath === normalizedEntryPath ? String(source ?? '') : allModulesByPath.get(modulePath)
    if (typeof modSource !== 'string') return

    const allowJsx = isJsxHostedPath(modulePath)
    assertHostedReservedBindings(modSource, { allowJsx, path: modulePath })
    assertHostedExportContract(modSource, { allowJsx })
    const scanned = scanHostedModule(modSource, { allowJsx, rejectDynamicImport: true })
    assertClausesImportContract(scanned.moduleClauses)
    scannedByPath.set(modulePath, { source: modSource, clauses: scanned.moduleClauses })

    const moduleResolutions = Object.create(null)
    resolutionTable[modulePath] = moduleResolutions

    visiting.push(modulePath)
    for (const clause of scanned.moduleClauses) {
      if (clause.typeOnly || !clause.specifier) continue
      if (clause.specifier.startsWith('./') || clause.specifier.startsWith('../')) {
        const resolved = resolveHostedImport(modulePath, clause.specifier, allModulesByPath)
        moduleResolutions[clause.specifier] = resolved
        inspectAndVisit(resolved)
      }
    }
    visiting.pop()
    visited.add(modulePath)
    orderedPaths.push(modulePath)
  }

  inspectAndVisit(normalizedEntryPath)

  const factoryEntries = orderedPaths.map((modulePath) => {
    const entry = scannedByPath.get(modulePath)
    const compiled = compileSingleHostedModule(entry.source, modulePath, entry.clauses)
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
    // assertHostedReservedBindings rejects top-level bindings with those names.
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

function assertClausesImportContract(moduleClauses) {
  for (const clause of moduleClauses) {
    const specifier = clause.specifier
    if (!specifier || clause.typeOnly) continue
    if (specifier.startsWith('./') || specifier.startsWith('../')) continue
    if (specifier === '@neko/plugin-ui' || specifier === 'neko:ui') continue
    throw new Error(
      `Unsupported hosted TSX import: bare module '${specifier}' cannot resolve inside the surface iframe; import only relative helpers and '@neko/plugin-ui'`,
    )
  }
}

/**
 * Collect a hosted module's relative import/re-export specifiers, split into
 * runtime (bundled) and type-only (erased) sets. Throws on dynamic `import()`.
 */
export function findHostedRelativeImportSpecifiers(source, { allowJsx = true } = {}) {
  const runtime = []
  const typeOnly = []
  const { moduleClauses } = scanHostedModule(source, { allowJsx, rejectDynamicImport: true })
  for (const clause of moduleClauses) {
    const specifier = clause.specifier
    if (!specifier) continue
    if (!specifier.startsWith('./') && !specifier.startsWith('../')) continue
    if (clause.typeOnly) {
      typeOnly.push(specifier)
    } else {
      runtime.push(specifier)
    }
  }
  return { runtime, typeOnly }
}

// The linker runs every module as `function(exports, require, module) { ... }`
// and Sucrase's output writes `exports.x` / calls `require(...)`. A top-level
// binding with one of these names would shadow (or, for `module`, redeclare)
// the linker parameter, so it is rejected before compiling.
const LINKER_RESERVED_BINDINGS = new Set(['require', 'exports', 'module'])

function lineColumnAt(source, index) {
  let line = 1
  let lineStart = 0
  for (let cursor = 0; cursor < index; cursor += 1) {
    const char = source[cursor]
    if (char === '\n' || (char === '\r' && source[cursor + 1] !== '\n') || char === '\u2028' || char === '\u2029') {
      line += 1
      lineStart = cursor + 1
    }
  }
  return { line, column: index - lineStart + 1 }
}

/**
 * Throw if a hosted module declares a top-level runtime binding named
 * `require`, `exports` or `module` (variables, functions, classes, enums,
 * import bindings, destructured names). Type-only declarations are erased and
 * allowed; nested scopes are unaffected. A source that does not parse is left
 * to the compiler, which reports the syntax error itself.
 */
export function assertHostedReservedBindings(source, { allowJsx = true, path = 'module' } = {}) {
  let tokens
  try {
    ({ tokens } = sucraseParse(String(source ?? ''), allowJsx, true, false))
  } catch {
    return
  }
  for (const token of tokens) {
    if (token.isType || !isTopLevelDeclaration(token)) continue
    const name = source.slice(token.start, token.end)
    if (!LINKER_RESERVED_BINDINGS.has(name)) continue
    const { line, column } = lineColumnAt(source, token.start)
    throw new Error(
      `Unsupported hosted TSX binding: ${path}:${line}:${column} declares a top-level \`${name}\`. `
      + '`require`, `exports` and `module` are reserved by the hosted module linker; '
      + `rename it (for example \`${name}Value\`).`,
    )
  }
}

/**
 * Throw if a hosted module uses an export form that Sucrase's CJS module
 * transform erases or miscompiles under strict mode.
 */
export function assertHostedExportContract(source, { allowJsx = true } = {}) {
  const { topLevelExports } = scanHostedModule(source, { allowJsx, rejectDynamicImport: false })
  for (const start of topLevelExports) {
    const reason = classifyHostedExportRejection(source, start, { allowJsx })
    if (reason) {
      throw new Error(`Unsupported hosted TSX export: ${reason}`)
    }
  }
}

/**
 * Throw if a hosted module uses dynamic `import()` or imports/re-exports a bare
 * external runtime module other than `@neko/plugin-ui` / `neko:ui`.
 */
export function assertHostedImportContract(source, { allowJsx = true } = {}) {
  const { moduleClauses } = scanHostedModule(source, { allowJsx, rejectDynamicImport: true })
  assertClausesImportContract(moduleClauses)
}
