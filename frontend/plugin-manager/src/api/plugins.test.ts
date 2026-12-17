import { beforeEach, describe, expect, it, vi } from 'vitest'

const postMock = vi.fn()
const getMock = vi.fn()
const delMock = vi.fn()
const putMock = vi.fn()

vi.mock('@/api', () => ({
  get: getMock,
  post: postMock,
  del: delMock,
  put: putMock,
}))

describe('plugin deletion', () => {
  it('clears the pending-reload flag once the plugin is uninstalled', async () => {
    const { deletePlugin } = await import('./plugins')
    const { hasPendingReload, setPendingReload } = await import('@/utils/pendingReload')
    setPendingReload('gone', true)
    delMock.mockRejectedValueOnce(new Error('busy'))
    await expect(deletePlugin('gone')).rejects.toThrow('busy')
    expect(hasPendingReload('gone')).toBe(true)

    delMock.mockResolvedValueOnce({ success: true, plugin_id: 'gone', message: '' })
    await deletePlugin('gone')
    expect(delMock).toHaveBeenLastCalledWith('/plugin/gone')
    expect(hasPendingReload('gone')).toBe(false)
  })
})

describe('plugin hosted UI API', () => {
  it('passes caller options through to aggregate refreshes unchanged', async () => {
    const { refreshPluginsRegistry } = await import('./plugins')
    await refreshPluginsRegistry({
      timeout: 1234,
      preserveMessagesOn404: true,
      headers: { 'X-Other': 'value' },
    })
    expect(postMock).toHaveBeenCalledWith('/plugins/refresh', undefined, {
      timeout: 1234,
      preserveMessagesOn404: true,
      headers: { 'X-Other': 'value' },
    })
  })
  beforeEach(() => {
    postMock.mockReset()
    getMock.mockReset()
    putMock.mockReset()
  })

  it('writes only the auto-start preference through a dedicated PUT', async () => {
    putMock.mockResolvedValue({ success: true, plugin_id: 'demo plugin', auto_start: false })
    const { setPluginAutoStart } = await import('./plugins')

    await setPluginAutoStart('demo plugin', false)

    expect(putMock).toHaveBeenCalledWith('/plugin/demo%20plugin/auto-start', { auto_start: false })
    expect(postMock).not.toHaveBeenCalled()
  })

  it('merges locale with existing plugin list parameters', async () => {
    const { getPlugins } = await import('./plugins')

    getPlugins('zh-CN', {
      params: { source: 'local' },
      timeout: 1000,
    })

    expect(getMock).toHaveBeenCalledWith('/plugins', {
      params: { source: 'local', locale: 'zh-CN' },
      timeout: 1000,
    })
  })

  it.each([
    ['startPlugin', '/plugin/demo%20plugin/start'],
    ['reloadPlugin', '/plugin/demo%20plugin/reload'],
  ] as const)('gives %s a dedicated lifecycle timeout and message', async (functionName, url) => {
    postMock.mockResolvedValue({ success: true })
    const pluginApi = await import('./plugins')

    await pluginApi[functionName]('demo plugin')

    expect(postMock).toHaveBeenCalledWith(url, undefined, {
      timeout: 45000,
      timeoutErrorMessageKey: 'messages.pluginLifecycleTimeout',
    })
  })

  it('does not let Axios truncate an aggregate reload', async () => {
    postMock.mockResolvedValue({ success: true })
    const { reloadAllPlugins } = await import('./plugins')

    await reloadAllPlugins()

    expect(postMock).toHaveBeenCalledWith('/plugins/reload', undefined, {
      timeout: 0,
    })
  })

  it('preserves URLSearchParams when merging locale', async () => {
    const { getPlugins } = await import('./plugins')
    const input = new URLSearchParams([
      ['source', 'local'],
      ['tag', 'one'],
      ['tag', 'two'],
    ])

    getPlugins('zh-CN', { params: input })

    const requestConfig = getMock.mock.calls[0]?.[1]
    expect(requestConfig.params).toBeInstanceOf(URLSearchParams)
    expect(Array.from(requestConfig.params.entries())).toEqual([
      ['source', 'local'],
      ['tag', 'one'],
      ['tag', 'two'],
      ['locale', 'zh-CN'],
    ])
  })

  it('silences initial hosted action errors while passing its timeout', async () => {
    postMock.mockResolvedValue({ ok: true })
    const { callPluginHostedSurfaceAction } = await import('./plugins')

    await callPluginHostedSurfaceAction(
      'demo plugin',
      'long action',
      { input: 'x' },
      { kind: 'panel', id: 'main', locale: 'zh-CN', timeoutMs: 80000 }
    )

    expect(postMock).toHaveBeenCalledWith(
      '/plugin/demo%20plugin/hosted-ui/action/long%20action',
      {
        args: { input: 'x' },
        kind: 'panel',
        surface_id: 'main',
        locale: 'zh-CN',
        timeout_ms: 80000,
      },
      { suppressPluginNotRunningMessage: true, timeout: 80000 }
    )
  })

  it('keeps the global error message for a user-initiated hosted action', async () => {
    postMock.mockResolvedValue({ ok: true })
    const { callPluginHostedSurfaceAction } = await import('./plugins')

    await callPluginHostedSurfaceAction(
      'demo',
      'save',
      {},
      {
        kind: 'panel',
        id: 'main',
        userInitiated: true,
      }
    )

    expect(postMock).toHaveBeenCalledWith(
      '/plugin/demo/hosted-ui/action/save',
      expect.objectContaining({ timeout_ms: undefined }),
      { suppressPluginNotRunningMessage: false }
    )
  })

  it('passes an action abort signal to the HTTP request', async () => {
    postMock.mockResolvedValue({ ok: true })
    const { callPluginHostedSurfaceAction } = await import('./plugins')
    const controller = new AbortController()

    await callPluginHostedSurfaceAction(
      'demo',
      'slow',
      {},
      {
        kind: 'panel',
        id: 'main',
        signal: controller.signal,
      }
    )

    expect(postMock).toHaveBeenCalledWith(
      '/plugin/demo/hosted-ui/action/slow',
      expect.any(Object),
      expect.objectContaining({ signal: controller.signal })
    )
  })

  it('passes the requested locale when loading hosted surface source', async () => {
    getMock.mockResolvedValue({ source: 'Guide' })
    const { getPluginHostedSurfaceSource } = await import('./plugins')

    await getPluginHostedSurfaceSource('study companion', {
      kind: 'docs',
      id: 'onboarding',
      locale: 'pt',
    })

    expect(getMock).toHaveBeenCalledWith('/plugin/study%20companion/hosted-ui/source', {
      params: {
        kind: 'docs',
        id: 'onboarding',
        locale: 'pt',
      },
    })
  })

  it('preserves mode=service when normalizing plugin UI surface info', async () => {
    getMock.mockResolvedValue({
      surfaces: [
        {
          id: 'main',
          kind: 'panel',
          mode: 'service',
          entry: '/dashboard',
          url: '/plugin/demo/service/dashboard',
          available: true,
        },
      ],
      warnings: [],
    })
    const { getPluginUiSurfaceInfo } = await import('./plugins')

    const info = await getPluginUiSurfaceInfo('demo', 'en-US')

    expect(info.surfaces).toHaveLength(1)
    expect(info.surfaces[0]?.mode).toBe('service')
    expect(info.surfaces[0]?.url).toBe('/plugin/demo/service/dashboard')
  })
})
