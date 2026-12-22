// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, createApp, defineComponent, h, markRaw, nextTick, provide, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'
import enUS from '@/i18n/locales/en-US'
import words from '@/i18n/knowledge-console/en-US'
import { KnowledgeApiError, type KnowledgePackJob } from '@/api/knowledge'

const api = vi.hoisted(() => ({
  status: vi.fn(),
  entries: vi.fn(),
  entry: vi.fn(),
  packs: vi.fn(),
  updates: vi.fn(), notices: vi.fn(), updateHistory: vi.fn(), installUpdates: vi.fn(), updateProgress: vi.fn(),
  packJobs: vi.fn(),
  setEnabled: vi.fn(),
  setEntryDisabled: vi.fn(),
  importPack: vi.fn(),
  cancelPackJob: vi.fn(),
  retryPackJob: vi.fn(),
  discardPackJob: vi.fn(),
  setPackAutoContext: vi.fn(),
  setPackIndexPolicy: vi.fn(),
  setPackMaterialType: vi.fn(),
  setPackEnabled: vi.fn(),
  removePack: vi.fn(),
  previewSource: vi.fn(),
  commitSource: vi.fn(),
  discardSourcePreview: vi.fn(),
  sources: vi.fn(),
  sourceVersions: vi.fn(),
  restoreSource: vi.fn(),
  removeSource: vi.fn(),
}))

vi.mock('@/api/knowledge', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/knowledge')>()),
  knowledgeApi: api,
}))

import { CONSOLE_HEAD, CONSOLE_PLACE } from '@/components/layout/consoleNav'
import { knowledgeHead, knowledgeView } from '@/components/knowledge/knowledgeView'
import KnowledgeManager from './KnowledgeManager.vue'

const NativeMutationObserver = globalThis.MutationObserver
let cleanup: (() => void) | undefined

async function flush() {
  for (let i = 0; i < 8; i++) {
    await Promise.resolve()
    await nextTick()
  }
}

/** The tab the console's head is on; the page under it follows. */
const tab = ref('overview')
/** The line it says in the head. */
const headLine = ref<string | null>(null)

async function mount(start = 'overview') {
  const container = document.createElement('div')
  document.body.append(container)
  tab.value = start
  headLine.value = null
  const app = createApp(defineComponent({
    setup() {
      provide(CONSOLE_HEAD, { status: headLine, actions: ref(null) })
      provide(CONSOLE_PLACE, computed(() => ({ section: 'knowledge' as const, tab: tab.value })))
      return () => h(KnowledgeManager)
    },
  }))
  app.component('RouterLink', defineComponent({
    props: { to: { type: String, required: true } },
    setup: (props, { slots }) => () => h('a', { href: props.to }, slots.default?.()),
  }))
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': enUS } }))
  app.mount(container)
  cleanup = () => {
    app.unmount()
    container.remove()
  }
  await flush()
  return container
}

function readyStatus(enabled = true) {
  return {
    ok: true,
    ready: true,
    enabled,
    tool_available: enabled,
    status: {
      state: 'ready',
      error_code: '',
      embedding: { state: 'ready', model_id: 'fixture-model' },
      ready: true,
      enabled,
      tool_available: enabled,
      packs: 0,
      entries: 0,
      disabled_entries: 0,
      knowledge_packs: 0,
      corpus_packs: 0,
      knowledge_entries: 0,
      corpus_entries: 0,
      chunks_total: 0,
      chunks_ready: 0,
      chunks_failed: 0,
      indexed_percent: 0,
      broken_packs: [],
      sources: [],
    },
  }
}

function job(state: KnowledgePackJob['state']): KnowledgePackJob {
  return {
    job_id: 'job-1',
    pack_id: 'fixture-pack',
    state,
    reason: '',
    entries_total: 3,
    chunks_total: 4,
    created_at: '',
    updated_at: '',
  }
}

function pack(enabled = false, packId = 'imp.test', digest = 'a'.repeat(64)) {
  return {
    pack_id: packId, pack_sha256: digest, source: { name: 'My notes', homepage: '', license: '' },
    policy_revision: { epoch: 'fixture-process', counter: 0 },
    origin: 'imported', enabled, auto_context: false, local_embedding: true,
    declared_material_type: 'knowledge', material_type_override: null, effective_material_type: 'knowledge',
    entries: 1, disabled_entries: 0, chunks_total: 1, chunks_ready: 0, chunks_failed: 0,
    vector_state: 'waiting', export_ready: false, broken: false, subscription: null, installed_at: '', updated_at: '',
  }
}

async function openTab(name: 'overview' | 'entries' | 'packs') {
  tab.value = name
  await flush()
  expect(document.querySelector('.knowledge-tab')?.getAttribute('data-tab-panel')).toBe(name)
}

/** The refresh in the head's "more" menu. */
async function refresh() {
  knowledgeHead.refresh()
  await flush()
}

/** A file picked with the head's import button. */
async function importFile(name = 'source.txt') {
  knowledgeHead.importFile(new File(['Source notes.'], name))
  await flush()
}

const searchField = (container: ParentNode) => container.querySelector<HTMLInputElement>('[data-testid="knowledge-search"]')!
function pressEnter(container: ParentNode) {
  searchField(container).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true }))
  searchField(container).dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', keyCode: 13, bubbles: true }))
}

/** Opens a pack's drawer by its row, on one of its sections. */
async function openPack(section: 'settings' | 'documents' | 'exports' = 'settings', packId = 'imp.test') {
  document.querySelector<HTMLElement>(`[data-pack-id="${packId}"] .pack-row__open`)!.click()
  await flush()
  if (section === 'settings') return
  document.querySelector<HTMLElement>(`.knowledge-pack-drawer [data-tab="${section}"]`)!.click()
  await flush()
}

async function pressRemovePack() {
  await openPack()
  document.querySelector<HTMLElement>('[data-testid="pack-drawer-remove"]')!.click()
  await flush()
}

beforeEach(() => {
  // Element Plus stores observers in reactive state; happy-dom's private fields cannot be proxied.
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) {
      super(callback)
      markRaw(this)
    }
  })
  // With reduced motion one tab gives way to the next at once: nothing left over from the last one.
  vi.stubGlobal('matchMedia', (media: string) => ({
    media, matches: media.includes('reduce'), addEventListener() {}, removeEventListener() {},
  }))
  vi.clearAllMocks()
  api.status.mockResolvedValue(readyStatus())
  api.packs.mockResolvedValue({ ok: true, packs: [] })
  api.packJobs.mockResolvedValue({ ok: true, jobs: [] })
  api.entries.mockResolvedValue({ ok: true, total: 0, offset: 0, limit: 50, has_more: false, items: [] })
  api.setEnabled.mockResolvedValue({ ok: true, enabled: false })
  api.previewSource.mockResolvedValue({ ok: true, pack_id: 'imp.source', preview: {
    preview_id: 'preview-source', doc_id: 'doc-source', sha256: 'source-digest',
    name: 'source.txt', chars: 12, content: 'Source notes.', sections: [],
  } })
  api.discardSourcePreview.mockResolvedValue({ ok: true, deleted: false })
  api.sources.mockResolvedValue({ ok: true, sources: [
    { doc_id: 'doc-source', name: 'source.txt', chars: 12, current_version: 2, versions_count: 2 },
  ] })
  api.sourceVersions.mockResolvedValue({ ok: true, versions: [
    { version: 1, name: 'source.txt', chars: 10, sha256: 'old', created_at: '', current: false },
  ] })
})

