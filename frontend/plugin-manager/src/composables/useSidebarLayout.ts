import { computed, ref, watch } from 'vue'

export const SIDEBAR_LAYOUT_STORAGE_KEY = 'neko-sidebar-layout-v2'

export interface SidebarNavGroupDef {
  readonly id: string
  readonly children: readonly string[]
}

export interface SidebarLayoutGroupView {
  readonly id: string
  readonly children: readonly { path: string; hidden: boolean }[]
}

interface StoredSidebarLayout {
  groupOrder?: unknown
  hiddenGroups?: unknown
  hiddenChildren?: unknown
}

function readStoredLayout(): { groupOrder: string[]; hiddenGroups: string[]; hiddenChildren: string[] } {
  try {
    const raw = localStorage.getItem(SIDEBAR_LAYOUT_STORAGE_KEY)
    if (!raw) return { groupOrder: [], hiddenGroups: [], hiddenChildren: [] }
    const parsed = JSON.parse(raw) as StoredSidebarLayout
    const asStrings = (value: unknown) =>
      Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
    return {
      groupOrder: asStrings(parsed?.groupOrder),
      hiddenGroups: asStrings(parsed?.hiddenGroups),
      hiddenChildren: asStrings(parsed?.hiddenChildren),
    }
  } catch {
    return { groupOrder: [], hiddenGroups: [], hiddenChildren: [] }
  }
}

function writeStoredLayout(
  groupOrder: string[],
  hiddenGroups: string[],
  hiddenChildren: string[],
  isDefault: boolean,
): void {
  try {
    if (isDefault) {
      localStorage.removeItem(SIDEBAR_LAYOUT_STORAGE_KEY)
      return
    }
    localStorage.setItem(
      SIDEBAR_LAYOUT_STORAGE_KEY,
      JSON.stringify({ groupOrder, hiddenGroups, hiddenChildren }),
    )
  } catch {
    // Embedded/restricted panels still allow in-session customization.
  }
}

export function reconcileGroupOrder(
  storedOrder: readonly string[],
  groups: readonly SidebarNavGroupDef[],
): string[] {
  const defaultIds = groups.map((group) => group.id)
  const valid = new Set(defaultIds)
  const seen = new Set<string>()
  const next: string[] = []
  for (const id of storedOrder) {
    if (valid.has(id) && !seen.has(id)) {
      seen.add(id)
      next.push(id)
    }
  }
  for (const id of defaultIds) {
    if (!seen.has(id)) {
      seen.add(id)
      next.push(id)
    }
  }
  return next
}

export function reconcileHiddenGroups(
  storedHidden: readonly string[],
  groupIds: readonly string[],
): string[] {
  const valid = new Set(groupIds)
  const unique = Array.from(new Set(storedHidden.filter((id) => valid.has(id))))
  // Never trap the user with zero visible top-level modules.
  if (unique.length >= groupIds.length) return []
  return unique
}

export function reconcileHiddenChildren(
  storedHidden: readonly string[],
  groups: readonly SidebarNavGroupDef[],
): string[] {
  const valid = new Set(groups.flatMap((group) => group.children))
  return Array.from(new Set(storedHidden.filter((path) => valid.has(path))))
}

