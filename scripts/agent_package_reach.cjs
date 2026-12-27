// Which packages a program can reach, for scripts/check_agent_releases.py:
//     node --expose-internals agent_package_reach.cjs <node_modules> <package>
// Read from the syntax tree of every file from the package's program on: imports, exports from elsewhere, import(),
// require(), require.resolve() and import.meta.resolve(). Nothing of it is run. The parser is the one Node has in it.
// Prints { packages, files, missing, unclear, unread }: `missing` leads to no file, `unclear` is named only while it runs.
'use strict'
const fs = require('fs')
const path = require('path')
const { builtinModules } = require('module')
const acorn = require('internal/deps/acorn/acorn/dist/acorn')
const walk = require('internal/deps/acorn/acorn-walk/dist/walk')

const [root, first] = process.argv.slice(2)
const BUILTIN = new Set(builtinModules)
const PARSED = { ecmaVersion: 'latest', allowHashBang: true, allowReturnOutsideFunction: true, allowAwaitOutsideFunction: true }
const files = new Set()
const missing = []
const unclear = []
const unread = []

const read = (at) => JSON.parse(fs.readFileSync(at, 'utf8'))
const within = (at) => path.relative(root, at).split(path.sep).join('/')
const nameOf = (specifier) => specifier.split('/').slice(0, specifier.startsWith('@') ? 2 : 1).join('/')

function fileAt(at) {
  const tries = [at, ...['.js', '.cjs', '.mjs', '.json'].map((end) => at + end), path.join(at, 'index.js'), path.join(at, 'index.mjs')]
  return tries.find((each) => fs.existsSync(each) && fs.statSync(each).isFile())
}

/** What a condition of `exports` leads to, taken as Node takes them for `how` (import or require). */
function pick(entry, how) {
  if (typeof entry === 'string') return entry
  if (Array.isArray(entry)) return pick(entry[0], how)
  if (!entry) return undefined
  return Object.keys(entry).filter((key) => ['node', 'module-sync', how, 'default'].includes(key)).map((key) => pick(entry[key], how)).find(Boolean)
}

function exported(at, exports, sub, how) {
  const keyed = typeof exports === 'object' && !Array.isArray(exports) && Object.keys(exports)[0]?.startsWith('.')
  const exact = keyed ? exports[sub] : sub === '.' ? exports : undefined
  if (exact !== undefined) {
    const target = pick(exact, how)
    return target ? fileAt(path.join(at, target)) : undefined
  }
  for (const key of keyed ? Object.keys(exports).filter((each) => each.includes('*')) : []) {
    const [before, after] = key.split('*')
    if (!sub.startsWith(before) || !sub.endsWith(after)) continue
    const target = pick(exports[key], how)
    if (target) return fileAt(path.join(at, target.replaceAll('*', sub.slice(before.length, sub.length - after.length))))
  }
  return undefined
}

function resolve(specifier, from, how) {
  if (specifier.startsWith('.') || path.isAbsolute(specifier)) return fileAt(path.resolve(path.dirname(from), specifier))
  const name = nameOf(specifier)
  const at = path.join(root, name)
  if (!fs.existsSync(path.join(at, 'package.json'))) return undefined
  const made = read(path.join(at, 'package.json'))
  const sub = '.' + specifier.slice(name.length)
  if (made.exports) return exported(at, made.exports, sub, how)
  return fileAt(sub === '.' ? path.join(at, (how === 'import' && made.module) || made.main || 'index.js') : path.join(at, sub))
}

function parse(source) {
  try {
    return acorn.parse(source, { ...PARSED, sourceType: 'module' })
  } catch {
    return acorn.parse(source, { ...PARSED, sourceType: 'script' })
  }
}

const textOf = (node) => {
  if (node.type === 'Literal' && typeof node.value === 'string') return node.value
  return node.type === 'TemplateLiteral' && !node.expressions.length ? node.quasis[0].value.cooked : undefined
}

function visit(file) {
  if (files.has(file)) return
  files.add(file)
  if (!/\.[cm]?js$/.test(file)) return
  const source = fs.readFileSync(file, 'utf8')
  let tree
  try {
    tree = parse(source)
  } catch (error) {
    unread.push([within(file), error.message])
    return
  }
  const take = (node, how) => {
    const specifier = textOf(node)
    if (specifier === undefined) {
      unclear.push([within(file), source.slice(Math.max(0, node.start - 60), node.end + 40).replace(/\s+/g, ' ')])
    } else if (!specifier.startsWith('node:') && !BUILTIN.has(specifier)) {
      const found = resolve(specifier, file, how)
      if (found) visit(found)
      else missing.push([within(file), specifier])
    }
  }
  walk.simple(tree, {
    ImportDeclaration: (node) => take(node.source, 'import'),
    ExportAllDeclaration: (node) => take(node.source, 'import'),
    ExportNamedDeclaration: (node) => node.source && take(node.source, 'import'),
    ImportExpression: (node) => take(node.source, 'import'),
    CallExpression({ callee, arguments: [given] }) {
      if (!given) return
      if (callee.type === 'Identifier' && /^(__)?require$/.test(callee.name)) take(given, 'require')
      const of = callee.type === 'MemberExpression' && callee.property.name === 'resolve' ? callee.object : null
      if (of && (of.name === 'require' || of.type === 'MetaProperty')) take(given, of.type === 'MetaProperty' ? 'import' : 'require')
    },
  })
}

const { bin } = read(path.join(root, first, 'package.json'))
for (const program of Object.values(typeof bin === 'string' ? { bin } : bin)) visit(path.join(root, first, program))
const packages = [...new Set([...files].map((file) => nameOf(within(file))))].sort()
console.log(JSON.stringify({ packages, files: files.size, missing, unclear, unread }))
