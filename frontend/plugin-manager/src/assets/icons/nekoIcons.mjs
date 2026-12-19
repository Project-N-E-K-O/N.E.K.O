/**
 * 图标登记表（static/avatar/avatar-ui-icons.js，window.NekoIcons）在插件管理页里的入口。
 *
 * 插件管理页由插件服务（48916）发，拿不到主服务的 /static，所以不在运行时加载那个脚本，
 * 而是构建时（vite 开发服务、vite build、vitest 都一样）用 node 的 vm 把登记表跑一遍，
 * 吐出虚拟模块 `virtual:neko-icons`，每个图标两个具名导出，打包器只留用到的那几个：
 *   icon<驼峰名>      （chev-left → iconChevLeft）     `{ name, line }`：小图标，只有细线版
 *   icon<驼峰名>Entry （puzzle → iconPuzzleEntry）      `{ name, line, cut }`：入口图标；没有剪纸层的名字和上面那个是同一个对象
 *   line：NekoIcons.path(name)，细线版那一段
 *   cut ：NekoIcons.cut(name, NEKO_ICON_MASK) 那一段，按「前、主体、中、主体、后」拆开存（叠影和主体是同一段，只存一份；
 *         各图标一样的那几截放在 NEKO_ICON_CUT 里共用）。nekoIconCut(icon, 蒙版id) 拼回去，和登记表的输出一字不差（有测试）。
 *         剪纸层怎么画（蒙版、自动叠影）只有登记表那一份，这边只是把它的输出拆开存、原样拼回去。
 * 小图标和入口图标分开导出：只按小图标用的地方（侧栏 16px 的 flask、语言钮的 globe）不带剪纸数据，剪纸数据只跟着用它画入口的页面走。
 * 画的组件是 src/components/common/NekoIcon.vue。
 *
 * 登记表路径默认是仓库里的 static/avatar/avatar-ui-icons.js，环境变量 NEKO_ICONS_REGISTRY 可以指到别的文件
 * （测试、过渡期用；相对路径按当前目录算）。登记表里没有的名字：导入它的文件在转换时就报错（不会出空图）。
 */
import { createHash } from 'node:crypto'
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'

export const VIRTUAL_NEKO_ICONS_ID = 'virtual:neko-icons'
const RESOLVED_VIRTUAL_NEKO_ICONS_ID = `\0${VIRTUAL_NEKO_ICONS_ID}`
export const NEKO_ICON_MASK = '__NK_MASK__'

// 从本文件的路径拼（不用 new URL(相对, import.meta.url)：happy-dom 下全局的 URL 是 DOM 那个）
const HERE = dirname(fileURLToPath(import.meta.url))
export const DEFAULT_NEKO_ICONS_REGISTRY = resolve(HERE, '../../../../../static/avatar/avatar-ui-icons.js')
export const NEKO_ICONS_DTS_PATH = resolve(HERE, 'neko-icons.generated.d.ts')

// 虚拟模块里除了图标以外的导出
const EXTRA_EXPORTS = new Set(['NEKO_ICON_MASK', 'NEKO_ICON_CUT', 'nekoIconCut', 'NekoIconDef', 'NekoIconCut'])

// 剪纸层里叠影和主体是同一段（登记表的 cutMarkup 写了两遍）。拆的时候认这两个组的开头；认不出来（比如 flat 没有叠影）就整段存
const CUT_UNDER_OPEN = '<g class="nk-i-under"'
const CUT_BODY_OPEN = '<g class="nk-i-body">'
const CUT_GROUP_CLOSE = '</g>'

/** cut === pre + body + mid + body + post；拆不开给 null */
export function splitNekoIconCut(cut) {
  const under = cut.indexOf(CUT_UNDER_OPEN)
  const bodyOpen = cut.indexOf(CUT_BODY_OPEN)
  if (under < 0 || bodyOpen < under) return null
  const bodyStart = cut.indexOf('>', under) + 1
  const bodyEnd = bodyOpen - CUT_GROUP_CLOSE.length
  if (bodyStart <= 0 || bodyEnd < bodyStart || cut.slice(bodyEnd, bodyOpen) !== CUT_GROUP_CLOSE) return null
  const body = cut.slice(bodyStart, bodyEnd)
  const after = bodyOpen + CUT_BODY_OPEN.length
  if (!body || !cut.startsWith(body, after)) return null
  const parts = {
    pre: cut.slice(0, bodyStart),
    body,
    mid: cut.slice(bodyEnd, after),
    post: cut.slice(after + body.length),
  }
  return parts.pre + parts.body + parts.mid + parts.body + parts.post === cut ? parts : null
}

