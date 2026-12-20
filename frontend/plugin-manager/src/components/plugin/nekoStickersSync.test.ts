// @vitest-environment node
// 守卫：static/neko-stickers.js（原生页面用的贴纸脚本）是从 frontend/shared/plugin-motifs 生成的，
// 两边的数据必须逐款一致，定款规则也必须一致。红了就在仓库根目录重新跑
//   node docs/design/ui-overhaul/tools/sticker-build.cjs

import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { runInNewContext } from 'node:vm'
import { describe, expect, it } from 'vitest'
import {
  BUILTIN_PLUGIN_MOTIFS,
  PLUGIN_CARD_MOTIFS,
  PLUGIN_CARD_PAPERCUT_MOTIFS,
  STAR_MAP_MOTIFS,
  resolvePluginCardMotif,
} from '../../../../shared/plugin-motifs'

const SCRIPT = fileURLToPath(new URL('../../../../../static/neko-stickers.js', import.meta.url))
const HINT = 'static/neko-stickers.js 和 frontend/shared/plugin-motifs 不一致：重新跑 node docs/design/ui-overhaul/tools/sticker-build.cjs'

type StickersApi = {
  ids: string[]
  has: (id: string) => boolean
  resolve: (key: string) => string
  data: { line: unknown[]; starMap: unknown[]; cut: Record<string, unknown>; builtin: Record<string, string> }
}

function loadStickers(): StickersApi {
  const win: { NekoStickers?: StickersApi } = {}
  runInNewContext(readFileSync(SCRIPT, 'utf8'), { window: win }, { filename: SCRIPT })
  if (!win.NekoStickers) throw new Error('static/neko-stickers.js 没有挂上 window.NekoStickers')
  return win.NekoStickers
}

// 沙箱里的对象换到本 realm，再做严格深比较（数组里空着的 undefined 也要对上）
const plain = <T>(v: T): T => structuredClone(v)

describe('static/neko-stickers.js 和共享贴纸数据同步', () => {
  const api = loadStickers()
  const data = plain(api.data)

  it('细线版逐款一致（顺序也一致：哈希取模靠它）', () => {
    expect(data.line.length, HINT).toBe(PLUGIN_CARD_MOTIFS.length)
    PLUGIN_CARD_MOTIFS.forEach((spec, i) => {
      expect(data.line[i], `${HINT}（细线版第 ${i} 款 ${spec.id}）`).toStrictEqual(plain(spec))
    })
    expect(data.starMap, `${HINT}（星图专用的几款）`).toStrictEqual(plain(STAR_MAP_MOTIFS))
    expect(plain(api.ids), HINT).toStrictEqual([...PLUGIN_CARD_MOTIFS, ...STAR_MAP_MOTIFS].map((s) => s.id))
  })

  it('剪纸版逐款一致', () => {
    expect(Object.keys(data.cut).sort(), HINT).toStrictEqual(Object.keys(PLUGIN_CARD_PAPERCUT_MOTIFS).sort())
    for (const [id, spec] of Object.entries(PLUGIN_CARD_PAPERCUT_MOTIFS)) {
      expect(data.cut[id], `${HINT}（剪纸版 ${id}）`).toStrictEqual(plain(spec))
    }
  })

  it('内置插件映射一致', () => {
    expect(data.builtin, HINT).toStrictEqual(plain(BUILTIN_PLUGIN_MOTIFS))
  })

  it('resolve 和 resolvePluginCardMotif 定到同一款', () => {
    for (const id of ['daimao', 'paw', 'tail-star', 'star-loupe']) {
      expect(api.has(id)).toBe(true)
      expect(api.resolve(id)).toBe(id)
    }
    for (const key of Object.keys(BUILTIN_PLUGIN_MOTIFS)) {
      expect(api.resolve(key), key).toBe(resolvePluginCardMotif(key).id)
    }
    for (const key of ['neko_live', 'catgirl_games', 'rvc_voice', 'settings', 'memory-browser', '声音克隆', '', 'x']) {
      expect(api.resolve(key), `「${key}」`).toBe(resolvePluginCardMotif(key).id)
    }
    for (let i = 0; i < 400; i += 1) {
      const key = `community_plugin_${i}`
      expect(api.resolve(key), key).toBe(resolvePluginCardMotif(key).id)
    }
    for (const { id } of STAR_MAP_MOTIFS) {
      expect(api.has(id)).toBe(true)
      expect(api.resolve(id)).toBe(id)
    }
    expect(api.has('not-a-sticker')).toBe(false)
  })
})
