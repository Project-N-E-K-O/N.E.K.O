<template>
  <!-- One group of settings: its name, a line on it, and its rows. Groups are cards side by side in a
       column; inside a card nothing gets a box of its own (rows and folds are divided by thin lines). -->
  <section :id="id" class="nk-card setting-card" :aria-labelledby="`${id}-title`">
    <header class="setting-card__head">
      <div class="setting-card__titles">
        <h2 :id="`${id}-title`" class="setting-card__title">{{ title }}</h2>
        <p v-if="hint || $slots.hint" class="setting-card__hint"><slot name="hint">{{ hint }}</slot></p>
      </div>
      <div v-if="$slots.aside" class="setting-card__aside"><slot name="aside" /></div>
    </header>
    <slot />
    <div v-if="$slots.foot" class="setting-card__foot"><slot name="foot" /></div>
  </section>
</template>

<script setup lang="ts">
withDefaults(defineProps<{
  /** The card's id in the page: what a page's list of parts and a link's `#…` point at. */
  id: string
  title: string
  hint?: string
}>(), { hint: '' })
</script>

<style scoped>
.setting-card { padding: var(--nk-s-5) var(--nk-s-6); scroll-margin-top: var(--nk-s-5); }
.setting-card + .setting-card { margin-top: var(--nk-s-5); }
.setting-card__head { display: flex; align-items: flex-start; flex-wrap: wrap; gap: var(--nk-s-2) var(--nk-s-4); margin-bottom: var(--nk-s-2); }
.setting-card__titles { flex: 1 1 260px; min-width: 0; }
.setting-card__title { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.setting-card__hint { margin: 4px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.setting-card__aside { display: flex; align-items: center; gap: var(--nk-s-2); margin-inline-start: auto; }
.setting-card__foot { padding: var(--nk-s-3) 0 4px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
</style>