const commonPrefix = (list) => {
  let n = Math.min(...list.map((s) => s.length))
  for (const s of list) while (n && !s.startsWith(list[0].slice(0, n))) n--
  return list[0].slice(0, n)
}
const commonSuffix = (list) => {
  const rev = (s) => [...s].reverse().join('')
  return rev(commonPrefix(list.map(rev)))
}

/**
 * 给每个图标定剪纸层怎么存。各图标一样的几截收进共用的 shared = [A, B, C, D, E]：
 *   cut === A + 镂空 + B + 主体 + C + 主体 + D + 点睛 + E，每个图标只存 [镂空, 主体, 点睛]。
 * 拆不开、或者「中」和别人不一样的整段存（字符串）。拼法见 renderNekoIconsModule 里的 nekoIconCut。
 */
export function packNekoIconCuts(icons) {
  const split = new Map()
  for (const icon of icons) {
    const parts = icon.cut ? splitNekoIconCut(icon.cut) : null
    if (parts) split.set(icon.name, parts)
  }
  const packed = new Map(icons.map((icon) => [icon.name, icon.cut]))
  if (split.size < 2) return { shared: null, packed }
  const all = [...split.values()]
  // 「中」最常见的那个当共用的；不一样的那几个整段存
  const midCount = new Map()
  for (const p of all) midCount.set(p.mid, (midCount.get(p.mid) ?? 0) + 1)
  const mid = [...midCount.entries()].sort((a, b) => b[1] - a[1])[0][0]
  const group = all.filter((p) => p.mid === mid)
  if (group.length < 2) return { shared: null, packed }
  const pres = group.map((p) => p.pre)
  const posts = group.map((p) => p.post)
  const a = commonPrefix(pres)
  const b = commonSuffix(pres.map((s) => s.slice(a.length)))
  const d = commonPrefix(posts)
  const e = commonSuffix(posts.map((s) => s.slice(d.length)))
  const shared = [a, b, mid, d, e]
  for (const [name, p] of split) {
    if (p.mid !== mid) continue
    const holes = p.pre.slice(a.length, p.pre.length - b.length)
    const warm = p.post.slice(d.length, p.post.length - e.length)
    const triple = [holes, p.body, warm]
    if (joinNekoIconCut(triple, shared) !== icons.find((icon) => icon.name === name).cut) continue
    packed.set(name, triple)
  }
  return { shared, packed }
}

/** 拼回去（和虚拟模块里的 nekoIconCut 同一个拼法，构建时自查用） */
export function joinNekoIconCut(cut, shared) {
  if (typeof cut === 'string') return cut
  const [a, b, c, d, e] = shared
  return a + cut[0] + b + cut[1] + c + cut[1] + d + cut[2] + e
}

export function resolveNekoIconsRegistryPath(env = process.env) {
  const fromEnv = env.NEKO_ICONS_REGISTRY
  return fromEnv ? resolve(fromEnv) : DEFAULT_NEKO_ICONS_REGISTRY
}

/** chev-left → iconChevLeft */
export function nekoIconExportName(name) {
  return `icon${String(name)
    .split('-')
    .map((part) => (part ? part[0].toUpperCase() + part.slice(1) : ''))
    .join('')}`
}

/**
 * 把登记表跑一遍，按文件里出现的顺序给出全部图标。
 * 登记表没有「列出全部名字」的接口：名字从 PATHS 里 `名字: '<…'` 这种写法抠出来（登记表自己的测试也按这个格式匹配），
 * 再用 NekoIcons.has 核一遍。
 */
