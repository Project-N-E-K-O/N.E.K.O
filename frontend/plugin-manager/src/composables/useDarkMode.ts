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
let listenersRegistered = false

function ensureBlackgoldStylesLoaded() {
  if (blackgoldStylesLoaded || import.meta.env.VITEST) return
  blackgoldStylesLoaded = true
  void import('virtual:neko-ui-blackgold.css').catch(() => {
    blackgoldStylesLoaded = false
  })
}
let darkModeInitEpoch = 0
// The host's mode is unknown while its bridge read is pending or after a bridge
// write failed; a choice made then is sent to the host even if unchanged here.
let hostModeUnconfirmed = false

type NekoDarkModeBridge = {
  get?: () => boolean | Promise<boolean>
  set?: (dark: boolean) => void | Promise<void>
}

function getNekoDarkModeBridge() {
  return (window as unknown as { nekoDarkMode?: NekoDarkModeBridge }).nekoDarkMode
}

function readStoredDarkMode() {
  try {
    const saved = localStorage.getItem(DARK_MODE_KEY)
    return saved === null ? null : saved === 'true'
  } catch {
    return null
  }
}

function writeStoredDarkMode(dark: boolean) {
  try {
    localStorage.setItem(DARK_MODE_KEY, dark ? 'true' : 'false')
  } catch {}
}

function getSystemPrefersDark() {
  try {
    return window.matchMedia('(prefers-color-scheme: dark)').matches
  } catch {
    return false
  }
}

function baseForPalette(id: string | null | undefined): ThemeBase | null {
  if (!id) return null
  if ((LIGHT_PALETTES as readonly string[]).includes(id)) return 'light'
  if ((DARK_PALETTES as readonly string[]).includes(id)) return 'dark'
  return null
}

function defaultPaletteFor(base: ThemeBase): PaletteId {
  return base === 'dark' ? 'xinghui' : 'qingchuang'
}

function resolvePaletteFor(base: ThemeBase): PaletteId {
  let stored: string | null = null
  try {
    stored = localStorage.getItem(PALETTE_STORAGE_KEYS[base])
  } catch {
    stored = null
  }
  const candidate = stored ?? sessionPalette[base]
  if (candidate && PALETTES_BY_BASE[base].includes(candidate as PaletteId)) {
    return candidate as PaletteId
  }
  return defaultPaletteFor(base)
}

function syncPaletteForBase(base: ThemeBase, options: { silent?: boolean } = {}): PaletteId {
  const html = document.documentElement
  const resolved = resolvePaletteFor(base)
  if (resolved === 'blackgold') {
    ensureBlackgoldStylesLoaded()
  }
  if (html.getAttribute(PALETTE_ATTRIBUTE) !== resolved) {
    html.setAttribute(PALETTE_ATTRIBUTE, resolved)
  }
  palette.value = resolved
  const changed = resolved !== shownPaletteId
  shownPaletteId = resolved
  if (changed && !options.silent) {
    window.dispatchEvent(
      new CustomEvent(PALETTE_EVENT, {
        detail: { palette: resolved, base, origin: THEME_EVENT_ORIGIN },
      }),
    )
  }
  return resolved
}

function applyDarkMode(
  dark: boolean | null | undefined,
  options: { persist?: boolean; silentPalette?: boolean } = {},
) {
  const resolvedDark = typeof dark === 'boolean' ? dark : getSystemPrefersDark()
  const html = document.documentElement
  if (resolvedDark) {
    html.classList.add('dark')
    html.setAttribute('data-theme', 'dark')
  } else {
    html.classList.remove('dark')
    html.removeAttribute('data-theme')
  }
  isDark.value = resolvedDark
  if (options.persist !== false) {
    writeStoredDarkMode(resolvedDark)
  }
  syncPaletteForBase(resolvedDark ? 'dark' : 'light', { silent: options.silentPalette })
}

