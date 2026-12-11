/**
 * Switching NekoPower off stops whatever is under way, so it is asked first, on a small card beside
 * what was pressed (PowerCard.vue): that card's comings and goings, for the switch in the titlebar
 * and the one in the settings.
 */
import { onBeforeUnmount, onMounted, ref } from 'vue'

export function usePowerAsk() {
  /** What holds the switch that was pressed and the card beside it. */
  const holder = ref<HTMLElement | null>(null)
  const asking = ref(false)

  /** `back`: the keyboard's place goes back to the switch, rather than being lost with the card. */
  function close(back: boolean) {
    asking.value = false
    if (back) holder.value?.querySelector<HTMLElement>('[role="switch"]')?.focus()
  }
  /** Pressed anywhere else. */
  function away(event: Event) {
    if (asking.value && !holder.value?.contains(event.target as Node)) close(false)
  }
  onMounted(() => document.addEventListener('pointerdown', away, true))
  onBeforeUnmount(() => document.removeEventListener('pointerdown', away, true))

  return { holder, asking, close }
}
