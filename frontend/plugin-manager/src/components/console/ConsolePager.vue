<template>
  <!-- Two small secondary buttons and where you are: "Previous · 2 / 4 · Next". -->
  <nav v-if="pages > 1" class="console-pager" :aria-label="label">
    <el-button size="small" :disabled="page <= 1" data-pager="prev" @click="emit('update:page', page - 1)">
      <ConsoleIcon name="chevronLeft" class="console-pager__icon" />
      <span>{{ prevLabel }}</span>
    </el-button>
    <span class="console-pager__at" aria-live="polite">{{ at ?? `${page} / ${pages}` }}</span>
    <el-button size="small" :disabled="page >= pages" data-pager="next" @click="emit('update:page', page + 1)">
      <span>{{ nextLabel }}</span>
      <ConsoleIcon name="chevronRight" class="console-pager__icon" />
    </el-button>
  </nav>
</template>

<script setup lang="ts">
import ConsoleIcon from './ConsoleIcon.vue'

defineProps<{
  page: number
  pages: number
  label: string
  prevLabel: string
  nextLabel: string
  /** Said instead of "2 / 4": how many pages there are is not known. */
  at?: string
}>()
const emit = defineEmits<{ 'update:page': [page: number] }>()
</script>

<style scoped>
.console-pager { display: flex; justify-content: center; align-items: center; gap: var(--nk-s-4); margin-top: var(--nk-s-8); }
.console-pager__at { color: var(--nk-ink-2); font-family: var(--nk-font-num); font-size: var(--nk-fs-md); font-variant-numeric: tabular-nums; }
.console-pager__icon { font-size: 14px; }
.console-pager :deep(.el-button > span) { display: inline-flex; align-items: center; gap: 4px; }
</style>
