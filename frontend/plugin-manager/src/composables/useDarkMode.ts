import { ref, onMounted } from 'vue'

const DARK_MODE_KEY = 'neko-dark-mode'
const PALETTE_ATTRIBUTE = 'data-nk-palette'
const PALETTE_EVENT = 'neko-palette-changed'
const THEME_EVENT_ORIGIN = 'plugin-manager'

const PALETTE_STORAGE_KEYS = {
  light: 'neko-palette-light',
  dark: 'neko-palette-dark',
} as const

export const LIGHT_PALETTES = ['qingchuang'] as const
export const DARK_PALETTES = ['xinghui', 'blackgold'] as const

export type ThemeBase = keyof typeof PALETTE_STORAGE_KEYS
export type LightPaletteId = (typeof LIGHT_PALETTES)[number]
export type DarkPaletteId = (typeof DARK_PALETTES)[number]
export type PaletteId = LightPaletteId | DarkPaletteId

const PALETTES_BY_BASE: Record<ThemeBase, readonly PaletteId[]> = {
  light: LIGHT_PALETTES,
  dark: DARK_PALETTES,
}

const isDark = ref(false)
const palette = ref<PaletteId>('qingchuang')
const sessionPalette: Record<ThemeBase, PaletteId | null> = {
  light: null,
  dark: null,
}

let shownPaletteId: PaletteId | null = null
let blackgoldStylesLoaded = false
let blackgoldStylesPromise: Promise<void> | null = null
let blackgoldDeferred = false
let releaseBootPaletteWait: (() => void) | null = null
let blackgoldStyleLoader: (() => Promise<unknown>) | null = null
let listenersRegistered = false

function revertActiveBlackgoldToCore(clearSession: boolean): boolean {
  if (!isDark.value || palette.value !== 'blackgold') return false
  document.documentElement.setAttribute(PALETTE_ATTRIBUTE, 'xinghui')
  palette.value = 'xinghui'
  shownPaletteId = 'xinghui'
  if (clearSession && sessionPalette.dark === 'blackgold') sessionPalette.dark = null
  return true
}

function ensureBlackgoldStylesLoaded(): Promise<void> | null {
  if (blackgoldStylesLoaded || blackgoldStylesPromise) return blackgoldStylesPromise
  let raw: Promise<unknown>
  if (import.meta.env.VITEST) {
    if (!blackgoldStyleLoader) return null
    try { raw = Promise.resolve(blackgoldStyleLoader()) } catch (e) { raw = Promise.reject(e) }
  } else {
    raw = import('virtual:neko-ui-blackgold.css')
  }
  const task = raw.then(
    () => {
      blackgoldStylesLoaded = true
      if (blackgoldStylesPromise === task) blackgoldStylesPromise = null
      if (blackgoldDeferred) {
        blackgoldDeferred = false
        if (isDark.value && palette.value === 'xinghui' && resolvePaletteFor('dark') === 'blackgold') {
          syncPaletteForBase('dark', true)
        }
      }
    },
    () => {
      blackgoldStylesLoaded = false
      blackgoldDeferred = false
      if (blackgoldStylesPromise === task) blackgoldStylesPromise = null
      revertActiveBlackgoldToCore(true)
    },
  )
  return (blackgoldStylesPromise = task)
}

export const getPendingPaletteStylesPromise = (): Promise<void> | null => blackgoldStylesPromise

export function waitForPendingPaletteBoot(onReady: () => void, timeoutMs = 1200): () => void {
  const pending = blackgoldStylesPromise
  if (!pending || palette.value !== 'blackgold') { onReady(); return () => {} }
  let done = false
  const finish = (invoke: boolean) => {
    if (done) return
    done = true
    clearTimeout(timer)
    if (releaseBootPaletteWait === release) releaseBootPaletteWait = null
    if (invoke) onReady()
  }
  const release = () => finish(true)
  const timer = setTimeout(() => {
    if (blackgoldStylesPromise && revertActiveBlackgoldToCore(false)) blackgoldDeferred = true
    finish(true)
  }, timeoutMs)
  releaseBootPaletteWait = release
  void pending.finally(release)
  return () => finish(false)
}

