// @vitest-environment happy-dom

import { beforeEach, describe, expect, it, vi } from 'vitest'
import axios, { AxiosHeaders } from 'axios'
import type { AxiosError, AxiosRequestConfig, InternalAxiosRequestConfig } from 'axios'

const requestMocks = vi.hoisted(() => ({
  errorMessage: vi.fn(),
  closeAllMessages: vi.fn(),
  connectionStore: {
    disconnected: false,
    markConnected: vi.fn(),
    markDisconnected: vi.fn(),
  },
}))

vi.mock('element-plus', () => ({
  ElMessage: {
    error: requestMocks.errorMessage,
    closeAll: requestMocks.closeAllMessages,
  },
}))

vi.mock('@/stores/connection', () => ({
  useConnectionStore: () => requestMocks.connectionStore,
}))

vi.mock('@/i18n', () => ({
  messageKeyReady: vi.fn(async (key: string) => key),
  i18n: {
    global: {
      t: (key: string) => key,
    },
  },
}))

import request, { formatHttpError, stripJsonContentTypeForFormData } from './request'

type ErrorScenario = {
  message: string
  code?: string
  request?: unknown
  response?: {
    status: number
    data: unknown
    headers?: Record<string, string>
  }
}

function rejectWith(scenario: ErrorScenario, config: AxiosRequestConfig = {}): Promise<unknown> {
  return request.get('/test', {
    ...config,
    adapter: async (requestConfig) => {
      const error = Object.assign(new Error(scenario.message), scenario, {
        config: requestConfig,
        isAxiosError: true,
        name: 'AxiosError',
        toJSON: () => ({}),
      }) as AxiosError
      throw error
    },
  })
}

describe('request FormData handling', () => {
  it('removes application/json Content-Type so the browser can set multipart boundary', () => {
    const formData = new FormData()
    formData.append('file', new Blob(['demo']), 'demo.neko-plugin')
    const config = {
      data: formData,
      headers: {
        'Content-Type': 'application/json',
      },
    } as unknown as InternalAxiosRequestConfig

    stripJsonContentTypeForFormData(config)

    expect((config.headers as Record<string, unknown>)['Content-Type']).toBeUndefined()
  })

  it('leaves JSON Content-Type intact for JSON payloads', () => {
    const config = {
      data: { plugin: 'demo' },
      headers: {
        'Content-Type': 'application/json',
      },
    } as unknown as InternalAxiosRequestConfig

    stripJsonContentTypeForFormData(config)

    expect((config.headers as Record<string, unknown>)['Content-Type']).toBe('application/json')
  })
})

describe('formatHttpError', () => {
  it('formats FastAPI 422 array details into readable messages', () => {
    const message = formatHttpError({
      response: {
        data: {
          detail: [
            {
              loc: ['body', 'plugin_refs', 0, 'directory_name'],
              msg: 'Field required',
            },
            {
              loc: ['query', 'on_conflict'],
              msg: 'String should match pattern',
            },
          ],
        },
      },
    })

    expect(message).toBe(
      'body.plugin_refs.0.directory_name: Field required; query.on_conflict: String should match pattern',
    )
  })

  it('formats object details without leaking [object Object]', () => {
    const message = formatHttpError({
      response: {
        data: {
          detail: {
            code: 'PLUGIN_CLI_INVALID_REQUEST',
            details: {
              action: 'build',
              error_type: 'ValueError',
            },
          },
        },
      },
    })

    expect(message).toContain('PLUGIN_CLI_INVALID_REQUEST')
    expect(message).toContain('ValueError')
    expect(message).not.toContain('[object Object]')
  })

  it('prefers explicit server messages when present', () => {
    const message = formatHttpError({
      response: {
        data: {
          message: 'target_dir must be inside packages root',
          code: 'PLUGIN_CLI_INVALID_REQUEST',
          details: { action: 'build' },
        },
      },
    })

    expect(message).toBe('target_dir must be inside packages root')
  })

  it('returns an empty string for HTTP responses without useful details', () => {
    const message = formatHttpError({
      response: {
        data: {},
      },
      message: 'Request failed with status code 500',
    })

    expect(message).toBe('')
  })
})

