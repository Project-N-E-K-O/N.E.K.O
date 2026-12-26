<template>
  <!-- Beside the line and not in it: a button cannot be in another. -->
  <button type="button" class="pin nk-winbtn" :class="{ 'is-on': on }" :aria-label="t(on ? 'rail.pin.off' : 'rail.pin.on')" :title="t(on ? 'rail.pin.off' : 'rail.pin.on')" :aria-pressed="on" :data-pin="row.id" @click="emit('press', $event)">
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
const emit = defineEmits<{ press: [event: MouseEvent] }>()
const { t } = useWords()
const on = computed(() => Boolean(props.row.pinned_at))
</script>

<style scoped>
.pin { width: 28px; height: 28px; color: var(--nk-ink-2); }
.pin:hover { color: var(--nk-hover-ink); }
.pin.is-on { color: var(--nk-primary-ink); }
</style>
