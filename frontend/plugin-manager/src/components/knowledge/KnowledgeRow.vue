<template>
  <!-- One thing to set: its name, a line on it, and its control on the right (under the words where
       there is no room for both). Rows one after another are divided by a thin line. -->
  <div class="knowledge-row">
    <div class="knowledge-row__main">
      <div class="knowledge-row__name">{{ name }}</div>
      <div v-if="hint || $slots.hint" class="knowledge-row__hint"><slot name="hint">{{ hint }}</slot></div>
    </div>
    <div class="knowledge-row__ctl"><slot /></div>
  </div>
</template>

<script setup lang="ts">
withDefaults(defineProps<{ name: string; hint?: string }>(), { hint: '' })
</script>

<style scoped>
.knowledge-row { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-2) var(--nk-s-6); padding: 16px 0; }
.knowledge-row + .knowledge-row { border-top: 1px solid var(--nk-line); }
.knowledge-row__main { flex: 1 1 220px; min-width: 0; }
.knowledge-row__name { color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.knowledge-row__hint { margin-top: 4px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.knowledge-row__ctl { flex: none; display: flex; align-items: center; gap: var(--nk-s-2); max-width: 100%; margin-inline-start: auto; }
</style>
