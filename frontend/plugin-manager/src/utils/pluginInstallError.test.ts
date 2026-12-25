import { describe, expect, it } from 'vitest'

import { pluginPackageSizeDetails, resolvePluginInstallErrorKey } from './pluginInstallError'
import { PERMISSION_ERROR_KEYS, permissionErrorKey, readPermissionErrorFile } from './pluginPermissionErrors'
import { allPluginConsentMessages as pluginConsentMessages } from '@/i18n/plugin-consent/testing'

describe('resolvePluginInstallErrorKey', () => {
  it.each([
    ['package_size_exceeded', 'market.packageSizeExceeded'],
    ['download_timeout', 'market.downloadTimeout'],
    ['download_network_error', 'market.downloadNetworkError'],
    ['download_http_error', 'market.downloadHttpError'],
    ['insufficient_disk_space', 'market.insufficientDiskSpace'],
    ['download_write_failed', 'market.downloadWriteFailed'],
    ['PLUGIN_EXEC_STATE_ROOT_COLLISION', 'market.execStateRootCollision'],
    ['override_rollback_completed', 'market.upgradeRollback'],
    ['override_rollback_incomplete', 'market.rollbackIncomplete'],
    ['override_source_changed', 'market.overrideSourceChanged'],
    ['override_confirmation_changed', 'market.confirmationChanged'],
    ['override_confirmation_required', 'market.confirmationRequired'],
    ['manual_takeover_confirmation_required', 'market.confirmationRequired'],
    ['manual_takeover_plan_changed', 'market.confirmationChanged'],
    ['manual_takeover_source_changed', 'market.confirmationChanged'],
    ['override_target_exists', 'market.autoUpgradeBlocked'],
    ['override_start_failed', 'market.overrideStartFailed'],
    ['INSTALL_SOURCE_READ_ONLY', 'market.lockWriteFailed'],
    ['PLUGIN_BUILTIN_OVERRIDE_MARKET_REQUIRED', 'market.autoUpgradeBlocked'],
    ['market_install_conflict', 'market.installAlreadyRunning'],
    ['market_release_mismatch', 'market.releaseMismatch'],
    ['market_catalog_unavailable', 'market.marketListFetchFailed'],
    ['market_catalog_not_configured', 'market.catalogNotConfigured'],
  ])('maps %s to a localized key', (code, key) => {
    expect(resolvePluginInstallErrorKey(code)).toBe(key)
  })

  it('uses a localized generic message for unknown backend codes', () => {
    expect(resolvePluginInstallErrorKey('backend_english_detail')).toBe('market.installFailed')
  })
})

describe('pluginPackageSizeDetails', () => {
  it('promotes a rounded unit boundary instead of showing 1024 KiB', () => {
    expect(pluginPackageSizeDetails({
      actual_bytes: 1048575, maximum_bytes: 524288000, size_source: 'content_length',
    })?.actual).toBe('1 MiB')
  })

  it('keeps a one-byte overflow visible despite rounded binary units', () => {
    expect(pluginPackageSizeDetails({
      actual_bytes: 524288001, maximum_bytes: 524288000, size_source: 'content_length',
    })?.actual).toBe('500 MiB (524288001 B)')
  })

  it('formats the reported package and limit using binary units', () => {
    expect(pluginPackageSizeDetails({
      actual_bytes: 264366702, maximum_bytes: 209715200, size_source: 'content_length',
    })).toEqual({ actual: '252.12 MiB', limit: '200 MiB', source: 'content_length', actualBytes: 264366702, maximumBytes: 209715200 })
  })

  it.each([null, {}, { actual_bytes: '600', maximum_bytes: 500, size_source: 'content_length' },
    { actual_bytes: Infinity, maximum_bytes: 500, size_source: 'content_length' },
    { actual_bytes: 600, maximum_bytes: 0, size_source: 'content_length' },
    { actual_bytes: 600, maximum_bytes: 500, size_source: 'unknown' },
  ])('ignores missing or malformed details: %j', (details) => {
    expect(pluginPackageSizeDetails(details)).toBeNull()
  })
})