export function useSidebarLayout(groups: readonly SidebarNavGroupDef[]) {
  const defaultGroupIds = groups.map((group) => group.id)
  const groupById = new Map(groups.map((group) => [group.id, group]))
  const validChildSet = new Set(groups.flatMap((group) => group.children))
  const totalNavCount = groups.reduce((acc, group) => acc + 1 + group.children.length, 0)

  const initial = readStoredLayout()
  const groupOrder = ref<string[]>(reconcileGroupOrder(initial.groupOrder, groups))
  const hiddenGroups = ref<string[]>(reconcileHiddenGroups(initial.hiddenGroups, groupOrder.value))
  const hiddenChildren = ref<string[]>(reconcileHiddenChildren(initial.hiddenChildren, groups))

  const hiddenGroupSet = computed(() => new Set(hiddenGroups.value))
  const hiddenChildSet = computed(() => new Set(hiddenChildren.value))

  const visibleGroups = computed<SidebarLayoutGroupView[]>(() =>
    groupOrder.value
      .filter((id) => !hiddenGroupSet.value.has(id))
      .map((id) => {
        const group = groupById.get(id)!
        return {
          id,
          children: group.children.map((path) => ({
            path,
            hidden: hiddenChildSet.value.has(path),
          })),
        }
      }),
  )

  const hiddenGroupList = computed<SidebarLayoutGroupView[]>(() =>
    groupOrder.value
      .filter((id) => hiddenGroupSet.value.has(id))
      .map((id) => {
        const group = groupById.get(id)!
        return {
          id,
          children: group.children.map((path) => ({
            path,
            hidden: hiddenChildSet.value.has(path),
          })),
        }
      }),
  )

  const visibleFlatPaths = computed<string[]>(() => {
    const paths: string[] = []
    for (const group of visibleGroups.value) {
      paths.push(group.id)
      for (const child of group.children) {
        if (!child.hidden) paths.push(child.path)
      }
    }
    return paths
  })

  const hiddenEntryCount = computed(() => Math.max(0, totalNavCount - visibleFlatPaths.value.length))

  const isDefault = computed(
    () =>
      hiddenGroups.value.length === 0 &&
      hiddenChildren.value.length === 0 &&
      groupOrder.value.length === defaultGroupIds.length &&
      groupOrder.value.every((id, idx) => id === defaultGroupIds[idx]),
  )

  watch([groupOrder, hiddenGroups, hiddenChildren], () => {
    writeStoredLayout(groupOrder.value, hiddenGroups.value, hiddenChildren.value, isDefault.value)
  })

  function hideGroup(groupId: string): boolean {
    if (hiddenGroupSet.value.has(groupId) || visibleGroups.value.length <= 1) return false
    if (!groupById.has(groupId)) return false
    hiddenGroups.value = [...hiddenGroups.value, groupId]
    return true
  }

  function showGroup(groupId: string): void {
    if (!hiddenGroupSet.value.has(groupId)) return
    hiddenGroups.value = hiddenGroups.value.filter((id) => id !== groupId)
  }

  function hideChild(childPath: string): boolean {
    if (!validChildSet.has(childPath) || hiddenChildSet.value.has(childPath)) return false
    hiddenChildren.value = [...hiddenChildren.value, childPath]
    return true
  }

  function showChild(childPath: string): void {
    if (!hiddenChildSet.value.has(childPath)) return
    hiddenChildren.value = hiddenChildren.value.filter((path) => path !== childPath)
  }

  function toggleChild(childPath: string): void {
    if (hiddenChildSet.value.has(childPath)) showChild(childPath)
    else hideChild(childPath)
  }

  function moveGroup(fromId: string, toId: string): void {
    if (fromId === toId) return
    const next = [...groupOrder.value]
    const fromIndex = next.indexOf(fromId)
    const toIndex = next.indexOf(toId)
    if (fromIndex < 0 || toIndex < 0) return
    const [moved] = next.splice(fromIndex, 1)
    if (!moved) return
    next.splice(toIndex, 0, moved)
    groupOrder.value = next
  }

  function moveVisibleGroupBy(groupId: string, delta: -1 | 1): void {
    const visibleIds = visibleGroups.value.map((group) => group.id)
    const currentIndex = visibleIds.indexOf(groupId)
    const targetIndex = currentIndex + delta
    if (currentIndex < 0 || targetIndex < 0 || targetIndex >= visibleIds.length) return
    const targetId = visibleIds[targetIndex]
    if (targetId) moveGroup(groupId, targetId)
  }

  function resetLayout(): void {
    groupOrder.value = [...defaultGroupIds]
    hiddenGroups.value = []
    hiddenChildren.value = []
  }

  return {
    groupOrder,
    hiddenGroups,
    hiddenChildren,
    visibleGroups,
    hiddenGroupList,
    visibleFlatPaths,
    hiddenEntryCount,
    isDefault,
    hideGroup,
    showGroup,
    hideChild,
    showChild,
    toggleChild,
    moveGroup,
    moveVisibleGroupBy,
    resetLayout,
  }
}
