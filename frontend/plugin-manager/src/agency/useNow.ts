/** What time it is, in seconds, moving on once a second while anybody looks: one clock for the whole window. */
import { onBeforeUnmount, onMounted, readonly, ref } from 'vue'

const now = ref(Date.now() / 1000)
let watching = 0
let ticking: ReturnType<typeof setInterval> | null = null
const tick = () => { if (!document.hidden) now.value = Date.now() / 1000 }

export function useNow() {
  onMounted(() => {
    watching += 1
    tick()
    ticking ??= setInterval(tick, 1000)
  })
  onBeforeUnmount(() => {
    watching -= 1
    if (watching || !ticking) return
    clearInterval(ticking)
    ticking = null
  })
  return readonly(now)
}
