<template>
  <!-- Nothing here (yet): a familiar asleep and one plain sentence, maybe one button. -->
  <div class="console-empty" role="status">
    <span class="console-empty__cat" aria-hidden="true">
      <FamiliarAvatar avatar="messenger" look="asleep" :leader="true" />
    </span>
    <p class="console-empty__text">{{ text }}</p>
    <p v-if="hint" class="console-empty__hint">{{ hint }}</p>
    <div v-if="$slots.default" class="console-empty__action"><slot /></div>
  </div>
</template>

<script setup lang="ts">
import FamiliarAvatar from '@/components/power/colony/FamiliarAvatar.vue'

withDefaults(defineProps<{ text: string; hint?: string }>(), { hint: '' })
</script>

<style scoped>
.console-empty { display: flex; flex-direction: column; align-items: center; gap: var(--nk-s-3); padding: var(--nk-s-8) var(--nk-s-4); text-align: center; }
/* The familiar is drawn 54px wide: shown at about twice that, it stays sharp (its art is 256px). */
.console-empty__cat { display: grid; place-items: center; width: 112px; height: 104px; opacity: .92; }
.console-empty__cat > :deep(*) { transform: scale(2); transform-origin: 50% 60%; }
.console-empty__text { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); font-size: var(--nk-fs-md); letter-spacing: var(--nk-type-hint-track); }
.console-empty__hint { margin: 0; max-width: 36em; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.console-empty__action { margin-top: var(--nk-s-2); }
</style>
