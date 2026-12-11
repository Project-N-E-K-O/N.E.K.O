// @vitest-environment happy-dom
import { describe, expect, it } from 'vitest'
import router from '@/router'
import { SECTIONS, pageKeyOf, placeOf } from './consoleNav'

const at = (path: string) => placeOf(router.resolve(path))

describe('where each page of the console sits', () => {
  it('keeps every path it had, each under one entry of the sidebar', () => {
    // Paths links from the main program and from other pages point at (none of them changed).
    const expected: Record<string, [string | null, string | null]> = {
      '/': ['familiars', 'now'],
      '/familiars/commissions': ['familiars', 'commissions'],
      '/familiars/runtime?tab=cron': ['familiars', 'cron'],
      '/familiars/space': ['familiars', 'rules'],
      '/familiars/space?project=Ledger&familiar=s1&tab=rules': ['familiars', 'rules'],
      '/familiars/commissions/c1?tab=trace': ['familiars', null],
      '/plugins': ['plugins', 'installed'],
      '/plugins?tab=packages': ['plugins', 'installed'],
      '/market': ['plugins', 'market'],
      '/plugins/_privacy': ['plugins', 'privacy'],
      '/plugins/demo?tab=config': ['plugins', null],
      '/knowledge': ['knowledge', 'overview'],
      '/knowledge?v=7&yui_opener_origin=http%3A%2F%2F127.0.0.1': ['knowledge', 'overview'],
      '/knowledge?tab=entries': ['knowledge', 'entries'],
      '/knowledge?tab=packs': ['knowledge', 'packs'],
      '/knowledge?tab=unheard-of': ['knowledge', 'overview'],
      '/knowledge/diagnostics': ['knowledge', null],
      '/familiars/runtime?tab=builtin': ['settings', 'builtin'],
      '/familiars/runtime?tab=permissions': ['settings', 'permissions'],
      '/familiars/runtime?tab=roles': ['settings', 'roles'],
      '/familiars/runtime?tab=window': ['settings', 'window'],
      '/familiars/runtime?tab=channels': ['settings', 'channels'],
      '/familiars/runtime?tab=places': ['settings', 'places'],
      '/familiars/runtime?tab=settings': ['settings', 'settings'],
      '/familiars/mcp': ['settings', 'mcp'],
      // The runtime itself and its plugins are the developer center's ("second runtime").
      '/familiars/runtime': ['developer', null],
      '/familiars/runtime?tab=plugins': ['developer', null],
      '/dev': ['developer', 'developer'],
      '/dev/plugin/demo?tab=logs': ['developer', null],
      '/plugins/_overview': ['developer', null],
      '/plugins/_forge': ['developer', null],
      '/runs': ['developer', null],
      '/logs/_server': ['developer', null],
      '/logs/demo': ['developer', null],
      '/packages': ['developer', null],
      '/model-api?plugin_id=demo&slot_id=a&tab=usage': ['developer', null],
      '/workbench/feedback': ['developer', null],
      '/adapter/adapter%23demo/ui': ['developer', null],
    }
    for (const [path, [section, tab]] of Object.entries(expected)) {
      expect(router.resolve(path).matched.length, path).toBeGreaterThan(0)
      expect(at(path), path).toEqual({ section, tab })
    }
  })

  it('still sends the old forge address to the forge', () => {
    const forge = router.resolve('/workbench?project=demo')
    expect(router.resolve(forge).path).not.toBe('/')
    expect(router.getRoutes().some((route) => route.path === '/workbench')).toBe(true)
  })

  it('has every tab of every entry lead back to that tab', () => {
    for (const section of SECTIONS) {
      for (const tab of section.tabs) {
        expect(at(tab.to), tab.to).toEqual({ section: section.id, tab: tab.id })
      }
      expect(at(section.to).section, section.to).toBe(section.id)
    }
  })

  it('gives every page a known entry (a new route without one shows no head and lights no entry)', () => {
    for (const route of router.getRoutes()) {
      if (!route.name || route.redirect) continue
      if (route.path === '/') continue // the shell itself
      expect(['familiars', 'plugins', 'knowledge', 'settings', 'developer'], String(route.name)).toContain(route.meta.section)
    }
  })

  it('swaps whole pages between entries and between pages opened from them, not between the tabs of one', () => {
    expect(pageKeyOf(router.resolve('/familiars/runtime?tab=builtin'))).toBe(pageKeyOf(router.resolve('/familiars/mcp')))
    expect(pageKeyOf(router.resolve('/'))).toBe(pageKeyOf(router.resolve('/familiars/runtime?tab=cron')))
    expect(pageKeyOf(router.resolve('/familiars/runtime?tab=cron'))).not.toBe(pageKeyOf(router.resolve('/familiars/runtime?tab=builtin')))
    expect(pageKeyOf(router.resolve('/plugins'))).not.toBe(pageKeyOf(router.resolve('/plugins/demo')))
    expect(pageKeyOf(router.resolve('/plugins/demo'))).not.toBe(pageKeyOf(router.resolve('/plugins/other')))
    expect(pageKeyOf(router.resolve('/plugins/demo?tab=config'))).toBe(pageKeyOf(router.resolve('/plugins/demo?tab=logs')))
    expect(pageKeyOf(router.resolve('/knowledge'))).toBe(pageKeyOf(router.resolve('/knowledge?tab=packs')))
    expect(pageKeyOf(router.resolve('/knowledge'))).not.toBe(pageKeyOf(router.resolve('/knowledge/diagnostics')))
    expect(pageKeyOf(router.resolve('/dev'))).not.toBe(pageKeyOf(router.resolve('/runs')))
  })
})
