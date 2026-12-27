import { come, front } from './windowFront'

/**
 * The agency's window: one for all, found again by its name. The desktop shell knows it by that
 * name as well, and gives it the same size (docs/design/nekopower-agency/04-agency-ui.md, 2).
 */
export const AGENCY_WINDOW = 'neko_agency'
export const AGENCY_SIZE = { width: 1440, height: 900, share: 0.85, minWidth: 960, minHeight: 640 } as const

/** Kept on the agency's window while it stands: it goes to another of its pages without being loaded anew. */
export type GoesWithin = { nekoAgencyGo?: (page: string) => void }

let opened: Window | null = null
/** With `session`: that familiar's conversation. Without: whatever the window shows, or the colony in a new one. */
export function openAgency(session?: string): void {
  show(session ? `/s/${encodeURIComponent(session)}` : '')
}
/**
 * Whether what was said in a familiar is in the agency, by its card on the board: of all that are there but those that carry messages for
 * a channel, which it does not list. Of one that left the board nothing is known here: it may be one the agency has no more.
 */
export const isInAgency = (card: { kind?: string } | null | undefined) => Boolean(card) && card?.kind !== 'dialogue'
/** Where a familiar is summoned, of that kind where one is named; the window goes there also when it is open. */
export function openSummon(kind?: string): void {
  show(kind ? `/summon?kind=${encodeURIComponent(kind)}&step=what` : '/summon')
}

function goes(there: Window | null) {
  try {
    return there && !there.closed ? (there as GoesWithin).nekoAgencyGo : undefined
  } catch {
    // It is at a page that is not ours, or not of this origin.
    return undefined
  }
}
/** One that is there goes to the page by itself: loaded anew, it would lose sight of what is under way in it, as somebody being summoned. */
function went(page: string): boolean {
  const go = goes(opened)
  if (!go) return false
  go(page)
  front(opened!)
  return true
}

/**
 * It is opened from the main page as well, and then nobody here has hold of it. It says that it stands by a lock of this name, which the
 * browser lets go of when the window is gone, however that came; and what it is asked over the channel of this name it does by itself.
 */
export function standAsAgency(go: (page: string) => void): () => void {
  const left = new AbortController()
  const asked = typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel(AGENCY_WINDOW)
  if (asked) asked.onmessage = ({ data: page }) => {
    if (typeof page !== 'string') return
    if (page) go(page)
    void come()
  }
  ;(window as GoesWithin).nekoAgencyGo = go
  // (There is none where the page came over plain http from another machine: there it is opened by its address, as one that is not known of.)
  void locks()?.request(AGENCY_WINDOW, { mode: 'shared', signal: left.signal }, () => new Promise<void>((done) => left.signal.addEventListener('abort', () => done())))
    .catch(() => {})
  return () => {
    left.abort()
    asked?.close()
    delete (window as GoesWithin).nekoAgencyGo
  }
}
const locks = () => navigator.locks as LockManager | undefined

/** One that stands without anybody here having hold of it: whether it was reached. */
async function reached(page: string): Promise<boolean> {
  const { held } = await locks()!.query()
  if (!held?.some(({ name }) => name === AGENCY_WINDOW)) return false
  if (window.nekoWindowControl) {
    // On the desktop it raises itself. Not found by its name there: only windows opened from one another know each other's, and an empty one would open.
    const asking = new BroadcastChannel(AGENCY_WINDOW)
    asking.postMessage(page)
    asking.close()
    return true
  }
  // In a browser only who has hold of a window raises it. By its name and with no address it is found and not loaded anew.
  const there = window.open('', AGENCY_WINDOW, features())
  if (!goes(there)) return false
  opened = there
  if (!page) front(there!)
  return !page || went(page)
}

const holds = () => Boolean(opened && !opened.closed)
/** Nobody in particular was asked for: opened by its name again it would be loaded anew, and one that is there only comes to the front. */
function onlyFronts(page: string): boolean {
  if (page || !holds()) return false
  front(opened!)
  return true
}

function show(page: string): void {
  if (onlyFronts(page) || went(page)) return
  if (holds() || !locks()) return openAt(page)
  // (Pressed twice, it is there by the time the second is answered.)
  void reached(page).catch(() => false).then((was) => { if (!was && !onlyFronts(page)) openAt(page) })
}

function features(): string {
  const { availWidth, availHeight } = window.screen
  const width = Math.round(Math.max(AGENCY_SIZE.minWidth, Math.min(AGENCY_SIZE.width, availWidth * AGENCY_SIZE.share)))
  const height = Math.round(Math.max(AGENCY_SIZE.minHeight, Math.min(AGENCY_SIZE.height, availHeight * AGENCY_SIZE.share)))
  const left = Math.max(0, Math.round((availWidth - width) / 2))
  const top = Math.max(0, Math.round((availHeight - height) / 2))
  return `popup,width=${width},height=${height},left=${left},top=${top}`
}

function openAt(page: string): void {
  opened = window.open(`${import.meta.env.BASE_URL}agency${page}`, AGENCY_WINDOW, features())
  if (opened) front(opened)
}
