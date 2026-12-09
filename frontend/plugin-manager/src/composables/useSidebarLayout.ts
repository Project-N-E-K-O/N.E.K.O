import { computed, ref, watch } from 'vue'

export const SIDEBAR_LAYOUT_STORAGE_KEY = 'neko-sidebar-layout-v2'

export interface SidebarNavGroupDef {
  readonly id: string
  readonly children: readonly string[]
}

interface StoredSidebarLayout {
  groupOrder?: unknown
  moreGroups?: unknown
  expandedGroups?: unknown
}

function readStoredLayout(): {
  groupOrder: string[]
  moreGroups: string[]
  expandedGroups: Record<string, boolean>
} {
  try {
    const raw = localStorage.getItem(SIDEBAR_LAYOUT_STORAGE_KEY)
    if (!raw) return { groupOrder: [], moreGroups: [], expandedGroups: {} }
    const parsed = JSON.parse(raw) as StoredSidebarLayout
    const asStrings = (value: unknown) =>
      Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
    const expandedGroups: Record<string, boolean> = {}
    if (parsed?.expandedGroups && typeof parsed.expandedGroups === 'object' && !Array.isArray(parsed.expandedGroups)) {
      for (const [key, val] of Object.entries(parsed.expandedGroups as Record<string, unknown>)) {
        if (typeof val === 'boolean') expandedGroups[key] = val
      }
    }
    return {
      groupOrder: asStrings(parsed?.groupOrder),
      moreGroups: asStrings(parsed?.moreGroups),
      expandedGroups,
    }
  } catch {
    return { groupOrder: [], moreGroups: [], expandedGroups: {} }
  }
}

function writeStoredLayout(
  groupOrder: string[],
  moreGroups: string[],
  expandedGroups: Record<string, boolean>,
  isDefaultLayout: boolean,
): void {
  try {
    if (isDefaultLayout && Object.keys(expandedGroups).length === 0) {
      localStorage.removeItem(SIDEBAR_LAYOUT_STORAGE_KEY)
      return
    }
    localStorage.setItem(
      SIDEBAR_LAYOUT_STORAGE_KEY,
      JSON.stringify({ groupOrder, moreGroups, expandedGroups }),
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

export function reconcileMoreGroups(
  storedMore: readonly string[],
  groupIds: readonly string[],
): string[] {
  const valid = new Set(groupIds)
  const unique = Array.from(new Set(storedMore.filter((id) => valid.has(id))))
  // Always keep at least one primary top-level module outside "More".
  if (unique.length >= groupIds.length) return []
  return unique
}

export function reconcileExpandedGroups(
  storedExpanded: Readonly<Record<string, boolean>>,
  groups: readonly SidebarNavGroupDef[],
): Record<string, boolean> {
  const expandable = new Set(groups.filter((g) => g.children.length > 0).map((g) => g.id))
  const next: Record<string, boolean> = {}
  for (const [id, value] of Object.entries(storedExpanded)) {
    if (expandable.has(id) && typeof value === 'boolean') next[id] = value
  }
  return next
}

export function useSidebarLayout(groups: readonly SidebarNavGroupDef[]) {
  const defaultGroupIds = groups.map((group) => group.id)
  const groupById = new Map(groups.map((group) => [group.id, group]))
  const expandableIds = new Set(groups.filter((group) => group.children.length > 0).map((group) => group.id))

  const initial = readStoredLayout()
  const groupOrder = ref<string[]>(reconcileGroupOrder(initial.groupOrder, groups))
  const moreGroups = ref<string[]>(reconcileMoreGroups(initial.moreGroups, groupOrder.value))
  const expandedGroups = ref<Record<string, boolean>>(reconcileExpandedGroups(initial.expandedGroups, groups))

  const moreGroupSet = computed(() => new Set(moreGroups.value))

  const primaryGroupList = computed<SidebarNavGroupDef[]>(() =>
    groupOrder.value
      .filter((id) => !moreGroupSet.value.has(id))
      .map((id) => groupById.get(id)!),
  )

  const moreGroupList = computed<SidebarNavGroupDef[]>(() =>
    groupOrder.value
      .filter((id) => moreGroupSet.value.has(id))
      .map((id) => groupById.get(id)!),
  )

  const isDefault = computed(
    () =>
      moreGroups.value.length === 0 &&
      Object.keys(expandedGroups.value).length === 0 &&
      groupOrder.value.length === defaultGroupIds.length &&
      groupOrder.value.every((id, idx) => id === defaultGroupIds[idx]),
  )

  watch([groupOrder, moreGroups, expandedGroups], () => {
    writeStoredLayout(groupOrder.value, moreGroups.value, expandedGroups.value, isDefault.value)
  }, { deep: true })

  function moveToMore(groupId: string): boolean {
    if (moreGroupSet.value.has(groupId) || primaryGroupList.value.length <= 1) return false
    if (!groupById.has(groupId)) return false
    moreGroups.value = [...moreGroups.value, groupId]
    return true
  }

  function moveToMain(groupId: string): void {
    if (!moreGroupSet.value.has(groupId)) return
    moreGroups.value = moreGroups.value.filter((id) => id !== groupId)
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

  function movePrimaryGroupBy(groupId: string, delta: -1 | 1): void {
    const primaryIds = primaryGroupList.value.map((group) => group.id)
    const currentIndex = primaryIds.indexOf(groupId)
    const targetIndex = currentIndex + delta
    if (currentIndex < 0 || targetIndex < 0 || targetIndex >= primaryIds.length) return
    const targetId = primaryIds[targetIndex]
    if (targetId) moveGroup(groupId, targetId)
  }

  function setGroupExpanded(groupId: string, expanded: boolean): void {
    if (!expandableIds.has(groupId)) return
    expandedGroups.value = { ...expandedGroups.value, [groupId]: expanded }
  }

  function clearGroupExpandedOverride(groupId: string): void {
    if (!(groupId in expandedGroups.value)) return
    const next = { ...expandedGroups.value }
    delete next[groupId]
    expandedGroups.value = next
  }

  function resetLayout(): void {
    groupOrder.value = [...defaultGroupIds]
    moreGroups.value = []
    expandedGroups.value = {}
  }

  return {
    groupOrder,
    moreGroups,
    expandedGroups,
    primaryGroupList,
    moreGroupList,
    isDefault,
    moveToMore,
    moveToMain,
    moveGroup,
    movePrimaryGroupBy,
    setGroupExpanded,
    clearGroupExpandedOverride,
    resetLayout,
  }
}