afterEach(async () => {
  cleanup?.()
  cleanup = undefined
  vi.useRealTimers()
  // The view reports results through ElMessage toasts, which live outside the app
  // with a 3s auto-close timer. Clearing document.body only detaches them; close them
  // while happy-dom is still up and wait until they are removed (which clears the
  // timer), so the timer cannot run the leave transition after teardown and fail the
  // run with an unhandled `requestAnimationFrame is not defined`.
  ElMessage.closeAll()
  await vi.waitFor(() => expect(document.querySelector('.el-message')).toBeNull())
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('KnowledgeManager overview', () => {
  it('explains missing model files without reporting a damaged pack', async () => {
    const response = readyStatus()
    response.status.embedding = { state: 'model_missing', model_id: '' }
    api.status.mockResolvedValue(response)
    api.packs.mockResolvedValue({ packs: [{ ...pack(), vector_state: 'model_missing' }] })
    const root = await mount()
    expect(root.textContent).toContain(enUS.knowledge.embeddingMissing)
    expect(root.querySelector('[data-testid="knowledge-index"]')?.getAttribute('title')).toBe(enUS.knowledge.embeddingMissingHint)
    await openTab('packs')
    expect(root.querySelector('.pack-row__meta')?.textContent).toContain(enUS.knowledge.embeddingMissing)
    await openPack()
    expect(document.querySelector('[data-testid="pack-drawer-index"]')?.textContent).toContain(enUS.knowledge.embeddingMissing)
    expect(document.querySelector('.pack-drawer')?.textContent).toContain(enUS.knowledge.embeddingMissingHint)
  })

  it('does not treat a pack named constructor as an active job', async () => {
    const row = { ...pack(false, 'constructor'), subscription: { provider: 'plugin-market', artifact_sha256: 'a' } }
    api.packs.mockResolvedValue({ packs: [row] })
    api.updates.mockResolvedValue({ items: [{ pack_id: row.pack_id, installed_sha256: 'a' }], running: {} })
    await mount()
    await openTab('packs')
    expect(document.querySelector('.pack-row__meta button')?.textContent).toContain(enUS.knowledge.availableUpdates)
  })

  it.each(['enable', 'cancel', 'delete'])('defers a late update notice during %s confirmation', async action => {
    const row = { ...pack(), subscription: { provider: 'plugin-market', artifact_sha256: 'a' } }
    api.packs.mockResolvedValue({ packs: [row] })
    if (action === 'cancel') api.packJobs.mockResolvedValue({ jobs: [job('building')] })
    if (action === 'delete') api.packJobs.mockResolvedValue({ jobs: [{ ...job('active'), kind: 'pack_export',
      result: { artifact_id: 'f'.repeat(64), name: 'Notes', format_version: 2, bytes: 1024 } }] })
    let answer!: () => void
    const confirmation = vi.spyOn(ElMessageBox, 'confirm').mockReturnValue(new Promise((_, reject) => {
      answer = () => reject('cancel')
    }))
    let finish!: () => void
    api.updates.mockReturnValueOnce(new Promise(resolve => {
      finish = () => resolve({ items: [{ pack_id: row.pack_id, installed_sha256: 'a', unread: true }], running: {} })
    }))
    api.notices.mockResolvedValue({ pack_ids: [row.pack_id] })
    const root = await mount('packs')
    const selector = action === 'enable' ? '[data-testid="pack-enabled-imp.test"]'
      : action === 'cancel' ? '[data-job-id="job-1"] button' : '[data-artifact="delete"]'
    root.querySelector<HTMLElement>(selector)!.click()
    await flush()
    expect(confirmation).toHaveBeenCalledOnce()
    finish()
    await flush()
    expect(api.notices).not.toHaveBeenCalled()
    answer()
    await flush()
    expect(api.notices).toHaveBeenCalledWith('claim', expect.any(String), expect.any(Array))
  })

  it('retries failed notice writes without prompting again for the same installation and release', async () => {
    const row = { ...pack(), subscription: { provider: 'plugin-market', artifact_sha256: 'a' } }
    api.packs.mockResolvedValue({ packs: [row] })
    let release = 2
    api.updates.mockImplementation(async () => ({ items: [{ pack_id: row.pack_id, installed_sha256: 'a',
      install_id: 'first', release_number: release, sha256: String(release), unread: true }], running: {} }))
    api.notices.mockResolvedValue({ pack_ids: [row.pack_id] })
      .mockResolvedValueOnce({ pack_ids: [row.pack_id] }).mockRejectedValueOnce(new Error('offline'))
    await mount('packs')
    await vi.waitFor(() => expect(api.notices).toHaveBeenCalledTimes(2))
    document.querySelector<HTMLButtonElement>('.el-dialog__footer button')!.click()
    await vi.waitFor(() => expect(document.querySelector('.releases')).toBeNull())
    const clock = vi.spyOn(Date, 'now').mockReturnValue(Date.now() + 2000)
    await refresh()
    expect(document.querySelector('.releases')).toBeNull()
    expect(api.notices.mock.calls.filter(([action]) => action === 'shown')).toHaveLength(2)
    expect(document.querySelector('.pack-row__meta button')?.textContent).toContain(enUS.knowledge.availableUpdates)
    release++
    clock.mockReturnValue(Date.now() + 2000)
    await refresh()
    expect(document.querySelector('.releases')).toBeTruthy()
  })

  it.each(['running', 'removed', 'installed', 'failed'])('tracks a newer digest across a late %s snapshot', async outcome => {
    vi.useFakeTimers()
    const row = { ...pack(), subscription: { provider: 'plugin-market', artifact_sha256: 'a' } }
    api.packs.mockResolvedValue({ packs: [row] })
    api.updates.mockResolvedValueOnce({ items: [], running: { 'imp.test': 'b' } })
      .mockResolvedValue({ items: [], running: { 'imp.test': 'c' } })
    let finish!: () => void
    api.updateProgress.mockReturnValueOnce(new Promise(resolve => {
      finish = () => resolve({ running: outcome === 'running' ? { 'imp.test': 'c' } : {},
        installed: outcome === 'removed' ? {} : { 'imp.test': outcome === 'installed' ? 'b' : 'a' }, failures: {} })
    })).mockResolvedValue({ running: {}, installed: { 'imp.test': 'c' }, failures: {} })
    const success = vi.spyOn(ElMessage, 'success')
    const failure = vi.spyOn(ElMessage, 'error')
    const root = await mount()
    await vi.advanceTimersByTimeAsync(1600)
    if (outcome !== 'running') await refresh()
    finish()
    await flush()
    expect(root.textContent).toContain(enUS.knowledge.updatingPack)
    expect(success).not.toHaveBeenCalled()
    expect(failure).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(2500)
    expect(success).toHaveBeenCalledExactlyOnceWith('My notes · ' + enUS.knowledge.updatedPack)
    expect(failure).not.toHaveBeenCalled()
  })

  it.each(['installed', 'advanced'])('ignores a late catalogue for an %s target but discovers other jobs', async outcome => {
    vi.useFakeTimers()
    const rows = ['imp.test', 'imp.other'].map(key => ({
      ...pack(false, key), subscription: { provider: 'plugin-market', artifact_sha256: 'a' },
    }))
    api.packs.mockResolvedValue({ packs: rows })
    let finish!: () => void
    api.updates.mockResolvedValueOnce({ items: [], running: { 'imp.test': 'b' } })
      .mockReturnValueOnce(new Promise(resolve => {
        finish = () => resolve({ items: [], running: { 'imp.test': 'b', 'imp.other': 'd' } })
      }))
    const installed = outcome === 'installed'
    api.updateProgress.mockResolvedValueOnce({ running: { 'imp.test': 'b' } })
      .mockResolvedValueOnce({ running: installed ? {} : { 'imp.test': 'c' }, installed: { 'imp.test': 'b' }, failures: {} })
      .mockResolvedValue({ running: {}, installed: { 'imp.test': installed ? 'b' : 'c', 'imp.other': 'd' }, failures: {} })
    const success = vi.spyOn(ElMessage, 'success')
    const failure = vi.spyOn(ElMessage, 'error')
    const root = await mount()
    await vi.advanceTimersByTimeAsync(1600)
    await refresh()
    expect(api.updates).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(2100)
    expect(success).toHaveBeenCalledTimes(installed ? 1 : 0)
    finish()
    await flush()
    expect(root.textContent).toContain(enUS.knowledge.updatingPack + (installed ? ' (1)' : ' (2)'))
    await vi.advanceTimersByTimeAsync(5000)
    expect(success).toHaveBeenCalledTimes(2)
    expect(failure).not.toHaveBeenCalled()
    expect(root.textContent).not.toContain(enUS.knowledge.updatingPack)
  })

  it('confirms a new job from another window when the previous job settles during refresh', async () => {
    vi.useFakeTimers()
    api.packs.mockResolvedValue({ packs: [{ ...pack(), subscription: { provider: 'plugin-market', artifact_sha256: 'a' } }] })
    let finishPoll!: () => void
    let finishCheck!: () => void
    api.updateProgress.mockReturnValueOnce(new Promise(resolve => {
      finishPoll = () => resolve({ running: {}, installed: { 'imp.test': 'b' }, failures: {} })
    })).mockResolvedValueOnce({ running: { 'imp.test': 'c' } })
      .mockResolvedValue({ running: {}, installed: { 'imp.test': 'c' }, failures: {} })
    api.updates.mockResolvedValueOnce({ items: [], running: { 'imp.test': 'b' } })
      .mockReturnValueOnce(new Promise(resolve => {
        finishCheck = () => resolve({ items: [], running: { 'imp.test': 'c' } })
      }))
    const success = vi.spyOn(ElMessage, 'success')
    const failure = vi.spyOn(ElMessage, 'error')
    const root = await mount()
    await vi.advanceTimersByTimeAsync(1600)
    await refresh()
    finishPoll()
    await flush()
    expect(success).toHaveBeenCalledTimes(1)
    expect(root.textContent).not.toContain(enUS.knowledge.updatingPack)
    finishCheck()
    await flush()
    expect(api.updateProgress).toHaveBeenCalledTimes(2)
    expect(root.textContent).toContain(enUS.knowledge.updatingPack)
    await vi.advanceTimersByTimeAsync(2500)
    expect(success).toHaveBeenCalledTimes(2)
    expect(failure).not.toHaveBeenCalled()
    expect(root.textContent).not.toContain(enUS.knowledge.updatingPack)
  })

  it.each([true, false])('reports a broken update but silently forgets a removal (broken=%s)', async broken => {
    vi.useFakeTimers()
    api.packs.mockResolvedValue({ packs: [{ ...pack(), subscription: { provider: 'plugin-market', artifact_sha256: 'a' } }] })
    api.updates.mockResolvedValue({ items: [], running: { 'imp.test': 'b' } })
    api.updateProgress.mockResolvedValue({ running: {}, installed: {}, failures: {}, broken: broken ? ['imp.test'] : [] })
    const failure = vi.spyOn(ElMessage, 'error')
    const root = await mount()
    await vi.advanceTimersByTimeAsync(1300)
    expect(root.textContent).not.toContain(enUS.knowledge.updatingPack)
    expect(failure).toHaveBeenCalledTimes(broken ? 1 : 0)
    if (broken) expect(failure).toHaveBeenCalledWith('My notes · ' + enUS.knowledge.updateFailed)
  })

  it('recovers a failed update after reopening and retries even if a different batch is offline', async () => {
    const row = { ...pack(false, 'imp.a'), subscription: { provider: 'plugin-market', artifact_sha256: 'a' } }
    const item = { pack_id: 'imp.a', title: 'Recovered', installed_sha256: 'a', sha256: 'b', unread: false }
    api.packs.mockResolvedValue({ packs: [row] })
    api.updates.mockResolvedValueOnce({ items: [], incomplete: false, running: { 'imp.a': 'b' } })
      .mockResolvedValue({ items: [item], incomplete: true, unchecked: ['imp.other'], running: {} })
    api.updateProgress.mockResolvedValue({ running: {}, installed: { 'imp.a': 'a' }, failures: {} })
    api.notices.mockResolvedValue({ pack_ids: ['imp.a'] })
    await mount()
    await openTab('packs')
    await vi.waitFor(() => expect(document.querySelector('.pack-row__meta button')).toBeTruthy(), { timeout: 2600 })
    expect(api.updates).toHaveBeenCalledTimes(2)
    document.querySelector<HTMLButtonElement>('.pack-row__meta button')!.click()
    await vi.waitFor(() => expect(document.querySelector('.releases')?.textContent).toContain('Recovered'))
    expect(api.installUpdates).not.toHaveBeenCalled()
  })

  it.each(['retry', 'refresh', 'missing', 'offline'])('preserves other unread updates across a manual retry (%s)', async mode => {
    vi.useFakeTimers()
    const packs = ['imp.retry', 'imp.other'].map(key => ({
      ...pack(false, key), subscription: { provider: 'plugin-market', artifact_sha256: 'a' },
    }))
    const retry = { pack_id: 'imp.retry', title: 'Retry target', installed_sha256: 'a', sha256: 'b', unread: false }
    const other = { ...retry, pack_id: 'imp.other', title: 'New notice', sha256: 'c', unread: true }
    api.packs.mockResolvedValue({ packs })
    api.updateProgress.mockResolvedValue({ running: {}, installed: { 'imp.retry': 'a' }, failures: {} })
    api.notices.mockResolvedValue({ pack_ids: ['imp.other'] })
    const needsFollowUp = mode === 'missing' || mode === 'offline'
    let finish!: () => void
    api.updates.mockResolvedValueOnce({ items: [], running: { 'imp.retry': 'b' } })
      .mockResolvedValueOnce({ items: [retry] })
      .mockReturnValueOnce(new Promise(resolve => {
        finish = () => resolve({ items: needsFollowUp ? [other] : [retry, other], incomplete: false })
      }))
      .mockResolvedValue({ items: [retry, other], incomplete: false })
    if (mode === 'offline') api.updates.mockRejectedValueOnce(new Error('offline'))
    const root = await mount('packs')
    await vi.advanceTimersByTimeAsync(1300)
    if (mode !== 'retry') {
      vi.setSystemTime(Date.now() + 2000)
      await refresh()
    }
    root.querySelector<HTMLButtonElement>('[data-pack-id="imp.retry"] .pack-row__meta button')!.click()
    finish()
    await flush()
    if (mode === 'offline') {
      expect(root.textContent).toContain(enUS.knowledge.checkIncomplete)
    } else {
      expect(document.querySelector('.releases')?.textContent).toContain('Retry target')
      expect(document.querySelector('.releases')?.textContent).not.toContain('New notice')
      expect(api.notices.mock.calls.some(([action]) => action === 'claim')).toBe(false)
      document.querySelector<HTMLButtonElement>('.el-dialog__footer button')!.click()
    }
    await vi.advanceTimersByTimeAsync(500)
    expect(document.querySelector('.releases')?.textContent).toContain('New notice')
    expect(document.querySelector('.releases')?.textContent).not.toContain('Retry target')
    expect(api.updates).toHaveBeenCalledTimes(needsFollowUp ? 4 : 3)
    expect(api.installUpdates).not.toHaveBeenCalled()
  })

  it.each(['other batch failed', 'other batch failed, update gone', 'target batch failed'])('decides follow-up per pack when manual retry joins an incomplete check (%s)', async mode => {
    vi.useFakeTimers()
    const info = vi.spyOn(ElMessage, 'info').mockImplementation(() => ({ close: () => {} }) as never)
    const packs = ['imp.retry', 'imp.other'].map(key => ({
      ...pack(false, key), subscription: { provider: 'plugin-market', artifact_sha256: 'a' },
    }))
    const retry = { pack_id: 'imp.retry', title: 'Retry target', installed_sha256: 'a', sha256: 'b', unread: false }
    api.packs.mockResolvedValue({ packs })
    api.updateProgress.mockResolvedValue({ running: {}, installed: { 'imp.retry': 'a' }, failures: {} })
    api.notices.mockResolvedValue({ pack_ids: ['imp.retry'] })
    let finish!: () => void
    api.updates.mockResolvedValueOnce({ items: [], running: { 'imp.retry': 'b' } })
      .mockResolvedValueOnce({ items: [retry], incomplete: false })
      .mockReturnValueOnce(new Promise(resolve => {
        finish = () => resolve({
          items: [],
          incomplete: true,
          unchecked: [mode === 'target batch failed' ? 'imp.retry' : 'imp.other'],
          running: {},
        })
      }))
      .mockResolvedValue({
        items: mode === 'other batch failed' ? [retry] : [],
        incomplete: true,
        unchecked: ['imp.other'],
        running: {},
      })
    const root = await mount('packs')
    await vi.advanceTimersByTimeAsync(1300)
    vi.setSystemTime(Date.now() + 2000)
    await refresh()
    root.querySelector<HTMLButtonElement>('[data-pack-id="imp.retry"] .pack-row__meta button')!.click()
    finish()
    await flush()
    if (mode === 'other batch failed') {
      expect(api.updates).toHaveBeenCalledTimes(4)
      expect(document.querySelector('.releases')?.textContent).toContain('Retry target')
      expect(info).not.toHaveBeenCalled()
    } else if (mode === 'other batch failed, update gone') {
      expect(api.updates).toHaveBeenCalledTimes(4)
      expect(document.querySelector('.releases')).toBeNull()
      expect(info).toHaveBeenCalledWith(enUS.knowledge.reasons.market_update_conflict)
    } else {
      expect(api.updates).toHaveBeenCalledTimes(3)
      expect(document.querySelector('.releases')).toBeNull()
      expect(info).not.toHaveBeenCalled()
      expect(root.textContent).toContain(enUS.knowledge.checkIncomplete)
      expect(root.querySelector('[data-pack-id="imp.retry"] .pack-row__meta button')).toBeTruthy()
    }
    expect(api.installUpdates).not.toHaveBeenCalled()
  })

  it.each(['hidden', 'in flight', 'late failure'])('prioritizes a job retry over a pending notice (%s)', async mode => {
    vi.useFakeTimers()
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(mode === 'hidden')
    const retry = { pack_id: 'imp.retry', title: 'Retry target', installed_sha256: 'a', sha256: 'b', unread: false }
    const other = { ...retry, pack_id: 'imp.other', title: 'New notice', unread: true }
    api.packs.mockResolvedValue({ packs: [retry, other].map(row => ({
      ...pack(false, row.pack_id), subscription: { provider: 'plugin-market', artifact_sha256: 'a' },
    })) })
    api.packJobs.mockResolvedValue({ jobs: [{ ...job('failed'), pack_id: retry.pack_id, is_update: true }] })
    let finishRetry!: () => void
    api.updates.mockResolvedValueOnce({ items: [other] }).mockReturnValueOnce(new Promise(resolve => {
      finishRetry = () => resolve({ items: [retry, other] })
    }))
    const claimed = { pack_ids: [other.pack_id] }
    api.notices.mockResolvedValue(claimed)
    let finishClaim!: () => void
    if (mode !== 'hidden') api.notices.mockReturnValueOnce(new Promise((resolve, reject) => {
      finishClaim = () => mode === 'late failure' ? reject(new Error('offline')) : resolve(claimed)
    }))
    const root = await mount('packs')
    root.querySelector<HTMLButtonElement>('[data-job-id="job-1"] button')!.click()
    await flush()
    expect(api.updates).toHaveBeenCalledTimes(2)
    if (mode === 'in flight') finishClaim()
    if (mode === 'hidden') {
      hidden.mockReturnValue(false)
      document.dispatchEvent(new Event('visibilitychange'))
    }
    await flush()
    if (mode === 'hidden') expect(api.notices).not.toHaveBeenCalled()
    if (mode === 'in flight') expect(api.notices).toHaveBeenCalledWith('release', expect.any(String), [other])
    expect(document.querySelector('.releases')).toBeNull()
    finishRetry()
    await flush()
    expect(document.querySelector('.releases')?.textContent).toContain('Retry target')
    document.querySelector<HTMLButtonElement>('.el-dialog__footer button')!.click()
    if (mode === 'late failure') finishClaim()
    await vi.advanceTimersByTimeAsync(500)
    expect(document.querySelector('.releases')?.textContent).toContain('New notice')
    expect(api.installUpdates).not.toHaveBeenCalled()
  })

  it('keeps the deferred notice for another pack when recovering a failed update', async () => {
    vi.useFakeTimers()
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
    const packs = ['imp.unread', 'imp.failed'].map(key => ({
      ...pack(false, key), subscription: { provider: 'plugin-market', artifact_sha256: 'a' },
    }))
    const item = { pack_id: 'imp.unread', title: 'Waiting', installed_sha256: 'a', sha256: 'b', unread: true }
    api.packs.mockResolvedValue({ packs })
    api.updates.mockResolvedValueOnce({ items: [item], running: { 'imp.failed': 'c' } })
      .mockResolvedValue({ items: [item], running: {} })
    api.notices.mockResolvedValue({ pack_ids: ['imp.unread'] })
    api.updateProgress.mockResolvedValue({ running: {}, installed: { 'imp.failed': 'a' }, failures: {} })
    await mount('packs')
    await vi.advanceTimersByTimeAsync(1300)
    expect(api.updates).toHaveBeenCalledTimes(2)
    expect(api.notices).not.toHaveBeenCalled()
    hidden.mockReturnValue(false)
    document.dispatchEvent(new Event('visibilitychange'))
    await flush()
    expect(document.querySelector('.releases')?.textContent).toContain('Waiting')
  })

  it.each([true, false])('keeps manual retry available if confirmation fails (refresh in progress: %s)', async refreshing => {
    vi.useFakeTimers()
    const packs = ['imp.retry', 'imp.busy'].map(key => ({
      ...pack(false, key), subscription: { provider: 'plugin-market', artifact_sha256: 'a' },
    }))
    const item = { pack_id: 'imp.retry', title: 'Retry target', installed_sha256: 'a', sha256: 'b', unread: false }
    api.packs.mockResolvedValue({ packs })
    api.notices.mockResolvedValue({ pack_ids: ['imp.retry'] })
    let finishCheck!: () => void
    api.updates.mockResolvedValueOnce({ items: [], running: { 'imp.retry': 'b', 'imp.busy': 'b' } })
      .mockResolvedValueOnce({ items: [item], running: { 'imp.busy': 'b' } })
      .mockReturnValueOnce(new Promise(resolve => {
        finishCheck = () => resolve({ items: [{ ...item, title: 'Fresh target' }], incomplete: false, running: { 'imp.busy': 'c' } })
      }))
    api.updateProgress.mockResolvedValueOnce({ running: { 'imp.busy': 'b' }, installed: { 'imp.retry': 'a' }, failures: {} })
      .mockResolvedValueOnce({ running: {}, installed: { 'imp.busy': 'b' }, failures: {} })
      .mockRejectedValueOnce(new Error('progress unavailable'))
    const root = await mount('packs')
    await vi.advanceTimersByTimeAsync(1300)
    const retry = root.querySelector<HTMLButtonElement>('[data-pack-id="imp.retry"] .pack-row__meta button')!
    expect(retry.textContent).toContain(enUS.common.retry)
    if (refreshing) {
      vi.setSystemTime(Date.now() + 2000)
      await refresh()
    }
    retry.click()
    await vi.advanceTimersByTimeAsync(1200)
    finishCheck()
    await flush()
    expect(api.updates).toHaveBeenCalledTimes(3)
    expect(api.updateProgress).toHaveBeenCalledTimes(3)
    expect(root.textContent).toContain(enUS.knowledge.checkIncomplete)
    expect(root.textContent).not.toContain(enUS.knowledge.updatingPack)
    expect(document.querySelector('.releases')?.textContent).toContain('Fresh target')
    expect(api.installUpdates).not.toHaveBeenCalled()
  })

  it('shows one batch on entry, loads notes on demand and keeps the manual entry after later', async () => {
    const rows = ['a', 'b'].map(key => ({
      ...pack(false, 'imp.' + key), subscription: { provider: 'plugin-market', artifact_sha256: key },
    }))
    api.packs.mockResolvedValue({ packs: rows })
    const items = rows.map(({ pack_id, subscription }, index) => ({
      pack_id, package_id: 10 + index, title: 'Release ' + index, author: 'Author', unread: true,
      installed_sha256: subscription.artifact_sha256, installed_entries: 2, entry_count: 3, sha256: String(index),
      installed_number: 1, release_number: 3, release_notes: 'Latest changes', byte_size: 1024,
    }))
    api.updates.mockResolvedValue({ items, incomplete: false })
    api.notices.mockResolvedValue({ pack_ids: rows.map(row => row.pack_id) })
    api.updateHistory.mockResolvedValue({ items: [{ release_number: 2, release_notes: 'Older notes' }], next_before: null })
    await mount()
    await vi.waitFor(() => expect(api.notices).toHaveBeenCalledWith('shown', expect.any(String), items))
    const button = (label: string) => [...document.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent?.trim() === label)!
    expect(document.querySelectorAll('.releases article')).toHaveLength(2)
    expect(api.updateHistory).not.toHaveBeenCalled()
    button(enUS.knowledge.missedReleases).click()
    await flush()
    expect(api.updateHistory).toHaveBeenCalledWith(10, 1, 3)
    expect(document.body.textContent).toContain('Older notes')
    for (const input of document.querySelectorAll<HTMLInputElement>('.releases input')) {
      input.click()
      await flush()
    }
    expect(button('Update selected (0)').disabled).toBe(true)
    button(enUS.knowledge.later).click()
    await flush()
    await openTab('packs')
    expect(document.querySelector('.pack-row__meta')?.textContent).toContain(enUS.knowledge.availableUpdates)
    expect(api.updates).toHaveBeenCalledTimes(1)
    expect(api.installUpdates).not.toHaveBeenCalled()
    api.installUpdates.mockResolvedValue({ queued: ['imp.a'] })
    api.updateProgress.mockResolvedValue({ running: {}, installed: { 'imp.a': '0' }, failures: {} })
    await vi.waitFor(() => expect(document.querySelector('.releases')).toBeNull())
    document.querySelector<HTMLButtonElement>('.pack-row__meta button')!.click()
    await flush()
    button('Update selected (1)').click()
    await flush()
    expect(api.installUpdates).toHaveBeenCalledWith([items[0]])
    expect(document.body.textContent).toContain(enUS.knowledge.updatingPack)
    expect(document.body.textContent).not.toContain(enUS.knowledge.updatedPack)
    await vi.waitFor(() => expect(document.body.textContent).toContain(enUS.knowledge.updatedPack), { timeout: 2500 })
  })

  it.each([true, false])('warns about retained content before removing an unavailable pack (confirm=%s)', async confirmed => {
    api.packs.mockResolvedValue({ packs: [{ ...pack(), broken: true, entries: 0, vector_state: 'unavailable' }] })
    let accept!: (value: Awaited<ReturnType<typeof ElMessageBox.confirm>>) => void
    let cancel!: (reason: string) => void
    const confirmation = vi.spyOn(ElMessageBox, 'confirm').mockReturnValue(new Promise((resolve, reject) => {
      accept = resolve
      cancel = reject
    }))
    api.removePack.mockResolvedValue({ ok: true })
    await mount()
    await openTab('packs')
    await pressRemovePack()
    // Zero is a usability projection, not a count of retained content at risk.
    const message = confirmation.mock.calls[0]![0]
    expect(message).toContain('My notes')
    expect(message).toContain('retained entries will be removed from the knowledge base')
    expect(message).toContain('Original documents and version history are kept')
    expect(message).not.toContain('0 entries')
    expect(api.removePack).not.toHaveBeenCalled()
    if (confirmed) accept('confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>)
    else cancel('cancel')
    await flush()
    if (confirmed) expect(api.removePack).toHaveBeenCalledWith({ pack_id: 'imp.test' })
    else expect(api.removePack).not.toHaveBeenCalled()
  })

  it('opens retained exports after removing their pack', async () => {
    // Removing a pack does not remove its completed task or artifact identity.
    let installed = true
    api.packs.mockImplementation(async () => ({ packs: installed ? [pack()] : [] }))
    api.removePack.mockImplementation(async () => { installed = false; return { ok: true } })
    api.packJobs.mockResolvedValue({ jobs: [{ job_id: 'retained', pack_id: 'imp.test', kind: 'pack_export',
      state: 'active', created_at: '2026-11-19T07:00:00Z', result: { artifact_id: 'f'.repeat(64),
        name: 'Retained after removal', format_version: 2, bytes: 1024 } } as KnowledgePackJob] })
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>)
    const container = await mount()
    await openTab('packs')
    await pressRemovePack()
    expect(ElMessageBox.confirm).toHaveBeenCalledWith(
      'Remove data pack My notes? Its 1 entries will be deleted.', enUS.common.warning,
      expect.objectContaining({ confirmButtonText: enUS.knowledge.remove }),
    )
    expect(api.removePack).toHaveBeenCalledWith({ pack_id: 'imp.test' })
    // Listed on the packs tab, its pack gone and that pack's drawer closed.
    expect(document.querySelector('.knowledge-pack-drawer')!.classList.contains('open')).toBe(false)
    expect(container.querySelector('.artifact-name')?.textContent).toBe('Retained after removal')
    expect(container.querySelectorAll('.artifact-actions button')).toHaveLength(3)
    expect(api.sources).not.toHaveBeenCalled()
  })

  it('refreshes the catalog opened while pack removal is pending', async () => {
    api.packs.mockResolvedValue({ packs: [pack()] })
    api.entries.mockResolvedValueOnce({ ok: true, total: 1, offset: 0, has_more: false, items: [
      { pack_id: 'imp.test', title: 'Pending removal', disabled: false, material_type: 'knowledge' },
    ] })
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>)
    let finish!: (value: object) => void
    api.removePack.mockReturnValue(new Promise(resolve => { finish = resolve }))
    const container = await mount()
    await openTab('packs')
    await pressRemovePack()
    expect(api.removePack).toHaveBeenCalledWith({ pack_id: 'imp.test' })
    await openTab('entries')
    expect(container.textContent).toContain('Pending removal')

    api.packs.mockResolvedValue({ packs: [] })
    finish({ ok: true })
    await flush()
    expect(api.entries).toHaveBeenCalledTimes(2)
    expect(container.textContent).not.toContain('Pending removal')
  })

  it('shows broken vector data as unavailable instead of unfinished work', async () => {
    api.packs.mockResolvedValue({ packs: [{ ...pack(), broken: true, vector_state: 'unavailable',
      entries: 0, chunks_total: 0, chunks_ready: 0 }] })
    const container = await mount()
    await openTab('packs')
    const state = container.querySelector('[data-pack-id="imp.test"] .state-dot')!
    expect(state.textContent).toBe(enUS.knowledge.brokenTag)
    expect(state.getAttribute('data-state')).toBe('error')
  })

  it('retries the same catalog page after a failed page request', async () => {
    const first = { pack_id: 'imp.test', title: 'First page', disabled: false, material_type: 'knowledge' }
    const second = { ...first, title: 'Second page' }
    api.entries.mockResolvedValueOnce({ ok: true, total: 21, offset: 0, has_more: true, items: [first] })
      .mockRejectedValueOnce(new KnowledgeApiError('knowledge_error'))
      .mockResolvedValueOnce({ ok: true, total: 21, offset: 20, has_more: false, items: [second] })
    const container = await mount()
    await openTab('entries')
    const pager = () => container.querySelector('.console-pager')!
    const next = () => pager().querySelector<HTMLButtonElement>('[data-pager="next"]')!
    const initialRange = pager().textContent

    next().click()
    await flush()
    expect(container.textContent).toContain('First page')
    expect(pager().textContent).toBe(initialRange)

    next().click()
    await flush()
    expect(api.entries.mock.calls.map(([request]) => request.offset)).toEqual([0, 20, 20])
    expect(container.textContent).toContain('Second page')

    let finishSearch!: (value: object) => void
    api.entries.mockReturnValueOnce(new Promise(resolve => { finishSearch = resolve }))
      .mockResolvedValueOnce({ ok: true, total: 1, offset: 0, has_more: false, items: [first] })
    pressEnter(container)
    await flush()
    await refresh()
    finishSearch({ ok: true, total: 0, offset: 0, has_more: false, items: [] })
    await flush()
    expect(api.entries.mock.calls.slice(-2).map(([request]) => request.offset)).toEqual([0, 0])
    expect(container.textContent).toContain('First page')
  })

  it.each(['refresh', 'next'] as const)('retries the first page after a failed catalog search (%s)', async (action) => {
    const first = { pack_id: 'imp.test', title: 'First page', disabled: false, material_type: 'knowledge' }
    const second = { ...first, title: 'Second page' }
    const match = { ...first, title: 'Matching entry' }
    api.entries.mockResolvedValueOnce({ ok: true, total: 41, offset: 0, has_more: true, items: [first] })
      .mockResolvedValueOnce({ ok: true, total: 41, offset: 20, has_more: true, items: [second] })
      .mockRejectedValueOnce(new KnowledgeApiError('knowledge_error'))
      .mockResolvedValueOnce({ ok: true, total: 1, offset: 0, has_more: false, items: [match] })
    const container = await mount()
    await openTab('entries')
    const next = () => container.querySelector<HTMLButtonElement>('.console-pager [data-pager="next"]')!
    next().click()
    await flush()
    expect(container.textContent).toContain('Second page')

    const input = searchField(container)
    input.value = 'matching'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    pressEnter(container)
    await flush()
    const expectedRequest = { query: 'matching', pack_id: '', limit: 20, offset: 0 }
    expect(api.entries).toHaveBeenLastCalledWith(expectedRequest)
    expect(container.textContent).toContain('Second page')

    if (action === 'refresh') await refresh()
    else next().click()
    await flush()
    expect(api.entries).toHaveBeenLastCalledWith(expectedRequest)
    expect(container.textContent).toContain('Matching entry')
  })

  it.each([
    { operation: 'new', outcome: 'active', staleFirst: false },
    { operation: 'append', outcome: 'active', staleFirst: false },
    { operation: 'restore', outcome: 'active', staleFirst: false },
    { operation: 'remove', outcome: 'active', staleFirst: false },
    { operation: 'new', outcome: 'failed', staleFirst: false },
    { operation: 'new', outcome: 'active', staleFirst: true },
  ] as const)('refreshes a fast source job after stale overview reads (%s)', async ({ operation, outcome, staleFirst }) => {
    vi.useFakeTimers()
    const targetId = operation === 'new' ? 'imp.source' : 'imp.test'
    const initial = operation === 'new' ? [] : [{ ...pack(), sources_managed: true, chunks_total: 0, vector_state: 'disabled', local_embedding: false }]
    api.packs.mockResolvedValue({ ok: true, packs: initial })
    let finishJobs!: (value: object) => void
    const admitted = { ok: true, pack_id: targetId, job_id: 'source-new', state: 'queued', entries_total: 1, chunks_total: 0 }
    const admit = async () => {
      // The mutation admits a job, then overview's packs/status reads still
      // see the old catalog while its parallel jobs read waits for completion.
      api.packJobs.mockReturnValueOnce(new Promise(resolve => { finishJobs = resolve }))
      return admitted
    }
    api.commitSource.mockImplementation(admit)
    api.restoreSource.mockImplementation(admit)
    api.removeSource.mockImplementation(admit)
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>)
    const container = await mount()
    await openTab('packs')
    const clickButton = async (text: string) => {
      const button = [...document.querySelectorAll<HTMLButtonElement>('button')].find(row => row.textContent?.trim() === text)
      expect(button, text).toBeTruthy()
      button!.click()
      await flush()
    }
    if (operation !== 'new') await openPack('documents')
    if (operation === 'new' || operation === 'append') {
      if (operation === 'new') await importFile()
      else {
        const input = document.querySelector<HTMLInputElement>('.knowledge-pack-drawer input[type="file"]')!
        Object.defineProperty(input, 'files', { value: [new File(['Source notes.'], 'source.txt')], configurable: true })
        input.dispatchEvent(new Event('change', { bubbles: true }))
        await flush()
      }
      await clickButton(enUS.knowledge.previewDocument)
      await clickButton(enUS.knowledge.sourceCommit)
    } else if (operation === 'restore') {
      await clickButton(enUS.knowledge.sourceHistory)
      await clickButton(enUS.knowledge.restoreSource)
    } else {
      document.querySelector<HTMLElement>('[data-testid="pack-drawer-remove-document"]')!.click()
      await flush()
    }
    expect(finishJobs).toBeTypeOf('function')
    const loadsBeforeCompletion = api.packs.mock.calls.length
    expect(container.textContent).not.toContain(`${operation} finished`)
    // No vectors or other running jobs can rescue this race with later polling.
    api.packs.mockResolvedValue({ ok: true, packs: outcome === 'active' ? [{ ...pack(false, targetId), source: { name: `${operation} finished` },
      chunks_total: 0, vector_state: 'disabled', local_embedding: false }] : initial })
    const terminal = { ...job(outcome), job_id: 'source-new', pack_id: targetId, kind: 'import_commit',
      reason: outcome === 'failed' ? 'source_confirmation_required' : '' }
    if (staleFirst) {
      finishJobs({ ok: true, jobs: [] })
      await flush()
      expect(container.querySelector('[data-job-id="source-new"]')?.textContent).toContain(enUS.knowledge.jobQueued)
      api.packJobs.mockResolvedValue({ ok: true, jobs: [terminal] })
      await vi.advanceTimersByTimeAsync(2_100)
    } else finishJobs({ ok: true, jobs: [terminal] })
    await flush()
    expect(api.packs.mock.calls.length).toBeGreaterThan(loadsBeforeCompletion)
    if (outcome === 'active') expect(container.textContent).toContain(`${operation} finished`)
    else {
      expect(container.textContent).not.toContain(`${operation} finished`)
      expect(document.body.textContent).toContain(enUS.knowledge.reasons.source_confirmation_required)
    }
  })

  it.each(['active', 'unchanged', 'failed', 'failed-with-empty-list'] as const)('does not invent queued work for a source response that is already %s', async result => {
    vi.useFakeTimers()
    const failed = result === 'failed' || result === 'failed-with-empty-list'
    api.commitSource.mockImplementation(async () => {
      if (result === 'failed') api.packJobs.mockRejectedValue(new KnowledgeApiError('knowledge_error'))
      // The empty-list variant is a stale successful snapshot, rather than
      // a rejected refresh; both must retain the admitted terminal reason.
      return { ok: true, pack_id: 'imp.source', state: failed ? 'failed' : 'active',
        ...(result === 'unchanged' ? { unchanged: true } : { job_id: 'source-terminal' }),
        reason: failed ? 'knowledge_stopping' : '' }
    })
    const container = await mount()
    await openTab('packs')
    await importFile()
    for (const label of [enUS.knowledge.previewDocument, enUS.knowledge.sourceCommit]) {
      const action = [...document.querySelectorAll<HTMLButtonElement>('button')].find(row => row.textContent?.trim() === label)!
      action.click()
      await flush()
    }
    expect(container.textContent).not.toContain(enUS.knowledge.jobQueued)
    if (failed) {
      expect(container.querySelector('[data-job-id="source-terminal"]')?.textContent).toContain(enUS.knowledge.reasons.knowledge_stopping)
    } else expect(container.querySelector('[data-job-id="source-terminal"]')).toBeNull()
    const loads = api.packJobs.mock.calls.length
    await vi.advanceTimersByTimeAsync(2_100)
    await flush()
    expect(api.packJobs).toHaveBeenCalledTimes(loads)
  })

  it('does not register or refresh a source admission after the manager unmounts', async () => {
    let finish!: (value: object) => void
    api.commitSource.mockReturnValue(new Promise(resolve => { finish = resolve }))
    await mount()
    await openTab('packs')
    await importFile()
    for (const label of [enUS.knowledge.previewDocument, enUS.knowledge.sourceCommit]) {
      const action = [...document.querySelectorAll<HTMLButtonElement>('button')].find(row => row.textContent?.trim() === label)!
      action.click()
      await flush()
    }
    expect(api.commitSource).toHaveBeenCalledTimes(1)
    const calls = [api.packs.mock.calls.length, api.packJobs.mock.calls.length]
    cleanup?.()
    cleanup = undefined
    finish({ ok: true, pack_id: 'imp.source', job_id: 'late-admission', state: 'queued' })
    await flush()
    expect([api.packs.mock.calls.length, api.packJobs.mock.calls.length]).toEqual(calls)
  })

  it.each([['pack_import', enUS.knowledge.cancelJob, 'Cancel importing fixture-pack?'], ['pack_export', words.packs.cancelExport, 'Cancel exporting fixture-pack?']] as const)(
    'asks about what is being cancelled in its own words (%s)', async (kind, label, question) => {
    api.packJobs.mockResolvedValue({ ok: true, jobs: [{ ...job('building'), kind }] })
    api.cancelPackJob.mockResolvedValue({ ok: true })
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>)
    const container = await mount('packs')
    const cancel = container.querySelector<HTMLButtonElement>('[data-job-id="job-1"] button')!
    expect(cancel.textContent?.trim()).toBe(label)
    cancel.click()
    await flush()
    expect(confirm).toHaveBeenCalledExactlyOnceWith(question, enUS.common.warning, expect.objectContaining({ confirmButtonText: label }))
    expect(api.cancelPackJob).toHaveBeenCalledWith({ job_id: 'job-1' })
  })

  it('offers frozen retry only for failed or cancelled jobs, never a waiting job', async () => {
    api.packJobs.mockResolvedValue({ ok: true, jobs: [
      { ...job('failed'), reason: 'process_interrupted' },
      { ...job('cancelled'), job_id: 'cancelled-1' },
      { ...job('building'), job_id: 'busy-1', reason: 'knowledge_busy' },
      { ...job('queued'), job_id: 'queued-1' },
    ] })
    api.retryPackJob.mockResolvedValue({ ok: true, job_id: 'retry-1', state: 'queued' })
    const container = await mount()
    await openTab('packs')
    const retry = (id: string) => [...container.querySelectorAll<HTMLButtonElement>(`[data-job-id="${id}"] button`)]
      .find(button => button.textContent?.trim() === 'Retry task')
    expect(retry('job-1')).toBeTruthy()
    expect(retry('cancelled-1')).toBeTruthy()
    expect(retry('busy-1')).toBeUndefined()
    expect(retry('queued-1')).toBeUndefined()
    retry('job-1')!.click()
    await flush()
    expect(api.retryPackJob).toHaveBeenCalledWith({ job_id: 'job-1' })
    expect(api.retryPackJob).toHaveBeenCalledTimes(1)
    retry('cancelled-1')!.click()
    await flush()
    expect(api.retryPackJob).toHaveBeenLastCalledWith({ job_id: 'cancelled-1' })
  })

  it.each([
    { action: 'retry', listFails: false },
    { action: 'retry', listFails: true },
    { action: 'discard', listFails: false },
  ])('shows the original ZIP recovered during $action when listFails=$listFails', async ({ action, listFails }) => {
    const failed = { ...job('failed'), kind: 'pack_export', reason: 'process_interrupted' }
    const digest = 'f'.repeat(64)
    const recovered: KnowledgePackJob = {
      ...job('active'), kind: 'pack_export',
      result: { artifact_id: digest, sha256: digest, name: 'Recovered archive', filename: 'recovered.neko-knowledge.zip',
        pack_id: 'fixture-pack', version: 'auto-job-1', format_version: 2, bytes: 1024 },
    }
    api.packJobs.mockResolvedValue({ ok: true, jobs: [failed] })
    const request = action === 'retry' ? api.retryPackJob : api.discardPackJob
    request.mockImplementationOnce(async () => {
      if (listFails) api.packJobs.mockRejectedValueOnce(new KnowledgeApiError('knowledge_timeout'))
      else api.packJobs.mockResolvedValue({ ok: true, jobs: [recovered] })
      if (action === 'discard') throw new KnowledgeApiError()
      return { ok: true, ...recovered }
    })
    const container = await mount()
    await openTab('packs')
    const label = action === 'retry' ? enUS.knowledge.retryJob : enUS.knowledge.discardJob
    const button = [...container.querySelectorAll<HTMLButtonElement>('[data-job-id="job-1"] button')]
      .find(button => button.textContent?.trim() === label)!
    button.click()
    await flush()
    expect(request).toHaveBeenCalledWith({ job_id: 'job-1' })
    expect(container.querySelector('[data-testid="knowledge-unfinished-jobs"]')).toBeNull()
    expect(container.querySelector('.artifact-name')?.textContent).toBe('Recovered archive')
  })

  it('does not revive retry or discard actions from a stale post-retry polling snapshot', async () => {
    vi.useFakeTimers()
    api.packJobs.mockResolvedValue({ ok: true, jobs: [job('failed')] })
    api.retryPackJob.mockResolvedValue({ ok: true, job_id: 'retry-new', state: 'queued' })
    const container = await mount()
    await openTab('packs')
    container.querySelector<HTMLButtonElement>('[data-job-id="job-1"] button')!.click()
    await flush()
    expect(api.retryPackJob).toHaveBeenCalledTimes(1)
    expect(container.querySelector('[data-job-id="job-1"]')).toBeNull()
    const newTask = container.querySelector('[data-job-id="retry-new"]')
    expect(newTask).not.toBeNull()
    expect(newTask!.textContent).toContain(enUS.knowledge.jobQueued)
    expect(newTask!.querySelector('button')!.textContent).toContain(enUS.knowledge.cancelJob)
    expect(api.discardPackJob).not.toHaveBeenCalled()
    const beforePoll = api.packJobs.mock.calls.length
    await vi.advanceTimersByTimeAsync(2_100)
    await flush()
    expect(api.packJobs.mock.calls.length).toBeGreaterThan(beforePoll)
    expect(container.querySelector('[data-job-id="retry-new"]')).not.toBeNull()
  })

  it.each(['knowledge_stopping', undefined])('preserves the admitted retry reason through failed and stale refreshes (%s)', async reason => {
    vi.useFakeTimers()
    api.packJobs.mockResolvedValue({ ok: true, jobs: [
      { ...job('failed'), reason: 'process_interrupted' },
      { ...job('building'), job_id: 'other-running' },
    ] })
    api.retryPackJob.mockResolvedValue({ ok: true, job_id: 'retry-terminal', state: 'failed', ...(reason ? { reason } : {}) })
    const container = await mount()
    await openTab('packs')
    api.packJobs.mockRejectedValueOnce(new KnowledgeApiError('knowledge_error'))
    container.querySelector<HTMLButtonElement>('[data-job-id="job-1"] button')!.click()
    await flush()
    const text = () => container.querySelector('[data-job-id="retry-terminal"]')!.textContent!
    expect(text()).toContain(enUS.knowledge.jobFailed)
    expect(text()).not.toContain(enUS.knowledge.reasons.process_interrupted)
    if (reason) expect(text()).toContain(enUS.knowledge.reasons.knowledge_stopping)
    const callsBeforePoll = api.packJobs.mock.calls.length
    await vi.advanceTimersByTimeAsync(2_100)
    await flush()
    expect(api.packJobs.mock.calls.length).toBeGreaterThan(callsBeforePoll)
    expect(text()).not.toContain(enUS.knowledge.reasons.process_interrupted)
    if (reason) expect(text()).toContain(enUS.knowledge.reasons.knowledge_stopping)
  })

  it('hands a retry over to the server snapshot after polling confirms its identity', async () => {
    vi.useFakeTimers()
    api.packJobs.mockResolvedValue({ ok: true, jobs: [job('failed')] })
    api.retryPackJob.mockResolvedValue({ ok: true, job_id: 'retry-new', state: 'queued' })
    const container = await mount()
    await openTab('packs')
    container.querySelector<HTMLButtonElement>('[data-job-id="job-1"] button')!.click()
    await flush()
    api.packJobs.mockResolvedValue({ ok: true, jobs: [{ ...job('building'), job_id: 'retry-new' }] })
    await vi.advanceTimersByTimeAsync(2_100)
    await flush()
    expect(container.querySelector('[data-job-id="retry-new"]')!.textContent).toContain(enUS.knowledge.jobBuilding)
    api.packJobs.mockResolvedValue({ ok: true, jobs: [{ ...job('active'), job_id: 'retry-new' }] })
    await vi.advanceTimersByTimeAsync(2_100)
    await flush()
    expect(container.querySelector('[data-job-id="retry-new"]')).toBeNull()
    const afterCompletion = api.packJobs.mock.calls.length
    await vi.advanceTimersByTimeAsync(4_200)
    await flush()
    expect(api.packJobs.mock.calls.length).toBe(afterCompletion)
  })

  it.each([true, false])('keeps an unconfirmed retry row discarded only after server success (%s)', async succeeds => {
    let freezeNextList = false
    let finishList!: (value: unknown) => void
    const stale = { ok: true, jobs: [job('failed')] }
    api.packJobs.mockImplementation(() => {
      if (!freezeNextList) return Promise.resolve(stale)
      freezeNextList = false
      return new Promise(resolve => { finishList = resolve })
    })
    api.retryPackJob.mockImplementation(async () => {
      freezeNextList = true
      return { ok: true, job_id: 'retry-cancelled', state: 'cancelled' }
    })
    if (succeeds) api.discardPackJob.mockResolvedValue({ ok: true })
    else api.discardPackJob.mockRejectedValue(new KnowledgeApiError('knowledge_busy'))
    const container = await mount()
    await openTab('packs')
    container.querySelector<HTMLButtonElement>('[data-job-id="job-1"] button')!.click()
    await flush()
    expect(finishList).toBeTypeOf('function')
    const retryRow = () => container.querySelector('[data-job-id="retry-cancelled"]')
    expect(retryRow()).not.toBeNull()
    const discard = [...retryRow()!.querySelectorAll<HTMLButtonElement>('button')]
      .find(button => button.textContent?.trim() === enUS.knowledge.discardJob)!
    discard.click()
    await flush()
    expect(api.discardPackJob).toHaveBeenCalledWith({ job_id: 'retry-cancelled' })
    expect(Boolean(retryRow())).toBe(!succeeds)
    // Neither the in-flight snapshot nor a later refresh may revive a successful discard.
    finishList(stale)
    await flush()
    await refresh()
    expect(Boolean(retryRow())).toBe(!succeeds)
  })

  it('keeps a failed retry available for another attempt', async () => {
    api.packJobs.mockResolvedValue({ ok: true, jobs: [job('failed')] })
    api.retryPackJob.mockRejectedValue(new KnowledgeApiError('knowledge_busy'))
    const container = await mount()
    await openTab('packs')
    const retry = container.querySelector<HTMLButtonElement>('[data-job-id="job-1"] button')!
    retry.click()
    await flush()
    expect(retry.disabled).toBe(false)
  })

  it.each(['failed', 'cancelled'] as const)('keeps an unchanged %s retry visible and discardable', async state => {
    api.packJobs.mockResolvedValue({ ok: true, jobs: [job(state)] })
    api.retryPackJob.mockResolvedValue({ ok: true, unchanged: true, pack_id: 'fixture-pack' })
    api.discardPackJob.mockResolvedValue({ ok: true })
    const container = await mount()
    await openTab('packs')
    container.querySelector<HTMLButtonElement>('[data-job-id="job-1"] button')!.click()
    await flush()
    // No replacement job took ownership of this retained failure or its input.
    const row = container.querySelector('[data-job-id="job-1"]')
    expect(row).not.toBeNull()
    expect(document.body.textContent).toContain(enUS.knowledge.importUnchanged.replace('{name}', 'fixture-pack'))
    const discard = [...row!.querySelectorAll<HTMLButtonElement>('button')]
      .find(button => button.textContent?.trim() === enUS.knowledge.discardJob)!
    expect(discard.disabled).toBe(false)
    discard.click()
    await flush()
    expect(api.discardPackJob).toHaveBeenCalledExactlyOnceWith({ job_id: 'job-1' })
    expect(container.querySelector('[data-job-id="job-1"]')).toBeNull()
  })

  it('posts the global switch and reflects the saved value', async () => {
    const container = await mount()
    const toggle = container.querySelector<HTMLElement>('[data-testid="knowledge-global-switch"]')
    expect(toggle).toBeTruthy()

    toggle!.click()
    await flush()

    expect(api.setEnabled).toHaveBeenCalledWith(false)
  })

  it('shows the error code when the service is unavailable', async () => {
    api.status.mockResolvedValue({
      ok: true,
      ready: false,
      enabled: true,
      tool_available: false,
      status: { state: 'unavailable', error_code: 'registry_invalid', embedding: { state: 'disabled', model_id: null } },
    })
    api.packs.mockRejectedValue(new KnowledgeApiError('knowledge_unavailable'))
    const container = await mount()

    expect(container.querySelector('[data-testid="knowledge-state"]')?.textContent).toContain(enUS.knowledge.unavailableHint)
    expect(container.textContent).toContain('The pack registry file is damaged or unreadable.')
  })

  it.each([
    { globalEnabled: true, requested: false, saved: false },
    { globalEnabled: false, requested: true, saved: true },
    { globalEnabled: true, requested: true, saved: false },
  ])('keeps the saved pack toggle independent of global availability after a failed refresh (%s)', async ({ globalEnabled, requested, saved }) => {
    let acknowledge!: (value: Awaited<ReturnType<typeof ElMessageBox.confirm>>) => void
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockReturnValue(new Promise(resolve => { acknowledge = resolve }))
    api.status.mockResolvedValue(readyStatus(globalEnabled))
    api.packs.mockResolvedValue({ ok: true, packs: [pack(!requested)] })
    api.setPackEnabled.mockResolvedValue({ ok: true, pack_id: 'imp.test', enabled: globalEnabled, pack_enabled: saved, policy_revision: { epoch: 'fixture-process', counter: 1 } })
    const container = await mount()
    await openTab('packs')
    expect(container.textContent).toContain(words.packs.own)
    const toggle = container.querySelector<HTMLElement>('[data-testid="pack-enabled-imp.test"]')!
    expect(toggle.querySelector('input')!.getAttribute('aria-checked')).toBe(String(!requested))
    const initialPackLoads = api.packs.mock.calls.length
    api.packs.mockRejectedValue(new KnowledgeApiError('knowledge_error'))
    toggle.click()
    await flush()
    if (requested) {
      expect(confirm).toHaveBeenCalledWith(enUS.knowledge.cloudDisclosure, enUS.common.warning, { type: 'warning' })
      expect(api.setPackEnabled).not.toHaveBeenCalled()
      acknowledge('confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>)
    } else {
      expect(confirm).not.toHaveBeenCalled()
    }
    await flush()
    expect(api.setPackEnabled).toHaveBeenCalledExactlyOnceWith({
      pack_id: 'imp.test', enabled: requested, ...(requested ? { expected_pack_sha256: 'a'.repeat(64) } : {}),
    })
    expect(api.packs).toHaveBeenCalledTimes(initialPackLoads + 1)
    // A failed refresh leaves this response as the visible source of truth.
    expect(toggle.querySelector('input')!.getAttribute('aria-checked')).toBe(String(saved))
    expect(api.setPackAutoContext).not.toHaveBeenCalled()
    expect(api.setPackIndexPolicy).not.toHaveBeenCalled()
    await openTab('overview')
    expect(container.querySelector('[data-testid="knowledge-global-switch"] input')!.getAttribute('aria-checked')).toBe(String(globalEnabled))
  })

  it('updates the current pack row and open drawer when a refresh replaces the saving row', async () => {
    let finish!: (value: object) => void
    api.setPackEnabled.mockReturnValue(new Promise(resolve => { finish = resolve }))
    api.packs.mockResolvedValue({ ok: true, packs: [pack(true)] })
    const container = await mount()
    await openTab('packs')
    container.querySelector<HTMLElement>('[data-testid="pack-enabled-imp.test"]')!.click()
    await flush()
    const initialLoads = api.packs.mock.calls.length
    // This real refresh installs a new row object while the save is pending.
    api.packs.mockResolvedValue({ ok: true, packs: [pack(true)] })
    await refresh()
    expect(api.packs.mock.calls.length).toBeGreaterThan(initialLoads)
    await openPack()
    expect(document.querySelector('[data-testid="pack-summary-state"]')!.textContent).toBe(enUS.knowledge.packEnabled)
    api.packs.mockRejectedValue(new KnowledgeApiError('knowledge_error'))
    finish({ ok: true, pack_id: 'imp.test', enabled: true, pack_enabled: false, policy_revision: { epoch: 'fixture-process', counter: 1 } })
    await flush()
    expect(container.querySelector<HTMLInputElement>('[data-testid="pack-enabled-imp.test"] input')!.getAttribute('aria-checked')).toBe('false')
    expect(document.querySelector('[data-testid="pack-summary-state"]')!.textContent).toBe(words.pack.notUsed)
  })

  it.each([true, false])('does not restore a missing pack or change another row after a save (%s)', async showOther => {
    let finish!: (value: object) => void
    api.setPackEnabled.mockReturnValue(new Promise(resolve => { finish = resolve }))
    api.packs.mockResolvedValue({ ok: true, packs: [pack(true)] })
    const container = await mount()
    await openTab('packs')
    container.querySelector<HTMLElement>('[data-testid="pack-enabled-imp.test"]')!.click()
    await flush()
    api.packs.mockResolvedValue({ ok: true, packs: showOther ? [pack(true, 'other-pack')] : [] })
    await refresh()
    expect(container.querySelector('[data-testid="pack-enabled-imp.test"]')).toBeNull()
    api.packs.mockRejectedValue(new KnowledgeApiError('knowledge_error'))
    finish({ ok: true, pack_id: 'imp.test', enabled: true, pack_enabled: false, policy_revision: { epoch: 'fixture-process', counter: 1 } })
    await flush()
    expect(container.querySelector('[data-testid="pack-enabled-imp.test"]')).toBeNull()
    if (showOther) expect(container.querySelector<HTMLInputElement>('[data-testid="pack-enabled-other-pack"] input')!.getAttribute('aria-checked')).toBe('true')
  })

  it('binds enabling to the confirmed body and requires a fresh confirmation after replacement', async () => {
    const oldDigest = 'a'.repeat(64), newDigest = 'b'.repeat(64)
    let acknowledge!: (value: Awaited<ReturnType<typeof ElMessageBox.confirm>>) => void
    const confirm = vi.spyOn(ElMessageBox, 'confirm')
      .mockReturnValueOnce(new Promise(resolve => { acknowledge = resolve }))
      .mockResolvedValue('confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>)
    api.packs.mockResolvedValue({ ok: true, packs: [pack(false, 'imp.test', oldDigest)] })
    api.setPackEnabled.mockImplementation(async data => {
      if (data.expected_pack_sha256 !== newDigest) throw new KnowledgeApiError('pack_content_changed')
      return { ok: true, pack_id: 'imp.test', enabled: true, pack_enabled: true, policy_revision: { epoch: 'fixture-process', counter: 1 } }
    })
    const container = await mount()
    await openTab('packs')
    const toggle = () => container.querySelector<HTMLElement>('[data-testid="pack-enabled-imp.test"]')!
    toggle().click()
    await flush()
    expect(confirm).toHaveBeenCalledTimes(1)
    expect(api.setPackEnabled).not.toHaveBeenCalled()
    // Another window replaces the same ID while the original confirmation is open.
    api.packs.mockResolvedValue({ ok: true, packs: [pack(false, 'imp.test', newDigest)] })
    await refresh()
    const loadsBeforeRejection = api.packs.mock.calls.length
    acknowledge('confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>)
    await flush()
    expect(api.setPackEnabled).toHaveBeenCalledExactlyOnceWith({ pack_id: 'imp.test', enabled: true, expected_pack_sha256: oldDigest })
    expect(api.packs.mock.calls.length).toBeGreaterThan(loadsBeforeRejection)
    expect(toggle().querySelector('input')!.getAttribute('aria-checked')).toBe('false')
    expect(document.body.textContent).toContain(enUS.knowledge.reasons.pack_content_changed)
    expect(confirm).toHaveBeenCalledTimes(1)
    // Loading the new body never enables it automatically: the user must click and confirm again.
    toggle().click()
    await flush()
    expect(confirm).toHaveBeenCalledTimes(2)
    expect(api.setPackEnabled).toHaveBeenLastCalledWith({ pack_id: 'imp.test', enabled: true, expected_pack_sha256: newDigest })
    expect(toggle().querySelector('input')!.getAttribute('aria-checked')).toBe('true')
  })

  it.each([true, false])('applies a delayed enable only to the same displayed body (%s)', async sameBody => {
    let finish!: (value: object) => void
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>)
    api.setPackEnabled.mockReturnValue(new Promise(resolve => { finish = resolve }))
    api.packs.mockResolvedValue({ ok: true, packs: [pack()] })
    const container = await mount()
    await openTab('packs')
    container.querySelector<HTMLElement>('[data-testid="pack-enabled-imp.test"]')!.click()
    await flush()
    api.packs.mockResolvedValue({ ok: true, packs: [pack(false, 'imp.test', (sameBody ? 'a' : 'b').repeat(64))] })
    await refresh()
    api.packs.mockRejectedValue(new KnowledgeApiError('knowledge_error'))
    finish({ ok: true, pack_id: 'imp.test', enabled: false, pack_enabled: true, policy_revision: { epoch: 'fixture-process', counter: 1 } })
    await flush()
    expect(container.querySelector<HTMLInputElement>('[data-testid="pack-enabled-imp.test"] input')!.getAttribute('aria-checked')).toBe(String(sameBody))
  })

  it.each([true, false])('applies a delayed disable only to the same displayed body (%s)', async sameBody => {
    let finish!: (value: object) => void
    const confirm = vi.spyOn(ElMessageBox, 'confirm')
    api.setPackEnabled.mockReturnValue(new Promise(resolve => { finish = resolve }))
    api.packs.mockResolvedValue({ ok: true, packs: [pack(true)] })
    const container = await mount()
    await openTab('packs')
    container.querySelector<HTMLElement>('[data-testid="pack-enabled-imp.test"]')!.click()
    await flush()
    expect(api.setPackEnabled).toHaveBeenCalledExactlyOnceWith({ pack_id: 'imp.test', enabled: false })
    expect(confirm).not.toHaveBeenCalled()
    // Another window can install and enable a new body before the old disable
    // response arrives. A failed follow-up refresh must not hide its active state.
    api.packs.mockResolvedValue({ ok: true, packs: [pack(true, 'imp.test', (sameBody ? 'a' : 'b').repeat(64))] })
    await refresh()
    await openPack()
    api.packs.mockRejectedValue(new KnowledgeApiError('knowledge_error'))
    finish({ ok: true, pack_id: 'imp.test', enabled: true, pack_enabled: false, policy_revision: { epoch: 'fixture-process', counter: 1 } })
    await flush()
    expect(container.querySelector<HTMLInputElement>('[data-testid="pack-enabled-imp.test"] input')!.getAttribute('aria-checked')).toBe(String(!sameBody))
    expect(document.querySelector('[data-testid="pack-summary-state"]')!.textContent)
      .toBe(sameBody ? words.pack.notUsed : enUS.knowledge.packEnabled)
  })

  it.each([
    { requested: true, counter: 0, epoch: 'fixture-process' },
    { requested: false, counter: 0, epoch: 'fixture-process' },
    { requested: true, counter: 1, epoch: 'fixture-process' },
    { requested: false, counter: 1, epoch: 'fixture-process' },
    { requested: true, counter: 2, epoch: 'fixture-process' },
    { requested: false, counter: 2, epoch: 'fixture-process' },
    { requested: true, counter: 0, epoch: 'restarted-process' },
    { requested: false, counter: 0, epoch: 'restarted-process' },
  ])('keeps the newer observed policy for the same body (%s)', async ({ requested, counter, epoch }) => {
    let finish!: (value: object) => void
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>)
    api.setPackEnabled.mockReturnValue(new Promise(resolve => { finish = resolve }))
    api.packs.mockResolvedValue({ ok: true, packs: [pack(!requested)] })
    const container = await mount()
    await openTab('packs')
    container.querySelector<HTMLElement>('[data-testid="pack-enabled-imp.test"]')!.click()
    await flush()
    // The same body can acquire a newer policy while the save response waits.
    // Timestamps intentionally do not distinguish any of these snapshots.
    api.packs.mockResolvedValue({ ok: true, packs: [{ ...pack(!requested), policy_revision: { epoch, counter } }] })
    await refresh()
    await openPack()
    api.packs.mockRejectedValue(new KnowledgeApiError('knowledge_error'))
    finish({ ok: true, pack_id: 'imp.test', pack_enabled: requested, policy_revision: { epoch: 'fixture-process', counter: 1 } })
    await flush()
    const expected = epoch === 'fixture-process' && counter <= 1 ? requested : !requested
    expect(container.querySelector<HTMLInputElement>('[data-testid="pack-enabled-imp.test"] input')!.getAttribute('aria-checked')).toBe(String(expected))
    expect(document.querySelector('[data-testid="pack-summary-state"]')!.textContent)
      .toBe(expected ? enUS.knowledge.packEnabled : words.pack.notUsed)
  })

  it('reloads without enabling when a pack has no content identity', async () => {
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>)
    api.packs.mockResolvedValue({ ok: true, packs: [{ ...pack(), pack_sha256: undefined }] })
    api.setPackEnabled.mockResolvedValue({ ok: true, pack_enabled: true })
    const container = await mount()
    await openTab('packs')
    const loads = api.packs.mock.calls.length
    container.querySelector<HTMLElement>('[data-testid="pack-enabled-imp.test"]')!.click()
    await flush()
    expect(confirm).not.toHaveBeenCalled()
    expect(api.setPackEnabled).not.toHaveBeenCalled()
    expect(api.packs.mock.calls.length).toBeGreaterThan(loads)
    expect(document.body.textContent).toContain(enUS.knowledge.reasons.pack_content_changed)
    expect(container.querySelector<HTMLInputElement>('[data-testid="pack-enabled-imp.test"] input')!.getAttribute('aria-checked')).toBe('false')
  })

  it('does not enable a pack after the disclosure confirmation is cancelled', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    api.packs.mockResolvedValue({ ok: true, packs: [pack()] })
    const container = await mount()
    await openTab('packs')
    container.querySelector<HTMLElement>('[data-testid="pack-enabled-imp.test"]')!.click()
    await flush()
    expect(api.setPackEnabled).not.toHaveBeenCalled()
    expect(container.querySelector<HTMLInputElement>('[data-testid="pack-enabled-imp.test"] input')!.getAttribute('aria-checked')).toBe('false')
  })
})

