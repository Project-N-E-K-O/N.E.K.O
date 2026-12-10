// @vitest-environment happy-dom
import { describe, expect, it, vi } from 'vitest'
import router, { packagesRedirect } from '@/router'
import { placeOf } from '@/components/layout/consoleNav'

/**
 * The addresses other places lead to keep working after the plugins' Installed and Market tabs
 * were redone: the main program's links (agent_router's `page=`, the HUD, the chat's cards,
 * `neko:navigate_power`), the console's own links, and old bookmarks.
 */

const named = (path: string) => router.resolve(path).name

// Navigating for real loads the pages on the way: empty ones here, so only the router's own guards
// run (the real pages took seconds to load under a full run).
vi.mock('@/components/layout/AppLayout.vue', () => ({ default: { render: () => null } }))
vi.mock('@/views/PluginList.vue', () => ({ default: { render: () => null } }))
vi.mock('@/views/PackageManager.vue', () => ({ default: { render: () => null } }))
vi.mock('@/i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/i18n')>()),
  ensurePluginConsentMessages: async () => undefined,
}))

describe('addresses into the plugins and the pages around them', () => {
  it.each([
    ['/plugins', 'PluginList', 'installed'],
    ['/market', 'MarketBrowse', 'market'],
    ['/plugins/_privacy', 'PrivacyOverview', 'privacy'],
  ])('%s is a tab of the plugins', (path, name, tab) => {
    const route = router.resolve(path)
    expect(route.name).toBe(name)
    expect(placeOf(route)).toEqual({ section: 'plugins', tab })
  })

  it.each([
    '/plugins/demo', '/plugins/demo?tab=config', '/plugins/demo?tab=logs', '/plugins/demo?tab=panel',
    '/plugins/demo?tab=guide', '/plugins/demo?tab=ui', '/plugins/a%20b',
  ])('%s opens the plugin’s own page (card, its menu, the "diagnose" link)', (path) => {
    expect(named(path)).toBe('PluginDetail')
  })

  it.each([
    ['/model-api?plugin_id=demo&slot_id=s&tab=usage', 'ModelApi'],
    ['/knowledge', 'KnowledgeManager'],
    ['/familiars/commissions/c1?tab=trace', 'CommissionDetail'],
    ['/familiars/space?project=p&familiar=f&tab=activity', 'FamiliarSpace'],
    ['/logs/demo', 'Logs'],
    ['/workbench/feedback', 'MarketFeedback'],
    ['/adapter/demo/ui', 'AdapterUI'],
    ['/packages', 'PackageManager'],
  ])('%s still lands where it did', (path, name) => {
    expect(named(path)).toBe(name)
  })

  it('/workbench still leads to the plugin forge, with its project', () => {
    const route = router.resolve('/workbench?project=p')
    const redirect = route.matched.at(-1)!.redirect as (to: typeof route) => { path: string; query: unknown }
    const target = redirect(route)
    expect(target).toEqual({ path: '/plugins/_forge', query: { project: 'p' } })
    expect(named(target.path)).toBe('PluginAuthoring')
  })

  it('/plugins?tab=packages (the old list’s packaging drawer) goes to the packaging page, other words kept', () => {
    expect(packagesRedirect(router.resolve('/plugins?tab=packages&from=guide'))).toEqual({ path: '/packages', query: { from: 'guide' } })
    expect(packagesRedirect(router.resolve('/plugins'))).toBe(true)
    expect(packagesRedirect(router.resolve('/plugins?tab=other'))).toBe(true)
    expect(packagesRedirect(router.resolve('/plugins/demo?tab=packages'))).toBe(true)
  })

  it('goes there too when only the query changes while the list is open', async () => {
    await router.push('/plugins')
    await router.push('/plugins?tab=packages')
    expect(router.currentRoute.value.path).toBe('/packages')
  })
})
