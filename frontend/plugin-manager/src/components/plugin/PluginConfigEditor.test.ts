// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick, ref } from 'vue'
import ElementPlus, {
  ElMessage,
  ElMessageBox,
  type Action,
  type MessageBoxData,
} from 'element-plus'
import * as configApi from '@/api/config'
import { setPendingReload } from '@/utils/pendingReload'
import PluginConfigEditor from './PluginConfigEditor.vue'

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    mergeLocaleMessage: vi.fn(),
    te: () => true,
    getLocaleMessage: () => ({}),
    locale: ref('en-US'),
    t: (key: string, params?: { value?: unknown }) =>
      params?.value === undefined ? key : key + ': ' + String(params.value),
  }),
}))
vi.mock('@/utils/request', () => ({ isRequestTimeout: () => false }))
vi.mock('vue-router', () => ({ onBeforeRouteLeave: vi.fn(), onBeforeRouteUpdate: vi.fn() }))
const storeReload = vi.hoisted(() => vi.fn())
vi.mock('@/stores/plugin', () => ({ usePluginStore: () => ({ reload: storeReload, getPluginById: () => ({ id: 'test', status: 'running' }) }) }))
vi.mock('@/api/config', () => ({
  getPluginEffectiveBaseConfig: async () => ({
    config: {
      plugin_runtime: { enabled: true },
      search: { max_results: 8 },
      cache: { ttl: 120 },
      plugin: { id: 'test' },
    },
  }),
  getPluginConfig: async () => ({ config: {} }),
  getPluginConfigApplicationState: async () => {
    throw new Error('application-state not mocked')
  },
  getPluginProfilesState: async () => ({ config_profiles: null }),
  getPluginProfileConfig: vi.fn(),
  deletePluginProfileConfig: vi.fn(),
  upsertPluginProfileConfig: vi.fn(),
  hotUpdatePluginConfig: vi.fn(),
}))
const cleanups: (() => void)[] = []
afterEach(async () => {
  cleanups.splice(0).forEach((cleanup) => cleanup())
  // Saving reports through an ElMessage toast. It is mounted on document.body, outside
  // the test app, so unmounting the app leaves it up with its 3s auto-close timer. When
  // that timer fires after happy-dom is torn down, the leave transition fails the run
  // with an unhandled `requestAnimationFrame is not defined`. Close the toasts while
  // happy-dom is still up and wait until they are removed (which clears the timer).
  ElMessage.closeAll()
  await vi.waitFor(() => expect(document.querySelector('.el-message')).toBeNull())
  vi.restoreAllMocks()
  vi.clearAllMocks()
  // The pending flag lives in its module, so clear the plugin these tests use.
  setPendingReload('test', false)
  localStorage.clear()
})
/** Mounts the editor and waits for its form, with `sections` groups in it. */
async function mountEditor({ sections: count = 3 }: { sections?: number } = {}) {
  const host = document.createElement('main')
  document.body.append(host)
  const pluginId = ref('test')
  const editor = ref<InstanceType<typeof PluginConfigEditor> | null>(null)
  let sections: string[] = []
  const app = createApp({
    render: () => h(PluginConfigEditor, {
      ref: editor,
      pluginId: pluginId.value,
      onSections: (next: Array<{ name: string }>) => { sections = next.map((section) => section.name) },
    }),
  })
  app.use(ElementPlus)
  app.mount(host)
  let mounted = true
  const unmount = () => {
    if (mounted) app.unmount()
    mounted = false
    host.remove()
  }
  cleanups.push(unmount)
  const loaded = async () => {
    await vi.waitFor(() => {
      expect(host.querySelector('.plugin-config-editor')!.getAttribute('aria-busy')).toBe('false')
      expect(sections).toHaveLength(count)
    })
  }
  await loaded()
  return { host, pluginId, unmount, editor, loaded, sections: () => sections }
}
async function openProfiles(editor: { editor: { value: { openProfiles: () => void } | null } }) {
  editor.editor.value!.openProfiles()
  await vi.waitFor(() => expect(document.querySelector('[data-testid="profile-add"]')).not.toBeNull())
}
const byTestId = (root: ParentNode, id: string) => root.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`)
/** A plugin with many settings: the search and the filter are there. */
function manySettings(config: Record<string, unknown>) {
  const bulk = Object.fromEntries(Array.from({ length: 13 }, (_, index) => [`field_${index}`, index]))
  return vi.spyOn(configApi, 'getPluginEffectiveBaseConfig').mockResolvedValue({ plugin_id: 'test', config: { ...config, bulk } } as never)
}
async function search(host: HTMLElement, value: string) {
  const input = host.querySelector<HTMLInputElement>('.config-toolbar input')!
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  await nextTick()
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

async function startProfileDeletion() {
  vi.spyOn(configApi, 'getPluginProfilesState').mockImplementation(async (pluginId) => ({
    plugin_id: pluginId,
    profiles_path: '',
    profiles_exists: true,
    config_profiles: {
      active: 'saved',
      files: { saved: { path: 'saved.toml', resolved_path: null, exists: true } },
    },
  }))
  vi.spyOn(configApi, 'getPluginProfileConfig').mockImplementation(async (pluginId, name) => ({
    plugin_id: pluginId,
    profile: { name, path: 'saved.toml', resolved_path: null, exists: true },
    config: {},
  }))
  const deletion = deferred<Awaited<ReturnType<typeof configApi.deletePluginProfileConfig>>>()
  const deleteSpy = vi
    .spyOn(configApi, 'deletePluginProfileConfig')
    .mockReturnValue(deletion.promise)
  const confirmation = deferred<Action>()
  const confirmSpy = vi
    .spyOn(ElMessageBox, 'confirm')
    .mockReturnValue(confirmation.promise as Promise<MessageBoxData>)
  const success = vi.spyOn(ElMessage, 'success').mockReturnValue({ close: vi.fn() })
  const editor = await mountEditor()
  await openProfiles(editor)
  byTestId(document, 'profile-delete')!.click()
  expect(confirmSpy).toHaveBeenCalledOnce()
  expect(deleteSpy).not.toHaveBeenCalled()
  confirmation.resolve('confirm')
  await vi.waitFor(() => expect(deleteSpy).toHaveBeenCalledWith('test', 'saved'))
  return { ...editor, deletion, success }
}

async function flushDeletion() {
  // Drain the API, composable, component, and rendering continuations.
  await new Promise((resolve) => setTimeout(resolve, 0))
  await nextTick()
}

describe('profile deletion lifecycle', () => {
  it('shows success for the current mounted plugin', async () => {
    const { deletion, success } = await startProfileDeletion()
    // The refreshed list no longer has the deleted profile, so the selection moves on.
    vi.mocked(configApi.getPluginProfilesState).mockResolvedValue({
      plugin_id: 'test',
      profiles_path: '',
      profiles_exists: true,
      config_profiles: { active: null, files: {} },
    })
    deletion.resolve({ plugin_id: 'test', profile: 'saved', removed: true })
    await vi.waitFor(() => expect(success).toHaveBeenCalledExactlyOnceWith('common.success'))
  })

  it('does not show success after unmount while deletion is pending', async () => {
    const { deletion, success, unmount } = await startProfileDeletion()
    unmount()
    deletion.resolve({ plugin_id: 'test', profile: 'saved', removed: true })
    await flushDeletion()
    expect(success).not.toHaveBeenCalled()
  })

  it('does not show success after switching plugins while deletion is pending', async () => {
    const { deletion, success, pluginId, loaded } = await startProfileDeletion()
    pluginId.value = 'next'
    await nextTick()
    await loaded()
    deletion.resolve({ plugin_id: 'test', profile: 'saved', removed: true })
    await flushDeletion()
    expect(success).not.toHaveBeenCalled()
  })

  it('does not display a stale deletion error on the next plugin', async () => {
    const { deletion, success, pluginId, host, loaded } = await startProfileDeletion()
    pluginId.value = 'next'
    await nextTick()
    await loaded()
    deletion.reject(new Error('Previous plugin deletion failed'))
    await flushDeletion()
    expect(host.querySelector('.config-error')).toBeNull()
    expect(host.textContent).not.toContain('Previous plugin deletion failed')
    expect(success).not.toHaveBeenCalled()
  })

  it('clears the base-config reload path when the deleted profile was active', async () => {
    // After deleting the active profile the server clears `active` while another
    // saved profile remains, so the editor must still offer a working reload.
    let state: configApi.PluginProfilesState = {
      plugin_id: 'test',
      profiles_path: 'profiles',
      profiles_exists: true,
      config_profiles: {
        active: 'saved',
        files: {
          saved: { path: 'saved.toml', resolved_path: null, exists: true },
          other: { path: 'other.toml', resolved_path: null, exists: true },
        },
      },
    }
    vi.spyOn(configApi, 'getPluginProfilesState').mockImplementation(async () => state)
    vi.spyOn(configApi, 'getPluginProfileConfig').mockResolvedValue({
      plugin_id: 'test',
      profile: { name: 'saved', path: 'saved.toml', resolved_path: null, exists: true },
      config: {},
    })
    vi.spyOn(configApi, 'deletePluginProfileConfig').mockImplementation(async () => {
      state = {
        ...state,
        config_profiles: {
          active: null,
          files: { other: { path: 'other.toml', resolved_path: null, exists: true } },
        },
      }
      return { plugin_id: 'test', profile: 'saved', removed: true }
    })
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as unknown as MessageBoxData)
    const mounted = await mountEditor()
    const { host, unmount } = mounted
    await openProfiles(mounted)
    byTestId(document, 'profile-delete')!.click()
    await vi.waitFor(() =>
      expect(host.querySelector('.apply-status')?.textContent).toContain(
        'settings.pendingApply'
      )
    )
    const reload = byTestId(host, 'config-reload')
    expect(reload).not.toBeNull()
    expect(reload?.disabled).toBe(false)
    unmount()
  })

  it('keeps a reload hint after deleting the active profile, including after remount', async () => {
    const { deletion, host, unmount } = await startProfileDeletion()
    deletion.resolve({ plugin_id: 'test', profile: 'saved', removed: true })
    await vi.waitFor(() =>
      expect(host.querySelector('.apply-status')?.textContent).toContain(
        'settings.pendingApply'
      )
    )
    // The hint is derived from persisted state, so it survives a remount.
    unmount()
    const { host: remounted } = await mountEditor()
    expect(remounted.querySelector('.apply-status')?.textContent).toContain(
      'settings.pendingApply'
    )
  })

  it('still displays a deletion error for the current plugin', async () => {
    const { deletion, host } = await startProfileDeletion()
    deletion.reject(new Error('Current plugin deletion failed'))
    await vi.waitFor(() =>
      expect(host.querySelector('.config-error')?.textContent).toContain(
        'Current plugin deletion failed'
      )
    )
  })
})

describe('saved profile hot updates', () => {
  async function savedEditor() {
    vi.spyOn(configApi, 'upsertPluginProfileConfig').mockResolvedValue({
      plugin_id: 'test',
      profile: { name: 'default', path: 'default.toml', resolved_path: null, exists: true },
      config: { search: { max_results: 9 } },
    })
    vi.spyOn(configApi, 'getPluginProfilesState').mockResolvedValue({
      plugin_id: 'test',
      profiles_path: 'profiles',
      profiles_exists: true,
      config_profiles: {
        active: 'default',
        files: { default: { path: 'default.toml', resolved_path: null, exists: true } },
      },
    })
    const editor = await mountEditor()
    const input = editor.host.querySelector<HTMLInputElement>(
      'input[aria-label="search.max_results"]'
    )!
    input.value = '9'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    const save = byTestId(editor.host, 'config-save')!
    save.click()
    await vi.waitFor(() => expect(hotButton(editor.host)?.disabled).toBe(false))
    return editor
  }

  function hotButton(host: HTMLElement) {
    return byTestId(host, 'config-hot-update')
  }

  it('syncs the persisted effective config and clears pending when application-state matches', async () => {
    const { host } = await savedEditor()
    const hot = vi.spyOn(configApi, 'hotUpdatePluginConfig').mockResolvedValue({
      success: true,
      plugin_id: 'test',
      mode: 'sync',
      hot_reloaded: true,
      requires_reload: false,
      handler_called: true,
      message: 'Config hot-updated successfully',
    })
    vi.spyOn(configApi, 'getPluginConfigApplicationState').mockResolvedValue({
      plugin_id: 'test',
      config_state: 'matched',
    })
    hotButton(host)!.click()
    await vi.waitFor(() =>
      expect(hot).toHaveBeenCalledExactlyOnceWith('test', {}, 'sync', 'default')
    )
    await vi.waitFor(() => {
      const status = host.querySelector('.apply-status')
      expect(status?.textContent).toContain('plugins.configUi.hotRequested')
      expect(status?.classList.contains('pending')).toBe(false)
    })
    expect(hotButton(host)).toBeNull()
    expect(configApi.upsertPluginProfileConfig).toHaveBeenCalledTimes(1)
  })

  it('keeps the pending state and reload affordance when application-state stays pending', async () => {
    const { host } = await savedEditor()
    const hot = vi.spyOn(configApi, 'hotUpdatePluginConfig').mockResolvedValue({
      success: true,
      plugin_id: 'test',
      mode: 'sync',
      hot_reloaded: true,
      requires_reload: false,
      message: 'Config update sent (response timeout, may have been applied)',
    })
    vi.spyOn(configApi, 'getPluginConfigApplicationState').mockResolvedValue({
      plugin_id: 'test',
      config_state: 'pending',
    })
    hotButton(host)!.click()
    await vi.waitFor(() =>
      expect(hot).toHaveBeenCalledExactlyOnceWith('test', {}, 'sync', 'default')
    )
    await vi.waitFor(() => {
      const status = host.querySelector('.apply-status')
      expect(status?.textContent).toContain('plugins.configUi.hotRequested')
      expect(status?.classList.contains('pending')).toBe(true)
    })
    expect(hotButton(host)).not.toBeNull()
    expect(hotButton(host)?.disabled).toBe(false)
  })

  it('keeps the pending state after leaving and returning to the page', async () => {
    const { unmount } = await savedEditor()
    unmount()
    const { host } = await mountEditor()
    expect(hotButton(host)).not.toBeNull()
    expect(hotButton(host)?.disabled).toBe(false)
  })

  it.each(['unmount', 'switch'] as const)('ignores a sync response after %s', async (action) => {
    const { host, pluginId, unmount, loaded } = await savedEditor()
    const response = deferred<Awaited<ReturnType<typeof configApi.hotUpdatePluginConfig>>>()
    const hot = vi.spyOn(configApi, 'hotUpdatePluginConfig').mockReturnValueOnce(response.promise)
    hotButton(host)!.click()
    await vi.waitFor(() => expect(hot).toHaveBeenCalledExactlyOnceWith('test', {}, 'sync', 'default'))
    if (action === 'unmount') unmount()
    else {
      pluginId.value = 'next'
      await nextTick()
      await loaded()
    }
    response.resolve({
      success: false,
      plugin_id: 'test',
      mode: 'sync',
      hot_reloaded: false,
      requires_reload: true,
      message: 'Stale sync failure',
    })
    await flushDeletion()
    if (action === 'switch') {
      expect(host.querySelector('.config-error')).toBeNull()
      expect(host.textContent).not.toContain('Stale sync failure')
    }
  })

  it('reports an error and keeps hot-update available when sync fails', async () => {
    const { host } = await savedEditor()
    vi.spyOn(configApi, 'hotUpdatePluginConfig').mockRejectedValue(new Error('Sync failed'))
    hotButton(host)!.click()
    await vi.waitFor(() =>
      expect(host.querySelector('.config-error')?.textContent).toContain('Sync failed')
    )
    // Also on the bar: the settings' own place for it may be scrolled out.
    expect(byTestId(host, 'config-bar-error')?.textContent).toContain('Sync failed')
    expect(hotButton(host)?.disabled).toBe(false)
  })
})

describe('change review', () => {
  it('undoes a deleted profile-only field whose row the form no longer shows', async () => {
    vi.spyOn(configApi, 'getPluginProfilesState').mockResolvedValue({
      plugin_id: 'test',
      profiles_path: '',
      profiles_exists: true,
      config_profiles: {
        active: 'saved',
        files: { saved: { path: 'saved.toml', resolved_path: null, exists: true } },
      },
    })
    vi.spyOn(configApi, 'getPluginProfileConfig').mockResolvedValue({
      plugin_id: 'test',
      profile: { name: 'saved', path: 'saved.toml', resolved_path: null, exists: true },
      config: { search: { extra: 'x' } },
    })
    const { host, unmount } = await mountEditor()
    const row = () => host.querySelector<HTMLElement>('[data-config-path="search.extra"]')
    await vi.waitFor(() => expect(row()).not.toBeNull())
    const button = (root: ParentNode, label: string) =>
      [...root.querySelectorAll<HTMLButtonElement>('button')].find(
        (b) => b.textContent?.trim() === label
      )!

    button(row()!, 'common.delete').click()
    await vi.waitFor(() => expect(row()).toBeNull())

    byTestId(host, 'config-review')!.click()
    await vi.waitFor(() => expect(document.querySelector('.change-path button')).not.toBeNull())
    // Nothing is inherited in its place, so the review must not call it a default value.
    expect(document.querySelector('.change-intent')!.textContent).toBe(
      'plugins.configUi.removeValue'
    )
    document.querySelector<HTMLButtonElement>('.change-path button')!.click()
    await vi.waitFor(() => expect(row()).not.toBeNull())
    expect(host.querySelector<HTMLInputElement>('input[aria-label="search.extra"]')!.value).toBe(
      'x'
    )
    unmount()
  })

  it('calls a removed override that falls back to the base value a default', async () => {
    vi.spyOn(configApi, 'getPluginProfilesState').mockResolvedValue({
      plugin_id: 'test',
      profiles_path: '',
      profiles_exists: true,
      config_profiles: {
        active: 'saved',
        files: { saved: { path: 'saved.toml', resolved_path: null, exists: true } },
      },
    })
    vi.spyOn(configApi, 'getPluginProfileConfig').mockResolvedValue({
      plugin_id: 'test',
      profile: { name: 'saved', path: 'saved.toml', resolved_path: null, exists: true },
      config: { search: { max_results: 9 } },
    })
    const { host, unmount } = await mountEditor()
    const row = () => host.querySelector<HTMLElement>('[data-config-path="search.max_results"]')
    await vi.waitFor(() => expect(row()).not.toBeNull())
    const button = (root: ParentNode, label: string) =>
      [...root.querySelectorAll<HTMLButtonElement>('button')].find(
        (b) => b.textContent?.trim() === label
      )!

    button(row()!, 'plugins.configUi.restoreInheritance').click()
    await nextTick()
    byTestId(host, 'config-review')!.click()
    await vi.waitFor(() => expect(document.querySelector('.change-intent')).not.toBeNull())
    expect(document.querySelector('.change-intent')!.textContent).toBe(
      'plugins.configUi.restoreInheritance'
    )
    unmount()
  })
})

describe('virtual default materialization', () => {
  it('persists the current draft instead of writing an empty profile', async () => {
    const upsert = vi.spyOn(configApi, 'upsertPluginProfileConfig').mockResolvedValue({
      plugin_id: 'test',
      profile: { name: 'default', path: 'default.toml', resolved_path: null, exists: true },
      config: { search: { max_results: 9 } },
    })
    vi.spyOn(configApi, 'getPluginProfileConfig').mockResolvedValue({
      plugin_id: 'test',
      profile: { name: 'default', path: 'default.toml', resolved_path: null, exists: true },
      config: { search: { max_results: 9 } },
    })
    vi.spyOn(ElMessageBox, 'prompt').mockResolvedValue({
      value: 'default',
      action: 'confirm',
    } as MessageBoxData)
    const mounted = await mountEditor()
    const { host, unmount } = mounted
    const input = host.querySelector<HTMLInputElement>('input[aria-label="search.max_results"]')!
    input.value = '9'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    await openProfiles(mounted)
    byTestId(document, 'profile-add')!.click()
    await vi.waitFor(() => expect(upsert).toHaveBeenCalled())
    // The draft must be persisted, not replaced by an empty profile object.
    expect(upsert).toHaveBeenCalledWith('test', 'default', { search: { max_results: 9 } }, true)
    unmount()
  })
})

describe('profile replacement', () => {
  it('hides the form while a profile deletion is in flight', async () => {
    const { host, deletion } = await startProfileDeletion()
    // A successful deletion drops the record, so edits typed meanwhile would be lost.
    await vi.waitFor(() => expect(host.querySelector('.el-skeleton')).not.toBeNull())
    expect(host.querySelector('input[aria-label="search.max_results"]')).toBeNull()
    deletion.resolve({} as never)
    await vi.waitFor(() =>
      expect(host.querySelector('input[aria-label="search.max_results"]')).not.toBeNull()
    )
  })
})

describe('manual refresh', () => {
  it('hides the form while a discarding refresh is in flight', async () => {
    const { host, editor } = await mountEditor()
    const input = () =>
      host.querySelector<HTMLInputElement>('input[aria-label="search.max_results"]')
    input()!.value = '9'
    input()!.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as unknown as MessageBoxData)
    const reload = deferred<Awaited<ReturnType<typeof configApi.getPluginEffectiveBaseConfig>>>()
    vi.spyOn(configApi, 'getPluginEffectiveBaseConfig').mockReturnValue(reload.promise)
    void editor.value!.refresh()
    // The draft is about to be cleared, so nothing may stay editable until it is.
    await vi.waitFor(() => expect(host.querySelector('.el-skeleton')).not.toBeNull())
    expect(input()).toBeNull()
    reload.resolve({ plugin_id: 'test', config: { search: { max_results: 8 } } } as never)
    await vi.waitFor(() => expect(input()?.value).toBe('8'))
    expect(host.querySelector('.el-skeleton')).toBeNull()
  })
})

describe('pending state synchronisation', () => {
  it('clears the warning when the plugin is reloaded elsewhere', async () => {
    setPendingReload('test', true)
    const { host, unmount } = await mountEditor()
    expect(host.querySelector('.apply-status')?.textContent).toContain(
      'settings.pendingApply'
    )

    // What pluginStore.reload() does for any entry point outside the editor.
    setPendingReload('test', false)
    // The bar fades out.
    await vi.waitFor(() => expect(host.querySelector('.apply-status')).toBeNull())
    unmount()
  })

  it('leaves the reload flag to the store instead of clearing it locally', async () => {
    setPendingReload('test', true)
    const { host, unmount } = await mountEditor()
    const reload = byTestId(host, 'config-reload')!
    reload.click()
    // Drain the store call, the notice update, and the reloaded drafts.
    for (let round = 0; round < 3; round += 1) {
      await new Promise((resolve) => setTimeout(resolve, 0))
      await nextTick()
    }

    // The store clears the flag itself once the host matches the saved configuration, and
    // only while no newer write claimed it. This harness stubs the store out, so a
    // surviving notice proves the editor did not clear the flag behind its back.
    expect(host.querySelector('.apply-status')?.textContent).toContain(
      'settings.pendingApply'
    )
    unmount()
  })

  it('drops the reload-complete notice once a new write is pending', async () => {
    setPendingReload('test', true)
    const { host, unmount } = await mountEditor()
    // The store clears the flag when the reload applied the saved configuration.
    storeReload.mockImplementationOnce(async () => setPendingReload('test', false))
    const reload = byTestId(host, 'config-reload')!
    reload.click()
    await vi.waitFor(() =>
      expect(host.querySelector('.apply-status')?.textContent).toContain(
        'plugins.configUi.reloadComplete'
      )
    )

    // Activating the selected profile flags it again without changing the selection.
    setPendingReload('test', true)
    await nextTick()
    expect(host.querySelector('.apply-status')?.textContent).toContain(
      'settings.pendingApply'
    )
    unmount()
  })

  it('keeps the form usable when only protected metadata is configured', async () => {
    vi.spyOn(configApi, 'getPluginEffectiveBaseConfig').mockResolvedValue({
      plugin_id: 'test',
      config: { plugin: { id: 'test', entry: 'main' } },
    } as never)
    const { host, unmount } = await mountEditor({ sections: 0 })
    // Nothing is filtered: the form (with its "add a field") is there, and says nothing about a search.
    expect(host.querySelector<HTMLElement>('.pcf')!.style.display).toBe('')
    expect(host.textContent).not.toContain('plugins.configUi.emptySearch')
    unmount()
  })
})

describe('configuration navigation boundaries', () => {
  it('matches field order, hides protected metadata, and keeps runtime last', async () => {
    const { sections } = await mountEditor()
    expect(sections()).toEqual(['search', 'cache', 'plugin_runtime'])
  })

  it('does not enable a base-only literal section under the configured filter', async () => {
    // A top-level `constructor` table read off the empty draft must not resolve the
    // prototype member and count as configured.
    manySettings(
      JSON.parse('{"plugin_runtime":{"enabled":true},"search":{"max_results":8},"constructor":{"ttl":1}}')
    )
    const { host, sections } = await mountEditor({ sections: 4 })
    host
      .querySelector<HTMLButtonElement>('button[aria-label="plugins.configUi.filterFields"]')!
      .click()
    await vi.waitFor(() => expect(document.querySelector('.el-dropdown-menu__item')).not.toBeNull())
    const configured = [...document.querySelectorAll<HTMLElement>('.el-dropdown-menu__item')].find(
      (item) => item.textContent?.includes('plugins.configUi.configured')
    )!
    configured.click()
    await vi.waitFor(() => expect(host.textContent).toContain('plugins.configUi.configured'))
    await vi.waitFor(() => expect(sections()).toEqual([]))
  })

  it('leaves the groups a search emptied out of the navigation, and says when nothing matches', async () => {
    manySettings({ search: { max_results: 8 }, cache: { ttl: 120 } })
    const { host, sections } = await mountEditor()
    await search(host, 'max_results')
    expect(sections()).toEqual(['search'])
    await search(host, 'no-such-field')
    expect(sections()).toEqual([])
    expect(host.textContent).toContain('plugins.configUi.emptySearch')
  })

  it('finds its groups in the form by the target it reports, also under a search, keeping a draft', async () => {
    manySettings({ search: { max_results: 8 }, 'odd"name': { ttl: 120 } })
    const { host, editor } = await mountEditor()
    expect(editor.value).not.toBeNull()
    await search(host, 'max_results')
    const input = host.querySelector<HTMLInputElement>('input[aria-label="search.max_results"]')!
    input.value = '9'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(host.querySelector('.cve.is-root > .obj > .row[data-config-path="search"]')).not.toBeNull()
    expect(host.querySelector<HTMLInputElement>('.config-toolbar input')!.value).toBe('max_results')
    expect(input.value).toBe('9')
    expect(host.querySelector('.config-footer')?.getAttribute('data-state')).toBe('dirty')
  })

  it('offers the search and the filter only to a plugin with many settings', async () => {
    const few = await mountEditor()
    expect(few.host.querySelector('.config-toolbar input')).toBeNull()
    few.unmount()
    manySettings({ search: { max_results: 8 }, cache: { ttl: 120 } })
    const many = await mountEditor()
    expect(many.host.querySelector('.config-toolbar input')).not.toBeNull()
  })

  it('mounts field and filter dropdown menus only when opened', async () => {
    // Every field row and section renders ConfigFieldActions, plus the toolbar filter
    // dropdown when a plugin has many settings. Mounting their popper menus eagerly
    // scales quadratically with field count in happy-dom and adds idle DOM in browsers.
    manySettings({ search: { max_results: 8 }, cache: { ttl: 120 } })
    const writeText = vi.fn().mockResolvedValue(undefined)
    const originalClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const success = vi.spyOn(ElMessage, 'success').mockReturnValue({ close: vi.fn() })
    try {
      const { host } = await mountEditor()
      expect(document.querySelectorAll('.el-dropdown-menu')).toHaveLength(0)

      const moreButton = host.querySelector<HTMLButtonElement>(
        '[data-config-path="search.max_results"] .more-actions button'
      )!
      moreButton.click()
      await vi.waitFor(() =>
        expect(document.querySelectorAll('.el-dropdown-menu__item').length).toBeGreaterThan(0)
      )
      const copyItem = [...document.querySelectorAll<HTMLElement>('.el-dropdown-menu__item')].find(
        (item) => item.textContent?.includes('plugins.configUi.copyPath')
      )!
      copyItem.click()
      await vi.waitFor(() => expect(writeText).toHaveBeenCalledWith('search.max_results'))
      expect(success).toHaveBeenCalledWith('plugins.configUi.pathCopied')
    } finally {
      if (originalClipboard) Object.defineProperty(navigator, 'clipboard', originalClipboard)
      else delete (navigator as { clipboard?: unknown }).clipboard
    }
  })
})

describe('the bar at the bottom', () => {
  const type = async (host: HTMLElement, value: string) => {
    const input = host.querySelector<HTMLInputElement>('input[aria-label="search.max_results"]')!
    input.value = value
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
  }
  const barState = (root: ParentNode) => root.querySelector('.config-footer')?.getAttribute('data-state') ?? null

  it('is there only while something changed, and goes where the page puts it; the page hears of it', async () => {
    const spot = document.createElement('div')
    document.body.append(spot)
    const host = document.createElement('main')
    document.body.append(host)
    const heard: boolean[] = []
    const app = createApp({ render: () => h(PluginConfigEditor, { pluginId: 'test', barTarget: spot, onDirty: (dirty: boolean) => heard.push(dirty) }) })
    app.use(ElementPlus)
    app.mount(host)
    cleanups.push(() => { app.unmount(); host.remove(); spot.remove() })
    await vi.waitFor(() => expect(host.querySelector('input[aria-label="search.max_results"]')).not.toBeNull())
    expect(barState(document)).toBeNull()
    expect(heard).toEqual([false])
    await type(host, '9')
    expect(barState(spot)).toBe('dirty')
    expect(heard).toEqual([false, true])
    expect(host.querySelector('.config-footer')).toBeNull()
    byTestId(spot, 'config-undo')!.click()
    await nextTick()
    expect(host.querySelector<HTMLInputElement>('input[aria-label="search.max_results"]')!.value).toBe('8')
    expect(heard).toEqual([false, true, false])
  })

  it('turns into "takes effect after a reload" once saved and the running plugin does not have it yet', async () => {
    vi.spyOn(configApi, 'upsertPluginProfileConfig').mockResolvedValue({
      plugin_id: 'test',
      profile: { name: 'default', path: 'default.toml', resolved_path: null, exists: true },
      config: { search: { max_results: 9 } },
    })
    vi.spyOn(configApi, 'getPluginProfilesState').mockResolvedValue({
      plugin_id: 'test', profiles_path: 'profiles', profiles_exists: true,
      config_profiles: { active: 'default', files: { default: { path: 'default.toml', resolved_path: null, exists: true } } },
    })
    vi.spyOn(configApi, 'getPluginProfileConfig').mockResolvedValue({
      plugin_id: 'test', profile: { name: 'default', path: 'default.toml', resolved_path: null, exists: true }, config: {},
    })
    vi.spyOn(configApi, 'getPluginConfigApplicationState').mockResolvedValue({ plugin_id: 'test', config_state: 'pending' })
    const { host } = await mountEditor()
    await type(host, '9')
    byTestId(host, 'config-save')!.click()
    await vi.waitFor(() => expect(barState(host)).toBe('pending'))
    expect(host.querySelector('.apply-status')!.textContent).toContain('settings.pendingApply')
    expect(byTestId(host, 'config-save')).toBeNull()
    byTestId(host, 'config-reload')!.click()
    await vi.waitFor(() => expect(storeReload).toHaveBeenCalledWith('test'))
  })
})

describe('leaving with changes not saved', () => {
  it('asks first, but not once the plugin was removed', async () => {
    const { onBeforeRouteLeave } = await import('vue-router')
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    const { host, editor } = await mountEditor()
    const guard = vi.mocked(onBeforeRouteLeave).mock.lastCall![0] as unknown as () => unknown
    const input = host.querySelector<HTMLInputElement>('input[aria-label="search.max_results"]')!
    input.value = '9'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(await guard()).toBe(false)
    expect(confirm).toHaveBeenCalledTimes(1)
    editor.value!.release()
    expect(await guard()).toBe(true)
    expect(confirm).toHaveBeenCalledTimes(1)
  })
})

describe('async operation lifecycle isolation', () => {
  it('does not show stale errors after switching plugins', async () => {
    vi.spyOn(configApi, 'getPluginProfilesState').mockResolvedValue({
      plugin_id: 'test',
      profiles_path: 'profiles',
      profiles_exists: true,
      config_profiles: {
        active: 'default',
        files: { default: { path: 'default.toml', resolved_path: null, exists: true } },
      },
    })
    vi.spyOn(configApi, 'upsertPluginProfileConfig').mockRejectedValue(new Error('Create failed'))
    vi.spyOn(ElMessageBox, 'prompt').mockResolvedValue({
      value: 'prod',
      action: 'confirm',
    } as MessageBoxData)
    const mounted = await mountEditor()
    const { host, pluginId, unmount } = mounted
    await openProfiles(mounted)
    byTestId(document, 'profile-add')!.click()
    await vi.waitFor(() => expect(configApi.upsertPluginProfileConfig).toHaveBeenCalled())
    pluginId.value = 'other'
    await nextTick()
    await nextTick()
    expect(host.querySelector('.config-error')).toBeNull()
    unmount()
  })

  it('does not show stale activation errors after plugin change', async () => {
    vi.useFakeTimers()
    vi.spyOn(configApi, 'getPluginProfilesState').mockResolvedValue({
      plugin_id: 'test',
      profiles_path: 'profiles',
      profiles_exists: true,
      config_profiles: {
        active: 'prod',
        files: { prod: { path: 'prod.toml', resolved_path: null, exists: true } },
      },
    })
    vi.spyOn(configApi, 'getPluginProfileConfig').mockResolvedValue({
      plugin_id: 'test',
      profile: { name: 'prod', path: 'prod.toml', resolved_path: null, exists: true },
      config: { cache: { ttl: 60 } },
    })

    const { host, pluginId, unmount } = await mountEditor()
    await vi.waitFor(() => expect(configApi.getPluginProfilesState).toHaveBeenCalled())
    await nextTick()

    // 模拟保存操作失败（延迟 100ms）
    const saveSpy = vi.spyOn(configApi, 'upsertPluginProfileConfig').mockImplementation(
      () =>
        new Promise((_, reject) => {
          setTimeout(() => reject(new Error('Network error')), 100)
        })
    )

    // 修改配置以触发草稿状态
    const input = host.querySelector<HTMLInputElement>('input[aria-label="cache.ttl"]')
    expect(input).toBeDefined()
    input!.value = '120'
    input!.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()

    // 点击保存按钮
    await vi.waitFor(() => {
      const saveBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(
        (btn) => btn.textContent?.includes('save') || btn.classList.contains('save-button')
      )
      expect(saveBtn).toBeDefined()
      return saveBtn !== undefined
    })
    const saveBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(
      (btn) => btn.textContent?.includes('save') || btn.classList.contains('save-button')
    )!
    saveBtn.click()
    await nextTick()

    // 等待 50ms，然后切换插件
    await vi.advanceTimersByTimeAsync(50)
    pluginId.value = 'another-plugin'
    await nextTick()

    // 等待保存操作完成（失败）
    await vi.advanceTimersByTimeAsync(100)
    await nextTick()

    expect(saveSpy).toHaveBeenCalledOnce()
    // 不应该显示错误（因为插件 ID 已经改变）
    expect(host.querySelector('.config-error')).toBeNull()
    vi.useRealTimers()
    unmount()
  })
})

// Ported from #3191, which added schema support against the earlier editor.
describe('schema integration', () => {
  const baseConfig = {
    plugin_runtime: { enabled: true },
    search: { max_results: 8 },
    cache: { ttl: 120 },
    plugin: { id: 'test' },
  }

  it('labels fields from the schema without writing anything on load', async () => {
    vi.spyOn(configApi, 'getPluginEffectiveBaseConfig').mockResolvedValue({
      plugin_id: 'test',
      config: baseConfig,
      config_schema: {
        type: 'object',
        properties: {
          search: {
            type: 'object',
            properties: {
              max_results: {
                type: 'integer',
                title: 'Result count',
                description: 'How many results to return',
              },
            },
          },
        },
      },
    } as never)
    const upsert = vi.spyOn(configApi, 'upsertPluginProfileConfig')
    const { host, unmount } = await mountEditor()

    const row = host.querySelector<HTMLElement>('[data-config-path="search.max_results"]')!
    expect(row.querySelector('label')?.textContent?.trim()).toBe('Result count')
    expect(row.querySelector('.field-key')?.textContent).toBe('max_results')
    expect(row.textContent).toContain('How many results to return')
    expect(upsert).not.toHaveBeenCalled()
    unmount()
  })

  it('navigates to and searches a section that only the schema declares', async () => {
    vi.spyOn(configApi, 'getPluginEffectiveBaseConfig').mockResolvedValue({
      plugin_id: 'test',
      config: { ...baseConfig, bulk: Object.fromEntries(Array.from({ length: 13 }, (_, index) => [`field_${index}`, index])) },
      config_schema: {
        type: 'object',
        properties: {
          extra: { type: 'object', properties: { token: { type: 'string' } } },
        },
      },
    } as never)
    const { host, unmount, sections } = await mountEditor({ sections: 5 })
    await search(host, 'token')
    // Only the schema-only section matches; the form shows its field instead of no results.
    expect(sections()).toEqual(['extra'])
    expect(host.textContent).not.toContain('plugins.configUi.emptySearch')
    expect(host.querySelector('[data-config-path="extra.token"]')).not.toBeNull()
    unmount()
  })

  it('warns about an invalid schema and keeps generic editing available', async () => {
    vi.spyOn(configApi, 'getPluginEffectiveBaseConfig').mockResolvedValue({
      plugin_id: 'test',
      config: baseConfig,
      config_schema: null,
      warnings: [{ code: 'PLUGIN_CONFIG_EDITOR_SCHEMA_INVALID' }],
    } as never)
    const { host, unmount } = await mountEditor()

    expect(host.textContent).toContain('plugins.configSchemaInvalid')
    expect(host.querySelector('input[aria-label="search.max_results"]')).not.toBeNull()
    unmount()
  })
})

describe('PluginConfigEditor confidential values', () => {
  it.each([
    { overridden: false, dynamic: false },
    { overridden: true, dynamic: false },
    { overridden: false, dynamic: true },
    { overridden: true, dynamic: true },
  ])(
    'masks all display surfaces and saves real edits (override=$overridden, dynamic=$dynamic)',
    async ({ overridden, dynamic }) => {
      const baseline = {
        auth: { token: 'fixture-baseline-token' },
        servers: [{ token: 'fixture-array-token' }],
      }
      vi.spyOn(configApi, 'getPluginConfig').mockResolvedValue({ config: baseline } as never)
      vi.spyOn(configApi, 'getPluginEffectiveBaseConfig').mockResolvedValue({
        config: baseline,
        config_schema: {
          type: 'object',
          properties: {
            auth: {
              type: 'object',
              ...(dynamic
                ? {
                    additionalProperties: {
                      type: 'string',
                      title: 'Access token',
                      writeOnly: true,
                    },
                  }
                : {
                    properties: {
                      token: { type: 'string', title: 'Access token', writeOnly: true },
                    },
                  }),
            },
            servers: {
              type: 'array',
              items: {
                type: 'object',
                ...(dynamic
                  ? {
                      additionalProperties: { type: 'string', writeOnly: true },
                    }
                  : {
                      properties: {
                        token: { type: 'string', writeOnly: true },
                      },
                    }),
              },
            },
          },
        },
      } as never)
      vi.spyOn(configApi, 'getPluginProfilesState').mockResolvedValue({
        plugin_id: 'test',
        profiles_path: '',
        profiles_exists: true,
        config_profiles: {
          active: 'saved',
          files: { saved: { path: 'saved.toml', resolved_path: null, exists: true } },
        },
      })
      const profile = { name: 'saved', path: 'saved.toml', resolved_path: null, exists: true }
      vi.spyOn(configApi, 'getPluginProfileConfig').mockResolvedValue({
        plugin_id: 'test',
        profile,
        config: overridden ? { auth: { token: 'fixture-profile-token' } } : {},
      })
      const upsert = vi.spyOn(configApi, 'upsertPluginProfileConfig').mockResolvedValue({
        plugin_id: 'test',
        profile,
        config: { auth: { token: 'fixture-edited-token' } },
      })
      const { host, unmount } = await mountEditor({ sections: 1 })
      const inputs = host.querySelectorAll<HTMLInputElement>('input[type="password"]')
      expect(inputs).toHaveLength(2)
      expect(inputs[0]!.value).toBe(overridden ? 'fixture-profile-token' : 'fixture-baseline-token')
      expect(inputs[1]!.value).toBe('fixture-array-token')
      expect(host.textContent).not.toContain('fixture-')
      expect(
        [...host.querySelectorAll('[title]')].map((node) => node.getAttribute('title')).join()
      ).not.toContain('fixture-')
      inputs[0]!.value = 'fixture-edited-token'
      inputs[0]!.dispatchEvent(new Event('input', { bubbles: true }))
      await nextTick()

      byTestId(host, 'config-review')!.click()
      await vi.waitFor(() => expect(document.querySelector('.change-review')).not.toBeNull())
      expect(document.querySelector('.change-review')!.textContent).toContain('********')
      expect(document.querySelector('.change-review')!.textContent).not.toContain('fixture-')
      const reviewDialog = document.querySelector('.change-review')!.closest('.el-dialog')!
      reviewDialog.querySelector<HTMLButtonElement>('.el-dialog__headerbtn')!.click()
      await nextTick()

      // The whole configuration with the changes in it, folded under them: masked too.
      const preview = document.querySelector('.change-review .config-json')!.textContent!
      expect(preview).toContain('********')
      expect(preview).not.toContain('fixture-')
      expect(host.textContent).not.toContain('fixture-')
      byTestId(host, 'config-save')!.click()
      await vi.waitFor(() =>
        expect(upsert).toHaveBeenCalledWith(
          'test',
          'saved',
          { auth: { token: 'fixture-edited-token' } },
          false
        )
      )
      expect(baseline.auth.token).toBe('fixture-baseline-token')
      expect(baseline.servers[0]!.token).toBe('fixture-array-token')
      unmount()
    }
  )
})
