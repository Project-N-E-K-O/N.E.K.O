<template>
  <!-- A part of the page: its name, something small on the right, and what it holds. -->
  <section class="knowledge-section">
    <header class="knowledge-section__head">
      <h2 class="knowledge-section__title">{{ title }}</h2>
      <span v-if="note" class="knowledge-section__note">{{ note }}</span>
      <span v-if="$slots.aside" class="knowledge-section__aside"><slot name="aside" /></span>
    </header>
    <slot />
  </section>
</template>

<script setup lang="ts">
withDefaults(defineProps<{ title: string; note?: string }>(), { note: '' })
</script>

<style scoped>
.knowledge-section__head { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px var(--nk-s-4); margin: 0 4px var(--nk-s-3); }
.knowledge-section__title { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.knowledge-section__note { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.knowledge-section__aside { margin-inline-start: auto; }
</style>
