<template>
  <section v-loading="loading" class="panel">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" />
    <div class="heading">
      <div>
        <p class="muted">{{ t('power.space.notes.hint') }}</p>
        <p v-if="spaceStatusLine" class="muted small status-line" data-testid="notes-space-status">{{ spaceStatusLine }}</p>
      </div>
      <div class="tools">
        <el-button v-if="!readonly" size="small" :loading="tidying" data-testid="notes-tidy" @click="runTidy">{{ t('power.space.notes.tidy') }}</el-button>
        <el-button size="small" data-testid="notes-index" @click="showIndex">{{ t('power.space.notes.index') }}</el-button>
        <el-button size="small" data-testid="notes-removed" @click="showRemoved">{{ t('power.space.notes.removed') }}</el-button>
        <el-button v-if="!readonly" size="small" type="primary" data-testid="notes-add" @click="create">{{ t('power.space.notes.add') }}</el-button>
      </div>
    </div>
    <p v-if="statusNote" class="muted small tidy-note" role="status" data-testid="notes-tidy-note">{{ statusNote }}</p>

    <el-empty v-if="!loading && !entries.length" :description="t('power.space.notes.empty')" />
    <table v-else class="rows">
      <thead>
        <tr>
          <th>{{ t('power.space.notes.title') }}</th>
          <th>{{ t('power.space.notes.status') }}</th>
          <th>{{ t('power.space.notes.confidence') }}</th>
          <th>{{ t('power.space.notes.seen') }}</th>
          <th />
        </tr>
      </thead>
      <tbody>
        <tr v-for="entry in entries" :key="entry.id" :data-entry="entry.id">
          <td>
            <div class="title">{{ entry.title }}</div>
            <div v-if="entry.description" class="muted small">{{ entry.description }}</div>
          </td>
          <td>
            <el-tag :type="statusType(entry.status)" size="small" effect="plain">{{ label('statuses', entry.status) }}</el-tag>
            <div v-if="entry.outdated" class="muted small">{{ entry.outdated }}</div>
          </td>
          <td class="muted">{{ label('confidences', entry.confidence || 'none') }}</td>
          <td class="muted">{{ t('power.space.notes.seenTimes', { count: entry.seen }) }}</td>
          <td class="act">
            <el-button
              v-if="!readonly && (entry.status === 'pending' || entry.status === 'expired')"
              size="small"
              type="primary"
              plain
              :loading="confirmingId === entry.id"
              :data-confirm-entry="entry.id"
              @click="confirmEntry(entry)"
            >{{ t('power.space.notes.confirm') }}</el-button>
            <el-button size="small" @click="open(entry)">{{ t('power.space.notes.open') }}</el-button>
            <el-button v-if="!readonly" size="small" type="danger" plain @click="askRemove(entry)">{{ t('power.space.notes.remove') }}</el-button>
          </td>
        </tr>
      </tbody>
    </table>

    <el-dialog v-model="editing" :title="t(form.id ? 'power.space.notes.edit' : 'power.space.notes.create')" width="640px">
      <!-- Of an archived project they are shown as they were: nothing of them is changed. -->
      <el-form label-position="top" :disabled="readonly" @submit.prevent>
        <el-form-item :label="t('power.space.notes.title')">
          <el-input v-model="form.title" maxlength="200" data-testid="note-title" />
        </el-form-item>
        <el-form-item :label="t('power.space.notes.description')">
          <el-input v-model="form.description" maxlength="300" data-testid="note-description" />
        </el-form-item>
        <el-form-item :label="t('power.space.notes.kind')">
          <el-select v-model="form.kind" :aria-label="t('power.space.notes.kind')">
            <el-option v-for="kind in KINDS" :key="kind" :value="kind" :label="label('kinds', kind)" />
          </el-select>
        </el-form-item>
        <el-form-item :label="t('power.space.notes.content')">
          <el-input v-model="form.content" type="textarea" :autosize="{ minRows: 6, maxRows: 18 }" data-testid="note-content" />
        </el-form-item>
        <el-form-item v-if="form.evidence.length" :label="t('power.space.notes.evidence')">
          <ul class="evidence"><li v-for="path in form.evidence" :key="path">{{ path }}</li></ul>
        </el-form-item>
      </el-form>
      <el-alert v-if="formError" :title="formError" type="error" :closable="false" show-icon />
      <template #footer>
        <el-button text @click="editing = false">{{ t('common.cancel') }}</el-button>
        <el-button v-if="!readonly" type="primary" :loading="saving" data-testid="note-save" @click="save">{{ t('power.space.notes.save') }}</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="removing" :title="t('power.space.notes.removeTitle')" width="440px">
      <p>{{ target?.title }}</p>
      <p class="muted">{{ t('power.space.notes.removeText') }}</p>
      <template #footer>
        <el-button text @click="removing = false">{{ t('common.cancel') }}</el-button>
        <el-button type="danger" :loading="saving" data-testid="note-remove-confirm" @click="remove">{{ t('power.space.notes.remove') }}</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="reading" :title="readingTitle" width="640px">
      <p class="muted">{{ readingHint }}</p>
      <template v-if="readingMode === 'removed'">
        <p v-if="!removedTitles.length" class="muted" data-testid="notes-read">{{ t('power.space.notes.removedEmpty') }}</p>
        <ul v-else class="removed-list" data-testid="notes-read">
          <li v-for="title in removedTitles" :key="title" class="removed-row">
            <span class="removed-title">{{ title }}</span>
            <el-button
              v-if="!readonly"
              size="small"
              :loading="unremovingTitle === title"
              :data-unremove="title"
              @click="restoreRemoved(title)"
            >{{ t('power.space.notes.restoreRemoved') }}</el-button>
          </li>
        </ul>
      </template>
      <pre v-else class="plain" data-testid="notes-read">{{ readingText }}</pre>
    </el-dialog>
  </section>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  confirmSpaceEntry, deleteEntry, editEntry, fileEntry, getSpaceStatus, listEntries, listRemoved, readEntry, readIndex,
  tidySpace, unremoveSpaceNote,
} from '@/api/console'
import type { SpaceEntry, SpaceScope, SpaceStatus } from '@/api/console'
import { describeConsoleError } from '../powerFormat'

