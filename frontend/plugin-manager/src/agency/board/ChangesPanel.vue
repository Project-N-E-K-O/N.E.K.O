<template>
  <div class="cpanel">
    <SessionTrees v-if="row.unlanded" :row="row" />
    <ul v-if="files.length > 1" class="cpanel__list">
      <li v-for="file in files" :key="file.path"><button type="button" class="cpanel__jump" @click="jump(file.path)"><NekoIcon :icon="iconFile" class="cpanel__icon" /><span class="cpanel__path">{{ file.path }}</span><FileLines :file="file" /></button></li>
    </ul>
    <section v-for="file in files" :key="file.path" class="cpanel__file" :data-file="file.path">
      <h3><span class="cpanel__path">{{ file.path }}</span><FileLines :file="file" /></h3>
      <div v-if="patchesOf(file.path).length" class="cpanel__diffs"><DiffBlock v-for="(patch, index) in patchesOf(file.path)" :key="index" :patch="patch" :room="60" /></div>
      <p v-else class="cpanel__none">{{ t('board.overview.noPatch') }}</p>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, shallowRef } from 'vue'
import { iconFile } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { getCommissionDiff, getCommissionFileDiff } from '@/api/console'
import type { CommissionDiffFileSummary } from '@/api/console'
import FileLines from './FileLines.vue'
import SessionTrees from './SessionTrees.vue'
import type { TaskView } from './task'
import DiffBlock from '../components/DiffBlock.vue'
import type { FileChange, SessionRow } from '../journal/types'
import { useWords } from '../words'

/**
 * What it changed, file by file, in one view. Of a familiar that works in a copy of its own the host knows how each file
 * is in the end; of the others there is what each step changed, one after the other.
 */
const props = defineProps<{ row: SessionRow; commission: string; task: TaskView }>()
const { t } = useWords()
const whole = shallowRef<CommissionDiffFileSummary[] | null>(null)
const read = reactive(new Map<string, string>())
const STATUS: Record<string, FileChange['status']> = { A: 'added', D: 'deleted', R: 'renamed', added: 'added', deleted: 'deleted', renamed: 'renamed' }
const files = computed<FileChange[]>(() => (whole.value
  ? whole.value.map((file) => ({ path: file.path, status: STATUS[file.status] ?? 'modified', added: file.binary ? null : file.additions ?? null, deleted: file.binary ? null : file.deletions ?? null }))
  : props.task.files))
const patchesOf = (path: string) => (whole.value ? [read.get(path)].filter((patch): patch is string => Boolean(patch)) : props.task.patches.get(path) ?? [])
/** Read one after the other: a familiar may have touched many. */
const MOST = 40
onMounted(async () => {
  try {
    const found = await getCommissionDiff(props.commission)
    if (!found.available || !found.files.length) return
    whole.value = found.files
    for (const file of found.files.slice(0, MOST)) {
      if (file.binary) continue
      const { patch } = await getCommissionFileDiff(props.commission, file.path)
      if (patch) read.set(file.path, patch)
    }
  } catch {
    // What its steps changed is here all the same.
  }
})
function jump(path: string) {
  const target = document.querySelector<HTMLElement>(`.cpanel__file[data-file="${CSS.escape(path)}"]`)
  target?.scrollIntoView({ block: 'start', behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })
}
</script>

<style scoped>
.cpanel { display: grid; grid-template-columns: minmax(0, 1fr); row-gap: 24px; }
.cpanel__list { display: grid; row-gap: 2px; margin: 0; padding: 0 0 20px; border-bottom: 1px solid var(--nk-line); list-style: none; }
.cpanel__jump { display: flex; align-items: center; gap: 8px; width: calc(100% + 16px); min-height: 30px; margin-inline: -8px; padding: 0 8px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; text-align: start; }
.cpanel__jump:hover { background: var(--nk-primary-soft); }
.cpanel__icon { width: 14px; height: 14px; color: var(--nk-ink-3); }
.cpanel__path { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: 400 12.5px/1.5 var(--nk-font-mono); letter-spacing: 0; }
.cpanel__file { scroll-margin-top: 12px; }
.cpanel__file h3 { display: flex; align-items: center; gap: 12px; margin: 0 0 10px; }
.cpanel__file h3 .cpanel__path { font-weight: 500; }
.cpanel__diffs { display: grid; row-gap: 8px; }
.cpanel__none { margin: 0; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
