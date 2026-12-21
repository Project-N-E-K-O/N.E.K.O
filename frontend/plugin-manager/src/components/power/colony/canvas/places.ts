/**
 * The groups' places as the host keeps them (`persist.ts` for the keys and values): read once,
 * sent when the user moved a group, cleared when the user tidies.
 *
 * Kept for as long as the page is open, across visits of the home page: coming back starts from
 * what was left, whatever the host has answered by then. A change is sent a moment later
 * (several moves become one request), one request after the other, only the keys that changed
 * (`merge`), so what another window sent for other groups stays. What was not taken is sent again
 * on the next tick or once the network is back; what was changed here and not yet taken wins
 * over what the host answers meanwhile. It is kept in this browser as well until it is taken, so
 * a reload before then (offline, say) sends it again: in one record all pages share, as the colony
 * kept it before (a change merged in key by key; a key taken out once the host took that value).
 */
import { ref, shallowRef } from 'vue'
import { getColonyLayout, saveColonyLayout } from '@/api/console'
import type { Pt } from './arrange'
import { isPlaceKey, placesOf } from './persist'

const SEND_AFTER_MS = 400

/** What the host is taken to hold, with what was changed here on top. */
const known = shallowRef<Record<string, Pt>>({})
/** Whether the host was read once. */
const loaded = ref(false)
/** Whether a first read came back at all (read, or failed): until then the groups are not moved. */
const tried = ref(false)
/** Whether something changed here is not taken yet. */
const dirty = ref(false)
const pending = new Map<string, Pt | null>()
let chain: Promise<unknown> = Promise.resolve()
let timer: ReturnType<typeof setTimeout> | null = null
let reading: Promise<void> | null = null
/** What the host confirmed while a read was on its way: newer than what that read brings. */
let confirmedDuringRead: Map<string, Pt | null> | null = null
/** Tidied before the host was read: every group's place it keeps is to be forgotten once it is. */
let forgetOnRead = false
/** Whether what was left waiting in this browser (by an earlier page) was taken up. */
let tookUpWaiting = false
const WAITING_KEY = 'nk.colony.places.waiting'

/** What this browser keeps waiting to be taken (nothing where it cannot be read). */
function readWaiting(): Record<string, unknown> {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(WAITING_KEY) ?? 'null')
    return raw && typeof raw === 'object' ? { ...(raw as Record<string, unknown>) } : {}
  } catch {
    return {}
  }
}

/**
 * Keep what waits to be taken in this browser too, key by key: only what was changed here just now (`changed`) is
 * written, so what another tab wrote since for a key stays; what was taken here (`taken`) is taken out where it is
 * still what was sent.
 */
function keepWaiting(changed: Record<string, Pt | null> = {}, taken: Array<[string, Pt | null]> = []) {
  try {
    const kept = readWaiting()
    for (const [key, value] of taken) {
      if (!pending.has(key) && JSON.stringify(kept[key] ?? null) === JSON.stringify(value)) delete kept[key]
    }
    Object.assign(kept, changed)
    if (Object.keys(kept).length) localStorage.setItem(WAITING_KEY, JSON.stringify(kept))
    else localStorage.removeItem(WAITING_KEY)
  } catch {
    // Not kept: sent again only for as long as this page stays open.
  }
}

/** What an earlier page left waiting to be taken: sent again, unless changed here since. */
function takeUpWaiting(onError?: (failure: unknown) => void) {
  if (tookUpWaiting) return
  tookUpWaiting = true
  const left = readWaiting()
  const changes: Record<string, Pt | null> = placesOf(left)
  for (const [key, value] of Object.entries(left)) if (isPlaceKey(key) && value === null) changes[key] = null
  for (const key of Object.keys(changes)) if (pending.has(key)) delete changes[key]
  putPlaces(changes, onError)
}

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
  takeUpWaiting()
  if (loaded.value) return Promise.resolve()
  if (reading) return reading
  const confirmed = new Map<string, Pt | null>()
  confirmedDuringRead = confirmed
  reading = (async () => {
    try {
      const res = await getColonyLayout()
      const read = placesOf(res?.positions)
      // A move the host took while this read was on its way is newer than what the read brings.
      confirmed.forEach((value, key) => {
        if (value) read[key] = value
        else delete read[key]
      })
      known.value = overlay(read)
      loaded.value = true
      if (forgetOnRead) {
        forgetOnRead = false
        const forget: Record<string, null> = {}
        // Not what was changed here since and is waiting, nor a move the host took during this read (newer than the tidying).
        for (const key of Object.keys(read)) if (isPlaceKey(key) && !pending.has(key) && !confirmed.get(key)) forget[key] = null
        putPlaces(forget)
      }
    } catch {
      // Tried again on the next tick: the colony is laid out without until then.
    } finally {
      tried.value = true
      reading = null
      if (confirmedDuringRead === confirmed) confirmedDuringRead = null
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
      for (const [key, value] of sending) {
        if (pending.get(key) === value) pending.delete(key)
        confirmedDuringRead?.set(key, value)
      }
      keepWaiting({}, sending)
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
  const changed: Record<string, Pt | null> = {}
  for (const key of keys) {
    changed[key] = changes[key] ?? null
    pending.set(key, changed[key]!)
  }
  keepWaiting(changed)
  known.value = overlay(known.value)
  dirty.value = true
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => { void flushPlaces(onError) }, SEND_AFTER_MS)
}

/**
 * Forget every group's place (tidying up): all the host is known to keep, and these keys besides
 * (the groups shown now). Before the host was read, what it keeps is forgotten once it is.
 */
export function forgetAllPlaces(keys: string[], onError?: (failure: unknown) => void) {
  const forget: Record<string, null> = {}
  for (const key of Object.keys(known.value)) if (isPlaceKey(key)) forget[key] = null
  for (const key of keys) forget[key] = null
  if (!loaded.value) forgetOnRead = true
  putPlaces(forget, onError)
}

export function useColonyPlaces() {
  return { places: known, loaded, tried, dirty, load: loadPlaces, put: putPlaces, flush: flushPlaces, forgetAll: forgetAllPlaces }
}

/** Back to nothing read and nothing waiting (for tests). */
export function resetColonyPlaces() {
  if (timer) clearTimeout(timer)
  timer = null
  pending.clear()
  known.value = {}
  loaded.value = false
  tried.value = false
  dirty.value = false
  chain = Promise.resolve()
  reading = null
  confirmedDuringRead = null
  forgetOnRead = false
  tookUpWaiting = false
}