const props = defineProps<{ scope: SpaceScope; readonly?: boolean }>()
const KINDS = ['lesson', 'reflection', 'reference', 'progress']
const { t, te, locale } = useI18n()
const entries = ref<SpaceEntry[]>([])
const loading = ref(false)
const saving = ref(false)
const tidying = ref(false)
const confirmingId = ref('')
const unremovingTitle = ref('')
const spaceStatus = ref<SpaceStatus | null>(null)
const statusNote = ref('')
const error = ref('')
const editing = ref(false)
const removing = ref(false)
const reading = ref(false)
const readingMode = ref<'text' | 'removed'>('text')
const removedTitles = ref<string[]>([])
const readingTitle = ref('')
const readingHint = ref('')
const readingText = ref('')
const formError = ref('')
const target = ref<SpaceEntry | null>(null)
const form = reactive({ id: '', title: '', description: '', kind: 'lesson', content: '', evidence: [] as string[] })
let turn = 0
// Counts the scopes the user has been to: what was asked for in one is not shown in the next.
let scopeTurn = 0
// Where the editor, and the entry to remove, were opened.
let formScope: SpaceScope = {}
let targetScope: SpaceScope = {}

const spaceStatusLine = computed(() => {
  const status = spaceStatus.value
  if (!status) return ''
  if (status.tidying) return t('power.space.notes.tidyingNow')
  const key = props.scope.project || '_global'
  const layer = status.layers?.[key] ?? (key.startsWith('stray:') ? status.layers?.['<strays>'] : undefined)
  const at = layer?.at ?? status.upkeep_at
  if (!at) return t('power.space.notes.tidyNever')
  const when = new Date(at * 1000).toLocaleString(locale.value)
  return t('power.space.notes.lastTidy', { time: when })
})

/** The words for a value of the server, or the value itself when the pages have none for it. */
function label(group: 'statuses' | 'confidences' | 'kinds', value: string): string {
  const key = `power.space.notes.${group}.${value}`
  return te(key) ? t(key) : value
}
const statusType = (status: string) => (status === 'active' ? 'success' : status === 'pending' ? 'warning' : 'info')

