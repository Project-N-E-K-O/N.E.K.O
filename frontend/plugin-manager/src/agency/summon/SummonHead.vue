<template>
  <header class="nk-screenhead shead">
    <button type="button" class="shead__back" :aria-label="t('kinds.who.back')" :title="t('kinds.who.back')" data-testid="summon-back" @click="emit('back')"><NekoIcon :icon="iconChevLeft" /></button>
    <h1 class="nk-screenhead__title">{{ title }}</h1>
    <span v-if="note" class="nk-screenhead__extra"><span class="nk-chip">{{ note }}</span></span>
  </header>
</template>

<script setup lang="ts">
import { iconChevLeft } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useWords } from '../words'

defineProps<{ title: string; note?: string }>()
const emit = defineEmits<{ back: [] }>()
const { t } = useWords()
</script>

<style scoped>
.shead.nk-screenhead { gap: 16px; }
.shead__back { display: grid; place-items: center; width: 36px; height: 36px; padding: 0; border: 0; border-radius: 50%; background: var(--nk-card); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow); color: var(--nk-ink-2); cursor: pointer; }
.shead__back:hover { color: var(--nk-hover-ink); }
.shead__back:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 3px; }
.shead__back .nk-icon { width: 16px; height: 16px; stroke-width: 2; }
</style>
