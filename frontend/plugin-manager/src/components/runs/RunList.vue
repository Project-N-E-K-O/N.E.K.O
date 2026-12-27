<template>
  <div
    ref="listElement"
    class="run-list"
    data-yui-guide-id="runs-table"
    :aria-label="t('runs.title')"
  >
    <div class="run-list__columns" aria-hidden="true">
      <span>{{ t('runs.status') }}</span>
      <span>{{ t('runs.entryId') }}</span>
      <span>{{ t('runs.updatedAt') }}</span>
    </div>
    <div class="run-list__rows">
      <button
        v-for="(run, index) in runs"
        :key="run.run_id"
        type="button"
        class="run-row"
        :data-run-id="run.run_id"
        :aria-pressed="run.run_id === selectedId"
        :tabindex="hasSelectionInList ? (run.run_id === selectedId ? 0 : -1) : index === 0 ? 0 : -1"
        aria-controls="run-detail-panel"
        @click="$emit('select', run.run_id)"
        @keydown="navigate($event, run.run_id)"
      >
        <RunStatusBadge :status="run.status" />
        <span class="run-row__main">
          <span class="run-row__name" :title="run.entry_id">{{ run.entry_id }}</span>
          <span class="run-row__identity" :title="`${run.plugin_id} · ${run.run_id}`">
            {{ run.plugin_id }} · #{{ run.run_id.slice(-6) }}
          </span>
        </span>
        <time class="run-row__time" :title="formatRunTimestamp(run.updated_at)">{{
          formatRunTimestamp(run.updated_at, true)
        }}</time>
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { RunRecord } from '@/api/runs'
import { formatRunTimestamp } from '@/utils/runDisplay'
import RunStatusBadge from './RunStatusBadge.vue'

const props = defineProps<{ runs: RunRecord[]; selectedId: string | null }>()
defineEmits<{ select: [id: string] }>()
const { t } = useI18n()
const listElement = ref<HTMLElement>()
const hasSelectionInList = computed(() => props.runs.some((run) => run.run_id === props.selectedId))

function buttons() {
  return Array.from(
    listElement.value?.querySelectorAll<HTMLButtonElement>('button[data-run-id]') ?? []
  )
}

function navigate(event: KeyboardEvent, id: string) {
  if (!['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const entries = buttons()
  const index = props.runs.findIndex((run) => run.run_id === id)
  const next =
    event.key === 'Home'
      ? 0
      : event.key === 'End'
        ? entries.length - 1
        : Math.max(0, Math.min(entries.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1)))
  entries[next]?.focus()
}

defineExpose({
  focusSelected() {
    const button =
      buttons().find((button) => button.dataset.runId === props.selectedId) ?? buttons()[0]
    button?.focus({ preventScroll: true })
    button?.scrollIntoView?.({ block: 'nearest' })
  },
})
</script>

<style scoped>
/* One set of columns for the head and every row (subgrid, their side padding part of the outer two). A long state
   breaks between its words before it takes the room of the entry's name. */
.run-list {
  display: grid;
  grid-template-columns: minmax(min-content, max-content) minmax(80px, 1fr) auto;
  align-content: start;
  min-width: 0;
}

.run-list__columns,
.run-row {
  display: grid;
  grid-column: 1 / -1;
  grid-template-columns: subgrid;
  align-items: center;
  column-gap: var(--nk-s-2);
}

.run-row > .run-status {
  min-width: 64px;
  max-width: 132px;
}

/* A heading keeps to one line. */
.run-list__columns > span {
  white-space: nowrap;
}

.run-list__columns > span:not(:last-child) {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.run-list__columns {
  position: sticky;
  top: 0;
  z-index: 1;
  min-height: 34px;
  padding-inline: var(--nk-s-5);
  background: color-mix(in srgb, var(--nk-surface-solid) 90%, var(--nk-surface-sunken));
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  border-bottom: 1px solid var(--nk-line);
}

.run-list__columns span:last-child {
  text-align: end;
}

.run-list__rows {
  display: grid;
  grid-column: 1 / -1;
  grid-template-columns: subgrid;
  row-gap: 2px;
  column-gap: var(--nk-s-2);
  padding: var(--nk-s-2);
}

.run-row {
  position: relative;
  width: 100%;
  min-height: 54px;
  padding: var(--nk-s-2) var(--nk-s-3);
  border: 0;
  border-radius: var(--run-radius);
  background: transparent;
  color: var(--nk-ink);
  font: inherit;
  text-align: start;
  cursor: pointer;
  transition:
    background-color var(--nk-t-fast) var(--nk-ease),
    box-shadow var(--nk-t-fast) var(--nk-ease);
}

.run-row + .run-row::before {
  content: '';
  position: absolute;
  top: -1px;
  inset-inline: var(--nk-s-3);
  height: 1px;
  background: color-mix(in srgb, var(--nk-line) 50%, transparent);
  pointer-events: none;
}

.run-row:hover,
.run-row[aria-pressed='true'] {
  z-index: 1;
}

.run-row:hover::before,
.run-row[aria-pressed='true']::before,
.run-row:hover + .run-row::before,
.run-row[aria-pressed='true'] + .run-row::before {
  opacity: 0;
}

.run-row:hover {
  background: color-mix(in srgb, var(--nk-primary-soft) 55%, transparent);
}

.run-row[aria-pressed='true'] {
  background: var(--nk-primary-soft);
  box-shadow: inset 3px 0 0 var(--nk-primary);
}

.run-row:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: -2px;
}

.run-row__main {
  min-width: 0;
  display: grid;
  gap: 2px;
}

.run-row__name {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink);
  line-height: 1.4;
}

.run-row__identity {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-3);
  line-height: 1.4;
}

.run-row__name,
.run-row__identity {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.run-row__time {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  line-height: 1.4;
  letter-spacing: 0;
  color: var(--nk-ink-2);
  font-variant-numeric: tabular-nums;
  text-align: end;
  white-space: nowrap;
}

/* A phone's width: no room to promise the entry its 80px. */
@container run-workbench (max-width: 380px) {
  .run-list {
    grid-template-columns: minmax(min-content, 0.77fr) minmax(0, 2fr) auto;
  }

  .run-list__columns,
  .run-list__rows,
  .run-row {
    column-gap: 6px;
  }

  .run-list__columns {
    padding-inline: var(--nk-s-3);
  }

  .run-row {
    padding-inline: var(--nk-s-2);
  }

  .run-row > .run-status {
    min-width: 52px;
  }

  /* Japanese breaks anywhere: room for five characters keeps its longest state to two lines (キャンセル / 要求済み). */
  .run-row > .run-status:lang(ja) {
    min-width: 78px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .run-row {
    transition: none;
  }
}
</style>
