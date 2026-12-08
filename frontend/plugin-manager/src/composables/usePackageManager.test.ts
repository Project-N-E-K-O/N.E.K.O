import { computed, ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { usePackageManager } from './usePackageManager'
import {
  analyzePluginBundle,
  buildPluginCli,
  getPluginCliPackages,
  getPluginCliPlugins,
  inspectPluginPackage,
  installPluginPackage,
  planPluginInstall,
  verifyPluginPackage,
  type PluginCliInstallPlanResponse,
  type PluginCliInstallResponse,
  type PluginCliPluginRef,
} from '@/api/pluginCli'
import { ElMessage, ElMessageBox } from 'element-plus'
import en from '@/i18n/locales/en-US'
import es from '@/i18n/locales/es'
import ja from '@/i18n/locales/ja'
import ko from '@/i18n/locales/ko'
import pt from '@/i18n/locales/pt'
import ru from '@/i18n/locales/ru'
import zhCN from '@/i18n/locales/zh-CN'
import zhTW from '@/i18n/locales/zh-TW'

vi.mock('@/i18n', () => ({ messageKeyReady: vi.fn(async (key: string) => key) }))
vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    locale: { value: 'zh-CN' },
    t: (key: string, params?: Record<string, unknown>) => `${key}${params ? JSON.stringify(params) : ''}`,
  }),
}))

const pluginRef: PluginCliPluginRef = {
  root_id: 'builtin',
  directory_name: 'demo_plugin',
  plugin_id: 'demo_plugin',
  label: 'Demo Plugin',
}

vi.mock('@/api/pluginCli', () => ({
  getPluginCliPlugins: vi.fn(async () => ({
    plugins: [],
    plugin_refs: [pluginRef],
  })),
  getPluginCliPackages: vi.fn(async () => ({
    packages: [],
    target_dir: '',
  })),
  analyzePluginBundle: vi.fn(),
  inspectPluginPackage: vi.fn(),
  buildPluginCli: vi.fn(),
  installPluginPackage: vi.fn(),
  planPluginInstall: vi.fn(),
  verifyPluginPackage: vi.fn(),
}))

const syncRegistryAndFetchSummaries = vi.hoisted(() => vi.fn(async () => ({})))

vi.mock('@/stores/plugin', () => ({
  usePluginStore: () => ({
    pluginSummariesWithStatus: [
      {
        id: 'demo_plugin',
        name: 'Demo Plugin',
        description: '',
        version: '0.1.0',
        type: 'plugin',
      },
    ],
    syncRegistryAndFetchSummaries,
  }),
}))

vi.mock('@/utils/request', () => ({
  formatHttpError: (error: unknown) => String(error),
}))

vi.mock('element-plus', () => ({
  ElMessage: {
    error: vi.fn(),
    info: vi.fn(),
    success: vi.fn(),
    warning: vi.fn(),
  },
  ElMessageBox: {
    confirm: vi.fn(),
  },
}))

const upgradePlan: PluginCliInstallPlanResponse = {
  action: 'upgrade',
  package_type: 'plugin',
  plugin_id: 'demo_plugin',
  directory_name: 'demo_plugin',
  current_version: '1.0.0',
  target_version: '2.0.0',
  confirmation_token: 'a'.repeat(64),
  reason: '',
  legacy_plugin_ids: [],
}

const installResponse: PluginCliInstallResponse = {
  package_path: 'demo.neko-plugin',
  package_type: 'plugin',
  package_id: 'demo_plugin',
  plugins_root: 'plugins',
  profiles_root: null,
  installed_plugins: [],
  profile_dir: null,
  metadata_found: true,
  payload_hash: 'hash',
  payload_hash_verified: true,
  conflict_strategy: 'fail',
  installed_plugin_count: 1,
  operation: 'install',
  restarted: false,
  rollback_status: 'not_needed',
}

beforeEach(() => {
  vi.clearAllMocks()
  syncRegistryAndFetchSummaries.mockResolvedValue({})
  vi.mocked(getPluginCliPlugins).mockResolvedValue({
    count: 1,
    plugins: [],
    plugin_refs: [pluginRef],
  })
})

