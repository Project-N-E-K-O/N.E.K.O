/** Words looked for in what was said, in every session: what the host found, as far as it was asked for. */
import { computed, onScopeDispose, ref, shallowRef, watch } from 'vue'
import { findSaid } from '../journal/client'
import type { FoundSession } from '../journal/types'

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
  /** The user read on beyond what comes first. */
  let readOn = false
  const later = (what: () => void, ms: number) => {
    if (timer) clearTimeout(timer)
    timer = setTimeout(what, ms)
  }
  /** What is new takes the place of what was there of the same session; the others stay behind it. */
  const joined = (now: FoundSession[], had: FoundSession[]) => [...now, ...had.filter((each) => !now.some((other) => other.session === each.session))]

  async function ask(mine: number) {
    try {
      const answer = await findSaid(words.value)
      if (mine !== turn) return
      found.value = readOn ? joined(answer.found, found.value) : answer.found
      if (!readOn) next.value = answer.next
      failure.value = null
      state.value = answer.whole ? 'done' : 'reading'
      if (!answer.whole) later(() => void ask(mine), AGAIN_MS)
    } catch (reason) {
      if (mine !== turn) return
      failure.value = reason
      state.value = 'done'
    }
  }
  watch(words, (now) => {
    turn += 1
    readOn = false
    if (timer) clearTimeout(timer)
    failure.value = null
    if (!now) {
      found.value = []
      next.value = null
      state.value = 'idle'
      return
    }
    // What was found for the words before stays until something is known of these: the list does not go blank with every letter.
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
    if (next.value === null) return
    const mine = turn
    try {
      const answer = await findSaid(words.value, { offset: next.value })
      if (mine !== turn) return
      readOn = true
      found.value = joined(found.value, answer.found)
      next.value = answer.next
    } catch (reason) {
      if (mine === turn) failure.value = reason
    }
  }
  /** Every place of one session. */
  async function all(session: string) {
    const mine = turn
    try {
      const { found: [only] } = await findSaid(words.value, { session })
      if (mine === turn && only) found.value = found.value.map((each) => (each.session === session ? only : each))
    } catch (reason) {
      if (mine === turn) failure.value = reason
    }
  }
  return { words, found, next, state, failure, more, all }
}
