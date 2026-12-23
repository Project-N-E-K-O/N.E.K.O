<template>
  <section
    class="run-output"
    data-yui-guide-id="runs-export-section"
    aria-labelledby="runs-output-title"
    :aria-busy="resource.phase === 'loading'"
  >
    <header class="output-heading">
      <h3 id="runs-output-title">
        <span class="nk-capbox">{{ t('runs.outputTitle') }}</span>
      </h3>
      <span v-if="resource.loaded" class="output-count nk-capbox">{{ items.length }}</span>
    </header>
    <div v-if="resource.error" class="output-feedback" role="alert">
      <span class="output-feedback__text">{{ t(resource.error) }}</span>
      <el-button size="small" @click="$emit('retry')">{{ t('runs.retry') }}</el-button>
    </div>
    <p v-if="!resource.loaded && !resource.error" class="output-empty" role="status">
      {{ t('runs.loadingOutputs') }}
    </p>
    <p
      v-else-if="resource.loaded && items.length === 0"
      class="output-empty"
      data-testid="run-output-empty"
    >
      <el-icon aria-hidden="true"><FileIcon /></el-icon>
      <span>{{ t('runs.noExport') }}</span>
    </p>
    <div
      v-if="resource.loaded && items.length"
      class="output-items"
      data-yui-guide-id="runs-export-table"
    >
      <details v-for="item in items" :key="item.export_item_id" class="output-item" open>
        <summary class="output-item__header">
          <el-icon class="output-item__icon" aria-hidden="true"><FileIcon /></el-icon>
          <span class="output-item__label">
            <span>{{ item.label || item.description || typeLabel(item) }}</span>
            <span v-if="item.label || item.description" class="output-item__type">{{
              typeLabel(item)
            }}</span>
          </span>
          <time :title="formatRunTimestamp(item.created_at)">{{
            formatRunTimestamp(item.created_at, true)
          }}</time>
          <el-icon class="output-chevron" aria-hidden="true"><ChevDownIcon /></el-icon>
        </summary>
        <RunOutputReader
          :model="readerFor(item.export_item_id)"
          :active="expandedId !== item.export_item_id"
          @expand="expandedId = item.export_item_id"
        />
      </details>
    </div>
    <el-dialog
      v-model="expanded"
      fullscreen
      append-to-body
      destroy-on-close
      :title="expandedItem?.label || expandedItem?.description || t('runs.outputTitle')"
      class="run-output-dialog"
    >
      <RunOutputReader
        v-if="expandedItem"
        :key="expandedItem.export_item_id"
        :model="readerFor(expandedItem.export_item_id)"
        full-screen
      />
    </el-dialog>
  </section>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, shallowReactive, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconChevDown, iconFile } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import type { ExportItem } from '@/api/runs'
import type { RunResourceState } from '@/composables/useRunWorkbench'
import { formatRunTimestamp } from '@/utils/runDisplay'
import RunOutputReader from './RunOutputReader.vue'
import {
  createRunOutputReader,
  type RunOutputReader as ReadingSession,
} from '@/composables/useRunOutputReader'
const ChevDownIcon = nekoElIcon(iconChevDown)
const FileIcon = nekoElIcon(iconFile)

const props = defineProps<{ items: ExportItem[]; resource: RunResourceState }>()
defineEmits<{ retry: [] }>()
const { t } = useI18n()

function typeLabel(item: ExportItem) {
  return typeof item.type === 'string' ? item.type.toUpperCase() : t('common.unknown')
}

const readers = shallowReactive(new Map<string, ReadingSession>())
watch(
  () => props.items,
  (items) => {
    const current = new Set(items.map((item) => item.export_item_id))
    for (const [id, reader] of readers)
      if (!current.has(id)) {
        reader.dispose()
        readers.delete(id)
      }
    for (const item of items) {
      const previous = readers.get(item.export_item_id)
      if (previous) previous.update(item)
      else readers.set(item.export_item_id, createRunOutputReader(item))
    }
  },
  { immediate: true, flush: 'sync' }
)

