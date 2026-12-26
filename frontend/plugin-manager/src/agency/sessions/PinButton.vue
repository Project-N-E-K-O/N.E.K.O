<template>
  <!-- Beside the line and not in it: a button cannot be in another. -->
  <button type="button" class="pin nk-winbtn" :class="{ 'is-on': on }" :aria-label="t(on ? 'rail.pin.off' : 'rail.pin.on')" :title="t(on ? 'rail.pin.off' : 'rail.pin.on')" :aria-pressed="on" :data-pin="row.id" @pointerdown="down = true" @click="press">
    <NekoIcon :icon="iconPin" :size="15" />
  </button>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { iconPin } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import type { SessionRow } from '../journal/types'
import { useWords } from '../words'

/** Keeps a familiar at the top of the list, or lets it go back to where it belongs. Whoever has the list sees to it: this may be gone with the line by the time it is answered. */
const props = defineProps<{ row: SessionRow }>()
/** `past`: it was pressed, and what was meant is what lies under it. */
const emit = defineEmits<{ flip: []; past: [] }>()
const { t } = useWords()
const on = computed(() => Boolean(props.row.pinned_at))
/**
 * Whether what presses it came down on it. A finger comes down on the line while this is not to be seen; for the browser that points at
 * the line as well, this shows, and the press that follows is on this.
 */
let down = false
function press({ detail }: MouseEvent) {
  // (With the keys nothing comes down.)
  if (down || !detail) emit('flip')
  else emit('past')
  down = false
}
</script>

<style scoped>
.pin { width: 28px; height: 28px; color: var(--nk-ink-2); }
.pin:hover { color: var(--nk-hover-ink); }
.pin.is-on { color: var(--nk-primary-ink); }
</style>
