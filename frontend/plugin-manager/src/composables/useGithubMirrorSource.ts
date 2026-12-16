import { ref } from 'vue'

import { fetchBridge } from '@/api/marketBridge'

const LOG_PREFIX = '[github-mirror]'
const STORAGE_KEY = 'neko.market.github-mirror-source.v2'
/** The single-proxy switch that preceded per-source settings. */
const LEGACY_STORAGE_KEY = 'neko.market.github-mirror-source'

const log = {
  warn: (...args: unknown[]) => console.warn(LOG_PREFIX, ...args),
}

export type GithubMirrorMode = 'direct' | 'auto' | 'specified'

/** Proxies the backend can route GitHub Release downloads through; same ids
 *  as ``GITHUB_DOWNLOAD_SOURCES`` in ``plugin/server/infrastructure/package_sources.py``. */
export const GITHUB_PROXY_SOURCES = [
  { id: 'gh-proxy-com', label: 'https://gh-proxy.com/' },
  { id: 'gh-proxy-org', label: 'https://gh-proxy.org/' },
  { id: 'cdn-gh-proxy-org', label: 'https://cdn.gh-proxy.org/' },
  { id: 'edgeone-gh-proxy-org', label: 'https://edgeone.gh-proxy.org/' },
] as const

export type GithubProxySourceId = (typeof GITHUB_PROXY_SOURCES)[number]['id']

/** PyPI index mirrors the backend can hand to uv; same ids as the mirrors in
 *  ``PYPI_INDEX_SOURCES`` in ``plugin/server/infrastructure/package_sources.py``. */
export const PYPI_INDEX_SOURCES = [
  { id: 'pypi-tuna', label: 'https://pypi.tuna.tsinghua.edu.cn/simple' },
  { id: 'pypi-aliyun', label: 'https://mirrors.aliyun.com/pypi/simple' },
  { id: 'pypi-ustc', label: 'https://mirrors.ustc.edu.cn/pypi/simple' },
  { id: 'pypi-tencent', label: 'https://mirrors.cloud.tencent.com/pypi/simple' },
] as const

export type PypiIndexSourceId = (typeof PYPI_INDEX_SOURCES)[number]['id']

/** Not a mirror: measure the PyPI routes and take the fastest, as auto mode
 *  does. The default; ``PYPI_AUTO_SOURCE_ID`` in ``package_sources.py``. */
export const PYPI_AUTO_SOURCE_ID = 'pypi-auto'

/** The PyPI default before measuring became it. */
const LEGACY_DEFAULT_PYPI_SOURCE_ID = 'pypi-tuna'

export type PypiChoice = PypiIndexSourceId | typeof PYPI_AUTO_SOURCE_ID

/** One mode for every source family, one specified mirror per family. */
interface DownloadPreferences {
  mode: GithubMirrorMode
  specified_source_id: GithubProxySourceId
  specified_pypi_source_id: PypiChoice
}

interface ServerDownloadPreferences extends DownloadPreferences {
  /** False until the server has stored a choice of its own. */
  configured: boolean
}

const DEFAULT_PREFERENCES: DownloadPreferences = {
  mode: 'auto',
  specified_source_id: 'gh-proxy-com',
  specified_pypi_source_id: PYPI_AUTO_SOURCE_ID,
}

function isMode(value: unknown): value is GithubMirrorMode {
  return value === 'direct' || value === 'auto' || value === 'specified'
}

function isProxySourceId(value: unknown): value is GithubProxySourceId {
  return GITHUB_PROXY_SOURCES.some((source) => source.id === value)
}

function isPypiSourceId(value: unknown): value is PypiChoice {
  return value === PYPI_AUTO_SOURCE_ID || PYPI_INDEX_SOURCES.some((source) => source.id === value)
}

/** A missing or unknown PyPI choice (a setting from before it existed) is the default. */
function pypiSourceIdOr(value: unknown): PypiChoice {
  return isPypiSourceId(value) ? value : DEFAULT_PREFERENCES.specified_pypi_source_id
}

/**
 * Browser copy of the last known setting. It only fills the form before the
 * server answers, and seeds a server that was never configured so the choice
 * made while this setting lived in the browser carries over.
 */