function readerFor(id: string) {
  return readers.get(id)!
}

onUnmounted(() => {
  for (const reader of readers.values()) reader.dispose()
})

const expandedId = ref<string | null>(null)
const expandedItem = computed(() =>
  props.items.find((item) => item.export_item_id === expandedId.value)
)
const expanded = computed({
  get: () => !!expandedItem.value,
  set: (value) => {
    if (!value) expandedId.value = null
  },
})
</script>

<style scoped>
.run-output {
  margin-top: var(--nk-s-4);
  min-width: 0;
}

.output-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  margin-bottom: var(--nk-s-3);
}

.output-heading h3 {
  display: inline-flex;
  align-items: center;
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
  margin: 0;
}

.output-count {
  color: var(--nk-ink-3);
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
}

.output-empty {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  margin: 0;
  padding: var(--nk-s-3) 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.output-feedback {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: var(--nk-s-2) var(--nk-s-3);
  align-items: center;
  margin-bottom: var(--nk-s-3);
  padding: var(--nk-s-2) var(--nk-s-3);
  border: 1px solid var(--nk-card-edge);
  border-inline-start: 3px solid var(--nk-warn);
  border-radius: var(--run-radius);
  background: var(--nk-surface-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.output-feedback__text {
  color: var(--nk-warn);
  font-weight: 500;
  -webkit-user-select: text;
  user-select: text;
}

.output-items {
  display: grid;
  gap: var(--nk-s-3);
}

.output-item {
  min-width: 0;
  border-radius: var(--run-radius);
  overflow: clip;
  border: 1px solid var(--nk-card-edge);
  background: var(--nk-surface-2);
}

.output-item__header {
  list-style: none;
  display: grid;
  grid-template-columns: 16px minmax(0, 1fr) auto 16px;
  align-items: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-2) var(--nk-s-4);
  min-height: 38px;
  box-sizing: border-box;
  background: color-mix(in srgb, var(--nk-surface-sunken) 55%, transparent);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink);
  cursor: pointer;
  transition: background-color var(--nk-t-fast) var(--nk-ease);
}

.output-item__header::-webkit-details-marker {
  display: none;
}

.output-item__header:hover {
  background: var(--nk-primary-soft);
}

.output-item[open] > .output-item__header {
  border-bottom: 1px solid var(--nk-line);
}

.output-item__icon {
  color: var(--nk-ink-2);
}

.output-item__label {
  min-width: 0;
  overflow-wrap: anywhere;
}

.output-item__header:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: -2px;
  border-radius: var(--run-radius);
}

/* chev-down: points right while folded, down when open */
.output-chevron {
  color: var(--nk-ink-3);
  transform: rotate(-90deg);
  transition: transform var(--nk-t-fast) var(--nk-ease);
}

.output-item[open] .output-chevron {
  transform: none;
}

.output-item__type {
  display: inline-block;
  white-space: nowrap;
  margin-inline-start: var(--nk-s-2);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-weight: 400;
  letter-spacing: 0;
  color: var(--nk-ink-3);
}

.output-item__type::before {
  content: '· ';
  color: var(--nk-ink-3);
}

.output-item__header time {
  color: var(--nk-ink-2);
  margin-inline-start: auto;
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 400;
  letter-spacing: 0;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* The page (or reading dialog) owns vertical scrolling, not individual outputs. */
:global(.run-output-dialog) {
  display: flex;
  flex-direction: column;
  --run-radius: var(--nk-r-row);
}

:global(.run-output-dialog .el-dialog__header) {
  margin: 0;
  padding: var(--nk-s-4) var(--nk-s-6);
  border-bottom: 1px solid var(--nk-line);
}

:global(.run-output-dialog .el-dialog__body) {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 0;
}

@media (prefers-reduced-motion: reduce) {
  .output-item__header,
  .output-chevron {
    transition: none;
  }
}
</style>
