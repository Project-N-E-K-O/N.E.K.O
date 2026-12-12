<template>
  <section v-loading="loading" class="pref-pane nk-card">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" />
    <header class="pref-pane__head">
      <p class="pref-pane__hint">{{ t('power.space.preferences.hint') }}</p>
    </header>
    <el-empty v-if="!loading && !preferences.length" :description="t('power.space.preferences.empty')" />
    <ul v-else class="pref-list">
      <li
        v-for="item in preferences"
        :key="item.id"
        :data-preference="item.id"
        class="pref-row"
        :class="{ 'is-inactive': !item.active }"
      >
        <div class="pref-row__main">
          <div class="pref-row__text">{{ item.text }}</div>
          <div class="pref-row__meta">
            <span>{{ label('kinds', item.kind) }}</span>
            <span class="meta-sep" aria-hidden="true">·</span>
            <span>{{ label('origins', item.origin) }}</span>
          </div>
        </div>
        <div class="pref-row__controls">
          <el-switch
            :model-value="item.active"
            :loading="busy === item.id"
            :disabled="busy !== 0"
            :aria-label="item.text"
            @change="(value: string | number | boolean) => change(item, { active: value === true })"
          />
          <div class="pref-row__act">
            <el-button size="small" @click="edit(item)">{{ t('power.space.preferences.edit') }}</el-button>
            <el-button size="small" type="danger" @click="askRemove(item)">{{ t('power.space.preferences.remove') }}</el-button>
          </div>
        </div>
      </li>
    </ul>

    <el-dialog v-model="editing" :title="t('power.space.preferences.editTitle')" width="520px">
      <el-input v-model="draft" type="textarea" :autosize="{ minRows: 3, maxRows: 8 }" :aria-label="t('power.space.preferences.text')" data-testid="preference-text" />
      <template #footer>
        <el-button text @click="editing = false">{{ t('common.cancel') }}</el-button>
        <el-button type="primary" :disabled="!draft.trim()" :loading="busy !== 0" data-testid="preference-save" @click="saveEdit">{{ t('power.space.preferences.save') }}</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="removing" :title="t('power.space.preferences.removeTitle')" width="440px">
      <p class="dialog-target">{{ target?.text }}</p>
      <p class="muted">{{ t('power.space.preferences.removeText') }}</p>
      <template #footer>
        <el-button text @click="removing = false">{{ t('common.cancel') }}</el-button>
        <el-button type="danger" :loading="busy !== 0" data-testid="preference-remove-confirm" @click="remove">{{ t('power.space.preferences.remove') }}</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { editPreference, listPreferences, removePreference } from '@/api/console'
import type { TaskPreference } from '@/api/console'
import { describeConsoleError } from '../powerFormat'

const { t, te } = useI18n()
const preferences = ref<TaskPreference[]>([])
const loading = ref(false)
// The id of the preference a request is under way for; 0 for none.
const busy = ref(0)
const error = ref('')
const editing = ref(false)
const removing = ref(false)
const target = ref<TaskPreference | null>(null)
const draft = ref('')

function label(group: 'kinds' | 'origins', value: string): string {
  const key = `power.space.preferences.${group}.${value}`
  return te(key) ? t(key) : value
}

/** Read the list; `keep` leaves the message of what just failed where it is. */
async function load(keep = false) {
  loading.value = true
  try {
    preferences.value = (await listPreferences()).preferences
    if (!keep) error.value = ''
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    loading.value = false
  }
}

async function change(item: TaskPreference, changes: { text?: string; active?: boolean }): Promise<boolean> {
  busy.value = item.id
  try {
    const changed = (await editPreference(item.id, changes)).preference
    preferences.value = preferences.value.map(other => (other.id === changed.id ? changed : other))
    error.value = ''
    return true
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
    await load(true)
    return false
  } finally {
    busy.value = 0
  }
}

function edit(item: TaskPreference) {
  target.value = item
  draft.value = item.text
  editing.value = true
}

async function saveEdit() {
  if (!target.value) return
  await change(target.value, { text: draft.value })
  editing.value = false
}

function askRemove(item: TaskPreference) {
  target.value = item
  removing.value = true
}

async function remove() {
  if (!target.value) return
  busy.value = target.value.id
  let failed = false
  try {
    await removePreference(target.value.id)
    error.value = ''
  } catch (failure) {
    failed = true
    error.value = describeConsoleError(failure, t, te)
  } finally {
    busy.value = 0
    removing.value = false
    await load(failed)
  }
}

onMounted(() => void load())
</script>

<style scoped>
.pref-pane {
  padding: var(--nk-s-5);
}

.pref-pane__head {
  padding-bottom: var(--nk-s-4);
}

.pref-pane__hint {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.6;
}

/* ── Settings-window .nk-kv toggle rows ── */
.pref-list {
  list-style: none;
  margin: 0 calc(var(--nk-s-5) * -1);
  padding: 0;
  border-top: 1px solid var(--nk-line);
}

.pref-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3) var(--nk-s-4);
  padding: var(--nk-s-4) var(--nk-s-5);
  transition: background-color var(--nk-t-fast) var(--nk-ease);
}

.pref-row + .pref-row {
  border-top: 1px solid var(--nk-line);
}

.pref-row:hover {
  background: var(--nk-primary-soft);
}

.pref-row__main {
  flex: 1 1 240px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-1);
}

.pref-row__text {
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
  -webkit-user-select: text;
  user-select: text;
  transition: color var(--nk-t-fast) var(--nk-ease);
}

.pref-row.is-inactive .pref-row__text {
  color: var(--nk-ink-2);
}

.pref-row__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
}

.meta-sep {
  color: var(--nk-ink-3);
  user-select: none;
}

.pref-row__controls {
  display: flex;
  align-items: center;
  gap: var(--nk-s-4);
  flex-shrink: 0;
}

.pref-row__act {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
}

.pref-row__act .el-button + .el-button {
  margin-left: 0;
}

.dialog-target {
  margin: 0 0 var(--nk-s-2);
  font: var(--nk-type-row);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.muted {
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.6;
  margin: 0;
}

.block {
  margin-bottom: var(--nk-s-3);
}

@media (max-width: 768px) {
  .pref-pane {
    padding: var(--nk-s-4);
  }

  .pref-list {
    margin: 0 calc(var(--nk-s-4) * -1);
  }

  .pref-row {
    flex-direction: column;
    align-items: stretch;
    padding: var(--nk-s-3) var(--nk-s-4);
  }

  .pref-row__main {
    flex: 0 1 auto;
  }

  .pref-row__controls {
    justify-content: space-between;
  }
}

@media (prefers-reduced-motion: reduce) {
  .pref-row,
  .pref-row__text {
    transition: none;
  }
}
</style>
