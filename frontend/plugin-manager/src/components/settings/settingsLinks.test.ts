// @vitest-environment happy-dom
import { describe, expect, it, vi } from 'vitest'
import router from '@/router'
import { placeOf } from '@/components/layout/consoleNav'
import { ADVANCED_CARDS, COMMON_CARDS, OLD_RUNTIME_TABS, cardLocation, settingsRedirect } from './cards'

// Where the links pass through is not what this checks: the pages themselves are left out.
const blank = vi.hoisted(() => async () => ({ __esModule: true, default: { render: () => null } }))
vi.mock('@/components/layout/AppLayout.vue', blank)
vi.mock('@/views/FamiliarRuntime.vue', blank)
vi.mock('@/views/SettingsAdvanced.vue', blank)

/**
 * The settings were tabs of the runtime page and a page for the MCP tools; they are cards of two
 * settings pages now. Every address they had still leads to its card.
 */

/** Where a link ends up: a record's own redirect, then the guard the router asks on every navigation. */
function landing(path: string): string {
  let at = router.resolve(path)
  const record = router.getRoutes().find((route) => route.path === at.path && route.redirect)
  if (record) at = router.resolve((record.redirect as (to: typeof at) => string)(at))
  const next = settingsRedirect(at)
  return next === true ? at.fullPath : router.resolve(next).fullPath
}

describe('old links to the settings', () => {
  it('each lead to the card that has what they led to', () => {
    const expected: Record<string, string> = {
      '/familiars/runtime?tab=builtin': '/settings#builtin',
      '/familiars/runtime?tab=permissions': '/settings#permissions',
      '/familiars/runtime?tab=places': '/settings#storage',
      '/familiars/runtime?tab=settings': '/settings#changes',
      '/familiars/runtime?tab=roles': '/settings/advanced#models',
      '/familiars/runtime?tab=window': '/settings/advanced#context',
      '/familiars/runtime?tab=channels': '/settings/advanced#channels',
      '/familiars/mcp': '/settings/advanced#tools',
    }
    for (const [from, to] of Object.entries(expected)) {
      expect(landing(from), from).toBe(to)
      expect(placeOf(router.resolve(landing(from))).section, from).toBe('settings')
    }
    // None of the old tabs is left out above.
    expect(Object.keys(expected).map((path) => new URLSearchParams(path.split('?')[1]).get('tab')).filter(Boolean).sort())
      .toEqual(Object.keys(OLD_RUNTIME_TABS).sort())
  })

  it('keep what else the address carries (the window that opened the console)', () => {
    expect(landing('/familiars/runtime?tab=permissions&yui_opener_origin=http%3A%2F%2F127.0.0.1%3A48911'))
      .toBe(router.resolve({ path: '/settings', hash: '#permissions', query: { yui_opener_origin: 'http://127.0.0.1:48911' } }).fullPath)
    expect(landing('/familiars/mcp?yui_opener_origin=x')).toBe('/settings/advanced?yui_opener_origin=x#tools')
  })

  it('leave alone what the runtime page still holds, and any other page', () => {
    for (const path of ['/familiars/runtime', '/familiars/runtime?tab=plugins', '/familiars/runtime?tab=cron', '/familiars/runtime?tab=toString', '/plugins?tab=permissions', '/settings#storage']) {
      expect(landing(path), path).toBe(path)
    }
  })

  it('is asked on every navigation (also one that only changes the query)', async () => {
    await router.push('/familiars/runtime?tab=plugins')
    await router.push('/familiars/runtime?tab=channels')
    expect(router.currentRoute.value.fullPath).toBe('/settings/advanced#channels')
    await router.push('/familiars/mcp')
    expect(router.currentRoute.value.fullPath).toBe('/settings/advanced#tools')
  })
})

describe('the settings’ cards', () => {
  it('are each on one of the two pages', () => {
    expect(new Set([...COMMON_CARDS, ...ADVANCED_CARDS]).size).toBe(COMMON_CARDS.length + ADVANCED_CARDS.length)
    for (const id of COMMON_CARDS) expect(cardLocation(id)).toEqual({ path: '/settings', hash: `#${id}` })
    for (const id of ADVANCED_CARDS) expect(cardLocation(id)).toEqual({ path: '/settings/advanced', hash: `#${id}` })
  })
})
