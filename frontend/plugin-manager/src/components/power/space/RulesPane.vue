<template>
  <section v-loading="loading" class="rules-pane nk-card">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" />
    <header class="rules-pane__head">
      <p class="rules-pane__hint">
        {{ t(readonly ? 'power.space.rules.archivedReadOnly' : scope.project ? 'power.space.rules.hintProject' : 'power.space.rules.hint') }}
      </p>
    </header>
    <div class="rules-pane__editor">
      <el-input
        v-model="text"
        type="textarea"
        :autosize="{ minRows: 9, maxRows: 24 }"
        :readonly="readonly || !ready || saving"
        :placeholder="t('power.space.rules.placeholder')"
        :aria-label="t('power.space.tabs.rules')"
        data-testid="rules-text"
      />
    </div>
    <footer v-if="!readonly" class="rules-pane__actions">
      <el-button type="primary" :loading="saving" :disabled="!ready || text === saved" data-testid="rules-save" @click="save">
        {{ t('power.space.rules.save') }}
      </el-button>
      <span v-if="justSaved" class="rules-pane__saved" role="status">
        <span class="status-dot status-dot--ok" aria-hidden="true" />
        <span class="nk-capbox">{{ t('power.space.rules.saved') }}</span>
      </span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { readRules, writeRules } from '@/api/console'
import type { SpaceScope } from '@/api/console'
import { describeConsoleError } from '../powerFormat'

const props = defineProps<{ scope: SpaceScope; readonly?: boolean }>()
const { t, te } = useI18n()
const text = ref('')
const saved = ref('')
// Whether what is shown was read for the scope that is shown: only then can it be changed and saved.
const ready = ref(false)
const loading = ref(false)
const saving = ref(false)
const justSaved = ref(false)
const error = ref('')
// Which load is the latest: an answer for a scope the user has left is dropped.
let turn = 0

async function load() {
  const mine = ++turn
  loading.value = true
  justSaved.value = false
  // What was shown belongs to the scope the user left, what was typed there included.
  ready.value = false
  text.value = saved.value = ''
  try {
    const answer = await readRules(props.scope)
    if (mine !== turn) return
    text.value = saved.value = answer.text
    ready.value = true
    error.value = ''
  } catch (failure) {
    if (mine === turn) error.value = describeConsoleError(failure, t, te)
  } finally {
    if (mine === turn) loading.value = false
  }
}

async function save() {
  if (!ready.value) return
  const mine = turn
  saving.value = true
  justSaved.value = false
  try {
    const answer = await writeRules(text.value, props.scope)
    // The user went to another scope meanwhile: what came back is not what is shown.
    if (mine !== turn) return
    text.value = saved.value = answer.text
    error.value = ''
    justSaved.value = true
  } catch (failure) {
    if (mine === turn) error.value = describeConsoleError(failure, t, te)
  } finally {
    saving.value = false
  }
}

watch(() => [props.scope.project, props.scope.archive_year], () => void load(), { immediate: true })
</script>

<style scoped>
.rules-pane {
  padding: var(--nk-s-5);
}

.rules-pane__head {
  margin-bottom: var(--nk-s-4);
}

.rules-pane__hint {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.6;
}

.rules-pane__editor :deep(.el-textarea__inner) {
  padding: var(--nk-s-4);
  font-size: var(--nk-fs-sm);
  line-height: 1.75;
}

.rules-pane__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-3);
  margin-top: var(--nk-s-4);
  padding-top: var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
}

.rules-pane__saved {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  color: var(--nk-ok);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  font-weight: 500;
}

.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}

.status-dot--ok {
  background: var(--nk-ok);
}

.block {
  margin-bottom: var(--nk-s-3);
}

@media (max-width: 768px) {
  .rules-pane {
    padding: var(--nk-s-4);
  }
}
</style>
