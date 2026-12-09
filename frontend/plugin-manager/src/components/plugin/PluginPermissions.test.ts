// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia } from 'pinia'
import { createApp, defineComponent, h, nextTick } from 'vue'
import { AxiosError, AxiosHeaders } from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'
import PluginPermissions from './PluginPermissions.vue'
import type { PermissionPanel } from '@/api/pluginPermissions'
import { panel, row } from '@/utils/permissionTab.fixtures'

const api = vi.hoisted(() => ({
  getPermissionPanel: vi.fn(),
  getPermissionCatalog: vi.fn(),
  getPermissionAuditHistory: vi.fn(),
  getPendingPermissions: vi.fn(),
  decidePermission: vi.fn(),
  clearPermission: vi.fn(),
}))
const pluginStore = vi.hoisted(() => ({
  status: 'running',
  getPluginById: vi.fn(() => ({ id: 'demo', status: pluginStore.status })),
  stop: vi.fn().mockResolvedValue(undefined),
}))
vi.mock('@/api/pluginPermissions', () => api)
const scanApi = vi.hoisted(() => ({
  getPluginScan: vi.fn(),
  rescanPlugin: vi.fn(),
}))
vi.mock('@/api/pluginScan', () => scanApi)
// The earlier plugin-wide line has its own tests.
vi.mock('./PluginLegacyConsentBanner.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      emits: ['changed'],
      setup: (_, { emit }) => () => h('button', { 'data-test': 'banner-changed', onClick: () => emit('changed') }),
    }),
  }
})
// The dialogs have their own tests: here only what opens them and what closing does.
const dialogStub = vi.hoisted(() => ({ props: [] as Array<Record<string, unknown>> }))
vi.mock('./PluginPermissionDialog.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      props: ['panel', 'pending', 'request', 'pluginName', 'start', 'catalog'],
      emits: ['result'],
      setup: (props, { emit }) => () => {
        dialogStub.props.push({ ...props })
        return h('div', { 'data-test': 'dialog-stub', 'data-kind': (props.request as { kind: string }).kind }, [
          h('button', { 'data-test': 'dialog-close', onClick: () => emit('result', { start: false, changed: false }) }),
          h('button', { 'data-test': 'dialog-changed', onClick: () => emit('result', { start: false, changed: true }) }),
        ])
      },
    }),
  }
})
vi.mock('@/stores/plugin', () => ({ usePluginStore: () => pluginStore }))
const knownWord = vi.hoisted(() => (key: string) => !key.includes('system_example_future'))
vi.mock('@/i18n', () => ({
  hasConsentWord: knownWord,
  messageKeyReady: async (key: string) => key,
  ensurePluginConsentMessages: async () => {},
  i18n: { global: { t: (key: string) => key } },
  localeLoadState: { pending: null },
}))
/** The UI language, a ref as in vue-i18n: tests change it as a language commit would. */
const uiLocale = vi.hoisted(() => ({ ref: null as unknown as import('vue').Ref<string> }))
vi.mock('vue-i18n', async () => {
  const { ref } = await import('vue')
  uiLocale.ref = ref('zh-CN')
  return {
    useI18n: () => ({
      t: (key: string, params?: Record<string, unknown>) =>
        params ? `${key} ${JSON.stringify(params)}` : key,
      te: knownWord,
      locale: uiLocale.ref,
    }),
  }
})

/** Noon of a local calendar day, so the date reads the same in every time zone. */
const localDay = (year: number, month: number, day: number) => new Date(year, month - 1, day, 12).toISOString()
const MEMORY = 'plugin_sdk.main_agent.memory:read'
const PUSH = 'plugin_sdk.main_agent.messages:push'
const NET = 'system.network:connect'

const apps: Array<ReturnType<typeof createApp>> = []
const flush = async () => {
  for (let n = 0; n < 10; n++) await nextTick()
}
async function mount() {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(PluginPermissions, { pluginId: 'demo' })
  app.use(createPinia())
  app.component(
    'el-button',
    defineComponent({
      props: { disabled: Boolean, loading: Boolean, type: String },
      emits: ['click'],
      setup: (props, { slots, emit, attrs }) => () =>
        h(
          'button',
          { ...attrs, disabled: props.disabled || props.loading, 'data-type': props.type, onClick: () => emit('click') },
          slots.default?.(),
        ),
    }),
  )
  app.component(
    'el-icon',
    defineComponent({
      setup: (_, { slots }) => () => h('i', slots.default?.()),
    }),
  )
  app.component(
    'el-switch',
    defineComponent({
      props: { modelValue: Boolean, disabled: Boolean, loading: Boolean },
      emits: ['update:modelValue'],
      setup: (props, { emit, attrs }) => () =>
        h('input', {
          ...attrs,
          type: 'checkbox',
          checked: props.modelValue,
          disabled: props.disabled,
          onChange: () => emit('update:modelValue', !props.modelValue),
        }),
    }),
  )
  current = app.mount(root) as unknown as { load: () => Promise<void> }
  apps.push(app)
  await flush()
  return root
}
let current: { load: () => Promise<void> } | null = null
/** Reads the tab again, as the detail page can. */
const reload = () => void current!.load()
const q = (root: HTMLElement, test: string) => root.querySelector(`[data-test="${test}"]`) as HTMLElement | null

