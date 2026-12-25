<template>
  <span class="wait">{{ word }}<button v-if="back" type="button" class="wait__back" :disabled="busy" @click="emit('back')">{{ t('composer.takeBack') }}</button></span>
</template>

<script setup lang="ts">
import { useWords } from '../words'

/** Under what the user said, while it is only waited for: what for, and the way to have it back in the input. */
defineProps<{ word: string; back: boolean; busy?: boolean }>()
const emit = defineEmits<{ back: [] }>()
const { t } = useWords()
</script>

<style scoped>
.wait { display: flex; gap: 12px; padding-right: 4px; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.wait__back { padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: inherit; letter-spacing: inherit; }
.wait__back:hover:not(:disabled) { text-decoration: underline; text-underline-offset: 3px; }
.wait__back:disabled { cursor: default; opacity: .5; }
</style>
