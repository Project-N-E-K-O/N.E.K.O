// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick, reactive } from 'vue'
import type { CatLook } from '../activity'
import FamiliarFigure from './FamiliarFigure.vue'
let cleanup: (() => void) | undefined
async function mount() {
  const state = reactive({
    avatar: 'worker',
    profession: 'worker',
    look: 'idle' as CatLook,
    leader: false,
    dragging: false,
    successCue: '',
    successEnabled: true,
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
describe('formal familiar artwork', () => {
  it('finishes a delayed success even after its parent cue expires', async () => {
    vi.useFakeTimers()
    const { host, state } = await mount()
    state.look = 'held'
    state.successCue = 'e1.m0'
    await nextTick()
    await vi.advanceTimersByTimeAsync(2000)
    state.look = 'idle'
    await nextTick()
    expect(host.querySelector('.pose-success')).toBeTruthy()
    await vi.advanceTimersByTimeAsync(200)
    state.successCue = ''
    await nextTick()
    expect(host.querySelector('.pose-success')).toBeTruthy()
    await vi.advanceTimersByTimeAsync(1749)
    expect(host.querySelector('.pose-success')).toBeTruthy()
    await vi.advanceTimersByTimeAsync(1)
    expect(host.querySelector('.pose-idle')).toBeTruthy()
    state.look = 'working'
    await nextTick()
    expect(host.querySelector('.pose-success')).toBeNull()
  })
  it.each(['replay', 'dragging', 'business state'] as const)('still interrupts active success on %s after cue expiry', async reason => {
    vi.useFakeTimers()
    const { host, state } = await mount()
    state.look = 'held'
    state.successCue = 'e1.m0'
    await nextTick()
    await vi.advanceTimersByTimeAsync(2000)
    state.look = 'idle'
    await nextTick()
    await vi.advanceTimersByTimeAsync(200)
    state.successCue = ''
    await nextTick()
    if (reason === 'replay') state.successEnabled = false
    if (reason === 'dragging') state.dragging = true
    if (reason === 'business state') state.look = 'waiting_user'
    await nextTick()
    expect(host.querySelector('.pose-success')).toBeNull()
    state.successEnabled = true
    state.dragging = false
    state.look = 'idle'
    await nextTick()
    expect(host.querySelector('.pose-success')).toBeNull()
    cleanup?.()
    cleanup = undefined
    expect(vi.getTimerCount()).toBe(0)
  })
  it('recovers from an unused failed paper but keeps fallback while the failed layer is required', async () => {
    const { host, state } = await mount()
    state.look = 'unlanded'
    await nextTick()
    host.querySelector('.paper img')!.dispatchEvent(new Event('error'))
    await nextTick()
    expect(host.querySelector('[data-fallback="formal"]')).toBeTruthy()
    state.look = 'idle'
    await nextTick()
    expect(host.querySelector('.pose-idle [data-part="hardhat"]')).toBeTruthy()
    state.look = 'unlanded'
    await nextTick()
    expect(host.querySelector('[data-fallback="formal"]')).toBeTruthy()
    state.look = 'idle'
    await nextTick()
    host.querySelector('[data-part="body"] img')!.dispatchEvent(new Event('error'))
    await nextTick()
    state.look = 'working'
    await nextTick()
    expect(host.querySelector('[data-fallback="formal"]')).toBeTruthy()
  })
  it('plays a pending success once when the board catches up', async () => {
    vi.useFakeTimers()
    const { host, state } = await mount()
    state.look = 'held'
    state.successCue = 'e1.m0'
    await nextTick()
    expect(host.querySelector('.pose-success')).toBeNull()
    await vi.advanceTimersByTimeAsync(500)
    state.look = 'idle'
    await nextTick()
    expect(host.querySelector('.pose-success')).toBeTruthy()
    await vi.advanceTimersByTimeAsync(1950)
    state.look = 'working'
    await nextTick()
    expect(host.querySelector('.pose-working')).toBeTruthy()
    expect(host.querySelector('.pose-success')).toBeNull()
  })
  it.each(['expiry', 'cue removal', 'dragging'] as const)('cancels a pending success on %s', async reason => {
    vi.useFakeTimers()
    const { host, state } = await mount()
    state.look = 'held'
    state.successCue = 'e1.m0'
    await nextTick()
    if (reason === 'expiry') await vi.advanceTimersByTimeAsync(2200)
    if (reason === 'cue removal') state.successCue = ''
    if (reason === 'dragging') state.dragging = true
    await nextTick()
    state.dragging = false
    state.look = 'idle'
    await nextTick()
    expect(host.querySelector('.pose-success')).toBeNull()
    cleanup?.()
    cleanup = undefined
    expect(vi.getTimerCount()).toBe(0)
  })
  it.each(['landing', 'resolving'] as const)(
    'keeps work motion when %s uses the independent formal fallback',
    async (look) => {
      const { host, state } = await mount()
      state.look = look
      await nextTick()
      host.querySelector('img')!.dispatchEvent(new Event('error'))
      await nextTick()
      expect(host.querySelector('[data-fallback="formal"].working')).toBeTruthy()
      expect(host.querySelector('svg')).toBeNull()
      expect(host.querySelector('img')!.src).toContain('formal/fallback.png')
      host.querySelector('img')!.dispatchEvent(new Event('error'))
      await nextTick()
      expect(host.querySelector('.silhouette')).toBeTruthy()
    }
  )
  it('retries a changed avatar and uses the formal general for unknown kinds', async () => {
    const { host, state } = await mount()
    host.querySelector('img')!.dispatchEvent(new Event('error'))
    await nextTick()
    state.avatar = 'messenger'
    await nextTick()
    expect(host.querySelector('[data-part="satchel"]')).toBeTruthy()
    state.avatar = 'custom-kind'
    state.profession = ''
    await nextTick()
    expect(host.querySelector('[data-avatar="general"]')).toBeTruthy()
  })
  it('keeps all delivery branches separate from pointer dragging', async () => {
    const { host, state } = await mount()
    for (const look of ['landing', 'resolving', 'held', 'unlanded'] as const) {
      state.look = look
      await nextTick()
      expect(host.querySelector(`[data-state="${look}"] .paper`)).toBeTruthy()
      expect(host.querySelector('.pose-dragging')).toBeNull()
    }
    expect(host.querySelector('[data-part="closed-left"]')).toBeTruthy()
  })
  it('restores the latest real state with its costume after drag and cleans timers', async () => {
    vi.useFakeTimers()
    const { host, state } = await mount()
    state.avatar = 'shadow'
    state.profession = 'planner'
    state.look = 'resolving'
    state.dragging = true
    await nextTick()
    expect(host.querySelector('.pose-dragging.is-held')).toBeTruthy()
    expect(host.querySelector('[data-part="planner-kit"]')).toBeTruthy()
    expect(host.querySelector('.paper')).toBeNull()
    state.look = 'asleep'
    state.dragging = false
    await nextTick()
    expect(host.querySelector('.is-released.pose-sleeping')).toBeTruthy()
    await vi.advanceTimersByTimeAsync(480)
    expect(host.querySelector('.is-released')).toBeNull()
    expect(host.querySelector('[data-part="planner-kit"]')).toBeTruthy()
    state.dragging = true
    await nextTick()
    state.dragging = false
    await nextTick()
    cleanup?.()
    cleanup = undefined
    expect(vi.getTimerCount()).toBe(0)
  })
  it('plays a success once per cue and interrupts it without losing the live state', async () => {
    vi.useFakeTimers()
    const { host, state } = await mount()
    state.successCue = 'e1.m0'
    await nextTick()
    expect(host.querySelector('[data-part="happy-left"]')).toBeTruthy()
    await vi.advanceTimersByTimeAsync(1950)
    expect(host.querySelector('.pose-idle')).toBeTruthy()
    state.successCue = 'e2.m0'
    await nextTick()
    state.dragging = true
    await nextTick()
    state.look = 'waiting_user'
    state.dragging = false
    await nextTick()
    await vi.advanceTimersByTimeAsync(2000)
    expect(host.querySelector('.pose-waiting')).toBeTruthy()
    expect(host.querySelector('.pose-success')).toBeNull()
  })
})
