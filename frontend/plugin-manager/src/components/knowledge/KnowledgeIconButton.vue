<template>
  <!-- A quiet round button: an icon, its name said on hover and to a screen reader. -->
  <button type="button" class="knowledge-icon-button nk-winbtn" :class="{ 'is-danger': danger }" :aria-label="label" :title="label">
    <ConsoleIcon :name="icon" />
  </button>
</template>

<script setup lang="ts">
import ConsoleIcon, { type ConsoleIconName } from '@/components/console/ConsoleIcon.vue'

withDefaults(defineProps<{ icon: ConsoleIconName; label: string; danger?: boolean }>(), { danger: false })
</script>

<style scoped>
.knowledge-icon-button { flex: none; width: 30px; height: 30px; color: var(--nk-ink-2); font-size: 17px; }
.knowledge-icon-button.is-danger:not(:disabled):hover { color: var(--nk-danger); background: var(--nk-danger-soft); }
.knowledge-icon-button:disabled { opacity: .45; cursor: default; }
</style>
