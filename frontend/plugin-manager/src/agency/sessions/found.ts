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
    timer = setTimeout(what, ms)
  }
  const both = (now: FoundPlace[], had: FoundPlace[]) =>
    [...now, ...had.filter((each) => !now.some((other) => other.entry === each.entry))].sort((a, b) => b.at - a.at || b.cursor - a.cursor)
  /** What is new takes the place of what was there of the same session; the others stay behind it. */
  const joined = (now: FoundSession[], had: FoundSession[]) => [...now, ...had.filter((each) => !now.some((other) => other.session === each.session))]
  const there = (session: string) => found.value.find((each) => each.session === session)
  /** With the places of it that come after those that are there. Where none come there are no more, whatever was said before. */
  async function wider(each: FoundSession): Promise<{ wide: FoundSession; whole: boolean }> {
    const { found: [only], whole } = await findSaid(words.value, { session: each.session, offset: each.places.length })
    const places = both(each.places, only?.places ?? [])
    return { wide: { ...each, places, total: only && places.length > each.places.length ? only.total : places.length }, whole }
  }
  /** More was said since all was looked through, and the host is at that: what there is of it is asked for as at first. */
  function goOn() {
    if (state.value !== 'done') return
    const mine = turn
    state.value = 'reading'
    later(() => void ask(mine), AGAIN_MS)
  }

  async function ask(mine: number) {
    try {
      let answer = await findSaid(words.value)
      let { found: now, whole } = answer
      // As far down as those that are shown go: what was found since may stand anywhere among them. One that is not found any
      // more is nowhere, and is shown no longer.
      const missing = () => state.value !== 'asking' && found.value.some((each) => !now.some((other) => other.session === each.session))
      while (mine === turn && answer.next !== null && missing()) {
        answer = await findSaid(words.value, { offset: answer.next })
        now = joined(now, answer.found)
        whole &&= answer.whole
      }
      // For the same reason as many places of each session as the user had shown, and not those that were there: something may stand between them.
      const shown = (each: FoundSession) => (state.value === 'asking' ? 0 : there(each.session)?.places.length ?? 0)
      const lacks = (each: FoundSession) => each.places.length < Math.min(shown(each), each.total)
      for (let one = now.find(lacks); one && mine === turn; one = now.find(lacks)) {
        const more = await wider(one)
        now = now.map((each) => (each.session === more.wide.session ? more.wide : each))
        whole &&= more.whole
      }
      if (mine !== turn) return
      found.value = now
      next.value = answer.next
      failure.value = null
      state.value = whole ? 'done' : 'reading'
      if (!whole) later(() => void ask(mine), AGAIN_MS)
    } catch (reason) {
      if (mine !== turn) return
      // What is there still was found for the words before, where nothing came for these.
      if (state.value === 'asking') found.value = []
      failure.value = reason
      state.value = 'done'
    }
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
      failure.value = null
      found.value = joined(found.value, answer.found)
      next.value = answer.next
      if (!answer.whole) goOn()
    } catch (reason) {
      if (mine === turn) failure.value = reason
    }
  }
  /** More places of one session: those after the ones that are there. */
  async function further(session: string) {
    if (state.value === 'asking') return
    const mine = turn
    try {
      for (let had = there(session); had; ) {
        const { wide, whole } = await wider(had)
        if (mine !== turn) return
        failure.value = null
        if (!whole) goOn()
        const now = there(session)
        if (now === had) found.value = found.value.map((each) => (each === now ? wide : each))
        // Asked for twice at once, they are there already. Told anew meanwhile, what came may not follow on what is there now.
        if (!now || now === had || now.places.length > had.places.length) return
        had = now
      }
    } catch (reason) {
      if (mine === turn) failure.value = reason
    }
  }
  return { words, found, next, state, failure, more, further }
}
