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
 * a reload before then (offline, say) sends it again: each page in a record of its own, which the
 * next page to load takes over.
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
/** Records taken over but left in place (this page's own could not be written then), and the groups they held. */
let leftOver: { read: Map<string, string | null>; keys: string[] } | null = null
const WAITING_KEY = 'nk.colony.places.waiting'
/** This page's own record of what waits to be taken: written by this page alone, so no other page's write is lost. */
const ownRecord = () => `${WAITING_KEY}:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`
let ownKey = ownRecord()

/** Keep what waits to be taken in this browser too (this page's own record; nothing, once all was taken). Whether it was. */
function keepWaiting() {
  try {
    if (pending.size) localStorage.setItem(ownKey, JSON.stringify(Object.fromEntries(pending)))
    else localStorage.removeItem(ownKey)
    return true
  } catch {
    // Not kept: sent again only for as long as this page stays open.
    return false
  }
}

/**
 * What other pages left waiting to be taken (closed or reloaded before it was): this page takes it over and
 * sends it, unless changed here since, and their records go (this page's own keeps it from now on).
 */
function takeUpWaiting(onError?: (failure: unknown) => void) {
  if (tookUpWaiting) return
  tookUpWaiting = true
  const left: Record<string, unknown> = {}
  const records: string[] = []
  try {
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i)
      if (key && key !== ownKey && (key === WAITING_KEY || key.startsWith(`${WAITING_KEY}:`))) records.push(key)
    }
  } catch {
    return
  }
  /** What each record said as it was read: one its page wrote again since is not this page's to take out. */
  const read = new Map<string, string | null>()
  for (const key of records) {
    // Each record on its own: one that cannot be read keeps none of the others from being taken over.
    try {
      const text = localStorage.getItem(key)
      read.set(key, text)
      const raw: unknown = JSON.parse(text ?? 'null')
      if (raw && typeof raw === 'object') Object.assign(left, raw)
    } catch {
      // Not readable: nothing in it to send.
    }
  }
  const changes: Record<string, Pt | null> = placesOf(left)
  for (const [key, value] of Object.entries(left)) if (isPlaceKey(key) && value === null) changes[key] = null
  for (const key of Object.keys(changes)) if (pending.has(key)) delete changes[key]
  putPlaces(changes, onError)
  // Their records go once this page's own holds what was in them (or there was nothing to hold); where it could not
  // be written, once the host took what was in them (or what was changed here since), or they would send it again.
  if (!Object.keys(changes).length || keepWaiting()) takeOut(read)
  else leftOver = { read, keys: Object.keys(changes) }
}

/** Take out records of other pages as they were read; one written again by its page since is left, for next time. */
function takeOut(read: Map<string, string | null>) {
  for (const [key, text] of read) {
    try {
      if (localStorage.getItem(key) === text) localStorage.removeItem(key)
    } catch { /* left: taken over again next time */ }
  }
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
      keepWaiting()
      // What records left in place held is taken (none of it waits any more): they would only send it again.
      if (leftOver && leftOver.keys.every(key => !pending.has(key))) {
        takeOut(leftOver.read)
        leftOver = null
      }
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
  keepWaiting()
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
  leftOver = null
  // A page loaded anew (tests): a record of its own.
  ownKey = ownRecord()
}
