// @vitest-environment happy-dom

import { afterEach, describe, expect, it } from 'vitest'
import { createApp, h } from 'vue'
import PluginCardMotif from './PluginCardMotif.vue'
import { PLUGIN_CARD_MOTIFS, hashPluginId, resolvePluginCardMotif } from './pluginCardMotifs'

const cleanups: Array<() => void> = []

afterEach(() => {
  while (cleanups.length > 0) {
    cleanups.pop()?.()
  }
})

function mountMotif(props: { pluginId: string; motifId?: string }): HTMLDivElement {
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
  it('ships 30 unique duotone paper-cut motifs with primary and accent roles', () => {
    expect(PLUGIN_CARD_MOTIFS).toHaveLength(30)

    const ids = new Set(PLUGIN_CARD_MOTIFS.map((m) => m.id))
    expect(ids.size).toBe(30)

    for (const spec of PLUGIN_CARD_MOTIFS) {
      const classes = [
        ...(spec.rings?.map((r) => r[3]) ?? []),
        ...spec.paths.map((p) => p[1]),
        ...(spec.rects?.map((r) => r[5]) ?? []),
        ...(spec.ellipses?.map((e) => e[5]) ?? []),
        ...(spec.dots?.map((d) => d[3]) ?? []),
        ...(spec.outerPaths?.map((p) => p[1]) ?? []),
        ...(spec.outerDots?.map((d) => d[3]) ?? []),
      ]
      const hasPrimary = classes.some((cls) => cls.includes('m-p'))
      const hasSecondaryOrBlush = classes.some((cls) => cls.includes('m-s') || cls.includes('m-b'))
      expect(hasPrimary, `${spec.id} should include primary tone`).toBe(true)
      expect(hasSecondaryOrBlush, `${spec.id} should include secondary/blush tone`).toBe(true)
    }
  })

  it('preserves exact motif assignments for all 6 baseline showcase plugins and web_search', () => {
    const baselineExpectations: ReadonlyArray<readonly [string, string]> = [
      ['neko_live', 'daimao'],
      ['mcp_adapter', 'cat-ears-rings'],
      ['weather_brief', 'cloud-starlight'],
      ['wechat_helper', 'diamond-star'],
      ['catgirl_games', 'cat-paw'],
      ['rvc_voice', 'star-hairpin'],
      ['web_search', 'star-hairpin'],
    ]

    for (const [pluginId, expectedMotifId] of baselineExpectations) {
      expect(resolvePluginCardMotif(pluginId).id).toBe(expectedMotifId)
    }
  })

  it('maps plugin IDs deterministically across all 30 slots and supports explicit motifId override', () => {
    expect(hashPluginId('alpha_plugin')).toBe(hashPluginId('alpha_plugin'))
    expect(resolvePluginCardMotif('neko_live', 'sakura-blossom').id).toBe('sakura-blossom')
    expect(resolvePluginCardMotif('neko_live', 'non-existent-id').id).toBe('daimao')
  })

  it('renders valid unique mask IDs when mounting multiple motifs', () => {
    const first = mountMotif({ pluginId: 'neko_live' })
    const second = mountMotif({ pluginId: 'catgirl_games' })

    expect(first.querySelector('.plugin-card-motif')?.getAttribute('data-motif-id')).toBe('daimao')
    expect(second.querySelector('.plugin-card-motif')?.getAttribute('data-motif-id')).toBe('cat-paw')

    const mask1 = first.querySelector('mask')?.getAttribute('id')
    const mask2 = second.querySelector('mask')?.getAttribute('id')
    expect(mask1).toBeTruthy()
    expect(mask2).toBeTruthy()
    expect(mask1).not.toBe(mask2)
  })
})
