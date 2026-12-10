/**
 * The groups' places as the host keeps them (`persist.ts` for the keys and values): read once,
 * sent when the user moved a group, cleared when the user tidies.
 *
 * Kept for as long as the page is open, across visits of the home page: coming back starts from
 * what was left, whatever the host has answered by then. A change is sent a moment later
 * (several moves become one request), one request after the other, only the keys that changed
 * (`merge`), so what another window sent for other groups stays. What was not taken is sent again
 * on the next tick or once the network is back; what was changed here and not yet taken wins
 * over what the host answers meanwhile.
 */
import { ref, shallowRef } from 'vue'
import { getColonyLayout, saveColonyLayout } from '@/api/console'
import type { Pt } from './arrange'
import { placesOf } from './persist'

const SEND_AFTER_MS = 400

/** What the host is taken to hold, with what was changed here on top. */
const known = shallowRef<Record<string, Pt>>({})
/** Whether the host was read once. */
const loaded = ref(false)
/** Whether something changed here is not taken yet. */
const dirty = ref(false)
const pending = new Map<string, Pt | null>()
let chain: Promise<unknown> = Promise.resolve()
let timer: ReturnType<typeof setTimeout> | null = null
let reading: Promise<void> | null = null

function overlay(base: Record<string, Pt>): Record<string, Pt> {
  const next = { ...base }
  pending.forEach((value, key) => {
    if (value) next[key] = value
    else delete next[key]
  })
  return next
}

/** Read what the host keeps (once; again only after a read failed). */
export function loadPlaces(): Promise<void> {
  if (loaded.value) return Promise.resolve()
  if (reading) return reading
  reading = (async () => {
    try {
      const res = await getColonyLayout()
      known.value = overlay(placesOf(res?.positions))
      loaded.value = true
    } catch {
      // Tried again on the next tick: the colony is laid out without until then.
    } finally {
      reading = null
    }
  })()
  return reading
}

/** Send what is waiting to be sent now. */
export function flushPlaces(onError?: (failure: unknown) => void) {
  if (timer) { clearTimeout(timer); timer = null }
  if (!pending.size) return chain
  const batch = new Map(pending)
  chain = chain.then(async () => {
    // Only what is still the latest change of its key: a later one goes in a later request.
    const sending = [...batch].filter(([key, value]) => pending.get(key) === value)
    if (!sending.length) return
    try {
      const res = await saveColonyLayout(Object.fromEntries(sending), { merge: true })
      for (const [key, value] of sending) if (pending.get(key) === value) pending.delete(key)
      dirty.value = pending.size > 0
      if (res?.positions && typeof res.positions === 'object') known.value = overlay(placesOf(res.positions))
    } catch (failure) {
      dirty.value = true
      onError?.(failure)
    }
  })
  return chain
}

/** Change where groups stand (a percentage of the canvas), or forget them (null). Sent a moment later. */
export function putPlaces(changes: Record<string, Pt | null>, onError?: (failure: unknown) => void) {
  const keys = Object.keys(changes)
  if (!keys.length) return
  for (const key of keys) pending.set(key, changes[key] ?? null)
  known.value = overlay(known.value)
  dirty.value = true
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => { void flushPlaces(onError) }, SEND_AFTER_MS)
}

export function useColonyPlaces() {
  return { places: known, loaded, dirty, load: loadPlaces, put: putPlaces, flush: flushPlaces }
}

/** Back to nothing read and nothing waiting (for tests). */
export function resetColonyPlaces() {
  if (timer) clearTimeout(timer)
  timer = null
  pending.clear()
  known.value = {}
  loaded.value = false
  dirty.value = false
  chain = Promise.resolve()
  reading = null
}
