// @vitest-environment happy-dom
// happy-dom：登记表的 NekoIcons.create() 要真的 DOM，拿它画出来的和 NekoIcon.vue 比。
import { readFileSync } from 'node:fs'
import { afterEach, beforeAll, describe, expect, it } from 'vitest'
import { createApp, h, type Component, type VNode } from 'vue'
import * as icons from 'virtual:neko-icons'
import {
  iconCatEntry,
  iconChevLeft,
  iconChevLeftEntry,
  iconFlask,
  iconFlaskEntry,
  iconPuzzle,
  iconPuzzleEntry,
  iconRefresh,
  iconX,
  NEKO_ICON_MASK,
  nekoIconCut,
  type NekoIconDef,
} from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import {
  findUnknownNekoIconImports,
  NEKO_ICONS_DTS_PATH,
  nekoIconExportName,
  nekoIconsPlugin,
  readNekoIconsRegistry,
  renderNekoIconsDts,
  resolveNekoIconsRegistryPath,
  rewriteNekoIconImports,
} from './nekoIcons.mjs'

type NekoIconsApi = {
  create: (name: string, options?: { entry?: boolean }) => SVGSVGElement
  path: (name: string) => string
  hasCut: (name: string) => boolean
  cut: (name: string, id?: string) => string
}

const REGISTRY_PATH = resolveNekoIconsRegistryPath()
const REGISTRY_SOURCE = readFileSync(REGISTRY_PATH, 'utf8')
let api: NekoIconsApi

beforeAll(() => {
  const win = window as unknown as { NekoIcons?: NekoIconsApi }
  delete win.NekoIcons
  new Function(REGISTRY_SOURCE)()
  api = (window as unknown as { NekoIcons: NekoIconsApi }).NekoIcons
})

const apps: Array<{ unmount: () => void }> = []
function render(node: () => VNode | VNode[]): HTMLElement {
  const host = document.createElement('div')
  document.body.appendChild(host)
  const app = createApp({ render: node })
  app.mount(host)
  apps.push(app)
  return host
}

afterEach(() => {
  for (const app of apps.splice(0)) app.unmount()
  document.body.innerHTML = ''
})

// 蒙版 id 各画各的：比结构时都换成同一个
const normalize = (html: string) => html.replace(/nk-i-m[\w-]*/g, 'MASK')

// data-nk-entry 是登记表 create() 给自己的 set() 记的「按入口画」，不影响画出来的样子；组件不走 set()，不比它
function attrs(el: Element) {
  return Object.fromEntries(
    [...el.attributes].filter((a) => a.name !== 'style' && a.name !== 'data-nk-entry').map((a) => [a.name, a.value]),
  )
}