describe('hosted panel error suppression', () => {
  beforeEach(() => {
    requestMocks.errorMessage.mockReset()
    requestMocks.closeAllMessages.mockReset()
    requestMocks.connectionStore.disconnected = false
    requestMocks.connectionStore.markConnected.mockReset()
    requestMocks.connectionStore.markDisconnected.mockReset()
    requestMocks.connectionStore.markDisconnected.mockImplementation(() => {
      requestMocks.connectionStore.disconnected = true
    })
  })

  it('silences PLUGIN_NOT_RUNNING only when an automatic panel request opts in', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)

    await expect(rejectWith({
      message: 'Request failed with status code 409',
      response: {
        status: 409,
        data: { detail: 'Plugin is not running' },
        headers: { 'x-error-code': 'PLUGIN_NOT_RUNNING' },
      },
    }, {
      suppressPluginNotRunningMessage: true,
    } as AxiosRequestConfig)).rejects.toThrow('Request failed with status code 409')

    expect(consoleError).not.toHaveBeenCalled()
    expect(requestMocks.errorMessage).not.toHaveBeenCalled()
    consoleError.mockRestore()
  })

  it('lets a domain caller replace the generic error toast', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)

    await expect(rejectWith({
      message: 'Request failed with status code 500',
      response: {
        status: 500,
        data: { detail: 'C:\\Users\\name\\private.neko-plugin is invalid' },
      },
    }, {
      suppressErrorMessage: true,
    } as AxiosRequestConfig)).rejects.toThrow('Request failed with status code 500')

    expect(consoleError).not.toHaveBeenCalled()
    expect(requestMocks.errorMessage).not.toHaveBeenCalled()
    consoleError.mockRestore()
  })

  it('keeps PLUGIN_NOT_RUNNING visible for a user-initiated panel request', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)

    await expect(rejectWith({
      message: 'Request failed with status code 409',
      response: {
        status: 409,
        data: { detail: 'Plugin is not running' },
        headers: { 'x-error-code': 'PLUGIN_NOT_RUNNING' },
      },
    }, {
      suppressPluginNotRunningMessage: false,
    } as AxiosRequestConfig)).rejects.toThrow('Request failed with status code 409')

    expect(consoleError).toHaveBeenCalledWith('Response error:', expect.anything())
    expect(requestMocks.errorMessage).toHaveBeenCalledWith('Plugin is not running')
    consoleError.mockRestore()
  })

  it('translates PLUGIN_NOT_RUNNING through the frontend locale bundle when available', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const { i18n } = await import('@/i18n')
    const origT = i18n.global.t
    i18n.global.t = ((key: string) =>
      key === 'plugins.hostedUi.pluginNotRunning' ? '插件未运行，请先启动。' : key
    ) as typeof i18n.global.t

    try {
      await expect(rejectWith({
        message: 'Request failed with status code 409',
        response: {
          status: 409,
          data: { detail: 'Plugin is not running' },
          headers: { 'x-error-code': 'PLUGIN_NOT_RUNNING' },
        },
      })).rejects.toThrow('Request failed with status code 409')

      expect(requestMocks.errorMessage).toHaveBeenCalledWith('插件未运行，请先启动。')
    } finally {
      i18n.global.t = origT
      consoleError.mockRestore()
    }
  })

  it('preserves existing messages for opted-in 404 requests', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)

    await expect(rejectWith({
      message: 'Request failed with status code 404',
      response: {
        status: 404,
        data: { detail: 'Missing plugin source' },
      },
    }, {
      preserveMessagesOn404: true,
    } as AxiosRequestConfig)).rejects.toThrow('Request failed with status code 404')

    expect(requestMocks.closeAllMessages).not.toHaveBeenCalled()
    consoleError.mockRestore()
  })

  it('still closes existing messages for ordinary 404 requests', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)

    await expect(rejectWith({
      message: 'Request failed with status code 404',
      response: {
        status: 404,
        data: { detail: 'Missing plugin source' },
      },
    })).rejects.toThrow('Request failed with status code 404')

    expect(requestMocks.closeAllMessages).toHaveBeenCalledTimes(1)
    consoleError.mockRestore()
  })

  it('does not hide a 500 response from an automatic panel request', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)

    await expect(rejectWith({
      message: 'Request failed with status code 500',
      response: {
        status: 500,
        data: { detail: 'Internal failure' },
      },
    }, {
      suppressPluginNotRunningMessage: true,
    } as AxiosRequestConfig)).rejects.toThrow('Request failed with status code 500')

    expect(consoleError).toHaveBeenCalledWith('Response error:', expect.anything())
    expect(requestMocks.errorMessage).toHaveBeenCalledWith('Internal failure')
    consoleError.mockRestore()
  })

  it('replaces the server text of a permission-store failure with what to do', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)

    await expect(rejectWith({
      message: 'Request failed with status code 500',
      response: {
        status: 500,
        data: {
          detail: {
            code: 'PLUGIN_PERMISSIONS_CORRUPT',
            message: 'Uninstall could not clear the plugin\'s permission grants',
          },
        },
      },
    })).rejects.toThrow('Request failed with status code 500')

    expect(requestMocks.errorMessage).toHaveBeenCalledWith('pluginConsent.errors.corrupt')
    consoleError.mockRestore()
  })

  it('waits for the permission-store words only when it shows them', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const { messageKeyReady } = await import('@/i18n')
    vi.mocked(messageKeyReady).mockClear()
    const failure = (status: number) => ({
      message: `Request failed with status code ${status}`,
      response: { status, data: { detail: { code: 'PLUGIN_PERMISSIONS_CORRUPT' } } },
    })

    await expect(rejectWith(failure(404))).rejects.toThrow('404')
    await expect(rejectWith(failure(500), { suppressErrorMessage: true } as AxiosRequestConfig)).rejects.toThrow('500')
    expect(messageKeyReady).not.toHaveBeenCalled()

    await expect(rejectWith(failure(500))).rejects.toThrow('500')
    expect(messageKeyReady).toHaveBeenCalledWith('pluginConsent.errors.corrupt')
    consoleError.mockRestore()
  })

  it('formats corruptFile with details.source_file when present and falls back to corrupt when absent', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const { i18n, messageKeyReady } = await import('@/i18n')
    const origT = i18n.global.t
    const tSpy = vi.fn((key: string, params?: Record<string, unknown>) => (
      params?.file ? `${key}:${String(params.file)}` : key
    ))
    i18n.global.t = tSpy as unknown as typeof i18n.global.t

    try {
      vi.mocked(messageKeyReady).mockClear()
      await expect(rejectWith({
        message: 'Request failed with status code 500',
        response: {
          status: 500,
          data: {
            detail: {
              code: 'PLUGIN_HOST_STATE_CORRUPT',
              details: {
                file: 'plugin_host_state.json',
                source_file: 'plugin_permissions.json',
              },
            },
          },
        },
      })).rejects.toThrow('Request failed with status code 500')

      expect(messageKeyReady).toHaveBeenCalledWith('pluginConsent.errors.corruptFile')
      expect(tSpy).toHaveBeenCalledWith('pluginConsent.errors.corruptFile', { file: 'plugin_permissions.json' })
      expect(requestMocks.errorMessage).toHaveBeenCalledWith('pluginConsent.errors.corruptFile:plugin_permissions.json')

      requestMocks.errorMessage.mockClear()
      vi.mocked(messageKeyReady).mockClear()
      tSpy.mockClear()

      await expect(rejectWith({
        message: 'Request failed with status code 500',
        response: {
          status: 500,
          data: {
            detail: {
              code: 'PLUGIN_HOST_STATE_CORRUPT',
            },
          },
        },
      })).rejects.toThrow('Request failed with status code 500')

      expect(messageKeyReady).toHaveBeenCalledWith('pluginConsent.errors.corrupt')
      expect(requestMocks.errorMessage).toHaveBeenCalledWith('pluginConsent.errors.corrupt')
    } finally {
      i18n.global.t = origT
      consoleError.mockRestore()
    }
  })

  it('does not repeat a network error when shared probe waiters are already disconnected', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const healthProbe = vi.spyOn(axios, 'get').mockRejectedValue(new Error('health unavailable'))
    requestMocks.connectionStore.disconnected = true

    const results = await Promise.allSettled([
      rejectWith({ message: 'Network Error', request: {} }),
      rejectWith({ message: 'Network Error', request: {} }),
      rejectWith({ message: 'Network Error', request: {} }),
    ])

    expect(results.every((result) => result.status === 'rejected')).toBe(true)
    expect(healthProbe).toHaveBeenCalledTimes(1)
    expect(requestMocks.errorMessage).not.toHaveBeenCalled()
    healthProbe.mockRestore()
    consoleError.mockRestore()
  })

  it('does not hide a network error from an automatic panel request', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const healthProbe = vi.spyOn(axios, 'get').mockRejectedValue(new Error('health unavailable'))

    await expect(rejectWith({
      message: 'Network Error',
      request: {},
    }, {
      suppressPluginNotRunningMessage: true,
    } as AxiosRequestConfig)).rejects.toThrow('Network Error')

    expect(consoleError).toHaveBeenCalledWith('Response error:', expect.anything())
    expect(requestMocks.errorMessage).toHaveBeenCalledWith('messages.networkError')
    expect(requestMocks.connectionStore.markDisconnected).toHaveBeenCalledTimes(1)
    healthProbe.mockRestore()
    consoleError.mockRestore()
  })

  it('keeps the connection marked healthy when the failed endpoint is followed by a successful health check', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const healthProbe = vi.spyOn(axios, 'get').mockResolvedValue({ status: 200 })

    await expect(rejectWith({
      message: 'Network Error',
      request: {},
    })).rejects.toThrow('Network Error')

    expect(healthProbe).toHaveBeenCalledWith('/health', expect.objectContaining({ timeout: 5000 }))
    expect(requestMocks.connectionStore.markConnected).toHaveBeenCalledTimes(1)
    expect(requestMocks.connectionStore.markDisconnected).not.toHaveBeenCalled()
    expect(requestMocks.errorMessage).toHaveBeenCalledWith('messages.requestFailed')
    healthProbe.mockRestore()
    consoleError.mockRestore()
  })

  it('counts a shared failed health probe only once', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const healthProbe = vi.spyOn(axios, 'get').mockRejectedValue(new Error('health unavailable'))

    const results = await Promise.allSettled([
      rejectWith({ message: 'Network Error', request: {} }),
      rejectWith({ message: 'Network Error', request: {} }),
      rejectWith({ message: 'Network Error', request: {} }),
    ])

    expect(results).toHaveLength(3)
    expect(results.every((result) => result.status === 'rejected')).toBe(true)
    expect(healthProbe).toHaveBeenCalledTimes(1)
    expect(requestMocks.connectionStore.markDisconnected).toHaveBeenCalledTimes(1)
    healthProbe.mockRestore()
    consoleError.mockRestore()
  })

  it.each([
    ['ECONNABORTED', {}, 'messages.requestTimeout'],
    ['ETIMEDOUT', { timeoutErrorMessageKey: 'messages.pluginLifecycleTimeout' }, 'messages.pluginLifecycleTimeout'],
  ] as const)('reports %s as a timeout without probing health or marking a disconnect', async (code, config, messageKey) => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const healthProbe = vi.spyOn(axios, 'get')

    await expect(rejectWith({
      message: 'timeout exceeded',
      code,
      request: {},
    }, config as AxiosRequestConfig)).rejects.toMatchObject({ code })

    expect(healthProbe).not.toHaveBeenCalled()
    expect(requestMocks.connectionStore.markDisconnected).not.toHaveBeenCalled()
    expect(requestMocks.errorMessage).toHaveBeenCalledWith(messageKey)
    healthProbe.mockRestore()
    consoleError.mockRestore()
  })

  it('does not treat an intentionally canceled request as a disconnect', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)

    await expect(rejectWith({
      message: 'canceled',
      code: 'ERR_CANCELED',
      request: {},
    })).rejects.toMatchObject({ code: 'ERR_CANCELED' })

    expect(consoleError).not.toHaveBeenCalled()
    expect(requestMocks.connectionStore.markDisconnected).not.toHaveBeenCalled()
    expect(requestMocks.errorMessage).not.toHaveBeenCalled()
    consoleError.mockRestore()
  })
})

