<template>
  <!-- One line, and no frame of its own: what is said in the talk and typed below comes first. -->
  <div class="qnote nk-surface-enter" role="status" data-testid="quota-note">
    <NekoIcon :icon="iconWarning" :size="15" class="qnote__sign" />
    <SaidText class="qnote__said" :text="said" />
    <button type="button" class="qnote__do" data-testid="quota-another" @click="emit('another')">{{ t('kinds.stuck.another') }}</button>
    <button type="button" class="nk-winbtn qnote__x" :aria-label="t('kinds.page.seen')" :title="t('kinds.page.seen')" data-testid="quota-seen" @click="emit('seen')"><NekoIcon :icon="iconX" :size="13" /></button>
  </div>
</template>

<script setup lang="ts">
import { iconWarning, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import SaidText from './SaidText.vue'
import { useWords } from '../words'

/** Little is left of the account a familiar works with. What to do about it is the user's: nothing is changed for them. */
defineProps<{ said: string }>()
const emit = defineEmits<{ another: []; seen: [] }>()
const { t } = useWords()
</script>

<style scoped>
.qnote { display: flex; align-items: center; gap: 8px; min-height: 36px; margin-bottom: 6px; padding: 0 6px 0 18px; }
.qnote__said { flex: 1; min-width: 0; overflow-wrap: anywhere; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.qnote__said :deep(strong) { color: var(--nk-ink); }
.qnote__sign { flex: none; color: var(--nk-warn); }
.qnote__do { flex: none; height: 28px; padding: 0 10px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-primary-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); white-space: nowrap; }
.qnote__do:hover { background: var(--nk-primary-soft); }
.qnote__x { flex: none; width: 26px; height: 26px; color: var(--nk-ink-3); }
</style>