describe('permission error codes', () => {
  const codes = [
    ['PLUGIN_PERMISSION_SOURCE_UNKNOWN', 'pluginConsent.errors.sourceUnknown'],
    ['PLUGIN_PERMISSIONS_READ_FAILED', 'pluginConsent.errors.readFailed'],
    ['PLUGIN_PERMISSIONS_CORRUPT', 'pluginConsent.errors.corrupt'],
    ['PLUGIN_PERMISSIONS_UNSUPPORTED_VERSION', 'pluginConsent.errors.unsupportedVersion'],
    ['PLUGIN_PERMISSIONS_WRITE_FAILED', 'pluginConsent.errors.writeFailed'],
    ['PLUGIN_HOST_STATE_READ_FAILED', 'pluginConsent.errors.readFailed'],
    ['PLUGIN_HOST_STATE_CORRUPT', 'pluginConsent.errors.corrupt'],
    ['PLUGIN_HOST_STATE_UNSUPPORTED_VERSION', 'pluginConsent.errors.unsupportedVersion'],
    ['PLUGIN_HOST_STATE_WRITE_FAILED', 'pluginConsent.errors.writeFailed'],
  ] as const

  it('covers exactly the listed codes', () => {
    expect(Object.keys(PERMISSION_ERROR_KEYS).sort()).toEqual(codes.map(([code]) => code.toLowerCase()).sort())
  })

  // Local installs report the server's code, Market tasks the lower-cased one.
  it.each(codes.flatMap(([code, key]) => [[code, key], [code.toLowerCase(), key]]))(
    'install errors map %s to %s',
    (code, key) => {
      expect(resolvePluginInstallErrorKey(code)).toBe(key)
      expect(permissionErrorKey(code)).toBe(key)
    },
  )

  it.each(Object.entries(pluginConsentMessages))('%s has a message for every code', (_, messages) => {
    for (const [, key] of codes) {
      const name = key.replace('pluginConsent.errors.', '') as keyof typeof messages.errors
      expect(messages.errors[name]).toEqual(expect.any(String))
    }
    expect(messages.errors.corrupt).toContain('plugin_host_state.json')
    expect(messages.errors.corrupt).not.toContain('plugin_permissions.json')
    expect(messages.errors.corrupt).not.toMatch(
      /Move that file|restart N\.E\.K\.O|reinicia N\.E\.K\.O|reinicie o N\.E\.K\.O|перезапустите N\.E\.K\.O|N\.E\.K\.O を再起動|N\.E\.K\.O를 다시 시작|重启 N\.E\.K\.O|重新啟動 N\.E\.K\.O/i,
    )
    expect(messages.errors.corruptFile).toEqual(expect.any(String))
    expect(messages.errors.corruptFile).toContain('{file}')
    expect(messages.errors.corruptFile).not.toContain('plugin_permissions.json')
    const interpolated = messages.errors.corruptFile.replaceAll('{file}', 'plugin_permissions.json')
    expect(interpolated).toContain('plugin_permissions.json')
    expect(interpolated).not.toContain('{file}')
  })

  it('ignores other codes', () => {
    expect(permissionErrorKey('PLUGIN_CONSENT_CHANGED')).toBeNull()
    expect(permissionErrorKey('toString')).toBeNull()
    expect(permissionErrorKey(undefined)).toBeNull()
  })
})

describe('readPermissionErrorFile', () => {
  it('extracts details.source_file across supported Axios error shapes', () => {
    expect(readPermissionErrorFile({
      response: { data: { details: { source_file: 'plugin_permissions.json', file: 'plugin_host_state.json' } } },
    })).toBe('plugin_permissions.json')
    expect(readPermissionErrorFile({
      response: { data: { detail: { details: { source_file: '  plugin_consents.json  ', file: 'plugin_host_state.json' } } } },
    })).toBe('plugin_consents.json')
    expect(readPermissionErrorFile({
      response: { data: { error: { details: { source_file: 'plugin_install_lock.json' } } } },
    })).toBe('plugin_install_lock.json')
  })

  it('falls back to details.file when source_file is absent or blank', () => {
    expect(readPermissionErrorFile({
      response: { data: { details: { source_file: '   ', file: 'plugin_host_state.json' } } },
    })).toBe('plugin_host_state.json')
  })

  it.each([
    null,
    {},
    { response: { data: { details: {} } } },
    { response: { data: { details: { source_file: '../secret.json', file: 'plugin_host_state.json' } } } },
    { response: { data: { details: { source_file: 'nested/plugin_permissions.json' } } } },
    { response: { data: { details: { source_file: 'C:\\data\\plugin_permissions.json' } } } },
    { response: { data: { details: { source_file: '..' } } } },
    { response: { data: { details: { file: '/etc/passwd' } } } },
    { response: { data: { details: { source_file: 123 } } } },
  ])('returns null for missing or unsafe file values: %j', (error) => {
    expect(readPermissionErrorFile(error)).toBeNull()
  })
})
