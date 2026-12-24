<template>
  <span class="lines">
    <span v-if="file.status === 'deleted'" class="lines__minus">{{ t('tail.gone') }}</span>
    <span v-else-if="file.status === 'added' && !file.added" class="lines__plus">{{ t('tail.new') }}</span>
    <template v-else><span v-if="file.added" class="lines__plus">+{{ file.added }}</span><span v-if="file.deleted" class="lines__minus">−{{ file.deleted }}</span></template>
  </span>
</template>

<script setup lang="ts">
import type { FileChange } from '../journal/types'
import { useWords } from '../words'

/** How much was changed in a file, or that it is new or gone. */
defineProps<{ file: Pick<FileChange, 'status' | 'added' | 'deleted'> }>()
const { t } = useWords()
</script>

<style scoped>
.lines { display: inline-flex; flex: none; gap: 6px; font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; }
.lines__plus { color: var(--nk-ok); }
.lines__minus { color: var(--nk-danger); }
</style>
