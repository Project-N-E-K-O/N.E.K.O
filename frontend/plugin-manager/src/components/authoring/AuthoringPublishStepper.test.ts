// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'

vi.mock('virtual:neko-icons', () => ({ iconClock: [], iconHelp: [], iconXCircle: [] }))
vi.mock('@/components/common/nekoElIcon', () => ({ nekoElIcon: () => ({ render: () => null }) }))
import Stepper from './AuthoringPublishStepper.vue'

let app: ReturnType<typeof createApp> | undefined
afterEach(() => {
  app?.unmount()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('AuthoringPublishStepper', () => {
  it('measures a name without the styles that scroll it, and gives them back', async () => {
    let resize: (entries: unknown[]) => void = () => {}
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: typeof resize) { resize = callback }
      observe() {}
      disconnect() {}
    })
    // An indented name takes fewer lines than it needs; an untouched one needs three here.
    const lines = (el: HTMLElement) => (el.style.textIndent ? 1 : 3)
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return lines(this) * 16 })
    vi.spyOn(window, 'getComputedStyle').mockReturnValue({ lineHeight: '16px' } as CSSStyleDeclaration)
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(100)
    vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockReturnValue(100)

    const root = document.createElement('div')
    document.body.append(root)
    app = createApp({
      render: () => h(Stepper, {
        steps: [{ id: 'check', state: 'todo' }] as never,
        currentStepId: null,
        selectedStepId: 'check' as never,
        titles: { check: 'title' } as never,
        stateLabels: { todo: 'state' } as never,
      }),
    }).use(createI18n({ legacy: false, locale: 'en', missingWarn: false, fallbackWarn: false, messages: { en: {} } }))
    app.component('ElIcon', { render: () => null })
    app.mount(root)
    await nextTick()

    const list = root.querySelector<HTMLElement>('.authoring-stepper__list')!
    const title = root.querySelector<HTMLElement>('.authoring-stepper__title')!
    title.style.setProperty('text-indent', '-80px', 'important')
    const before = title.style.cssText
    resize([{ contentRect: { width: 500 } }])
    expect(list.dataset.names).toBe('one-line')
    expect(title.style.cssText).toBe(before)
  })
})
