<template>
  <li class="task" :data-task="task.id" :data-status="task.status">
    <span class="num">#{{ task.id }}</span>
    <div class="body">
      <div class="line">
        <span class="subject">{{ task.subject }}</span>
        <el-tag size="small" :type="TAGS[task.status] ?? 'info'" disable-transitions>{{ statusWord }}</el-tag>
      </div>
      <p v-if="meta" class="meta">{{ meta }}</p>
      <!-- The brief is read when it is wanted: a team's list may hold long ones. -->
      <details v-if="task.description" class="brief" data-testid="team-task-brief">
        <summary><span class="caret" aria-hidden="true" />{{ tt('teamTasks.brief') }}</summary>
        <div class="brief-body">
          <p class="brief-text">{{ task.description }}</p>
          <p v-if="task.description_cut" class="cut">{{ tt('teamTasks.briefCut') }}</p>
        </div>
      </details>
    </div>
  </li>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { TeamTask } from '@/api/console'
import { openBlockers } from './teamTasks'
import { injectTeamTaskWords } from './teamTaskWords'

/**
 * One task of the list a leader shares with its team: what it is, how it stands, who took it,
 * what it waits for, and the brief, folded. `owner` is how the one that took it is named; left
 * out where the task is shown under that one already.
 */
const props = defineProps<{ task: TeamTask; tasks: TeamTask[]; owner?: string }>()
const tt = injectTeamTaskWords()

const TAGS: Record<string, 'primary' | 'success' | 'info'> = { in_progress: 'primary', completed: 'success', pending: 'info' }

const statusWord = computed(() => (props.task.status in TAGS ? tt(`teamTasks.statuses.${props.task.status}`) : props.task.status))
const meta = computed(() => {
  const parts: string[] = []
  if (props.owner !== undefined) parts.push(props.owner || tt('teamTasks.nobody'))
  if (props.task.status === 'pending') {
    const waits = openBlockers(props.task, props.tasks)
    parts.push(waits.length ? tt('teamTasks.waitsFor', { ids: waits.map(id => `#${id}`).join(' ') }) : tt('teamTasks.ready'))
  }
  return parts.join(' · ')
})
</script>

<style scoped>
.task { display: grid; grid-template-columns: 2.6em minmax(0, 1fr); column-gap: var(--nk-s-2); padding: var(--nk-s-2) 0; border-top: 1px solid var(--nk-card-edge); }
.task:first-child { border-top: 0; }
.num { padding-top: 2px; font-family: var(--nk-font-num); font-size: var(--nk-fs-sm); font-variant-numeric: tabular-nums; letter-spacing: 0; color: var(--nk-ink-2); }
.body { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.line { display: flex; align-items: baseline; gap: var(--nk-s-2); }
.subject { flex: 1; min-width: 0; font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); color: var(--nk-ink); overflow-wrap: anywhere; }
.line :deep(.el-tag) { flex: none; }
[data-status="completed"] .subject { color: var(--nk-ink-2); }
.meta { margin: 0; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); color: var(--nk-ink-2); }
.brief { margin-top: 2px; interpolate-size: allow-keywords; }
.brief summary {
  display: inline-flex; align-items: center; gap: 6px; width: fit-content; margin-left: -6px; padding: 1px 6px;
  border-radius: var(--nk-r-row); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); font-weight: 500;
  color: var(--nk-primary-ink); cursor: pointer; list-style: none; user-select: none;
  transition: background-color var(--nk-t-fast) var(--nk-ease), scale var(--nk-t-fast) var(--nk-ease);
}
.brief summary::-webkit-details-marker { display: none; }
.brief summary:hover { background: var(--nk-primary-soft); }
.brief summary:active { scale: .97; }
.brief summary:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 1px; }
.caret { width: 6px; height: 6px; border-right: 1.5px solid currentColor; border-bottom: 1.5px solid currentColor; transform: rotate(-45deg); transition: transform var(--nk-t-base) var(--nk-ease); }
.brief[open] .caret { transform: rotate(45deg); }
.brief::details-content {
  block-size: 0; opacity: 0; overflow: clip;
  transition: block-size var(--nk-t-base) var(--nk-ease), opacity var(--nk-t-fast) var(--nk-ease), content-visibility var(--nk-t-base) allow-discrete;
}
.brief[open]::details-content { block-size: auto; opacity: 1; }
.brief-body { margin-top: var(--nk-s-1); padding: var(--nk-s-2) var(--nk-s-3); border-radius: var(--nk-r-ctl); background: var(--nk-surface-sunken); }
.brief-text { margin: 0; max-height: 280px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); line-height: 1.7; color: var(--nk-ink); }
.cut { margin: var(--nk-s-1) 0 0; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); color: var(--nk-ink-2); }
@media (prefers-reduced-motion: reduce) {
  .brief::details-content, .caret, .brief summary { transition: none; }
}
</style>
