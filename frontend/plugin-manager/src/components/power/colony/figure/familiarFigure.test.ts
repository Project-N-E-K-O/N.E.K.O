// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick, reactive } from 'vue'
import type { CatLook } from '../activity'
import FamiliarFigure from './FamiliarFigure.vue'

let cleanup: (() => void) | undefined
async function mount() {
  const state = reactive({
    avatar: 'worker',
    look: 'idle' as CatLook,
    leader: false,
    dragging: false,
  })
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp({ render: () => h(FamiliarFigure, state) })
  app.mount(host)
  cleanup = () => {
    app.unmount()
    host.remove()
  }
  await nextTick()
  return { state, host }
}
afterEach(() => {
  cleanup?.()
  cleanup = undefined
  vi.useRealTimers()
})

describe('familiar artwork', () => {
  it.each(['landing', 'resolving'] as const)(
    'preserves the original work animation when %s falls back to SVG',
    async (look) => {
      const { host, state } = await mount()
      state.look = look
      await nextTick()
      expect(host.querySelector('.pose-delivering')).toBeTruthy()
      host.querySelector('img')!.dispatchEvent(new Event('error'))
      await nextTick()
      expect(host.querySelector('svg.cat-svg')).toBeTruthy()
      expect(host.querySelector('.figure--working')).toBeTruthy()
    }
  )
  it('falls back to the retained SVG when an image fails, and retries for a different avatar', async () => {
    const { host, state } = await mount()
    expect(host.querySelector('[data-layer="hardhat"]')).toBeTruthy()
    host.querySelector('img')!.dispatchEvent(new Event('error'))
    await nextTick()
    expect(host.querySelector('svg.cat-svg')).toBeTruthy()
    expect(host.querySelector('.figure')?.getAttribute('data-avatar')).toBe('worker')
    state.avatar = 'messenger'
    await nextTick()
    expect(host.querySelector('svg')).toBeNull()
    expect(host.querySelector('[data-layer="messenger-bag"]')).toBeTruthy()
    state.avatar = 'custom-kind'
    await nextTick()
    expect(host.querySelector('svg.cat-svg')).toBeTruthy()
    expect(host.querySelector('.figure')?.getAttribute('data-avatar')).toBe('general')
  })

  it('keeps confirmation-held and incomplete delivery distinct from pointer dragging', async () => {
    const { host, state } = await mount()
    state.look = 'held'
    await nextTick()
    expect(host.querySelector('.parcel')?.textContent).toBe('?')
    expect(host.querySelector('.pose-dragging')).toBeNull()
    state.look = 'unlanded'
    await nextTick()
    expect(host.querySelector('.parcel')?.textContent).toBe('!')
    expect(host.querySelector('.needs-user')).toBeTruthy()
    state.look = 'resolving'
    await nextTick()
    expect(host.querySelector('.parcel')?.textContent).toBe('↔')
    expect(host.querySelector('.conflict')).toBeTruthy()
  })

  it('returns to its latest real state after a drag release and clears the release timer on unmount', async () => {
    vi.useFakeTimers()
    const { host, state } = await mount()
    state.dragging = true
    await nextTick()
    expect(host.querySelector('.pose-dragging.is-held')).toBeTruthy()
    state.dragging = false
    state.look = 'asleep'
    await nextTick()
    expect(host.querySelector('.is-released')).toBeTruthy()
    await vi.advanceTimersByTimeAsync(650)
    expect(host.querySelector('.pose-sleeping')).toBeTruthy()
    expect(host.querySelector('.is-released')).toBeNull()
    state.dragging = true
    await nextTick()
    state.dragging = false
    await nextTick()
    cleanup?.()
    cleanup = undefined
    expect(vi.getTimerCount()).toBe(0)
  })
})
