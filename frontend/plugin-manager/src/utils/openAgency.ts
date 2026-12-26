/**
 * The agency's window: one for all, found again by its name. The desktop shell knows it by that
 * name as well, and gives it the same size (docs/design/nekopower-agency/04-agency-ui.md, 2).
 */
export const AGENCY_WINDOW = 'neko_agency'
export const AGENCY_SIZE = { width: 1440, height: 900, share: 0.85, minWidth: 960, minHeight: 640 } as const

/** Told to a window that is there: come back, where you are minimized (as static/common_dialogs.js has it). */
export const RESTORE_WINDOW = 'neko:restore-window-if-minimized'

/** Kept on the agency's window while it stands: it goes to another of its pages without being loaded anew. */
export type GoesWithin = { nekoAgencyGo?: (page: string) => void }

let opened: Window | null = null
/** To the front. A minimized one does not come for that: on the desktop only the shell brings it back, and a window asks it for itself. */
function front(window_: Window): void {
  window_.postMessage({ type: RESTORE_WINDOW }, window.location.origin)
  window_.focus()
}
/** With `session`: that familiar's conversation. Without: whatever the window shows, or the colony in a new one. */
export function openAgency(session?: string): void {
  // Opened by its name again it would be loaded anew: one that is there only comes to the front.
  if (!session && opened && !opened.closed) {
    front(opened)
    return
  }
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

/** One that is there goes to the page by itself: loaded anew, it would lose sight of what is under way in it, as somebody being summoned. */
function went(page: string): boolean {
  try {
    const go = opened && !opened.closed ? (opened as GoesWithin).nekoAgencyGo : undefined
    if (!opened || !go) return false
    go(page)
    front(opened)
    return true
  } catch {
    // It is at a page that is not ours, or not of this origin.
    return false
  }
}

function show(page: string): void {
  if (went(page)) return
  const { availWidth, availHeight } = window.screen
  const width = Math.round(Math.max(AGENCY_SIZE.minWidth, Math.min(AGENCY_SIZE.width, availWidth * AGENCY_SIZE.share)))
  const height = Math.round(Math.max(AGENCY_SIZE.minHeight, Math.min(AGENCY_SIZE.height, availHeight * AGENCY_SIZE.share)))
  const left = Math.max(0, Math.round((availWidth - width) / 2))
  const top = Math.max(0, Math.round((availHeight - height) / 2))
  const path = `${import.meta.env.BASE_URL}agency${page}`
  opened = window.open(path, AGENCY_WINDOW, `popup,width=${width},height=${height},left=${left},top=${top}`)
  if (opened) front(opened)
}
