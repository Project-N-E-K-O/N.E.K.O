/**
 * What the user opened and closed by hand, by what it is of. Kept by the conversation and not by
 * the row: a row that is scrolled out of sight is taken down, and comes back as it was left.
 */
import { computed, inject, provide, shallowReactive } from 'vue'
import type { InjectionKey } from 'vue'

const CHOSEN: InjectionKey<Map<string, boolean>> = Symbol('opened and closed by hand')
export function provideChosen(): Map<string, boolean> {
  const kept = shallowReactive(new Map<string, boolean>())
  provide(CHOSEN, kept)
  return kept
}
/** Null: not touched. */
export function useChosen(id: () => string) {
  const kept = inject(CHOSEN, () => shallowReactive(new Map<string, boolean>()), true)
  return computed<boolean | null>({
    get: () => kept.get(id()) ?? null,
    set: (value) => { if (value === null) kept.delete(id()); else kept.set(id(), value) },
  })
}
