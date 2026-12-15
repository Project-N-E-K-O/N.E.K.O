// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick } from 'vue'
import { AxiosError, AxiosHeaders } from 'axios'
import { ElMessage } from 'element-plus'
import PrivacyOverview from './PrivacyOverview.vue'
import type { PrivacyGroupDetail, PrivacyOverview as Overview } from '@/api/pluginPermissions'
import { detail, ENV, item, MEMORY, NET, overview, plugin, PUSH, SPAWN } from '@/utils/privacyPage.fixtures'
import { panel, row } from '@/utils/permissionTab.fixtures'
import { overviewSections } from '@/utils/privacyPage'
import { allPluginConsentMessages } from '@/i18n/plugin-consent/testing'

const api = vi.hoisted(() => ({
  getPrivacyOverview: vi.fn(),
  getPrivacyGroup: vi.fn(),
  getPermissionCatalog: vi.fn(),
  getPermissionPanel: vi.fn(),
  getPendingPermissions: vi.fn(),
  decidePermission: vi.fn(),
  clearPermission: vi.fn(),
}))
vi.mock('@/api/pluginPermissions', () => api)
vi.mock('vue-router', () => ({ useRoute: () => ({ name: 'PrivacyOverview' }) }))
const pluginStore = vi.hoisted(() => ({
  pluginSummariesWithStatus: [{ id: 'diary', name: 'Diary' }] as Array<{ id: string; name: string }>,
  fetchPluginSummaries: vi.fn().mockResolvedValue(undefined),
}))
vi.mock('@/stores/plugin', () => ({ usePluginStore: () => pluginStore }))
const knownWord = vi.hoisted(() => (key: string) => /^pluginConsent\.privacy\.groups\.(memory|conversations)$/.test(key) || key.startsWith('pluginConsent.capabilities.'))
vi.mock('@/i18n', () => ({
  hasConsentWord: knownWord,
  messageKeyReady: async (key: string) => key,
  ensurePluginConsentMessages: async () => {},
  i18n: { global: { t: (key: string) => key } },
  localeLoadState: { pending: null },
}))
// Keys that exist: the two personal data names and the permission titles.
vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key} ${JSON.stringify(params)}` : key,
    te: knownWord,
  }),
}))

const flush = async () => {
  for (let n = 0; n < 10; n++) await nextTick()
}
const apps: Array<ReturnType<typeof createApp>> = []
async function mount() {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(PrivacyOverview)
  app.component(
    'el-button',
    defineComponent({
      emits: ['click'],
      setup: (_, { slots, emit, attrs }) => () => h('button', { ...attrs, onClick: () => emit('click') }, slots.default?.()),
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
  app.component(
    'router-link',
    defineComponent({
      props: { to: [String, Object] },
      setup: (props, { slots, attrs }) => () => h('a', { ...attrs, href: typeof props.to === 'string' ? props.to : `${props.to?.path}?tab=${props.to?.query?.tab}` }, slots.default?.()),
    }),
  )
  app.mount(root)
  apps.push(app)
  await flush()
  return root
}
const q = (root: HTMLElement, test: string) => root.querySelector(`[data-test="${test}"]`) as HTMLElement | null
/** Opens (or closes) a row: a kind of data, or the records at the end. */
async function fold(details: Element | null, open = true) {
  ;(details as HTMLDetailsElement).open = open
  details!.dispatchEvent(new Event('toggle'))
  await flush()
}
const openGroup = (root: HTMLElement, group: string) => fold(q(root, `fold-${group}`))
/** With the first kind of data open. */
async function mountOpen() {
  const root = await mount()
  await fold(root.querySelector('[data-test^="fold-"]'))
  return root
}
/** With the records open. */
async function mountRecent() {
  const root = await mount()
  await fold(q(root, 'recent')!.querySelector('details'))
  await flush()
  await flush()
  return root
}
const qa = (root: HTMLElement, test: string) => Array.from(root.querySelectorAll(`[data-test="${test}"]`)) as HTMLElement[]

const catalog = {
  tiers: [],
  permissions: {
    [MEMORY]: { tier: 'high', enforced: true, lock: true, privacy_group: 'memory' },
    [NET]: { tier: 'high', enforced: true, lock: false, privacy_group: 'network' },
  },
  blind_spot_tiers: {},
  privacy_groups: [
    { group: 'memory', permissions: [MEMORY], tier: 'high', partial_block: true },
    { group: 'conversations', permissions: ['plugin_sdk.main_agent.conversations:read'], tier: 'high', partial_block: true },
    { group: 'network', permissions: [NET], tier: 'high', partial_block: false },
    { group: 'process_env', permissions: [SPAWN, ENV], tier: 'high', partial_block: false },
    { group: 'fs_read', permissions: ['system.fs:read'], tier: 'medium', partial_block: false },
    { group: 'listen', permissions: ['system.network:listen'], tier: 'low', partial_block: false },
    { group: 'models', permissions: ['plugin_sdk.models:invoke'], tier: 'low', partial_block: false },
    { group: 'messages', permissions: [PUSH], tier: 'medium', partial_block: false },
  ],
}

function serve(data: Overview = overview(), groups: Record<string, PrivacyGroupDetail> = {}) {
  api.getPrivacyOverview.mockResolvedValue(data)
  api.getPermissionCatalog.mockResolvedValue(catalog)
  api.getPendingPermissions.mockResolvedValue({ first_use: [], incomplete: [] })
  api.getPrivacyGroup.mockImplementation(async (group: string) => groups[group] ?? detail({ group, plugins: [], recent: [] }))
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.spyOn(ElMessage, 'error').mockImplementation(() => ({ close: () => {} }) as never)
})
afterEach(() => {
  for (const app of apps.splice(0)) app.unmount()
  document.body.innerHTML = ''
})

describe('PrivacyOverview: overview', () => {
  it('shows a retry when the overview cannot be read, or has another shape', async () => {
    api.getPrivacyOverview.mockRejectedValueOnce(new Error('down'))
    api.getPermissionCatalog.mockResolvedValue(catalog)
    api.getPendingPermissions.mockRejectedValue(new Error('down'))
    const root = await mount()
    expect(q(root, 'overview-failed')).not.toBeNull()
    expect(q(root, 'recent')).toBeNull()
    serve()
    q(root, 'overview-failed')!.querySelector('button')!.click()
    await flush()
    expect(q(root, 'overview-failed')).toBeNull()
    expect(q(root, 'group-memory')).not.toBeNull()

    api.getPrivacyOverview.mockResolvedValueOnce({ groups: [] })
    const stub = await mount()
    expect(q(stub, 'overview-failed')).not.toBeNull()
  })

  it('rows by data: name, count, latest use and the partial block note', async () => {
    serve()
    const root = await mount()
    // Closed until opened, and read only then.
    expect((q(root, 'fold-memory') as HTMLDetailsElement).open).toBe(false)
    expect(api.getPrivacyGroup).not.toHaveBeenCalled()
    const memory = q(root, 'group-memory')!
    expect(memory.textContent).toContain('pluginConsent.privacy.groups.memory')
    expect(memory.textContent).toContain('pluginConsent.privacy.count.read {"n":3}')
    expect(memory.textContent).toContain('pluginConsent.privacy.latest')
    expect(memory.querySelector('[data-test="partial-block"]')).not.toBeNull()
    // Other data reads "N plugins"; none says so; no latest use claims nothing.
    expect(q(root, 'group-fs_read')!.textContent).toContain('pluginConsent.privacy.count.use {"n":2}')
    const network = q(root, 'group-network')!
    expect(network.textContent).toContain('pluginConsent.privacy.count.none')
    expect(network.textContent).toContain('pluginConsent.privacy.latestNone')
    expect(network.querySelector('[data-test="partial-block"]')).toBeNull()
    // A group without a name of its own is its permissions' names.
    expect(network.textContent).toContain('pluginConsent.capabilities.system_network_connect.title')
  })

  it('names the latest user from the plugin list when the detail does not', async () => {
    serve(overview({ groups: [{ group: 'network', tier: 'high', plugins: 1, latest: { plugin_id: 'diary', at: '2026-11-28T03:00:00Z' }, partial_block: false }] }))
    const root = await mount()
    expect(q(root, 'group-network')!.textContent).toContain('"plugin":"Diary"')
  })

  it('groups the kinds of data by how risky they are, all of them in sight', async () => {
    serve()
    const root = await mount()
    expect([...root.querySelectorAll('section[data-tier]')].map((section) => [
      section.getAttribute('data-tier'), section.querySelectorAll('[data-test^="fold-"]').length,
    ])).toEqual(overviewSections(overview()).map((section) => [section.tier, section.groups.length]))
    expect(q(root, 'group-listen')).not.toBeNull()
  })

  it('shows "needs you" with the non-empty parts only, and nothing when empty', async () => {
    serve()
    const empty = await mount()
    expect(q(empty, 'pending')).toBeNull()
    serve(overview({ pending: { to_confirm: 2, upgraded: 1, inferred: 0, first_use: 0 } }))
    const root = await mount()
    expect(q(root, 'pending-to_confirm')!.textContent).toContain('{"n":2}')
    expect(q(root, 'pending-upgraded')).not.toBeNull()
    expect(q(root, 'pending-inferred')).toBeNull()
    expect(q(root, 'pending-go')!.getAttribute('href')).toBe('/plugins')

    // Which plugins they are is known: each leads to its own permissions.
    api.getPendingPermissions.mockResolvedValue({ to_confirm: [{ plugin_id: 'diary', items: [NET] }], first_use: [], incomplete: [] })
    const named = await mount()
    expect(q(named, 'pending-go')).toBeNull()
    expect(q(named, 'pending-plugin-diary')!.textContent).toBe('Diary')
    expect(q(named, 'pending-plugin-diary')!.getAttribute('href')).toBe('/plugins/diary?tab=permissions')
  })

  it('leaves out an answer about what waits that comes back after a later one', async () => {
    serve(overview({ pending: { to_confirm: 1, upgraded: 0, inferred: 0, first_use: 0 } }), { memory: detail({ plugins: [plugin()] }) })
    let late: (value: unknown) => void = () => {}
    api.getPendingPermissions.mockImplementationOnce(() => new Promise((resolve) => { late = resolve }))
    api.getPendingPermissions.mockResolvedValue({ to_confirm: [{ plugin_id: 'diary', items: [NET] }], first_use: [], incomplete: [] })
    const root = await mountOpen()
    // A switch here reads it again.
    ;(q(root, `switch-weather-${MEMORY}`) as HTMLInputElement).dispatchEvent(new Event('change'))
    await flush()
    expect(api.getPendingPermissions).toHaveBeenCalledTimes(2)
    expect(q(root, 'pending-plugin-diary')).not.toBeNull()
    late({ to_confirm: [{ plugin_id: 'translate', items: [NET] }], first_use: [], incomplete: [] })
    await flush()
    expect(q(root, 'pending-plugin-translate')).toBeNull()
    expect(q(root, 'pending-plugin-diary')).not.toBeNull()
  })

  it('says when checks are off and when declarations could not be read', async () => {
    serve()
    const plain = await mount()
    expect(q(plain, 'checks-disabled')).toBeNull()
    expect(q(plain, 'incomplete')).toBeNull()
    serve(overview({ checks_disabled: true, incomplete: ['a', 'b'] }))
    const root = await mount()
    expect(q(root, 'checks-disabled')).not.toBeNull()
    expect(q(root, 'incomplete')!.textContent).toContain('{"n":2}')
  })

  it('states each read-and-send combination as a fact', async () => {
    serve(overview({ combos: [{ plugin_id: 'diary', reads: [MEMORY], sends: [NET] }] }))
    const root = await mount()
    const combo = q(root, 'combo')!
    expect(combo.textContent).toContain('"plugin":"Diary"')
    expect(combo.textContent).toContain('"reads":"pluginConsent.privacy.groups.memory"')
    expect(combo.textContent).toContain('"sends":"pluginConsent.capabilities.system_network_connect.title"')
  })
})

describe('PrivacyOverview: detail', () => {
  it('opens one kind after another, each staying open, and reads each once', async () => {
    serve()
    const root = await mount()
    await openGroup(root, 'memory')
    expect(api.getPrivacyGroup).toHaveBeenLastCalledWith('memory')
    expect(q(root, 'detail-memory')!.querySelector('[data-test="personal-note"]')).not.toBeNull()
    await openGroup(root, 'fs_read')
    expect(api.getPrivacyGroup).toHaveBeenLastCalledWith('fs_read')
    expect(q(root, 'detail-fs_read')!.querySelector('[data-test="personal-note"]')).toBeNull()
    expect(q(root, 'detail-fs_read')!.querySelector('[data-test="detail-empty"]')).not.toBeNull()
    expect((q(root, 'fold-memory') as HTMLDetailsElement).open).toBe(true)
    await fold(q(root, 'fold-memory'), false)
    await openGroup(root, 'memory')
    expect(api.getPrivacyGroup).toHaveBeenCalledTimes(2)
  })

  it('keeps each kind’s answer its own when they come back out of order', async () => {
    serve()
    let release: (value: PrivacyGroupDetail) => void = () => {}
    api.getPrivacyGroup.mockImplementationOnce(() => new Promise((resolve) => { release = resolve }))
    const root = await mount()
    await openGroup(root, 'memory')
    await openGroup(root, 'fs_read')
    expect(q(root, 'detail-fs_read')!.querySelector('[data-test="detail-empty"]')).not.toBeNull()
    release(detail({ group: 'memory', plugins: [plugin()] }))
    await flush()
    expect(q(root, 'detail-memory')!.querySelector(`[data-test="plugin-weather-${MEMORY}"]`)).not.toBeNull()
    expect(q(root, 'detail-fs_read')!.querySelector('[data-test="detail-empty"]')).not.toBeNull()
  })

  it('shows a retry when the detail cannot be read', async () => {
    serve()
    api.getPrivacyGroup.mockRejectedValueOnce(new Error('down'))
    const root = await mountOpen()
    expect(q(root, 'detail-failed')).not.toBeNull()
    q(root, 'detail-failed')!.querySelector('button')!.click()
    await flush()
    expect(q(root, 'detail-failed')).toBeNull()
  })

  it('one line per plugin: when it may, last use, uses in 7 days, tags', async () => {
    const memory = detail({
      plugins: [
        plugin({ items: [item({ uses_7d: 12, last_used: { at: '2026-11-28T06:00:00Z', origin_kind: 'chat_tool', outcome: 'allowed' } })] }),
        plugin({ plugin_id: 'diary', name: 'Diary', items: [item({ legacy_any: true, condition: 'anytime' })] }),
        plugin({ plugin_id: 'old', name: 'Old', items: [item({ unused_30d: true })] }),
        plugin({ plugin_id: 'translate', name: 'Translate', has_permission: false, items: [item({ state: 'undecided', condition: null })] }),
        plugin({ plugin_id: 'gone', name: 'Gone', installed: false, has_permission: false, items: [item({ state: null, condition: null, last_used: { at: '2026-11-20T00:00:00Z', origin_kind: null, outcome: 'allowed' } })] }),
      ],
    })
    serve(overview(), { memory })
    const root = await mountOpen()
    const line = (id: string) => q(root, `plugin-${id}-${MEMORY}`)!
    // "Self-reported" is a developer detail of the permission tab, not a line here.
    expect(q(root, 'condition-note')).toBeNull()
    expect(root.textContent).not.toContain('pluginConsent.tab.condition.selfReported')
    expect(line('weather').querySelector('[data-test="condition"]')!.textContent).toContain('pluginConsent.tab.condition.in_use')
    expect(line('weather').querySelector('[data-test="usage"]')!.textContent).toContain('pluginConsent.tab.lastUse')
    expect(line('weather').querySelector('[data-test="usage"]')!.textContent).toContain('pluginConsent.privacy.detail.week {"n":12}')
    expect(line('diary').querySelector('[data-test="legacy"]')).not.toBeNull()
    expect(line('diary').querySelector('[data-test="condition"]')).toBeNull()
    expect(line('old').querySelector('[data-test="suggest-off"]')).not.toBeNull()
    expect(line('old').querySelector('[data-test="usage"]')!.textContent).toContain('pluginConsent.tab.unused30d')
    expect(line('weather').querySelector('[data-test="suggest-off"]')).toBeNull()
    expect(line('translate').querySelector('[data-test="no-permission"]')).not.toBeNull()
    expect(line('translate').querySelector('[data-test="undecided"]')).not.toBeNull()
    expect(line('gone').querySelector('[data-test="uninstalled"]')).not.toBeNull()
    expect(line('gone').querySelector('input')).toBeNull()
    expect((line('weather').querySelector('input') as HTMLInputElement).checked).toBe(true)
    expect((line('translate').querySelector('input') as HTMLInputElement).checked).toBe(false)
  })

  it('shows no use at all for items whose uses are not recorded', async () => {
    serve(overview(), {
      memory: detail({ plugins: [plugin({ items: [item({ usage_tracked: false, enforced: false, uses_7d: 9, unused_30d: null })] })] }),
    })
    const root = await mountOpen()
    const line = q(root, `plugin-weather-${MEMORY}`)!
    expect(line.querySelector('[data-test="usage"]')).toBeNull()
    expect(line.querySelector('[data-test="enforcement"]')!.textContent).toContain('pluginConsent.tab.notEnforcedNotTracked')
  })

  it('says "at least" while the history is shorter than 7 days', async () => {
    const recentHistory = { since: new Date(Date.now() - 2 * 86400000).toISOString(), covers_30d: false, last_use_since: null, last_use_covers_30d: false }
    serve(overview(), { memory: detail({ history: recentHistory, plugins: [plugin({ items: [item({ uses_7d: 3 })] })] }) })
    const root = await mountOpen()
    expect(q(root, `plugin-weather-${MEMORY}`)!.textContent).toContain('pluginConsent.privacy.detail.weekAtLeast {"n":3}')
  })

  it('names the permission from the lines when the catalog cannot be read', async () => {
    serve(overview({ groups: [{ group: 'process_env', tier: 'high', plugins: 1, latest: null, partial_block: false }] }), {
      process_env: detail({ group: 'process_env', partial_block: false, plugins: [plugin({ items: [item({ permission: SPAWN }), item({ permission: ENV })] })] }),
    })
    api.getPermissionCatalog.mockRejectedValue(new Error('down'))
    const root = await mountOpen()
    expect(q(root, `plugin-weather-${SPAWN}`)!.textContent).toContain('pluginConsent.capabilities.system_process_spawn.title')
    expect(q(root, `plugin-weather-${ENV}`)!.textContent).toContain('pluginConsent.capabilities.system_env_read.title')
  })

  it('drops the rows of a group that is gone after a reload', async () => {
    serve(overview(), { memory: detail() })
    const root = await mountOpen()
    expect(q(root, `plugin-weather-${MEMORY}`)).not.toBeNull()
    api.getPrivacyOverview.mockResolvedValue(overview({ groups: overview().groups.filter((g) => g.group !== 'memory') }))
    api.decidePermission.mockResolvedValue({})
    ;(q(root, `switch-weather-${MEMORY}`) as HTMLInputElement).dispatchEvent(new Event('change'))
    await flush()
    expect(q(root, `plugin-weather-${MEMORY}`)).toBeNull()
    expect(q(root, 'fold-memory')).toBeNull()
  })

  it('names the permission when a group has more than one', async () => {
    serve(overview({ groups: [{ group: 'process_env', tier: 'high', plugins: 1, latest: null, partial_block: false }] }), {
      process_env: detail({ group: 'process_env', partial_block: false, plugins: [plugin({ items: [item({ permission: SPAWN })] })] }),
    })
    const root = await mountOpen()
    expect(q(root, `plugin-weather-${SPAWN}`)!.textContent).toContain('pluginConsent.capabilities.system_process_spawn.title')
  })
})

describe('PrivacyOverview: switch', () => {
  it('refuses and reloads', async () => {
    serve(overview(), { memory: detail({ plugins: [plugin({ items: [item({ condition: 'anytime' })] })] }) })
    api.decidePermission.mockResolvedValue({})
    const root = await mountOpen()
    ;(q(root, `switch-weather-${MEMORY}`) as HTMLInputElement).dispatchEvent(new Event('change'))
    await flush()
    expect(api.decidePermission).toHaveBeenCalledWith('weather', MEMORY, 'denied', 'in_use')
    expect(api.getPermissionPanel).not.toHaveBeenCalled()
    expect(api.getPrivacyOverview).toHaveBeenCalledTimes(2)
  })

  it('grants with the condition the permission tab would save', async () => {
    serve(overview(), { memory: detail({ plugins: [plugin({ items: [item({ state: 'undecided', condition: null })] })] }) })
    api.decidePermission.mockResolvedValue({})
    const required = row({ permission: MEMORY, state: 'undecided', condition: null, anytime_allowed: true, declared: { level: 'require', reason: null, background: true, background_reason: null, hosts: [] } })
    api.getPermissionPanel.mockResolvedValue(panel({ rows: [required] }))
    const root = await mountOpen()
    ;(q(root, `switch-weather-${MEMORY}`) as HTMLInputElement).dispatchEvent(new Event('change'))
    await flush()
    expect(api.getPermissionPanel).toHaveBeenCalledWith('weather')
    expect(api.decidePermission).toHaveBeenCalledWith('weather', MEMORY, 'granted', 'anytime')
  })

  it('does not grant when the plugin panel cannot be read', async () => {
    serve(overview(), { memory: detail({ plugins: [plugin({ items: [item({ state: 'denied', condition: null })] })] }) })
    api.getPermissionPanel.mockRejectedValue(new Error('down'))
    const root = await mountOpen()
    ;(q(root, `switch-weather-${MEMORY}`) as HTMLInputElement).dispatchEvent(new Event('change'))
    await flush()
    expect(api.decidePermission).not.toHaveBeenCalled()
    expect(ElMessage.error).toHaveBeenCalledWith('pluginConsent.saveFailed')
  })

  it('keeps the switches locked until the saved state is read back', async () => {
    serve(overview(), { memory: detail() })
    api.decidePermission.mockResolvedValue({})
    const root = await mountOpen()
    let release: (value: unknown) => void = () => {}
    api.getPrivacyOverview.mockImplementationOnce(() => new Promise((resolve) => { release = resolve }))
    ;(q(root, `switch-weather-${MEMORY}`) as HTMLInputElement).dispatchEvent(new Event('change'))
    await flush()
    expect((q(root, `switch-weather-${MEMORY}`) as HTMLInputElement).disabled).toBe(true)
    release(overview())
    await flush()
    expect((q(root, `switch-weather-${MEMORY}`) as HTMLInputElement).disabled).toBe(false)
  })

  it('saves an explicit push refusal when the switch is turned off', async () => {
    serve(overview({ groups: [{ group: 'messages', tier: 'medium', plugins: 1, latest: null, partial_block: false }] }), {
      messages: detail({ group: 'messages', plugins: [plugin({ items: [item({ permission: PUSH })] })] }),
    })
    api.clearPermission.mockResolvedValue({})
    const root = await mountOpen()
    ;(q(root, `switch-weather-${PUSH}`) as HTMLInputElement).dispatchEvent(new Event('change'))
    await flush()
    expect(api.clearPermission).not.toHaveBeenCalled()
    expect(api.decidePermission).toHaveBeenCalledWith('weather', PUSH, 'denied', 'in_use')
  })

  it('keeps what is shown when the reload after a change fails', async () => {
    serve(overview(), { memory: detail() })
    api.decidePermission.mockResolvedValue({})
    const root = await mountOpen()
    api.getPrivacyOverview.mockRejectedValueOnce(new Error('down'))
    ;(q(root, `switch-weather-${MEMORY}`) as HTMLInputElement).dispatchEvent(new Event('change'))
    await flush()
    expect(q(root, 'overview-failed')).toBeNull()
    expect(q(root, 'group-memory')).not.toBeNull()
  })

  it('tags a last use that would have been blocked instead of colouring the line', async () => {
    const memory = detail({
      plugins: [plugin({ items: [item({ last_used: { at: '2026-11-28T06:00:00Z', origin_kind: null, outcome: 'would_block' } })] })],
    })
    serve(overview(), { memory })
    const root = await mountOpen()
    const line = q(root, `plugin-weather-${MEMORY}`)!
    expect(line.querySelector('[data-test="usage"]')!.textContent).not.toContain('pluginConsent.tab.wouldBlock')
    expect(line.querySelector('[data-test="usage-would-block"]')!.classList).toContain('perm-tag')
    expect(root.querySelector('.privacy-would-block')).toBeNull()
  })

  it('shows the reason a change failed', async () => {
    serve(overview(), { memory: detail() })
    const headers = new AxiosHeaders({ 'X-Error-Code': 'PLUGIN_OPERATION_BUSY' })
    api.decidePermission.mockRejectedValue(
      new AxiosError('x', 'ERR', undefined, undefined, { status: 409, statusText: '', headers, config: { headers }, data: { detail: { code: 'PLUGIN_OPERATION_BUSY' } } }),
    )
    const root = await mountOpen()
    ;(q(root, `switch-weather-${MEMORY}`) as HTMLInputElement).dispatchEvent(new Event('change'))
    await flush()
    expect(ElMessage.error).toHaveBeenCalledWith('pluginConsent.tab.errors.busy')
  })
})

describe('PrivacyOverview: recent records', () => {
  const recent = [
    { at: '2026-11-28T06:02:00Z', plugin_id: 'weather', permission: MEMORY, outcome: 'allowed' as const, origin_kind: 'chat_tool', target: null },
    { at: '2026-11-28T03:00:00Z', plugin_id: 'diary', permission: MEMORY, outcome: 'allowed' as const, origin_kind: 'mystery', target: null },
    { at: '2026-11-27T10:00:00Z', plugin_id: 'translate', permission: MEMORY, outcome: 'would_block' as const, origin_kind: null, target: null },
  ]

  it('lists uses with who, what and why; would-be blocks say they were only recorded', async () => {
    serve(overview(), { memory: detail({ recent }) })
    const root = await mountRecent()
    const uses = qa(root, 'recent-use')
    expect(uses).toHaveLength(3)
    expect(uses[0]!.textContent).toContain('"plugin":"Weather"')
    expect(uses[0]!.textContent).toContain('pluginConsent.privacy.recent.origin.chat_tool')
    expect(uses[0]!.querySelector('[data-test="recent-would-block"]')).toBeNull()
    // Diary is not in this group's plugins: named from the plugin list. Unknown origins are left out.
    expect(uses[1]!.textContent).toContain('"plugin":"Diary"')
    expect(uses[1]!.textContent).not.toContain('origin.mystery')
    // A small tag only: the line keeps the plain colour.
    const tag = uses[2]!.querySelector('[data-test="recent-would-block"]')!
    expect(tag.classList).toContain('perm-tag')
    expect(tag.textContent).toContain('pluginConsent.tab.wouldBlock')
    expect(root.querySelector('.privacy-would-block')).toBeNull()
  })

  /** A use every minute, newest first. */
  const minutes = (plugin: string, from: string, n: number, outcome: 'allowed' | 'would_block' = 'allowed') =>
    Array.from({ length: n }, (_, i) => ({
      at: new Date(Date.parse(from) - i * 60000).toISOString(),
      plugin_id: plugin,
      permission: MEMORY,
      outcome,
      origin_kind: 'plugin_self',
      target: null,
    }))

  it('merges uses of one plugin and permission in a row into one line with the span and count', async () => {
    serve(overview(), { memory: detail({ recent: minutes('weather', '2026-11-28T06:30:00Z', 26) }) })
    const root = await mountRecent()
    const uses = qa(root, 'recent-use')
    expect(uses).toHaveLength(1)
    expect(uses[0]!.dataset.count).toBe('26')
    expect(uses[0]!.textContent).toContain('pluginConsent.privacy.recent.times {"n":26}')
    expect(uses[0]!.textContent).toContain('pluginConsent.privacy.recent.origin.plugin_self')
    expect(uses[0]!.querySelector('[data-test="recent-time"]')!.textContent).toContain('–')
  })

  it('counts the uses a call summary stands for, not the records', async () => {
    const [newer, older] = minutes('weather', '2026-11-28T06:30:00Z', 2)
    serve(overview(), { memory: detail({ recent: [{ ...newer!, count: 10 }, { ...older!, count: 5 }] }) })
    const root = await mountRecent()
    const uses = qa(root, 'recent-use')
    expect(uses).toHaveLength(1)
    expect(uses[0]!.dataset.count).toBe('15')
    expect(uses[0]!.textContent).toContain('pluginConsent.privacy.recent.times {"n":15}')
  })

  it('words the merged count as a lower bound in every language', () => {
    // The same kind of use is recorded at most once a minute, so even the summed count is only a floor.
    const floor: Record<string, string> = {
      'zh-CN': '至少', 'zh-TW': '至少', 'en-US': 'at least', ja: '少なくとも',
      ko: '최소', ru: 'не менее', es: 'al menos', pt: 'pelo menos',
    }
    for (const [locale, messages] of Object.entries(allPluginConsentMessages)) {
      const text = messages.privacy.recent.times
      expect(text, locale).toContain('{n}')
      expect(text, locale).toContain(floor[locale])
    }
  })

  it('starts a new line when another plugin comes in between', async () => {
    const list = [
      ...minutes('weather', '2026-11-28T06:30:00Z', 3),
      ...minutes('diary', '2026-11-28T06:20:00Z', 1),
      ...minutes('weather', '2026-11-28T06:10:00Z', 2),
    ]
    serve(overview(), { memory: detail({ recent: list }) })
    const root = await mountRecent()
    expect(qa(root, 'recent-use').map((use) => use.dataset.count)).toEqual(['3', '1', '2'])
    // One use reads as before: no count, one time.
    const single = qa(root, 'recent-use')[1]!
    expect(single.textContent).not.toContain('recent.times')
    expect(single.querySelector('[data-test="recent-time"]')!.textContent).not.toContain('–')
  })

  it('merges what is left after "only would be blocked"', async () => {
    const list = [
      ...minutes('weather', '2026-11-28T06:30:00Z', 2, 'would_block'),
      ...minutes('weather', '2026-11-28T06:20:00Z', 1),
      ...minutes('weather', '2026-11-28T06:10:00Z', 3, 'would_block'),
    ]
    serve(overview(), { memory: detail({ recent: list }) })
    const root = await mountRecent()
    // Allowed and would-be-blocked uses are not merged with each other.
    expect(qa(root, 'recent-use').map((use) => use.dataset.count)).toEqual(['2', '1', '3'])
    const filter = q(root, 'only-would-block') as HTMLInputElement
    filter.checked = true
    filter.dispatchEvent(new Event('change'))
    await flush()
    const uses = qa(root, 'recent-use')
    expect(uses.map((use) => use.dataset.count)).toEqual(['5'])
    expect(uses[0]!.querySelector('[data-test="recent-would-block"]')).not.toBeNull()
  })

  it('filters to the ones that would be blocked', async () => {
    serve(overview(), { memory: detail({ recent }) })
    const root = await mountRecent()
    const filter = q(root, 'only-would-block') as HTMLInputElement
    filter.checked = true
    filter.dispatchEvent(new Event('change'))
    await flush()
    expect(qa(root, 'recent-use')).toHaveLength(1)

    serve(overview(), { memory: detail({ recent: recent.slice(0, 1) }) })
    const other = await mountRecent()
    const otherFilter = q(other, 'only-would-block') as HTMLInputElement
    otherFilter.checked = true
    otherFilter.dispatchEvent(new Event('change'))
    await flush()
    expect(q(other, 'recent-empty')!.textContent).toContain('pluginConsent.privacy.recent.emptyFiltered')
  })

  it('an empty list says since when records are complete', async () => {
    serve(overview(), { memory: detail({ recent: [] }) })
    const root = await mountRecent()
    expect(q(root, 'recent-empty')!.textContent).toContain('pluginConsent.privacy.recent.emptySince')
    serve(overview({ history: { since: null, covers_30d: false, last_use_since: null, last_use_covers_30d: false } }), { memory: detail({ recent: [] }) })
    const none = await mountRecent()
    expect(q(none, 'recent-empty')!.textContent).toContain('pluginConsent.privacy.recent.empty')
    expect(q(none, 'recent-empty')!.textContent).not.toContain('emptySince')
  })

  it('waits for a kind already being read before it says there is nothing', async () => {
    let answer: (value: PrivacyGroupDetail) => void = () => {}
    serve(overview())
    const root = await mount()
    const first = overview().groups[0]!.group
    api.getPrivacyGroup.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve }))
    await fold(root.querySelector('[data-test^="fold-"]'))
    await fold(q(root, 'recent')!.querySelector('details'))
    await flush()
    await flush()
    expect(q(root, 'recent-empty')).toBeNull()
    expect(q(root, 'recent-failed')).toBeNull()
    expect(q(root, 'recent')!.textContent).toContain('pluginConsent.privacy.detail.loading')
    answer(detail({ group: first, recent: minutes('weather', '2026-11-28T06:30:00Z', 1) }))
    await flush()
    expect(qa(root, 'recent-use')).toHaveLength(1)
    // It was not read twice.
    expect(api.getPrivacyGroup.mock.calls.filter(([group]) => group === first)).toHaveLength(1)
  })

  it('says when some could not be read, with what could, and tries again', async () => {
    serve(overview())
    const root = await mount()
    const [first, second] = overview().groups.map((group) => group.group)
    api.getPrivacyGroup.mockImplementation(async (group: string) => {
      if (group === first) throw new Error('down')
      return detail({ group, plugins: [], recent: group === second ? minutes('weather', '2026-11-28T06:30:00Z', 1) : [] })
    })
    await fold(q(root, 'recent')!.querySelector('details'))
    await flush()
    await flush()
    expect(q(root, 'recent-failed')!.textContent).toContain('pluginConsent.privacy.detail.loadFailed')
    expect(q(root, 'recent-empty')).toBeNull()
    expect(qa(root, 'recent-use')).toHaveLength(1)
    api.getPrivacyGroup.mockImplementation(async (group: string) => detail({ group, plugins: [], recent: [] }))
    q(root, 'recent-failed')!.querySelector('button')!.click()
    await flush()
    await flush()
    expect(q(root, 'recent-failed')).toBeNull()
  })

  it('puts every kind’s records in one list, newest first, and reads them only when opened', async () => {
    serve(overview(), {
      memory: detail({ recent: minutes('weather', '2026-11-28T06:30:00Z', 1) }),
      network: detail({ group: 'network', recent: minutes('translate', '2026-11-28T07:00:00Z', 1).map((use) => ({ ...use, permission: NET })) }),
    })
    const root = await mount()
    expect(api.getPrivacyGroup).not.toHaveBeenCalled()
    await fold(q(root, 'recent')!.querySelector('details'))
    await flush()
    await flush()
    expect(api.getPrivacyGroup).toHaveBeenCalledTimes(overview().groups.length)
    expect(qa(root, 'recent-use').map((use) => use.textContent!.match(/"plugin":"(\w+)"/)![1])).toEqual(['translate', 'Weather'])
  })

  it('shows the first records and more on request', async () => {
    // One plugin after another, so none are merged.
    const list = Array.from({ length: 50 }, (_, i) => minutes(i % 2 ? 'weather' : 'diary', new Date(Date.parse('2026-11-28T06:30:00Z') - i * 60000).toISOString(), 1)[0]!)
    serve(overview(), { memory: detail({ recent: list }) })
    const root = await mountRecent()
    expect(qa(root, 'recent-use')).toHaveLength(40)
    q(root, 'recent-more')!.click()
    await flush()
    expect(qa(root, 'recent-use')).toHaveLength(50)
    expect(q(root, 'recent-more')).toBeNull()
  })
})