describe('usePackageManager external plugin selection', () => {
  it.each([true, false])('builds every listed source through the build-all API (refs=%s)', async (withRefs) => {
    vi.mocked(getPluginCliPlugins).mockResolvedValue({
      count: 1,
      plugins: ['demo_plugin'],
      plugin_refs: withRefs ? [pluginRef] : [],
    })
    vi.mocked(buildPluginCli).mockResolvedValue({
      built: [{
        plugin_id: 'demo_plugin', package_type: 'plugin', plugin_ids: ['demo_plugin'],
        package_path: '/packages/demo.neko-plugin', profile_files: [], staged_files: [],
        payload_hash: 'hash', package_size_bytes: 1, staged_file_count: 0, profile_file_count: 0,
      }],
      built_count: 1, failed: [], failed_count: 0, ok: true,
    })
    const manager = usePackageManager()
    await manager.refreshPluginSources()
    manager.buildMode.value = 'all'
    await manager.handleBuild()

    expect(buildPluginCli).toHaveBeenCalledExactlyOnceWith({
      mode: 'all',
      target_dir: undefined,
      keep_staging: false,
    })
    expect(manager.packageRef.value.package).toBe('/packages/demo.neko-plugin')
    expect(manager.activeTab.value).toBe('inspect')
  })

  it('maps plugin list selections to package build targets', async () => {
    const selectedFromPluginList = ref(['demo_plugin'])
    const manager = usePackageManager({
      externalSelectedPluginIds: computed(() => selectedFromPluginList.value),
    })

    await manager.refreshPluginSources()

    expect(manager.selectedPluginIds.value).toEqual(['builtin:demo_plugin'])
    expect(manager.resolvedBuildTargets.value).toEqual(['builtin:demo_plugin'])
  })
})

describe('usePackageManager local package filtering', () => {
  it('recognizes an uppercase bundle suffix', async () => {
    vi.mocked(getPluginCliPackages).mockResolvedValue({
      packages: [
        {
          name: 'DEMO.NEKO-BUNDLE',
          path: '/packages/DEMO.NEKO-BUNDLE',
          suffix: '.NEKO-BUNDLE',
          size_bytes: 1024,
          modified_at: '2026-08-17T00:00:00+00:00',
        },
      ],
      count: 1,
      target_dir: '/packages',
    })
    const manager = usePackageManager()
    manager.packageFilterType.value = 'bundle'

    await manager.refreshPackageSources()

    expect(manager.filteredLocalPackages.value).toHaveLength(1)
    expect(manager.filteredLocalPackages.value[0]?.name).toBe('DEMO.NEKO-BUNDLE')
  })
})

