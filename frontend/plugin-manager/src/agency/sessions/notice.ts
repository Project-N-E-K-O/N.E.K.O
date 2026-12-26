/**
 * That something the user handed over here is over, told by the system while they look at something else. Nobody else tells
 * them: she does not (docs/design/nekopower-agency/03-session-journal-and-stream.md, 8.3).
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useLocalStorage } from '@vueuse/core'
import type { SessionRow } from '../journal/types'
import { spriteOf } from '../sprites'
import type { Words } from '../words'

/** `changes`: it left some that wait to be decided on, or as a pull request. The ledger has such a one as stuck; nowhere here is it called so (`standingOf`). */
export type How = 'done' | 'failed' | 'stuck' | 'changes'
const OVER: Record<string, How> = { done: 'done', failed: 'failed', blocked: 'stuck' }

/**
 * What came to an end, each told of once, whenever and in whichever order the rows come. Each end has its number (`status_rev`), of the
 * same series as those of the list, and what is gone on with after it comes to a later one. `ended`: the last that is known of each
 * commission; it is brought up to date. `since`: the number the list was at as it was first read: what was over by then is no news.
 */
export function overSince(ended: Map<string, number>, rows: Iterable<SessionRow>, since: number): { row: SessionRow; how: How }[] {
  const found: { row: SessionRow; how: How }[] = []
  for (const row of rows) {
    const held = row.commission
    const how = held ? OVER[held.status] : undefined
    // What the user stopped themselves is at its end as well, and no news.
    if (!held?.by_user || !(how || held.status === 'cancelled')) continue
    const at = held.status_rev ?? 0
    if (at <= (ended.get(held.id) ?? since)) continue
    ended.set(held.id, at)
    if (how) found.push({ row, how: how === 'stuck' && held.left_changes && !held.stuck_on_runtime ? 'changes' : how })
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

/** `asOf`: the number the list is at, once it was read. */
export function useNotice(rows: () => Iterable<SessionRow>, asOf: () => number | null, { t }: Pick<Words, 't'>, open: (session: string) => void): void {
  const choice = useNoticeChoice()
  const ended = new Map<string, number>()
  let since: number | null = null
  // It may have been changed where the browser or the system keeps it.
  const look = () => { allowed.value = asked() }
  window.addEventListener('focus', look)
  onBeforeUnmount(() => window.removeEventListener('focus', look))

  function tell(row: SessionRow, how: How) {
    // (By which end it is of: of two windows that both tell of it, one is shown. Another end of the same is another one: it would
    // take the place of the one before without a sound.)
    const shown = new Notification(t(`rail.notice.over.${how}`, { name: row.name }), {
      body: row.commission?.title ?? '', tag: `neko-agency:${row.commission?.id}:${row.commission?.status_rev}`, icon: new URL(spriteOf(row.avatar, row.preset, how === 'done' ? 'success' : 'unlanded'), window.location.href).href,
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
  watch(() => {
    const at = since ?? asOf()
    return at === null ? null : { at, all: [...rows()] }
  }, (seen) => {
    if (!seen) return
    since = seen.at
    const over = overSince(ended, seen.all, since)
    if (choice.on.value && !document.hasFocus()) for (const each of over) tell(each.row, each.how)
  }, { immediate: true })
}
