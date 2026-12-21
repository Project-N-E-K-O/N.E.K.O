import { computed, onMounted, watch, type Ref } from 'vue'
import { useRoute } from 'vue-router'
import { cardElementId, type SettingCardId } from './cards'

/**
 * A settings page opened by a link to one of its cards (`/settings#storage`): it opens at that card and
 * stays there while what is above it is still loading in. `leaving` is true once another page was
 * chosen (this one is fading out): it must not move the page that comes in.
 */
export function useCardFromLink(
  page: Ref<{ jumpTo: (id: string, how?: { instant?: boolean }) => void } | null>,
  cards: readonly SettingCardId[],
) {
  const route = useRoute()
  const path = route.path
  const leaving = computed(() => route.path !== path)
  function go() {
    if (leaving.value) return
    const card = cards.find((id) => route.hash === `#${id}`)
    if (card) page.value?.jumpTo(cardElementId(card), { instant: true })
  }
  onMounted(go)
  watch(() => route.hash, go, { flush: 'post' })
  return { leaving }
}
