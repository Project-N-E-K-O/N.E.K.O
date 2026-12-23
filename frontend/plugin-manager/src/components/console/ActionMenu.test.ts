// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick } from 'vue'
import ActionMenu from './ActionMenu.vue'

/** How tall the list may be: the roomier side of the button. Element Plus's own layer is left out. */

describe('the height of the action menu', () => {
  let cleanup = () => {}
  afterEach(() => { cleanup(); vi.restoreAllMocks() })

  /** Opens the menu with its button at `top` in a window `height` tall; returns the limit given to the list. */
  async function limitAt(top: number, height: number) {
    const seen: Record<string, unknown>[] = []
    const opened: boolean[] = []
    let show: ((open: boolean) => void) | undefined
    const root = document.createElement('div')
    const app = createApp({ render: () => h(ActionMenu, { label: 'More', items: [{ id: 'a', label: 'A' }], onVisibleChange: (open: boolean) => opened.push(open) }) })
    app.component('ElDropdown', defineComponent({
      inheritAttrs: false,
      setup: (_, { attrs, slots }) => () => {
        seen.push({ ...attrs })
        show = attrs.onVisibleChange as typeof show
        return h('div', slots.default?.())
      },
    }))
    app.component('ElDropdownMenu', { render: () => null })
    app.component('ElDropdownItem', { render: () => null })
    app.mount(root)
    cleanup = () => app.unmount()
    vi.stubGlobal('innerHeight', height)
    vi.spyOn(root.querySelector('button')!, 'getBoundingClientRect').mockReturnValue({ top, bottom: top + 28 } as DOMRect)
    show!(true)
    await nextTick()
    expect(opened).toEqual([true])
    return (seen.at(-1)!['max-height'] ?? seen.at(-1)!.maxHeight) as number
  }

  it('is the room below the button when that is the larger side', async () => {
    expect(await limitAt(100, 576)).toBe(576 - 128 - 24)
  })

  it('is the room above the button when it sits low in the window', async () => {
    expect(await limitAt(330, 410)).toBe(330 - 24)
  })

  it('always leaves a few items, even in a tiny window', async () => {
    expect(await limitAt(60, 140)).toBe(120)
  })
})
