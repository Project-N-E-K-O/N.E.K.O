import { computed, onBeforeUnmount, ref, watch, type Ref } from 'vue'

/**
 * Runtime coordination shared with Sidebar.vue without brittle DOM queries or
 * window-event ordering races before the sidebar mounts:
 *
 * 1. Guide reveal: ref-counted handles (`acquireSidebarGuideReveal`) so both
 *    local tutorials and pre-mount desktop takeover flows keep sidebar targets
 *    expanded even if START replays before Sidebar mounts, and always restore
 *    with exact 1:1 idempotent pairing.
 * 2. Config compact rail: owner-tracked signal (`useSidebarConfigCompactOwner`)
 *    mirroring `useWorkspaceFocusOwner` so PluginDetail's async `config` tab
 *    exits sidebar layout editing immediately when width <= 760px.
 */
const guideRevealCount = ref(0)
const configCompactOwner = ref<symbol | null>(null)

export const sidebarGuideRevealActive = computed(() => guideRevealCount.value > 0)
export const sidebarConfigCompactActive = computed(() => configCompactOwner.value !== null)

export function acquireSidebarGuideReveal(): () => void {
  let released = false
  guideRevealCount.value += 1
  return () => {
    if (released) return
    released = true
    guideRevealCount.value = Math.max(0, guideRevealCount.value - 1)
  }
}

export function useSidebarConfigCompactOwner(active: Ref<boolean>) {
  const token = Symbol('sidebar-config-compact')
  function release() {
    if (configCompactOwner.value === token) configCompactOwner.value = null
  }
  watch(active, (value) => {
    if (value) configCompactOwner.value = token
    else release()
  }, { immediate: true })
  onBeforeUnmount(release)
}
