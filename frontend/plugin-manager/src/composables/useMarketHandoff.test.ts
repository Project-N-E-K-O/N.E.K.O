// @vitest-environment happy-dom
import { createApp } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { expect, it, vi } from 'vitest'
import { useMarketHandoff } from './useMarketHandoff'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('element-plus', () => ({ ElMessage: { info: vi.fn() } }))

it.each([true, false])('releases desktop links after cold navigation (accepted: %s)', async accepted => {
  const history = createMemoryHistory()
  history.push('/plugins?marketPluginId=101&marketVersion=1.0')
  const router = createRouter({ history, routes: [{ path: '/plugins', component: {} }] })
  let release!: () => void
  const pending = new Promise<void>(resolve => { release = resolve })
  router.beforeEach(async to => {
    if (to.query.marketPluginId !== '101') return
    await pending
    return accepted
  })
  let flow!: ReturnType<typeof useMarketHandoff>
  const app = createApp({
    setup() {
      flow = useMarketHandoff()
      return () => null
    },
  })
  app.use(router)
  app.mount(document.createElement('div'))
  try {
    const second = flow.navigateToHandoff({ marketPluginId: '102', marketVersion: '2.0' })
    release()
    await expect(second).resolves.toBe(true)
    if (accepted) {
      expect(flow.handoff.value).toMatchObject({ pluginId: '101', version: '1.0' })
      flow.finishHandoff(flow.handoff.value!.nonce)
    }
    expect(flow.handoff.value).toMatchObject({ pluginId: '102', version: '2.0' })
  } finally {
    app.unmount()
  }
})
