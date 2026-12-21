// @vitest-environment happy-dom

import { afterEach, describe, expect, it } from 'vitest'
import { createApp, h } from 'vue'
import PluginCardMotif from './PluginCardMotif.vue'
import {
  BUILTIN_PLUGIN_MOTIFS,
  PLUGIN_CARD_MOTIFS,
  STAR_MAP_MOTIFS,
  hashPluginId,
  resolvePluginCardMotif,
  type MotifId,
} from './pluginCardMotifs'
import { PLUGIN_CARD_PAPERCUT_MOTIFS } from './pluginCardPaperCutMotifs'

const cleanups: Array<() => void> = []

afterEach(() => {
  while (cleanups.length > 0) {
    cleanups.pop()?.()
  }
})

function mountMotif(props: { pluginId: string; motifId?: MotifId }): HTMLDivElement {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp({ render: () => h(PluginCardMotif, props) })
  app.mount(container)
  cleanups.push(() => {
    app.unmount()
    container.remove()
  })
  return container
}

const ALL_MOTIFS = [...PLUGIN_CARD_MOTIFS, ...STAR_MAP_MOTIFS]

describe('PluginCardMotif', () => {
  it('ships unique fine-line night motifs with contour and accent/sparkle hierarchy', () => {
    expect(new Set(ALL_MOTIFS.map((m) => m.id)).size).toBe(ALL_MOTIFS.length)

    for (const spec of ALL_MOTIFS) {
      const classes = [
        ...spec.paths.map((p) => p[1]),
        ...(spec.rects?.map((r) => r[5]) ?? []),
        ...(spec.ellipses?.map((e) => e[4]) ?? []),
        ...(spec.circles?.map((c) => c[3]) ?? []),
        ...(spec.outerPaths?.map((p) => p[1]) ?? []),
        ...(spec.outerCircles?.map((c) => c[3]) ?? []),
      ]
      const hasContour = classes.some((cls) => cls === 'm-l' || cls === 'm-f')
      const hasAccent = classes.some((cls) =>
        cls === 'm-a' || cls === 'm-bs' || cls === 'm-b' || cls === 'm-s' || cls === 'm-sb',
      )
      expect(hasContour, `${spec.id} should include main/fine contour strokes`).toBe(true)
      expect(hasAccent, `${spec.id} should include accent/blush/star highlights`).toBe(true)
    }
  })

  it('pairs every MotifId 1-to-1 with a valid daytime duotone paper-cut spec', () => {
    const fineLineIds = ALL_MOTIFS.map((m) => m.id).sort()
    const paperCutIds = Object.keys(PLUGIN_CARD_PAPERCUT_MOTIFS).sort()
    expect(paperCutIds).toEqual(fineLineIds)

    for (const id of fineLineIds) {
      const spec = PLUGIN_CARD_PAPERCUT_MOTIFS[id]
      expect(spec.id).toBe(id)

      const classes = [
        ...spec.paths.map((p) => p[1]),
        ...(spec.rings?.map((r) => r[3]) ?? []),
        ...(spec.rects?.map((r) => r[5]) ?? []),
        ...(spec.ellipses?.map((e) => e[5]) ?? []),
        ...(spec.dots?.map((d) => d[3]) ?? []),
        ...(spec.outerPaths?.map((p) => p[1]) ?? []),
        ...(spec.outerDots?.map((d) => d[3]) ?? []),
      ]
      const hasPrimary = classes.some((cls) => cls.includes('pc-p'))
      const hasSecondaryOrBlush = classes.some((cls) => cls.includes('pc-s') || cls.includes('pc-b'))
      expect(hasPrimary, `${id} paper-cut should include primary color channel`).toBe(true)
      expect(hasSecondaryOrBlush, `${id} paper-cut should include secondary/blush color channel`).toBe(true)

      const hasMaskData = Boolean(
        spec.maskFill?.length || spec.maskStrokes?.length || spec.maskCircles?.length,
      )
      const usesMask =
        spec.paths.some((p) => p[2] === 1) || Boolean(spec.rects?.some((r) => r[7] === 1))
      if (usesMask) {
        expect(hasMaskData, `${id} references mask without mask data`).toBe(true)
      }

      for (const p of spec.paths) {
        if (p[1].includes('pc-pt') || p[1].includes('pc-st') || p[1].includes('pc-bt')) {
          expect(p[3], `${id} stroke path must specify positive strokeWidth`).toBeGreaterThan(0)
        }
      }
    }
  })

  it('matches all 4 official built-in plugins to their semantic motifs', () => {
    expect(Object.keys(BUILTIN_PLUGIN_MOTIFS).sort()).toEqual([
      'lifekit',
      'mcp_adapter',
      'memo_reminder',
      'web_search',
    ])
    expect(resolvePluginCardMotif('lifekit').id).toBe('sunny-umbrella')
    expect(resolvePluginCardMotif('memo_reminder').id).toBe('cat-alarm')
    expect(resolvePluginCardMotif('web_search').id).toBe('star-loupe')
    expect(resolvePluginCardMotif('mcp_adapter').id).toBe('orbit-bridge')
  })

  it('maps third-party plugin IDs deterministically and supports explicit motifId override', () => {
    expect(hashPluginId('alpha_plugin')).toBe(hashPluginId('alpha_plugin'))
    expect(resolvePluginCardMotif('neko_live').id).toBe('daimao')
    expect(resolvePluginCardMotif('catgirl_games').id).toBe('paw')
    expect(resolvePluginCardMotif('rvc_voice').id).toBe('hairpin')
    expect(resolvePluginCardMotif('weather_brief').id).toBe('cloud-moon')
    expect(resolvePluginCardMotif('wechat_helper').id).toBe('envelope-heart')
    expect(resolvePluginCardMotif('lifekit', 'sakura-blossom').id).toBe('sakura-blossom')
    expect(resolvePluginCardMotif('lifekit', 'non-existent-id').id).toBe('sunny-umbrella')
  })

  it('keeps the hash pool exactly as it is, so no plugin changes its picture', () => {
    // A third-party plugin gets slot `hash % pool length`. One more entry, one
    // fewer or another order moves almost every plugin to a different picture.
    // New motifs belong in STAR_MAP_MOTIFS; do not edit this list to match.
    expect(PLUGIN_CARD_MOTIFS.map((m) => m.id)).toEqual([
      'daimao', 'cat-bell', 'fish-cookie', 'yarn-ball', 'sleepy-cat', 'cat-teacup',
      'cat-alarm', 'orbit-bridge', 'ears-hoops', 'heart-wings', 'crystal-wand', 'cloud-moon',
      'crescent-lantern', 'sakura-blossom', 'ribbon', 'envelope-heart', 'paper-plane', 'four-leaf-clover',
      'strawberry-cake', 'sunny-umbrella', 'music-note', 'retro-gamepad', 'cat-headphones', 'pocket-camera',
      'star-loupe', 'magic-potion', 'paw', 'open-grimoire', 'hairpin', 'tail-star',
    ])
  })

  it('hands out the star map motifs by name only', () => {
    expect(STAR_MAP_MOTIFS.length).toBeGreaterThan(0)
    for (const spec of STAR_MAP_MOTIFS) {
      expect(resolvePluginCardMotif('lifekit', spec.id)).toBe(spec)
    }
  })

  it('covers every hash slot, and nothing else, across generated third-party plugin IDs', () => {
    const hitSlots = new Set<number>()
    const hitMotifIds = new Set<MotifId>()
    for (let i = 0; i < 400; i += 1) {
      const id = `community_plugin_${i}`
      hitSlots.add(hashPluginId(id) % PLUGIN_CARD_MOTIFS.length)
      hitMotifIds.add(resolvePluginCardMotif(id).id)
    }
    expect(hitSlots.size).toBe(PLUGIN_CARD_MOTIFS.length)
    expect([...hitMotifIds].sort()).toEqual(PLUGIN_CARD_MOTIFS.map((m) => m.id).sort())
  })

  it('renders both daytime paper-cut and nighttime fine-line layers with unique mask IDs', () => {
    const first = mountMotif({ pluginId: 'web_search' })
    const second = mountMotif({ pluginId: 'memo_reminder' })

    expect(first.querySelector('.plugin-card-motif')?.getAttribute('data-motif-id')).toBe('star-loupe')
    expect(second.querySelector('.plugin-card-motif')?.getAttribute('data-motif-id')).toBe('cat-alarm')

    const daySvg1 = first.querySelector('.plugin-card-motif__layer--day')
    const nightSvg1 = first.querySelector('.plugin-card-motif__layer--night')
    expect(daySvg1?.getAttribute('viewBox')).toBe('0 0 140 120')
    expect(nightSvg1?.getAttribute('viewBox')).toBe('0 0 122 104')
    expect(daySvg1?.querySelectorAll('path, circle, ellipse, rect').length).toBeGreaterThan(3)
    expect(nightSvg1?.querySelectorAll('path, circle, ellipse, rect').length).toBeGreaterThan(3)

    const mask1 = first.querySelector('mask')?.getAttribute('id')
    const mask2 = second.querySelector('mask')?.getAttribute('id')
    expect(mask1).toBeTruthy()
    expect(mask2).toBeTruthy()
    expect(mask1).not.toBe(mask2)
    expect(first.querySelector(`[mask="url(#${mask1})"]`)).not.toBeNull()
    expect(second.querySelector(`[mask="url(#${mask2})"]`)).not.toBeNull()
  })
})