describe('KnowledgeManager under the console’s head', () => {
  it('says in the head how many entries are in use, and nothing while there are none or it is off', async () => {
    api.packs.mockResolvedValue({ ok: true, packs: [
      { ...pack(true, 'a'), entries: 40, disabled_entries: 4 }, { ...pack(true, 'b'), entries: 8 }, { ...pack(false, 'c'), entries: 100 },
    ] })
    await mount()
    expect(headLine.value).toBe('She has 44 entries to look up')
    api.status.mockResolvedValue(readyStatus(false))
    await refresh()
    expect(headLine.value).toBeNull()
    api.status.mockResolvedValue(readyStatus())
    api.packs.mockResolvedValue({ ok: true, packs: [] })
    await refresh()
    expect(headLine.value).toBeNull()
  })

  it('keeps the tab it is on while the head moves on to another entry', async () => {
    const container = await mount('packs')
    expect(container.querySelector('[data-tab-panel="packs"]')).toBeTruthy()
    tab.value = 'market'
    await flush()
    expect(container.querySelector('[data-tab-panel="packs"]')).toBeTruthy()
  })

  it.each(['entries', 'packs'] as const)('says on the %s that the knowledge base is still starting, not that there is nothing', async name => {
    api.status.mockResolvedValue({ ok: true, status: { state: 'starting', error_code: '', ready: false, enabled: false, tool_available: false } })
    api.packs.mockRejectedValue(new KnowledgeApiError('knowledge_starting'))
    api.entries.mockRejectedValue(new KnowledgeApiError('knowledge_starting'))
    const container = await mount(name)
    expect(container.querySelector('[data-testid="knowledge-not-ready"]')?.textContent).toContain(enUS.knowledge.startingHint)
    expect(container.textContent).not.toContain(words.packs.empty)
    expect(container.textContent).not.toContain(words.entries.empty)
  })

  it('does not take packs it could not read for none at all', async () => {
    api.packs.mockRejectedValue(new KnowledgeApiError('knowledge_error'))
    const container = await mount('packs')
    expect(container.textContent).not.toContain(words.packs.empty)
    const failed = container.querySelector('[data-testid="knowledge-load-failed"]')!
    api.packs.mockResolvedValue({ ok: true, packs: [] })
    failed.querySelector('button')!.click()
    await flush()
    expect(container.querySelector('[data-testid="knowledge-load-failed"]')).toBeNull()
    expect(container.textContent).toContain(words.packs.empty)
    await openTab('overview')
    expect(container.querySelector('[data-testid="knowledge-empty"]')).toBeTruthy()
  })

  it('closes a pack’s drawer once the pack is gone, not while the list cannot be read', async () => {
    api.packs.mockResolvedValue({ ok: true, packs: [pack(true)] })
    await mount('packs')
    await openPack()
    const open = () => document.querySelector('.knowledge-pack-drawer')!.classList.contains('open')
    expect(open()).toBe(true)
    api.packs.mockRejectedValueOnce(new KnowledgeApiError('knowledge_starting'))
    await refresh()
    expect(open()).toBe(true)
    await refresh()
    expect(document.querySelector('.knowledge-pack-drawer .console-drawer__title')?.textContent).toBe('My notes')
    api.packs.mockResolvedValue({ ok: true, packs: [] })
    await refresh()
    expect(open()).toBe(false)
  })

  it('counts no packs before they were read', async () => {
    api.status.mockResolvedValue({ ...readyStatus(), status: { ...readyStatus().status, packs: 4 } })
    let finish!: (value: object) => void
    api.packs.mockReturnValue(new Promise(resolve => { finish = resolve }))
    const container = await mount()
    const value = (id: string) => container.querySelector(`[data-number="${id}"] .knowledge-numbers__value`)?.textContent
    expect([value('packs'), value('off')]).toEqual(['—', '—'])
    finish({ ok: true, packs: [pack(false)] })
    await flush()
    expect([value('packs'), value('off')]).toEqual(['1', '1'])
  })

  it('goes to the top of a page turned to, not after one that could not be read', async () => {
    const row = { pack_id: 'imp.test', title: 'Row', disabled: false, material_type: 'knowledge' }
    const page = (offset: number) => ({ ok: true, total: 41, offset, has_more: true, items: [{ ...row, title: `Row ${offset}` }] })
    api.entries.mockResolvedValueOnce(page(0)).mockResolvedValueOnce(page(20))
      .mockRejectedValueOnce(new KnowledgeApiError('knowledge_error')).mockResolvedValueOnce(page(0))
    const container = await mount('entries')
    container.classList.add('app-main')
    const scrollTo = vi.fn()
    Object.assign(container, { scrollTo })
    container.querySelector<HTMLElement>('.knowledge-entries__tools')!.getBoundingClientRect = () => ({ top: -500 }) as DOMRect
    const next = async () => { container.querySelector<HTMLButtonElement>('[data-pager="next"]')!.click(); await flush() }
    await next()
    expect(container.textContent).toContain('Row 20')
    expect(scrollTo).toHaveBeenCalledTimes(1)
    await next()
    pressEnter(container)
    await flush()
    expect(container.textContent).toContain('Row 0')
    expect(scrollTo).toHaveBeenCalledTimes(1)
  })

  it('says how many packs of each kind there are once there are both', async () => {
    api.packs.mockResolvedValue({ ok: true, packs: [
      { ...pack(true, 'a'), entries: 30 }, { ...pack(true, 'b'), entries: 12 }, { ...pack(true, 'c'), entries: 7, effective_material_type: 'corpus' },
      { ...pack(false, 'gone'), retained: true },
    ] })
    const container = await mount()
    const packsNumber = container.querySelector('[data-number="packs"]')!
    expect(packsNumber.textContent).toContain('Knowledge 2 · Corpus 1')
    expect(packsNumber.getAttribute('title')).toBe('Knowledge: 2 packs · 42 entries, Corpus: 1 packs · 7 entries')
  })

  it('searches for what stands in the field after a pause, even when it stood there before', async () => {
    vi.useFakeTimers()
    const container = await mount('entries')
    const type = async (value: string) => {
      searchField(container).value = value
      searchField(container).dispatchEvent(new Event('input', { bubbles: true }))
      await flush()
    }
    await type('A')
    await vi.advanceTimersByTimeAsync(400)
    expect(api.entries.mock.calls.at(-1)![0]).toMatchObject({ query: 'A' })
    // The list is read again for something else (a job finished, the head's refresh) while B stands there.
    await type('B')
    await refresh()
    expect(api.entries.mock.calls.at(-1)![0]).toMatchObject({ query: 'B' })
    await type('A')
    await vi.advanceTimersByTimeAsync(400)
    expect(api.entries.mock.calls.at(-1)![0]).toMatchObject({ query: 'A' })
    // Emptied: at once.
    await type('')
    expect(api.entries.mock.calls.at(-1)![0]).toMatchObject({ query: '' })
    const calls = api.entries.mock.calls.length
    await vi.advanceTimersByTimeAsync(1_000)
    expect(api.entries).toHaveBeenCalledTimes(calls)
  })

  it('leaves the way back from a page that has become empty, the search kept', async () => {
    const entry = { pack_id: 'imp.test', title: 'First page', disabled: false, material_type: 'knowledge' }
    api.entries.mockResolvedValueOnce({ ok: true, total: 21, offset: 0, has_more: true, items: [entry] })
      .mockResolvedValueOnce({ ok: true, total: 21, offset: 20, has_more: false, items: [{ ...entry, title: 'Second page' }] })
      // Made shorter in another window.
      .mockResolvedValueOnce({ ok: true, total: 15, offset: 20, has_more: false, items: [] })
      .mockResolvedValueOnce({ ok: true, total: 15, offset: 0, has_more: false, items: [entry] })
    const container = await mount('entries')
    container.querySelector<HTMLButtonElement>('[data-pager="next"]')!.click()
    await flush()
    await refresh()
    expect(container.textContent).not.toContain('Second page')
    container.querySelector<HTMLButtonElement>('[data-pager="prev"]')!.click()
    await flush()
    expect(api.entries.mock.calls.at(-1)![0]).toMatchObject({ offset: 0 })
    expect(container.textContent).toContain('First page')
  })

  it('loads the entries when opened straight on them', async () => {
    await mount('entries')
    expect(api.entries).toHaveBeenCalledExactlyOnceWith({ query: '', pack_id: '', limit: 20, offset: 0 })
  })

  it.each(['pack.json', 'pack.zip'])('imports a ready pack at once (%s), the head’s button busy meanwhile', async name => {
    let finish!: (value: object) => void
    api.importPack.mockReturnValue(new Promise(resolve => { finish = resolve }))
    await mount()
    await importFile(name)
    expect(api.importPack).toHaveBeenCalledTimes(1)
    expect(document.querySelector('.el-dialog')).toBeNull()
    expect(knowledgeView.importing).toBe(true)
    // A second file meanwhile is not taken.
    await importFile(name)
    expect(api.importPack).toHaveBeenCalledTimes(1)
    finish({ ok: true, pack_id: 'imp.new', job_id: 'import-1', state: 'queued' })
    await flush()
    expect(knowledgeView.importing).toBe(false)
  })

  it('has the import in the middle of the page while there is no pack, and not once there is one', async () => {
    const container = await mount()
    expect(container.querySelector('[data-testid="knowledge-empty"] input[type="file"]')).toBeTruthy()
    api.packs.mockResolvedValue({ ok: true, packs: [pack(true)] })
    await refresh()
    expect(container.querySelector('[data-testid="knowledge-empty"]')).toBeNull()
    expect(container.querySelector('[data-pack-id="imp.test"]')).toBeTruthy()
  })

  it('counts the packs that are installed: one removed but for its documents is listed, not counted', async () => {
    const status = readyStatus()
    api.status.mockResolvedValue({ ...status, status: { ...status.status, packs: 3, entries: 50, disabled_entries: 2 } })
    api.packs.mockResolvedValue({ ok: true, packs: [pack(true, 'a'), pack(false, 'b'),
      { ...pack(false, 'gone'), retained: true, effective_material_type: 'corpus' }] })
    const container = await mount()
    // What was removed is no kind of pack either: both that are left are knowledge.
    expect(container.querySelector('[data-number="packs"]')?.textContent).not.toContain(enUS.knowledge.typeKnowledge)
    const numbers = () => [...container.querySelectorAll('.knowledge-numbers__value')].map(value => value.textContent)
    expect(numbers()).toEqual(['50', '2', '1'])
    expect(container.querySelector('[data-number="entries"]')?.textContent).toContain('2 of them off')
    await openTab('packs')
    expect(container.querySelector('[data-testid="knowledge-pack-count"]')?.textContent).toBe('2 data packs, 1 on')
    expect(container.querySelectorAll('[data-pack-id]')).toHaveLength(3)
  })
})