describe('usePackageManager safe installation flow', () => {
  it('confirms a matching upgrade and forwards the confirmation token', async () => {
    const manager = usePackageManager()
    manager.installForm.value.package = 'demo.neko-plugin'
    manager.installForm.value.plugins_root = 'plugins/custom'
    vi.mocked(planPluginInstall).mockResolvedValue(upgradePlan)
    vi.mocked(ElMessageBox.confirm).mockResolvedValue({ action: 'confirm', value: '' } as any)
    vi.mocked(installPluginPackage).mockResolvedValue({
      ...installResponse,
      operation: 'upgrade',
      restarted: true,
    })

    await manager.handleInstall()

    expect(planPluginInstall).toHaveBeenCalledWith(
      expect.objectContaining({
        plugins_root: 'plugins/custom',
      })
    )
    expect(installPluginPackage).toHaveBeenCalledWith(
      expect.objectContaining({
        plugins_root: 'plugins/custom',
        confirm_upgrade: true,
        confirmation_token: 'a'.repeat(64),
      })
    )
  })

  it.each(['upgrade', 'reinstall', 'downgrade', 'install'] as const)(
    'records a %s from the package page as a local import',
    async (action) => {
      const manager = usePackageManager()
      manager.installForm.value.package = 'demo.neko-plugin'
      vi.mocked(planPluginInstall).mockResolvedValue({ ...upgradePlan, action })
      vi.mocked(ElMessageBox.confirm).mockResolvedValue({ action: 'confirm', value: '' } as any)
      vi.mocked(installPluginPackage).mockResolvedValue({ ...installResponse, operation: action })

      await manager.handleInstall()

      expect(installPluginPackage).toHaveBeenCalledWith(
        expect.objectContaining({ install_source: 'imported' }),
      )
    },
  )

  it.each([
    ['reinstall', 'package.install.reinstallSucceeded'],
    ['downgrade', 'package.install.downgradeSucceeded'],
  ] as const)('reports a distinct success message for %s', async (operation, messageKey) => {
    const manager = usePackageManager()
    manager.installForm.value.package = 'demo.neko-plugin'
    vi.mocked(planPluginInstall).mockResolvedValue({
      ...upgradePlan,
      action: operation,
    })
    vi.mocked(ElMessageBox.confirm).mockResolvedValue({ action: 'confirm', value: '' } as never)
    vi.mocked(installPluginPackage).mockResolvedValue({
      ...installResponse,
      operation,
    })

    await manager.handleInstall()

    expect(ElMessage.success).toHaveBeenCalledWith(
      `${messageKey}{"plugin":"demo_plugin"}`,
    )
  })

  it('installs a new plugin without upgrade credentials', async () => {
    const manager = usePackageManager()
    manager.installForm.value.package = 'demo.neko-plugin'
    vi.mocked(planPluginInstall).mockResolvedValue({
      ...upgradePlan,
      action: 'install',
      current_version: '',
      target_version: '1.0.0',
      confirmation_token: '',
    })
    vi.mocked(installPluginPackage).mockResolvedValue(installResponse)

    await manager.handleInstall()

    expect(installPluginPackage).toHaveBeenCalledWith(
      expect.not.objectContaining({ confirmation_token: expect.anything() }),
    )
  })

  it('blocks a local package from overriding a builtin outside Market', async () => {
    const manager = usePackageManager()
    manager.installForm.value.package = 'study_companion.neko-plugin'
    vi.mocked(planPluginInstall).mockResolvedValue({
      ...upgradePlan,
      action: 'override_builtin',
      plugin_id: 'study_companion',
      directory_name: 'study_companion',
      current_source: 'builtin',
      target_source: 'market',
      current_version: '0.1.5',
      target_version: '0.1.6',
    })
    await manager.handleInstall()

    expect(installPluginPackage).not.toHaveBeenCalled()
    expect(ElMessage.error).toHaveBeenCalledWith('market.autoUpgradeBlocked')
  })

  it('does not duplicate interceptor errors when refreshing plugin sources fails', async () => {
    const manager = usePackageManager()
    vi.mocked(getPluginCliPlugins).mockRejectedValue(new Error('offline'))

    await manager.refreshPluginSources()

    expect(ElMessage.warning).not.toHaveBeenCalled()
  })

  it('uses a fallback warning for refresh status errors hidden by the interceptor', async () => {
    const manager = usePackageManager()
    vi.mocked(getPluginCliPlugins).mockRejectedValue({ response: { status: 404 } })

    await manager.refreshPluginSources()

    expect(ElMessage.warning).toHaveBeenCalledWith('messages.pluginListRefreshFailed')
  })

  it('does not duplicate warnings when registry and plugin source both return 404', async () => {
    const manager = usePackageManager()
    syncRegistryAndFetchSummaries.mockResolvedValue({
      registryRefreshed: false,
      warningMessage: 'messages.resourceNotFound',
    })
    vi.mocked(getPluginCliPlugins).mockRejectedValue({ response: { status: 404 } })

    await manager.refreshPluginSources()

    expect(ElMessage.warning).toHaveBeenCalledTimes(1)
    expect(ElMessage.warning).toHaveBeenCalledWith('messages.resourceNotFound')
  })

  it('still reports a plugin source failure after a partial registry refresh warning', async () => {
    const manager = usePackageManager()
    syncRegistryAndFetchSummaries.mockResolvedValue({
      registryRefreshed: true,
      warningMessage: 'messages.pluginListRefreshPartial',
    })
    vi.mocked(getPluginCliPlugins).mockRejectedValue({ response: { status: 404 } })

    await manager.refreshPluginSources()

    expect(ElMessage.warning).toHaveBeenCalledTimes(2)
    expect(ElMessage.warning).toHaveBeenNthCalledWith(1, 'messages.pluginListRefreshPartial')
    expect(ElMessage.warning).toHaveBeenNthCalledWith(2, 'messages.pluginListRefreshFailed')
  })

  it('reports install success before a registry refresh warning', async () => {
    const manager = usePackageManager()
    manager.installForm.value.package = 'demo.neko-plugin'
    vi.mocked(planPluginInstall).mockResolvedValue({
      ...upgradePlan,
      action: 'install',
      current_version: '',
      target_version: '1.0.0',
      confirmation_token: '',
    })
    vi.mocked(installPluginPackage).mockResolvedValue(installResponse)
    syncRegistryAndFetchSummaries.mockResolvedValue({
      warningMessage: '插件列表刷新存在失败项: broken_plugin',
    })

    await manager.handleInstall()

    expect(ElMessage.success).toHaveBeenCalledWith('package.install.installSucceeded{"count":1}')
    expect(ElMessage.warning).toHaveBeenCalledWith('插件列表刷新存在失败项: broken_plugin')
    expect(vi.mocked(ElMessage.success).mock.invocationCallOrder[0]!)
      .toBeLessThan(vi.mocked(ElMessage.warning).mock.invocationCallOrder[0]!)
  })

  it('shows a warning instead of success when the install reports source warnings', async () => {
    const manager = usePackageManager()
    manager.installForm.value.package = 'demo.neko-plugin'
    vi.mocked(planPluginInstall).mockResolvedValue({
      ...upgradePlan,
      action: 'install',
      current_version: '',
      target_version: '1.0.0',
      confirmation_token: '',
    })
    vi.mocked(installPluginPackage).mockResolvedValue({
      ...installResponse,
      install_source_warning: 'lock_write_failed; sha_mismatch',
    })

    await manager.handleInstall()

    expect(ElMessage.success).not.toHaveBeenCalled()
    expect(ElMessage.warning).toHaveBeenCalledWith(
      'package.install.completedWithWarnings{"plugin":"demo_plugin","reasons":"lock_write_failed; sha_mismatch"}',
    )
  })

  it('does not install when the user cancels an upgrade', async () => {
    const manager = usePackageManager()
    manager.installForm.value.package = 'demo.neko-plugin'
    vi.mocked(planPluginInstall).mockResolvedValue(upgradePlan)
    vi.mocked(ElMessageBox.confirm).mockRejectedValue('cancel')

    await manager.handleInstall()

    expect(installPluginPackage).not.toHaveBeenCalled()
    expect(ElMessage.info).toHaveBeenCalledWith('package.install.upgradeCancelled')
  })

  it('does not install a blocked bundle conflict', async () => {
    const manager = usePackageManager()
    manager.installForm.value.package = 'demo.neko-bundle'
    vi.mocked(planPluginInstall).mockResolvedValue({
      ...upgradePlan,
      action: 'blocked',
      package_type: 'bundle',
      plugin_id: '',
      directory_name: '',
      current_version: '',
      target_version: '1.0.0',
      confirmation_token: '',
      reason: 'bundle_conflict',
    })

    await manager.handleInstall()

    expect(installPluginPackage).not.toHaveBeenCalled()
    expect(ElMessage.error).toHaveBeenCalledWith('package.install.blockedBundleConflict')
  })

  it('reports an incomplete rollback without claiming the old version was restored', async () => {
    const manager = usePackageManager()
    manager.installForm.value.package = 'demo.neko-plugin'
    vi.mocked(planPluginInstall).mockResolvedValue(upgradePlan)
    vi.mocked(ElMessageBox.confirm).mockResolvedValue({ action: 'confirm', value: '' } as any)
    vi.mocked(installPluginPackage).mockRejectedValue({
      response: {
        data: {
          detail: {
            code: 'PLUGIN_UPGRADE_ROLLED_BACK',
            details: { rollback_status: 'incomplete' },
          },
        },
      },
    })

    await manager.handleInstall()

    expect(ElMessage.error).toHaveBeenCalledWith('package.install.rollbackIncomplete')
    expect(ElMessage.error).not.toHaveBeenCalledWith('package.install.rollbackCompleted')
  })
})