describe('virtual:neko-icons', () => {
  it('exports every icon of the registry twice: the line alone, and with the cut layer for entries', () => {
    const { icons: records } = readNekoIconsRegistry(REGISTRY_SOURCE, REGISTRY_PATH)
    expect(records.length).toBeGreaterThan(20)
    const exported = icons as unknown as Record<string, NekoIconDef>
    for (const record of records) {
      const small = exported[record.exportName]
      const entry = exported[record.entryExportName]
      expect(small, record.name).toBeDefined()
      expect(entry, record.name).toBeDefined()
      expect(small.name).toBe(record.name)
      expect(entry.name).toBe(record.name)
      expect(small.line).toBe(api.path(record.name))
      expect(entry.line).toBe(api.path(record.name))
      // the small one never carries the cut layer: a page that only draws it small does not ship it
      expect(small.cut).toBeUndefined()
      expect(Boolean(entry.cut)).toBe(api.hasCut(record.name))
    }
    expect(iconChevLeft.name).toBe('chev-left')
    expect(iconChevLeftEntry).toBe(iconChevLeft)
    expect(nekoIconExportName('refresh-all')).toBe('iconRefreshAll')
  })

  it('joins every cut layer back exactly as the registry writes it', () => {
    // The cut layer is stored in pieces (the body the shadow repeats only once, the pieces every icon shares in
    // NEKO_ICON_CUT): joined back it must be the registry's own output, character for character.
    const exported = icons as unknown as Record<string, NekoIconDef>
    const { icons: records } = readNekoIconsRegistry(REGISTRY_SOURCE, REGISTRY_PATH)
    let withCut = 0
    let packed = 0
    for (const record of records) {
      const entry = exported[record.entryExportName]
      for (const id of ['nk-i-m-test1', NEKO_ICON_MASK]) {
        expect(nekoIconCut(entry, id), record.name).toBe(api.hasCut(record.name) ? api.cut(record.name, id) : '')
      }
      if (api.hasCut(record.name)) withCut += 1
      if (Array.isArray(entry.cut)) packed += 1
    }
    expect(withCut).toBeGreaterThan(20)
    // most of them really are stored in pieces (flat ones, with no shadow, are whole)
    expect(packed).toBeGreaterThan(withCut / 2)
    expect(nekoIconCut(iconX, 'nk-i-m-test1')).toBe('')
  })

  it('keeps the mask id a placeholder the component fills in', () => {
    const joined = nekoIconCut(iconPuzzleEntry, NEKO_ICON_MASK)
    expect(joined).toContain(`id="${NEKO_ICON_MASK}"`)
    expect(joined).toContain(`url(#${NEKO_ICON_MASK})`)
    expect(nekoIconCut(iconPuzzleEntry, 'nk-i-m-x')).not.toContain(NEKO_ICON_MASK)
    expect(iconPuzzle.cut).toBeUndefined()
  })

  it('refuses a name the registry does not have when a file imports it', () => {
    const plugin = nekoIconsPlugin({ registryPath: REGISTRY_PATH, writeDts: false })
    const transform = plugin.transform as (this: unknown, code: string, id: string) => unknown
    const ctx = {
      error(message: string) {
        throw new Error(message)
      },
    }
    // 模块名拼起来写：这个测试文件自己也会过一遍这道检查
    const from = `from '${'virtual:'}neko-icons'`
    const bad = `import { iconRefresh, iconNoSuchThing as Nope } ${from}`
    expect(() => transform.call(ctx, bad, '/src/Bad.vue')).toThrow(/iconNoSuchThing/)
    const good = `import { iconRefresh, NEKO_ICON_MASK, type NekoIconDef } ${from}`
    expect(transform.call(ctx, good, '/src/Good.vue')).toBeNull()
    const { byExport } = readNekoIconsRegistry(REGISTRY_SOURCE, REGISTRY_PATH)
    expect(findUnknownNekoIconImports(bad, byExport)).toEqual(['iconNoSuchThing'])
  })

  it('gives every file its own icon modules in the build, so an icon lands in the chunk of the page drawing it', () => {
    const { icons: records } = readNekoIconsRegistry(REGISTRY_SOURCE, REGISTRY_PATH)
    // 模块名拼起来写：这个测试文件自己也会过一遍这道检查
    const mod = `${'virtual:'}neko-icons`
    const code = [
      `import { iconRefresh, iconPuzzleEntry as Puzzle, iconChevLeftEntry, nekoIconCut, type NekoIconDef } from '${mod}'`,
      `import type { NekoIconCut } from '${mod}'`,
      'const keep = 1',
    ].join('\n')
    const out = rewriteNekoIconImports(code, records, 'abc12345')
    expect(out).toBe([
      `import { nekoIconCut, type NekoIconDef } from '${mod}'; ` +
        `import iconRefresh from "${mod}/refresh?in=abc12345"; ` +
        `import Puzzle from "${mod}/puzzle/entry?in=abc12345"; ` +
        // no cut layer yet: the entry export is the line one
        `import iconChevLeftEntry from "${mod}/chev-left?in=abc12345"`,
      `import type { NekoIconCut } from '${mod}'`,
      'const keep = 1',
    ].join('\n'))
    expect(rewriteNekoIconImports(`import { nekoIconCut } from '${mod}'`, records, 'abc12345')).toBeNull()
  })

  it('keeps the generated type declarations in step with the registry', () => {
    // 不一致时：起一次开发服务或构建（会自己重写），或者照 nekoIcons.mjs 的 renderNekoIconsDts 重新生成
    const { icons: records } = readNekoIconsRegistry(REGISTRY_SOURCE, REGISTRY_PATH)
    expect(readFileSync(NEKO_ICONS_DTS_PATH, 'utf8')).toBe(renderNekoIconsDts(records))
  })
})

describe('NekoIcon.vue', () => {
  const cases = [
    { icon: iconX, entry: false },
    { icon: iconRefresh, entry: false },
    { icon: iconFlask, entry: false },
    { icon: iconPuzzleEntry, entry: true },
    { icon: iconCatEntry, entry: true },
    { icon: iconFlaskEntry, entry: true },
    // 没有剪纸层的名字按入口画：照旧只出细线
    { icon: iconChevLeftEntry, entry: true },
  ]

  it.each(cases)('draws $icon.name (entry: $entry) the way NekoIcons.create() does', ({ icon, entry }) => {
    const mine = render(() => h(NekoIcon, { icon })).firstElementChild as SVGSVGElement
    const theirs = api.create(icon.name, { entry })
    expect(mine.tagName.toLowerCase()).toBe('svg')
    expect(attrs(mine)).toEqual(attrs(theirs))
    expect(normalize(mine.innerHTML)).toBe(normalize(theirs.innerHTML))
  })

  it('gives every instance on the page its own mask id', () => {
    render(() => [h(NekoIcon, { icon: iconPuzzleEntry }), h(NekoIcon, { icon: iconPuzzleEntry })])
    const masks = [...document.querySelectorAll('mask')].map((m) => m.id)
    expect(masks).toHaveLength(2)
    expect(new Set(masks).size).toBe(2)
    for (const svg of document.querySelectorAll('svg')) {
      const id = svg.querySelector('mask')!.id
      expect(svg.querySelector('[mask]')!.getAttribute('mask')).toBe(`url(#${id})`)
      expect(svg.innerHTML).not.toContain(NEKO_ICON_MASK)
    }
  })

  it('takes a size and extra classes', () => {
    const svg = render(() => h(NekoIcon, { icon: iconX, size: 16, class: 'my-icon' })).firstElementChild as SVGElement
    expect([...svg.classList]).toEqual(['nk-icon', 'my-icon'])
    expect(svg.style.width).toBe('16px')
    expect(svg.style.height).toBe('16px')
  })

  it('hands Element Plus one component per icon', () => {
    expect(nekoElIcon(iconRefresh)).toBe(nekoElIcon(iconRefresh))
    expect(nekoElIcon(iconRefresh)).not.toBe(nekoElIcon(iconX))
    const host = render(() => h(nekoElIcon(iconRefresh) as Component))
    expect(host.querySelector('svg.nk-icon[data-nk-icon="refresh"]')).not.toBeNull()
  })
})
