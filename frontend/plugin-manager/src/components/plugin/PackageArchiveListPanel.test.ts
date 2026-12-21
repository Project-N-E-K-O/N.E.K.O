// @vitest-environment happy-dom
import { expect, it } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import PackageArchiveListPanel from './PackageArchiveListPanel.vue'

it('formats a local archive timestamp with the current interface locale', async () => {
  const modified = new Date(2026, 10, 19, 14, 30)
  const i18n = createI18n({ legacy: false, locale: 'ru' })
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp(PackageArchiveListPanel, {
    loading: false,
    totalCount: 1,
    targetDir: '',
    activePackage: '',
    packageFilterType: 'all',
    packages: [{
      name: 'notes.neko-plugin', path: '/notes.neko-plugin', suffix: '.neko-plugin',
      size_bytes: 10, modified_at: modified.toISOString(),
    }],
  })
  app.use(ElementPlus)
  app.use(i18n)
  const displayTime = () => container.querySelector('.package-list-item__meta span:last-child')?.textContent
  const expectedTime = (locale: string) => new Intl.DateTimeFormat(locale, {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  }).format(modified)

  try {
    app.mount(container)
    expect(displayTime()).toBe(expectedTime('ru'))
    i18n.global.locale.value = 'en-US'
    await nextTick()
    expect(displayTime()).toBe(expectedTime('en-US'))
  } finally {
    app.unmount()
    container.remove()
  }
})