describe('usePackageManager i18n messages', () => {
  it('uses i18n keys for build, inspect, verify, and analyze messages', async () => {
    const otherRef: PluginCliPluginRef = {
      root_id: 'builtin',
      directory_name: 'other_plugin',
      plugin_id: 'other_plugin',
      label: 'Other Plugin',
    }
    vi.mocked(getPluginCliPlugins).mockResolvedValue({
      count: 2,
      plugins: [],
      plugin_refs: [pluginRef, otherRef],
    })
    const selectedFromList = ref<string[]>([])
    const manager = usePackageManager({
      externalSelectedPluginIds: computed(() => selectedFromList.value),
    })
    await manager.refreshPluginSources()
    manager.clearSelection()

    await manager.handleBuild()
    expect(ElMessage.warning).toHaveBeenLastCalledWith('package.messages.selectPluginToBuild')

    manager.buildMode.value = 'bundle'
    selectedFromList.value = ['demo_plugin']
    await Promise.resolve()
    await manager.handleBuild()
    expect(ElMessage.warning).toHaveBeenLastCalledWith('package.messages.bundleRequiresTwoPlugins')

    selectedFromList.value = ['demo_plugin', 'other_plugin']
    await Promise.resolve()
    vi.mocked(buildPluginCli).mockRejectedValueOnce(new Error('bundle boom'))
    await manager.handleBuild()
    expect(ElMessage.error).toHaveBeenLastCalledWith(
      'package.messages.bundleBuildFailedWithError{"error":"Error: bundle boom"}',
    )

    vi.mocked(buildPluginCli).mockResolvedValueOnce({
      built: [],
      built_count: 1,
      failed: [],
      failed_count: 0,
      ok: true,
    })
    await manager.handleBuild()
    expect(ElMessage.success).toHaveBeenLastCalledWith('package.messages.bundleBuildCompleted')

    vi.mocked(buildPluginCli).mockResolvedValueOnce({
      built: [],
      built_count: 0,
      failed: [{ plugin: 'a', error: 'err' }],
      failed_count: 2,
      ok: false,
    })
    await manager.handleBuild()
    expect(ElMessage.warning).toHaveBeenLastCalledWith(
      'package.messages.bundleBuildPartialFailed{"count":2}',
    )

    manager.buildMode.value = 'all'
    vi.mocked(buildPluginCli).mockRejectedValueOnce(new Error('all boom'))
    await manager.handleBuild()
    expect(ElMessage.error).toHaveBeenLastCalledWith(
      'package.messages.buildFailedWithError{"error":"Error: all boom"}',
    )

    vi.mocked(buildPluginCli).mockResolvedValueOnce({
      built: [],
      built_count: 3,
      failed: [],
      failed_count: 0,
      ok: true,
    })
    await manager.handleBuild()
    expect(ElMessage.success).toHaveBeenLastCalledWith(
      'package.messages.buildCompleted{"built":3}',
    )

    vi.mocked(buildPluginCli).mockResolvedValueOnce({
      built: [],
      built_count: 2,
      failed: [{ plugin: 'x', error: 'e' }],
      failed_count: 1,
      ok: false,
    })
    await manager.handleBuild()
    expect(ElMessage.warning).toHaveBeenLastCalledWith(
      'package.messages.buildCompletedWithFailures{"built":2,"failed":1}',
    )

    manager.buildMode.value = 'selected'
    selectedFromList.value = ['demo_plugin']
    await Promise.resolve()
    vi.mocked(buildPluginCli).mockResolvedValueOnce({
      built: [{
        plugin_id: 'demo_plugin',
        package_type: 'plugin',
        plugin_ids: ['demo_plugin'],
        package_path: '/packages/demo.neko-plugin',
        profile_files: [],
        staged_files: [],
        payload_hash: 'h',
        package_size_bytes: 1,
        staged_file_count: 0,
        profile_file_count: 0,
      }],
      built_count: 1,
      failed: [],
      failed_count: 0,
      ok: true,
    })
    await manager.handleBuild()
    expect(ElMessage.success).toHaveBeenLastCalledWith(
      'package.messages.buildCompleted{"built":1}',
    )

    vi.mocked(buildPluginCli).mockRejectedValueOnce(new Error('single boom'))
    await manager.handleBuild()
    expect(ElMessage.warning).toHaveBeenLastCalledWith(
      'package.messages.buildCompletedWithFailures{"built":0,"failed":1}',
    )

    manager.packageRef.value.package = '   '
    await manager.handleInspect()
    expect(ElMessage.warning).toHaveBeenLastCalledWith('package.install.packageRequired')

    manager.packageRef.value.package = 'demo.neko-plugin'
    vi.mocked(inspectPluginPackage).mockResolvedValueOnce({
      package_path: 'demo.neko-plugin',
      package_type: 'plugin',
      package_id: 'demo_plugin',
      metadata_found: true,
      payload_hash: 'h',
      payload_hash_verified: true,
      contents: [],
      profile_files: [],
      plugins: [],
      manifest_summary: {},
    } as any)
    await manager.handleInspect()
    expect(ElMessage.success).toHaveBeenLastCalledWith('package.messages.inspectCompleted')

    manager.packageRef.value.package = ''
    await manager.handleVerify()
    expect(ElMessage.warning).toHaveBeenLastCalledWith('package.install.packageRequired')

    manager.packageRef.value.package = 'demo.neko-plugin'
    vi.mocked(verifyPluginPackage).mockResolvedValueOnce({ ok: true } as any)
    await manager.handleVerify()
    expect(ElMessage.success).toHaveBeenLastCalledWith('package.messages.verifyPassed')

    vi.mocked(verifyPluginPackage).mockResolvedValueOnce({ ok: false } as any)
    await manager.handleVerify()
    expect(ElMessage.warning).toHaveBeenLastCalledWith('package.messages.verifyFailed')

    manager.analyzeForm.value.plugins = []
    await manager.handleAnalyze()
    expect(ElMessage.warning).toHaveBeenLastCalledWith('package.messages.selectAtLeastOnePlugin')

    manager.analyzeForm.value.plugins = ['demo_plugin']
    vi.mocked(analyzePluginBundle).mockResolvedValueOnce({ ok: true } as any)
    await manager.handleAnalyze()
    expect(ElMessage.success).toHaveBeenLastCalledWith('package.messages.analyzeCompleted')

    vi.mocked(analyzePluginBundle).mockRejectedValueOnce(new Error('analyze boom'))
    await manager.handleAnalyze()
    expect(ElMessage.error).toHaveBeenLastCalledWith(
      'package.messages.analyzeFailedWithError{"error":"Error: analyze boom"}',
    )
  })

  it('defines common.retry and all package.messages keys across all 8 locales', () => {
    const locales = { 'en-US': en, es, ja, ko, pt, ru, 'zh-CN': zhCN, 'zh-TW': zhTW }
    const expectedKeys = [
      'selectPluginToBuild',
      'bundleRequiresTwoPlugins',
      'bundleBuildFailedWithError',
      'bundleBuildCompleted',
      'bundleBuildPartialFailed',
      'buildFailedWithError',
      'buildCompletedWithFailures',
      'buildCompleted',
      'inspectCompleted',
      'verifyPassed',
      'verifyFailed',
      'selectAtLeastOnePlugin',
      'analyzeCompleted',
      'analyzeFailedWithError',
    ] as const
    for (const [name, pack] of Object.entries(locales)) {
      expect(typeof pack.common.retry, `${name} common.retry`).toBe('string')
      expect(pack.common.retry.length, `${name} common.retry`).toBeGreaterThan(0)
      for (const key of expectedKeys) {
        const val = pack.package.messages[key]
        expect(typeof val, `${name} package.messages.${key}`).toBe('string')
        expect(val.length, `${name} package.messages.${key}`).toBeGreaterThan(0)
      }
    }
  })

  it('defines plugin packaging UI, dashboard, and moreTools keys across all 8 locales', () => {
    const locales = { 'en-US': en, es, ja, ko, pt, ru, 'zh-CN': zhCN, 'zh-TW': zhTW }
    const dashboardKeys = [
      'serviceOnline',
      'serviceOffline',
      'topConsumers',
      'noActiveMetrics',
      'attentionTitle',
      'allRunningWell',
      'crashedAlert',
      'quickOpenPlugins',
      'quickOpenPrivacy',
      'quickOpenLogs',
    ] as const
    const packageManagerKeys = Object.keys(en.packageManager) as Array<keyof typeof en.packageManager>
    expect(packageManagerKeys.length).toBeGreaterThan(30)

    for (const [name, pack] of Object.entries(locales)) {
      expect(pack.nav.packageManager, `${name} nav.packageManager`).toBe(pack.plugins.openPackageManager)
      expect(pack.nav.packageManager, `${name} packageManager.title`).toBe(pack.packageManager.title)
      expect(pack.nav.packageManager).not.toBe('包管理')
      expect(pack.nav.packageManager).not.toBe('Package Manager')
      expect(pack.plugins.moreTools.length, `${name} plugins.moreTools`).toBeGreaterThan(0)
      expect(pack.packageManager.keepTempDir.toLowerCase()).not.toContain('staging')
      expect(pack.packageManager.buildTargetHint, `${name} buildTargetHint placeholder`).toContain('{count}')
      expect(pack.dashboard.crashedAlert, `${name} crashedAlert placeholder`).toContain('{count}')

      for (const key of dashboardKeys) {
        const val = pack.dashboard[key]
        expect(typeof val, `${name} dashboard.${key}`).toBe('string')
        expect(val.length, `${name} dashboard.${key}`).toBeGreaterThan(0)
      }

      for (const key of packageManagerKeys) {
        const val = pack.packageManager[key]
        expect(typeof val, `${name} packageManager.${key}`).toBe('string')
        expect(val.length, `${name} packageManager.${key}`).toBeGreaterThan(0)
      }
    }
  })
})
