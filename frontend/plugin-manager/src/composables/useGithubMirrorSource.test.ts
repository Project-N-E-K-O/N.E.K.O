// @vitest-environment happy-dom
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { fetchBridge } from '@/api/marketBridge'

vi.mock('@/api/marketBridge', () => ({ fetchBridge: vi.fn() }))

const STORAGE_KEY = 'neko.market.github-mirror-source.v2'
const preferences = { mode: 'auto', specified_source_id: 'gh-proxy-com', configured: true }

function reply(value: unknown): Response {
  return { ok: true, json: async () => value } as Response
}

/** A PUT answered like the server: a PyPI mirror not sent keeps ``stored``. */
function savedKeeping(stored: string) {
  return async (_path: unknown, init?: RequestInit) => reply({
    specified_pypi_source_id: stored, ...JSON.parse(String(init?.body)), configured: true,
  })
}

function putBodies() {
  return vi.mocked(fetchBridge).mock.calls
    .filter(([, init]) => init?.method === 'PUT')
    .map(([, init]) => JSON.parse(String(init?.body)))
}

async function loadComposable() {
  const { useGithubMirrorSource } = await import('./useGithubMirrorSource')
  return useGithubMirrorSource()
}

beforeEach(() => {
  vi.resetModules()
  vi.resetAllMocks()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
  localStorage.clear()
  vi.mocked(fetchBridge).mockResolvedValue(reply(preferences))
})

