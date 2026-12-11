import { spawnSync } from 'node:child_process'
import { existsSync, lstatSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, isAbsolute, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import process from 'node:process'
import vm from 'node:vm'
import ts from 'typescript'
import {
  assertHostedExportContract,
  assertHostedImportContract,
  assertHostedReservedBindings,
  compileHostedTsxBundle,
  findHostedRelativeImportSpecifiers,
} from '../src/components/plugin/hosted/hostedTsxModule.mjs'

const repoRoot = resolve(fileURLToPath(new URL('../../../', import.meta.url)))
const repoRealRoot = realpathSync(repoRoot)
const hostedUiGlobalsPath = join(repoRoot, 'plugin/sdk/hosted-ui/globals.d.ts')
const hostedUiIndexPath = join(repoRoot, 'plugin/sdk/hosted-ui/index.d.ts')
const maxPluginTomlBytes = 1024 * 1024
const maxRelativeImportDepth = 64
const importResolutionCache = new Map()
const fileExistsCache = new Map()
// UI-kit names the runtime exposes as bare globals (via `Object.assign(window,
// NekoUiKit)`). Entry check files destructure them from NekoUi; copied
// dependency files use them bare, so they get these as ambient declarations.
const HOSTED_UI_GLOBAL_NAMES = [
  'Page', 'Card', 'Section', 'Heading', 'Container', 'Stack', 'Inline', 'Grid', 'Columns', 'Split', 'ScrollArea', 'Text', 'Button', 'ButtonGroup',
  'StatusBadge', 'StatCard', 'KeyValue', 'DataTable', 'Divider', 'Toolbar', 'ToolbarGroup',
  'Alert', 'EmptyState', 'ErrorBoundary', 'Modal', 'ConfirmDialog', 'Tooltip', 'List', 'Progress', 'JsonView', 'Field', 'Input', 'Select',
  'PasswordInput', 'NumberInput', 'Slider', 'RadioGroup', 'SegmentedControl', 'Textarea', 'Switch', 'Checkbox', 'CheckboxGroup',
  'Accordion', 'Markdown', 'ImageUpload', 'AudioUpload', 'VideoUpload', 'ImagePreview', 'AudioPlayer', 'VideoPlayer',
  'Gallery', 'FileDownload', 'TextBlock', 'LogViewer', 'JsonEditorLite', 'ArtifactRenderer', 'ArtifactCard', 'ArtifactList',
  'normalizeArtifact', 'detectArtifactType',
  'Form', 'FormSection', 'FormActions', 'ActionButton', 'RefreshButton', 'ActionForm', 'AsyncBlock', 'InlineError', 'CodeBlock',
  'Tip', 'Warning', 'Steps', 'Step', 'Tabs', 'useI18n',
  'useState', 'useReducer', 'useEffect', 'useLayoutEffect', 'useMemo', 'useCallback', 'useRef', 'useElementSize',
  'useScrollIntoView', 'useScrollToBottom', 'useClipboard', 'useLocalState',
  'useDebounce', 'useDebouncedState', 'useForm', 'useAsync', 'showToast', 'useToast', 'useConfirm', 'render',
]
const HOSTED_UI_GLOBAL_NAME_SET = new Set(HOSTED_UI_GLOBAL_NAMES)
const HOSTED_UI_SPECIAL_VALUE_NAMES = new Set(['h', 'Fragment'])
let cachedHostedUiExportedTypes = null
const sourceTextCache = new Map()

function formatError(error) {
  return error instanceof Error ? error.message : String(error)
}

function isPathInside(parentPath, childPath) {
  const rel = relative(parentPath, childPath)
  return rel === '' || (!rel.startsWith('..') && !isAbsolute(rel))
}

function assertPathInsideRepo(sourcePath, label) {
  const resolvedPath = resolve(sourcePath)
  if (!isPathInside(repoRoot, resolvedPath)) {
    throw new Error(`${label} outside repo root: ${sourcePath}`)
  }
  let realPath
  try {
    realPath = realpathSync(resolvedPath)
  } catch (error) {
    throw new Error(`Unable to resolve ${label} real path: ${resolvedPath}: ${formatError(error)}`, { cause: error })
  }
  if (!isPathInside(repoRealRoot, realPath)) {
    throw new Error(`${label} outside repo root: ${sourcePath}`)
  }
  return resolvedPath
}

function assertPathInsidePluginRoot(sourcePath, pluginRoot, label) {
  const resolvedPath = assertPathInsideRepo(sourcePath, label)
  const resolvedPluginRoot = assertPathInsideRepo(pluginRoot, 'Plugin root')
  let realPath
  let realPluginRoot
  try {
    realPath = realpathSync(resolvedPath)
    realPluginRoot = realpathSync(resolvedPluginRoot)
  } catch (error) {
    throw new Error(`Unable to resolve ${label} plugin path: ${resolvedPath}: ${formatError(error)}`, { cause: error })
  }
  if (!isPathInside(resolvedPluginRoot, resolvedPath) || !isPathInside(realPluginRoot, realPath)) {
    throw new Error(`${label} outside plugin root: ${sourcePath}`)
  }
  return resolvedPath
}

function statPath(targetPath, label) {
  try {
    return statSync(targetPath)
  } catch (error) {
    throw new Error(`Unable to inspect ${label}: ${targetPath}: ${formatError(error)}`, { cause: error })
  }
}

function lstatPath(targetPath, label) {
  try {
    return lstatSync(targetPath)
  } catch (error) {
    throw new Error(`Unable to inspect ${label}: ${targetPath}: ${formatError(error)}`, { cause: error })
  }
}

function readTextFile(targetPath, label, maxBytes = null) {
  const stat = statPath(targetPath, label)
  if (maxBytes !== null && stat.size > maxBytes) {
    throw new Error(`${label} is too large: ${targetPath} (${stat.size} bytes, limit ${maxBytes} bytes)`)
  }
  try {
    return readFileSync(targetPath, 'utf8')
  } catch (error) {
    throw new Error(`Unable to read ${label}: ${targetPath}: ${formatError(error)}`, { cause: error })
  }
}

function readSourceFile(sourcePath) {
  const resolvedPath = assertPathInsideRepo(sourcePath, 'Source path')
  if (!sourceTextCache.has(resolvedPath)) {
    sourceTextCache.set(resolvedPath, readTextFile(resolvedPath, 'source file'))
  }
  return sourceTextCache.get(resolvedPath)
}

function mkdirForFile(targetPath, label) {
  try {
    mkdirSync(dirname(targetPath), { recursive: true })
  } catch (error) {
    throw new Error(`Unable to create ${label} directory: ${dirname(targetPath)}: ${formatError(error)}`, { cause: error })
  }
}

function writeTextFile(targetPath, source, label) {
  try {
    writeFileSync(targetPath, source, 'utf8')
  } catch (error) {
    throw new Error(`Unable to write ${label}: ${targetPath}: ${formatError(error)}`, { cause: error })
  }
}

function createTempDir() {
  try {
    return mkdtempSync(join(tmpdir(), 'neko-hosted-tsx-'))
  } catch (error) {
    throw new Error(`Unable to create hosted TSX temp directory: ${formatError(error)}`, { cause: error })
  }
}

function cleanupTempDir(tempDir) {
  if (!tempDir) return
  try {
    rmSync(tempDir, { recursive: true, force: true })
  } catch (error) {
    console.warn(`Hosted TSX temp cleanup failed: ${tempDir}: ${formatError(error)}`)
  }
}

function isMissingPathError(error) {
  return error && (error.code === 'ENOENT' || error.code === 'ENOTDIR')
}

function isFilePath(candidate, label) {
  const resolvedPath = resolve(candidate)
  if (fileExistsCache.has(resolvedPath)) {
    return fileExistsCache.get(resolvedPath)
  }
  let isFile = false
  try {
    isFile = statSync(resolvedPath).isFile()
  } catch (error) {
    if (!isMissingPathError(error)) {
      throw new Error(`Unable to inspect ${label}: ${resolvedPath}: ${formatError(error)}`, { cause: error })
    }
  }
  fileExistsCache.set(resolvedPath, isFile)
  return isFile
}

function sourceFileFor(sourcePath, source) {
  return ts.createSourceFile(sourcePath, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
}

function moduleSpecifierText(node) {
  return node && typeof node.text === 'string' ? node.text : null
}

function isRelativeSpecifier(specifier) {
  return specifier.startsWith('./') || specifier.startsWith('../')
}

// Follow relative `export ... from` / `export type ... from` declarations in
// `.d.ts` files via the TS AST alongside `findHostedRelativeImportSpecifiers`
// so ambient declaration chains are copied completely into the temp program.
function findRelativeReExportSpecifiers(sourcePath, source) {
  const sourceFile = sourceFileFor(sourcePath, source)
  const specifiers = []
  for (const statement of sourceFile.statements) {
    if (ts.isExportDeclaration(statement) && statement.moduleSpecifier) {
      const specifier = moduleSpecifierText(statement.moduleSpecifier)
      if (specifier && isRelativeSpecifier(specifier)) specifiers.push(specifier)
    }
  }
  return specifiers
}

function replaceRangesWithWhitespace(source, ranges) {
  if (ranges.length === 0) return source
  const chars = source.split('')
  for (const [start, end] of ranges) {
    for (let index = start; index < end; index += 1) {
      if (chars[index] !== '\n' && chars[index] !== '\r') {
        chars[index] = ' '
      }
    }
  }
  return chars.join('')
}

const PYTHON_TOML_EXTRACTOR = `
import json
import pathlib
import sys
import tomllib

results = {}
# Node writes the path list as UTF-8; do not depend on the locale stdin encoding.
# The output stays ASCII because json.dumps escapes non-ASCII by default.
for raw_path in json.loads(sys.stdin.buffer.read().decode("utf-8")):
    try:
        raw_bytes = pathlib.Path(raw_path).read_bytes()
        if raw_bytes.startswith(b"\\xef\\xbb\\xbf"):
            raise ValueError("plugin.toml starts with a UTF-8 BOM; save it as UTF-8 without BOM")
        data = tomllib.loads(raw_bytes.decode("utf-8"))
        plugin_section = data.get("plugin")
        ui_section = plugin_section.get("ui") if isinstance(plugin_section, dict) else None
        if not isinstance(ui_section, dict):
            results[raw_path] = {"ok": True, "disabled": False, "surfaces": []}
            continue
        enabled = ui_section.get("enabled", True)
        disabled = (enabled is False) or (
            isinstance(enabled, str) and enabled.strip().lower() in {"0", "false", "no", "off"}
        )
        surfaces = []
        for kind in ("panel", "guide", "docs"):
            raw_items = ui_section.get(kind)
            if isinstance(raw_items, dict):
                raw_items = [raw_items]
            if not isinstance(raw_items, list):
                continue
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                surface = {"kind": kind}
                for field in ("id", "entry", "mode"):
                    val = item.get(field)
                    if isinstance(val, str):
                        surface[field] = val
                surfaces.append(surface)
        results[raw_path] = {"ok": True, "disabled": disabled, "surfaces": surfaces}
    except Exception as exc:
        results[raw_path] = {"ok": False, "error": str(exc)}

sys.stdout.write(json.dumps(results))
`

let cachedPythonCommand = null

function resolvePythonForTomllib() {
  if (cachedPythonCommand) return cachedPythonCommand
  const candidates = [
    process.env.PYTHON,
    join(repoRoot, '.venv', 'Scripts', 'python.exe'),
    join(repoRoot, '.venv', 'bin', 'python'),
    'python3',
    'python',
  ].filter(Boolean)

  for (const candidate of candidates) {
    if (isAbsolute(candidate) && !existsSync(candidate)) continue
    const probe = spawnSync(candidate, ['-c', 'import tomllib'], { encoding: 'utf8' })
    if (probe.status === 0) {
      cachedPythonCommand = candidate
      return candidate
    }
  }
  throw new Error('Python 3.11+ with stdlib tomllib is required to parse plugin.toml in check-hosted-tsx.')
}

function parsePluginTomlsBatch(tomlPaths) {
  const results = new Map()
  const readablePaths = []
  for (const tomlPath of tomlPaths) {
    try {
      const stat = statPath(tomlPath, 'plugin.toml')
      if (stat.size > maxPluginTomlBytes) {
        results.set(tomlPath, {
          ok: false,
          error: `plugin.toml is too large: ${tomlPath} (${stat.size} bytes, limit ${maxPluginTomlBytes} bytes)`,
        })
        continue
      }
      readablePaths.push(tomlPath)
    } catch (error) {
      results.set(tomlPath, { ok: false, error: formatError(error) })
    }
  }
  if (readablePaths.length === 0) return results

  const pythonCmd = resolvePythonForTomllib()
  const proc = spawnSync(pythonCmd, ['-c', PYTHON_TOML_EXTRACTOR], {
    input: JSON.stringify(readablePaths),
    encoding: 'utf8',
    maxBuffer: 32 * 1024 * 1024,
  })
  if (proc.status !== 0) {
    throw new Error(`Failed to parse plugin.toml batch via Python tomllib: ${(proc.stderr || proc.stdout || '').trim()}`)
  }
  const parsedBatch = JSON.parse(proc.stdout)
  for (const tomlPath of readablePaths) {
    const entry = parsedBatch[tomlPath]
    if (!entry || !entry.ok) {
      results.set(tomlPath, { ok: false, error: entry?.error || `Invalid TOML in ${tomlPath}` })
      continue
    }
    const surfaces = Array.isArray(entry.surfaces) ? entry.surfaces : []
    surfaces.pluginUiDisabled = Boolean(entry.disabled)
    results.set(tomlPath, { ok: true, surfaces })
  }
  return results
}

function normalizeDiagnosticFileKey(filePath) {
  const normalized = resolve(filePath).replace(/\\/g, '/')
  return process.platform === 'win32' ? normalized.toLowerCase() : normalized
}

// Same rule as isJsxHostedPath in hostedTsxModule.mjs: only `.ts` (and `.d.ts`)
// parse without JSX; `.js` helpers may contain JSX.
function isJsxFilePath(filePath) {
  return !/\.ts$/i.test(filePath)
}

function inspectHostedSurfaceAstRules(sourcePath, source) {
  const sourceFile = sourceFileFor(sourcePath, source)
  let usesAlert = false
  let firstUnshadowedGlobalApiPos = null

  function collectScopeBindings(node, boundNames) {
    if (ts.isFunctionLike(node)) {
      for (const param of node.parameters) {
        collectBindingNames(param.name, boundNames)
      }
    }
    if (ts.isBlock(node) || ts.isSourceFile(node)) {
      for (const stmt of node.statements) {
        if (ts.isVariableStatement(stmt)) {
          for (const decl of stmt.declarationList.declarations) {
            collectBindingNames(decl.name, boundNames)
          }
        } else if (
          (ts.isFunctionDeclaration(stmt) || ts.isClassDeclaration(stmt) || ts.isEnumDeclaration(stmt))
          && stmt.name
        ) {
          boundNames.add(stmt.name.text)
        } else if (ts.isImportDeclaration(stmt) && stmt.importClause && !stmt.importClause.isTypeOnly) {
          if (stmt.importClause.name) boundNames.add(stmt.importClause.name.text)
          const named = stmt.importClause.namedBindings
          if (named && ts.isNamespaceImport(named)) {
            boundNames.add(named.name.text)
          } else if (named && ts.isNamedImports(named)) {
            for (const el of named.elements) {
              if (!el.isTypeOnly) boundNames.add(el.name.text)
            }
          }
        }
      }
    }
    if (ts.isCatchClause(node) && node.variableDeclaration) {
      collectBindingNames(node.variableDeclaration.name, boundNames)
    }
  }

  function visit(node, hasLocalApi) {
    let nextHasLocalApi = hasLocalApi
    if (
      !nextHasLocalApi
      && (ts.isSourceFile(node) || ts.isBlock(node) || ts.isFunctionLike(node) || ts.isCatchClause(node))
    ) {
      const scopeBindings = new Set()
      collectScopeBindings(node, scopeBindings)
      if (scopeBindings.has('api')) nextHasLocalApi = true
    }

    if (
      ts.isCallExpression(node)
      && ts.isIdentifier(node.expression)
      && node.expression.text === 'alert'
    ) {
      usesAlert = true
    }

    if (
      firstUnshadowedGlobalApiPos === null
      && !nextHasLocalApi
      && ts.isPropertyAccessExpression(node)
      && ts.isIdentifier(node.expression)
      && node.expression.text === 'api'
    ) {
      firstUnshadowedGlobalApiPos = sourceFile.getLineAndCharacterOfPosition(node.getStart(sourceFile))
    }

    ts.forEachChild(node, (child) => visit(child, nextHasLocalApi))
  }

  visit(sourceFile, false)
  return { usesAlert, firstUnshadowedGlobalApiPos }
}

function inferMode(entry) {
  const normalized = typeof entry === 'string' ? entry.trim().toLowerCase() : ''
  if (!normalized) return 'auto'
  if (normalized.endsWith('.tsx') || normalized.endsWith('.jsx')) return 'hosted-tsx'
  if (normalized.endsWith('.md') || normalized.endsWith('.mdx')) return 'markdown'
  if (normalized.endsWith('.html') || normalized.endsWith('.htm')) return 'static'
  return 'static'
}

function findPluginTomls(targets) {
  const result = []
  const visited = new Set()
  const visit = (abs) => {
    const resolvedPath = resolve(abs)
    if (!isPathInside(repoRoot, resolvedPath)) {
      throw new Error(`Plugin search target outside repo root: ${abs}`)
    }
    if (!existsSync(resolvedPath)) return
    const lstat = lstatPath(resolvedPath, 'plugin search target')
    if (lstat.isSymbolicLink()) return
    const realPath = realpathSync(resolvedPath)
    if (visited.has(realPath)) return
    visited.add(realPath)
    if (!isPathInside(repoRealRoot, realPath)) {
      throw new Error(`Plugin search target outside repo root: ${abs}`)
    }
    const stat = statPath(resolvedPath, 'plugin search target')
    if (stat.isFile() && resolvedPath.endsWith('plugin.toml')) {
      result.push(resolvedPath)
      return
    }
    if (!stat.isDirectory()) return
    const direct = join(resolvedPath, 'plugin.toml')
    if (existsSync(direct) && !lstatPath(direct, 'plugin.toml').isSymbolicLink()) {
      result.push(direct)
    }
    let entries
    try {
      entries = readdirSync(resolvedPath, { withFileTypes: true })
    } catch (error) {
      throw new Error(`Unable to scan plugin directory: ${resolvedPath}: ${formatError(error)}`, { cause: error })
    }
    for (const entry of entries) {
      if (entry.isDirectory()) visit(join(resolvedPath, entry.name))
    }
  }
  for (const target of targets.length > 0 ? targets : ['plugin/plugins']) {
    const abs = isAbsolute(target) ? target : resolve(repoRoot, target)
    visit(abs)
  }
  return Array.from(new Set(result))
}

function surfaceLabel(surface) {
  return `${surface.kind || 'unknown'}:${surface.id || surface.entry || 'main'}`
}

function hasDefaultExport(sourcePath, source) {
  const sourceFile = sourceFileFor(sourcePath, source)
  return sourceFile.statements.some((statement) => {
    if (ts.isExportAssignment(statement) && !statement.isExportEquals) {
      return true
    }
    // `export { Panel as default }` and `export { default } from './view'`:
    // the runtime links both as the entry's default export.
    if (
      ts.isExportDeclaration(statement)
      && !statement.isTypeOnly
      && statement.exportClause
      && ts.isNamedExports(statement.exportClause)
    ) {
      return statement.exportClause.elements.some(
        (element) => !element.isTypeOnly && element.name.text === 'default',
      )
    }
    const modifierKinds = new Set((statement.modifiers || []).map((modifier) => modifier.kind))
    return modifierKinds.has(ts.SyntaxKind.ExportKeyword) && modifierKinds.has(ts.SyntaxKind.DefaultKeyword)
  })
}

// Dynamic import() can't resolve inside the iframe srcdoc, so the gate rejects
// it. This is done on the TS AST (not the shared text scanner) because the AST
// correctly ignores `import(` that appears in JSX text or a template expression
// — a string scanner would either miss it (templates) or false-reject it (JSX).
function assertNoDynamicImport(sourcePath, source) {
  const sourceFile = sourceFileFor(sourcePath, source)
  const visit = (node) => {
    if (ts.isCallExpression(node) && node.expression.kind === ts.SyntaxKind.ImportKeyword) {
      throw new Error(
        `Dynamic import is not supported in hosted TSX: ${relative(repoRoot, sourcePath).replace(/\\/g, '/')}`,
      )
    }
    ts.forEachChild(node, visit)
  }
  visit(sourceFile)
}

function getHostedUiExportedTypes() {
  if (cachedHostedUiExportedTypes) return cachedHostedUiExportedTypes
  const source = readSourceFile(hostedUiIndexPath)
  const sourceFile = sourceFileFor(hostedUiIndexPath, source)
  const names = []
  for (const statement of sourceFile.statements) {
    const modifiers = ts.canHaveModifiers(statement) ? ts.getModifiers(statement) : undefined
    const isExported = Boolean(modifiers?.some((modifier) => modifier.kind === ts.SyntaxKind.ExportKeyword))
    if (!isExported) continue
    if (
      (ts.isTypeAliasDeclaration(statement) || ts.isInterfaceDeclaration(statement))
      && statement.name
    ) {
      names.push(statement.name.text)
    }
  }
  cachedHostedUiExportedTypes = names
  return names
}

function collectBindingNames(bindingName, target) {
  if (!bindingName) return
  if (ts.isIdentifier(bindingName)) {
    target.add(bindingName.text)
    return
  }
  if (ts.isObjectBindingPattern(bindingName) || ts.isArrayBindingPattern(bindingName)) {
    for (const element of bindingName.elements) {
      if (ts.isBindingElement(element)) {
        collectBindingNames(element.name, target)
      }
    }
  }
}

function collectLocalDeclarations(sourcePath, source) {
  const sourceFile = sourceFileFor(sourcePath, source)
  const localTypes = new Set()
  const localValues = new Set()
  for (const statement of sourceFile.statements) {
    if (ts.isTypeAliasDeclaration(statement) || ts.isInterfaceDeclaration(statement)) {
      if (statement.name) localTypes.add(statement.name.text)
    } else if (ts.isFunctionDeclaration(statement)) {
      if (statement.name) localValues.add(statement.name.text)
    } else if (ts.isClassDeclaration(statement) || ts.isEnumDeclaration(statement)) {
      if (statement.name) {
        localTypes.add(statement.name.text)
        localValues.add(statement.name.text)
      }
    } else if (ts.isVariableStatement(statement)) {
      for (const declaration of statement.declarationList.declarations) {
        collectBindingNames(declaration.name, localValues)
      }
    } else if (ts.isModuleDeclaration(statement)) {
      if (statement.name && ts.isIdentifier(statement.name)) {
        localTypes.add(statement.name.text)
        localValues.add(statement.name.text)
      }
    } else if (ts.isImportDeclaration(statement)) {
      const specifier = moduleSpecifierText(statement.moduleSpecifier)
      if (specifier === '@neko/plugin-ui' || specifier === 'neko:ui') continue
      const clause = statement.importClause
      if (!clause) continue
      if (clause.name) {
        localTypes.add(clause.name.text)
        localValues.add(clause.name.text)
      }
      const bindings = clause.namedBindings
      if (!bindings) continue
      if (ts.isNamespaceImport(bindings)) {
        localTypes.add(bindings.name.text)
        localValues.add(bindings.name.text)
      } else if (ts.isNamedImports(bindings)) {
        for (const element of bindings.elements) {
          localTypes.add(element.name.text)
          localValues.add(element.name.text)
        }
      }
    } else if (ts.isImportEqualsDeclaration(statement)) {
      localTypes.add(statement.name.text)
      localValues.add(statement.name.text)
    }
  }
  return { localTypes, localValues }
}

function collectHostedUiImportAliases(sourcePath, source, exportedTypeSet) {
  const sourceFile = sourceFileFor(sourcePath, source)
  const explicitTypeImports = []
  const explicitTypeLocalNames = new Set()
  const namespaceImports = []
  const explicitUnaliasedValues = new Set()
  const explicitValueLocalNames = new Set()
  const valueAliasDecls = []
  for (const statement of sourceFile.statements) {
    if (!ts.isImportDeclaration(statement)) continue
    const specifier = moduleSpecifierText(statement.moduleSpecifier)
    if (specifier !== '@neko/plugin-ui' && specifier !== 'neko:ui') continue
    const clause = statement.importClause
    if (!clause) continue
    if (clause.name && !clause.isTypeOnly) {
      explicitValueLocalNames.add(clause.name.text)
      if (clause.name.text !== 'NekoUi') {
        valueAliasDecls.push(`const ${clause.name.text} = NekoUi;`)
      }
    }
    const bindings = clause.namedBindings
    if (!bindings) continue
    if (ts.isNamespaceImport(bindings)) {
      const ns = bindings.name.text
      explicitTypeLocalNames.add(ns)
      explicitValueLocalNames.add(ns)
      if (ns !== 'NekoUi') {
        namespaceImports.push(
          clause.isTypeOnly
            ? `import type * as ${ns} from "@neko/plugin-ui";`
            : `import * as ${ns} from "@neko/plugin-ui";`,
        )
      }
    } else if (ts.isNamedImports(bindings)) {
      for (const element of bindings.elements) {
        const orig = element.propertyName ? element.propertyName.text : element.name.text
        const local = element.name.text
        const isTypeOnly = Boolean(clause.isTypeOnly || element.isTypeOnly)
        if (exportedTypeSet.has(orig)) {
          explicitTypeLocalNames.add(local)
          explicitValueLocalNames.add(local)
          explicitTypeImports.push(local === orig ? orig : `${orig} as ${local}`)
        } else if (HOSTED_UI_GLOBAL_NAME_SET.has(orig) || HOSTED_UI_SPECIAL_VALUE_NAMES.has(orig)) {
          if (isTypeOnly) {
            explicitTypeLocalNames.add(local)
            explicitValueLocalNames.add(local)
            explicitTypeImports.push(local === orig ? orig : `${orig} as ${local}`)
          } else if (local !== orig) {
            explicitValueLocalNames.add(local)
            valueAliasDecls.push(`const ${local} = NekoUi.${orig};`)
          } else {
            explicitUnaliasedValues.add(orig)
          }
        }
      }
    }
  }
  return {
    explicitTypeImports,
    explicitTypeLocalNames,
    namespaceImports,
    explicitUnaliasedValues,
    explicitValueLocalNames,
    valueAliasDecls,
  }
}

function tempCheckPathForEntry(sourcePath, tempDir, entryIndex) {
  const targetPath = tempPathForSource(sourcePath, tempDir)
  return `${targetPath}.__hosted_entry_${entryIndex}.tsx`
}

function stripHostedUiImports(sourcePath, source) {
  const sourceFile = sourceFileFor(sourcePath, source)
  const ranges = sourceFile.statements
    .filter((statement) => {
      if (!ts.isImportDeclaration(statement)) return false
      const specifier = moduleSpecifierText(statement.moduleSpecifier)
      return specifier === '@neko/plugin-ui' || specifier === 'neko:ui'
    })
    .map((statement) => [statement.getStart(sourceFile), statement.end])
  return replaceRangesWithWhitespace(source, ranges)
}

function tempPathForSource(sourcePath, tempDir) {
  const resolvedPath = assertPathInsideRepo(sourcePath, 'Source path')
  const rel = relative(repoRoot, resolvedPath)
  if (rel.startsWith('..') || isAbsolute(rel)) {
    throw new Error(`Source path outside repo root: ${sourcePath}`)
  }
  const tempRoot = resolve(tempDir)
  const targetPath = resolve(tempRoot, rel)
  if (!isPathInside(tempRoot, targetPath)) {
    throw new Error(`Temp output path outside temp directory: ${sourcePath}`)
  }
  return targetPath
}

function resolveRelativeImport(fromPath, specifier, pluginRoot) {
  if (!isRelativeSpecifier(specifier)) return null
  const fromResolved = assertPathInsideRepo(fromPath, 'Import source path')
  const resolvedPluginRoot = assertPathInsideRepo(pluginRoot, 'Plugin root')
  const cacheKey = `${fromResolved}\0${specifier}\0${resolvedPluginRoot}`
  if (importResolutionCache.has(cacheKey)) {
    return importResolutionCache.get(cacheKey)
  }
  const basePath = resolve(dirname(fromResolved), specifier)
  if (!isPathInside(repoRoot, basePath)) {
    throw new Error(`Relative import outside repo root: ${fromPath} imports ${specifier}`)
  }
  const candidates = [
    basePath,
    `${basePath}.tsx`,
    `${basePath}.ts`,
    `${basePath}.jsx`,
    `${basePath}.js`,
    join(basePath, 'index.tsx'),
    join(basePath, 'index.ts'),
    join(basePath, 'index.jsx'),
    join(basePath, 'index.js'),
  ]
  for (const candidate of candidates) {
    const resolvedCandidate = resolve(candidate)
    if (!isPathInside(repoRoot, resolvedCandidate)) {
      throw new Error(`Relative import candidate outside repo root: ${fromPath} imports ${specifier}`)
    }
    if (isFilePath(resolvedCandidate, 'relative import candidate')) {
      const dependencyPath = assertPathInsidePluginRoot(
        resolvedCandidate,
        resolvedPluginRoot,
        'Relative import dependency',
      )
      importResolutionCache.set(cacheKey, dependencyPath)
      return dependencyPath
    }
  }
  importResolutionCache.set(cacheKey, null)
  return null
}

function resolveRelativeTypeDeclaration(fromPath, specifier, pluginRoot) {
  if (!isRelativeSpecifier(specifier)) return null
  const fromResolved = assertPathInsideRepo(fromPath, 'Import source path')
  const resolvedPluginRoot = assertPathInsideRepo(pluginRoot, 'Plugin root')
  const basePath = resolve(dirname(fromResolved), specifier)
  if (!isPathInside(repoRoot, basePath)) {
    throw new Error(`Relative type import outside repo root: ${fromPath} imports ${specifier}`)
  }
  // Always try appending declaration/source extensions, even when the basename
  // already looks like it has one (e.g. `./theme.dark` backed by
  // `theme.dark.d.ts`) — same as the runtime dependency resolver.
  const candidates = [
    basePath,
    `${basePath}.d.ts`,
    `${basePath}.tsx`,
    `${basePath}.ts`,
    `${basePath}.jsx`,
    `${basePath}.js`,
    join(basePath, 'index.d.ts'),
    join(basePath, 'index.tsx'),
    join(basePath, 'index.ts'),
    join(basePath, 'index.jsx'),
    join(basePath, 'index.js'),
  ]
  for (const candidate of candidates) {
    const resolvedCandidate = resolve(candidate)
    if (!isPathInside(repoRoot, resolvedCandidate)) {
      throw new Error(`Relative type import candidate outside repo root: ${fromPath} imports ${specifier}`)
    }
    if (isFilePath(resolvedCandidate, 'relative type import candidate')) {
      return assertPathInsidePluginRoot(
        resolvedCandidate,
        resolvedPluginRoot,
        'Relative type import declaration',
      )
    }
  }
  return null
}

function dependencyCycleMessage(cyclePaths) {
  return cyclePaths
    .map((cyclePath) => relative(repoRoot, cyclePath).replace(/\\/g, '/'))
    .join(' -> ')
}

function copyRelativeTypeDeclaration(sourcePath, tempDir, pluginRoot, copiedDeclarations) {
  const resolvedPath = assertPathInsideRepo(sourcePath, 'Type declaration path')
  if (copiedDeclarations.has(resolvedPath)) return
  const source = readSourceFile(resolvedPath)
  const targetPath = tempPathForSource(resolvedPath, tempDir)
  mkdirForFile(targetPath, 'hosted TSX type declaration copy')
  writeTextFile(targetPath, source, 'hosted TSX type declaration copy')
  copiedDeclarations.add(resolvedPath)

  const { runtime: runtimeSpecifiers, typeOnly: typeOnlySpecifiers } = findHostedRelativeImportSpecifiers(
    source,
    // A type-only import can point at a `.tsx` component file; parse it with JSX.
    { allowJsx: isJsxFilePath(resolvedPath), path: resolvedPath },
  )
  const reExportSpecifiers = findRelativeReExportSpecifiers(resolvedPath, source)
  for (const specifier of new Set([...runtimeSpecifiers, ...typeOnlySpecifiers, ...reExportSpecifiers])) {
    const dependencyPath = resolveRelativeTypeDeclaration(resolvedPath, specifier, pluginRoot)
    if (dependencyPath) {
      copyRelativeTypeDeclaration(dependencyPath, tempDir, pluginRoot, copiedDeclarations)
    }
  }
}

function copyRelativeDependencies(
  sourcePath,
  tempDir,
  pluginRoot,
  copied = new Set(),
  visiting = [],
  depth = 0,
  copiedDeclarations = new Set(),
  graphState = { bundledDependencies: new Map(), hasMissingRuntimeDependency: false },
) {
  const resolvedPath = assertPathInsideRepo(sourcePath, 'Source path')
  const cycleStart = visiting.indexOf(resolvedPath)
  if (cycleStart >= 0) {
    const cycle = [...visiting.slice(cycleStart), resolvedPath]
    throw new Error(
      `Circular hosted TSX dependency: ${dependencyCycleMessage(cycle)}; `
      + 'if these modules only import types from each other, write `import type { ... }` so the import is erased',
    )
  }
  if (copied.has(resolvedPath)) return graphState
  if (depth > maxRelativeImportDepth) {
    throw new Error(`Relative import depth exceeded ${maxRelativeImportDepth}: ${resolvedPath}`)
  }
  visiting.push(resolvedPath)
  const source = readSourceFile(resolvedPath)
  const allowJsx = isJsxFilePath(resolvedPath)
  assertHostedReservedBindings(source, { allowJsx, path: resolvedPath })
  assertHostedExportContract(source, { allowJsx, path: resolvedPath })
  assertHostedImportContract(source, { allowJsx, path: resolvedPath })
  assertNoDynamicImport(resolvedPath, source)
  if (depth > 0) {
    const targetPath = tempPathForSource(resolvedPath, tempDir)
    mkdirForFile(targetPath, 'hosted TSX copy')
    writeTextFile(targetPath, source, 'hosted TSX dependency copy')
    const relDepPath = relative(pluginRoot, resolvedPath).replace(/\\/g, '/')
    graphState.bundledDependencies.set(relDepPath, { path: relDepPath, source })
  }

  try {
    const { runtime: runtimeSpecifiers, typeOnly: typeOnlySpecifiers } = findHostedRelativeImportSpecifiers(
      source,
      { allowJsx, path: resolvedPath },
    )
    for (const specifier of runtimeSpecifiers) {
      const dependencyPath = resolveRelativeImport(resolvedPath, specifier, pluginRoot)
      if (dependencyPath) {
        copyRelativeDependencies(
          dependencyPath,
          tempDir,
          pluginRoot,
          copied,
          visiting,
          depth + 1,
          copiedDeclarations,
          graphState,
        )
      } else {
        graphState.hasMissingRuntimeDependency = true
      }
    }
    for (const specifier of typeOnlySpecifiers) {
      const dependencyPath = resolveRelativeTypeDeclaration(resolvedPath, specifier, pluginRoot)
      if (dependencyPath) {
        copyRelativeTypeDeclaration(dependencyPath, tempDir, pluginRoot, copiedDeclarations)
      }
    }
    copied.add(resolvedPath)
  } finally {
    visiting.pop()
  }
  return graphState
}

// The surface iframe runs the linked bundle as a classic `<script>`
// (tsxRuntime.ts). Sucrase output that is valid per module can still be
// invalid once linked into that script (e.g. `import.meta`, top-level
// `await`), so compile the final bundle as a script without running it:
// `vm.Script` only parses/compiles, it never evaluates plugin code.
function assertHostedBundleParses(bundle, entryPath) {
  try {
    new vm.Script(bundle, { filename: `${entryPath} (hosted bundle)` })
  } catch (error) {
    throw new Error(`Hosted TSX final bundle does not parse as a browser script: ${entryPath}: ${formatError(error)}`)
  }
}

function createCheckFile(entryPath, tempDir, surface, tomlPath, entryIndex) {
  const resolvedEntryPath = assertPathInsideRepo(entryPath, 'Hosted TSX entry')
  const pluginRoot = dirname(tomlPath)
  const source = readSourceFile(resolvedEntryPath)
  const exportedTypes = getHostedUiExportedTypes()
  const exportedTypeSet = new Set(exportedTypes)
  const {
    explicitTypeImports,
    explicitTypeLocalNames,
    namespaceImports,
    explicitUnaliasedValues,
    explicitValueLocalNames,
    valueAliasDecls,
  } = collectHostedUiImportAliases(
    resolvedEntryPath,
    source,
    exportedTypeSet,
  )
  const stripped = stripHostedUiImports(resolvedEntryPath, source)
  const { localTypes, localValues } = collectLocalDeclarations(resolvedEntryPath, stripped)
  const checkPath = tempCheckPathForEntry(resolvedEntryPath, tempDir, entryIndex)
  const prefixLines = 6
  const autoInjectedTypes = exportedTypes.filter(
    (name) => !localTypes.has(name) && !explicitTypeLocalNames.has(name),
  )
  const typeImportSpecifiers = Array.from(new Set([...autoInjectedTypes, ...explicitTypeImports]))
  const typeImportParts = []
  if (typeImportSpecifiers.length > 0) {
    typeImportParts.push(`import type { ${typeImportSpecifiers.join(', ')} } from "@neko/plugin-ui";`)
  }
  typeImportParts.push(...namespaceImports)
  const typeImportLine = typeImportParts.join(' ')
  const destructureNames = HOSTED_UI_GLOBAL_NAMES.filter(
    (name) => !explicitValueLocalNames.has(name)
      && (!localValues.has(name) || explicitUnaliasedValues.has(name)),
  )
  const valueParts = []
  if (destructureNames.length > 0) {
    valueParts.push(`const { ${destructureNames.join(', ')} } = NekoUi;`)
  }
  valueParts.push(...valueAliasDecls)
  const valueDestructureLine = valueParts.join(' ')
  const hDeclLine = !explicitValueLocalNames.has('h')
    && (!localValues.has('h') || explicitUnaliasedValues.has('h'))
    ? 'declare const h: any;'
    : ''
  const fragmentDeclLine = !explicitValueLocalNames.has('Fragment')
    && (!localValues.has('Fragment') || explicitUnaliasedValues.has('Fragment'))
    ? 'declare const Fragment: any;'
    : ''
  const dependencyGraph = copyRelativeDependencies(resolvedEntryPath, tempDir, pluginRoot)
  const relativeEntryPath = relative(pluginRoot, resolvedEntryPath).replace(/\\/g, '/')
  // Smoke-compile through the exact browser Sucrase + CJS bundle pipeline when
  // the entire transitive runtime dependency graph exists on disk (if any
  // direct or transitive import is missing, skip the smoke bundle so TypeScript
  // reports the missing module at its exact file:line:col below).
  if (!dependencyGraph.hasMissingRuntimeDependency) {
    const bundle = compileHostedTsxBundle(
      source,
      Array.from(dependencyGraph.bundledDependencies.values()),
      relativeEntryPath,
    )
    assertHostedBundleParses(bundle, resolvedEntryPath)
  }
  mkdirForFile(checkPath, 'hosted TSX check')
  writeTextFile(
    checkPath,
    `/// <reference path="${hostedUiGlobalsPath}" />\nimport * as NekoUi from "@neko/plugin-ui";\n${typeImportLine}\n${valueDestructureLine}\n${hDeclLine}\n${fragmentDeclLine}\n${stripped}\n`,
    'hosted TSX check file',
  )
  return {
    checkPath,
    entryPath: resolvedEntryPath,
    source,
    surface,
    tomlPath,
    prefixLines,
    hasDefaultExport: hasDefaultExport(resolvedEntryPath, source),
  }
}

function formatDiagnostic(diagnostic, metaByCheckPath) {
  const message = ts.flattenDiagnosticMessageText(diagnostic.messageText, '\n')
  const hintedMessage = withHostedHint(message)
  if (diagnostic.file && diagnostic.start !== undefined) {
    const meta = metaByCheckPath.get(normalizeDiagnosticFileKey(diagnostic.file.fileName))
    const pos = diagnostic.file.getLineAndCharacterOfPosition(diagnostic.start)
    if (meta) {
      const sourceLine = Math.max(1, pos.line + 1 - meta.prefixLines)
      return `${meta.entryPath}:${sourceLine}:${pos.character + 1} [${surfaceLabel(meta.surface)}] - ${hintedMessage}`
    }
    return `${diagnostic.file.fileName}:${pos.line + 1}:${pos.character + 1} - ${hintedMessage}`
  }
  return hintedMessage
}

function hostedHintForMessage(message) {
  if (/Dynamic import is not supported/i.test(message)) {
    return 'Use a static relative import (`import { X } from "./x"`) or move async work into `useAsync`/`props.api.call`.'
  }
  if (/bare module/i.test(message) || /cannot resolve inside the surface iframe/i.test(message)) {
    return 'Hosted TSX only bundles relative plugin files and `@neko/plugin-ui`; move third-party code behind a plugin action or a curated UI module.'
  }
  if (/Use props\.api/i.test(message) || /global api object/i.test(message)) {
    return 'Accept `props: PluginSurfaceProps` in your default component and call `props.api.call(...)` or `props.api.refresh()`.'
  }
  if (/must export a default function component/i.test(message)) {
    return 'Add `export default function Panel(props: PluginSurfaceProps) { return <Page /> }` to the entry file.'
  }
  if (/Cannot find name/i.test(message) || /has no exported member/i.test(message)) {
    return 'Check that the component is exported from `@neko/plugin-ui`, or import it with `import { Component } from "@neko/plugin-ui"`.'
  }
  return ''
}

function withHostedHint(message) {
  const hint = hostedHintForMessage(message)
  return hint ? `${message} Hint: ${hint}` : message
}

function main() {
  let tempDir = null
  let ambientGlobalsPath = null
  let entryCounter = 0
  const checkFiles = []
  const errors = []
  const warnings = []

  try {
    const pluginTomls = findPluginTomls(process.argv.slice(2))
    tempDir = createTempDir()
    // Ambient declarations so copied dependency files (checked verbatim, without
    // the entry's destructuring prelude) can use the runtime's bare UI globals.
    ambientGlobalsPath = join(tempDir, '__hosted_globals.d.ts')
    writeTextFile(
      ambientGlobalsPath,
      HOSTED_UI_GLOBAL_NAMES.map((name) => `declare const ${name}: any;`).join('\n') +
        '\ndeclare const h: any;\ndeclare const Fragment: any;\n',
      'hosted TSX ambient globals',
    )

    const parsedTomls = parsePluginTomlsBatch(pluginTomls)

    for (const tomlPath of pluginTomls) {
      const pluginDir = dirname(tomlPath)
      const parsedToml = parsedTomls.get(tomlPath)
      if (!parsedToml || !parsedToml.ok) {
        errors.push(`${tomlPath}:1:1 - ${parsedToml?.error || 'Failed to parse plugin.toml'}`)
        continue
      }
      const surfaces = parsedToml.surfaces
      // Skip plugins whose UI manifest is disabled — the server won't expose
      // these surfaces, so they shouldn't be able to fail the check.
      if (surfaces.pluginUiDisabled) continue
      for (const surface of surfaces) {
        const entry = typeof surface.entry === 'string' ? surface.entry.trim() : ''
        const rawMode = typeof surface.mode === 'string' ? surface.mode.trim().toLowerCase() : ''
        const mode = rawMode || inferMode(entry)
        if (!entry || mode !== 'hosted-tsx') continue
        const label = surfaceLabel(surface)
        const entryPath = resolve(pluginDir, entry)
        const entryInsideRepo = isPathInside(repoRoot, entryPath)
        const entryInsidePlugin = isPathInside(pluginDir, entryPath)
        if (!entryInsideRepo) {
          errors.push(`${tomlPath}:1:1 [${label}] - Hosted TSX entry outside repo root: ${entry}`)
          continue
        }
        if (!entryInsidePlugin) {
          errors.push(`${tomlPath}:1:1 [${label}] - Hosted TSX entry outside plugin root: ${entry}`)
          continue
        }
        if (!existsSync(entryPath)) {
          errors.push(`${tomlPath}:1:1 [${label}] - hosted-tsx entry not found: ${entry}`)
          continue
        }
        let checkedEntryPath
        try {
          checkedEntryPath = assertPathInsidePluginRoot(entryPath, pluginDir, 'Hosted TSX entry')
        } catch (error) {
          errors.push(`${entryPath}:1:1 [${label}] - ${formatError(error)}`)
          continue
        }
        let checkFile
        try {
          checkFile = createCheckFile(checkedEntryPath, tempDir, surface, tomlPath, entryCounter++)
        } catch (error) {
          errors.push(`${entryPath}:1:1 [${label}] - ${withHostedHint(formatError(error))}`)
          continue
        }
        checkFiles.push(checkFile)
        if (!checkFile.hasDefaultExport) {
          errors.push(`${entryPath}:1:1 [${label}] - ${withHostedHint('Hosted TSX must export a default function component.')}`)
        }
        const astRules = inspectHostedSurfaceAstRules(checkedEntryPath, checkFile.source)
        if (astRules.usesAlert) {
          warnings.push(`${entryPath} [${label}] - Prefer inline UI errors over alert(); use ActionForm/ActionButton onError or InlineError.`)
        }
        if (astRules.firstUnshadowedGlobalApiPos) {
          const line = astRules.firstUnshadowedGlobalApiPos.line + 1
          const col = astRules.firstUnshadowedGlobalApiPos.character + 1
          errors.push(`${entryPath}:${line}:${col} [${label}] - ${withHostedHint('Use props.api from PluginSurfaceProps instead of the global api object.')}`)
        }
      }
    }

    if (checkFiles.length === 0 && errors.length === 0) {
      console.log('No hosted-tsx surfaces found.')
      return
    }

    let diagnostics = []
    let metaByCheckPath = new Map()
    if (checkFiles.length > 0) {
      metaByCheckPath = new Map(checkFiles.map((item) => [normalizeDiagnosticFileKey(item.checkPath), item]))
      const program = ts.createProgram([ambientGlobalsPath, ...checkFiles.map((item) => item.checkPath)], {
        jsx: ts.JsxEmit.React,
        jsxFactory: 'h',
        jsxFragmentFactory: 'Fragment',
        module: ts.ModuleKind.ESNext,
        moduleDetection: ts.ModuleDetectionKind.Force,
        target: ts.ScriptTarget.ES2020,
        moduleResolution: ts.ModuleResolutionKind.Bundler,
        baseUrl: repoRoot,
        paths: {
          '@neko/plugin-ui': ['plugin/sdk/hosted-ui'],
        },
        noEmit: true,
        strict: false,
        skipLibCheck: true,
        esModuleInterop: true,
        allowSyntheticDefaultImports: true,
        // A missing side-effect import (`import './setup'`) skips the smoke
        // bundle above; without this flag TypeScript would not report it either,
        // and the gate would pass a surface whose backend lookup 404s.
        noUncheckedSideEffectImports: true,
        // The dependency resolver bundles .js/.jsx/.mjs helpers; include them in
        // the program so a syntactically broken JS helper is diagnosed here
        // instead of passing the check and failing in the iframe.
        allowJs: true,
      })
      diagnostics = ts.getPreEmitDiagnostics(program)
    }
    if (warnings.length > 0) {
      console.warn('Hosted TSX warnings:')
      for (const warning of warnings) {
        console.warn(`  ${warning}`)
      }
    }
    if (errors.length > 0 || diagnostics.length > 0) {
      console.error('Hosted TSX check failed:')
      for (const error of errors) {
        console.error(`  ${error}`)
      }
      for (const diagnostic of diagnostics) {
        console.error(`  ${formatDiagnostic(diagnostic, metaByCheckPath)}`)
      }
      process.exitCode = 1
      return
    }
    console.log(`Hosted TSX check passed (${checkFiles.length} file${checkFiles.length === 1 ? '' : 's'}).`)
  } catch (error) {
    console.error('Hosted TSX check failed:')
    console.error(`  ${formatError(error)}`)
    process.exitCode = 1
  } finally {
    cleanupTempDir(tempDir)
  }
}

main()
