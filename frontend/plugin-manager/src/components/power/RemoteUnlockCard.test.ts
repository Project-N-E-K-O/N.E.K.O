// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import words from '@/i18n/power/en-US'
import chinese from '@/i18n/power/zh-CN'
import type { MessengerRemoteUnlockItem } from '@/api/messenger'
import RemoteUnlockCard from './RemoteUnlockCard.vue'

const CATEGORIES = [
  'file_delete_format',
  'system_startup_config',
  'package_management',
  'credentials_secrets',
  'process_power_control',
  'network_exposure',
  'sensitive_bulk_write',
  'desktop_input_control',
  'plugin_lifecycle_privilege',
  'governance_self_modify',
  'owner_account_binding',
  'sandbox_security_toggle',
] as const

const api = vi.hoisted(() => ({
  getMessengerRemoteUnlocks: vi.fn(),
  setMessengerRemoteUnlock: vi.fn(),
  revokeAllMessengerRemoteUnlocks: vi.fn(),
}))

vi.mock('@/api/messenger', () => api)

let cleanup: (() => void) | undefined

async function flush() {
  for (let i = 0; i < 8; i++) {
    await Promise.resolve()
    await nextTick()
  }
}

function makeUnlocks(unlockedCategories: string[] = []): MessengerRemoteUnlockItem[] {
  return CATEGORIES.map(category => {
    const unlocked = unlockedCategories.includes(category)
    return {
      category,
      unlocked,
      unlocked_at: unlocked ? 1_800_000_000 : null,
      expires_at: unlocked ? 1_800_086_400 : null,
      unlocked_by: unlocked ? 'desktop_ui' : '',
      reason: '',
    }
  })
}

async function mountCard() {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const app = createApp({ render: () => h(RemoteUnlockCard) })
  app.use(ElementPlus)
  const i18n = createI18n({
    legacy: false,
    locale: 'en-US',
    messages: {
      'en-US': { power: words },
      'zh-CN': { power: chinese },
    },
  })
  app.use(i18n)
  app.mount(container)
  cleanup = () => {
    app.unmount()
    container.remove()
  }
  await flush()
  return container
}

beforeEach(() => {
  vi.clearAllMocks()
  api.getMessengerRemoteUnlocks.mockResolvedValue({ unlocks: makeUnlocks() })
  api.setMessengerRemoteUnlock.mockImplementation(async (payload: { category: string; enabled: boolean }) => ({
    entry: makeUnlocks(payload.enabled ? [payload.category] : []).find(u => u.category === payload.category),
    unlocks: makeUnlocks(payload.enabled ? [payload.category] : []),
  }))
  api.revokeAllMessengerRemoteUnlocks.mockResolvedValue({ revoked: 1, unlocks: makeUnlocks() })
})

afterEach(() => {
  cleanup?.()
  cleanup = undefined
})

describe('RemoteUnlockCard', () => {
  it('renders all 12 ultra-high-risk categories with local-only warning and toggles remote unlock', async () => {
    const root = await mountCard()
    const rows = root.querySelectorAll('[data-remote-unlock-category]')
    expect(rows.length).toBe(12)
    expect(root.querySelector('[data-testid="remote-unlock-warning"]')).toBeTruthy()
    const revokeAllBtn = root.querySelector('[data-testid="remote-unlock-revoke-all"]') as HTMLButtonElement
    expect(revokeAllBtn.disabled).toBe(true)

    // Toggle package_management on
    const sw = root.querySelector('[data-testid="remote-unlock-switch-package_management"]') as HTMLElement
    sw.click()
    await flush()

    expect(api.setMessengerRemoteUnlock).toHaveBeenCalledWith({
      category: 'package_management',
      enabled: true,
      duration_hours: 24,
    })
    expect(root.querySelector('[data-testid="remote-unlock-expiry-package_management"]')).toBeTruthy()
    expect(revokeAllBtn.disabled).toBe(false)

    // Revoke all
    revokeAllBtn.click()
    await flush()
    expect(api.revokeAllMessengerRemoteUnlocks).toHaveBeenCalledTimes(1)
    expect(revokeAllBtn.disabled).toBe(true)
  })

  it('refreshes unlock state automatically once an active unlock expires', async () => {
    vi.useFakeTimers()
    try {
      const nowSec = Math.floor(Date.now() / 1000)
      const expiring = makeUnlocks(['package_management']).map(item =>
        item.category === 'package_management' ? { ...item, expires_at: nowSec + 1 } : item,
      )
      api.getMessengerRemoteUnlocks
        .mockResolvedValueOnce({ unlocks: expiring })
        .mockResolvedValueOnce({ unlocks: makeUnlocks() })

      const root = await mountCard()
      expect(root.querySelector('[data-testid="remote-unlock-status-package_management"]')?.textContent).toContain(
        words.remoteUnlock.statusUnlocked,
      )
      await vi.advanceTimersByTimeAsync(1500)
      await flush()
      expect(api.getMessengerRemoteUnlocks).toHaveBeenCalledTimes(2)
      // Shut again (this computer only), like all the others: nothing more is said of it.
      expect(root.querySelector('[data-testid="remote-unlock-status-package_management"]')).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('retries automatically with backoff when the initial load fails transiently', async () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(new Date(1_800_000_000 * 1000))
      api.getMessengerRemoteUnlocks
        .mockRejectedValueOnce(new Error('network_down'))
        .mockResolvedValueOnce({ unlocks: makeUnlocks(['package_management']) })

      const root = await mountCard()
      expect(api.getMessengerRemoteUnlocks).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(1100)
      await flush()
      expect(api.getMessengerRemoteUnlocks).toHaveBeenCalledTimes(2)
      expect(root.querySelector('[data-testid="remote-unlock-status-package_management"]')?.textContent).toContain(
        words.remoteUnlock.statusUnlocked,
      )
    } finally {
      vi.useRealTimers()
    }
  })
})
