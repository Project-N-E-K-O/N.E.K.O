// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick, ref } from 'vue'
import MotionTransition from './MotionTransition.vue'
import * as runtime from './runtime'

/** The side swap of a tab's page, as MotionTransition plays it (frames from policy.ts). */

afterEach(() => { vi.restoreAllMocks(); document.body.innerHTML = '' })

function mount() {
  const key = ref('a')
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp({
    render: () => h(MotionTransition, { side: 1 }, { default: () => h('div', { key: key.value, class: `page-${key.value}` }, key.value) }),
  })
  app.mount(root)
  return { key, root, unmount: () => app.unmount() }
}

describe('a tab’s page leaving in a side swap', () => {
  it('fades from full when it had finished coming in', async () => {
    const play = vi.spyOn(runtime, 'playFrames').mockImplementation((_el, _frames, _timing, done) => done?.())
    const ui = mount()
    await nextTick()
    const old = ui.root.querySelector('.page-a') as HTMLElement
    old.getAnimations = () => []
    ui.key.value = 'b'
    await nextTick()
    const leave = play.mock.calls.find(([el]) => el === old)!
    expect(leave[1]).toEqual([{ opacity: 1 }, { opacity: 0 }])
    ui.unmount()
  })

  it('fades from where it is when it was still coming in, its shift kept', async () => {
    const play = vi.spyOn(runtime, 'playFrames').mockImplementation(() => {})
    const ui = mount()
    await nextTick()
    const old = ui.root.querySelector('.page-a') as HTMLElement
    old.getAnimations = () => [{} as Animation]
    old.style.opacity = '0.5'
    old.style.transform = 'translate3d(6px, 0, 0)'
    ui.key.value = 'b'
    await nextTick()
    const leave = play.mock.calls.find(([el]) => el === old)!
    expect(leave[1]).toEqual([
      { opacity: '0.5', transform: 'translate3d(6px, 0, 0)' },
      { opacity: 0, transform: 'translate3d(6px, 0, 0)' },
    ])
    ui.unmount()
  })
})
