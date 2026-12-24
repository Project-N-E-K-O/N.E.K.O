/** How one familiar stands, read anew when it asked its model once more. */
import { onBeforeUnmount, shallowRef, watch } from 'vue'
import type { ShallowRef } from 'vue'
import { getMeter } from './client'
import type { SessionMeter } from './types'
import type { Journal } from '../journal/journal'
import type { SessionRow, TurnEntry } from '../journal/types'

/** Once a second at most, however fast its requests follow one another. */
const APART_MS = 1000
/** And now and then while it is looked at: what there is for a day goes by what all of them use, and comes back at midnight. */
const EVERY_MS = 60_000

/**
 * What changes it: a request more in a turn (the turn says how many it has), or how much it remembers where the kind says
 * only that, a turn's end, another thing in hand, and a helper that begins or ends. What could not be read is left as it was,
 * and read with the next change.
 */
export function useMeter(session: string, journal: () => Journal | null, row: () => SessionRow | null): ShallowRef<SessionMeter | null> {
  const meter = shallowRef<SessionMeter | null>(null)
  let last = 0
  let waiting: ReturnType<typeof setTimeout> | null = null
  let asked = 0
  let closed = false
  async function read() {
    waiting = null
    last = Date.now()
    const mine = ++asked
    try {
      const found = await getMeter(session)
      if (mine === asked && !closed) meter.value = found
    } catch {
      // The conversation itself says that the host cannot be reached.
    }
  }
  function soon() {
    waiting ??= setTimeout(() => void read(), Math.max(0, last + APART_MS - Date.now()))
  }
  const moved = () => {
    const turns = journal()?.turns.value.slice(-3).map((turn) => {
      const head = turn.entries.value.find((entry): entry is TurnEntry => entry.type === 'turn')
      return `${turn.id}:${head?.usage?.requests ?? ''}:${head?.usage?.context ?? ''}:${head?.ended_at ?? ''}`
    }) ?? []
    const now = row()
    return [...turns, now?.commission?.id, now?.commission?.status, now?.subagents_running, now?.runtime].join('|')
  }
  watch(moved, soon, { immediate: true })
  const again = () => { if (!document.hidden) soon() }
  const timer = setInterval(again, EVERY_MS)
  document.addEventListener('visibilitychange', again)
  onBeforeUnmount(() => {
    closed = true
    clearInterval(timer)
    document.removeEventListener('visibilitychange', again)
    if (waiting) clearTimeout(waiting)
  })
  return meter
}
