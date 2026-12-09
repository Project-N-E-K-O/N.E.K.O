// @vitest-environment happy-dom

import { afterEach, describe, expect, it } from 'vitest'
import { createApp, h } from 'vue'
import PluginCardMotif from './PluginCardMotif.vue'
import {
  BUILTIN_PLUGIN_MOTIFS,
  PLUGIN_CARD_MOTIFS,
  hashPluginId,
  resolvePluginCardMotif,
  type MotifId,
} from './pluginCardMotifs'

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

describe('PluginCardMotif', () => {
  it('ships 30 unique fine-line motifs with contour and accent/sparkle hierarchy', () => {
    expect(PLUGIN_CARD_MOTIFS).toHaveLength(30)

    const ids = new Set(PLUGIN_CARD_MOTIFS.map((m) => m.id))
    expect(ids.size).toBe(30)

    for (const spec of PLUGIN_CARD_MOTIFS) {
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

  it('covers all 30 hash slots across generated third-party plugin IDs', () => {
    const hitSlots = new Set<number>()
    const hitMotifIds = new Set<MotifId>()
    for (let i = 0; i < 400; i += 1) {
      const id = `community_plugin_${i}`
      hitSlots.add(hashPluginId(id) % PLUGIN_CARD_MOTIFS.length)
      hitMotifIds.add(resolvePluginCardMotif(id).id)
    }
    expect(hitSlots.size).toBe(PLUGIN_CARD_MOTIFS.length)
    expect(hitMotifIds.size).toBe(PLUGIN_CARD_MOTIFS.length)
  })

  it('renders clean fine-line SVG markup with matching data-motif-id', () => {
    const first = mountMotif({ pluginId: 'web_search' })
    const second = mountMotif({ pluginId: 'memo_reminder' })

    expect(first.querySelector('.plugin-card-motif')?.getAttribute('data-motif-id')).toBe('star-loupe')
    expect(second.querySelector('.plugin-card-motif')?.getAttribute('data-motif-id')).toBe('cat-alarm')
    expect(first.querySelector('svg')?.getAttribute('viewBox')).toBe('0 0 122 104')
    expect(first.querySelectorAll('path, circle, ellipse, rect').length).toBeGreaterThan(3)
  })
})
