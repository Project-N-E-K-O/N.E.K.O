// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, markRaw, nextTick, reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'
import enUS from '@/i18n/locales/en-US'
import { MARKET_AUTH_CHANGED_EVENT } from '@/api/marketBridge'
import { KnowledgeApiError, type KnowledgePack, type KnowledgePackJob } from '@/api/knowledge'

const api = vi.hoisted(() => ({ sources: vi.fn(), sourceVersions: vi.fn(), restoreSource: vi.fn(), removeSource: vi.fn(), exportPack: vi.fn(), deleteExport: vi.fn(), artifact: vi.fn(), publicationTargets: vi.fn(), publish: vi.fn() }))
vi.mock('@/api/knowledge', async (original) => ({ ...(await original<typeof import('@/api/knowledge')>()), knowledgeApi: api }))
import { provideKnowledgeExports, useKnowledgeExports } from '@/composables/useKnowledgeExports'
import KnowledgeExportRows from './KnowledgeExportRows.vue'
import KnowledgePackDrawer from './KnowledgePackDrawer.vue'
import KnowledgePublishDialog from './KnowledgePublishDialog.vue'

const NativeMutationObserver = globalThis.MutationObserver
// Element Plus returns the action string at runtime but declares an input-data intersection.
const confirmAction = 'confirm' as Awaited<ReturnType<typeof ElMessageBox.confirm>>
let cleanup: (() => void) | undefined
async function flush() { for (let index = 0; index < 10; index++) { await Promise.resolve(); await nextTick() } }
async function flushDialogTransition() {
  // Vue applies v-show after its two animation frames; microtasks alone can
  // leave a closed dialog visibly present and hide a late-close regression.
  await flush()
  await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))
  await flush()
}
/** Buttons by what they say (an icon's button says it to a screen reader). */
function buttons(label: string) { return [...document.querySelectorAll<HTMLButtonElement>('button')].filter(row => (row.textContent?.trim() || row.getAttribute('aria-label')) === label) }
/** A section of the drawer. */
async function openSection(id: 'settings' | 'documents' | 'exports') {
  document.querySelector<HTMLElement>(`.knowledge-pack-drawer [data-tab="${id}"]`)!.click()
  await flush()
}

function mockMarketSession(authenticated: boolean, id = 1) {
  const fetch = vi.fn(async (path: string) => {
    const data = path === '/market/bridge-token' ? { bridge_token: 'test-bridge' }
      : path === '/market/oauth/status' ? { authenticated, user: { id }, market_web_url: 'https://market.test/', market_state: authenticated ? 'ready' : null }
      : path === '/market/oauth/account-summary' ? { authenticated, sources: {} }
      : path === '/market/oauth/start' ? { auth_url: 'https://example.test/authorize' } : {}
    return { ok: true, status: 200, json: async () => data }
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}

async function mount(jobs: KnowledgePackJob[] = [], extra: Partial<KnowledgePack> = {}, exportsOnly = false, section: 'settings' | 'documents' | 'exports' = 'exports') {
  const root = document.createElement('div')
  document.body.append(root)
  const pack = { pack_id: 'imp.test', source: { name: 'Notes', homepage: '', license: '' }, enabled: false,
    origin: 'imported', sources_managed: true, chunks_ready: 2, chunks_total: 2, export_ready: true, vector_state: 'complete', ...extra } as KnowledgePack
  // A fresh global history hydrates durable jobs without an installed pack.
  const state = reactive({ modelValue: true, pack: (exportsOnly ? null : pack) as KnowledgePack | null, jobs, exportsOnly, onUpdated: vi.fn(),
    onEnabled: vi.fn(), onIndexPolicy: vi.fn(), onAutoContext: vi.fn(), onMaterialType: vi.fn(), onRemovePack: vi.fn() })
  // As on the page: one instance of the exports, for the drawer's list, the packs tab's list of all of
  // them (only where a test asks for it) and the publication form.
  const AllExports = defineComponent({ setup: () => { const exports = useKnowledgeExports(); return () => h(KnowledgeExportRows, { jobs: exports.finished }) } })
  const app = createApp(defineComponent({
    setup() {
      provideKnowledgeExports({ jobs: () => state.jobs, packName: id => (state.pack?.pack_id === id ? state.pack.source?.name : undefined), updated: () => state.onUpdated() })
      return () => {
        const { exportsOnly: all, ...drawer } = state
        return [all ? h(AllExports) : h(KnowledgePackDrawer, { ...drawer }), h(KnowledgePublishDialog)]
      }
    },
  }))
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': enUS } }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await flush()
  if (!exportsOnly && section !== 'settings') await openSection(section)
  return state
}

beforeEach(() => {
  // With reduced motion one section gives way to the next at once.
  vi.stubGlobal('matchMedia', (media: string) => ({ media, matches: media.includes('reduce'), addEventListener() {}, removeEventListener() {} }))
  vi.clearAllMocks()
  mockMarketSession(true)
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) { super(callback); markRaw(this) }
  })
  api.sources.mockResolvedValue({ ok: true, sources: [{ doc_id: 'doc-1', name: 'Notes.txt', chars: 30, current_version: 2, versions_count: 2 }] })
  api.sourceVersions.mockResolvedValue({ ok: true, versions: [
    { version: 1, name: 'Notes.txt', chars: 20, sha256: 'old', created_at: '', current: false },
    { version: 2, name: 'Notes.txt', chars: 30, sha256: 'new', created_at: '', current: true },
  ] })
  api.restoreSource.mockResolvedValue({ ok: true, state: 'queued' })
  api.removeSource.mockResolvedValue({ ok: true })
  api.exportPack.mockResolvedValue({ ok: true, state: 'queued' })
  api.deleteExport.mockResolvedValue({ ok: true, artifact_retained: false })
  api.publicationTargets.mockResolvedValue({ items: [] })
  api.publish.mockResolvedValue({ ok: true, share: { id: 10 } })
})
afterEach(async () => {
  // ElMessage toasts outlive the app and auto-close after 3s; left alone, that
  // leave transition can fire after happy-dom is torn down and surface as an
  // unhandled `requestAnimationFrame is not defined` that fails the run.
  ElMessage.closeAll()
  await flushDialogTransition()
  cleanup?.(); cleanup = undefined; document.body.innerHTML = ''; vi.unstubAllGlobals(); vi.restoreAllMocks()
})

