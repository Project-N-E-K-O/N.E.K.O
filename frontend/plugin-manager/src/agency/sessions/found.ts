/** Words looked for in what was said, in every session: what the host found, as far as it was asked for. */
import { computed, onScopeDispose, ref, shallowRef, watch } from 'vue'
import { findSaid } from '../journal/client'
import type { FoundPlace, FoundSession } from '../journal/types'

/** The user is still typing. */
const TYPED_MS = 250
/** Not all was looked through when the host answered: it goes on with that meanwhile. */
const AGAIN_MS = 1500

export function useFound(typed: () => string) {
  const words = computed(() => typed().trim())
  const found = shallowRef<FoundSession[]>([])
  const next = ref<number | null>(null)
  /** `asking`: nothing is known of these words yet. `reading`: what is there so far, and there may be more. */
  const state = ref<'idle' | 'asking' | 'reading' | 'done'>('idle')
  const failure = shallowRef<unknown>(null)
  let timer: ReturnType<typeof setTimeout> | null = null
  /** Which words it was asked for: what comes for others is of no use. */
  let turn = 0
  /** How far the user read on, beyond what comes first; 0 where they did not. */
  let upto = 0
  const later = (what: () => void, ms: number) => {
    if (timer) clearTimeout(timer)
    timer = setTimeout(what, ms)
  }
  const both = (now: FoundPlace[], had: FoundPlace[]) =>
    [...now, ...had.filter((each) => !now.some((other) => other.entry === each.entry))].sort((a, b) => b.at - a.at || b.cursor - a.cursor)
  /** What is new takes the place of what was there of the same session, but for the places the user had shown; the others stay behind it. */
  const joined = (now: FoundSession[], had: FoundSession[]) => {
    const before = new Map(had.map((each) => [each.session, each]))
    const here = new Set(now.map((each) => each.session))
    return [
      ...now.map((each) => {
        const places = before.get(each.session)?.places ?? []
        return places.length > each.places.length ? { ...each, places: both(each.places, places) } : each
      }),
      ...had.filter((each) => !here.has(each.session)),
    ]
  }

  async function ask(mine: number) {
    try {
      let answer = await findSaid(words.value)
      let { found: now, whole } = answer
      // As far as the user read on: what was found since may stand anywhere among that, and after it.
      while (mine === turn && answer.next !== null && answer.next < upto) {
        answer = await findSaid(words.value, { offset: answer.next })
        now = joined(now, answer.found)
        whole &&= answer.whole
      }
      if (mine !== turn) return
      const kept = state.value === 'asking' ? [] : found.value
      found.value = joined(now, upto ? kept : kept.filter((each) => now.some((other) => other.session === each.session)))
      next.value = answer.next
      failure.value = null
      state.value = whole ? 'done' : 'reading'
      if (!whole) later(() => void ask(mine), AGAIN_MS)
    } catch (reason) {
      if (mine !== turn) return
      failure.value = reason
      state.value = 'done'
    }
  }
  watch(words, (now) => {
    turn += 1
    upto = 0
    if (timer) clearTimeout(timer)
    failure.value = null
    if (!now) {
      found.value = []
      next.value = null
      state.value = 'idle'
      return
    }
    // What was found for the words before stays until something is known of these: the list does not go blank with every letter.
    // It is not read on in: that would be asked for with these.
    next.value = null
    state.value = 'asking'
    const mine = turn
    later(() => void ask(mine), TYPED_MS)
  }, { immediate: true })
  onScopeDispose(() => {
    turn += 1
    if (timer) clearTimeout(timer)
  })

  /** Those in which it was last said before the ones that are there. */
  async function more() {
    const offset = next.value
    if (offset === null) return
    const mine = turn
    try {
      const answer = await findSaid(words.value, { offset })
      if (mine !== turn) return
      upto = answer.next ?? offset + answer.found.length
      failure.value = null
      found.value = joined(found.value, answer.found)
      next.value = answer.next
    } catch (reason) {
      if (mine === turn) failure.value = reason
    }
  }
  /** More places of one session: those after the ones that are there. */
  async function further(session: string) {
    if (state.value === 'asking') return
    const mine = turn
    const offset = found.value.find((each) => each.session === session)?.places.length ?? 0
    try {
      const { found: [only] } = await findSaid(words.value, { session, offset })
      if (mine !== turn) return
      failure.value = null
      found.value = found.value.map((each) => {
        if (each.session !== session) return each
        const places = both(each.places, only?.places ?? [])
        // Where none came after the last that is there, there are no more, whatever was said before. (Asked for twice at once, those of
        // the second are there already: that says nothing of what comes after them.)
        const end = places.length === each.places.length && offset === places.length
        return { ...each, places, total: end ? places.length : only?.total ?? each.total }
      })
    } catch (reason) {
      if (mine === turn) failure.value = reason
    }
  }
  return { words, found, next, state, failure, more, further }
}
