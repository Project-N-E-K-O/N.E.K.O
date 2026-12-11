/**
 * Whether NekoPower is on, as the switch in the titlebar last read it, for the
 * pages that say or show something about it (null until it was read once).
 *
 * The switch is in the window's titlebar, away from the pages: it reads where the
 * service stands and says it here. A page that has to read its own data again once
 * the switch was flipped asks to be told.
 */
import { onBeforeUnmount, ref, shallowRef } from 'vue'

export const powerEnabled = ref<boolean | null>(null)

const flipped = new Set<(enabled: boolean) => void>()

/** The switch was flipped by the user and the service now stands at `enabled`. */
export function announcePowerFlipped(enabled: boolean) {
  for (const listener of flipped) listener(enabled)
}

/** Call `listener` after each flip for as long as the component asking is mounted. */
export function onPowerFlipped(listener: (enabled: boolean) => void) {
  flipped.add(listener)
  onBeforeUnmount(() => flipped.delete(listener))
}

/** What is wrong with it, in words ('' for nothing): it was not read, is not ready, or did not take. */
export const powerWarning = ref('')

/**
 * Switches it, as the switch in the titlebar does, for a page with another way to: resolves to why
 * it did not take, or ''. Null while that switch is not there.
 */
export const flipPower = shallowRef<((enabled: boolean) => Promise<string>) | null>(null)
