import { onBeforeUnmount, ref, watch } from 'vue'
import type { Ref } from 'vue'
import type { TimelineEntry } from '@/api/console'
import { newLandingCues } from './activity'

/** One-shot presentation feedback shared by the territory and list; never a business state. */
export function useDeliveryCues(entries: Ref<TimelineEntry[]>, active: () => boolean, historicalThrough: () => string | null) {
  const cues = ref<Record<string, string>>({})
  const enabled = () => active() && historicalThrough() !== null
  const timers = new Map<string, ReturnType<typeof setTimeout>>()
  function clear() {
    for (const timer of timers.values()) clearTimeout(timer)
    timers.clear()
    cues.value = {}
  }
  watch(
    entries,
    (current, previous) => {
      // Cold history is silent; later recovery increments can still celebrate recent deliveries.
      const baseline = historicalThrough()
      if (!active() || baseline === null) return
      const fresh = newLandingCues(previous, current, baseline)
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
  watch(enabled, (on) => {
    if (!on) clear()
  })
  onBeforeUnmount(clear)
  return cues
}
