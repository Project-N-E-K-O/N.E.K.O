<template>
  <section class="bcard">
    <component :is="open ? 'button' : 'div'" :type="open ? 'button' : undefined" class="bcard__head" :class="{ 'is-open': open }" :aria-label="open ? `${title}${beside ? ` ${beside}` : ''}` : undefined" @click="open && emit('open')">
      <span class="bcard__title">{{ title }}</span>
      <span class="bcard__side"><slot name="side">{{ beside }}</slot><NekoIcon v-if="open" :icon="iconChevRight" class="bcard__chev" /></span>
    </component>
    <div class="bcard__body"><slot /></div>
  </section>
</template>

<script setup lang="ts">
import { iconChevRight } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'

/** One part of the overview. `open`: its head leads to all of it. */
withDefaults(defineProps<{ title: string; beside?: string; open?: boolean }>(), { beside: '', open: false })
const emit = defineEmits<{ open: [] }>()
</script>

<style scoped>
.bcard { padding: 14px 18px 16px; border-radius: var(--nk-r-card); background: var(--nk-card); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow); }
.bcard__head { display: flex; align-items: baseline; gap: 12px; width: calc(100% + 20px); min-height: 32px; margin: -4px -10px 4px; padding: 4px 10px; border: 0; border-radius: var(--nk-r-row); background: none; text-align: start; transition: background var(--nk-t-fast) var(--nk-ease); }
.bcard__head.is-open { cursor: pointer; }
.bcard__head.is-open:hover { background: var(--nk-primary-soft); }
.bcard__title { flex: 1; min-width: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.bcard__side { display: inline-flex; flex: none; align-items: baseline; gap: 8px; color: var(--nk-ink-2); font: var(--nk-type-value); letter-spacing: 0; }
.bcard__chev { align-self: center; width: 13px; height: 13px; stroke-width: 2; color: var(--nk-ink-3); }
@media (prefers-reduced-motion: reduce) { .bcard__head { transition: none; } }
</style>
