import { beforeEach, describe, expect, it, vi } from 'vitest'

const { getMock, putMock, delMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  putMock: vi.fn(),
  delMock: vi.fn(),
}))
const appLocale = vi.hoisted(() => ({ value: 'ja' }))

vi.mock('./index', () => ({ get: getMock, put: putMock, del: delMock }))
vi.mock('@/i18n', () => ({ getLocale: () => appLocale.value }))

const localized = (locale: string) => ({ suppressErrorMessage: true, params: { locale } })

describe('permission requests carry the UI language', () => {
  beforeEach(() => {
    getMock.mockReset()
    putMock.mockReset()
    delMock.mockReset()
    appLocale.value = 'ja'
  })

  it('sends locale on every request whose response holds declared reasons', async () => {
    const api = await import('./pluginPermissions')

    await api.getPermissionPanel('my plugin')
    await api.getPendingPermissions()
    await api.getPrivacyOverview()
    await api.getPrivacyGroup('memory')
    await api.decidePermission('my plugin', 'system.fs:read', 'granted', 'anytime')
    await api.clearPermission('my plugin', 'system.fs:read')

    expect(getMock.mock.calls).toEqual([
      ['/plugin-permissions/plugins/my%20plugin/panel', localized('ja')],
      ['/plugin-permissions/pending', localized('ja')],
      ['/plugin-permissions/privacy', localized('ja')],
      ['/plugin-permissions/privacy/memory', localized('ja')],
    ])
    expect(putMock).toHaveBeenCalledWith(
      '/plugin-permissions/plugins/my%20plugin/permissions/system.fs%3Aread',
      { state: 'granted', condition: 'anytime' },
      localized('ja')
    )
    expect(delMock).toHaveBeenCalledWith(
      '/plugin-permissions/plugins/my%20plugin/permissions/system.fs%3Aread',
      localized('ja')
    )
  })

  it('reads the language at request time, so a switch applies to the next load', async () => {
    const api = await import('./pluginPermissions')

    await api.getPermissionPanel('p')
    appLocale.value = 'zh-TW'
    await api.getPermissionPanel('p')

    expect(getMock.mock.calls.map((call) => call[1].params.locale)).toEqual(['ja', 'zh-TW'])
  })

  it('leaves requests without declared reasons unchanged', async () => {
    const api = await import('./pluginPermissions')

    await api.getPermissionCatalog()
    await api.getPermissionAuditHistory('p')

    expect(getMock.mock.calls).toEqual([
      ['/plugin-permissions/catalog', { suppressErrorMessage: true }],
      ['/plugin-permissions/plugins/p/audit?limit=1', { suppressErrorMessage: true }],
    ])
  })
})