async function loadStatus() {
  if (props.readonly) return
  const mine = scopeTurn
  try {
    if (typeof getSpaceStatus !== 'function') return
    const res = await getSpaceStatus(props.scope.project || null)
    if (mine === scopeTurn) spaceStatus.value = res?.status ?? null
  } catch {
    // Non-critical diagnostic status; keep table usable even if status probe fails.
  }
}

/** Read the list; `keep` leaves the message of what just failed where it is. */
async function load(keep = false) {
  const mine = ++turn
  loading.value = true
  try {
    const answer = await listEntries(props.scope)
    if (mine !== turn) return
    entries.value = answer.entries
    if (!keep) error.value = ''
  } catch (failure) {
    if (mine === turn) error.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === turn) loading.value = false
  }
  void loadStatus()
}

function create() {
  formScope = { ...props.scope }
  Object.assign(form, { id: '', title: '', description: '', kind: 'lesson', content: '', evidence: [] })
  formError.value = ''
  editing.value = true
}

async function open(entry: SpaceEntry) {
  const mine = scopeTurn
  const scope = { ...props.scope }
  try {
    const whole = (await readEntry(entry.id, scope)).entry
    // The user went to another scope meanwhile: this entry is not one of what is shown now.
    if (mine !== scopeTurn) return
    formScope = scope
    Object.assign(form, {
      id: whole.id, title: whole.title, description: whole.description, kind: whole.type,
      content: whole.content, evidence: [...whole.evidence, ...whole.evidence_outside],
    })
    formError.value = ''
    error.value = ''
    editing.value = true
  } catch (failure) {
    if (mine !== scopeTurn) return
    error.value = describeConsoleError(failure, t, te)
    void load(true)
  }
}

async function save() {
  if (props.readonly) return
  if (!form.title.trim() || !form.content.trim()) {
    formError.value = t('power.space.notes.required')
    return
  }
  saving.value = true
  try {
    const fields = { title: form.title, description: form.description, kind: form.kind, content: form.content }
    // Where the editor was opened: an entry of one scope is not saved into another.
    if (form.id) await editEntry(form.id, fields, formScope)
    else await fileEntry(fields, formScope)
    editing.value = false
    await load()
  } catch (failure) {
    formError.value = describeConsoleError(failure, t, te)
  } finally {
    saving.value = false
  }
}

function askRemove(entry: SpaceEntry) {
  if (props.readonly) return
  targetScope = { ...props.scope }
  target.value = entry
  removing.value = true
}

async function remove() {
  if (!target.value || props.readonly) return
  saving.value = true
  let failed = false
  try {
    await deleteEntry(target.value.id, targetScope)
    error.value = ''
  } catch (failure) {
    failed = true
    error.value = describeConsoleError(failure, t, te)
  } finally {
    saving.value = false
    removing.value = false
    await load(failed)
  }
}

async function confirmEntry(entry: SpaceEntry) {
  if (props.readonly) return
  const mine = scopeTurn
  const scope = { ...props.scope }
  confirmingId.value = entry.id
  statusNote.value = ''
  try {
    await confirmSpaceEntry(entry.id, scope)
    if (mine !== scopeTurn) return
    statusNote.value = t('power.space.notes.confirmed', { title: entry.title })
    await load()
  } catch (failure) {
    if (mine === scopeTurn) error.value = describeConsoleError(failure, t, te)
  } finally {
    if (confirmingId.value === entry.id) confirmingId.value = ''
  }
}

async function runTidy() {
  if (props.readonly || tidying.value) return
  const mine = scopeTurn
  const proj = props.scope.project || null
  tidying.value = true
  statusNote.value = ''
  try {
    const res = await tidySpace(proj)
    if (mine !== scopeTurn) return
    if (res.status) spaceStatus.value = res.status
    const failedLayers = res.failed_layers ?? res.failed ?? []
    const succeededLayers = res.layers ?? []
    if (!res.ran) {
      statusNote.value = t('power.space.notes.tidySkipped', { reason: res.reason || '' })
    } else if (failedLayers.length && !succeededLayers.length) {
      statusNote.value = t('power.space.notes.tidyFailed', { layers: failedLayers.join(', ') })
    } else if (failedLayers.length) {
      statusNote.value = t('power.space.notes.tidyPartial', { layers: failedLayers.join(', ') })
    } else {
      statusNote.value = t('power.space.notes.tidyDone')
    }
    await load()
  } catch (failure) {
    if (mine === scopeTurn) error.value = describeConsoleError(failure, t, te)
  } finally {
    tidying.value = false
  }
}

