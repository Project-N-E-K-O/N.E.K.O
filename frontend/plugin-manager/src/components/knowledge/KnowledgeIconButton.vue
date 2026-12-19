<template>
  <!-- A quiet round button: an icon, its name said on hover and to a screen reader. -->
  <button type="button" class="knowledge-icon-button nk-winbtn" :class="{ 'is-danger': danger }" :aria-label="label" :title="label">
    <NekoIcon :icon="icon" class="knowledge-icon-button__icon" />
  </button>
</template>

<script setup lang="ts">
import type { NekoIconDef } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'

withDefaults(defineProps<{ icon: NekoIconDef; label: string; danger?: boolean }>(), { danger: false })
</script>

<style scoped>
.knowledge-icon-button { flex: none; width: 30px; height: 30px; color: var(--nk-ink-2); }
/* 18px in a 30px button: whole pixels on both sides (17px sat on a half pixel). */
.knowledge-icon-button__icon { width: 18px; height: 18px; }
.knowledge-icon-button.is-danger:not(:disabled):hover { color: var(--nk-danger); background: var(--nk-danger-soft); }
.knowledge-icon-button:disabled { opacity: .45; cursor: default; }
</style>
