// @vitest-environment happy-dom
import { describe, expect, it } from 'vitest'
import { createApp, defineComponent, h, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import { usePageWords } from './pageWords'

const A = { 'zh-CN': { a: { name: '甲' } }, 'en-US': { a: { name: 'A {n}' } } }
const B = { 'zh-CN': { b: { name: '乙' }, only: '只有中文' }, 'en-US': { b: { name: 'B' } } }

describe('words that come with a page', () => {
  it('has both packs when one component asks for two, whichever comes first', async () => {
    const i18n = createI18n({ legacy: false, locale: 'en-US', fallbackLocale: 'zh-CN', messages: { 'en-US': {}, 'zh-CN': {} } })
    const one = (first: typeof A | typeof B, second: typeof A | typeof B) => defineComponent({
      setup() {
        const x = usePageWords(first)
        const y = usePageWords(second)
        return () => h('p', [x('a.name', { n: 1 }), y('b.name'), x('b.name'), y('only')].join('|'))
      },
    })
    const root = document.createElement('div')
    const app = createApp({ render: () => [h(one(A, B)), h(one(B, A))] })
    app.use(i18n)
    app.mount(root)
    expect([...root.querySelectorAll('p')].map((p) => p.textContent)).toEqual(['A 1|B|B|只有中文', 'A 1|B|B|只有中文'])
    // They follow the console's language.
    i18n.global.locale.value = 'zh-CN'
    await nextTick()
    expect(root.querySelector('p')!.textContent).toBe('甲|乙|乙|只有中文')
    app.unmount()
  })

  it('leaves the packs themselves alone', () => {
    expect(Object.keys(A['en-US'])).toEqual(['a'])
    expect(Object.keys(B['en-US'])).toEqual(['b'])
  })
})
