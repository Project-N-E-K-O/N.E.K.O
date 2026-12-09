import { onBeforeUnmount, ref, watch } from 'vue'
import type { Ref } from 'vue'
import type { TimelineEntry } from '@/api/console'
import { newLandingCues } from './activity'

/** One-shot presentation feedback shared by the territory and list; never a business state. */
export function useDeliveryCues(entries: Ref<TimelineEntry[]>, active: () => boolean) {
  const cues = ref<Record<string, string>>({})
  const timers = new Map<string, ReturnType<typeof setTimeout>>()
  function clear() {
    for (const timer of timers.values()) clearTimeout(timer)
    timers.clear()
    cues.value = {}
  }
  watch(
    entries,
    (current, previous) => {
      // Cold history and the first successful read after a failure are deliberately silent.
      if (!active()) return
      const fresh = newLandingCues(previous, current)
      if (!fresh.size) return
      cues.value = { ...cues.value, ...Object.fromEntries(fresh) }
      for (const [id, cue] of fresh) {
        clearTimeout(timers.get(id))
        timers.set(
          id,
          setTimeout(() => {
            if (cues.value[id] === cue) delete cues.value[id]
            timers.delete(id)
          }, 2200)
        )
      }
    },
    { flush: 'sync' }
  )
  watch(active, (enabled) => {
    if (!enabled) clear()
  })
  onBeforeUnmount(clear)
  return cues
}
