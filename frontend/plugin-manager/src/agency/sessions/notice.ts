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

/** How a commission stood when it was last looked at, and which run of it that was. */
export interface Stood { status: string; run: number | null }

/** What is over that was under way when it was last looked at. `before`: how each commission stood then; it is brought up to date. */
export function overSince(before: Map<string, Stood>, rows: Iterable<SessionRow>, now: number): { row: SessionRow; how: How }[] {
  const found: { row: SessionRow; how: How }[] = []
  for (const row of rows) {
    const held = row.commission
    if (!held?.by_user) continue
    const was = before.get(held.id)
    const run = held.run ?? null
    before.set(held.id, { status: held.status, run })
    const how = OVER[held.status]
    // Taken up again and over once more, also where nobody saw it at work in between. (Stuck is not done: it may come to that in the
    // same run, as with its pull request merged.)
    const anew = was && (was.run !== run || (OVER[was.status] !== how && was.status !== 'cancelled'))
    if (how && (was ? anew : now - row.last_active_at < LATELY)) found.push({ row, how })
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
  const before = new Map<string, Stood>()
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
    const over = overSince(before, all, now())
    // What was over when the window came up is no news.
    if (begun && choice.on.value && !document.hasFocus()) for (const each of over) tell(each.row, each.how)
    begun = true
  }, { immediate: true })
}
