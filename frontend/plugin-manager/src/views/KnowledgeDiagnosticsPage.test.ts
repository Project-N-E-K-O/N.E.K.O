// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, markRaw, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus, { ElMessage } from 'element-plus'
import enUS from '@/i18n/locales/en-US'
import { KnowledgeApiError, type KnowledgeDiagnosticQuery } from '@/api/knowledge'

const api = vi.hoisted(() => ({ diagnostics: vi.fn() }))
vi.mock('@/api/knowledge', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/knowledge')>()),
  knowledgeApi: api,
}))

import KnowledgeDiagnosticsPage from './KnowledgeDiagnosticsPage.vue'

const NativeMutationObserver = globalThis.MutationObserver
let cleanup: (() => void) | undefined

async function flush() {
  for (let i = 0; i < 8; i++) {
    await Promise.resolve()
    await nextTick()
  }
}

async function mount() {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(KnowledgeDiagnosticsPage)
  app.component('RouterLink', defineComponent({
    props: { to: { type: String, required: true } },
    setup: (props, { slots }) => () => h('a', { href: props.to }, slots.default?.()),
  }))
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': enUS } }))
  app.mount(container)
  cleanup = () => { app.unmount(); container.remove() }
  await flush()
  return container
}

function query(result: KnowledgeDiagnosticQuery['result'], extra: Partial<KnowledgeDiagnosticQuery> = {}) {
  return {
    timestamp: '2026-10-10T08:00:00Z', mode: 'lookup', result, retrieval_mode: '', hits: 0, entry_title: '', pack_id: '',
    elapsed_ms: 5, error_type: '', ...extra,
  }
}

beforeEach(() => {
  // Element Plus stores observers in reactive state; happy-dom's private fields cannot be proxied.
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) { super(callback); markRaw(this) }
  })
  vi.resetAllMocks()
  api.diagnostics.mockResolvedValue({ ok: true, queries: [], index_batches: [] })
})

afterEach(async () => {
  cleanup?.()
  cleanup = undefined
  vi.useRealTimers()
  ElMessage.closeAll()
  await vi.waitFor(() => expect(document.querySelector('.el-message')).toBeNull())
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
})

describe('the knowledge base’s diagnostics', () => {
  it('shows failure records and hides only misses until asked', async () => {
    api.diagnostics.mockResolvedValue({
      ok: true,
      queries: [
        query('timeout', { error_type: 'TimeoutError' }),
        query('miss'),
        query('error', { error_type: 'RuntimeError' }),
        query('matched', { entry_title: 'Fixture Entry', hits: 2, retrieval_mode: 'hybrid' }),
        query('busy'),
      ],
      index_batches: [],
    })
    const container = await mount()

    const results = () =>
      [...container.querySelectorAll<HTMLElement>('.result-tag')].map((tag) => tag.dataset.result)
    expect(results()).toEqual(['timeout', 'error', 'matched', 'busy'])
    expect(container.textContent).toContain('TimeoutError')
    expect(container.textContent).toContain('Fixture Entry')
    expect(container.textContent).toContain('1 misses hidden')

    container.querySelector<HTMLInputElement>('[data-testid="knowledge-show-misses"] input')!.click()
    await flush()

    expect(results()).toEqual(['timeout', 'miss', 'error', 'matched', 'busy'])
  })

  it('leads back to the knowledge base, and reads the records again when asked', async () => {
    const container = await mount()
    expect(container.querySelector('[data-testid="knowledge-diagnostics-back"]')?.getAttribute('href')).toBe('/knowledge')
    expect(api.diagnostics).toHaveBeenCalledTimes(1)
    const refresh = [...container.querySelectorAll<HTMLButtonElement>('button')].find((button) => button.textContent?.trim() === enUS.common.refresh)!
    refresh.click()
    await flush()
    expect(api.diagnostics).toHaveBeenCalledTimes(2)
  })

  it('asks again until a knowledge base still starting is there, and no more once left', async () => {
    vi.useFakeTimers()
    api.diagnostics.mockRejectedValueOnce(new KnowledgeApiError('knowledge_starting'))
      .mockRejectedValueOnce(new KnowledgeApiError('knowledge_starting'))
    await mount()
    expect(document.querySelector('.el-message')).toBeNull()
    await vi.advanceTimersByTimeAsync(3_100)
    await vi.advanceTimersByTimeAsync(3_100)
    expect(api.diagnostics).toHaveBeenCalledTimes(3)
    await vi.advanceTimersByTimeAsync(10_000)
    expect(api.diagnostics).toHaveBeenCalledTimes(3)
    cleanup?.()
    api.diagnostics.mockRejectedValue(new KnowledgeApiError('knowledge_starting'))
    await mount()
    const calls = api.diagnostics.mock.calls.length
    cleanup?.()
    cleanup = undefined
    await vi.advanceTimersByTimeAsync(10_000)
    expect(api.diagnostics).toHaveBeenCalledTimes(calls)
  })
})
