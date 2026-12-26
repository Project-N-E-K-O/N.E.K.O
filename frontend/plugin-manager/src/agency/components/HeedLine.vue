<template>
  <!-- One line above the input, as `QuotaNote`: what stands under the input stays where it is. -->
  <p class="heed" :class="{ 'is-bad': bad }" role="status" data-testid="heed">
    <NekoIcon :icon="bad ? iconWarning : iconInfo" :size="15" class="heed__sign" />
    <span class="heed__said">{{ said }}</span>
    <button v-if="closes" type="button" class="nk-winbtn heed__x" :aria-label="t('composer.letGo')" :title="t('composer.letGo')" data-testid="heed-close" @click="emit('close')"><NekoIcon :icon="iconX" :size="13" /></button>
  </p>
</template>

<script setup lang="ts">
import { iconInfo, iconWarning, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useWords } from '../words'

/** What came of something the user did here, where it did not go as they wanted. `bad`: something went wrong; else it is only good to know. */
defineProps<{ said: string; bad: boolean; closes: boolean }>()
const emit = defineEmits<{ close: [] }>()
const { t } = useWords()
</script>

<style scoped>
.heed { display: flex; align-items: center; gap: 8px; min-height: 36px; margin: 0 0 6px; padding: 0 6px 0 18px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.heed__sign { flex: none; color: var(--nk-primary-ink); }
.heed__said { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.heed.is-bad, .is-bad > .heed__sign { color: var(--nk-danger); }
.heed__x { flex: none; width: 26px; height: 26px; color: var(--nk-ink-3); }
</style>