describe('mutation CSRF guard', () => {
  it('attaches the token to every mutation, not only lifecycle routes', async () => {
    // A fresh module keeps this token out of the shared instance's cache.
    vi.resetModules()
    const fresh = (await import('./request')).default
    const tokenBootstrap = vi.spyOn(axios, 'get').mockResolvedValue({ data: { csrf_token: 'tok' } } as any)
    const sentTokens: unknown[] = []
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      sentTokens.push(AxiosHeaders.from(config.headers).get('X-CSRF-Token'))
      return { data: { ok: true }, status: 200, statusText: 'OK', headers: {}, config, request: {} }
    })

    await expect(fresh.post('/api/model-config/slots', {}, { adapter })).resolves.toEqual({ ok: true })
    await expect(fresh.put('/plugin/demo/config', {}, { adapter })).resolves.toEqual({ ok: true })
    await expect(fresh.post('/runs', {}, { adapter })).resolves.toEqual({ ok: true })
    expect(adapter).toHaveBeenCalledTimes(3)
    expect(sentTokens).toEqual(['tok', 'tok', 'tok'])
    tokenBootstrap.mockRestore()
  })

  it.each([
    ['post', '/plugin/demo/reload'],
    ['post', '/plugins/reload'],
    ['put', '/plugin-permissions/plugins/demo/permissions/system.network:connect'],
    ['delete', '/plugin-permissions/plugins/demo/permissions/system.network:connect'],
    ['post', '/plugin-consent/plugins/demo'],
    ['delete', '/plugin-consent/plugins/demo'],
    ['post', '/plugin-projects/create'],
    ['post', '/plugin-projects/register'],
    ['put', '/plugin-projects/demo-project/in-development'],
    ['delete', '/plugin-projects/demo-project'],
    ['put', '/plugin-projects/demo-project/python-packages/requirements'],
    ['post', '/plugin-projects/demo-project/python-packages/tasks'],
    ['post', '/plugin-projects/demo-project/python-packages/tasks/t1/cancel'],
    ['post', '/plugin/runtime/pools'],
    ['put', '/plugin/runtime/pools/custom_pool'],
    ['delete', '/plugin/runtime/pools/custom_pool'],
    ['put', '/plugin/runtime/assignments/demo'],
    ['post', '/plugin/runtime/advisories/user:USER_CONSOLIDATE_TO_SHARED:demo/apply'],
    ['delete', '/plugin/runtime/advisories/user:USER_CONSOLIDATE_TO_SHARED:demo/dismiss'],
  ] as const)('sends the token with a token-only plugin server route (%s %s)', async (method, url) => {
    vi.resetModules()
    const fresh = (await import('./request')).default
    const tokenBootstrap = vi.spyOn(axios, 'get').mockResolvedValue({ data: { csrf_token: 'route-token' } } as any)
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => (
      { data: { ok: true }, status: 200, statusText: 'OK', headers: {}, config, request: {} }
    ))
    try {
      await (method === 'delete'
        ? fresh.delete(url, { adapter })
        : fresh[method](url, {}, { adapter }))
      expect(adapter).toHaveBeenCalledTimes(1)
      expect(AxiosHeaders.from(adapter.mock.calls[0]![0].headers).get('X-CSRF-Token')).toBe('route-token')
    } finally {
      tokenBootstrap.mockRestore()
    }
  })

  it('does not retry a bootstrap 403 as the lifecycle mutation', async () => {
    const retryAdapter = vi.fn(async (config: InternalAxiosRequestConfig) => ({
      data: { csrf_token: 'fresh-token' },
      status: 200,
      statusText: 'OK',
      headers: {},
      config,
      request: {},
    }))
    const bootstrapError = Object.assign(new Error('bootstrap rejected'), {
      config: {
        url: '/security/csrf-token',
        method: 'get',
        headers: {},
        adapter: retryAdapter,
      },
      response: {
        status: 403,
        data: { error_code: 'csrf_validation_failed' },
        headers: {},
      },
      isAxiosError: true,
      name: 'AxiosError',
    })
    const tokenBootstrap = vi.spyOn(axios, 'get').mockRejectedValue(bootstrapError)
    const mutationAdapter = vi.fn()

    await expect(request.post('/plugin/demo/stop', {}, { adapter: mutationAdapter }))
      .rejects.toMatchObject({ response: { status: 403 } })
    expect(tokenBootstrap).toHaveBeenCalledTimes(1)
    expect(retryAdapter).not.toHaveBeenCalled()
    expect(mutationAdapter).not.toHaveBeenCalled()
    tokenBootstrap.mockRestore()
  })

  it('bootstraps the token, attaches it, and retries one rejected mutation', async () => {
    const tokenBootstrap = vi.spyOn(axios, 'get').mockResolvedValue({
      data: { csrf_token: 'csrf-test-token' },
    } as any)
    const sentTokens: unknown[] = []
    let attempts = 0

    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      const headers = config.headers as any
      sentTokens.push(typeof headers?.get === 'function'
        ? headers.get('X-CSRF-Token')
        : headers?.['X-CSRF-Token'] ?? headers?.['x-csrf-token'])
      attempts += 1
      if (attempts === 1) {
        throw Object.assign(new Error('CSRF rejected'), {
          config,
          response: {
            status: 403,
            data: { detail: { csrf_failure: 'token' } },
            headers: { 'X-Error-Code': 'csrf_validation_failed' },
          },
          isAxiosError: true,
          name: 'AxiosError',
        })
      }
      return {
        data: { ok: true },
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        request: {},
      }
    })

    await expect(request.post('/plugin/demo/stop', {}, { adapter })).resolves.toEqual({ ok: true })
    expect(tokenBootstrap).toHaveBeenCalledTimes(2)
    expect(adapter).toHaveBeenCalledTimes(2)
    expect(sentTokens).toEqual(['csrf-test-token', 'csrf-test-token'])
    tokenBootstrap.mockRestore()
  })
})


