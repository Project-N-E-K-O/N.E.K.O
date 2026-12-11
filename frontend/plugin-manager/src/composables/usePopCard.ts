/** The comings and goings of a small card beside what was pressed (PopCard.vue). */
import { onBeforeUnmount, onMounted, ref } from 'vue'

export function usePopCard() {
  /** What holds what is pressed and the card beside it. */
  const holder = ref<HTMLElement | null>(null)
  const open = ref(false)

  /** `back`: the keyboard's place goes back to what was pressed, rather than being lost with the card. */
  function close(back: boolean) {
    open.value = false
    if (back) holder.value?.querySelector<HTMLElement>('[role="switch"], [aria-haspopup="dialog"]')?.focus()
  }
  /** Pressed anywhere else. */
  function away(event: Event) {
    if (open.value && !holder.value?.contains(event.target as Node)) close(false)
  }
  /** Also in a page inside this one (a plugin's own), whose presses are not heard here. */
  function inside() {
    if (document.activeElement instanceof HTMLIFrameElement) close(false)
  }
  onMounted(() => {
    document.addEventListener('pointerdown', away, true)
    window.addEventListener('blur', inside)
  })
  onBeforeUnmount(() => {
    document.removeEventListener('pointerdown', away, true)
    window.removeEventListener('blur', inside)
  })

  return { holder, open, close }
}
