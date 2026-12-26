/**
 * That something the user handed over here is over, told by the system while they look at something else. Nobody else tells
 * them: she does not (docs/design/nekopower-agency/03-session-journal-and-stream.md, 8.3).
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useLocalStorage } from '@vueuse/core'
import type { SessionRow } from '../journal/types'
import { spriteOf } from '../sprites'
import type { Words } from '../words'

export type How = 'done' | 'failed' | 'stuck'
const OVER: Record<string, How> = { done: 'done', failed: 'failed', blocked: 'stuck' }
/** One nothing was known of before: over for no longer than this, it came and went between two looks. */
const LATELY = 60

/**
 * What came to an end since it was last looked at. `ended`: of each commission, the latest of its runs that is known to have come to
 * one (-1: none yet); it is brought up to date. A run comes to one end, and what goes on after that is another, with a higher number:
 * so each is told of once, whether or not it was seen at work in between, and in whichever order the rows come.
 */
export function overSince(ended: Map<string, number>, rows: Iterable<SessionRow>, now: number): { row: SessionRow; how: How }[] {
  const found: { row: SessionRow; how: How }[] = []
  for (const row of rows) {
    const held = row.commission
    if (!held?.by_user) continue
    const how = OVER[held.status]
    const known = ended.get(held.id)
    // What the user stopped themselves is at its end as well, and no news.
    const run = how || held.status === 'cancelled' ? held.run ?? 0 : -1
    ended.set(held.id, Math.max(known ?? -1, run))
    if (how && (known === undefined ? now - row.last_active_at < LATELY : run > known)) found.push({ row, how })
  }
  return found
}

type Allowed = NotificationPermission | 'unsupported'
const asked = (): Allowed => (typeof Notification === 'function' ? Notification.permission : 'unsupported')
/** One for the window: the line over the input and the menu say the same. */
const allowed = ref<Allowed>(asked())
/** The user wants it, as long as they did not say otherwise; and whether they were asked about it here. */
const wanted = useLocalStorage('neko-agency-notice', true)
const settled = useLocalStorage('neko-agency-notice-asked', false)

export function useNoticeChoice() {
  return {
    allowed,
    on: computed(() => wanted.value && allowed.value === 'granted'),
    /** The browser has not been asked, and the user did not put it away. */
    open: computed(() => allowed.value === 'default' && wanted.value && !settled.value),
    /** Only on the user's own click: a browser does not ask otherwise. */
    async turn(on: boolean) {
      wanted.value = on
      settled.value = true
      if (on && allowed.value === 'default') allowed.value = await Notification.requestPermission()
    },
    putAway() { settled.value = true },
  }
}

/** `ready`: that the list was read. What is told before that is no news. */
export function useNotice(rows: () => Iterable<SessionRow>, ready: () => boolean, { t }: Pick<Words, 't'>, open: (session: string) => void): void {
  const choice = useNoticeChoice()
  const ended = new Map<string, number>()
  const now = () => Date.now() / 1000
  let begun = false
  // It may have been changed where the browser or the system keeps it.
  const look = () => { allowed.value = asked() }
  window.addEventListener('focus', look)
  onBeforeUnmount(() => window.removeEventListener('focus', look))

  function tell(row: SessionRow, how: How) {
    // (By what it is of: of two windows that both tell, one is shown.)
    const shown = new Notification(t(`rail.notice.over.${how}`, { name: row.name }), {
      body: row.commission?.title ?? '', tag: `neko-agency:${row.commission?.id}`, icon: new URL(spriteOf(row.avatar, row.preset, how === 'done' ? 'success' : 'unlanded'), window.location.href).href,
    })
    shown.onclick = () => {
      shown.close()
      // On the desktop only the shell brings it back, whether it is minimized or lies under something.
      const control = window.nekoWindowControl
      if (control?.restore) void Promise.resolve(control.restore()).catch(() => {})
      else window.focus()
      open(row.id)
    }
  }
  watch(() => (begun || ready() ? [...rows()] : null), (all) => {
    if (!all) return
    const over = overSince(ended, all, now())
    // What was over when the window came up is no news.
    if (begun && choice.on.value && !document.hasFocus()) for (const each of over) tell(each.row, each.how)
    begun = true
  }, { immediate: true })
}