describe('CSRF bootstrap error policy', () => {
  beforeEach(() => {
    vi.resetModules()
    requestMocks.errorMessage.mockClear()
  })

  it.each([
    ['put', '/plugin-permissions/plugins/demo/permissions/system.network:connect'],
    ['delete', '/plugin-permissions/plugins/demo/permissions/system.network:connect'],
    ['post', '/plugin-consent/plugins/demo'],
    ['delete', '/plugin-consent/plugins/demo'],
    ['post', '/plugin-projects/create'],
    ['post', '/plugin-projects/register'],
    ['put', '/plugin-projects/demo-project/in-development'],
    ['delete', '/plugin-projects/demo-project'],
    ['put', '/plugin-projects/demo-project/python-packages/requirements'],
    ['post', '/plugin-projects/demo-project/python-packages/tasks'],
    ['post', '/plugin-projects/demo-project/python-packages/tasks/t1/cancel'],
  ] as const)('never sends a token-only request (%s %s) when token bootstrap fails', async (method, url) => {
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockRejectedValue(new Error('bootstrap unavailable'))
    const adapter = vi.fn()
    try {
      const sent = method === 'put'
        ? fresh.put(url, { state: 'granted', condition: 'in_use' }, { adapter })
        : method === 'post'
          ? fresh.post(url, { approved: false }, { adapter })
          : fresh.delete(url, { adapter })
      await expect(sent).rejects.toMatchObject({ config: { csrfBootstrapFailed: true } })
      expect(adapter).not.toHaveBeenCalled()
    } finally {
      bootstrap.mockRestore()
    }
  })

  it('never sends auto-start preferences when token bootstrap fails', async () => {
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockRejectedValue(new Error('bootstrap unavailable'))
    const adapter = vi.fn()
    try {
      await expect(fresh.put('/plugin/demo/auto-start', { auto_start: true }, { adapter }))
        .rejects.toMatchObject({ config: { csrfBootstrapFailed: true } })
      expect(adapter).not.toHaveBeenCalled()
      expect(bootstrap).toHaveBeenCalledTimes(1)
    } finally {
      bootstrap.mockRestore()
    }
  })

  it('waits past the best-effort budget before sending auto-start with the token', async () => {
    vi.useFakeTimers()
    const fresh = (await import('./request')).default
    let finishBootstrap!: (value: any) => void
    const bootstrap = vi.spyOn(axios, 'get').mockImplementation(() => new Promise(resolve => {
      finishBootstrap = resolve
    }))
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => ({
      data: { success: true }, status: 200, statusText: 'OK', headers: {}, config,
    }))
    try {
      const pending = fresh.put('/plugin/demo/auto-start', { auto_start: false }, { adapter })
      await vi.advanceTimersByTimeAsync(2500)
      expect(adapter).not.toHaveBeenCalled()
      finishBootstrap({ data: { csrf_token: 'auto-start-token' } })
      await expect(pending).resolves.toEqual({ success: true })
      expect(adapter).toHaveBeenCalledTimes(1)
      expect(adapter.mock.calls[0]![0].headers.get('X-CSRF-Token')).toBe('auto-start-token')
    } finally {
      bootstrap.mockRestore()
      vi.useRealTimers()
    }
  })

  it('uses generic bootstrap timeout and preserves caller silence without sharing error config', async () => {
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockRejectedValue(Object.assign(new Error('timeout'), {
      isAxiosError: true, code: 'ECONNABORTED', request: {},
      config: { url: '/security/csrf-token', method: 'get' },
    }))
    const adapter = vi.fn()
    const results = await Promise.allSettled([
      fresh.post('/plugin/demo/start', {}, { adapter, timeoutErrorMessageKey: 'messages.pluginLifecycleTimeout' } as AxiosRequestConfig),
      fresh.post('/plugin/demo/stop', {}, { adapter, suppressErrorMessage: true } as AxiosRequestConfig),
    ])
    expect(bootstrap).toHaveBeenCalledTimes(1)
    expect(adapter).not.toHaveBeenCalled()
    expect(results.every(result => result.status === 'rejected')).toBe(true)
    expect(requestMocks.errorMessage).toHaveBeenCalledTimes(1)
    expect(requestMocks.errorMessage).toHaveBeenCalledWith('messages.requestTimeout')
    for (const result of results) {
      if (result.status === 'rejected') {
        expect(result.reason.config.csrfBootstrapFailed).toBe(true)
        expect(result.reason.config.timeoutErrorMessageKey).toBeUndefined()
      }
    }
    bootstrap.mockRestore()
  })

  it('explains an invalid bootstrap response instead of a generic failure', async () => {
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockResolvedValue({ data: {} } as any)
    const adapter = vi.fn()
    await expect(fresh.post('/plugin/demo/start', {}, { adapter })).rejects.toMatchObject({
      message: 'messages.requestFailed', config: { csrfBootstrapFailed: true },
    })
    expect(adapter).not.toHaveBeenCalled()
    expect(requestMocks.errorMessage).toHaveBeenCalledWith('messages.csrfBootstrapFailed')
    bootstrap.mockRestore()
  })

  it('explains a missing bootstrap route instead of failing silently', async () => {
    // A self-hosted proxy that does not forward /security/csrf-token answers 404.
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockRejectedValue(Object.assign(new Error('Not Found'), {
      isAxiosError: true, request: {},
      response: { status: 404, data: {}, headers: {} },
      config: { url: '/security/csrf-token', method: 'get' },
    }))
    const adapter = vi.fn()
    await expect(fresh.post('/plugin/demo/stop', {}, { adapter })).rejects.toMatchObject({
      config: { csrfBootstrapFailed: true },
    })
    expect(adapter).not.toHaveBeenCalled()
    expect(requestMocks.errorMessage).toHaveBeenCalledWith('messages.csrfBootstrapFailed')
    bootstrap.mockRestore()
  })

  it('still sends mutations that do not require the token when bootstrap fails', async () => {
    // Read-only POSTs and plugin-page routes are accepted without a token by
    // default; a failed bootstrap must not block them.
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockRejectedValue(new Error('bootstrap down'))
    const sentTokens: unknown[] = []
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      sentTokens.push(AxiosHeaders.from(config.headers).get('X-CSRF-Token') ?? null)
      return { data: { ok: true }, status: 200, statusText: 'OK', headers: {}, config, request: {} }
    })
    for (const url of ['/plugin/demo/config/parse_toml', '/api/model-config/slots', '/runs']) {
      await expect(fresh.post(url, {}, { adapter })).resolves.toEqual({ ok: true })
    }
    expect(sentTokens).toEqual([null, null, null])
    // After one failure these requests skip bootstrap instead of retrying it each time.
    expect(bootstrap).toHaveBeenCalledTimes(1)
    expect(requestMocks.errorMessage).not.toHaveBeenCalled()
    bootstrap.mockRestore()
  })

  it('does not hold optional-token mutations behind a hung bootstrap', async () => {
    vi.useFakeTimers()
    try {
      const fresh = (await import('./request')).default
      const bootstrap = vi.spyOn(axios, 'get').mockReturnValue(new Promise(() => {}) as never)
      const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => (
        { data: { ok: true }, status: 200, statusText: 'OK', headers: {}, config, request: {} }
      ))
      const pending = fresh.post('/plugin-cli/analyze', {}, { adapter })
      await vi.advanceTimersByTimeAsync(1999)
      expect(adapter).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(1)
      await expect(pending).resolves.toEqual({ ok: true })
      expect(AxiosHeaders.from(adapter.mock.calls[0]![0].headers).get('X-CSRF-Token')).toBeFalsy()
      bootstrap.mockRestore()
    } finally {
      vi.useRealTimers()
    }
  })

  it('waits for a slow bootstrap when a strict deployment rejects the tokenless request', async () => {
    // NEKO_PLUGIN_PAGE_MUTATION_REQUIRE_TOKEN: the first attempt goes out
    // without a token after the short wait; the retry must wait for the token.
    vi.useFakeTimers()
    try {
      const fresh = (await import('./request')).default
      const bootstrap = vi.spyOn(axios, 'get').mockImplementation(() => new Promise((resolve) => {
        setTimeout(() => resolve({ data: { csrf_token: 'slow-token' } }), 5000)
      }) as never)
      const sentTokens: unknown[] = []
      const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
        const token = AxiosHeaders.from(config.headers).get('X-CSRF-Token') ?? null
        sentTokens.push(token)
        if (!token) {
          throw Object.assign(new Error('CSRF rejected'), {
            config, isAxiosError: true,
            response: { status: 403, data: { detail: { error_code: 'csrf_validation_failed', csrf_failure: 'token' } },
              headers: { 'X-Error-Code': 'csrf_validation_failed', 'X-CSRF-Failure': 'token' } },
          })
        }
        return { data: { ok: true }, status: 200, statusText: 'OK', headers: {}, config, request: {} }
      })
      const pending = fresh.post('/runs', {}, { adapter })
      await vi.advanceTimersByTimeAsync(5000)
      await expect(pending).resolves.toEqual({ ok: true })
      expect(sentTokens).toEqual([null, 'slow-token'])
      expect(bootstrap).toHaveBeenCalledTimes(1)
      bootstrap.mockRestore()
    } finally {
      vi.useRealTimers()
    }
  })

  it.each([
    ['token-required route', '/plugin/demo/stop'],
    ['optional-token route', '/runs'],
  ])('stops waiting for the token when the caller cancels (%s)', async (_label, url) => {
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockReturnValue(new Promise(() => {}) as never)
    const adapter = vi.fn()
    const controller = new AbortController()
    const pending = fresh.post(url, {}, { adapter, signal: controller.signal })
    await Promise.resolve()
    const abortedAt = Date.now()
    controller.abort()
    const error = await pending.catch((reason: unknown) => reason)
    expect(axios.isCancel(error)).toBe(true)
    // Settle right away, not after the 2s best-effort cap or bootstrap timeout.
    expect(Date.now() - abortedAt).toBeLessThan(500)
    expect(adapter).not.toHaveBeenCalled()
    expect(requestMocks.errorMessage).not.toHaveBeenCalled()
    bootstrap.mockRestore()
  })

  it('does not blame the bootstrap for an Origin rejection', async () => {
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockRejectedValue(new Error('bootstrap down'))
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw Object.assign(new Error('Origin rejected'), {
        config, isAxiosError: true,
        response: { status: 403, data: { detail: { error_code: 'csrf_validation_failed', csrf_failure: 'origin' } },
          headers: { 'X-Error-Code': 'csrf_validation_failed', 'X-CSRF-Failure': 'origin' } },
      })
    })
    await expect(fresh.post('/runs', {}, { adapter })).rejects.toMatchObject({ response: { status: 403 } })
    expect(adapter).toHaveBeenCalledTimes(1)
    expect(requestMocks.errorMessage).not.toHaveBeenCalledWith('messages.csrfBootstrapFailed')
    bootstrap.mockRestore()
  })

  it('explains a token rejection of a tokenless request after bootstrap failed', async () => {
    // Strict deployments (NEKO_PLUGIN_PAGE_MUTATION_REQUIRE_TOKEN) reject the
    // tokenless request; the user should learn why.
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockRejectedValue(new Error('bootstrap down'))
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw Object.assign(new Error('CSRF rejected'), {
        config, isAxiosError: true,
        response: { status: 403, data: { detail: { error_code: 'csrf_validation_failed', csrf_failure: 'token' } },
          headers: { 'X-Error-Code': 'csrf_validation_failed', 'X-CSRF-Failure': 'token' } },
      })
    })
    await expect(fresh.post('/runs', {}, { adapter })).rejects.toMatchObject({ response: { status: 403 } })
    expect(adapter).toHaveBeenCalledTimes(2)
    expect(requestMocks.errorMessage).toHaveBeenCalledWith('messages.csrfBootstrapFailed')
    bootstrap.mockRestore()
  })

  it('does not refresh or retry a rejected Origin', async () => {
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockResolvedValue({ data: { csrf_token: 'token' } } as any)
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw Object.assign(new Error('Origin rejected'), {
        config, isAxiosError: true,
        response: { status: 403, data: {}, headers: {
          'X-Error-Code': 'csrf_validation_failed', 'X-CSRF-Failure': 'origin',
        } },
      })
    })
    await expect(fresh.post('/plugin/demo/stop', {}, { adapter })).rejects.toThrow('Origin rejected')
    expect(adapter).toHaveBeenCalledTimes(1)
    expect(bootstrap).toHaveBeenCalledTimes(1)
    bootstrap.mockRestore()
  })
})

