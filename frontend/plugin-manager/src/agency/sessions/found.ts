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
  const later = (what: () => void, ms: number) => {
    if (timer) clearTimeout(timer)
    timer = setTimeout(() => {
      timer = null
      what()
    }, ms)
  }
  const both = (now: FoundPlace[], had: FoundPlace[]) =>
    [...now, ...had.filter((each) => !now.some((other) => other.entry === each.entry))].sort((a, b) => b.at - a.at || b.cursor - a.cursor)
  const joined = (now: FoundSession[], more: FoundSession[]) => [...now, ...more.filter((each) => !now.some((other) => other.session === each.session))]
  const there = (session: string) => found.value.find((each) => each.session === session)
  /** With the places of it that come after those that are there. Where none come there are no more, whatever was said before. */
  async function wider(each: FoundSession): Promise<{ wide: FoundSession; whole: boolean }> {
    const { found: [only], whole } = await findSaid(words.value, { session: each.session, offset: each.places.length })
    const places = both(each.places, only?.places ?? [])
    return { wide: { ...each, places, total: only && places.length > each.places.length ? only.total : places.length }, whole }
  }

  /**
   * It is asked for anew by itself, the user reads on, and has more places of one shown: one after the other, each from what the
   * one before left. None changes under the hands of another, and what was asked for before a change is not put into what came of
   * it. Other words wait for nothing: they begin a line of their own.
   */
  let line = Promise.resolve()
  function inTurn(what: (still: () => boolean) => Promise<void>): Promise<void> {
    const mine = turn
    const still = () => mine === turn
    line = line.then(async () => {
      if (!still()) return
      try {
        await what(still)
      } catch (reason) {
        if (!still()) return
        // What is there still was found for the words before, where nothing came for these.
        if (state.value === 'asking') found.value = []
        // (It goes on where it is to be asked for anew all the same.)
        if (!timer) state.value = 'done'
        failure.value = reason
      }
    })
    return line
  }
  /** Not all was looked through as this was answered, the first time or since: it is asked for anew in a while. */
  function settle(whole: boolean) {
    failure.value = null
    state.value = whole && state.value !== 'reading' ? 'done' : 'reading'
    if (!whole) later(() => void inTurn(ask), AGAIN_MS)
  }
  async function ask(still: () => boolean) {
    // As many as are shown, and as many places of each, from the first on: what was found since may stand anywhere among them, and
    // what is not found any more is shown no longer. What is pushed out at the end by that is read on to.
    const had = state.value === 'asking' ? [] : found.value
    let answer = await findSaid(words.value)
    let { found: now, whole } = answer
    while (still() && answer.next !== null && now.length < had.length) {
      answer = await findSaid(words.value, { offset: answer.next })
      now = joined(now, answer.found)
      whole &&= answer.whole
    }
    for (const { session, places } of had) {
      for (let one = now.find((each) => each.session === session); still() && one && one.places.length < Math.min(places.length, one.total);) {
        const more = await wider(one)
        whole &&= more.whole
        now = now.map((each) => (each === one ? more.wide : each))
        one = more.wide
      }
    }
    if (!still()) return
    found.value = now
    next.value = answer.next
    state.value = 'done'
    settle(whole)
  }
  watch(words, (now) => {
    turn += 1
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
    line = Promise.resolve()
    later(() => void inTurn(ask), TYPED_MS)
  }, { immediate: true })
  onScopeDispose(() => {
    turn += 1
    if (timer) clearTimeout(timer)
  })

  /** Those in which it was last said before the ones that are there. */
  const more = () => inTurn(async (still) => {
    if (next.value === null) return
    const answer = await findSaid(words.value, { offset: next.value })
    if (!still()) return
    found.value = joined(found.value, answer.found)
    next.value = answer.next
    settle(answer.whole)
  })
  /** More places of one session: those after the ones that are there. */
  const further = (session: string) => inTurn(async (still) => {
    const had = there(session)
    // (Of other words than these, while nothing is known of these.)
    if (!had || state.value === 'asking') return
    const { wide, whole } = await wider(had)
    if (!still()) return
    found.value = found.value.map((each) => (each === had ? wide : each))
    settle(whole)
  })
  return { words, found, next, state, failure, more, further }
}