export function setBlackgoldStyleLoaderForTesting(loader: (() => Promise<unknown>) | null) {
  if (!import.meta.env.VITEST) return
  blackgoldStyleLoader = loader
  blackgoldStylesLoaded = false
  blackgoldStylesPromise = null
  blackgoldDeferred = false
  releaseBootPaletteWait = null
}
let darkModeInitEpoch = 0
// The host's mode is unknown while its bridge read is pending or after a bridge
// write failed; a choice made then is sent to the host even if unchanged here.
let hostModeUnconfirmed = false

type NekoDarkModeBridge = {
  get?: () => boolean | Promise<boolean>
  set?: (dark: boolean) => void | Promise<void>
}

const getBridge = () => (window as unknown as { nekoDarkMode?: NekoDarkModeBridge }).nekoDarkMode
const readKey = (k: string) => { try { return localStorage.getItem(k) } catch { return null } }
const readStoredDarkMode = () => { const s = readKey(DARK_MODE_KEY); return s === null ? null : s === 'true' }
const getSystemPrefersDark = () => { try { return matchMedia('(prefers-color-scheme: dark)').matches } catch { return false } }
const baseForPalette = (id?: string | null): ThemeBase | null =>
  !id ? null : (LIGHT_PALETTES as readonly string[]).includes(id) ? 'light' : (DARK_PALETTES as readonly string[]).includes(id) ? 'dark' : null

function resolvePaletteFor(base: ThemeBase): PaletteId {
  const c = sessionPalette[base] ?? readKey(PALETTE_STORAGE_KEYS[base])
  return c && PALETTES_BY_BASE[base].includes(c as PaletteId) ? (c as PaletteId) : PALETTES_BY_BASE[base][0]!
}

function syncPaletteForBase(base: ThemeBase, silent = false): PaletteId {
  const html = document.documentElement
  const resolved = resolvePaletteFor(base)
  if (resolved === 'blackgold') ensureBlackgoldStylesLoaded()
  else releaseBootPaletteWait?.()
  if (html.getAttribute(PALETTE_ATTRIBUTE) !== resolved) html.setAttribute(PALETTE_ATTRIBUTE, resolved)
  palette.value = resolved
  const changed = resolved !== shownPaletteId
  shownPaletteId = resolved
  if (changed && !silent) {
    dispatchEvent(new CustomEvent(PALETTE_EVENT, { detail: { palette: resolved, base, origin: THEME_EVENT_ORIGIN } }))
  }
  return resolved
}

function applyDarkMode(dark: boolean | null | undefined, persist = true, silentPalette = false) {
  const resolvedDark = typeof dark === 'boolean' ? dark : getSystemPrefersDark()
  const html = document.documentElement
  html.classList.toggle('dark', resolvedDark)
  if (resolvedDark) html.setAttribute('data-theme', 'dark')
  else html.removeAttribute('data-theme')
  isDark.value = resolvedDark
  if (persist) try { localStorage.setItem(DARK_MODE_KEY, resolvedDark ? 'true' : 'false') } catch {}
  syncPaletteForBase(resolvedDark ? 'dark' : 'light', silentPalette)
}

