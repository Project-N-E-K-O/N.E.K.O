// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus, { ElMessage } from 'element-plus'
import { elSelect } from '@/components/console/elSelectTesting'
import MirrorsCard from './MirrorsCard.vue'

/** The download mirrors, a card of the settings (they were a drawer of the installed plugins). */

const source = vi.hoisted(() => ({ value: {} as Record<string, unknown> }))
vi.mock('@/composables/useGithubMirrorSource', () => ({ useGithubMirrorSource: () => source.value }))

const flush = async () => { for (let i = 0; i < 6; i++) { await Promise.resolve(); await nextTick() } }
let cleanup = () => {}
beforeEach(() => {
  const mode = ref('auto')
  source.value = {
    mode,
    specifiedSourceId: ref('a'),
    specifiedPypiSourceId: ref('auto'),
    sources: [{ id: 'a', label: 'Mirror A' }, { id: 'b', label: 'Mirror B' }],
    pypiSources: [{ id: 'p', label: 'PyPI P' }],
    pypiAutoSourceId: 'auto',
    saveFailed: ref(false),
    setMode: vi.fn((next: string) => { mode.value = next }),
    setSpecifiedSourceId: vi.fn(),
    setSpecifiedPypiSourceId: vi.fn(),
    ensureDownloadPreferences: vi.fn(async () => {}),
    resetDownloadHistory: vi.fn(async () => {}),
  }
})
afterEach(() => { cleanup(); cleanup = () => {}; vi.restoreAllMocks() })

async function mount() {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(MirrorsCard)
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', missingWarn: false, fallbackWarn: false, messages: { 'en-US': {} } }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await flush()
  return root
}

describe('the download mirrors', () => {
  it('reads what is set, and offers the mirrors once they are to be chosen', async () => {
    const root = await mount()
    expect(source.value.ensureDownloadPreferences).toHaveBeenCalledTimes(1)
    expect(elSelect('[data-testid="mirrors-mode"]').options.map(([value]) => value)).toEqual(['direct', 'auto', 'specified'])
    expect(root.querySelector('[data-testid="mirrors-github"]')).toBeNull()

    elSelect('[data-testid="mirrors-mode"]').choose('specified')
    await flush()
    expect(source.value.setMode).toHaveBeenCalledWith('specified')
    elSelect('[data-testid="mirrors-github"]').choose('b')
    expect(source.value.setSpecifiedSourceId).toHaveBeenCalledWith('b')
    elSelect('[data-testid="mirrors-pypi"]').choose('p')
    expect(source.value.setSpecifiedPypiSourceId).toHaveBeenLastCalledWith('p')
    elSelect('[data-testid="mirrors-pypi"]').choose('auto')
    expect(source.value.setSpecifiedPypiSourceId).toHaveBeenLastCalledWith('auto')
  })

  it('clears what it remembers of the routes, and says whether that worked', async () => {
    const root = await mount()
    const said = { success: vi.spyOn(ElMessage, 'success'), error: vi.spyOn(ElMessage, 'error') }
    ;(root.querySelector('[data-testid="mirrors-reset"]') as HTMLElement).click()
    await flush()
    expect(said.success).toHaveBeenCalledWith('mirrorSource.resetSuccess')
    source.value.resetDownloadHistory = vi.fn(async () => { throw new Error('offline') })
    cleanup()
    const again = await mount()
    ;(again.querySelector('[data-testid="mirrors-reset"]') as HTMLElement).click()
    await flush()
    expect(said.error).toHaveBeenCalledWith('mirrorSource.resetFailed')
  })
})