describe('KnowledgeManager job polling', () => {
  it.each(['failed', 'cancelled'] as const)('uses export-specific notification for a %s export', async state => {
    vi.useFakeTimers()
    api.packJobs.mockResolvedValueOnce({ ok: true, jobs: [{ ...job('building'), kind: 'pack_export' }] })
      .mockResolvedValue({ ok: true, jobs: [{ ...job(state), kind: 'pack_export', reason: 'knowledge_error' }] })
    await mount()
    await vi.advanceTimersByTimeAsync(2_100)
    await flush()
    expect(document.body.textContent).toContain(state === 'failed' ? 'Export of fixture-pack failed:' : 'Export of fixture-pack was cancelled')
    expect(document.body.textContent).not.toContain(state === 'failed' ? 'failed to import' : 'Import of fixture-pack was cancelled')
  })
  it('polls while an import is active and stops after unmount', async () => {
    vi.useFakeTimers()
    api.packJobs.mockResolvedValue({ ok: true, jobs: [job('building')] })
    await mount()
    const callsAfterMount = api.packJobs.mock.calls.length

    await vi.advanceTimersByTimeAsync(2_100)
    await flush()
    expect(api.packJobs.mock.calls.length).toBeGreaterThan(callsAfterMount)

    cleanup?.()
    cleanup = undefined
    const callsAfterUnmount = api.packJobs.mock.calls.length
    await vi.advanceTimersByTimeAsync(10_000)
    expect(api.packJobs.mock.calls.length).toBe(callsAfterUnmount)
  })

  it('stops polling once no job is queued or building', async () => {
    vi.useFakeTimers()
    api.packJobs
      .mockResolvedValueOnce({ ok: true, jobs: [job('queued')] })
      .mockResolvedValue({ ok: true, jobs: [job('active')] })
    await mount()

    const packsAfterMount = api.packs.mock.calls.length
    await vi.advanceTimersByTimeAsync(2_100)
    await flush()
    const callsAfterFinish = api.packJobs.mock.calls.length
    // one reload from the poll itself, one more after the job finished
    expect(api.packs.mock.calls.length).toBe(packsAfterMount + 2)

    await vi.advanceTimersByTimeAsync(30_000)
    expect(api.packJobs.mock.calls.length).toBe(callsAfterFinish)
  })

  it('keeps polling a starting service on the catalog tab and loads it once ready', async () => {
    vi.useFakeTimers()
    const starting = {
      ok: true,
      ready: false,
      enabled: false,
      tool_available: false,
      status: { state: 'starting', error_code: '', ready: false, enabled: false, tool_available: false },
    }
    api.status.mockResolvedValue(starting)
    api.entries.mockRejectedValue(new KnowledgeApiError('knowledge_starting'))
    await mount()
    await openTab('entries')
    const entriesWhileStarting = api.entries.mock.calls.length

    api.status.mockResolvedValue(readyStatus())
    api.entries.mockResolvedValue({ ok: true, total: 0, offset: 0, limit: 50, has_more: false, items: [] })
    await vi.advanceTimersByTimeAsync(3_100)
    await flush()
    expect(api.entries.mock.calls.length).toBeGreaterThan(entriesWhileStarting)
  })

  it('says in the row at once that its entry was turned off, before the list is read again', async () => {
    const entry = {
      pack_id: 'fixture-pack', title: 'Kotatsu', terms: {}, tags: [], summary: '', content_preview: 'heated table', material_type: 'knowledge',
      source: { name: 'Fixture', homepage: '', license: '' }, disabled: false,
    }
    api.entries.mockResolvedValueOnce({ ok: true, total: 1, offset: 0, limit: 20, has_more: false, items: [entry] })
      .mockReturnValue(new Promise(() => {}))
    api.entry.mockResolvedValue({ ok: true, entry: { ...entry, content: 'A heated table.' } })
    api.setEntryDisabled.mockResolvedValue({ ok: true, disabled: true })
    const container = await mount('entries')
    const row = () => container.querySelector<HTMLElement>('[data-entry="Kotatsu"]')!
    expect(row().textContent).toContain(words.entries.on)
    row().click()
    await flush()
    document.querySelector<HTMLElement>('[data-testid="knowledge-entry-switch"]')!.click()
    await flush()
    expect(row().textContent).toContain(words.entries.off)
    api.entries.mockReset()
  })

  it('reloads the catalog after toggling an entry', async () => {
    const entry = {
      pack_id: 'fixture-pack', title: 'Kotatsu', terms: {}, tags: [], summary: '',
      content_preview: 'heated table', material_type: 'knowledge',
      source: { name: 'Fixture', homepage: '', license: '' }, disabled: false,
    }
    api.entries.mockResolvedValue({ ok: true, total: 1, offset: 0, limit: 50, has_more: false, items: [entry] })
    api.setEntryDisabled.mockResolvedValue({ ok: true, pack_id: 'fixture-pack', disabled: true, disabled_entries: 1 })
    const container = await mount()
    await openTab('entries')
    const before = api.entries.mock.calls.length
    api.entry.mockResolvedValue({ ok: true, entry: { ...entry, content: 'A heated table.' } })
    container.querySelector<HTMLElement>('[data-entry="Kotatsu"]')!.click()
    await flush()
    expect(document.querySelector('[data-testid="knowledge-entry-content"]')?.textContent).toBe('A heated table.')
    document.querySelector<HTMLElement>('[data-testid="knowledge-entry-switch"]')!.click()
    await flush()
    expect(api.setEntryDisabled).toHaveBeenCalledWith({ pack_id: 'fixture-pack', title: 'Kotatsu', disabled: true })
    expect(api.entries.mock.calls.length).toBeGreaterThan(before)
  })

  it.each([
    ['isComposing', { key: 'Process', keyCode: 229, isComposing: true }],
    ['keyCode 229 alone', { key: 'Enter', keyCode: 229 }],
  ])('does not search the catalog at the Enter that picks a word of an input method (%s)', async (_name, picking) => {
    const container = await mount()
    await openTab('entries')
    const search = searchField(container)
    expect(search).toBeTruthy()
    search!.value = '被炉'
    search!.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    const before = api.entries.mock.calls.length
    // Only the way down says a word is being picked; let go, it is an Enter like any other.
    search!.dispatchEvent(new KeyboardEvent('keydown', { ...picking, bubbles: true }))
    search!.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', keyCode: 13, bubbles: true }))
    await flush()
    expect(api.entries.mock.calls.length).toBe(before)
    // Enter once more, with no word left to pick: now it searches.
    search!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true }))
    search!.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', keyCode: 13, bubbles: true }))
    await flush()
    expect(api.entries.mock.calls.length).toBe(before + 1)
    expect(api.entries.mock.calls.at(-1)?.[0]).toMatchObject({ query: '被炉' })
  })

  it.each(['a', 'b'])('refreshes the open catalog only for a confirmed update first seen as active (installed: %s)', async installed => {
    vi.useFakeTimers()
    const row = { ...pack(), subscription: { provider: 'plugin-market', artifact_sha256: 'a' } }
    api.packs.mockResolvedValue({ packs: [row] })
    api.updates.mockResolvedValue({ items: [], running: { 'imp.test': 'b' } })
    api.updateProgress.mockResolvedValue({ running: {}, installed: { 'imp.test': installed }, failures: {} })
    api.packJobs.mockResolvedValueOnce({ jobs: [] }).mockResolvedValue({ jobs: [
      { ...job('active'), pack_id: row.pack_id, is_update: true },
    ] })
    const entry = { pack_id: row.pack_id, title: 'Old title', disabled: false, material_type: 'knowledge' }
    api.entries.mockResolvedValueOnce({ ok: true, total: 1, items: [entry] })
    const root = await mount('entries')
    expect(root.textContent).toContain(entry.title)
    const before = api.entries.mock.calls.length
    await vi.advanceTimersByTimeAsync(1300)
    if (installed === 'b') {
      expect(api.entries).toHaveBeenCalledTimes(before + 1)
      expect(root.textContent).not.toContain(entry.title)
    } else {
      expect(api.entries).toHaveBeenCalledTimes(before)
      expect(root.textContent).toContain(entry.title)
    }
  })

  it('reloads the open catalog when an import finishes', async () => {
    vi.useFakeTimers()
    api.packJobs
      .mockResolvedValueOnce({ ok: true, jobs: [job('building')] })
      .mockResolvedValue({ ok: true, jobs: [job('active')] })
    await mount()
    await openTab('entries')
    const before = api.entries.mock.calls.length
    await vi.advanceTimersByTimeAsync(2_100)
    await flush()
    expect(api.entries.mock.calls.length).toBeGreaterThan(before)
  })

  it('reloads the open catalog when a source change is already active on return', async () => {
    api.packs.mockResolvedValue({ ok: true, packs: [{ ...pack(), sources_managed: true }] })
    let finishRemoval!: (value: object) => void
    api.removeSource.mockReturnValue(new Promise(resolve => { finishRemoval = resolve }))
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>)
    await mount()
    await openTab('packs')
    await openPack('documents')
    document.querySelector<HTMLElement>('[data-testid="pack-drawer-remove-document"]')!.click()
    await flush()
    expect(api.removeSource).toHaveBeenCalledTimes(1)
    // The user moves to the catalog while the removal is still in flight and
    // reads the rows from before it.
    await openTab('entries')
    const before = api.entries.mock.calls.length
    finishRemoval({ ok: true, pack_id: 'imp.test', job_id: 'source-removed', state: 'active', entries_total: 0, chunks_total: 0 })
    await flush()
    expect(api.entries.mock.calls.length).toBeGreaterThan(before)
  })
})