describe('pack documents, versions and publication', () => {
  it('loads retained v2 exports without an installed pack or source request', async () => {
    const jobs = ['imp.deleted', 'imp.other'].map((pack_id, index) => ({
      job_id: `retained-${index}`, pack_id, kind: 'pack_export', state: 'active',
      created_at: '2026-11-19T07:00:00Z', result: { artifact_id: String(index).repeat(64),
        name: `Retained ${index}`, format_version: 2, bytes: 1024 },
    } as KnowledgePackJob))
    // Retained legacy records are untrusted input outside the v2 API type.
    const retired = { ...jobs[0]!, job_id: 'retired', result: { ...jobs[0]!.result!, format_version: 1 } } as unknown as KnowledgePackJob
    await mount([...jobs,
      { ...jobs[0]!, job_id: 'pending', state: 'queued', result: undefined }, retired,
    ], {}, true)
    expect([...document.querySelectorAll('.artifact-name')].map(row => row.textContent)).toEqual(['Retained 0', 'Retained 1'])
    expect(buttons('Export data package')).toHaveLength(0)
    expect(api.sources).not.toHaveBeenCalled()
  })

  it('downloads a retained export without a pack using its frozen response name', async () => {
    const filename = 'Retained_2026-11-19_15-00-00.neko-knowledge.zip'
    api.artifact.mockResolvedValue({ blob: new Blob(['zip']), filename })
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:retained-export')
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function(this: HTMLAnchorElement) {
      expect(this.download).toBe(filename)
    })
    await mount([{ job_id: 'retained', pack_id: 'imp.deleted', kind: 'pack_export', state: 'active',
      result: { artifact_id: 'f'.repeat(64), format_version: 2, name: 'Retained' } } as KnowledgePackJob], {}, true)
    expect(buttons('Download')).toHaveLength(1)
    buttons('Download')[0]!.click()
    await flush()
    expect(api.artifact).toHaveBeenCalledWith('f'.repeat(64))
    expect(click).toHaveBeenCalledTimes(1)
  })

  it.each([true, false])('recovers the publication form after an automatic status retry (signed in: %s)', async authenticated => {
    const fetch = mockMarketSession(authenticated)
    fetch.mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ bridge_token: 'test-bridge' }) })
    fetch.mockResolvedValueOnce({ ok: false, status: 503, json: async () => ({}) })
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      await mount([{ job_id: 'export', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
        result: { artifact_id: 'a'.repeat(64), format_version: 2, name: 'My notes' } } as KnowledgePackJob])
      buttons('Publish to market')[0]!.click()
      await flush()
      const dialog = document.querySelector<HTMLElement>('.el-dialog')!
      expect(dialog.textContent).toContain(enUS.market.loginFailed)
      expect(buttons(enUS.common.refresh).at(-1)?.disabled).toBe(false)
      expect(dialog.querySelector('[data-testid="knowledge-publish-confirm"]')).toBeNull()

      await vi.advanceTimersByTimeAsync(5000)
      await flush()
      expect(fetch.mock.calls.filter(([path]) => path === '/market/oauth/status')).toHaveLength(2)
      expect(dialog.textContent).not.toContain(enUS.market.loginFailed)
      if (authenticated) {
        expect(dialog.querySelector('[data-testid="knowledge-publish-confirm"]')).not.toBeNull()
        expect(buttons('Publish to market').at(-1)!.disabled).toBe(true)
      } else {
        expect(buttons(enUS.knowledge.loginToMarket)).toHaveLength(1)
      }
      expect(api.publish).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it.each([false, true])('offers market login in the publication form (session expired on submit: %s)', async expired => {
    const fetch = mockMarketSession(expired)
    const popup = { opener: null, location: { href: '' }, closed: false, close: vi.fn() }
    vi.spyOn(window, 'open').mockReturnValue(popup as unknown as Window)
    await mount([{ job_id: 'export', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      result: { artifact_id: 'a'.repeat(64), format_version: 2, name: 'My notes' } } as KnowledgePackJob])
    buttons('Publish to market')[0]!.click()
    await flush()
    if (expired) {
      api.publish.mockRejectedValueOnce(new KnowledgeApiError('market_auth_required'))
      document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
      await flush()
      buttons('Publish to market').at(-1)!.click()
      await flush()
    }
    expect(document.querySelector('[data-testid="knowledge-publish-confirm"]')).toBeNull()
    buttons(enUS.knowledge.loginToMarket)[0]!.click()
    await flush()
    expect(fetch.mock.calls.some(([url]) => url === '/market/oauth/start')).toBe(true)
    expect(popup.location.href).toBe('https://example.test/authorize')
    expect(document.querySelector<HTMLInputElement>('.el-dialog input')!.value).toBe('My notes')
    expect(api.publish).toHaveBeenCalledTimes(expired ? 1 : 0)
  })

  it('unlocks a failed update when a different author opens the same export', async () => {
    api.publicationTargets.mockResolvedValueOnce({ items: [{ id: 27, title: 'Notes', revision: 4 }] })
      .mockResolvedValue({ items: [] })
    api.publish.mockRejectedValueOnce(new KnowledgeApiError('knowledge_timeout'))
    await mount([{ job_id: 'export', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      result: { artifact_id: 'a'.repeat(64), format_version: 2, name: 'Notes' } } as KnowledgePackJob])
    buttons('Publish to market')[0]!.click()
    await flush()
    document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
    await flush()
    buttons(enUS.knowledge.submitUpdate)[0]!.click()
    await flush()
    buttons('Cancel').at(-1)!.click()
    await flush()
    mockMarketSession(true, 2)
    buttons('Publish to market')[0]!.click()
    await flush()
    expect(document.querySelector<HTMLInputElement>('.el-dialog input')!.disabled).toBe(false)
    expect(buttons('Publish to market').at(-1)!.disabled).toBe(true)
    document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
    await flush()
    expect(buttons('Publish to market').at(-1)!.disabled).toBe(false)
  })

  it('opens the pending work in the market editor without submitting a file', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    api.publicationTargets.mockResolvedValue({ items: [{ id: 27, title: 'Notes', revision: 4, pending: true }] })
    await mount([{ job_id: 'export', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      result: { artifact_id: 'a'.repeat(64), format_version: 2, name: 'Notes' } } as KnowledgePackJob])
    buttons('Publish to market')[0]!.click()
    await flush()
    buttons(enUS.market.openMarket)[0]!.click()
    expect(open).toHaveBeenCalledWith('https://market.test/#/shares/27/edit?kind=knowledge', '_blank', 'noopener,noreferrer')
    expect(api.publish).not.toHaveBeenCalled()
  })

  it('ignores a cleared new-work title and unlocks a rejected update for correction', async () => {
    api.publicationTargets.mockResolvedValue({ items: [{ id: 27, title: 'Published title', revision: 4 }] })
    api.publish.mockRejectedValueOnce(new KnowledgeApiError('invalid_request'))
    await mount([{ job_id: 'export', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      result: { artifact_id: 'a'.repeat(64), format_version: 2, name: 'Notes' } } as KnowledgePackJob])
    buttons('Publish to market')[0]!.click()
    await flush()
    async function choose(label: string) {
      document.querySelector<HTMLElement>('.publish-form .el-select__wrapper')!.click()
      await flush()
      const options = document.querySelectorAll<HTMLElement>('.el-select-dropdown__item')
      ;[...options].find(option => option.textContent?.includes(label))!.click()
      await flush()
    }
    await choose(enUS.knowledge.newWork)
    const title = document.querySelector<HTMLInputElement>('.publish-form .el-input input')!
    title.value = ''
    title.dispatchEvent(new Event('input', { bubbles: true }))
    await choose('Published title')
    const submit = async () => {
      document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
      await flush()
      buttons(enUS.knowledge.submitUpdate)[0]!.click()
      await flush()
    }
    await submit()
    expect(api.publish.mock.calls[0]![0].title).toBe('Published title')
    const notes = document.querySelector<HTMLTextAreaElement>('.publish-form textarea')!
    expect(notes.disabled).toBe(false)
    notes.value = 'Corrected'
    notes.dispatchEvent(new Event('input', { bubbles: true }))
    await submit()
    expect(api.publish.mock.calls[1]![0].update.release_notes).toBe('Corrected')
    expect(api.publish.mock.calls[1]![0].client_request_id).not.toBe(api.publish.mock.calls[0]![0].client_request_id)
  })

  it('prevents duplicate new works while review is pending and still offers published targets', async () => {
    await mount([{ job_id: 'export', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      result: { artifact_id: 'a'.repeat(64), format_version: 2, name: 'Notes' } } as KnowledgePackJob])
    const open = async () => {
      buttons('Publish to market')[0]!.click()
      await flush()
    }
    await open()
    document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
    await flush()
    buttons('Publish to market').at(-1)!.click()
    await flush()
    await open()
    expect(document.querySelector('.publish-form')?.textContent).toContain(enUS.knowledge.publishSucceeded)
    expect(document.querySelector('[data-testid="knowledge-publish-confirm"]')).toBeNull()
    expect(api.publish).toHaveBeenCalledOnce()
    buttons('Cancel').at(-1)!.click()
    await flush()
    api.publicationTargets.mockResolvedValue({ items: [{ id: 10, title: 'Notes', revision: 1 }] })
    await open()
    expect(buttons(enUS.knowledge.submitUpdate)).toHaveLength(1)
    mockMarketSession(true, 2)
    api.publicationTargets.mockResolvedValue({ items: [] })
    window.dispatchEvent(new Event(MARKET_AUTH_CHANGED_EVENT))
    await flush()
    expect(document.querySelector('[data-testid="knowledge-publish-confirm"]')).not.toBeNull()
  })

  it('allows a fresh submission only after the market clears the previous one', async () => {
    await mount([{ job_id: 'export', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      result: { artifact_id: 'a'.repeat(64), format_version: 2, name: 'Notes' } } as KnowledgePackJob])
    const submit = async () => {
      document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
      await flush()
      buttons('Publish to market').at(-1)!.click()
      await flush()
    }
    buttons('Publish to market')[0]!.click()
    await flush()
    await submit()
    api.publicationTargets.mockResolvedValueOnce({ items: [], can_resubmit: true })
    buttons('Publish to market')[0]!.click()
    await flush()
    expect(api.publicationTargets.mock.calls.at(-1)![2]).toBe(10)
    expect(buttons('Publish to market').at(-1)!.disabled).toBe(true)
    await submit()
    expect(api.publish).toHaveBeenCalledTimes(2)
    expect(api.publish.mock.calls[1]![0].client_request_id).not.toBe(api.publish.mock.calls[0]![0].client_request_id)
  })

  it('selects the only matching published work and sends its revision', async () => {
    api.publicationTargets.mockResolvedValue({ items: [{ id: 27, title: 'Notes', revision: 4, release_number: 2 }] })
    await mount([{ job_id: 'export', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      result: { artifact_id: 'a'.repeat(64), format_version: 2, name: 'Notes' } } as KnowledgePackJob])
    buttons('Publish to market')[0]!.click()
    await flush()
    document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
    await flush()
    buttons(enUS.knowledge.submitUpdate)[0]!.click()
    await flush()
    expect(api.publish.mock.calls[0]![0].update).toEqual({ id: 27, revision: 4, release_notes: '' })
  })

  it('rechecks an open publication and clears consent after a market account change', async () => {
    await mount([{ job_id: 'export', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      result: { artifact_id: 'a'.repeat(64), format_version: 2, name: 'My notes' } } as KnowledgePackJob])
    buttons('Publish to market')[0]!.click()
    await flush()
    document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
    await flush()
    expect(buttons('Publish to market').at(-1)!.disabled).toBe(false)
    mockMarketSession(false)
    window.dispatchEvent(new Event(MARKET_AUTH_CHANGED_EVENT))
    await flush()
    expect(buttons(enUS.knowledge.loginToMarket)).toHaveLength(1)
    mockMarketSession(true)
    window.dispatchEvent(new Event(MARKET_AUTH_CHANGED_EVENT))
    await flush()
    expect(buttons('Publish to market').at(-1)!.disabled).toBe(true)
    expect(api.publish).not.toHaveBeenCalled()
  })

  it('keeps the new market session when a previous publication returns an authentication error', async () => {
    let rejectUpload!: (reason: KnowledgeApiError) => void
    api.publish.mockReturnValueOnce(new Promise((_, reject) => { rejectUpload = reject }))
    await mount([{ job_id: 'export', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      result: { artifact_id: 'a'.repeat(64), format_version: 2, name: 'My notes' } } as KnowledgePackJob])
    buttons('Publish to market')[0]!.click()
    await flush()
    document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
    await flush()
    buttons('Publish to market').at(-1)!.click()
    await flush()
    expect(api.publish).toHaveBeenCalledOnce()

    const newSession = mockMarketSession(true)
    window.dispatchEvent(new Event(MARKET_AUTH_CHANGED_EVENT))
    await flush()
    expect(newSession).toHaveBeenCalledWith('/market/oauth/status', expect.anything())
    rejectUpload(new KnowledgeApiError('market_auth_required'))
    await flush()

    expect(buttons(enUS.knowledge.loginToMarket)).toHaveLength(0)
    expect(document.querySelector('[data-testid="knowledge-publish-confirm"]')).not.toBeNull()
    expect(buttons('Publish to market').at(-1)!.disabled).toBe(true)
  })

  it.each([null, { pack_id: 'imp.other', source: { name: 'Other' }, sources_managed: true } as KnowledgePack])('does not delete a document after the confirmation target changes (%s)', async nextPack => {
    let confirm!: (value: Awaited<ReturnType<typeof ElMessageBox.confirm>>) => void
    vi.spyOn(ElMessageBox, 'confirm').mockReturnValue(new Promise(resolve => { confirm = resolve }))
    const state = await mount([], {}, false, 'documents')
    buttons('Remove')[0]!.click()
    await flush()
    state.pack = nextPack
    await flush()
    confirm(confirmAction)
    await flush()
    expect(api.removeSource).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain(enUS.knowledge.reasons.not_found)
  })

  it.each([false, true])('keeps a frozen publication request when switching artifacts and global mode (%s)', async exportsOnly => {
    api.publish.mockRejectedValue(new KnowledgeApiError('knowledge_timeout'))
    const state = await mount(['a', 'b'].map(id => ({ job_id: `export-${id}`, pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      result: { artifact_id: id.repeat(64), format_version: 2, name: `Artifact ${id}` } } as KnowledgePackJob)))
    buttons('Publish to market')[0]!.click()
    await flush()
    const title = document.querySelector<HTMLInputElement>('.el-dialog input')!
    title.value = 'Frozen A'
    title.dispatchEvent(new Event('input', { bubbles: true }))
    const description = document.querySelector<HTMLTextAreaElement>('.el-dialog textarea')!
    description.value = 'Original description'
    description.dispatchEvent(new Event('input', { bubbles: true }))
    document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
    await flush()
    buttons('Publish to market').at(-1)!.click()
    await flush()
    const original = api.publish.mock.calls[0]![0]
    buttons('Cancel').at(-1)!.click()
    await flush()
    if (exportsOnly) {
      state.pack = null
      state.exportsOnly = true
      await flush()
    }
    buttons('Publish to market')[1]!.click()
    await flush()
    buttons('Cancel').at(-1)!.click()
    await flush()
    buttons('Publish to market')[0]!.click()
    await flush()
    expect(document.querySelector<HTMLInputElement>('.el-dialog input')!.value).toBe('Frozen A')
    expect(document.querySelector<HTMLTextAreaElement>('.el-dialog textarea')!.value).toBe('Original description')
    expect(document.querySelector<HTMLInputElement>('.el-dialog input')!.disabled).toBe(true)
    expect(buttons('Publish to market').at(-1)!.disabled).toBe(true)
    document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
    await flush()
    buttons('Publish to market').at(-1)!.click()
    await flush()
    expect(api.publish.mock.calls[1]![0]).toEqual(original)
  })

  it('keeps the Unicode boundary of a default publication title', async () => {
    await mount([{ job_id: 'emoji', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      result: { artifact_id: 'a'.repeat(64), format_version: 2, name: 'a'.repeat(119) + '😺suffix' } } as KnowledgePackJob])
    buttons('Publish to market')[0]!.click()
    await flush()
    const title = document.querySelector<HTMLInputElement>('.el-dialog input')!.value
    expect(title).toBe('a'.repeat(119) + '😺')
    expect(() => encodeURIComponent(title)).not.toThrow()
  })
  it.each(['builtin', 'market', 'imported'] as const)('opens %s pack exports without requesting absent source provenance', async origin => {
    await mount([], { origin, sources_managed: false })
    expect(api.sources).not.toHaveBeenCalled()
    expect(document.querySelector('.knowledge-pack-drawer [data-tab="documents"]')).toBeNull()
    expect(buttons('Export data package')).toHaveLength(1)
    expect(document.querySelectorAll('.export-actions button')).toHaveLength(1)
    expect(buttons('Add document')).toHaveLength(0)
  })

  it('restores a historical document through the same pack without deleting versions', async () => {
    const response = { ok: true, pack_id: 'imp.test', job_id: 'restored-job', state: 'queued' }
    api.restoreSource.mockResolvedValue(response)
    const state = await mount([], {}, false, 'documents')
    expect(api.sources).toHaveBeenCalledWith('imp.test')
    buttons('Version history')[0]!.click()
    await flush()
    expect(api.sourceVersions).toHaveBeenCalledWith({ pack_id: 'imp.test', doc_id: 'doc-1' })
    const restore = buttons('Restore')
    expect(restore).toHaveLength(2)
    expect(restore[1]!.disabled).toBe(true)
    expect(document.querySelector('[data-testid="source-restore-privacy-confirm"]')).toBeNull()
    restore[0]!.click()
    await flush()
    expect(api.restoreSource).toHaveBeenCalledWith({ pack_id: 'imp.test', doc_id: 'doc-1', version: 1, enabled_confirmed: false })
    expect(state.onUpdated).toHaveBeenCalledExactlyOnceWith(response)
    await flushDialogTransition()
    expect(document.querySelector<HTMLElement>('.el-dialog')!.closest<HTMLElement>('.el-overlay')!.style.display).toBe('none')
  })

  it.each(['success', 'failure'])('keeps another document history open after a pending restore finishes with %s', async outcome => {
    let finish!: (result: object) => void
    let fail!: (error: unknown) => void
    api.restoreSource.mockReturnValueOnce(new Promise((resolve, reject) => { finish = resolve; fail = reject }))
    api.sources.mockResolvedValue({ ok: true, sources: [
      { doc_id: 'doc-1', name: 'Notes.txt', chars: 30, current_version: 2, versions_count: 2 },
      { doc_id: 'doc-2', name: 'Other.txt', chars: 40, current_version: 4, versions_count: 2 },
    ] })
    api.sourceVersions.mockImplementation(async ({ doc_id }) => ({ ok: true, versions: [
      { version: doc_id === 'doc-1' ? 1 : 3, name: doc_id === 'doc-1' ? 'Notes.txt' : 'Other.txt', chars: 20, sha256: 'old', created_at: '', current: false },
    ] }))
    const state = await mount([], {}, false, 'documents')
    buttons('Version history')[0]!.click()
    await flush()
    buttons('Restore')[0]!.click()
    await flush()
    expect(api.restoreSource).toHaveBeenCalledExactlyOnceWith({ pack_id: 'imp.test', doc_id: 'doc-1', version: 1, enabled_confirmed: false })
    // Navigate through the real dialog while the earlier API request is pending.
    document.querySelector<HTMLElement>('.el-dialog__headerbtn')!.click()
    await flushDialogTransition()
    buttons('Version history')[1]!.click()
    await flushDialogTransition()
    const dialog = document.querySelector<HTMLElement>('.el-dialog')!
    const overlay = dialog.closest<HTMLElement>('.el-overlay')!
    expect(overlay.style.display).not.toBe('none')
    expect(dialog.textContent).toContain('Other.txt')
    expect(api.sourceVersions).toHaveBeenLastCalledWith({ pack_id: 'imp.test', doc_id: 'doc-2' })
    expect(buttons('Restore')[0]!.disabled).toBe(true)
    if (outcome === 'success') finish({ ok: true, state: 'queued' })
    else fail(new KnowledgeApiError('operation_failed'))
    await flush()
    await flushDialogTransition()
    expect(overlay.style.display).not.toBe('none')
    expect(dialog.textContent).toContain('Other.txt')
    expect(dialog.textContent).not.toContain('Notes.txt')
    expect(buttons('Restore')[0]!.disabled).toBe(false)
    expect(api.sourceVersions).toHaveBeenCalledTimes(2)
    if (outcome === 'success') {
      expect(state.onUpdated).toHaveBeenCalledTimes(1)
      expect(api.sources).toHaveBeenCalledTimes(2)
      expect(document.body.textContent).toContain(enUS.knowledge.sourceQueued)
    } else {
      expect(state.onUpdated).not.toHaveBeenCalled()
      expect(api.sources).toHaveBeenCalledTimes(1)
      expect(document.body.textContent).toContain(enUS.knowledge.reasons.operation_failed)
    }
  })

  it('requires explicit acknowledgement before restoring history into an enabled pack', async () => {
    const state = await mount([], { enabled: true }, false, 'documents')
    buttons('Version history')[0]!.click()
    await flush()
    const restore = buttons('Restore')[0]!
    expect(restore.disabled).toBe(true)
    restore.click()
    await flush()
    expect(api.restoreSource).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain(enUS.knowledge.enabledPackDisclosure)
    const acknowledgement = document.querySelector<HTMLElement>('[data-testid="source-restore-privacy-confirm"]')!
    expect(acknowledgement.textContent).toContain(enUS.knowledge.acknowledgeEnabledPack)
    acknowledgement.click()
    await flush()
    expect(restore.disabled).toBe(false)
    expect(buttons('Restore')[1]!.disabled).toBe(true)
    acknowledgement.click()
    await flush()
    expect(restore.disabled).toBe(true)
    restore.click()
    expect(api.restoreSource).not.toHaveBeenCalled()
    acknowledgement.click()
    await flush()
    restore.click()
    await flush()
    expect(api.restoreSource).toHaveBeenCalledExactlyOnceWith({ pack_id: 'imp.test', doc_id: 'doc-1', version: 1, enabled_confirmed: true })
    expect(state.pack?.enabled).toBe(true)
  })

  it('clears history acknowledgement after cancelling and reopening', async () => {
    await mount([], { enabled: true }, false, 'documents')
    buttons('Version history')[0]!.click()
    await flush()
    document.querySelector<HTMLElement>('[data-testid="source-restore-privacy-confirm"]')!.click()
    await flush()
    document.querySelector<HTMLElement>('.el-dialog__headerbtn')!.click()
    await flush()
    expect(api.restoreSource).not.toHaveBeenCalled()
    buttons('Version history')[0]!.click()
    await flush()
    expect(document.querySelector<HTMLInputElement>('[data-testid="source-restore-privacy-confirm"] input')!.checked).toBe(false)
    expect(buttons('Restore')[0]!.disabled).toBe(true)
  })

  it('requires fresh history acknowledgement when polling changes the pack switch', async () => {
    const state = await mount([], { enabled: true }, false, 'documents')
    buttons('Version history')[0]!.click()
    await flush()
    document.querySelector<HTMLElement>('[data-testid="source-restore-privacy-confirm"]')!.click()
    await flush()
    state.pack!.enabled = false
    await flush()
    expect(document.querySelector('[data-testid="source-restore-privacy-confirm"]')).toBeNull()
    state.pack!.enabled = true
    await flush()
    expect(document.querySelector<HTMLInputElement>('[data-testid="source-restore-privacy-confirm"] input')!.checked).toBe(false)
    expect(buttons('Restore')[0]!.disabled).toBe(true)
    expect(api.restoreSource).not.toHaveBeenCalled()
  })

  it('keeps removed documents reachable for history recovery without active pack operations', async () => {
    api.sources.mockResolvedValue({ ok: true, sources: [{ doc_id: 'doc-1', name: 'Notes.txt', chars: 30, current_version: null, removed: true, versions_count: 2 }] })
    await mount([], { retained: true, vector_state: 'none' }, false, 'documents')
    expect(buttons('Add document')).toHaveLength(0)
    expect(buttons('Export data package')).toHaveLength(0)
    expect(buttons('Replace')).toHaveLength(0)
    expect(buttons('Version history')).toHaveLength(1)
    buttons('Version history')[0]!.click()
    await flush()
    expect(api.sourceVersions).toHaveBeenCalledWith({ pack_id: 'imp.test', doc_id: 'doc-1' })
  })

  it('exports a finished package once while the request is pending', async () => {
    let finish!: (result: object) => void
    api.exportPack.mockReturnValue(new Promise(resolve => { finish = resolve }))
    await mount()
    expect(document.querySelectorAll('.export-panel input')).toHaveLength(0)
    const button = buttons('Export data package')[0]!
    button.click()
    await flush()
    expect(button.disabled).toBe(true)
    button.click()
    expect(api.exportPack).toHaveBeenCalledTimes(1)
    expect(api.exportPack).toHaveBeenCalledWith({ pack_id: 'imp.test' })
    finish({ ok: true, state: 'queued' })
    await flush()
    expect(button.disabled).toBe(false)
  })

  it.each([
    { local_embedding: false, vector_state: 'off', chunks_ready: 2 },
    { local_embedding: false, vector_state: 'off', chunks_ready: 0 },
    { local_embedding: true, vector_state: 'waiting', chunks_ready: 0 },
  ] as const)('exports verified stored vectors independently of the current inference state (%s)', async state => {
    await mount([], { ...state, export_ready: true })
    const button = buttons('Export data package')[0]!
    expect(button.disabled).toBe(false)
    expect(document.body.textContent).toContain(enUS.knowledge.exportReadyHint)
    button.click()
    await flush()
    expect(api.exportPack).toHaveBeenCalledWith({ pack_id: 'imp.test' })
  })

  it.each([[1, 2, true], [0, 2, true], [0, 0, false], [2, 2, false]])('keeps unverified exports unavailable independently of current-model counts (%s/%s)', async (ready, total, missing) => {
    // Current-model counts alone cannot certify one complete stored provenance specification.
    await mount([], { local_embedding: false, vector_state: 'off', export_ready: false, chunks_ready: ready, chunks_total: total })
    const button = buttons('Export data package')[0]!
    expect(button.disabled).toBe(true)
    // Turning local vectors on only helps when vectors are actually missing.
    const hint = document.querySelector('.export-readiness')?.textContent
    expect(hint).toContain(missing ? enUS.knowledge.exportLocalVectorsOff : enUS.knowledge.exportVectorWaiting)
    button.click()
    expect(api.exportPack).not.toHaveBeenCalled()
  })

  it.each([
    ['model_missing', 'embeddingMissingHint'],
    ['model_disabled', 'embeddingDisabledHint'],
    ['model_unavailable', 'embeddingUnavailableHint'],
  ] as const)('explains blocked exports when the model state is %s', async (vector_state, hint) => {
    await mount([], { vector_state, export_ready: false, chunks_ready: 0 })
    expect(document.querySelector('.export-readiness')?.textContent).toContain(enUS.knowledge[hint])
    expect(buttons('Export data package')[0]!.disabled).toBe(true)
  })

  it.each(['paused', 'waiting', 'building'] as const)('keeps the existing readiness hint when local vectors are on and the state is %s', async vector_state => {
    await mount([], { local_embedding: true, vector_state, export_ready: false, chunks_ready: 1 })
    expect(document.querySelector('.export-readiness')?.textContent).toContain(enUS.knowledge.exportVectorWaiting)
    expect(buttons('Export data package')[0]!.disabled).toBe(true)
  })

  it('explains an unavailable pack before suggesting that local vectors be enabled', async () => {
    await mount([], { broken: true, local_embedding: false, vector_state: 'off', export_ready: false })
    expect(document.querySelector('.export-readiness')?.textContent).toContain(enUS.knowledge.brokenHint)
    expect(buttons('Export data package')[0]!.disabled).toBe(true)
    expect(api.exportPack).not.toHaveBeenCalled()
  })

  it('waits for vectors without offering a text-only export', async () => {
    await mount([], { vector_state: 'building', export_ready: false, chunks_ready: 1 })
    expect(document.querySelectorAll('.export-actions button')).toHaveLength(1)
    const button = buttons('Export data package')[0]!
    expect(button.disabled).toBe(true)
    button.click()
    expect(api.exportPack).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain('The data package can be exported once all its vectors are ready.')
  })

  it('shows frozen pack names, time and size without opaque task or release identities', async () => {
    const job = { job_id: 'private-task-identity', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      created_at: new Date(2026, 10, 19, 7).toISOString(), result: {
        artifact_id: 'a'.repeat(64), name: 'Published notes', filename: 'imp.test.auto-private-release.neko-knowledge.zip',
        format_version: 2, bytes: 1536, version: 'auto-private-release',
      } } as KnowledgePackJob
    await mount([job], { source: { name: 'Renamed notes', homepage: '', license: '' } })
    const row = document.querySelector('.artifact-row')!
    expect(row.querySelector('.artifact-name')!.textContent).toBe('Published notes')
    const time = row.querySelector('time')!
    expect(time.dateTime).toBe(job.created_at)
    expect(time.textContent).toBe('2026-11-19 07:00:00')
    expect(row.textContent).toContain('1.5 KiB')
    expect(row.textContent).not.toContain('private-task-identity')
    expect(row.textContent).not.toContain('auto-private-release')
    buttons('Publish to market')[0]!.click()
    await flush()
    expect(document.querySelector<HTMLInputElement>('.el-dialog input')!.value).toBe('Published notes')
  })

  it('labels pending exports with the pack name rather than a task identifier', async () => {
    await mount([{ job_id: 'pending-private-id', pack_id: 'imp.test', kind: 'pack_export', state: 'queued',
      created_at: '2026-11-19T07:00:00Z' } as KnowledgePackJob])
    const row = document.querySelector('.artifact-row')!
    expect(row.querySelector('.artifact-name')!.textContent).toBe('Notes')
    expect(row.textContent).not.toContain('pending-private-id')
    expect(row.querySelectorAll('button')).toHaveLength(0)
  })

  it.each([[false, false], [true, false], [false, true], [true, true]])('confirms deletion and hides the row only after the server succeeds (retained=%s, global=%s)', async (retained, exportsOnly) => {
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(confirmAction)
    let finish!: (result: object) => void
    api.deleteExport.mockReturnValue(new Promise(resolve => { finish = resolve }))
    await mount([{ job_id: 'export-delete', pack_id: 'imp.test', kind: 'pack_export', state: 'active',
      created_at: '2026-11-19T07:00:00Z', result: {
        artifact_id: 'd'.repeat(64), name: 'Published notes', format_version: 2, bytes: 1024,
      } } as KnowledgePackJob], {}, exportsOnly)
    buttons('Delete')[0]!.click()
    await flush()
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('Published notes'), 'Delete this export', expect.any(Object))
    expect(confirm.mock.calls[0]![0]).toContain('Original documents, version history and knowledge-base content stay intact.')
    expect(api.deleteExport).toHaveBeenCalledWith({ job_id: 'export-delete' })
    expect(document.querySelectorAll('.artifact-row')).toHaveLength(1)
    expect(buttons('Download')[0]!.disabled).toBe(true)
    expect(buttons('Publish to market')[0]!.disabled).toBe(true)
    buttons('Delete')[0]!.click()
    expect(api.deleteExport).toHaveBeenCalledTimes(1)
    finish({ ok: true, job_id: 'export-delete', artifact_retained: retained })
    await flush()
    // Parent props may still hold the old polling snapshot; do not resurrect it.
    expect(document.querySelectorAll('.artifact-row')).toHaveLength(0)
    if (retained) expect(document.body.textContent).toContain('The file was retained because the knowledge base still uses it.')
  })

  it('keeps the export and makes no delete request when confirmation is cancelled', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    await mount([{ job_id: 'export-cancel', pack_id: 'imp.test', kind: 'pack_export', state: 'active', result: {
      artifact_id: 'e'.repeat(64), format_version: 2,
    } } as KnowledgePackJob])
    buttons('Delete')[0]!.click()
    await flush()
    expect(api.deleteExport).not.toHaveBeenCalled()
    expect(document.querySelectorAll('.artifact-row')).toHaveLength(1)
    expect(buttons('Delete')[0]!.disabled).toBe(false)
  })

  it('keeps the export available for retry when deletion fails', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue(confirmAction)
    api.deleteExport.mockRejectedValue(new KnowledgeApiError('operation_failed'))
    await mount([{ job_id: 'export-failed-delete', pack_id: 'imp.test', kind: 'pack_export', state: 'active', result: {
      artifact_id: 'f'.repeat(64), format_version: 2,
    } } as KnowledgePackJob])
    buttons('Delete')[0]!.click()
    await flush()
    expect(document.querySelectorAll('.artifact-row')).toHaveLength(1)
    expect(buttons('Delete')[0]!.disabled).toBe(false)
    expect(buttons('Download')[0]!.disabled).toBe(false)
  })

  it('downloads older artifacts using the server response name', async () => {
    const filename = 'Published notes_2026-11-19_15-00-00.neko-knowledge.zip'
    api.artifact.mockResolvedValue({ blob: new Blob(['archive']), filename })
    const objectUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:export-fixture')
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function(this: HTMLAnchorElement) {
      expect(this.download).toBe(filename)
    })
    try {
      await mount([{ job_id: 'old', pack_id: 'imp.test', kind: 'pack_export', state: 'active', result: {
        artifact_id: 'a'.repeat(64), filename: 'imp.test.auto-old.neko-knowledge.zip', format_version: 2, bytes: 1024,
      } } as KnowledgePackJob])
      buttons('Download')[0]!.click()
      await flush()
      expect(api.artifact).toHaveBeenCalledWith('a'.repeat(64))
      expect(click).toHaveBeenCalledTimes(1)
    } finally { click.mockRestore(); objectUrl.mockRestore() }
  })

  it('does not expose downloads for a retained text-only export', async () => {
    // A durable task from before the format removal can still arrive over JSON.
    await mount([{ job_id: 'retired-export', pack_id: 'imp.test', kind: 'pack_export', state: 'active', result: {
      artifact_id: 'c'.repeat(64), filename: 'notes.neko-knowledge.json', format_version: 1,
    } } as unknown as KnowledgePackJob])
    expect(document.querySelectorAll('.artifact-row')).toHaveLength(0)
    expect(buttons('Download')).toHaveLength(0)
    expect(buttons('Publish to market')).toHaveLength(0)
    expect(buttons('Export data package')).toHaveLength(1)
  })

  it('requires public-scope confirmation and keeps the same request on retry', async () => {
    api.publish.mockRejectedValueOnce(new KnowledgeApiError('market_publication_failed')).mockResolvedValue({ ok: true, share: { id: 10 } })
    await mount([{ job_id: 'export-1', pack_id: 'imp.test', kind: 'pack_export', state: 'active', result: {
      artifact_id: 'a'.repeat(64), sha256: 'a'.repeat(64), bytes: 1024, filename: 'notes.neko-knowledge.zip', format_version: 2, pack_id: 'imp.test', version: '1',
    } } as KnowledgePackJob])
    buttons('Publish to market')[0]!.click()
    await flush()
    expect(buttons('Delete')[0]!.disabled).toBe(true)
    expect(buttons('Publish to market').at(-1)!.disabled).toBe(true)
    expect(api.publish).not.toHaveBeenCalled()
    document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
    await flush()
    buttons('Publish to market').at(-1)!.click()
    await flush()
    const first = api.publish.mock.calls[0]![0]
    expect(first).toMatchObject({ pack_id: 'imp.test', artifact_id: 'a'.repeat(64), publish_confirmed: true, title: 'Notes', description: '' })
    expect(first.client_request_id).toMatch(/^[0-9a-f-]{36}$/)
    buttons('Publish to market').at(-1)!.click()
    await flush()
    expect(api.publish.mock.calls[1]![0]).toEqual(first)
  })

  it('bounds the default publication title to the market contract', async () => {
    await mount([{ job_id: 'export-long', pack_id: 'imp.test', kind: 'pack_export', state: 'active', result: {
      artifact_id: 'b'.repeat(64), sha256: 'b'.repeat(64), bytes: 1024, filename: 'notes.neko-knowledge.zip', format_version: 2, pack_id: 'imp.test', version: '1',
    } } as KnowledgePackJob], { source: { name: 'x'.repeat(200), homepage: '', license: '' } })
    buttons('Publish to market')[0]!.click()
    await flush()
    const title = document.querySelector<HTMLInputElement>('.el-dialog input')!
    expect(title.maxLength).toBe(120)
    expect(title.value).toHaveLength(120)
    document.querySelector<HTMLElement>('[data-testid="knowledge-publish-confirm"]')!.click()
    await flush()
    buttons('Publish to market').at(-1)!.click()
    await flush()
    expect(api.publish.mock.calls[0]![0].title).toHaveLength(120)
  })

  it('shows how the pack is used and asks the page for every change', async () => {
    const state = await mount([], { enabled: true, entries: 40, disabled_entries: 2, local_embedding: true, auto_context: false, chunks_ready: 3, chunks_total: 8, chunks_failed: 1,
      vector_state: 'partial', declared_material_type: 'knowledge', material_type_override: null,
      source: { name: 'Notes', homepage: 'https://example.test/notes', license: 'CC0' } }, false, 'settings')
    const drawer = document.querySelector<HTMLElement>('.knowledge-pack-drawer')!
    expect([...drawer.querySelectorAll('[role="tab"]')].map(tab => tab.getAttribute('data-tab'))).toEqual(['settings', 'documents', 'exports'])
    expect(drawer.querySelector('[data-testid="pack-summary-state"]')!.textContent).toBe(enUS.knowledge.packEnabled)
    expect(drawer.textContent).toContain('40 entries')
    expect(drawer.textContent).toContain('2 of them off')
    const index = drawer.querySelector('[data-testid="pack-drawer-index"]')!
    expect(index.textContent).toContain(enUS.knowledge.vectorPartial)
    expect(index.textContent).toContain('3 / 8')
    expect(index.textContent).toContain('1 failed')
    expect(drawer.querySelector('.pack-facts')!.textContent).toContain('imp.test')
    expect(drawer.querySelector('.pack-facts')!.textContent).toContain('CC0')
    for (const [testid, spy, value] of [['pack-drawer-enabled', state.onEnabled, false], ['pack-drawer-vectors', state.onIndexPolicy, false], ['pack-drawer-auto', state.onAutoContext, true]] as const) {
      drawer.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!.click()
      await flush()
      expect(spy, testid).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ pack_id: 'imp.test' }), value)
    }
    drawer.querySelector<HTMLElement>('[data-testid="pack-drawer-remove"]')!.click()
    expect(state.onRemovePack).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ pack_id: 'imp.test' }))
  })

  it.each([{ broken: true }, { retained: true }])('changes nothing about a pack that cannot be used (%s)', async extra => {
    const state = await mount([], { ...extra, vector_state: 'unavailable' }, false, 'settings')
    const drawer = document.querySelector<HTMLElement>('.knowledge-pack-drawer')!
    if ('retained' in extra) {
      // Only its documents and exports are left; they come first.
      expect([...drawer.querySelectorAll('[role="tab"]')].map(tab => tab.getAttribute('data-tab'))).toEqual(['documents', 'exports'])
      expect(drawer.querySelector('[data-section="documents"]')).not.toBeNull()
      return
    }
    for (const testid of ['pack-drawer-enabled', 'pack-drawer-vectors', 'pack-drawer-auto']) {
      expect(drawer.querySelector<HTMLInputElement>(`[data-testid="${testid}"] input`)!.disabled, testid).toBe(true)
      drawer.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!.click()
    }
    await flush()
    expect([state.onEnabled, state.onIndexPolicy, state.onAutoContext].flatMap(spy => spy.mock.calls)).toEqual([])
    // It can still be taken out.
    expect(drawer.querySelector<HTMLButtonElement>('[data-testid="pack-drawer-remove"]')!.disabled).toBe(false)
  })

  it('opens another pack on its first section again', async () => {
    const state = await mount()
    expect(document.querySelector('[data-section="exports"]')).not.toBeNull()
    state.pack = { ...state.pack!, pack_id: 'imp.other', sources_managed: false }
    await flush()
    expect(document.querySelector('.knowledge-pack-drawer [aria-selected="true"]')!.getAttribute('data-tab')).toBe('settings')
    expect(document.querySelector('[data-section="settings"]')).not.toBeNull()
  })
})