describe('package import CSRF contract', () => {
  beforeEach(() => {
    vi.resetModules()
    requestMocks.errorMessage.mockClear()
  })

  function readSent(config: InternalAxiosRequestConfig) {
    // dispatchRequest normalizes headers to AxiosHeaders before the adapter.
    const headers = AxiosHeaders.from(config.headers)
    return {
      url: config.url,
      method: config.method,
      token: headers.get('X-CSRF-Token') ?? null,
      contentType: headers.get('Content-Type'),
      timeout: config.timeout,
      form: config.data instanceof FormData ? config.data : null,
    }
  }

  function packageForm(): FormData {
    const form = new FormData()
    form.append('file', new File(['pkg'], 'demo.neko-plugin'))
    return form
  }

  const tokenFailure = (config: InternalAxiosRequestConfig) => Object.assign(new Error('CSRF rejected'), {
    config,
    isAxiosError: true,
    name: 'AxiosError',
    response: {
      status: 403,
      data: { detail: { error_code: 'csrf_validation_failed', csrf_failure: 'token' } },
      headers: { 'X-Error-Code': 'csrf_validation_failed', 'X-CSRF-Failure': 'token' },
    },
  })

  const ok = (config: InternalAxiosRequestConfig) => ({
    data: { ok: true }, status: 200, statusText: 'OK', headers: {}, config, request: {},
  })

  it('attaches the token to the multipart upload used by the import dialog', async () => {
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockResolvedValue({ data: { csrf_token: 'tok-1' } } as never)
    const sent: ReturnType<typeof readSent>[] = []
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      sent.push(readSent(config))
      return ok(config)
    })
    const form = packageForm()

    await expect(fresh.post('/plugin-cli/upload', form, {
      adapter, timeout: 300_000, suppressErrorMessage: true,
    } as AxiosRequestConfig)).resolves.toEqual({ ok: true })

    expect(bootstrap).toHaveBeenCalledWith('/security/csrf-token', expect.anything())
    expect(sent).toHaveLength(1)
    expect(sent[0]).toMatchObject({ token: 'tok-1', form, timeout: 300_000 })
    expect(String(sent[0]!.contentType ?? '')).not.toContain('application/json')
    bootstrap.mockRestore()
  })

  it('retries a multipart token failure once with a fresh token and the same FormData', async () => {
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get')
      .mockResolvedValueOnce({ data: { csrf_token: 'stale' } } as never)
      .mockResolvedValueOnce({ data: { csrf_token: 'rotated' } } as never)
    const sent: ReturnType<typeof readSent>[] = []
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      sent.push(readSent(config))
      if (sent.length === 1) throw tokenFailure(config)
      return ok(config)
    })
    const form = packageForm()

    await expect(fresh.post('/plugin-cli/upload-and-install?on_conflict=fail', form, {
      adapter, timeout: 300_000, suppressErrorMessage: true,
    } as AxiosRequestConfig)).resolves.toEqual({ ok: true })

    expect(bootstrap).toHaveBeenCalledTimes(2)
    expect(sent.map((item) => item.token)).toEqual(['stale', 'rotated'])
    expect(sent.every((item) => item.form === form && item.timeout === 300_000)).toBe(true)
    expect(sent.every((item) => !String(item.contentType ?? '').includes('application/json'))).toBe(true)
    bootstrap.mockRestore()
  })

  it('stops after the single retry without a toast for silenced callers', async () => {
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockResolvedValue({ data: { csrf_token: 'tok' } } as never)
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => { throw tokenFailure(config) })

    await expect(fresh.post('/plugin-cli/install', { package: 'demo.neko-plugin' }, {
      adapter, suppressErrorMessage: true,
    } as AxiosRequestConfig)).rejects.toMatchObject({ response: { status: 403 } })
    expect(adapter).toHaveBeenCalledTimes(2)
    expect(requestMocks.errorMessage).not.toHaveBeenCalled()
    bootstrap.mockRestore()
  })

  it('never sends the package when token bootstrap fails', async () => {
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockRejectedValue(Object.assign(new Error('bootstrap 403'), {
      isAxiosError: true,
      response: { status: 403, data: { detail: { error_code: 'csrf_validation_failed', csrf_failure: 'origin' } }, headers: {} },
      config: { url: '/security/csrf-token', method: 'get' },
    }))
    const adapter = vi.fn()

    await expect(fresh.post('/plugin-cli/upload', packageForm(), {
      adapter, suppressErrorMessage: true,
    } as AxiosRequestConfig)).rejects.toMatchObject({ config: { csrfBootstrapFailed: true } })
    expect(adapter).not.toHaveBeenCalled()
    bootstrap.mockRestore()
  })

  it('attaches the token to every package route, read-only ones included', async () => {
    const fresh = (await import('./request')).default
    const bootstrap = vi.spyOn(axios, 'get').mockResolvedValue({ data: { csrf_token: 'tok' } } as never)
    const sent: ReturnType<typeof readSent>[] = []
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      sent.push(readSent(config))
      return ok(config)
    })

    for (const url of [
      '/plugin-cli/upload',
      '/plugin-cli/upload-and-install',
      '/plugin-cli/upload-and-unpack',
      '/plugin-cli/install',
      '/plugin-cli/unpack',
      '/plugin-cli/install-plan',
      '/plugin-cli/build',
    ]) {
      await fresh.post(url, {}, { adapter })
    }
    await fresh.delete('/plugin-cli/upload?package=demo.neko-plugin', { adapter })

    expect(sent.map((item) => [item.method, item.url, item.token])).toEqual([
      ['post', '/plugin-cli/upload', 'tok'],
      ['post', '/plugin-cli/upload-and-install', 'tok'],
      ['post', '/plugin-cli/upload-and-unpack', 'tok'],
      ['post', '/plugin-cli/install', 'tok'],
      ['post', '/plugin-cli/unpack', 'tok'],
      ['post', '/plugin-cli/install-plan', 'tok'],
      ['post', '/plugin-cli/build', 'tok'],
      ['delete', '/plugin-cli/upload?package=demo.neko-plugin', 'tok'],
    ])
    bootstrap.mockRestore()
  })
})