describe('server download preferences', () => {
  it('uses existing server settings instead of stale browser settings', async () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ mode: 'direct' }))
    const mirror = await loadComposable()

    await mirror.ensureDownloadPreferences()

    expect(mirror.mode.value).toBe('auto')
    expect(fetchBridge).toHaveBeenCalledTimes(1)
  })

  it('seeds an unconfigured server once from the browser setting', async () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      mode: 'specified',
      specifiedSourceId: 'cdn-gh-proxy-org',
    }))
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(reply({ ...preferences, configured: false }))
      .mockResolvedValueOnce(reply({
        mode: 'specified',
        specified_source_id: 'cdn-gh-proxy-org',
        configured: true,
      }))
    const mirror = await loadComposable()

    await Promise.all([mirror.ensureDownloadPreferences(), mirror.ensureDownloadPreferences()])

    expect(putBodies()).toEqual([
      {
        mode: 'specified',
        specified_source_id: 'cdn-gh-proxy-org',
        specified_pypi_source_id: 'pypi-auto',
        initialize_only: true,
      },
    ])
    expect(mirror.specifiedSourceId.value).toBe('cdn-gh-proxy-org')
    expect(fetchBridge).toHaveBeenCalledTimes(2)
  })

  it('serializes edits and does not overwrite a user edit during initialization', async () => {
    const mirror = await loadComposable()

    mirror.setMode('specified')
    mirror.setSpecifiedSourceId('cdn-gh-proxy-org')
    await mirror.ensureDownloadPreferences()

    expect(putBodies()).toEqual([
      { mode: 'specified', specified_source_id: 'gh-proxy-com' },
      { mode: 'specified', specified_source_id: 'cdn-gh-proxy-org' },
    ])
    expect(mirror.mode.value).toBe('specified')
    expect(mirror.specifiedSourceId.value).toBe('cdn-gh-proxy-org')
  })

  it('seeds an unconfigured server with the PyPI choice the browser remembers', async () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      mode: 'specified',
      specifiedSourceId: 'gh-proxy-org',
      specifiedPypiSourceId: 'pypi-tencent',
    }))
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(reply({ ...preferences, configured: false }))
      .mockResolvedValueOnce(reply({
        mode: 'specified',
        specified_source_id: 'gh-proxy-org',
        specified_pypi_source_id: 'pypi-tencent',
        configured: true,
      }))
    const mirror = await loadComposable()

    await mirror.ensureDownloadPreferences()

    expect(putBodies()).toEqual([{
      mode: 'specified',
      specified_source_id: 'gh-proxy-org',
      specified_pypi_source_id: 'pypi-tencent',
      initialize_only: true,
    }])
    expect(mirror.specifiedPypiSourceId.value).toBe('pypi-tencent')
  })

  it('does not seed the old Tsinghua default from the browser cache', async () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      mode: 'specified',
      specifiedSourceId: 'gh-proxy-org',
      specifiedPypiSourceId: 'pypi-tuna',
    }))
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(reply({ ...preferences, configured: false }))
      .mockResolvedValueOnce(reply({ ...preferences, mode: 'specified', specified_pypi_source_id: 'pypi-auto' }))
    const mirror = await loadComposable()

    await mirror.ensureDownloadPreferences()

    expect(putBodies()).toEqual([
      { mode: 'specified', specified_source_id: 'gh-proxy-org', initialize_only: true },
    ])
  })

  it('offers measuring the PyPI routes as a choice of its own', async () => {
    const mirror = await loadComposable()

    expect(mirror.specifiedPypiSourceId.value).toBe('pypi-auto')
    mirror.setSpecifiedPypiSourceId('pypi-aliyun')
    mirror.setSpecifiedPypiSourceId(mirror.pypiAutoSourceId)
    await mirror.ensureDownloadPreferences()

    expect(putBodies().at(-1)).toEqual({
      mode: 'auto', specified_source_id: 'gh-proxy-com', specified_pypi_source_id: 'pypi-auto',
    })
    expect(JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}').specifiedPypiSourceId).toBe('pypi-auto')
  })

  it('seeds an unconfigured server from the legacy single-proxy setting', async () => {
    localStorage.setItem('neko.market.github-mirror-source', 'github-proxy')
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(reply({ ...preferences, configured: false }))
      .mockResolvedValueOnce(reply({ ...preferences, mode: 'specified' }))
    const mirror = await loadComposable()

    await mirror.ensureDownloadPreferences()

    expect(putBodies()).toEqual([
      {
        mode: 'specified',
        specified_source_id: 'gh-proxy-com',
        specified_pypi_source_id: 'pypi-auto',
        initialize_only: true,
      },
    ])
  })

  it('replaces a retired mirror in the browser setting with the default one', async () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      mode: 'specified',
      specifiedSourceId: 'hk-gh-proxy-org',
    }))
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(reply({ ...preferences, configured: false }))
      .mockResolvedValueOnce(reply({ ...preferences, mode: 'specified' }))
    const mirror = await loadComposable()

    expect(mirror.specifiedSourceId.value).toBe('gh-proxy-com')
    expect(mirror.sources.some((source) => source.id === ('hk-gh-proxy-org' as string))).toBe(false)
    await mirror.ensureDownloadPreferences()

    expect(putBodies()).toEqual([
      {
        mode: 'specified',
        specified_source_id: 'gh-proxy-com',
        specified_pypi_source_id: 'pypi-auto',
        initialize_only: true,
      },
    ])
  })

  it('waits for a save made while an earlier one was pending', async () => {
    let releaseFirst!: () => void
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(reply(preferences))
      .mockImplementationOnce(() => new Promise((resolve) => {
        releaseFirst = () => resolve(reply(preferences))
      }))
    const mirror = await loadComposable()
    let installed = false

    mirror.setMode('direct')
    const ready = mirror.ensureDownloadPreferences().then(() => { installed = true })
    await vi.waitFor(() => expect(putBodies()).toHaveLength(1))
    mirror.setMode('specified')
    releaseFirst()
    await ready

    expect(installed).toBe(true)
    for (const [, init] of vi.mocked(fetchBridge).mock.calls) {
      expect(init?.signal).toBeInstanceOf(AbortSignal)
    }
    expect(putBodies()).toEqual([
      { mode: 'direct', specified_source_id: 'gh-proxy-com' },
      { mode: 'specified', specified_source_id: 'gh-proxy-com' },
    ])
  })

  it('blocks installation while the chosen setting cannot be saved', async () => {
    vi.mocked(fetchBridge).mockResolvedValueOnce(reply(preferences)).mockResolvedValue(null)
    const mirror = await loadComposable()

    mirror.setMode('specified')

    await expect(mirror.ensureDownloadPreferences()).rejects.toThrow(
      'download_preferences_save_failed'
    )
    expect(mirror.saveFailed.value).toBe(true)
  })

  it('states the shown PyPI mirror when the server cannot read the one it would keep', async () => {
    const unreadable = {
      ok: false,
      status: 503,
      json: async () => ({ detail: { code: 'download_preferences_unreadable' } }),
    } as Response
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(reply({ ...preferences, specified_pypi_source_id: 'pypi-ustc' }))
      .mockResolvedValueOnce(unreadable)
      .mockImplementation(savedKeeping('pypi-tuna'))
    const mirror = await loadComposable()
    await mirror.ensureDownloadPreferences()

    mirror.setMode('direct')

    await expect(mirror.ensureDownloadPreferences()).resolves.toBeUndefined()
    expect(putBodies()).toEqual([
      { mode: 'direct', specified_source_id: 'gh-proxy-com' },
      { mode: 'direct', specified_source_id: 'gh-proxy-com', specified_pypi_source_id: 'pypi-ustc' },
    ])
    expect(mirror.saveFailed.value).toBe(false)
    expect(mirror.specifiedPypiSourceId.value).toBe('pypi-ustc')
  })

  it('blocks installation when the resend after an unreadable setting fails too', async () => {
    const unreadable = {
      ok: false,
      status: 503,
      json: async () => ({ detail: { code: 'download_preferences_unreadable' } }),
    } as Response
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(reply(preferences))
      .mockResolvedValueOnce(unreadable)
      .mockResolvedValue(null)
    const mirror = await loadComposable()

    mirror.setMode('direct')

    // Neither readable nor writable: as on main, a setting that cannot be
    // saved stops the install.
    await expect(mirror.ensureDownloadPreferences()).rejects.toThrow('download_preferences_save_failed')
    expect(mirror.saveFailed.value).toBe(true)
    expect(putBodies()[1]).toEqual({ mode: 'direct', specified_source_id: 'gh-proxy-com', specified_pypi_source_id: 'pypi-auto' })
  })

  it('still blocks installation on any other 503', async () => {
    const unavailable = { ok: false, status: 503, json: async () => ({ detail: 'busy' }) } as Response
    vi.mocked(fetchBridge).mockResolvedValueOnce(reply(preferences)).mockResolvedValue(unavailable)
    const mirror = await loadComposable()

    mirror.setMode('specified')

    await expect(mirror.ensureDownloadPreferences()).rejects.toThrow('download_preferences_save_failed')
  })

  it('retries a failed save before an install proceeds', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(reply(preferences))
      .mockResolvedValueOnce(null)
      .mockResolvedValue(reply({ ...preferences, mode: 'direct' }))
    const mirror = await loadComposable()

    mirror.setMode('direct')
    await expect(mirror.ensureDownloadPreferences()).resolves.toBeUndefined()

    expect(putBodies()).toEqual([
      { mode: 'direct', specified_source_id: 'gh-proxy-com' },
      { mode: 'direct', specified_source_id: 'gh-proxy-com' },
    ])
    expect(mirror.saveFailed.value).toBe(false)
  })

  it('saves the PyPI mirror next to the GitHub one and keeps it across mode changes', async () => {
    const mirror = await loadComposable()

    mirror.setSpecifiedPypiSourceId('pypi-aliyun')
    mirror.setMode('specified')
    await mirror.ensureDownloadPreferences()

    expect(putBodies()).toEqual([
      { mode: 'auto', specified_source_id: 'gh-proxy-com', specified_pypi_source_id: 'pypi-aliyun' },
      { mode: 'specified', specified_source_id: 'gh-proxy-com', specified_pypi_source_id: 'pypi-aliyun' },
    ])
    expect(JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}').specifiedPypiSourceId).toBe('pypi-aliyun')
  })

  it('shows the server PyPI mirror and defaults one the server or cache does not name', async () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      mode: 'specified',
      specifiedSourceId: 'cdn-gh-proxy-org',
      specifiedPypiSourceId: 'pypi-retired',
    }))
    vi.mocked(fetchBridge).mockResolvedValueOnce(reply({ ...preferences, specified_pypi_source_id: 'pypi-ustc' }))
    const mirror = await loadComposable()

    expect(mirror.specifiedPypiSourceId.value).toBe('pypi-auto')
    await mirror.ensureDownloadPreferences()
    expect(mirror.specifiedPypiSourceId.value).toBe('pypi-ustc')
    expect(mirror.pypiSources.map((source) => source.id)).not.toContain('pypi-direct')
  })

  it('keeps a server PyPI mirror the browser cache did not know when edited before loading', async () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ mode: 'auto', specifiedSourceId: 'gh-proxy-com' }))
    let answer!: () => void
    vi.mocked(fetchBridge)
      .mockImplementationOnce(() => new Promise((resolve) => {
        answer = () => resolve(reply({ ...preferences, specified_pypi_source_id: 'pypi-ustc' }))
      }))
      .mockImplementation(savedKeeping('pypi-ustc'))
    const mirror = await loadComposable()

    mirror.setMode('direct')
    const ready = mirror.ensureDownloadPreferences()
    await vi.waitFor(() => expect(answer).toBeTypeOf('function'))
    answer()
    await ready

    expect(putBodies()).toEqual([
      { mode: 'direct', specified_source_id: 'gh-proxy-com' },
    ])
    expect(mirror.mode.value).toBe('direct')
    expect(mirror.specifiedPypiSourceId.value).toBe('pypi-ustc')
  })

  it('retries a save made while the server was unreachable without resetting unedited fields', async () => {
    vi.mocked(fetchBridge)
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(reply({ ...preferences, specified_pypi_source_id: 'pypi-ustc' }))
      .mockImplementation(savedKeeping('pypi-ustc'))
    const mirror = await loadComposable()

    mirror.setMode('direct')
    await expect(mirror.ensureDownloadPreferences()).resolves.toBeUndefined()

    expect(putBodies()).toEqual([
      { mode: 'direct', specified_source_id: 'gh-proxy-com' },
    ])
    expect(mirror.specifiedPypiSourceId.value).toBe('pypi-ustc')
  })

  it('shows the PyPI mirror the server kept when another window changed it', async () => {
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(reply({ ...preferences, specified_pypi_source_id: 'pypi-ustc' }))
      .mockImplementation(savedKeeping('pypi-aliyun'))
    const mirror = await loadComposable()
    await mirror.ensureDownloadPreferences()
    expect(mirror.specifiedPypiSourceId.value).toBe('pypi-ustc')

    mirror.setMode('direct')
    await mirror.ensureDownloadPreferences()

    expect(putBodies()).toEqual([{ mode: 'direct', specified_source_id: 'gh-proxy-com' }])
    expect(mirror.specifiedPypiSourceId.value).toBe('pypi-aliyun')
    expect(JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}').specifiedPypiSourceId).toBe('pypi-aliyun')
  })

  it('keeps a PyPI mirror picked while a save of another field is in flight', async () => {
    let answer!: () => void
    vi.mocked(fetchBridge)
      .mockResolvedValueOnce(reply({ ...preferences, specified_pypi_source_id: 'pypi-ustc' }))
      .mockImplementationOnce((path, init) => new Promise((resolve) => {
        answer = () => resolve(savedKeeping('pypi-ustc')(path, init))
      }))
      .mockImplementation(savedKeeping('pypi-ustc'))
    const mirror = await loadComposable()
    await mirror.ensureDownloadPreferences()

    mirror.setMode('direct')
    await vi.waitFor(() => expect(answer).toBeTypeOf('function'))
    mirror.setSpecifiedPypiSourceId('pypi-tencent')
    answer()
    await mirror.ensureDownloadPreferences()

    expect(mirror.specifiedPypiSourceId.value).toBe('pypi-tencent')
  })

  it('retries initialization after the server was unreachable', async () => {
    vi.mocked(fetchBridge).mockRejectedValueOnce(new Error('offline'))
    const mirror = await loadComposable()

    await expect(mirror.ensureDownloadPreferences()).rejects.toThrow('offline')
    await expect(mirror.ensureDownloadPreferences()).resolves.toBeUndefined()

    expect(fetchBridge).toHaveBeenCalledTimes(2)
  })

  it('clears learned route timings on the backend', async () => {
    const mirror = await loadComposable()

    await mirror.resetDownloadHistory()

    expect(vi.mocked(fetchBridge).mock.calls.map(([path, init]) => [path, init?.method])).toEqual([
      ['/market/download-history/reset', 'POST'],
    ])
  })

  it('reports a failed reset', async () => {
    vi.mocked(fetchBridge).mockResolvedValueOnce({ ok: false } as Response)
    const mirror = await loadComposable()

    await expect(mirror.resetDownloadHistory()).rejects.toThrow('download_history_reset_failed')
  })
})
