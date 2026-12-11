// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick, ref } from 'vue'
import PageSwap from './PageSwap.vue'

/**
 * Whole pages giving way to one another (the sidebar's entries). With reduced motion the swap is at
 * once, and the next page starts at the top of the main area like an animated swap does.
 */

afterEach(() => { document.body.innerHTML = ''; vi.unstubAllGlobals() })

describe('a whole page swapped with reduced motion', () => {
  it('swaps at once and starts the next page at the top', async () => {
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query.includes('reduce'), addEventListener() {}, removeEventListener() {} }))
    const main = document.createElement('main')
    main.className = 'app-main'
    document.body.append(main)
    let scrollTop = 0
    Object.defineProperty(main, 'scrollTop', { get: () => scrollTop, set: (value: number) => { scrollTop = value }, configurable: true })
    const key = ref('familiars')
    const app = createApp({ render: () => h(PageSwap, null, { default: () => h('div', { key: key.value, class: 'console-page', 'data-page': key.value }) }) })
    app.mount(main)
    scrollTop = 800
    key.value = 'plugins'
    await nextTick()
    await nextTick()
    expect([...main.querySelectorAll('.console-page')].map((el) => el.getAttribute('data-page'))).toEqual(['plugins'])
    expect(scrollTop).toBe(0)
    app.unmount()
  })
})
