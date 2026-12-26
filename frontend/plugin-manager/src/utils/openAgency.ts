/**
 * The agency's window: one for all, found again by its name. The desktop shell knows it by that
 * name as well, and gives it the same size (docs/design/nekopower-agency/04-agency-ui.md, 2).
 */
export const AGENCY_WINDOW = 'neko_agency'
export const AGENCY_SIZE = { width: 1440, height: 900, share: 0.85, minWidth: 960, minHeight: 640 } as const

/** Told to a window that is there: come back, where you are minimized (as static/common_dialogs.js has it). */
export const RESTORE_WINDOW = 'neko:restore-window-if-minimized'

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
/** Whether what was said in one of the board is in the agency: of all but those that carry messages for a channel, which it does not list. */
export const isInAgency = (card: { kind?: string } | null | undefined) => card?.kind !== 'dialogue'
/** Where a familiar is summoned, of that kind where one is named; the window goes there also when it is open. */
export function openSummon(kind?: string): void {
  show(kind ? `/summon?kind=${encodeURIComponent(kind)}&step=what` : '/summon')
}

function show(page: string): void {
  const { availWidth, availHeight } = window.screen
  const width = Math.round(Math.max(AGENCY_SIZE.minWidth, Math.min(AGENCY_SIZE.width, availWidth * AGENCY_SIZE.share)))
  const height = Math.round(Math.max(AGENCY_SIZE.minHeight, Math.min(AGENCY_SIZE.height, availHeight * AGENCY_SIZE.share)))
  const left = Math.max(0, Math.round((availWidth - width) / 2))
  const top = Math.max(0, Math.round((availHeight - height) / 2))
  const path = `${import.meta.env.BASE_URL}agency${page}`
  opened = window.open(path, AGENCY_WINDOW, `popup,width=${width},height=${height},left=${left},top=${top}`)
  if (opened) front(opened)
}