function loadCachedPreferences(): DownloadPreferences {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) {
      return localStorage.getItem(LEGACY_STORAGE_KEY) === 'github-proxy'
        ? { ...DEFAULT_PREFERENCES, mode: 'specified' }
        : DEFAULT_PREFERENCES
    }
    const parsed = JSON.parse(raw) as {
      mode?: unknown
      specifiedSourceId?: unknown
      specifiedPypiSourceId?: unknown
    }
    return {
      mode: isMode(parsed.mode) ? parsed.mode : DEFAULT_PREFERENCES.mode,
      specified_source_id: isProxySourceId(parsed.specifiedSourceId)
        ? parsed.specifiedSourceId
        : DEFAULT_PREFERENCES.specified_source_id,
      specified_pypi_source_id: pypiSourceIdOr(parsed.specifiedPypiSourceId),
    }
  } catch {
    // Unavailable or malformed storage: the server setting still applies.
    return DEFAULT_PREFERENCES
  }
}

function cachePreferences(preferences: DownloadPreferences) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      mode: preferences.mode,
      specifiedSourceId: preferences.specified_source_id,
      specifiedPypiSourceId: preferences.specified_pypi_source_id,
    }))
  } catch {
    // Storage is optional; the server keeps the setting.
  }
}

const cached = loadCachedPreferences()
const mode = ref<GithubMirrorMode>(cached.mode)
const specifiedSourceId = ref<GithubProxySourceId>(cached.specified_source_id)
const specifiedPypiSourceId = ref<PypiChoice>(cached.specified_pypi_source_id)
const saveFailed = ref(false)
/** Set on the first edit, so a late server answer cannot revert the form. */
let edited = false
let initialization: Promise<void> | null = null
/** Saves run one at a time, in the order they were made. */
let writes: Promise<void> = Promise.resolve()
/** Fields the user has changed in this page; the others follow the server. */
const editedFields = new Set<keyof DownloadPreferences>()
/** The server setting as first loaded, once it has been. */
let loaded: DownloadPreferences | null = null

/** ``next`` for the edited ``fields``, the loaded server value for the rest,
 *  so an edit made before the first load cannot reset a field the browser
 *  cache did not know (such as a PyPI mirror chosen in another window). */
function overServer(next: DownloadPreferences, fields: ReadonlySet<keyof DownloadPreferences>): DownloadPreferences {
  const base = loaded ?? next
  return {
    mode: fields.has('mode') ? next.mode : base.mode,
    specified_source_id: fields.has('specified_source_id') ? next.specified_source_id : base.specified_source_id,
    specified_pypi_source_id: fields.has('specified_pypi_source_id')
      ? next.specified_pypi_source_id
      : base.specified_pypi_source_id,
  }
}

function apply(preferences: DownloadPreferences) {
  mode.value = preferences.mode
  specifiedSourceId.value = preferences.specified_source_id
  specifiedPypiSourceId.value = preferences.specified_pypi_source_id
  cachePreferences(preferences)
}

async function requestPreferences(init?: RequestInit): Promise<ServerDownloadPreferences> {
  const response = await fetchBridge('/market/download-preferences', {
    ...init,
    signal: init?.signal ?? AbortSignal.timeout(8000),
  }, {
    throwOnTransportError: true,
  })
  if (!response?.ok) {
    if (response?.status === 503 && (await unreadableDetail(response))) {
      throw new Error('download_preferences_unreadable')
    }
    throw new Error('download_preferences_unavailable')
  }
  const value = (await response.json()) as Partial<ServerDownloadPreferences>
  if (!isMode(value.mode) || !isProxySourceId(value.specified_source_id)) {
    throw new Error('invalid_download_preferences')
  }
  return {
    mode: value.mode,
    specified_source_id: value.specified_source_id,
    specified_pypi_source_id: pypiSourceIdOr(value.specified_pypi_source_id),
    configured: value.configured === true,
  }
}

async function unreadableDetail(response: Response): Promise<boolean> {
  try {
    const body = (await response.json()) as { detail?: { code?: unknown } }
    return body?.detail?.code === 'download_preferences_unreadable'
  } catch {
    return false
  }
}

