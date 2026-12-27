<template>
  <div class="brief" :class="{ 'is-new': fresh, 'is-failed': state === 'failed' }" data-testid="brief">
    <span class="brief__from">{{ from }}<template v-if="time"> · <span class="nk-num">{{ time }}</span></template></span>
    <div class="brief__words nk-selectable">{{ text }}</div>
    <slot />
  </div>
</template>

<script setup lang="ts">
/** What was put to it, on the right: by the user, by her, by another familiar, by the clock. */
defineProps<{ from: string; time: string; text: string; state?: 'failed' | null; fresh?: boolean }>()
</script>

<style scoped>
.brief { display: grid; justify-items: end; row-gap: 6px; }
.brief__from { padding-right: 4px; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); color: var(--nk-ink-3); }
.brief__words {
  max-width: min(520px, 86%); padding: 10px 16px; border-radius: 18px 18px 6px 18px; background: var(--nk-primary-soft); color: var(--nk-ink);
  font-size: var(--nk-fs-md); line-height: 1.65; letter-spacing: var(--nk-track); white-space: pre-wrap; overflow-wrap: anywhere;
}
.is-failed .brief__words { background: var(--nk-danger-soft); }
.is-new { animation-name: nk-rise, var(--nk-rise-extra, none); animation-duration: var(--nk-t-slow), var(--nk-t-glow); animation-timing-function: var(--nk-ease), ease-out; animation-fill-mode: both; }
@media (prefers-reduced-motion: reduce) { .is-new { animation: none; } }
</style>
