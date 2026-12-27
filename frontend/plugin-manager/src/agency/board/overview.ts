/**
 * Where the overview stands, for the whole window: beside the conversation where there is room (`side`), over its right
 * edge where there is not (`over`, only while it is asked for), or nowhere.
 */
import { computed, reactive, ref } from 'vue'
import { useMediaQuery } from '@vueuse/core'

export const OVERVIEW = { usual: 332, narrowest: 300, widest: 400 } as const
/** One of its parts takes all of it: this wide, and never so wide that the conversation has less than `talk`. */
export const PANEL = { narrowest: 480, widest: 640, talk: 480 } as const
/** Beside the conversation from this width of the window on. */
const ROOM = '(min-width: 1320px)'
const KEY = 'neko-agency-overview'

function kept(): { width: number; closed: boolean } {
  try {
    const had = JSON.parse(localStorage.getItem(KEY) ?? '{}') as { width?: unknown; closed?: unknown }
    const width = Number(had.width)
    return { width: width >= OVERVIEW.narrowest && width <= OVERVIEW.widest ? width : OVERVIEW.usual, closed: had.closed === true }
  } catch {
    return { width: OVERVIEW.usual, closed: false }
  }
}
const width = ref(kept().width)
const closed = ref(kept().closed)
const over = ref(false)
/** Which of the quiet lines are open: as the user left them, in every conversation, until the window is closed. */
export const opened = reactive({ changes: false, helpers: false, made: false, usage: false })
/** Up to which row the user has seen what each familiar handed over: to have read the conversation is not to have looked at that. */
export const looked = reactive(new Map<string, number>())
function keep() {
  try {
    localStorage.setItem(KEY, JSON.stringify({ width: width.value, closed: closed.value }))
  } catch {
    // Storage that is switched off: it holds until the window is closed.
  }
}

export function useOverview() {
  const room = useMediaQuery(ROOM)
  return {
    width,
    place: computed<'side' | 'over' | 'off'>(() => (room.value ? (closed.value ? 'off' : 'side') : over.value ? 'over' : 'off')),
    setWidth(value: number) {
      width.value = Math.min(OVERVIEW.widest, Math.max(OVERVIEW.narrowest, Math.round(value)))
      keep()
    },
    toggle() {
      if (!room.value) over.value = !over.value
      else {
        closed.value = !closed.value
        keep()
      }
    },
    /** It is wanted, whichever way it stands: something is to be shown in it. */
    show() {
      if (!room.value) over.value = true
      else if (closed.value) {
        closed.value = false
        keep()
      }
    },
    /** What lay over the conversation goes; what stands beside it stays. */
    leave() { over.value = false },
  }
}