function putPreferences(body: Partial<DownloadPreferences> & { initialize_only?: boolean }) {
  return requestPreferences({
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

async function loadServerPreferences() {
  let preferences = await requestPreferences()
  if (!preferences.configured) {
    // `initialize_only` keeps whatever another window stored in the meantime.
    // The browser's PyPI choice is used only by a server without one of its
    // own (it keeps one still valid in a damaged file), so a reset plugin
    // state directory gets it back.
    const seed: Partial<DownloadPreferences> & { initialize_only: boolean } = {
      mode: cached.mode,
      specified_source_id: cached.specified_source_id,
      initialize_only: true,
    }
    // A cached Tsinghua mirror may be the old default copied from the
    // server, not a choice: leave the server its own default then.
    if (cached.specified_pypi_source_id !== LEGACY_DEFAULT_PYPI_SOURCE_ID) {
      seed.specified_pypi_source_id = cached.specified_pypi_source_id
    }
    preferences = await putPreferences(seed)
  }
  loaded = {
    mode: preferences.mode,
    specified_source_id: preferences.specified_source_id,
    specified_pypi_source_id: preferences.specified_pypi_source_id,
  }
  apply(edited ? overServer(current(), editedFields) : loaded)
}

function initialize(): Promise<void> {
  if (!initialization) {
    initialization = loadServerPreferences().catch((error: unknown) => {
      // Let the next caller retry instead of caching the failure.
      initialization = null
      throw error
    })
  }
  return initialization
}

function save(patch: Partial<DownloadPreferences>): Promise<void> {
  edited = true
  for (const field of Object.keys(patch) as (keyof DownloadPreferences)[]) editedFields.add(field)
  const fields = new Set(editedFields)
  const next = { ...current(), ...patch }
  apply(next)
  writes = writes.then(async () => {
    try {
      await initialize()
      const body: Partial<DownloadPreferences> = overServer(next, fields)
      // The server keeps its PyPI mirror when none is sent, so a page that
      // did not change it cannot overwrite one chosen in another window.
      if (!fields.has('specified_pypi_source_id')) delete body.specified_pypi_source_id
      let saved: ServerDownloadPreferences
      try {
        saved = await putPreferences(body)
      } catch (error) {
        if (!(error instanceof Error && error.message === 'download_preferences_unreadable')) throw error
        // The server cannot read the PyPI mirror it would keep: state the one
        // this page shows, so the whole setting is written (and the file
        // repaired) rather than every save failing until it is readable.
        saved = await putPreferences({ ...body, specified_pypi_source_id: specifiedPypiSourceId.value })
      }
      // Not sent, so the server kept its own; show that one rather than the
      // value first loaded, unless the user picked one meanwhile.
      if (!editedFields.has('specified_pypi_source_id')) {
        if (loaded) loaded = { ...loaded, specified_pypi_source_id: saved.specified_pypi_source_id }
        specifiedPypiSourceId.value = saved.specified_pypi_source_id
        cachePreferences(current())
      }
      saveFailed.value = false
    } catch (error) {
      log.warn('saving download preferences failed', error)
      saveFailed.value = true
    }
  })
  return writes
}

function current(): DownloadPreferences {
  return {
    mode: mode.value,
    specified_source_id: specifiedSourceId.value,
    specified_pypi_source_id: specifiedPypiSourceId.value,
  }
}

function setMode(next: GithubMirrorMode) {
  void save({ mode: next })
}

function setSpecifiedSourceId(next: GithubProxySourceId) {
  void save({ specified_source_id: next })
}

function setSpecifiedPypiSourceId(next: PypiChoice) {
  void save({ specified_pypi_source_id: next })
}

/** Resolve once the server holds the setting shown in the form, since every
 *  install reads its download policy from the server. */
async function ensureDownloadPreferences(): Promise<void> {
  await settleWrites()
  if (saveFailed.value) {
    // Retry the latest edit; the form still shows it. Only the edited fields
    // are resent, so the others still follow the server once it answers.
    const form = current()
    const retry: Partial<DownloadPreferences> = {}
    if (editedFields.has('mode')) retry.mode = form.mode
    if (editedFields.has('specified_source_id')) retry.specified_source_id = form.specified_source_id
    if (editedFields.has('specified_pypi_source_id')) retry.specified_pypi_source_id = form.specified_pypi_source_id
    void save(retry)
    await settleWrites()
  }
  if (saveFailed.value) throw new Error('download_preferences_save_failed')
  await initialize()
}

/** Wait for every queued save, including those made while waiting. */
async function settleWrites(): Promise<void> {
  let settled: Promise<void>
  do {
    settled = writes
    await settled
  } while (settled !== writes)
}

/** Forget the backend's learned route timings so the next install chooses again. */
async function resetDownloadHistory(): Promise<void> {
  const response = await fetchBridge('/market/download-history/reset', { method: 'POST' }, {
    throwOnTransportError: true,
  })
  if (!response?.ok) throw new Error('download_history_reset_failed')
}

export function useGithubMirrorSource() {
  return {
    mode,
    specifiedSourceId,
    specifiedPypiSourceId,
    saveFailed,
    sources: GITHUB_PROXY_SOURCES,
    pypiSources: PYPI_INDEX_SOURCES,
    pypiAutoSourceId: PYPI_AUTO_SOURCE_ID as typeof PYPI_AUTO_SOURCE_ID,
    setMode,
    setSpecifiedSourceId,
    setSpecifiedPypiSourceId,
    ensureDownloadPreferences,
    resetDownloadHistory,
  }
}