async function showIndex() {
  const mine = scopeTurn
  try {
    const text = (await readIndex(props.scope)).text
    // Asked for in a scope the user has left.
    if (mine !== scopeTurn) return
    readingMode.value = 'text'
    readingText.value = text
    readingTitle.value = t('power.space.notes.index')
    readingHint.value = t('power.space.notes.indexHint')
    reading.value = true
  } catch (failure) {
    if (mine !== scopeTurn) return
    error.value = describeConsoleError(failure, t, te)
  }
}

async function showRemoved() {
  const mine = scopeTurn
  try {
    const removed = (await listRemoved(props.scope)).removed
    if (mine !== scopeTurn) return
    const titles = removed.map(item => String((item as { title?: unknown })?.title ?? '')).filter(Boolean)
    readingMode.value = 'removed'
    removedTitles.value = titles
    readingText.value = titles.length ? titles.join('\n') : t('power.space.notes.removedEmpty')
    readingTitle.value = t('power.space.notes.removed')
    readingHint.value = t('power.space.notes.removedHint')
    reading.value = true
  } catch (failure) {
    if (mine !== scopeTurn) return
    error.value = describeConsoleError(failure, t, te)
  }
}

async function restoreRemoved(title: string) {
  if (props.readonly || unremovingTitle.value) return
  const mine = scopeTurn
  const scope = { ...props.scope }
  unremovingTitle.value = title
  try {
    await unremoveSpaceNote(title, scope)
    if (mine !== scopeTurn) return
    removedTitles.value = removedTitles.value.filter(item => item !== title)
    statusNote.value = t('power.space.notes.restoredRemoved', { title })
  } catch (failure) {
    if (mine === scopeTurn) error.value = describeConsoleError(failure, t, te)
  } finally {
    if (unremovingTitle.value === title) unremovingTitle.value = ''
  }
}

watch(() => [props.scope.project, props.scope.archive_year], () => {
  scopeTurn++
  // What was open, and what was listed, belongs to the scope the user left.
  entries.value = []
  spaceStatus.value = null
  statusNote.value = ''
  reading.value = false
  editing.value = false
  removing.value = false
  target.value = null
  void load()
}, { immediate: true })
</script>

<style scoped>
.panel { background: var(--nk-card); border: 1px solid var(--nk-card-edge); box-shadow: var(--nk-card-shadow); border-radius: var(--nk-r-card); padding: 18px 20px; }
.heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
.tools { display: flex; flex-wrap: wrap; gap: 8px; flex: none; }
.tools .el-button + .el-button { margin-left: 0; }
.muted { color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; margin: 0; }
.small { font-size: var(--nk-fs-xs); }
.status-line { margin-top: 4px; }
.tidy-note { margin-top: 8px; color: var(--nk-primary-ink); }
.rows { width: 100%; border-collapse: collapse; margin-top: 12px; }
.rows th, .rows td { text-align: left; padding: 10px 8px; border-top: 1px solid var(--nk-card-edge); vertical-align: top; }
.rows th { border-top: 0; font-weight: 500; font-size: var(--nk-fs-sm); color: var(--nk-ink-2); }
.title { font-weight: 500; overflow-wrap: anywhere; }
.act { text-align: right; white-space: nowrap; }
.act .el-button + .el-button { margin-left: 6px; }
.evidence { margin: 0; padding-left: 18px; font-size: var(--nk-fs-xs); overflow-wrap: anywhere; }
.plain { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; font-size: var(--nk-fs-sm); line-height: 1.6; max-height: 60vh; overflow: auto; }
.removed-list { list-style: none; margin: 8px 0 0; padding: 0; display: flex; flex-direction: column; gap: 6px; max-height: 55vh; overflow: auto; }
.removed-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 6px 10px; border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-row); }
.removed-title { font-size: var(--nk-fs-sm); overflow-wrap: anywhere; }
.block { margin-bottom: 12px; }
</style>
