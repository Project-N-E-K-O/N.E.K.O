/** Something that is said for a while: the next takes its place, and nothing that goes on around it takes it away. */
import { onScopeDispose, shallowRef } from 'vue'

const WHILE_MS = 8000

export function useForAWhile<T>() {
  const said = shallowRef<T | null>(null)
  let timer: ReturnType<typeof setTimeout> | null = null
  const hush = () => {
    if (timer) clearTimeout(timer)
    timer = null
    said.value = null
  }
  const say = (what: T) => {
    hush()
    said.value = what
    timer = setTimeout(hush, WHILE_MS)
  }
  onScopeDispose(hush)
  return { said, say, hush }
}