function setupThemeSyncListeners() {
  if (listenersRegistered) {
    return
  }
  listenersRegistered = true

  addEventListener('storage', ({ key, newValue }) => {
    if (key === null) {
      sessionPalette.light = sessionPalette.dark = null
      blackgoldDeferred = false
      applyDarkMode(readStoredDarkMode(), false)
    } else if (key === PALETTE_STORAGE_KEYS.light || key === PALETTE_STORAGE_KEYS.dark) {
      sessionPalette[key === PALETTE_STORAGE_KEYS.dark ? 'dark' : 'light'] = null
      blackgoldDeferred = false
      syncPaletteForBase(isDark.value ? 'dark' : 'light')
    } else if (key === DARK_MODE_KEY) {
      applyDarkMode(newValue === null || newValue === '' ? null : newValue === 'true', false)
    }
  })

  addEventListener('neko-theme-changed', (event: Event) => {
    const detail = (event as CustomEvent<{ darkMode?: boolean; origin?: string }>).detail
    if (detail && detail.origin !== THEME_EVENT_ORIGIN && typeof detail.darkMode === 'boolean') {
      applyDarkMode(detail.darkMode, false)
    }
  })

  addEventListener(PALETTE_EVENT, (event: Event) => {
    const detail = (event as CustomEvent<{ palette?: string; base?: ThemeBase; origin?: string }>).detail
    if (!detail || detail.origin === THEME_EVENT_ORIGIN) return
    blackgoldDeferred = false
    const incomingBase = baseForPalette(detail.palette)
    if (incomingBase && detail.palette) {
      sessionPalette[incomingBase] = detail.palette as PaletteId
      const activeBase: ThemeBase = isDark.value ? 'dark' : 'light'
      if (incomingBase === activeBase) syncPaletteForBase(activeBase, true)
      return
    }
    syncPaletteForBase(isDark.value ? 'dark' : 'light', true)
  })

  try {
    matchMedia('(prefers-color-scheme: dark)').addEventListener('change', (event) => {
      if (readStoredDarkMode() === null) applyDarkMode(event.matches, false)
    })
  } catch {}
}

export function initDarkMode() {
  setupThemeSyncListeners()
  try {
    localStorage.removeItem('neko-plugin-manager-light-palette')
    localStorage.removeItem('neko-plugin-manager-dark-palette')
  } catch {}
  sessionPalette.light = sessionPalette.dark = shownPaletteId = null
  blackgoldDeferred = false
  releaseBootPaletteWait = null
  const saved = readStoredDarkMode()
  applyDarkMode(saved !== null ? saved : getSystemPrefersDark(), saved !== null, true)

  const bridge = getBridge()
  if (bridge && typeof bridge.get === 'function') {
    const initEpoch = ++darkModeInitEpoch
    hostModeUnconfirmed = true
    const settle = () => { if (initEpoch === darkModeInitEpoch) hostModeUnconfirmed = false }
    try {
      Promise.resolve(bridge.get())
        .then((dark) => {
          if (initEpoch === darkModeInitEpoch && typeof dark === 'boolean') applyDarkMode(dark, false)
          settle()
        })
        .catch(settle)
    } catch { settle() }
  }
}

export function setDarkMode(dark: boolean) {
  darkModeInitEpoch += 1
  const hostUnconfirmed = hostModeUnconfirmed
  hostModeUnconfirmed = false
  const changed = dark !== isDark.value
  applyDarkMode(dark)
  if (!changed && !hostUnconfirmed) return

  const bridge = getBridge()
  if (bridge && typeof bridge.set === 'function') {
    const markUnconfirmed = () => { if (isDark.value === dark) hostModeUnconfirmed = true }
    try { Promise.resolve(bridge.set(dark)).catch(markUnconfirmed) } catch { markUnconfirmed() }
  }

  dispatchEvent(new CustomEvent('neko-theme-changed', { detail: { darkMode: dark, origin: THEME_EVENT_ORIGIN } }))
}

export const toggleDarkMode = () => setDarkMode(!isDark.value)

export function setPalette(id: PaletteId): boolean {
  const targetBase = baseForPalette(id)
  if (!targetBase) return false
  blackgoldDeferred = false
  try {
    localStorage.setItem(PALETTE_STORAGE_KEYS[targetBase], id)
    sessionPalette[targetBase] = null
  } catch {
    sessionPalette[targetBase] = id
  }
  const targetDark = targetBase === 'dark'
  if (targetDark !== isDark.value) setDarkMode(targetDark)
  else syncPaletteForBase(targetBase)
  return true
}

export function useDarkMode() {
  onMounted(() => {
    const html = document.documentElement
    const dark = html.getAttribute('data-theme') === 'dark' || html.classList.contains('dark')
    isDark.value = dark
    syncPaletteForBase(dark ? 'dark' : 'light', true)
  })
  return { isDark, palette, setDarkMode, toggleDarkMode, setPalette }
}