export function readNekoIconsRegistry(source, filename = 'avatar-ui-icons.js') {
  const sandbox = {
    window: {},
    document: {
      createElementNS() {
        throw new Error('[neko-icons] the registry must not build DOM while loading')
      },
    },
  }
  vm.runInNewContext(source, sandbox, { filename })
  const api = sandbox.window.NekoIcons
  if (!api || typeof api.path !== 'function' || typeof api.has !== 'function') {
    throw new Error(`[neko-icons] ${filename} did not define window.NekoIcons.path / has`)
  }
  if (typeof api.cut !== 'function' || typeof api.hasCut !== 'function') {
    throw new Error(`[neko-icons] ${filename} did not define window.NekoIcons.cut / hasCut`)
  }
  const names = []
  const seen = new Set()
  for (const match of source.matchAll(/^\s*'?([a-z0-9]+(?:-[a-z0-9]+)*)'?\s*:\s*'</gm)) {
    const name = match[1]
    if (seen.has(name) || !api.has(name)) continue
    seen.add(name)
    names.push(name)
  }
  if (!names.length) throw new Error(`[neko-icons] found no icons in ${filename}`)
  const byExport = new Map()
  const claim = (exportName, name) => {
    if (byExport.has(exportName) || EXTRA_EXPORTS.has(exportName)) {
      throw new Error(`[neko-icons] "${name}" and "${byExport.get(exportName) ?? exportName}" both become ${exportName}`)
    }
    byExport.set(exportName, name)
  }
  const records = names.map((name) => {
    const exportName = nekoIconExportName(name)
    const entryExportName = `${exportName}Entry`
    claim(exportName, name)
    claim(entryExportName, name)
    const line = api.path(name)
    const cut = api.hasCut(name) ? api.cut(name, NEKO_ICON_MASK) : ''
    if (cut && !cut.includes(NEKO_ICON_MASK)) {
      throw new Error(`[neko-icons] cut("${name}", id) does not use the mask id it was given`)
    }
    return { name, exportName, entryExportName, line, cut }
  })
  const { shared, packed } = packNekoIconCuts(records)
  const icons = records.map((icon) => ({ ...icon, packedCut: packed.get(icon.name) }))
  for (const icon of icons) {
    if (joinNekoIconCut(icon.packedCut, shared) !== icon.cut) {
      throw new Error(`[neko-icons] packing the cut layer of "${icon.name}" is not lossless`)
    }
  }
  return { icons, byExport, cutShared: shared }
}

const ENTRY_SUFFIX = '/entry'
const lineLiteral = (icon) => `{ name: ${JSON.stringify(icon.name)}, line: ${JSON.stringify(icon.line)} }`
const cutLiteral = (icon) => JSON.stringify(icon.packedCut)
const withOwner = (id, owner) => (owner ? `${id}?in=${owner}` : id)
const iconModuleId = (icon, owner) => JSON.stringify(withOwner(`${VIRTUAL_NEKO_ICONS_ID}/${icon.name}`, owner))
const entryModuleId = (icon, owner) =>
  JSON.stringify(withOwner(`${VIRTUAL_NEKO_ICONS_ID}/${icon.name}${ENTRY_SUFFIX}`, owner))

/**
 * The module's code. `split` (the build): the icons are not in this module. Every file that imports icons gets
 * modules of its own for them (`virtual:neko-icons/<name>?in=<file>` with the line, `…/<name>/entry?in=<file>` with
 * the cut layer too; rewriteNekoIconImports does that), so an icon always lands in the chunk of the page that draws it:
 * the first screen carries only its own handful, and the cut layer only goes where an entry icon is drawn. One module
 * holding them all would be one chunk, every used icon on the first screen; one module per icon would be some thirty
 * tiny chunks shared by pages, each also a name in the entry's preload table. An icon two pages draw is in both their
 * chunks (a line icon is around a hundred bytes). This module keeps the re-exports only for code that reaches it some
 * other way. Without `split` (dev server, vitest) everything is in this one module: no request per icon.
 *
 * `nekoIconCut(icon, maskId)` joins the cut layer back: the registry's own output, the mask id replaced.
 */
export function renderNekoIconsModule(icons, { split = false, cutShared = null } = {}) {
  const lines = [
    '// Generated at build time from the icon registry (static/avatar/avatar-ui-icons.js): edit it there.',
    `export const NEKO_ICON_MASK = ${JSON.stringify(NEKO_ICON_MASK)}`,
    `export const NEKO_ICON_CUT = ${JSON.stringify(cutShared ?? ['', '', '', '', ''])}`,
    'export function nekoIconCut(icon, maskId) {',
    '  const c = icon.cut',
    "  if (!c) return ''",
    '  const s = NEKO_ICON_CUT',
    '  const out = typeof c === "string" ? c : s[0] + c[0] + s[1] + c[1] + s[2] + c[1] + s[3] + c[2] + s[4]',
    '  return out.split(NEKO_ICON_MASK).join(maskId)',
    '}',
  ]
  for (const icon of icons) {
    if (split) {
      lines.push(`export { default as ${icon.exportName} } from ${iconModuleId(icon)}`)
      lines.push(
        icon.cut
          ? `export { default as ${icon.entryExportName} } from ${entryModuleId(icon)}`
          : `export { default as ${icon.entryExportName} } from ${iconModuleId(icon)}`,
      )
    } else {
      lines.push(`export const ${icon.exportName} = ${lineLiteral(icon)}`)
      lines.push(
        icon.cut
          ? `export const ${icon.entryExportName} = { name: ${icon.exportName}.name, line: ${icon.exportName}.line, cut: ${cutLiteral(icon)} }`
          : `export const ${icon.entryExportName} = ${icon.exportName}`,
      )
    }
  }
  return `${lines.join('\n')}\n`
}

/**
 * 一个图标的模块（只在 split 时用）：`entry` 为真是带剪纸层的那个，细线版从同一个文件的小图标模块拿，两边共用。
 * `owner` 是导入它的那个文件的标记（见 rewriteNekoIconImports）。
 */
export function renderNekoIconModule(icon, { entry = false, owner = '' } = {}) {
  if (!entry) return `export default ${lineLiteral(icon)}\n`
  return [
    `import icon from ${iconModuleId(icon, owner)}`,
    `export default { name: icon.name, line: icon.line, cut: ${cutLiteral(icon)} }`,
    '',
  ].join('\n')
}

/**
 * 构建时把一个文件里 从虚拟模块导入图标的那一句（import { iconX, iconYEntry, nekoIconCut } from 虚拟模块）改写成这个文件自己的图标模块：
 *   import iconX from 'virtual:neko-icons/x?in=<owner>'
 *   import iconYEntry from 'virtual:neko-icons/y/entry?in=<owner>'
 *   import { nekoIconCut } from 虚拟模块本身                    （不是图标的照旧）
 * 整句 `import type { … }` 不动。没改返回 null。名字查不到的由调用方先报错。
 */
export function rewriteNekoIconImports(code, records, owner) {
  const byExportName = new Map()
  for (const icon of records) {
    byExportName.set(icon.exportName, { icon, entry: false })
    byExportName.set(icon.entryExportName, { icon, entry: Boolean(icon.cut) })
  }
  let changed = false
  const out = code.replace(IMPORT_RE, (statement, specs) => {
    if (/^import\s+type\b/.test(statement)) return statement
    const rest = []
    const own = []
    for (const raw of specs.split(',')) {
      const spec = raw.trim()
      if (!spec) continue
      const plain = spec.replace(/^type\s+/, '')
      const [imported, local = imported] = plain.split(/\s+as\s+/).map((part) => part.trim())
      const hit = spec === plain ? byExportName.get(imported) : undefined
      if (!hit) {
        rest.push(spec)
        continue
      }
      own.push(`import ${local} from ${hit.entry ? entryModuleId(hit.icon, owner) : iconModuleId(hit.icon, owner)}`)
    }
    if (!own.length) return statement
    changed = true
    if (rest.length) own.unshift(`import { ${rest.join(', ')} } from '${VIRTUAL_NEKO_ICONS_ID}'`)
    return own.join('; ')
  })
  return changed ? out : null
}

export function renderNekoIconsDts(icons) {
  const lines = [
    '// 生成的文件：src/assets/icons/nekoIcons.mjs 按图标登记表（static/avatar/avatar-ui-icons.js）写的，别手改。',
    '// vite 开发服务和构建开始时会自己重写；nekoIcons.test.ts 核对它和登记表一致。',
    "declare module 'virtual:neko-icons' {",
    '  /** 剪纸层拆开存的样子：整段，或者 [镂空, 主体, 点睛]（拼法见 nekoIconCut） */',
    '  export type NekoIconCut = string | readonly [string, string, string]',
    '  export interface NekoIconDef {',
    '    /** 登记表里的名字 */',
    '    readonly name: string',
    '    /** 细线版（<svg> 里面那一段） */',
    '    readonly line: string',
    '    /** 剪纸层（只有 icon…Entry 带，而且这个名字有剪纸层时才有） */',
    '    readonly cut?: NekoIconCut',
    '  }',
    '  export const NEKO_ICON_MASK: string',
    '  export const NEKO_ICON_CUT: readonly string[]',
    '  /** 剪纸层那一段（和登记表 NekoIcons.cut(name, maskId) 一字不差）；没有剪纸层给空串 */',
    '  export function nekoIconCut(icon: NekoIconDef, maskId: string): string',
  ]
  for (const icon of icons) {
    lines.push(`  /** ${icon.name}：小图标（细线） */`)
    lines.push(`  export const ${icon.exportName}: NekoIconDef`)
    lines.push(`  /** ${icon.name}：入口图标${icon.cut ? '（有剪纸层）' : '（还没有剪纸层，照旧画细线）'} */`)
    lines.push(`  export const ${icon.entryExportName}: NekoIconDef`)
  }
  lines.push('}', '')
  return lines.join('\n')
}

const IMPORT_RE = /import\s+(?:type\s+)?\{([^}]*)\}\s*from\s*['"]virtual:neko-icons['"]/g

/** 找出 code 里从 virtual:neko-icons 导入、但登记表里没有的名字 */
export function findUnknownNekoIconImports(code, byExport) {
  const unknown = []
  for (const match of code.matchAll(IMPORT_RE)) {
    for (const raw of match[1].split(',')) {
      const spec = raw.replace(/^\s*type\s+/, '').trim()
      if (!spec) continue
      const imported = spec.split(/\s+as\s+/)[0].trim()
      if (EXTRA_EXPORTS.has(imported) || byExport.has(imported)) continue
      unknown.push(imported)
    }
  }
  return unknown
}

function writeIfChanged(file, content) {
  const current = existsSync(file) ? readFileSync(file, 'utf8') : null
  if (current === content) return false
  writeFileSync(file, content)
  return true
}

/**
 * @param {{ registryPath?: string, writeDts?: boolean }} [options]
 */
export function nekoIconsPlugin(options = {}) {
  const registryPath = options.registryPath ?? resolveNekoIconsRegistryPath()
  const writeDts = options.writeDts ?? process.env.VITEST !== 'true'
  let cache = null
  let split = false

  const load = () => {
    if (!cache) {
      const source = readFileSync(registryPath, 'utf8')
      cache = readNekoIconsRegistry(source, registryPath)
    }
    return cache
  }
  const refreshDts = () => {
    if (writeDts) writeIfChanged(NEKO_ICONS_DTS_PATH, renderNekoIconsDts(load().icons))
  }
  const sameFile = (a, b) => resolve(a).replace(/\\/g, '/').toLowerCase() === resolve(b).replace(/\\/g, '/').toLowerCase()

  return {
    name: 'neko-icons',
    enforce: 'pre',
    configResolved(config) {
      split = config.command === 'build'
    },
    buildStart() {
      this.addWatchFile(registryPath)
      refreshDts()
    },
    resolveId(id) {
      if (id === VIRTUAL_NEKO_ICONS_ID || id.startsWith(`${VIRTUAL_NEKO_ICONS_ID}/`)) return `\0${id}`
      return null
    },
    load(id) {
      if (id === RESOLVED_VIRTUAL_NEKO_ICONS_ID) {
        this.addWatchFile(registryPath)
        const { icons, cutShared } = load()
        return { code: renderNekoIconsModule(icons, { split, cutShared }), moduleSideEffects: false }
      }
      if (!id.startsWith(`${RESOLVED_VIRTUAL_NEKO_ICONS_ID}/`)) return null
      const [path, query = ''] = id.slice(RESOLVED_VIRTUAL_NEKO_ICONS_ID.length + 1).split('?')
      const owner = new URLSearchParams(query).get('in') ?? ''
      let name = path
      const entry = name.endsWith(ENTRY_SUFFIX)
      if (entry) name = name.slice(0, -ENTRY_SUFFIX.length)
      const icon = load().icons.find((record) => record.name === name)
      if (!icon) this.error(`[neko-icons] the icon registry (${registryPath}) has no icon "${name}"`)
      return {
        code: renderNekoIconModule(icon, { entry: entry && Boolean(icon.cut), owner }),
        moduleSideEffects: false,
      }
    },
    transform(code, id) {
      if (id.startsWith('\0') || id.includes('node_modules') || !code.includes(VIRTUAL_NEKO_ICONS_ID)) return null
      const unknown = findUnknownNekoIconImports(code, load().byExport)
      if (unknown.length) {
        this.error(
          `[neko-icons] ${id} imports ${unknown.join(', ')} from ${VIRTUAL_NEKO_ICONS_ID}, ` +
            `but the icon registry (${registryPath}) has no such icon`,
        )
      }
      if (!split) return null
      // 构建：这个文件用的图标改成它自己的模块（见 renderNekoIconsModule 的说明）。标记按文件路径算，构建之间不变
      const file = id.split('?')[0]
      const owner = createHash('sha1').update(relative(HERE, file).replace(/\\/g, '/')).digest('hex').slice(0, 8)
      const rewritten = rewriteNekoIconImports(code, load().icons, owner)
      return rewritten === null ? null : { code: rewritten, map: null }
    },
    handleHotUpdate(ctx) {
      if (!sameFile(ctx.file, registryPath)) return
      cache = null
      refreshDts()
      const mod = ctx.server.moduleGraph.getModuleById(RESOLVED_VIRTUAL_NEKO_ICONS_ID)
      if (!mod) return
      ctx.server.moduleGraph.invalidateModule(mod)
      return [mod]
    },
  }
}