function setupThemeSyncListeners() {
  if (listenersRegistered) {
    return
  }
  listenersRegistered = true

  window.addEventListener('storage', (event) => {
    if (event.key === null) {
      sessionPalette.light = null
      sessionPalette.dark = null
      applyDarkMode(readStoredDarkMode(), { persist: false })
      return
    }
    if (event.key === PALETTE_STORAGE_KEYS.light || event.key === PALETTE_STORAGE_KEYS.dark) {
      const slot: ThemeBase = event.key === PALETTE_STORAGE_KEYS.dark ? 'dark' : 'light'
      sessionPalette[slot] = null
      syncPaletteForBase(isDark.value ? 'dark' : 'light')
      return
    }
    if (event.key !== DARK_MODE_KEY) {
      return
    }
    if (event.newValue === null || event.newValue === '') {
      applyDarkMode(null, { persist: false })
      return
    }
    applyDarkMode(event.newValue === 'true', { persist: false })
  })

  window.addEventListener('neko-theme-changed', (event: Event) => {
    const detail = (event as CustomEvent<{ darkMode?: boolean; origin?: string }>).detail
    if (!detail || detail.origin === THEME_EVENT_ORIGIN) {
      return
    }
    if (typeof detail.darkMode === 'boolean') {
      applyDarkMode(detail.darkMode, { persist: false })
    }
  })

  window.addEventListener(PALETTE_EVENT, (event: Event) => {
    const detail = (
      event as CustomEvent<{ palette?: string; base?: ThemeBase; origin?: string }>
    ).detail
    if (!detail || detail.origin === THEME_EVENT_ORIGIN) {
      return
    }
    const incomingBase = baseForPalette(detail.palette)
    if (incomingBase && detail.palette) {
      sessionPalette[incomingBase] = detail.palette as PaletteId
      const activeBase: ThemeBase = isDark.value ? 'dark' : 'light'
      if (incomingBase === activeBase) {
        syncPaletteForBase(activeBase, { silent: true })
      }
      return
    }
    syncPaletteForBase(isDark.value ? 'dark' : 'light', { silent: true })
  })

  try {
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    media.addEventListener('change', (event) => {
      if (readStoredDarkMode() === null) {
        applyDarkMode(event.matches, { persist: false })
      }
    })
  } catch {}
}

export function initDarkMode() {
  setupThemeSyncListeners()
  sessionPalette.light = null
  sessionPalette.dark = null
  shownPaletteId = null

  const saved = readStoredDarkMode()
  applyDarkMode(saved !== null ? saved : getSystemPrefersDark(), {
    persist: saved !== null,
    silentPalette: true,
  })

  const bridge = getNekoDarkModeBridge()
  if (bridge && typeof bridge.get === 'function') {
    const initEpoch = ++darkModeInitEpoch
    hostModeUnconfirmed = true
    const settle = () => {
      if (initEpoch === darkModeInitEpoch) {
        hostModeUnconfirmed = false
      }
    }
    try {
      Promise.resolve(bridge.get())
        .then((dark) => {
          if (initEpoch === darkModeInitEpoch && typeof dark === 'boolean') {
            applyDarkMode(dark, { persist: false })
          }
          settle()
        })
        .catch(settle)
    } catch {
      settle()
    }
  }
}

export function setDarkMode(dark: boolean) {
  // An explicit choice wins over a bridge read that is still pending, so it is
  // saved and sent to the host even when the page already shows that mode.
  darkModeInitEpoch += 1
  const hostUnconfirmed = hostModeUnconfirmed
  hostModeUnconfirmed = false
  const changed = dark !== isDark.value
  applyDarkMode(dark)
  if (!changed && !hostUnconfirmed) {
    return
  }

  const bridge = getNekoDarkModeBridge()
  if (bridge && typeof bridge.set === 'function') {
    // A failed write leaves the host on its old mode, so the next pick of this
    // mode retries it; a later switch to the other mode sends its own write.
    const markUnconfirmed = () => {
      if (isDark.value === dark) {
        hostModeUnconfirmed = true
      }
    }
    try {
      Promise.resolve(bridge.set(dark)).catch(markUnconfirmed)
    } catch {
      markUnconfirmed()
    }
  }

  window.dispatchEvent(
    new CustomEvent('neko-theme-changed', {
      detail: { darkMode: dark, origin: THEME_EVENT_ORIGIN },
    }),
  )
}

export function toggleDarkMode() {
  setDarkMode(!isDark.value)
}

export function setPalette(id: PaletteId): boolean {
  const targetBase = baseForPalette(id)
  if (!targetBase) return false
  sessionPalette[targetBase] = id
  try {
    localStorage.setItem(PALETTE_STORAGE_KEYS[targetBase], id)
  } catch {}
  const targetDark = targetBase === 'dark'
  if (targetDark !== isDark.value) {
    setDarkMode(targetDark)
  } else {
    syncPaletteForBase(targetBase)
  }
  return true
}

export function useDarkMode() {
  onMounted(() => {
    const html = document.documentElement
    const dark = html.getAttribute('data-theme') === 'dark' || html.classList.contains('dark')
    isDark.value = dark
    syncPaletteForBase(dark ? 'dark' : 'light', { silent: true })
  })

  return {
    isDark,
    palette,
    setDarkMode,
    toggleDarkMode,
    setPalette,
  }
}
