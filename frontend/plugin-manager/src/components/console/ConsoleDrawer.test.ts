// @vitest-environment happy-dom
import { describe, expect, it } from 'vitest'
import { createApp, defineComponent, h, nextTick } from 'vue'
import ConsoleDrawer from './ConsoleDrawer.vue'

/** The console's drawer: its own head, and Element Plus's drawer named by the title for screen readers. */

describe('the console drawer', () => {
  it('gives its title to the drawer (the dialog’s name), with Element Plus’s own header off', async () => {
    const seen: Record<string, unknown>[] = []
    const root = document.createElement('div')
    const app = createApp({ render: () => h(ConsoleDrawer, { modelValue: true, title: 'Updates', closeLabel: 'Close' }, { default: () => 'body' }) })
    app.component('ElDrawer', defineComponent({
      inheritAttrs: false,
      setup: (_, { attrs, slots }) => () => { seen.push({ ...attrs }); return h('div', slots.default?.()) },
    }))
    app.mount(root)
    await nextTick()
    expect(seen.at(-1)).toMatchObject({ title: 'Updates', 'with-header': false })
    expect(root.querySelector('.console-drawer__title')?.textContent).toBe('Updates')
    app.unmount()
  })
})
