<template>
  <div class="cpanel">
    <SessionTrees :row="row" />
    <ul v-if="files.length > 1" class="cpanel__list">
      <li v-for="file in files" :key="file.path"><button type="button" class="cpanel__jump" @click="jump(file.path)"><NekoIcon :icon="iconFile" class="cpanel__icon" /><span class="cpanel__path">{{ file.path }}</span><FileLines :file="file" /></button></li>
    </ul>
    <section v-for="file in files" :key="file.path" class="cpanel__file" :data-file="file.path">
      <h3><span class="cpanel__path">{{ file.path }}</span><FileLines :file="file" /></h3>
      <FilePatch v-if="whole" :key="round" :get="() => inTurn(file.path)" />
      <div v-else-if="task.patches.get(file.path)?.length" class="cpanel__diffs"><DiffBlock v-for="(patch, index) in task.patches.get(file.path)" :key="index" :patch="patch" :room="60" /></div>
      <p v-else class="cpanel__none">{{ t('board.overview.noPatch') }}</p>
    </section>
    <p v-if="partly" class="cpanel__none">{{ t('board.overview.partly') }}</p>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef } from 'vue'
import { iconFile } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { getCommissionDiff, getCommissionFileDiff } from '@/api/console'
import type { CommissionDiffFileSummary, CommissionFileDiff } from '@/api/console'
import FileLines from './FileLines.vue'
import FilePatch from './FilePatch.vue'
import { useReread } from './reread'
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
const partly = ref(false)
const STATUS: Record<string, FileChange['status']> = { A: 'added', D: 'deleted', R: 'renamed', added: 'added', deleted: 'deleted', renamed: 'renamed' }
const files = computed<FileChange[]>(() => (whole.value
  ? whole.value.map((file) => ({ path: file.path, status: STATUS[file.status] ?? 'modified', added: file.binary ? null : file.additions ?? null, deleted: file.binary ? null : file.deletions ?? null }))
  : props.task.files))
/** Read one after the other, the one scrolled to last before the rest: a familiar may have touched many. */
const waiting: (() => Promise<void>)[] = []
let busy = false
function inTurn(path: string) {
  return new Promise<CommissionFileDiff>((resolve, reject) => {
    waiting.push(() => getCommissionFileDiff(props.commission, path).then(resolve, reject))
    void go()
  })
}
async function go() {
  if (busy) return
  busy = true
  for (let next = waiting.pop(); next; next = waiting.pop()) await next()
  busy = false
}
onBeforeUnmount(() => { waiting.length = 0 })
/** Which reading of it this is: what is shown of each file belongs to one. */
const round = ref(0)
const AT_WORK = new Set(['queued', 'working', 'waiting_user', 'resting'])
/** The host has it on record once the commission is over, and it may be another once the copy was merged. Until then what its steps changed is here. */
useReread(
  () => [props.commission, AT_WORK.has(props.row.commission?.status ?? ''), props.row.tree].join('|'),
  () => getCommissionDiff(props.commission),
  (found) => {
    if (!found.available || !found.files.length) return
    whole.value = found.files
    partly.value = found.truncated === true
    round.value += 1
  },
)
/** At once: what lies between is read as it is passed, and would move the place that is gone to. */
function jump(path: string) {
  document.querySelector<HTMLElement>(`.cpanel__file[data-file="${CSS.escape(path)}"]`)?.scrollIntoView({ block: 'start' })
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
