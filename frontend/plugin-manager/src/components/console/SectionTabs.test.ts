// @vitest-environment happy-dom
import { afterEach, describe, expect, it } from 'vitest'
import { createApp, h, nextTick, reactive } from 'vue'
import SectionTabs, { type SectionTab } from './SectionTabs.vue'

let cleanup = () => {}
afterEach(() => { cleanup(); cleanup = () => {} })

function mount(modelValue: string | null = 'panel', items: SectionTab[] = [{ id: 'panel', label: 'Panel' }, { id: 'detail', label: 'Details' }]) {
  const root = document.createElement('div')
  document.body.append(root)
  const state = reactive({ modelValue, items, panelEach: true })
  const chosen: string[] = []
  const app = createApp({
    render: () => h(SectionTabs, {
      ...state, label: 'What to look at', idPrefix: 'p', panelEach: state.panelEach,
      'onUpdate:modelValue': (id: string) => { chosen.push(id); state.modelValue = id },
    }),
  })
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  return { root, state, chosen, tab: (id: string) => root.querySelector<HTMLElement>(`[data-tab="${id}"]`)! }
}

describe('tabs over the parts of one thing', () => {
  it('says which is looked at, and what each one shows', () => {
    const { root, tab } = mount()
    expect(root.querySelector('[role="tablist"]')!.getAttribute('aria-label')).toBe('What to look at')
    expect([tab('panel').getAttribute('aria-selected'), tab('detail').getAttribute('aria-selected')]).toEqual(['true', 'false'])
    expect([tab('detail').id, tab('detail').getAttribute('aria-controls')]).toEqual(['p-tab-detail', 'p-panel-detail'])
  })

  it('has one panel for all of them where there is one', async () => {
    const { state, tab } = mount()
    state.panelEach = false
    await nextTick()
    expect([tab('panel'), tab('detail')].map((each) => each.getAttribute('aria-controls'))).toEqual(['p-panel', 'p-panel'])
  })

  it('goes to another by a click, and by the arrow keys around the ends; only one is reached by Tab', async () => {
    const { chosen, tab } = mount()
    tab('panel').click()
    expect(chosen).toEqual([])
    tab('detail').click()
    await nextTick()
    expect(chosen).toEqual(['detail'])
    expect([tab('panel').tabIndex, tab('detail').tabIndex]).toEqual([-1, 0])
    tab('detail').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }))
    await nextTick()
    expect(chosen).toEqual(['detail', 'panel'])
    expect(document.activeElement).toBe(tab('panel'))
    tab('panel').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }))
    expect(chosen).toEqual(['detail', 'panel', 'detail'])
  })

  it('has none underlined while it is not known which, and can still be reached by Tab', () => {
    const { root, chosen, tab } = mount(null)
    expect(root.querySelector('[aria-selected="true"]')).toBeNull()
    expect(root.querySelector('.section-tabs__ink')!.classList.contains('is-off')).toBe(true)
    expect([tab('panel').tabIndex, tab('detail').tabIndex]).toEqual([0, -1])
    // From there the arrow keys go to the next one, not to the one they were pressed on.
    tab('panel').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }))
    expect(chosen).toEqual(['detail'])
  })

  it('puts a dot on one, and says what it means', async () => {
    const { state, tab } = mount()
    expect(tab('detail').querySelector('.section-tabs__mark')).toBeNull()
    state.items = [{ id: 'panel', label: 'Panel' }, { id: 'detail', label: 'Details', mark: 'Not saved yet' }]
    await nextTick()
    expect(tab('detail').querySelector('.section-tabs__mark')!.getAttribute('aria-label')).toBe('Not saved yet')
  })
})
