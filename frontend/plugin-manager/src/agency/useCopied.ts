/** Put something on the clipboard, and know for a moment that it is there. Without a clipboard nothing is said: what was to be copied stands beside the button and can be marked by hand. */
import { onBeforeUnmount, ref } from 'vue'

const COPIED_MS = 1600
export function useCopied() {
  const copied = ref(false)
  let wear: ReturnType<typeof setTimeout> | undefined
  onBeforeUnmount(() => clearTimeout(wear))
  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text)
    } catch {
      return
    }
    copied.value = true
    clearTimeout(wear)
    wear = setTimeout(() => { copied.value = false }, COPIED_MS)
  }
  return { copied, copy }
}
