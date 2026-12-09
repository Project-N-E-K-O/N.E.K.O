// @vitest-environment happy-dom

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import {
  SIDEBAR_LAYOUT_STORAGE_KEY,
  reconcileExpandedGroups,
  reconcileGroupOrder,
  reconcileMoreGroups,
  useSidebarLayout,
  type SidebarNavGroupDef,
} from './useSidebarLayout'

const GROUPS: readonly SidebarNavGroupDef[] = [
  { id: '/', children: [] },
  { id: '/plugins', children: ['/plugins/_overview', '/plugins/_privacy', '/plugins/_forge'] },
  { id: '/knowledge', children: [] },
  { id: '/runs', children: [] },
]

describe('useSidebarLayout (Option B: top-level order + More group + tree expansion)', () => {
  let store: Map<string, string>

  beforeEach(() => {
    store = new Map()
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => store.set(key, value),
      removeItem: (key: string) => store.delete(key),
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('reconciles groupOrder, moreGroups (with min-one guard), and expandedGroups cleanly', () => {
    // Sub-items must never enter top-level order or moreGroups.
    expect(reconcileGroupOrder(['/plugins/_privacy', '/runs', '/unknown', '/runs', '/'], GROUPS)).toEqual([
      '/runs',
      '/',
      '/plugins',
      '/knowledge',
    ])
    expect(reconcileMoreGroups(['/runs', '/plugins/_overview', '/runs'], ['/', '/plugins', '/knowledge', '/runs'])).toEqual([
      '/runs',
    ])
    expect(reconcileMoreGroups(['/', '/plugins', '/knowledge', '/runs'], ['/', '/plugins', '/knowledge', '/runs'])).toEqual([])
    expect(reconcileExpandedGroups({ '/plugins': true, '/': true, '/unknown': false }, GROUPS)).toEqual({
      '/plugins': true,
    })
  })

  it('reorders top-level groups, tucks/restores via More, persists expanded preferences, and resets', async () => {
    const layout = useSidebarLayout(GROUPS)
    expect(layout.isDefault.value).toBe(true)

    layout.moveGroup('/plugins', '/')
    expect(layout.primaryGroupList.value.map((g) => g.id)).toEqual(['/plugins', '/', '/knowledge', '/runs'])
    expect(layout.isDefault.value).toBe(false)

    layout.movePrimaryGroupBy('/plugins', 1)
    expect(layout.primaryGroupList.value.map((g) => g.id)).toEqual(['/', '/plugins', '/knowledge', '/runs'])
    expect(layout.isDefault.value).toBe(true)

    // Manual submenu expand/collapse overrides alone mark the layout non-default so Reset stays enabled.
    layout.setGroupExpanded('/plugins', true)
    expect(layout.expandedGroups.value['/plugins']).toBe(true)
    expect(layout.isDefault.value).toBe(false)

    expect(layout.moveToMore('/knowledge')).toBe(true)
    expect(layout.moveToMore('/runs')).toBe(true)
    expect(layout.moveToMore('/plugins')).toBe(true)
    // Last primary module cannot be moved into More.
    expect(layout.moveToMore('/')).toBe(false)
    expect(layout.primaryGroupList.value.map((g) => g.id)).toEqual(['/'])
    expect(layout.moreGroupList.value.map((g) => g.id)).toEqual(['/plugins', '/knowledge', '/runs'])

    await nextTick()
    expect(store.has(SIDEBAR_LAYOUT_STORAGE_KEY)).toBe(true)

    // Reloading restores order, More modules, and submenu expanded preference.
    const reloaded = useSidebarLayout(GROUPS)
    expect(reloaded.primaryGroupList.value.map((g) => g.id)).toEqual(['/'])
    expect(reloaded.moreGroupList.value.map((g) => g.id)).toEqual(['/plugins', '/knowledge', '/runs'])
    expect(reloaded.expandedGroups.value['/plugins']).toBe(true)

    reloaded.moveToMain('/plugins')
    expect(reloaded.primaryGroupList.value.map((g) => g.id)).toEqual(['/', '/plugins'])

    reloaded.clearGroupExpandedOverride('/plugins')
    expect('/plugins' in reloaded.expandedGroups.value).toBe(false)

    reloaded.resetLayout()
    await nextTick()
    expect(reloaded.isDefault.value).toBe(true)
    expect(reloaded.moreGroupList.value).toEqual([])
    expect(store.has(SIDEBAR_LAYOUT_STORAGE_KEY)).toBe(false)
  })

  it('degrades safely when localStorage throws or holds malformed JSON', async () => {
    store.set(SIDEBAR_LAYOUT_STORAGE_KEY, '{broken')
    expect(useSidebarLayout(GROUPS).primaryGroupList.value.map((g) => g.id)).toEqual([
      '/',
      '/plugins',
      '/knowledge',
      '/runs',
    ])

    vi.stubGlobal('localStorage', {
      getItem: () => { throw new DOMException('Denied', 'SecurityError') },
      setItem: () => { throw new DOMException('Denied', 'SecurityError') },
      removeItem: () => { throw new DOMException('Denied', 'SecurityError') },
    })
    const layout = useSidebarLayout(GROUPS)
    expect(layout.moveToMore('/runs')).toBe(true)
    await nextTick()
    expect(layout.moreGroupList.value.map((g) => g.id)).toEqual(['/runs'])
    layout.resetLayout()
    await nextTick()
    expect(layout.isDefault.value).toBe(true)
  })
})
