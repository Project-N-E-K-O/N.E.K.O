import { onBeforeUnmount, onMounted } from 'vue'

/** Does something once, when an element is scrolled to (at once where that cannot be told). */
export function useWhenSeen(target: () => Element | null, act: () => void) {
  let watcher: IntersectionObserver | null = null
  onMounted(() => {
    const element = target()
    if (!element || typeof IntersectionObserver === 'undefined') {
      act()
      return
    }
    watcher = new IntersectionObserver((entries) => {
      if (!entries.some((entry) => entry.isIntersecting)) return
      watcher?.disconnect()
      act()
    })
    watcher.observe(element)
  })
  onBeforeUnmount(() => watcher?.disconnect())
}
