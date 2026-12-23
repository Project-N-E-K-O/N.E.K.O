<template>
  <!-- A state said with a small dot and a word: the word keeps the ink, only the dot is colored. -->
  <span class="state-dot" :class="`state-dot--${kind}`" :data-state="kind">
    <i class="state-dot__dot" aria-hidden="true" />
    <span class="state-dot__text"><slot>{{ text }}</slot></span>
  </span>
</template>

<script setup lang="ts">
/**
 * `on` running / done (green), `standby` ready on demand (hollow green ring),
 * `off` stopped (grey), `error` (danger, the word too),
 * `wait` waiting on something (amber), `update` something new (primary).
 */
export type StateKind = 'on' | 'standby' | 'off' | 'error' | 'wait' | 'update'

defineProps<{ kind: StateKind; text?: string }>()
</script>

<style scoped>
.state-dot {
  display: inline-flex; align-items: center; gap: 10px; min-width: 0;
  color: var(--nk-ink-2); font: var(--nk-type-note); font-weight: 500; letter-spacing: var(--nk-type-note-track); white-space: nowrap;
}
.state-dot__dot {
  --dot: var(--nk-dot-off);
  flex: none; width: 8px; height: 8px; border-radius: 50%;
  background: var(--dot); box-shadow: 0 0 0 3px color-mix(in srgb, var(--dot) 22%, transparent);
  transition: background-color var(--nk-t-base) ease, box-shadow var(--nk-t-base) ease;
}
.state-dot__text { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.state-dot--on .state-dot__dot { --dot: var(--nk-dot-ok); }
.state-dot--standby .state-dot__dot {
  --dot: var(--nk-dot-ok);
  background: transparent;
  box-shadow: inset 0 0 0 2px var(--dot), 0 0 0 3px color-mix(in srgb, var(--dot) 18%, transparent);
}
.state-dot--wait .state-dot__dot { --dot: var(--nk-dot-warn); }
.state-dot--update .state-dot__dot { --dot: var(--nk-primary); }
.state-dot--error .state-dot__dot { --dot: var(--nk-danger); }
.state-dot--error { color: var(--nk-danger); }
@media (prefers-reduced-motion: reduce) { .state-dot__dot { transition: none; } }
</style>
