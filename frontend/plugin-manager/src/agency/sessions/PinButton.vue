<template>
  <!-- Beside the line and not in it: a button cannot be in another. -->
  <button type="button" class="pin nk-winbtn" :class="{ 'is-on': on }" :aria-label="t(on ? 'rail.pin.off' : 'rail.pin.on')" :title="t(on ? 'rail.pin.off' : 'rail.pin.on')" :aria-pressed="on" :data-pin="row.id" @click="flip">
    <NekoIcon :icon="iconPin" :size="15" />
  </button>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { iconPin } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import type { SessionRow } from '../journal/types'
import { useAgencyStore } from '../store'
import { useWords } from '../words'

/** Keeps a familiar at the top of the list, or lets it go back to where it belongs. */
const props = defineProps<{ row: SessionRow }>()
const emit = defineEmits<{ failed: [reason: unknown] }>()
const { t } = useWords()
const store = useAgencyStore()
const on = computed(() => Boolean(props.row.pinned_at))
async function flip() {
  try {
    await store.pin(props.row.id, !on.value)
  } catch (reason) {
    emit('failed', reason)
  }
}
</script>

<style scoped>
.pin { width: 28px; height: 28px; color: var(--nk-ink-2); }
.pin:hover { color: var(--nk-hover-ink); }
.pin.is-on { color: var(--nk-primary-ink); }
</style>
