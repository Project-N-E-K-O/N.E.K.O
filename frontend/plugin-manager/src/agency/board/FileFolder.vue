<template>
  <span class="folder" :class="{ 'folder--here': here }">
    <span v-if="said" class="folder__said" role="status" @pointerenter="titleWhenCut">{{ said }}</span>
    <button v-if="here" type="button" class="nk-btn nk-btn--sm nk-btn--secondary" :aria-disabled="busy || undefined" data-testid="file-folder-here" @click="open"><span>{{ t('board.file.folder') }}</span></button>
    <button v-else type="button" class="folder__open" :aria-disabled="busy || undefined" data-testid="file-folder" @click="open">{{ t('board.file.folder') }}</button>
  </span>
</template>

<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { consoleErrorCode, openCommissionArtifactFolder } from '@/api/console'
import { titleWhenCut } from '@/utils/cutTitle'
import { useWords } from '../words'

/** Shows where a file lies, in the system's own window: for what cannot be seen here, or is to be opened with something else. `here`: where nothing else is to be seen, as what there is to do. */
const props = defineProps<{ commission: string; item: string; here?: boolean }>()
const { t } = useWords()
const busy = ref(false)
const said = ref('')
let quiet = 0
onBeforeUnmount(() => window.clearTimeout(quiet))
const WHY: Record<string, string> = { place_missing: 'board.file.folderGone', remote_backend: 'board.file.folderElsewhere' }
async function open() {
  // (Never disabled: the keys would go nowhere after that, and Esc is to lead back from here.)
  if (busy.value) return
  busy.value = true
  window.clearTimeout(quiet)
  said.value = ''
  try {
    await openCommissionArtifactFolder(props.commission, props.item)
  } catch (failure) {
    said.value = t(WHY[consoleErrorCode(failure) ?? ''] ?? 'board.file.folderFailed')
    quiet = window.setTimeout(() => { said.value = '' }, 5000)
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
.folder { display: flex; align-items: baseline; gap: 8px; min-width: 0; margin-inline-start: auto; }
/* What is in the way of it is said under it: it does not move for that. */
.folder--here { flex-direction: column-reverse; align-items: center; margin-inline-start: 0; }
.folder__said { min-width: 0; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-warn); font: var(--nk-type-hint); }
.folder__open { flex: none; height: 28px; margin-inline-end: -8px; padding: 0 8px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .1em); }
.folder__open:hover { background: var(--nk-primary-soft); color: var(--nk-hover-ink); }
.folder__open[aria-disabled="true"] { cursor: default; opacity: .6; }
</style>
