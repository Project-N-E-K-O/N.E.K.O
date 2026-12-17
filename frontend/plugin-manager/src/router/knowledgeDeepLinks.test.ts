// @vitest-environment happy-dom
import { describe, expect, it } from 'vitest'
import router from '@/router'
import { placeOf } from '@/components/layout/consoleNav'

/**
 * Addresses that lead to the knowledge base. Only `/knowledge` ever existed: the main program opens
 * it (`GET /api/agent/user_plugin/dashboard?page=knowledge`, main_routers/agent_router.py), adding
 * `v` and `yui_opener_origin`, and the desktop app goes through that. Its tabs have addresses since
 * they moved to the head's row of tabs.
 */
describe('addresses into the knowledge base', () => {
  it.each([
    ['/knowledge', 'overview'],
    ['/knowledge?v=20261211', 'overview'],
    ['/knowledge?v=1&yui_opener_origin=http%3A%2F%2F127.0.0.1%3A48911', 'overview'],
    ['/knowledge?tab=', 'overview'],
    ['/knowledge?tab=entries', 'entries'],
    ['/knowledge?tab=packs', 'packs'],
  ])('%s opens the page on its %s tab', (path, tab) => {
    const route = router.resolve(path)
    expect(route.name).toBe('KnowledgeManager')
    expect(placeOf(route)).toEqual({ section: 'knowledge', tab })
  })

  it('keeps the diagnostics under the same entry until the developer center takes them', () => {
    const route = router.resolve('/knowledge/diagnostics')
    expect(route.name).toBe('KnowledgeDiagnostics')
    expect(placeOf(route)).toEqual({ section: 'knowledge', tab: null })
  })
})
