/** Something of the host's that is read whenever what it hangs on changes. */
import { onScopeDispose, watch } from 'vue'

/** What could not be read is read again after this long: what it hangs on may never change any more. */
const AGAIN_MS = 30_000

/** Reads with every change of `key`; only the answer to the last question is taken. `read` gives null where there is nothing to ask. */
export function useReread<T>(key: () => string, read: () => Promise<T> | null, take: (found: T) => void): void {
  let asked = 0
  let timer: ReturnType<typeof setTimeout> | null = null
  async function now() {
    const mine = ++asked
    if (timer) clearTimeout(timer)
    timer = null
    const reading = read()
    if (!reading) return
    try {
      const found = await reading
      if (mine === asked) take(found)
    } catch {
      if (mine === asked) timer = setTimeout(() => void now(), AGAIN_MS)
    }
  }
  watch(key, now, { immediate: true })
  onScopeDispose(() => {
    asked += 1
    if (timer) clearTimeout(timer)
  })
}
