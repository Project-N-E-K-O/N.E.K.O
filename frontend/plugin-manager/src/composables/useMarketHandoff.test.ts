// @vitest-environment happy-dom
import { createApp } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { expect, it, vi } from 'vitest'
import { useMarketHandoff } from './useMarketHandoff'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('element-plus', () => ({ ElMessage: { info: vi.fn() } }))

it.each([
  { accepted: true, delayedMount: false },
  { accepted: false, delayedMount: false },
  { accepted: false, delayedMount: true },
])('releases desktop links after cold navigation (accepted: $accepted, delayed mount: $delayedMount)', async ({ accepted, delayedMount }) => {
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
  const initialNavigation = router.isReady().catch(() => undefined)
  let flow!: ReturnType<typeof useMarketHandoff>
  const app = createApp({
    setup() {
      flow = useMarketHandoff(initialNavigation)
      return () => null
    },
  })
  app.use(router)
  if (delayedMount) {
    release()
    await initialNavigation
  }
  app.mount(document.createElement('div'))
  try {
    const second = flow.navigateToHandoff({ marketPluginId: '102', marketVersion: '2.0' })
    if (!delayedMount) release()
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
