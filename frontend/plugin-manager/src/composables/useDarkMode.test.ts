// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp } from 'vue'
import {
  getPendingPaletteStylesPromise,
  initDarkMode,
  setBlackgoldStyleLoaderForTesting,
  useDarkMode,
  waitForPendingPaletteBoot,
} from './useDarkMode'

const DARK_MODE_KEY = 'neko-dark-mode'
const LIGHT_PALETTE_KEY = 'neko-palette-light'
const DARK_PALETTE_KEY = 'neko-palette-dark'
const html = document.documentElement
const unmounts: Array<() => void> = []

function mountDarkMode() {
  let state!: ReturnType<typeof useDarkMode>
  const app = createApp({
    setup() {
      state = useDarkMode()
      return () => null
    },
  })
  app.mount(document.createElement('div'))
  unmounts.push(() => app.unmount())
  return state
}

beforeEach(() => {
  localStorage.clear()
  html.className = ''
  html.removeAttribute('data-theme')
  html.removeAttribute('data-nk-palette')
})

afterEach(() => {
  while (unmounts.length) unmounts.pop()?.()
  delete (window as { nekoDarkMode?: unknown }).nekoDarkMode
  setBlackgoldStyleLoaderForTesting(null)
  vi.restoreAllMocks()
})

describe('晴窗与星辉 theme & palette framework', () => {
  it('defaults to qingchuang in light mode and xinghui in dark mode', () => {
    localStorage.setItem(DARK_MODE_KEY, 'false')
    initDarkMode()
    expect(html.classList.contains('dark')).toBe(false)
    expect(html.hasAttribute('data-theme')).toBe(false)
    expect(html.getAttribute('data-nk-palette')).toBe('qingchuang')
    expect(mountDarkMode().palette.value).toBe('qingchuang')

    localStorage.setItem(DARK_MODE_KEY, 'true')
    initDarkMode()
    expect(html.classList.contains('dark')).toBe(true)
    expect(html.getAttribute('data-theme')).toBe('dark')
    expect(html.getAttribute('data-nk-palette')).toBe('xinghui')
    expect(mountDarkMode().palette.value).toBe('xinghui')
  })

  it('falls back to default palette for removed legacy or unknown values and removes legacy storage keys', () => {
    localStorage.setItem('neko-plugin-manager-light-palette', 'paper')
    localStorage.setItem('neko-plugin-manager-dark-palette', 'graphite')
    localStorage.setItem(DARK_MODE_KEY, 'false')
    localStorage.setItem(LIGHT_PALETTE_KEY, 'paper')
    initDarkMode()
    expect(html.getAttribute('data-nk-palette')).toBe('qingchuang')
    expect(localStorage.getItem('neko-plugin-manager-light-palette')).toBeNull()
    expect(localStorage.getItem('neko-plugin-manager-dark-palette')).toBeNull()

    localStorage.setItem(DARK_MODE_KEY, 'true')
    localStorage.setItem(DARK_PALETTE_KEY, 'graphite')
    initDarkMode()
    expect(html.getAttribute('data-nk-palette')).toBe('xinghui')
  })

  it('adopts registered main-app dark palette (blackgold) from storage and switches cleanly', () => {
    localStorage.setItem(DARK_MODE_KEY, 'true')
    localStorage.setItem(DARK_PALETTE_KEY, 'blackgold')
    initDarkMode()
    const { isDark, palette, toggleDarkMode } = mountDarkMode()
    expect(isDark.value).toBe(true)
    expect(palette.value).toBe('blackgold')
    expect(html.getAttribute('data-nk-palette')).toBe('blackgold')

    // Toggling to light lands on qingchuang; toggling back remembers blackgold.
    toggleDarkMode()
    expect(isDark.value).toBe(false)
    expect(palette.value).toBe('qingchuang')
    expect(html.getAttribute('data-nk-palette')).toBe('qingchuang')

    toggleDarkMode()
    expect(isDark.value).toBe(true)
    expect(palette.value).toBe('blackgold')
    expect(html.getAttribute('data-nk-palette')).toBe('blackgold')
  })

  it('follows storage and custom events from the main window', () => {
    localStorage.setItem(DARK_MODE_KEY, 'true')
    initDarkMode()
    const { isDark, palette } = mountDarkMode()
    expect(palette.value).toBe('xinghui')

    localStorage.setItem(DARK_PALETTE_KEY, 'blackgold')
    window.dispatchEvent(
      new StorageEvent('storage', { key: DARK_PALETTE_KEY, newValue: 'blackgold' }),
    )
    expect(palette.value).toBe('blackgold')
    expect(html.getAttribute('data-nk-palette')).toBe('blackgold')

    window.dispatchEvent(
      new CustomEvent('neko-theme-changed', {
        detail: { darkMode: false, origin: 'theme-manager' },
      }),
    )
    expect(isDark.value).toBe(false)
    expect(palette.value).toBe('qingchuang')
    expect(html.getAttribute('data-nk-palette')).toBe('qingchuang')

    window.dispatchEvent(
      new CustomEvent('neko-theme-changed', {
        detail: { darkMode: true, origin: 'theme-manager' },
      }),
    )
    expect(isDark.value).toBe(true)
    expect(palette.value).toBe('blackgold')
  })

  it('setPalette persists to neko-palette-* keys and dispatches neko-palette-changed', () => {
    localStorage.setItem(DARK_MODE_KEY, 'false')
    initDarkMode()
    const events: unknown[] = []
    const onPalette = (e: Event) => events.push((e as CustomEvent).detail)
    window.addEventListener('neko-palette-changed', onPalette)

    const { isDark, palette, setPalette } = mountDarkMode()
    expect(setPalette('blackgold')).toBe(true)
    expect(isDark.value).toBe(true)
    expect(palette.value).toBe('blackgold')
    expect(localStorage.getItem(DARK_PALETTE_KEY)).toBe('blackgold')
    expect(html.getAttribute('data-nk-palette')).toBe('blackgold')
    expect(events.at(-1)).toMatchObject({ palette: 'blackgold', base: 'dark' })

    window.removeEventListener('neko-palette-changed', onPalette)
  })

  it('retains unpersisted session palette override when localStorage.setItem throws', () => {
    localStorage.setItem(DARK_MODE_KEY, 'true')
    localStorage.setItem(DARK_PALETTE_KEY, 'blackgold')
    initDarkMode()
    const { palette, setPalette } = mountDarkMode()
    expect(palette.value).toBe('blackgold')

    const setItemSpy = vi.spyOn(localStorage, 'setItem').mockImplementation(() => {
      throw new DOMException('QuotaExceededError')
    })
    try {
      expect(setPalette('xinghui')).toBe(true)
      expect(palette.value).toBe('xinghui')
      expect(html.getAttribute('data-nk-palette')).toBe('xinghui')
      expect(localStorage.getItem(DARK_PALETTE_KEY)).toBe('blackgold')

      // A later storage event from another tab clears the session override and restores storage authority.
      window.dispatchEvent(
        new StorageEvent('storage', { key: DARK_PALETTE_KEY, newValue: 'blackgold' }),
      )
      expect(palette.value).toBe('blackgold')
      expect(html.getAttribute('data-nk-palette')).toBe('blackgold')
    } finally {
      setItemSpy.mockRestore()
    }
  })

  it('reverts active blackgold DOM/ref state on stylesheet load failure without wiping localStorage', async () => {
    let rejectLoad!: (err: Error) => void
    setBlackgoldStyleLoaderForTesting(
      () => new Promise<void>((_, reject) => (rejectLoad = reject)),
    )
    localStorage.setItem(DARK_MODE_KEY, 'true')
    localStorage.setItem(DARK_PALETTE_KEY, 'blackgold')
    initDarkMode()
    const { palette } = mountDarkMode()

    const pending = getPendingPaletteStylesPromise()
    expect(pending).not.toBeNull()
    expect(palette.value).toBe('blackgold')
    expect(html.getAttribute('data-nk-palette')).toBe('blackgold')

    rejectLoad(new Error('network failure'))
    await pending

    expect(getPendingPaletteStylesPromise()).toBeNull()
    expect(palette.value).toBe('xinghui')
    expect(html.getAttribute('data-nk-palette')).toBe('xinghui')
    // Saved preference remains intact in localStorage so a later retry can reload blackgold.
    expect(localStorage.getItem(DARK_PALETTE_KEY)).toBe('blackgold')
  })

  it('exposes getPendingPaletteStylesPromise only while blackgold stylesheet is loading', async () => {
    localStorage.setItem(DARK_MODE_KEY, 'true')
    initDarkMode()
    expect(getPendingPaletteStylesPromise()).toBeNull()

    let resolveLoad!: () => void
    setBlackgoldStyleLoaderForTesting(
      () => new Promise<void>((resolve) => (resolveLoad = resolve)),
    )
    const { setPalette } = mountDarkMode()
    setPalette('blackgold')

    const pending = getPendingPaletteStylesPromise()
    expect(pending).not.toBeNull()
    resolveLoad()
    await pending
    expect(getPendingPaletteStylesPromise()).toBeNull()
  })

  it('falls back to xinghui on boot-shell timeout and restores blackgold if load later succeeds unchanged', async () => {
    vi.useFakeTimers()
    try {
      let resolveLoad!: () => void
      setBlackgoldStyleLoaderForTesting(
        () => new Promise<void>((resolve) => (resolveLoad = resolve)),
      )
      localStorage.setItem(DARK_MODE_KEY, 'true')
      localStorage.setItem(DARK_PALETTE_KEY, 'blackgold')
      initDarkMode()
      const { palette } = mountDarkMode()
      const pending = getPendingPaletteStylesPromise()
      expect(pending).not.toBeNull()

      const onReady = vi.fn()
      waitForPendingPaletteBoot(onReady, 1200)
      expect(onReady).not.toHaveBeenCalled()

      // Timeout fires: boot shell releases immediately and UI falls back to xinghui while keeping localStorage.
      vi.advanceTimersByTime(1200)
      expect(onReady).toHaveBeenCalledTimes(1)
      expect(palette.value).toBe('xinghui')
      expect(html.getAttribute('data-nk-palette')).toBe('xinghui')
      expect(localStorage.getItem(DARK_PALETTE_KEY)).toBe('blackgold')

      // Late resolution upgrades back to blackgold when user has not explicitly switched away.
      resolveLoad()
      await pending
      expect(palette.value).toBe('blackgold')
      expect(html.getAttribute('data-nk-palette')).toBe('blackgold')
      expect(onReady).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('releases boot-shell early when another window switches palette away from blackgold', async () => {
    vi.useFakeTimers()
    try {
      let resolveLoad!: () => void
      setBlackgoldStyleLoaderForTesting(
        () => new Promise<void>((resolve) => (resolveLoad = resolve)),
      )
      localStorage.setItem(DARK_MODE_KEY, 'true')
      localStorage.setItem(DARK_PALETTE_KEY, 'blackgold')
      initDarkMode()
      const { palette } = mountDarkMode()
      const pending = getPendingPaletteStylesPromise()
      expect(pending).not.toBeNull()

      const onReady = vi.fn()
      waitForPendingPaletteBoot(onReady, 1200)
      expect(onReady).not.toHaveBeenCalled()

      // Cross-tab storage switches away from blackgold -> releases boot shell immediately without waiting for timeout.
      localStorage.setItem(DARK_PALETTE_KEY, 'xinghui')
      window.dispatchEvent(
        new StorageEvent('storage', { key: DARK_PALETTE_KEY, newValue: 'xinghui' }),
      )
      await Promise.resolve()
      expect(onReady).toHaveBeenCalledTimes(1)
      expect(palette.value).toBe('xinghui')

      // Deferred blackgold resolution must NOT override the explicit switch to xinghui.
      resolveLoad()
      await pending
      expect(palette.value).toBe('xinghui')
      expect(html.getAttribute('data-nk-palette')).toBe('xinghui')
    } finally {
      vi.useRealTimers()
    }
  })

  it('cancels boot-shell timer and skips callback when disposed before settlement', async () => {
    vi.useFakeTimers()
    try {
      let resolveLoad!: () => void
      setBlackgoldStyleLoaderForTesting(
        () => new Promise<void>((resolve) => (resolveLoad = resolve)),
      )
      localStorage.setItem(DARK_MODE_KEY, 'true')
      localStorage.setItem(DARK_PALETTE_KEY, 'blackgold')
      initDarkMode()
      mountDarkMode()
      const pending = getPendingPaletteStylesPromise()
      expect(pending).not.toBeNull()

      const onReady = vi.fn()
      const cancel = waitForPendingPaletteBoot(onReady, 1200)
      cancel()
      cancel()

      vi.advanceTimersByTime(1200)
      resolveLoad()
      await pending
      expect(onReady).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('host bridge synchronization', () => {
  it('saves the mode even while the page follows the system', () => {
    initDarkMode()
    expect(localStorage.getItem(DARK_MODE_KEY)).toBeNull()
    const { isDark, setDarkMode } = mountDarkMode()
    setDarkMode(false)
    expect(isDark.value).toBe(false)
    expect(localStorage.getItem(DARK_MODE_KEY)).toBe('false')
  })

  it('sends the mode to the host while its bridge read is pending', async () => {
    let resolveGet!: (dark: boolean) => void
    const bridge = {
      get: () => new Promise<boolean>((resolve) => (resolveGet = resolve)),
      set: vi.fn(),
    }
    ;(window as { nekoDarkMode?: unknown }).nekoDarkMode = bridge
    localStorage.setItem(DARK_MODE_KEY, 'false')
    initDarkMode()
    const { isDark, setDarkMode } = mountDarkMode()
    setDarkMode(false)
    expect(bridge.set).toHaveBeenCalledExactlyOnceWith(false)
    resolveGet(true)
    await Promise.resolve()
    expect(isDark.value).toBe(false)
  })

  it('does not resend the mode once the host has confirmed it', async () => {
    const bridge = { get: vi.fn().mockResolvedValue(false), set: vi.fn() }
    ;(window as { nekoDarkMode?: unknown }).nekoDarkMode = bridge
    localStorage.setItem(DARK_MODE_KEY, 'false')
    initDarkMode()
    await Promise.resolve()
    const { setDarkMode } = mountDarkMode()
    setDarkMode(false)
    expect(bridge.set).not.toHaveBeenCalled()
  })

  it('retries the same mode after the host rejected the write', async () => {
    const bridge = { set: vi.fn().mockRejectedValueOnce(new Error('offline')) }
    ;(window as { nekoDarkMode?: unknown }).nekoDarkMode = bridge
    localStorage.setItem(DARK_MODE_KEY, 'false')
    initDarkMode()
    const { setDarkMode } = mountDarkMode()
    setDarkMode(true)
    await Promise.resolve()
    await Promise.resolve()
    setDarkMode(true)
    expect(bridge.set).toHaveBeenNthCalledWith(2, true)
    await Promise.resolve()
    setDarkMode(true)
    expect(bridge.set).toHaveBeenCalledTimes(2)
  })

  it('retries the same mode after the host write threw', () => {
    const bridge = {
      set: vi.fn().mockImplementationOnce(() => {
        throw new Error('offline')
      }),
    }
    ;(window as { nekoDarkMode?: unknown }).nekoDarkMode = bridge
    localStorage.setItem(DARK_MODE_KEY, 'false')
    initDarkMode()
    const { setDarkMode } = mountDarkMode()
    setDarkMode(true)
    setDarkMode(true)
    expect(bridge.set).toHaveBeenCalledTimes(2)
  })
})
