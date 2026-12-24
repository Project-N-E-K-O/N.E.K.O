<template>
  <section class="mcard">
    <h2 class="mcard__title">{{ title }}</h2>
    <p class="mcard__head"><strong>{{ big }}<small v-if="unit">{{ unit }}</small></strong><span v-if="side">{{ side }}</span></p>
    <slot />
    <footer class="mcard__foot">
      <p v-if="note">{{ note }}</p>
      <button type="button" class="mcard__on" data-testid="to-usage" @click="emit('usage')"><span>{{ t('board.toUsage') }}</span><NekoIcon :icon="iconChevRight" class="mcard__chev" /></button>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { iconChevRight } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useWords } from '../words'

/** What the three cards over the small numbers have in common: the question it answers, one large number, the way to the page about it. */
withDefaults(defineProps<{ title: string; big: string; unit?: string; side?: string; note?: string }>(), { unit: '', side: '', note: '' })
const emit = defineEmits<{ usage: [] }>()
const { t } = useWords()
</script>

<style scoped>
.mcard p { margin: 0; }
.mcard__title { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.mcard__head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-block: 8px 12px !important; }
.mcard__head strong { color: var(--nk-ink); font: 500 30px/1.1 var(--nk-font-num); letter-spacing: 0; }
.mcard__head small { margin-inline-start: 4px; color: var(--nk-ink-2); font: var(--nk-type-hint); }
.mcard__head span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-value); letter-spacing: 0; }
.mcard__foot { display: grid; row-gap: 2px; margin-top: 14px; }
.mcard__foot p { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.mcard__on { display: flex; align-items: center; justify-content: space-between; height: 32px; margin: 4px -10px -8px; padding: 0 10px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-primary-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); transition: background var(--nk-t-fast) var(--nk-ease); }
.mcard__on:hover { background: var(--nk-primary-soft); }
.mcard__chev { width: 13px; height: 13px; stroke-width: 2; }
</style>
