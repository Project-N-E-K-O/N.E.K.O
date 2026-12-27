// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick, reactive } from 'vue'
import type { Component } from 'vue'
import type { KindState } from '../summon/kindRow'
import FamiliarBadge from './FamiliarBadge.vue'
import KindFigure from './KindFigure.vue'
// The figure imports these two when it is first drawn, which takes as long as the machine is busy. They are loaded with
// this file instead, so that no wait below runs out of time over it.
import '@/components/power/colony/figure/FamiliarFigure.vue'
import '@/components/power/colony/figure/familiarRig'

let cleanup: (() => void) | undefined
function mount(component: Component, props: Record<string, unknown>) {
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp({ render: () => h(component, props) })
  app.mount(host)
  cleanup = () => { app.unmount(); host.remove() }
  return host
}
afterEach(() => { cleanup?.(); cleanup = undefined; vi.unstubAllGlobals() })
/** The pictures of the layered familiar are read when this says so, or never. */
function pictures(decode: () => Promise<void>) {
  vi.stubGlobal('Image', class { src = ''; decode = decode })
}

describe('the familiars of the agency', () => {
  it('has the head of one asleep or at work move in the list, nobody else’s, and none anywhere else', () => {
    const head = (pose: string, moves: boolean) => {
      const { className } = mount(FamiliarBadge, { avatar: 'worker', preset: 'worker', runtime: 'builtin', pose, moves }).firstElementChild!
      cleanup?.()
      return className
    }
    // What moves is told by these two classes (the style sheet has a movement for no other).
    expect(head('sleeping', true)).toContain('is-sleeping')
    expect(head('working', true)).toContain('is-working')
    for (const pose of ['sleeping', 'working', 'idle']) expect(head(pose, false)).not.toMatch(/is-/)
  })

  it('has no two of a long list move in step', () => {
    const list = { render: () => Array.from({ length: 24 }, () => h(FamiliarBadge, { avatar: 'worker', preset: 'worker', runtime: 'builtin', pose: 'working', moves: true })) }
    const at = Array.from(mount(list, {}).querySelectorAll<HTMLElement>('.nk-fam'), (one) => Number(one.style.getPropertyValue('--at')))
    expect(at).toHaveLength(24)
    expect(at.every((one) => one >= 0 && one < 1)).toBe(true)
    // Nor nearly so: the nearest two are a fiftieth of a turn apart.
    const turn = [...at].sort((a, b) => a - b)
    expect(Math.min(...turn.slice(1).map((one, index) => one - turn[index]!))).toBeGreaterThan(0.02)
  })

  it('shows its picture until all the layers are read, then the layers, and the picture again for a pose that is not read yet', async () => {
    const reading: (() => void)[] = []
    pictures(() => new Promise((resolve) => { reading.push(resolve) }))
    const isReading = () => vi.waitFor(() => expect(reading).not.toHaveLength(0))
    const read = () => { for (const done of reading.splice(0)) done() }
    const props = reactive<{ kind: string; state: KindState }>({ kind: 'codex', state: 'away' })
    const host = mount(KindFigure, props)
    const now = () => [host.querySelector('.figure > img')?.getAttribute('src')?.match(/general-\w+/)?.[0] ?? null, host.querySelector('.figure__rig .sprite')?.getAttribute('data-state') ?? null]
    await isReading()
    expect(now()).toEqual(['general-sleeping', null])
    read()
    await vi.waitFor(() => expect(now()).toEqual([null, 'sleeping']))
    props.state = 'house'
    await nextTick()
    expect(now()).toEqual(['general-success', null])
    await isReading()
    read()
    await vi.waitFor(() => expect(now()).toEqual([null, 'success']))
  })

  it('keeps to its picture where a layer cannot be read', async () => {
    const tried = vi.fn(() => Promise.reject(new Error('gone')))
    pictures(tried)
    const host = mount(KindFigure, { kind: 'codex', state: 'ready' })
    await vi.waitFor(() => expect(tried).toHaveBeenCalled())
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(host.querySelector('.figure > img')).toBeTruthy()
    expect(host.querySelector('.figure__rig')).toBeNull()
  })
})
