/**
 * Everything the agency asks of the host, in one place. The pages know the entries (`types.ts`)
 * and nothing of the routes.
 *
 * What was there before the agency (telling, redirecting, answering, stopping) is used as it is
 * from `@/api/console`.
 */
import request from '@/utils/request'
import type { ErrorDisplayRequestConfig } from '@/utils/request'
import { API_BASE_URL } from '@/utils/constants'
import type {
  FoundList, FullRef, JournalChanges, JournalOutline, JournalPage, JournalText, KindListing, SessionList, SessionRow, StreamEvents,
} from './types'

const quiet: ErrorDisplayRequestConfig = { suppressErrorMessage: true }
const get = <T>(url: string, params?: Record<string, string | number | boolean>) =>
  request.get<T, T>(url, { ...quiet, params }) as Promise<T>
const post = <T>(url: string, data: unknown, timeout?: number) =>
  request.request<T, T>({ ...quiet, method: 'post', url, data, ...(timeout ? { timeout } : {}) }) as Promise<T>
/** In a session of another program, what was said there meanwhile is read first; given up on sooner, it would be done all the same, and said again be done twice. */
const PATIENCE = 160_000
const of = (session: string) => `/console/sessions/${encodeURIComponent(session)}`

export const getSessions = (params: { archived?: boolean; before?: number } = {}) => get<SessionList>('/console/sessions', params)
export const getOutline = (session: string) => get<JournalOutline>(`${of(session)}/journal/outline`)
export const getJournal = (session: string, before?: number, limit = 80) =>
  get<JournalPage>(`${of(session)}/journal`, before === undefined ? { limit } : { before, limit })
export const getChanges = (session: string, since: number, limit = 200) => get<JournalChanges>(`${of(session)}/journal`, { since, limit })
export const getWhole = (session: string, ref: FullRef, offset = 0) =>
  get<JournalText>(`${of(session)}/journal/content`, { commission: ref.commission, seq: ref.seq, field: ref.field, offset })
/** Where these words were said: in every session, or (all the places of) one. */
export const findSaid = (words: string, { session, offset }: { session?: string; offset?: number } = {}) =>
  get<FoundList>('/console/journal/search', { q: words, ...(session ? { session } : {}), ...(offset ? { offset } : {}) })
/** Answers with its row as it is by then; none for one that went on in another session, or came to its end, meanwhile. */
export const pinSession = (session: string, pinned: boolean) => post<{ success: boolean; session: SessionRow | null }>(`${of(session)}/pin`, { pinned })
export const markRead = (session: string, cursor: number) => post<{ success: boolean }>(`${of(session)}/read`, { cursor })
/**
 * Give a familiar that has nothing in hand something to do. `run`: which run of it that begins. `request`: the number it goes by, should no reply
 * come (`settleRequest`). `again`: the entry this says once more, where it was not written anew: what was said after that still comes after it.
 */
export const startCommission = (session: string, text: string, request: string, again?: string) =>
  post<{ commission_id: string; run?: number | null }>(`${of(session)}/commissions`, { text, request, ...(again && { again }) }, PATIENCE)
/** Have what is stuck on a kind that cannot be started done by a familiar of the house. */
export const useBuiltin = (commission: string) =>
  post<{ success: boolean }>(`/console/commissions/${encodeURIComponent(commission)}/use-builtin`, {})
export const getKinds = () => get<{ default: string; runtimes: KindListing[] }>('/console/runtimes')

export type StreamHandlers = { [K in keyof StreamEvents]: (event: StreamEvents[K]) => void } & {
  /** Whether the connection stands. It is taken up again by itself, from where it left off where it can be. */
  open: () => void
  lost: () => void
}
const RETRY_MS = 1500
const RETRY_MOST_MS = 30_000
const EVENTS = ['sessions', 'item', 'delta', 'ask', 'outside', 'removed', 'gap'] as const

/** A connection, and the number of the last thing heard on it: the next one is asked to go on from there. */
export interface Line { close: () => void; last: () => string }

/**
 * Listen: to the sessions, and to what happens in `session` when one is shown; after `after`, where
 * something was heard before. What comes twice that way replaces itself: every entry keeps its id.
 * `visible`: the window is on the screen, and what is shown is before the user's eyes.
 */
export function openStream(session: string | null, handlers: StreamHandlers, after = '', visible = false): Line {
  if (typeof EventSource !== 'function') {
    handlers.lost()
    return { close: () => {}, last: () => after }
  }
  let last = after
  // The browser says by itself where it was when it takes up a broken connection; one made anew has to be told.
  const query = () => {
    const asked = new URLSearchParams()
    if (session) asked.set('session', session)
    if (visible) asked.set('visible', 'true')
    if (last) asked.set('after', last)
    const text = asked.toString()
    return text && `?${text}`
  }
  let source: EventSource | null = null
  let again: ReturnType<typeof setTimeout> | null = null
  let tries = 0
  function connect() {
    again = null
    const mine = new EventSource(`${API_BASE_URL}/console/stream${query()}`)
    source = mine
    mine.addEventListener('open', () => {
      tries = 0
      handlers.open()
    })
    mine.addEventListener('error', () => {
      handlers.lost()
      // A connection that broke is taken up again by the browser. One that was refused (the service is starting,
      // or gone for a while) it gives up for good: asked for anew, less and less often.
      if (mine.readyState !== EventSource.CLOSED || again) return
      again = setTimeout(connect, Math.min(RETRY_MOST_MS, RETRY_MS * 2 ** tries))
      tries += 1
    })
    for (const name of EVENTS) {
      mine.addEventListener(name, (event) => {
        if (event.lastEventId) last = event.lastEventId
        let data: unknown
        try {
          data = JSON.parse((event as MessageEvent<string>).data)
        } catch {
          return
        }
        // Each name comes with the shape that belongs to it (StreamEvents).
        ;(handlers[name] as (value: unknown) => void)(data)
      })
    }
  }
  connect()
  return {
    close: () => {
      if (again) clearTimeout(again)
      source?.close()
    },
    last: () => last,
  }
}
