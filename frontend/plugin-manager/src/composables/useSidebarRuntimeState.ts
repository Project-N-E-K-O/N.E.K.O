import { computed, ref } from 'vue'

/**
 * Lets a guide keep the sidebar's entries named while it points at them, without brittle DOM
 * queries or window-event ordering races before the sidebar mounts: ref-counted handles
 * (`acquireSidebarGuideReveal`) so both local tutorials and pre-mount desktop takeover flows keep
 * the names shown even if START replays before Sidebar mounts, and always restore with exact 1:1
 * idempotent pairing.
 */
const guideRevealCount = ref(0)

export const sidebarGuideRevealActive = computed(() => guideRevealCount.value > 0)

export function acquireSidebarGuideReveal(): () => void {
  let released = false
  guideRevealCount.value += 1
  return () => {
    if (released) return
    released = true
    guideRevealCount.value = Math.max(0, guideRevealCount.value - 1)
  }
}
