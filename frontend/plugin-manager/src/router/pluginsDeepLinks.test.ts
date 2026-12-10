// @vitest-environment happy-dom
import { describe, expect, it } from 'vitest'
import type { RouteLocationNormalized, RouteRecordNormalized } from 'vue-router'
import router from '@/router'
import { placeOf } from '@/components/layout/consoleNav'

/**
 * The addresses other places lead to keep working after the plugins' Installed and Market tabs
 * were redone: the main program's links (agent_router's `page=`, the HUD, the chat's cards,
 * `neko:navigate_power`), the console's own links, and old bookmarks.
 */

const named = (path: string) => router.resolve(path).name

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
    const record = router.getRoutes().find((entry: RouteRecordNormalized) => entry.name === 'PluginList')!
    const guard = record.beforeEnter as (to: Partial<RouteLocationNormalized>) => unknown
    expect(guard({ path: '/plugins', query: { tab: 'packages', from: 'guide' } })).toEqual({ path: '/packages', query: { from: 'guide' } })
    expect(guard({ path: '/plugins', query: {} })).toBe(true)
    expect(guard({ path: '/plugins', query: { tab: 'other' } })).toBe(true)
  })
})
