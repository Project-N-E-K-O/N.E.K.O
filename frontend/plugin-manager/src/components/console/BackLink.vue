<template>
  <!-- "‹ Plugins": back to the page this one was opened from. -->
  <router-link class="back-link" :to="to" data-testid="back-link">
    <NekoIcon :icon="iconChevLeft" class="back-link__icon" />
    <!-- Cut to the capital height: the arrow centers on the middle of the words' ink, not of their line. -->
    <span class="nk-capbox">{{ label }}</span>
  </router-link>
</template>

<script setup lang="ts">
import type { RouteLocationRaw } from 'vue-router'
import { iconChevLeft } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'

defineProps<{ to: RouteLocationRaw; label: string }>()
</script>

<style scoped>
.back-link {
  display: inline-flex; align-items: center; gap: 6px; height: 36px; margin-inline-start: -6px; padding: 0 12px 0 6px; box-sizing: border-box;
  border-radius: var(--nk-r-pill); color: var(--nk-ink-2); text-decoration: none; white-space: nowrap;
  font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); transition: background-color var(--nk-t-base) ease, color var(--nk-t-base) ease;
}
.back-link__icon { width: 18px; height: 18px; }
.back-link:hover { color: var(--nk-ink); background: var(--nk-primary-soft); }
.back-link:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 2px; }
@media (prefers-reduced-motion: reduce) { .back-link { transition: none; } }
</style>