function serve(data: PermissionPanel, extras: { history?: object; lostAt?: string | null; pending?: object } = {}) {
  api.getPermissionPanel.mockResolvedValue(data)
  api.getPermissionCatalog.mockResolvedValue({
    tiers: [],
    permissions: {},
    blind_spot_tiers: {},
    privacy_groups: [
      { group: 'memory', permissions: [MEMORY], tier: 'high', partial_block: true },
      { group: 'network', permissions: [NET], tier: 'high', partial_block: false },
    ],
  })
  api.getPermissionAuditHistory.mockResolvedValue({
    history: extras.history ?? {
      since: '2026-10-01T00:00:00Z',
      covers_30d: true,
      last_use_since: '2026-10-01T00:00:00Z',
      last_use_covers_30d: true,
    },
    lost_at: extras.lostAt ?? null,
  })
  api.getPendingPermissions.mockResolvedValue(extras.pending ?? { first_use: [], incomplete: [] })
}
function failure(status: number, code: string) {
  const headers = new AxiosHeaders({ 'X-Error-Code': code })
  return new AxiosError('x', 'ERR', undefined, undefined, {
    status, statusText: '', headers, config: { headers }, data: { detail: { code } },
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  if (uiLocale.ref) uiLocale.ref.value = 'zh-CN'
  dialogStub.props.length = 0
  scanApi.getPluginScan.mockResolvedValue({ plugin_id: 'demo', version: '1.0.0', analysis: { status: 'completed', capabilities: [], evidence: [], warnings: [] } })
  scanApi.rescanPlugin.mockResolvedValue(null)
  pluginStore.status = 'running'
  vi.spyOn(ElMessage, 'error').mockImplementation(() => ({ close: () => {} }) as never)
})
afterEach(() => {
  for (const app of apps.splice(0)) app.unmount()
  document.body.innerHTML = ''
})

describe('PluginPermissions tab', () => {
  it('shows the counts and the three reconcile states, with empty cells on the missing side', async () => {
    serve(panel({
      counts: { total: 3, granted: 1, denied: 0, undecided: 2, undeclared_found: 1 },
      rows: [
        row(),
        row({ permission: 'system.env:read', declared: null, reconcile: 'undeclared', state: 'undecided', condition: null }),
        row({ permission: 'system.fs:read', tier: 'medium', reconcile: 'unscanned', scan: null }),
      ],
    }))
    const root = await mount()
    const summary = q(root, 'summary')!.textContent!
    expect(summary).toContain('1 / 3')
    expect(summary).toContain('pluginConsent.tab.summary.undecided {"n":2}')
    expect(summary).toContain('pluginConsent.tab.summary.undeclared {"n":1}')
    expect(q(root, `row-${NET}`)!.querySelector('.perm-mark')!.textContent).toBe('=')
    const env = q(root, 'row-system.env:read')!
    expect(env.querySelector('.perm-mark')!.textContent).toBe('≠')
    expect(env.querySelector('[data-test="left-empty"]')!.textContent).toContain('pluginConsent.tab.notDeclared')
    expect(env.textContent).toContain('pluginConsent.tab.undeclaredWarning')
    const fs = q(root, 'row-system.fs:read')!
    expect(fs.querySelector('.perm-mark')!.textContent).toBe('?')
    expect(fs.querySelector('[data-test="right-empty"]')!.textContent).toContain('pluginConsent.tab.scanNone')
  })

  it('says the declaration cannot be read and lists the tab as incomplete', async () => {
    serve(panel({
      manifest: 'unavailable',
      rows: [row({ declared: null, reconcile: null, anytime_allowed: null })],
    }))
    const root = await mount()
    expect(q(root, 'notice-unavailable')).not.toBeNull()
    expect(q(root, 'incomplete')).not.toBeNull()
    expect(q(root, 'left-empty')!.textContent).toContain('pluginConsent.tab.manifestUnavailableCell')
    // "Any time" cannot be chosen while the declaration is unknown.
    const select = q(root, `condition-select-${NET}`) as HTMLSelectElement
    expect((select.querySelector('option[value="anytime"]') as HTMLOptionElement).disabled).toBe(true)
    expect(q(root, `condition-lock-${NET}`)!.textContent).toBe('pluginConsent.tab.condition.lock.unavailable')
  })

  it('treats an unusable manifest as no declaration and says why', async () => {
    serve(panel({ manifest: 'unusable', rows: [row({ anytime_allowed: false })] }))
    const root = await mount()
    expect(q(root, 'notice-unusable')).not.toBeNull()
    expect(q(root, 'incomplete')).toBeNull()
    expect(q(root, 'left-empty')).not.toBeNull()
    expect(q(root, `switch-${NET}`)).toBeNull()
    expect(q(root, `allow-${NET}`)).not.toBeNull()
    expect(q(root, `condition-lock-${NET}`)!.textContent).toBe('pluginConsent.tab.condition.lock.unusable')
  })

  it('does not show "when it may" for a required item', async () => {
    serve(panel({ rows: [row({ declared: { ...row().declared!, level: 'require' } })] }))
    const root = await mount()
    expect(q(root, `condition-${NET}`)).toBeNull()
  })

  it('shows "when it may" with "as the plugin reports" next to it and saves a change', async () => {
    serve(panel())
    api.decidePermission.mockResolvedValue(panel({ rows: [row({ condition: 'anytime' })] }))
    const root = await mount()
    const condition = q(root, `condition-${NET}`)!
    // Next to the choice, as plain grey words (no tag background), and in the developer details.
    const basis = q(root, `self-reported-${NET}`)!
    expect(condition.contains(basis)).toBe(true)
    expect(basis.textContent).toBe('pluginConsent.tab.condition.selfReported')
    expect(basis.classList).toContain('perm-muted')
    expect(basis.classList).not.toContain('perm-tag')
    expect(q(root, `dev-state-${NET}`)!.textContent).toContain('pluginConsent.tab.condition.selfReported')
    const select = q(root, `condition-select-${NET}`) as HTMLSelectElement
    expect(select.disabled).toBe(false)
    select.value = 'anytime'
    select.dispatchEvent(new Event('change'))
    await flush()
    expect(api.decidePermission).toHaveBeenCalledWith('demo', NET, 'granted', 'anytime')
  })

  it('does not let "any time" be chosen when anytime_allowed is false', async () => {
    serve(panel({ rows: [row({ anytime_allowed: false })] }))
    const root = await mount()
    const select = q(root, `condition-select-${NET}`) as HTMLSelectElement
    expect((select.querySelector('option[value="anytime"]') as HTMLOptionElement).disabled).toBe(true)
    expect((select.querySelector('option[value="in_use"]') as HTMLOptionElement).disabled).toBe(false)
    expect(q(root, `condition-lock-${NET}`)!.textContent).toBe('pluginConsent.tab.condition.lock.notDeclared')
  })

  it('still narrows an earlier "any time" to "while in use" once it is no longer allowed', async () => {
    serve(panel({ rows: [row({ condition: 'anytime', anytime_allowed: false })] }))
    api.decidePermission.mockResolvedValue(panel({ rows: [row({ anytime_allowed: false })] }))
    const root = await mount()
    const select = q(root, `condition-select-${NET}`) as HTMLSelectElement
    expect(select.disabled).toBe(false)
    select.value = 'in_use'
    select.dispatchEvent(new Event('change'))
    await flush()
    expect(api.decidePermission).toHaveBeenCalledWith('demo', NET, 'granted', 'in_use')
  })

  it('reads the declaration again while it is held, waiting longer each time, and stops once it is read', async () => {
    vi.useFakeTimers()
    try {
      const held = panel({ manifest: 'unavailable', rows: [row({ declared: null, reconcile: null, anytime_allowed: null })] })
      serve(held)
      api.getPermissionPanel.mockReset().mockResolvedValueOnce(held).mockResolvedValueOnce(held).mockResolvedValue(panel())
      const root = await mount()
      expect(q(root, 'notice-unavailable')).not.toBeNull()
      await vi.advanceTimersByTimeAsync(5000)
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
      expect(q(root, 'notice-unavailable')).not.toBeNull()
      // Still held: the next read waits 10 s, not 5 s.
      await vi.advanceTimersByTimeAsync(5000)
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
      await vi.advanceTimersByTimeAsync(5000)
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(3)
      expect(q(root, 'notice-unavailable')).toBeNull()
      await vi.advanceTimersByTimeAsync(60000)
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(3)
    } finally {
      vi.useRealTimers()
    }
  })

  it('starts the held-declaration backoff over after a user action', async () => {
    vi.useFakeTimers()
    try {
      const held = panel({ manifest: 'unavailable', rows: [row({ declared: null, reconcile: null, anytime_allowed: null })] })
      serve(held)
      const root = await mount()
      await vi.advanceTimersByTimeAsync(5000)
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
      // The timed read moved the backoff to 10 s; a reload asked for by the user starts it over.
      reload()
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(3)
      await vi.advanceTimersByTimeAsync(5000)
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(4)
    } finally {
      vi.useRealTimers()
    }
  })

  it('does not count the reads during a scan toward the held-declaration backoff', async () => {
    vi.useFakeTimers()
    try {
      const rows = [row({ declared: null, reconcile: null, anytime_allowed: null })]
      const scanning = panel({ manifest: 'unavailable', rows, analysis: { ...panel().analysis, status: 'running' } })
      const held = panel({ manifest: 'unavailable', rows })
      serve(held)
      api.getPermissionPanel.mockReset()
        .mockResolvedValueOnce(scanning).mockResolvedValueOnce(scanning).mockResolvedValueOnce(scanning)
        .mockResolvedValue(held)
      await mount()
      await vi.advanceTimersByTimeAsync(15000)
      await flush()
      // Three reads while scanning, then the finished scan with the declaration still held.
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(4)
      // The first step after the scan is 10 s, not a backoff grown during it.
      await vi.advanceTimersByTimeAsync(10000)
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(5)
    } finally {
      vi.useRealTimers()
    }
  })

  describe('"Decide item by item"', () => {
    const undecided = () => panel({ rows: [row({ state: 'undecided', condition: null })] })
    it.each([
      ['first', { to_confirm: [{ plugin_id: 'demo', items: [NET] }], upgraded: [] }],
      ['upgrade', { to_confirm: [{ plugin_id: 'other', items: [NET] }], upgraded: [{ plugin_id: 'demo', items: [NET] }] }],
      ['firstUse', { first_use: [{ plugin_id: 'demo', permission: NET, at: localDay(2026, 11, 27), count: 2, count_is_lower_bound: false }] }],
    ])('opens dialog %s for what is waiting', async (kind, extra) => {
      serve(undecided(), { pending: { first_use: [], incomplete: [], ...extra } })
      const root = await mount()
      expect(q(root, 'dialog-stub')).toBeNull()
      q(root, 'decide-items')!.click()
      await flush()
      expect(q(root, 'dialog-stub')!.dataset.kind).toBe(kind)
      expect(dialogStub.props.at(-1)!.pluginName).toBe('demo')
    })

    it('is not offered when nothing is waiting, or the pending list cannot be read', async () => {
      serve(undecided(), { pending: { first_use: [], incomplete: [], to_confirm: [], upgraded: [] } })
      const root = await mount()
      expect(q(root, 'decide-items')).toBeNull()
      api.getPendingPermissions.mockRejectedValue(new Error('offline'))
      serve(undecided())
      api.getPendingPermissions.mockRejectedValue(new Error('offline'))
      const other = await mount()
      expect(q(other, 'decide-items')).toBeNull()
    })

    it('opens dialog ② for a row used while undecided, from that row', async () => {
      serve(undecided(), {
        pending: { first_use: [{ plugin_id: 'demo', permission: NET, at: localDay(2026, 11, 27), count: 2, count_is_lower_bound: false }], incomplete: [] },
      })
      const root = await mount()
      q(root, `first-use-decide-${NET}`)!.click()
      await flush()
      expect(dialogStub.props.at(-1)!.request).toEqual({ kind: 'firstUse', permission: NET })
      // The catalog goes along, for what cannot be blocked yet.
      expect((dialogStub.props.at(-1)!.catalog as { privacy_groups: unknown[] }).privacy_groups).toHaveLength(2)
    })

    it('is no longer offered when the pending list cannot be read again', async () => {
      serve(undecided(), { pending: { first_use: [], incomplete: [], to_confirm: [{ plugin_id: 'demo', items: [NET] }] } })
      const root = await mount()
      expect(q(root, 'decide-items')).not.toBeNull()
      api.getPendingPermissions.mockRejectedValue(new Error('offline'))
      reload()
      await flush()
      expect(q(root, 'decide-items')).toBeNull()
    })

    it('is no longer offered when the pending list and the panel both cannot be read again', async () => {
      serve(undecided(), { pending: { first_use: [], incomplete: [], to_confirm: [{ plugin_id: 'demo', items: [NET] }] } })
      const root = await mount()
      api.getPendingPermissions.mockRejectedValue(new Error('offline'))
      api.getPermissionPanel.mockRejectedValue(new Error('offline'))
      reload()
      await flush()
      expect(q(root, `row-${NET}`)).not.toBeNull()
      expect(q(root, 'decide-items')).toBeNull()
    })

    it('is no longer offered after a save when the pending list cannot be read again', async () => {
      serve(undecided(), { pending: { first_use: [], incomplete: [], upgraded: [{ plugin_id: 'demo', items: [NET] }] } })
      const root = await mount()
      expect(q(root, 'decide-items')).not.toBeNull()
      api.getPendingPermissions.mockRejectedValue(new Error('offline'))
      api.decidePermission.mockResolvedValue(panel())
      q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
      await flush()
      expect(q(root, 'decide-items')).toBeNull()
    })

    it('reads the tab again only when the dialog saved something', async () => {
      serve(undecided(), { pending: { first_use: [], incomplete: [], to_confirm: [{ plugin_id: 'demo', items: [NET] }] } })
      const root = await mount()
      q(root, 'decide-items')!.click()
      await flush()
      q(root, 'dialog-close')!.click()
      await flush()
      expect(q(root, 'dialog-stub')).toBeNull()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(1)
      q(root, 'decide-items')!.click()
      await flush()
      q(root, 'dialog-changed')!.click()
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
    })
  })

  it('reads the panel again when the UI language commits, dropping the answer in the old language', async () => {
    // Startup: the first read goes out in the default language, before the saved one commits.
    serve(panel())
    const answers: Array<(value: PermissionPanel) => void> = []
    api.getPermissionPanel.mockImplementation(() => new Promise((resolve) => answers.push(resolve)))
    const root = await mount()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(1)

    uiLocale.ref.value = 'ru'
    await flush()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)

    const reason = (text: string) => panel({ rows: [row({ declared: { level: 'ask', reason: text, background: false, background_reason: null, hosts: [] } })] })
    answers[1]!(reason('new language'))
    await flush()
    answers[0]!(reason('old language'))
    await flush()
    const shown = q(root, `row-${NET}`)!.textContent!
    expect(shown).toContain('new language')
    expect(shown).not.toContain('old language')
  })

  it('reads the tab again when the dialog before a start saved something', async () => {
    serve(panel())
    await mount()
    const { usePermissionStartDialog } = await import('@/stores/permissionStartDialog')
    const store = usePermissionStartDialog()
    store.answer(false)
    store.answer(true, undefined, 'other')
    await flush()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(1)
    store.answer(true, undefined, 'demo')
    await flush()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
  })

  it('keeps the shown table when a refresh answers without the developer lists', async () => {
    serve(panel())
    const root = await mount()
    api.getPermissionPanel.mockResolvedValue({ ...panel(), developer: {} })
    reload()
    await flush()
    expect(q(root, `row-${NET}`)).not.toBeNull()
    expect(q(root, 'developer')).not.toBeNull()
  })

  it('reads the panel again after a failed save, which the server may have stored', async () => {
    serve(panel({ rows: [row({ state: 'undecided', condition: null })] }))
    const root = await mount()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(1)
    api.decidePermission.mockRejectedValueOnce(new Error('lost'))
    // The server did store it: the read after the failure shows it.
    api.getPermissionPanel.mockResolvedValue(panel({ rows: [row({ state: 'granted' })] }))
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(ElMessage.error).toHaveBeenCalled()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
    expect((q(root, `switch-${NET}`) as HTMLInputElement).checked).toBe(true)
  })

  it('does not show the history read before a save with the rows that save returned', async () => {
    serve(panel({ rows: [row({ state: 'undecided', condition: null })] }), {
      history: { since: null, covers_30d: false, last_use_since: localDay(2026, 11, 20), last_use_covers_30d: false },
    })
    const root = await mount()
    expect(q(root, `usage-${NET}`)!.textContent).toContain('pluginConsent.tab.unusedSince')
    let finishAudit: (value: unknown) => void = () => {}
    api.getPermissionAuditHistory.mockImplementationOnce(() => new Promise((resolve) => { finishAudit = resolve }))
    api.decidePermission.mockResolvedValue(panel({ rows: [row({ state: 'granted', unused_30d: null })] }))
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    // The new rows are shown; the old history is not claimed for them meanwhile.
    expect((q(root, `switch-${NET}`) as HTMLInputElement).checked).toBe(true)
    expect(q(root, `usage-${NET}`)).toBeNull()
    finishAudit({
      history: { since: '2026-10-01T00:00:00Z', covers_30d: true, last_use_since: '2026-10-01T00:00:00Z', last_use_covers_30d: false },
      lost_at: null,
    })
    await flush()
    expect(q(root, `usage-${NET}`)).not.toBeNull()
  })

  it('drops the counts of uses while undecided when a refresh cannot read them', async () => {
    serve(panel({ rows: [row({ state: 'undecided', condition: null })] }), {
      pending: {
        incomplete: ['demo'],
        first_use: [{ plugin_id: 'demo', permission: NET, at: localDay(2026, 11, 27), count: 4, count_is_lower_bound: false }],
      },
    })
    const root = await mount()
    expect(q(root, `first-use-${NET}`)).not.toBeNull()
    expect(q(root, 'incomplete')).not.toBeNull()
    api.getPendingPermissions.mockRejectedValue(new Error('offline'))
    reload()
    await flush()
    expect(q(root, `first-use-${NET}`)).toBeNull()
    expect(q(root, 'incomplete')).toBeNull()
  })

  it.each([
    [503, 'PLUGIN_MANIFEST_UNAVAILABLE', 'pluginConsent.tab.errors.manifestUnavailable'],
    [422, 'PLUGIN_MANIFEST_UNUSABLE', 'pluginConsent.tab.errors.manifestUnusable'],
  ])('reports %s %s when changing "when it may"', async (status, code, message) => {
    serve(panel())
    api.decidePermission.mockRejectedValue(failure(status, code))
    const root = await mount()
    const select = q(root, `condition-select-${NET}`) as HTMLSelectElement
    select.value = 'anytime'
    select.dispatchEvent(new Event('change'))
    await flush()
    expect(ElMessage.error).toHaveBeenCalledWith(message)
  })

  it('allows, refuses, and returns a disclosure-only item to undecided', async () => {
    const first = panel({
      rows: [
        row({ state: 'undecided', condition: null }),
        row({ permission: 'system.env:read', declared: null, reconcile: 'undeclared', state: 'undecided' }),
      ],
    })
    serve(first)
    api.decidePermission.mockResolvedValue(first)
    api.clearPermission.mockResolvedValue(first)
    const root = await mount()
    expect(q(root, `row-${NET}`)!.querySelector('[data-test="undecided"]')).not.toBeNull()
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(api.decidePermission).toHaveBeenLastCalledWith('demo', NET, 'granted', 'in_use')

    serve(panel({ rows: [row({ permission: PUSH, tier: 'medium', enforced: false, state: 'granted' })] }))
    const second = await mount()
    expect(q(second, `row-${PUSH}`)!.textContent).toContain('pluginConsent.tab.recordOnly')
    q(second, `switch-${PUSH}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(api.clearPermission).toHaveBeenCalledWith('demo', PUSH)
    expect(api.decidePermission).not.toHaveBeenCalledWith('demo', PUSH, 'denied', expect.anything())

    q(root, 'refuse-system.env:read')!.click()
    await flush()
    expect(api.decidePermission).toHaveBeenLastCalledWith('demo', 'system.env:read', 'denied', 'in_use')
    q(root, 'allow-system.env:read')!.click()
    await flush()
    expect(api.decidePermission).toHaveBeenLastCalledWith('demo', 'system.env:read', 'granted', 'in_use')
  })

  it('shows nothing about use when uses are not recorded', async () => {
    serve(panel({ rows: [row({ permission: 'system.env:read', enforced: false, usage_tracked: false, state: 'undecided' })] }))
    const root = await mount()
    expect(q(root, 'usage-system.env:read')).toBeNull()
    expect(root.textContent).toContain('pluginConsent.tab.notEnforcedNotTracked')
    expect(root.textContent).not.toContain('unused30d')
  })

  it('writes "unused since X" when the history covers less than 30 days', async () => {
    serve(panel({ rows: [row({ state: 'undecided' })] }), {
      history: { since: null, covers_30d: false, last_use_since: localDay(2026, 11, 20), last_use_covers_30d: false },
    })
    const root = await mount()
    const line = q(root, `usage-${NET}`)!
    expect(line.textContent).toContain('pluginConsent.tab.unusedSince {"date":"2026-11-20"}')
    expect(line.querySelector('[data-test="unused30d"]')).toBeNull()
  })

  it('tags "unused for 30 days" and the kept earlier approval', async () => {
    serve(panel({ rows: [row({ unused_30d: true, legacy_any: true })] }))
    const root = await mount()
    expect(q(root, `usage-${NET}`)!.querySelector('[data-test="unused30d"]')).not.toBeNull()
    expect(q(root, 'legacy')).not.toBeNull()
  })

  it('marks a last use that would have been blocked as recorded only', async () => {
    serve(panel({ rows: [row({ last_used: { at: '2026-11-01T10:00:00Z', origin_kind: null, outcome: 'would_block' } })] }))
    const root = await mount()
    expect(q(root, `usage-${NET}`)!.textContent).toContain('pluginConsent.tab.wouldBlock')
  })

  it('shows "at least N times" for a lower-bound count of uses while undecided', async () => {
    serve(panel({ rows: [row({ state: 'undecided' })] }), {
      pending: {
        incomplete: [],
        first_use: [{ plugin_id: 'demo', permission: NET, at: '2026-11-27T10:00:00Z', count: 4, count_is_lower_bound: true }],
      },
    })
    const root = await mount()
    expect(q(root, `first-use-${NET}`)!.textContent).toContain('pluginConsent.tab.firstUseAtLeast {"n":4}')
  })

  it('notes that memory reads cannot all be blocked yet', async () => {
    serve(panel({ rows: [row({ permission: MEMORY }), row()] }))
    const root = await mount()
    expect(q(root, `partial-${MEMORY}`)).not.toBeNull()
    expect(q(root, `partial-${NET}`)).toBeNull()
  })

  it('shows a source reset whose time is not saved yet', async () => {
    serve(panel({ grants_reset: { at: null, reason: 'source_changed' } }))
    const root = await mount()
    expect(q(root, 'notice-reset')!.textContent!.trim()).toBe('pluginConsent.tab.notices.grantsResetPending')
  })

  it('shows a source reset with its date', async () => {
    serve(panel({ grants_reset: { at: localDay(2026, 11, 25), reason: 'source_changed' } }))
    const root = await mount()
    expect(q(root, 'notice-reset')!.textContent).toContain('"date":"2026-11-25"')
  })

  it('says the source is not confirmed in the developer details', async () => {
    serve(panel({ source: { channel: 'local', fingerprint8: null, confirmed: false } }))
    const root = await mount()
    expect(q(root, 'source-unconfirmed')).not.toBeNull()
    serve(panel())
    const confirmed = await mount()
    expect(q(confirmed, 'source-unconfirmed')).toBeNull()
  })

  it('expands the scan side per row and all at once, without line numbers', async () => {
    serve(panel({
      developer: {
        findings: { [NET]: [{ file: 'net.py', line: 42, method: 'httpx.get', basis: 'direct' }] },
        blind_spots: [],
        not_analyzed: [],
        manifest_permissions: null,
      },
    }))
    const root = await mount()
    expect(q(root, 'scan-files')).toBeNull()
    q(root, `expand-${NET}`)!.click()
    await flush()
    const files = q(root, 'scan-files')!.textContent!
    expect(files).toContain('net.py')
    expect(files).not.toContain('42')
    q(root, 'expand-all')!.click()
    await flush()
    expect(q(root, 'scan-files')).toBeNull()
  })

  it('sums blind spots per file and counts files left out of the scan', async () => {
    serve(panel({
      blind_spots: {
        files: [{ file: 'loader.py', count: 2, types: { dynamic_import: 2 }, high_risk: false }],
        counted: 2,
        not_analyzed_files: 6,
      },
    }))
    const root = await mount()
    const spots = q(root, 'blind-spots')!.textContent!
    expect(spots).toContain('loader.py')
    expect(spots).toContain('pluginConsent.tab.blindSpots.types.dynamic_import {"n":2}')
    // The files left out are a developer detail.
    expect(spots).not.toContain('pluginConsent.tab.blindSpots.notAnalyzed')
    expect(q(root, 'developer')!.querySelector('[data-test="not-analyzed"]')!.textContent).toContain(
      'pluginConsent.tab.blindSpots.notAnalyzed {"n":6}',
    )
  })

  it('shows no blind spot card when only unscanned files are counted', async () => {
    serve(panel({ blind_spots: { files: [], counted: 0, not_analyzed_files: 2 } }))
    const root = await mount()
    expect(q(root, 'blind-spots')).toBeNull()
    expect(q(root, 'developer')!.querySelector('[data-test="not-analyzed"]')!.textContent).toContain(
      'pluginConsent.tab.blindSpots.notAnalyzed {"n":2}',
    )
  })

  it('grants a required item "any time", since it shows no condition control', async () => {
    const required = row({ state: 'undecided', condition: null, declared: { ...row().declared!, level: 'require' } })
    serve(panel({ rows: [required] }))
    api.decidePermission.mockResolvedValue(panel({ rows: [required] }))
    const root = await mount()
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(api.decidePermission).toHaveBeenCalledWith('demo', NET, 'granted', 'anytime')
  })

  it('loads again after the plugin-wide consent changed', async () => {
    serve(panel())
    const root = await mount()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(1)
    reload()
    await flush()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
  })

  it('loads again while the scan is queued, and stops once it finished', async () => {
    vi.useFakeTimers()
    try {
      serve(panel({ analysis: { ...panel().analysis, status: 'queued' } }))
      api.getPermissionPanel
        .mockReset()
        .mockResolvedValueOnce(panel({ analysis: { ...panel().analysis, status: 'queued' } }))
        .mockResolvedValue(panel())
      const root = await mount()
      expect(q(root, 'notice-scan-pending')).not.toBeNull()
      await vi.advanceTimersByTimeAsync(5000)
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
      expect(q(root, 'notice-scan-pending')).toBeNull()
      await vi.advanceTimersByTimeAsync(20000)
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('does not let a load answered during a save overwrite it, and keeps polling after a failed save', async () => {
    vi.useFakeTimers()
    try {
      const queued = (state: 'granted' | 'undecided') =>
        panel({ analysis: { ...panel().analysis, status: 'running' }, rows: [row({ state, condition: null })] })
      serve(queued('undecided'))
      const root = await mount()
      let finishSave: (value: PermissionPanel) => void = () => {}
      api.decidePermission.mockImplementation(() => new Promise((resolve) => { finishSave = resolve }))
      q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
      await flush()
      // The poll timer was stopped by the save: nothing loads meanwhile.
      await vi.advanceTimersByTimeAsync(6000)
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(1)
      finishSave(queued('granted'))
      await flush()
      expect((q(root, `switch-${NET}`) as HTMLInputElement).checked).toBe(true)

      api.decidePermission.mockRejectedValue(new Error('x'))
      q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
      await flush()
      // Read again right after the failure, then the running scan is followed again.
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
      await vi.advanceTimersByTimeAsync(5000)
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(3)
    } finally {
      vi.useRealTimers()
    }
  })

  it('does not say "no blind spot files" after a partial scan', async () => {
    serve(panel({ analysis: { ...panel().analysis, status: 'partial' } }))
    const root = await mount()
    expect(q(root, 'notice-scan-partial')).not.toBeNull()
    expect(q(root, 'blind-spots')).toBeNull()
  })

  it('shows the unscanned files after a partial scan without saying there are no blind spots', async () => {
    serve(panel({
      analysis: { ...panel().analysis, status: 'partial' },
      blind_spots: { files: [], counted: 0, not_analyzed_files: 3 },
    }))
    const root = await mount()
    expect(q(root, 'blind-spots')).toBeNull()
    expect(q(root, 'not-analyzed')!.textContent).toContain('pluginConsent.tab.blindSpots.notAnalyzed {"n":3}')
  })

  it('takes back an approval of the disclosure-only item found by the scan', async () => {
    const pushRow = (state: 'granted' | 'undecided') =>
      row({ permission: PUSH, tier: 'medium', enforced: false, declared: null, reconcile: 'undeclared', state })
    serve(panel({ rows: [pushRow('granted')] }))
    api.clearPermission.mockResolvedValue(panel({ rows: [pushRow('undecided')] }))
    const root = await mount()
    expect(q(root, `refuse-${PUSH}`)).toBeNull()
    q(root, `undecide-${PUSH}`)!.click()
    await flush()
    expect(api.clearPermission).toHaveBeenCalledWith('demo', PUSH)
    expect(q(root, `undecide-${PUSH}`)).toBeNull()
  })

  it('keeps the table when a refresh fails and polls again later, waiting longer', async () => {
    vi.useFakeTimers()
    try {
      const running = panel({ analysis: { ...panel().analysis, status: 'running' } })
      serve(running)
      const root = await mount()
      api.getPermissionPanel.mockRejectedValue(new Error('offline'))
      await vi.advanceTimersByTimeAsync(5000)
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
      expect(q(root, `row-${NET}`)).not.toBeNull()
      expect(root.textContent).not.toContain('pluginConsent.tab.loadFailed')
      // Backoff: the next try waits 10 s, not 5 s.
      await vi.advanceTimersByTimeAsync(5000)
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
      api.getPermissionPanel.mockResolvedValue(panel())
      await vi.advanceTimersByTimeAsync(5000)
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(3)
      expect(q(root, 'notice-scan-pending')).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('asks before stopping the plugin, then reports it stopped', async () => {
    serve(panel())
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockRejectedValueOnce('cancel')
    const success = vi.spyOn(ElMessage, 'success').mockImplementation(() => ({ close: () => {} }) as never)
    const root = await mount()
    q(root, 'stop-plugin')!.click()
    await flush()
    expect(confirm).toHaveBeenCalledWith('messages.confirmStop', 'common.confirm', { type: 'warning' })
    expect(pluginStore.stop).not.toHaveBeenCalled()
    confirm.mockResolvedValueOnce('confirm' as never)
    q(root, 'stop-plugin')!.click()
    await flush()
    expect(pluginStore.stop).toHaveBeenCalledWith('demo')
    expect(success).toHaveBeenCalledWith('messages.pluginStopped')
  })

  it('offers to scan again after a failed scan and loads the result', async () => {
    serve(panel({ analysis: { ...panel().analysis, status: 'failed' } }))
    const root = await mount()
    api.getPermissionPanel.mockResolvedValue(panel())
    q(root, 'rescan')!.click()
    await flush()
    expect(scanApi.rescanPlugin).toHaveBeenCalledWith('demo')
    expect(q(root, 'notice-scan-failed')).toBeNull()
  })

  it('shows the warnings of the last scan in the developer details', async () => {
    serve(panel())
    scanApi.getPluginScan.mockResolvedValue({
      plugin_id: 'demo', version: '1.0.0',
      analysis: { status: 'partial', capabilities: [], evidence: [], warnings: [{ code: 'budget_exceeded' }, { code: 'source_unreadable', file: 'a.py' }] },
    })
    const root = await mount()
    const warnings = q(root, 'scan-warnings')!.textContent!
    expect(warnings).toContain('pluginConsent.warnings.budget_exceeded')
    expect(warnings).toContain('pluginConsent.warnings.source_unreadable (a.py)')
  })

  it('shows the warnings of a new scan after "Analyze again", and reads the tab again', async () => {
    serve(panel({ analysis: { ...panel().analysis, status: 'failed' } }))
    const root = await mount()
    expect(q(root, 'scan-warnings')).toBeNull()
    scanApi.rescanPlugin.mockResolvedValue({
      plugin_id: 'demo', version: '1.0.0',
      analysis: { status: 'queued', capabilities: [], evidence: [], warnings: [{ code: 'analysis_failed' }] },
    })
    scanApi.getPluginScan.mockRejectedValue(new Error('offline'))
    q(root, 'rescan')!.click()
    await flush()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
    expect(q(root, 'scan-warnings')!.textContent).toContain('pluginConsent.warnings.analysis_failed')
  })

  it('reads the tab again after the earlier plugin-wide line changed', async () => {
    serve(panel())
    const root = await mount()
    q(root, 'banner-changed')!.click()
    await flush()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
  })

  it('reads the last-use coverage again after a decision', async () => {
    const undecided = panel({ rows: [row({ state: 'undecided', condition: null })] })
    serve(undecided)
    api.decidePermission.mockResolvedValue(undecided)
    const root = await mount()
    expect(q(root, `usage-${NET}`)!.querySelector('[data-test="unused30d"]')).not.toBeNull()
    api.getPermissionAuditHistory.mockResolvedValue({
      history: { since: null, covers_30d: false, last_use_since: localDay(2026, 11, 20), last_use_covers_30d: false },
      lost_at: null,
    })
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(api.getPermissionAuditHistory).toHaveBeenCalledTimes(2)
    expect(q(root, `usage-${NET}`)!.textContent).toContain('pluginConsent.tab.unusedSince')
  })

  it('loads again after a save when a consent change asked for a load during it', async () => {
    serve(panel({ rows: [row({ state: 'undecided', condition: null })] }))
    const root = await mount()
    let finishSave: (value: PermissionPanel) => void = () => {}
    api.decidePermission.mockImplementation(() => new Promise((resolve) => { finishSave = resolve }))
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    reload()
    await flush()
    // Not sent during the save: its answer could arrive later and predate it.
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(1)
    // The consent change granted it; the save answered with an older view.
    api.getPermissionPanel.mockResolvedValue(panel({ rows: [row({ state: 'granted', legacy_any: true })] }))
    finishSave(panel({ rows: [row({ state: 'undecided', condition: null })] }))
    await flush()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
    expect(q(root, 'legacy')).not.toBeNull()
  })

  it('loads again after a save that started while a load was on its way', async () => {
    serve(panel({ rows: [row({ state: 'undecided', condition: null })] }))
    const root = await mount()
    let finishLoad: (value: PermissionPanel) => void = () => {}
    api.getPermissionPanel.mockImplementationOnce(() => new Promise((resolve) => { finishLoad = resolve }))
    reload()
    await flush()
    api.decidePermission.mockResolvedValue(panel({ rows: [row({ state: 'granted' })] }))
    // The load run again after the save reads what the server holds now.
    api.getPermissionPanel.mockResolvedValue(panel({ rows: [row({ state: 'granted' })] }))
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(3)
    expect((q(root, `switch-${NET}`) as HTMLInputElement).checked).toBe(true)
    // The dropped load answers late with the state before the save: not shown.
    finishLoad(panel({ rows: [row({ state: 'undecided', condition: null })] }))
    await flush()
    expect(api.getPermissionPanel).toHaveBeenCalledTimes(3)
    expect((q(root, `switch-${NET}`) as HTMLInputElement).checked).toBe(true)
  })

  it('stops claiming unused time when the last-use history cannot be read again', async () => {
    serve(panel({ rows: [row({ state: 'undecided', condition: null })] }))
    const root = await mount()
    expect(q(root, `usage-${NET}`)!.querySelector('[data-test="unused30d"]')).not.toBeNull()
    api.getPermissionAuditHistory.mockRejectedValue(new Error('offline'))
    reload()
    await flush()
    expect(q(root, `usage-${NET}`)).toBeNull()
  })

  it('retries a failed refresh after the scan finished', async () => {
    vi.useFakeTimers()
    try {
      serve(panel())
      const root = await mount()
      api.getPermissionPanel.mockRejectedValueOnce(new Error('offline'))
      reload()
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
      expect(q(root, `row-${NET}`)).not.toBeNull()
      await vi.advanceTimersByTimeAsync(10000)
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(3)
      // Back to normal: no more polling for a finished scan.
      await vi.advanceTimersByTimeAsync(60000)
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(3)
    } finally {
      vi.useRealTimers()
    }
  })

  it('drops the count of uses while undecided when it cannot be read again after a decision', async () => {
    serve(panel({ rows: [row({ state: 'undecided', condition: null })] }), {
      pending: {
        incomplete: [],
        first_use: [{ plugin_id: 'demo', permission: NET, at: localDay(2026, 11, 27), count: 4, count_is_lower_bound: false }],
      },
    })
    const root = await mount()
    expect(q(root, `first-use-${NET}`)).not.toBeNull()
    api.getPendingPermissions.mockRejectedValue(new Error('offline'))
    // Allowed, then back to undecided, with the list unreadable in between.
    api.decidePermission.mockResolvedValue(panel({ rows: [row({ state: 'undecided', condition: null })] }))
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(q(root, `first-use-${NET}`)).toBeNull()
  })

  it('drops the incomplete mark with the counts when a save cannot read the pending list again', async () => {
    serve(panel({ rows: [row({ state: 'undecided', condition: null })] }), {
      pending: { incomplete: ['demo'], first_use: [] },
    })
    const root = await mount()
    expect(q(root, 'incomplete')).not.toBeNull()
    api.getPendingPermissions.mockRejectedValue(new Error('offline'))
    api.decidePermission.mockResolvedValue(panel())
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(q(root, 'incomplete')).toBeNull()
  })

  it('reads again right after a failed save, also while a failed refresh waits for its retry', async () => {
    vi.useFakeTimers()
    try {
      serve(panel({ rows: [row({ state: 'undecided', condition: null })] }))
      const root = await mount()
      api.getPermissionPanel.mockRejectedValueOnce(new Error('offline'))
      reload()
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(2)
      // A save before the retry pauses it, and fails: the panel is read at once.
      api.decidePermission.mockRejectedValueOnce(new Error('x'))
      q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
      await flush()
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(3)
      // That read worked: no retry is left waiting.
      await vi.advanceTimersByTimeAsync(60000)
      expect(api.getPermissionPanel).toHaveBeenCalledTimes(3)
    } finally {
      vi.useRealTimers()
    }
  })

  it('says when the scan failed and does not claim there are no blind spots', async () => {
    serve(panel({ analysis: { ...panel().analysis, status: 'failed' } }))
    const root = await mount()
    expect(q(root, 'notice-scan-failed')).not.toBeNull()
    expect(q(root, 'blind-spots')).toBeNull()
  })

  it('shows no "nothing hard to see" card after a finished scan with nothing to count', async () => {
    serve(panel())
    const root = await mount()
    expect(q(root, 'blind-spots')).toBeNull()
    expect(q(root, 'notice-scan-partial')).toBeNull()
  })

  it('reads the uses while undecided again after a decision', async () => {
    serve(panel({ rows: [row({ state: 'undecided', condition: null })] }), {
      pending: {
        incomplete: [],
        first_use: [{ plugin_id: 'demo', permission: NET, at: localDay(2026, 11, 27), count: 4, count_is_lower_bound: false }],
      },
    })
    const root = await mount()
    expect(q(root, `first-use-${NET}`)).not.toBeNull()
    api.getPendingPermissions.mockResolvedValue({ first_use: [], incomplete: [] })
    api.decidePermission.mockResolvedValue(panel({ rows: [row({ state: 'undecided', condition: null })] }))
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(q(root, `first-use-${NET}`)).toBeNull()
  })

  it('opens a folded tier when everything is expanded and keeps it open when collapsed', async () => {
    serve(panel({
      rows: [row({ permission: 'plugin_sdk.models:invoke', tier: 'low' })],
      tiers: [
        { tier: 'high', count: 0, collapsed: false },
        { tier: 'medium', count: 0, collapsed: false },
        { tier: 'low', count: 1, collapsed: true },
      ],
    }))
    const root = await mount()
    q(root, 'expand-all')!.click()
    await flush()
    expect(q(root, 'row-plugin_sdk.models:invoke')).not.toBeNull()
    expect(q(root, 'scan-files')).not.toBeNull()
    q(root, 'expand-all')!.click()
    await flush()
    expect(q(root, 'scan-files')).toBeNull()
    expect(q(root, 'row-plugin_sdk.models:invoke')).not.toBeNull()
  })

  it('treats a response of another shape as not loaded', async () => {
    serve(panel())
    api.getPermissionPanel.mockResolvedValue({})
    api.getPermissionCatalog.mockResolvedValue({})
    api.getPermissionAuditHistory.mockResolvedValue({})
    api.getPendingPermissions.mockResolvedValue({})
    const root = await mount()
    expect(root.textContent).toContain('pluginConsent.tab.loadFailed')
  })

  it('stays usable when only the optional sources answer with another shape', async () => {
    serve(panel({ rows: [row({ permission: MEMORY, state: 'undecided' })] }))
    api.getPermissionCatalog.mockResolvedValue({})
    api.getPermissionAuditHistory.mockResolvedValue({})
    api.getPendingPermissions.mockResolvedValue({})
    const root = await mount()
    expect(q(root, `row-${MEMORY}`)).not.toBeNull()
  })

  it('shows the manifest table as TOML', async () => {
    serve(panel({
      developer: {
        findings: {},
        blind_spots: [],
        not_analyzed: [],
        manifest_permissions: { require: { [NET]: { reason: 'fetch', hosts: ['a.example'] } } },
      },
    }))
    const root = await mount()
    expect(root.querySelector('.perm-dev__toml')!.textContent).toBe(
      '[permissions.require]\n"system.network:connect" = { reason = "fetch", hosts = ["a.example"] }',
    )
  })

  it('folds a tier the server marks collapsed until clicked', async () => {
    serve(panel({
      rows: [row({ permission: 'plugin_sdk.models:invoke', tier: 'low' })],
      tiers: [
        { tier: 'high', count: 0, collapsed: false },
        { tier: 'medium', count: 0, collapsed: false },
        { tier: 'low', count: 1, collapsed: true },
      ],
    }))
    const root = await mount()
    expect(q(root, 'row-plugin_sdk.models:invoke')).toBeNull()
    q(root, 'folded-low')!.click()
    await flush()
    expect(q(root, 'row-plugin_sdk.models:invoke')).not.toBeNull()
  })

  it('stays usable when the optional sources fail', async () => {
    serve(panel())
    api.getPermissionCatalog.mockRejectedValue(new Error('x'))
    api.getPermissionAuditHistory.mockRejectedValue(new Error('x'))
    api.getPendingPermissions.mockRejectedValue(new Error('x'))
    const root = await mount()
    expect(q(root, `row-${NET}`)).not.toBeNull()
    expect(q(root, `usage-${NET}`)).toBeNull()
  })

  it('offers a retry when the panel cannot be loaded', async () => {
    serve(panel())
    api.getPermissionPanel.mockRejectedValueOnce(new Error('x'))
    const root = await mount()
    expect(root.textContent).toContain('pluginConsent.tab.loadFailed')
    root.querySelector('button')!.click()
    await flush()
    expect(q(root, `row-${NET}`)).not.toBeNull()
  })
})

describe('PluginPermissions tab: plain look and stable rows', () => {
  /** Classes that only say whether a place is filled or greyed out. */
  const STATE_CLASSES = new Set(['perm-hidden', 'is-off', 'perm-muted'])
  /**
   * The row's lines and the items on its title line, in order: the same list
   * means no line came or went. Words inside a line may change; every line is
   * one fixed line high.
   */
  const shape = (el: HTMLElement) =>
    [...el.querySelectorAll('.perm-cell, .perm-cell > *, .perm-facts > *, .perm-cell__title > *, .perm-cell__buttons > *')].map(
      (node) => `${node.tagName}.${[...node.classList].filter((c) => !STATE_CLASSES.has(c)).join('.')}`,
    )
  /** Every element under the row's facts, links counted as text: the same list means the same words take the same room. */
  const deepShape = (el: HTMLElement) =>
    [...el.querySelectorAll('.perm-facts > p, .perm-facts > p *')].map(
      (node) => `${node.tagName === 'A' ? 'SPAN' : node.tagName}.${[...node.classList].filter((c) => !STATE_CLASSES.has(c)).join('.')}`,
    )
  const ENV = 'system.env:read'
  const noneCounts = { total: 0, granted: 0, denied: 0, undecided: 0, undeclared_found: 0 }

  it('keeps the tier colour off the rows and their tags, and says "not explained" in plain words', async () => {
    serve(panel({
      rows: [
        row(),
        row({ permission: ENV, declared: null, reconcile: 'undeclared', state: 'undecided', condition: null }),
      ],
    }))
    const root = await mount()
    const declared = q(root, `row-${NET}`)!
    // Only the bar (the row itself) and the tier title carry the tier.
    expect(declared.querySelectorAll('[data-tier]')).toHaveLength(0)
    expect(declared.querySelector('.perm-tag--tier')).toBeNull()
    const found = q(root, `row-${ENV}`)!
    expect(found.querySelector('.perm-cell--alert')).toBeNull()
    expect(found.querySelector('.perm-cell__warn')!.textContent).toContain('pluginConsent.tab.undeclaredWarning')
  })

  it('drops the hints that do not help to decide and moves the scan counts to the developer details', async () => {
    serve(panel())
    const root = await mount()
    const text = root.textContent!
    for (const key of ['declaredHint', 'collapsedByDefault', 'tierAlways', 'developer.subtitle', 'blindSpots.none']) {
      expect(text).not.toContain(`pluginConsent.tab.${key}`)
    }
    expect(q(root, 'expand-all')).not.toBeNull()
    expect(q(root, 'scan-found')!.textContent).toContain('pluginConsent.tab.foundByScan')
    expect(q(root, `row-${NET}`)!.textContent).not.toContain('pluginConsent.tab.scanSummary')
    expect(q(root, `dev-scan-${NET}`)!.textContent).toContain('pluginConsent.tab.scanSummary {"files":1,"sites":2}')
  })

  it('shows one sentence for a plugin that needs no permission, and keeps the developer details', async () => {
    serve(panel({ rows: [], counts: noneCounts, tiers: [] }))
    const root = await mount()
    expect(q(root, 'no-permission')!.textContent!.trim()).toBe('pluginConsent.tab.noPermission')
    expect(root.querySelector('.perm-safe')!.textContent).toBe('pluginConsent.tab.safe')
    for (const test of ['summary', 'tier-high', 'tier-medium', 'tier-low', 'blind-spots', 'expand-all']) {
      expect(q(root, test)).toBeNull()
    }
    expect(root.querySelector('.perm-head')).toBeNull()
    expect(q(root, 'developer')).not.toBeNull()
  })

  it('does not say "needs no permission" when the scan has files it cannot see into', async () => {
    serve(panel({
      rows: [],
      counts: noneCounts,
      blind_spots: { files: [{ file: 'a.py', count: 1, types: { code_exec: 1 }, high_risk: false }], counted: 1, not_analyzed_files: 0 },
    }))
    const root = await mount()
    expect(q(root, 'no-permission')).toBeNull()
    expect(q(root, 'blind-spots')!.textContent).toContain('a.py')
  })

  it('keeps "Stop plugin" for a running plugin that needs no permission', async () => {
    serve(panel({ rows: [], counts: noneCounts, tiers: [] }))
    const root = await mount()
    expect(q(root, 'summary')).toBeNull()
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValueOnce('confirm' as never)
    vi.spyOn(ElMessage, 'success').mockImplementation(() => ({ close: () => {} }) as never)
    q(root, 'stop-plugin')!.click()
    await flush()
    expect(pluginStore.stop).toHaveBeenCalled()
    pluginStore.status = 'stopped'
    expect(q(await mount(), 'run-controls')).toBeNull()
  })

  it('says under "needs no permission" how many files the scan does not read, only when there are some', async () => {
    serve(panel({ rows: [], counts: noneCounts, blind_spots: { files: [], counted: 0, not_analyzed_files: 4 } }))
    const root = await mount()
    expect(q(root, 'no-permission-not-analyzed')!.textContent).toContain('pluginConsent.tab.blindSpots.notAnalyzed {"n":4}')
    // Said once: the developer details do not repeat it on this view.
    expect(root.querySelector('[data-test="not-analyzed"]')).toBeNull()
    serve(panel({ rows: [], counts: noneCounts }))
    const none = await mount()
    expect(q(none, 'no-permission')).not.toBeNull()
    expect(q(none, 'no-permission-not-analyzed')).toBeNull()
    // The full layout keeps it in the developer details only.
    serve(panel({ blind_spots: { files: [], counted: 0, not_analyzed_files: 4 } }))
    expect(q(await mount(), 'no-permission-not-analyzed')).toBeNull()
  })

  it('does not say "needs no permission" while the scan is still running', async () => {
    serve(panel({ rows: [], counts: noneCounts, analysis: { ...panel().analysis, status: 'running' } }))
    const root = await mount()
    expect(q(root, 'no-permission')).toBeNull()
    expect(q(root, 'summary')).not.toBeNull()
    expect(q(root, 'notice-scan-pending')).not.toBeNull()
  })

  it('shows "when it may" greyed out until the item is allowed', async () => {
    serve(panel({ rows: [row({ state: 'undecided', condition: null })] }))
    const root = await mount()
    expect(q(root, `condition-${NET}`)).toBeNull()
    const off = q(root, `condition-off-${NET}`)!
    expect(off.classList).toContain('is-off')
    expect((q(root, `condition-select-${NET}`) as HTMLSelectElement).disabled).toBe(true)
  })

  it('says why "any time" is locked only once the item is allowed, keeping its place before', async () => {
    serve(panel({ rows: [row({ state: 'undecided', condition: null, anytime_allowed: false })] }))
    api.decidePermission.mockResolvedValue(panel({ rows: [row({ anytime_allowed: false })] }))
    const root = await mount()
    const lock = () => q(root, `condition-lock-${NET}`)!
    expect(lock().classList).toContain('perm-hidden')
    expect(lock().getAttribute('aria-hidden')).toBe('true')
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(lock().classList).not.toContain('perm-hidden')
    expect(lock().getAttribute('aria-hidden')).toBeNull()
  })

  it('keeps every element of a declared row in place when it is allowed, refused and allowed again', async () => {
    const at = (state: 'granted' | 'denied' | 'undecided') =>
      panel({ rows: [row({ state, condition: state === 'granted' ? 'in_use' : null })] })
    serve(at('undecided'), {
      pending: {
        incomplete: [],
        first_use: [{ plugin_id: 'demo', permission: NET, at: '2026-11-27T10:00:00Z', count: 2, count_is_lower_bound: false }],
      },
    })
    const root = await mount()
    // Undecided: tag, greyed "when it may", "unused for 30 days" and the uses while undecided are all shown.
    expect(q(root, 'undecided')).not.toBeNull()
    expect(q(root, `usage-${NET}`)).not.toBeNull()
    expect(q(root, `first-use-${NET}`)).not.toBeNull()
    const before = shape(q(root, `row-${NET}`)!)
    const deepBefore = deepShape(q(root, `row-${NET}`)!)
    api.getPendingPermissions.mockResolvedValue({ first_use: [], incomplete: [] })

    api.decidePermission.mockResolvedValue(at('granted'))
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    // The words went away; their places did not.
    expect(q(root, 'undecided')).toBeNull()
    expect(q(root, 'undecided-slot')!.classList).toContain('perm-hidden')
    expect(q(root, `usage-slot-${NET}`)).not.toBeNull()
    expect(q(root, `first-use-slot-${NET}`)).not.toBeNull()
    expect(q(root, `condition-${NET}`)).not.toBeNull()
    expect(shape(q(root, `row-${NET}`)!)).toEqual(before)
    // The stand-ins are invisible copies of the lines they replace, so a line
    // that ran over two lines keeps both; the copy cannot be clicked.
    const slot = q(root, `first-use-slot-${NET}`)!
    expect(slot.textContent).toContain('pluginConsent.tab.firstUse {"n":2}')
    expect(slot.getAttribute('aria-hidden')).toBe('true')
    expect(slot.querySelector('a')).toBeNull()
    expect(q(root, `usage-slot-${NET}`)!.textContent).toContain('pluginConsent.tab.unused30d')
    expect(deepShape(q(root, `row-${NET}`)!)).toEqual(deepBefore)

    api.decidePermission.mockResolvedValue(at('denied'))
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(q(root, `condition-off-${NET}`)).not.toBeNull()
    expect(shape(q(root, `row-${NET}`)!)).toEqual(before)

    api.decidePermission.mockResolvedValue(at('granted'))
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(shape(q(root, `row-${NET}`)!)).toEqual(before)
  })

  it('keeps the place of the last-use line that only shows once an allowed item is refused', async () => {
    // Allowed recently: nothing to say about use. Refused: "unused for 30 days".
    const at = (state: 'granted' | 'denied') =>
      panel({ rows: [row({ state, condition: state === 'granted' ? 'in_use' : null, unused_30d: false })] })
    serve(at('granted'))
    const root = await mount()
    expect(q(root, `usage-${NET}`)).toBeNull()
    expect(q(root, `usage-slot-${NET}`)).not.toBeNull()
    const before = shape(q(root, `row-${NET}`)!)
    api.decidePermission.mockResolvedValue(at('denied'))
    q(root, `switch-${NET}`)!.dispatchEvent(new Event('change'))
    await flush()
    expect(q(root, `usage-${NET}`)!.querySelector('[data-test="unused30d"]')).not.toBeNull()
    expect(shape(q(root, `row-${NET}`)!)).toEqual(before)
  })

  it('has no empty last-use line on an item whose uses are not recorded', async () => {
    serve(panel({ rows: [row({ usage_tracked: false })] }))
    const root = await mount()
    expect(q(root, `usage-slot-${NET}`)).toBeNull()
  })

  it('keeps the place of "uses while undecided" on the item that can go back to undecided', async () => {
    const at = (state: 'granted' | 'undecided') =>
      panel({ rows: [row({ permission: PUSH, tier: 'medium', enforced: false, declared: null, reconcile: 'undeclared', state })] })
    serve(at('granted'))
    const root = await mount()
    const before = shape(q(root, `row-${PUSH}`)!)
    expect(q(root, `first-use-slot-${PUSH}`)).not.toBeNull()
    api.clearPermission.mockResolvedValue(at('undecided'))
    api.getPendingPermissions.mockResolvedValue({
      incomplete: [],
      first_use: [{ plugin_id: 'demo', permission: PUSH, at: '2026-11-27T10:00:00Z', count: 2, count_is_lower_bound: false }],
    })
    q(root, `undecide-${PUSH}`)!.click()
    await flush()
    expect(q(root, `first-use-${PUSH}`)).not.toBeNull()
    expect(shape(q(root, `row-${PUSH}`)!)).toEqual(before)
  })

  it('keeps a found-only row in place when it is allowed and refused', async () => {
    const at = (state: 'granted' | 'denied' | 'undecided') =>
      panel({
        rows: [row({ permission: ENV, declared: null, reconcile: 'undeclared', state, condition: state === 'granted' ? 'in_use' : null })],
      })
    serve(at('undecided'))
    const root = await mount()
    const before = shape(q(root, `row-${ENV}`)!)
    api.decidePermission.mockResolvedValue(at('granted'))
    q(root, `allow-${ENV}`)!.click()
    await flush()
    expect(shape(q(root, `row-${ENV}`)!)).toEqual(before)
    api.decidePermission.mockResolvedValue(at('denied'))
    q(root, `refuse-${ENV}`)!.click()
    await flush()
    expect(shape(q(root, `row-${ENV}`)!)).toEqual(before)
  })

  it('keeps "back to undecided" in place, disabled, on the disclosure-only item until it is allowed', async () => {
    const at = (state: 'granted' | 'undecided') =>
      panel({ rows: [row({ permission: PUSH, tier: 'medium', enforced: false, declared: null, reconcile: 'undeclared', state })] })
    serve(at('undecided'))
    const root = await mount()
    const before = shape(q(root, `row-${PUSH}`)!)
    expect((q(root, `undecide-off-${PUSH}`) as HTMLButtonElement).disabled).toBe(true)
    api.decidePermission.mockResolvedValue(at('granted'))
    q(root, `allow-${PUSH}`)!.click()
    await flush()
    expect((q(root, `undecide-${PUSH}`) as HTMLButtonElement).disabled).toBe(false)
    expect(shape(q(root, `row-${PUSH}`)!)).toEqual(before)
    api.clearPermission.mockResolvedValue(at('undecided'))
    q(root, `undecide-${PUSH}`)!.click()
    await flush()
    expect(api.clearPermission).toHaveBeenCalledWith('demo', PUSH)
    expect(shape(q(root, `row-${PUSH}`)!)).toEqual(before)
  })

  it('shows "would be blocked" as a tag, not as words in the line', async () => {
    serve(panel({ rows: [row({ last_used: { at: '2026-11-01T10:00:00Z', origin_kind: null, outcome: 'would_block' } })] }))
    const root = await mount()
    const tag = q(root, `usage-${NET}`)!.querySelector('[data-test="would-block"]')!
    expect(tag.classList).toContain('perm-tag')
    expect(tag.textContent).toBe('pluginConsent.tab.wouldBlock')
  })
})
