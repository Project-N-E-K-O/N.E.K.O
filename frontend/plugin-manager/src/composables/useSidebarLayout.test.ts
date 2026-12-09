// @vitest-environment happy-dom

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import {
  SIDEBAR_LAYOUT_STORAGE_KEY,
  reconcileGroupOrder,
  reconcileHiddenChildren,
  reconcileHiddenGroups,
  useSidebarLayout,
  type SidebarNavGroupDef,
} from './useSidebarLayout'

const GROUPS: readonly SidebarNavGroupDef[] = [
  { id: '/', children: [] },
  { id: '/plugins', children: ['/plugins/_overview', '/plugins/_privacy', '/plugins/_forge'] },
  { id: '/knowledge', children: [] },
  { id: '/runs', children: [] },
]

describe('useSidebarLayout (grouped hierarchy)', () => {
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

  it('rejects child paths in groupOrder and reconciles stale/duplicate entries safely', () => {
    // Sub-items must never become top-level reorderable entries.
    expect(reconcileGroupOrder(['/plugins/_privacy', '/runs', '/unknown', '/runs', '/'], GROUPS)).toEqual([
      '/runs',
      '/',
      '/plugins',
      '/knowledge',
    ])
    expect(reconcileHiddenGroups(['/runs', '/plugins/_overview', '/runs'], ['/', '/plugins', '/knowledge', '/runs'])).toEqual([
      '/runs',
    ])
    // Hiding every top-level group is rejected so navigation is never empty.
    expect(reconcileHiddenGroups(['/', '/plugins', '/knowledge', '/runs'], ['/', '/plugins', '/knowledge', '/runs'])).toEqual([])
    expect(reconcileHiddenChildren(['/plugins/_forge', '/unknown', '/plugins'], GROUPS)).toEqual(['/plugins/_forge'])
  })

  it('moves parent groups atomically with children, toggles children in-place, preserves child state across parent hide/show, and persists', async () => {
    const layout = useSidebarLayout(GROUPS)
    expect(layout.isDefault.value).toBe(true)
    expect(layout.hiddenEntryCount.value).toBe(0)

    // Moving /plugins to top carries its 3 children in canonical order.
    layout.moveGroup('/plugins', '/')
    expect(layout.visibleFlatPaths.value).toEqual([
      '/plugins',
      '/plugins/_overview',
      '/plugins/_privacy',
      '/plugins/_forge',
      '/',
      '/knowledge',
      '/runs',
    ])

    // Keyboard nudge moves visible top-level group down by 1.
    layout.moveVisibleGroupBy('/plugins', 1)
    expect(layout.visibleGroups.value.map((g) => g.id)).toEqual(['/', '/plugins', '/knowledge', '/runs'])

    // Toggle a child off -> stays in visibleGroups[1].children marked hidden, omitted from visibleFlatPaths.
    layout.toggleChild('/plugins/_forge')
    expect(layout.visibleFlatPaths.value).not.toContain('/plugins/_forge')
    expect(layout.visibleGroups.value[1]!.children.find((c) => c.path === '/plugins/_forge')?.hidden).toBe(true)
    expect(layout.hiddenEntryCount.value).toBe(1)

    // Hide parent /plugins -> hides parent + all children (4 total entries hidden).
    expect(layout.hideGroup('/plugins')).toBe(true)
    expect(layout.visibleFlatPaths.value).toEqual(['/', '/knowledge', '/runs'])
    expect(layout.hiddenEntryCount.value).toBe(4)

    // Min-1 visible top-level group guard.
    expect(layout.hideGroup('/knowledge')).toBe(true)
    expect(layout.hideGroup('/runs')).toBe(true)
    expect(layout.hideGroup('/')).toBe(false)

    await nextTick()
    expect(store.has(SIDEBAR_LAYOUT_STORAGE_KEY)).toBe(true)

    // Reloading restores group order, hidden groups, and child preference.
    const reloaded = useSidebarLayout(GROUPS)
    expect(reloaded.hiddenGroupList.value.map((g) => g.id)).toEqual(['/plugins', '/knowledge', '/runs'])

    // Restoring /plugins preserves the previously hidden /plugins/_forge child preference.
    reloaded.showGroup('/plugins')
    expect(reloaded.visibleFlatPaths.value).toEqual(['/', '/plugins', '/plugins/_overview', '/plugins/_privacy'])
    expect(reloaded.visibleGroups.value[1]!.children.find((c) => c.path === '/plugins/_forge')?.hidden).toBe(true)

    // Restoring child in-place brings it back at its canonical slot.
    reloaded.toggleChild('/plugins/_forge')
    expect(reloaded.visibleFlatPaths.value).toEqual([
      '/',
      '/plugins',
      '/plugins/_overview',
      '/plugins/_privacy',
      '/plugins/_forge',
    ])

    reloaded.resetLayout()
    await nextTick()
    expect(reloaded.isDefault.value).toBe(true)
    expect(reloaded.hiddenEntryCount.value).toBe(0)
    expect(store.has(SIDEBAR_LAYOUT_STORAGE_KEY)).toBe(false)
  })

  it('degrades safely when localStorage throws or holds malformed JSON', async () => {
    store.set(SIDEBAR_LAYOUT_STORAGE_KEY, '{broken')
    expect(useSidebarLayout(GROUPS).visibleFlatPaths.value).toEqual([
      '/',
      '/plugins',
      '/plugins/_overview',
      '/plugins/_privacy',
      '/plugins/_forge',
      '/knowledge',
      '/runs',
    ])

    vi.stubGlobal('localStorage', {
      getItem: () => { throw new DOMException('Denied', 'SecurityError') },
      setItem: () => { throw new DOMException('Denied', 'SecurityError') },
      removeItem: () => { throw new DOMException('Denied', 'SecurityError') },
    })
    const layout = useSidebarLayout(GROUPS)
    expect(layout.hideGroup('/runs')).toBe(true)
    await nextTick()
    expect(layout.hiddenEntryCount.value).toBe(1)
    layout.resetLayout()
    await nextTick()
    expect(layout.isDefault.value).toBe(true)
  })
})
