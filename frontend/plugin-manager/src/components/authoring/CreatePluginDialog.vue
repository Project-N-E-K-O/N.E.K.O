<template>
  <el-dialog
    align-center
    :model-value="visible"
    :title="t('authoring.dialogCreate')"
    width="min(860px, 94vw)"
    :close-on-click-modal="!busy"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    class="authoring-dialog"
    @update:model-value="emit('update:visible', $event)"
  >
    <p class="authoring-dialog-intro">{{ t('authoring.dialogHint') }}</p>

    <div class="authoring-wizard-steps" :aria-label="t('authoring.review')">
      <span
        class="authoring-wizard-step"
        :class="{ 'is-active': step === 0, 'is-done': step > 0 }"
      >
        <span class="authoring-wizard-step__circle" aria-hidden="true">
          <i v-if="step > 0" class="authoring-wizard-step__paw" />
          <template v-else>1</template>
        </span>
        <span class="nk-capbox">{{ t('authoring.basics') }}</span>
      </span>
      <span class="authoring-step-line" :class="{ 'is-done': step > 0 }" aria-hidden="true" />
      <span class="authoring-wizard-step" :class="{ 'is-active': step === 1 }">
        <span class="authoring-wizard-step__circle" aria-hidden="true">2</span>
        <span class="nk-capbox">{{ t('authoring.review') }}</span>
      </span>
    </div>

    <el-alert
      v-if="backendError"
      :title="backendError"
      type="error"
      :closable="false"
      show-icon
      class="authoring-create-notice"
    />

    <div class="authoring-create-grid">
      <form id="authoring-project-form" class="authoring-dialog-form" @submit.prevent="advance">
        <div class="authoring-dialog-field">
          <label class="authoring-field-label" for="authoring-parent">{{
            t('authoring.parentDirectory')
          }}</label>
          <div class="authoring-directory-field">
            <el-input
              id="authoring-parent"
              v-model="parentDir"
              class="authoring-mono-input"
              :readonly="step === 1 || busy"
            />
            <el-button :icon="FolderIcon" :disabled="step === 1 || busy" @click="pickParent">{{
              t('authoring.chooseFolder')
            }}</el-button>
          </div>
        </div>

        <label class="authoring-dialog-field" for="authoring-name">
          <span class="authoring-field-label">{{ t('authoring.name') }}</span>
          <el-input
            id="authoring-name"
            v-model="draft.name"
            maxlength="80"
            :readonly="step === 1 || busy"
          />
        </label>

        <div class="authoring-dialog-field">
          <label class="authoring-field-label" for="authoring-id">{{ t('authoring.id') }}</label>
          <el-input
            id="authoring-id"
            v-model="draft.id"
            class="authoring-mono-input"
            maxlength="64"
            :readonly="step === 1 || busy"
            placeholder="hello_world"
          />
          <p
            class="authoring-field-hint"
            :class="error ? 'authoring-field-hint--error' : ''"
            aria-live="polite"
          >
            {{ error || t('authoring.idHint') }}
          </p>
        </div>

        <label class="authoring-dialog-field" for="authoring-description">
          <span class="authoring-field-label">{{ t('authoring.description') }}</span>
          <el-input
            id="authoring-description"
            v-model="draft.description"
            type="textarea"
            :rows="2"
            maxlength="250"
            :readonly="step === 1 || busy"
          />
        </label>

        <div class="authoring-dialog-pair">
          <label class="authoring-dialog-field" for="authoring-author">
            <span class="authoring-field-label">{{ t('authoring.author') }}</span>
            <el-input
              id="authoring-author"
              v-model="draft.author"
              maxlength="80"
              :readonly="step === 1 || busy"
            />
          </label>
          <div class="authoring-dialog-field">
            <span class="authoring-field-label">{{ t('authoring.type') }}</span>
            <el-radio-group
              v-model="draft.type"
              class="authoring-type-radios"
              :disabled="step === 1 || busy"
            >
              <el-radio value="plugin">{{ t('plugins.typePlugin') }}</el-radio>
              <el-radio value="adapter">{{ t('plugins.typeAdapter') }}</el-radio>
            </el-radio-group>
          </div>
        </div>
      </form>

      <aside class="authoring-source-preview">
        <div class="authoring-panel-title">
          <el-icon aria-hidden="true"><FolderIcon /></el-icon>
          <span class="nk-capbox">{{ t('authoring.files') }}</span>
        </div>
        <pre class="authoring-source-tree">{{ fileTree }}</pre>
        <div class="authoring-source-entry">
          <span class="authoring-source-entry__label">{{ t('authoring.entry') }}</span>
          <code class="authoring-source-entry__code">{{ entry }}</code>
        </div>
      </aside>
    </div>

    <template #footer>
      <div class="authoring-dialog-footer">
        <el-button text :disabled="busy" @click="emit('update:visible', false)">{{
          t('common.cancel')
        }}</el-button>
        <div class="authoring-dialog-footer__main">
          <el-button v-if="step === 1" :disabled="busy" @click="step = 0">{{
            t('authoring.previous')
          }}</el-button>
          <el-button
            type="primary"
            native-type="submit"
            form="authoring-project-form"
            :loading="busy"
            :disabled="busy"
            >{{ t(step === 0 ? 'authoring.next' : 'authoring.createPlugin') }}</el-button
          >
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useLocalizedError } from '@/composables/useLocalizedError'
import { iconFolder } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import {
  createPluginProject,
  previewPluginProject,
  pickProjectDirectory,
  PLUGIN_ID_PATTERN,
  type CreatedPluginProject,
  type PluginProjectPreview,
  type PluginProjectIdentity,
  type PluginProjectRequest,
} from '@/api/pluginProjects'
import { useProjectErrorMessage } from '@/composables/useAuthoringProjects'
const FolderIcon = nekoElIcon(iconFolder)

const props = defineProps<{ visible: boolean }>()
const emit = defineEmits<{
  'update:visible': [value: boolean]
  created: [result: CreatedPluginProject]
}>()
const { t } = useI18n()
const errorMessage = useProjectErrorMessage()
const step = ref(0)
const attempted = ref(false)
const parentDir = ref('')
const busy = ref(false)
const backendFailure = useLocalizedError(errorMessage, 'creationFailed')
const backendError = backendFailure.message
const preview = ref<PluginProjectPreview | null>(null)
const draft = reactive<{
  id: string
  name: string
  description: string
  author: string
  type: PluginProjectIdentity['plugin_type']
}>({
  id: '',
  name: '',
  description: '',
  author: '',
  type: 'plugin',
})
watch(
  () => props.visible,
  (visible) => {
    if (!visible) return
    step.value = 0
    attempted.value = false
    backendFailure.clear()
    preview.value = null
    Object.assign(draft, { id: '', name: '', description: '', author: '', type: 'plugin' })
  }
)
watch([draft, parentDir], () => {
  if (step.value === 0) {
    preview.value = null
    backendFailure.clear()
  }
})
const validId = computed(() => PLUGIN_ID_PATTERN.test(draft.id))
// POSIX root, Windows drive or UNC; the server resolves and validates the rest.
const ABSOLUTE_PATH = /^(?:[a-zA-Z]:[\\/]|\\\\|\/|~)/
const error = computed(() => {
  if (draft.id && !validId.value) return t('authoring.invalidId')
  if (attempted.value && (!draft.name.trim() || !validId.value)) return t('authoring.required')
  if (attempted.value && !ABSOLUTE_PATH.test(parentDir.value.trim()))
    return t('authoring.invalidParent')
  return ''
})
const entry = computed(() => preview.value?.entry || '—')
const fileTree = computed(() => {
  const result = preview.value
  return result
    ? [
        result.project_dir + '/',
        ...result.files.map(
          (file, index) => `${index === result.files.length - 1 ? '└' : '├'}── ${file}`
        ),
      ].join('\n')
    : '—'
})
const identity = (): PluginProjectIdentity => ({
  plugin_id: draft.id,
  name: draft.name.trim(),
  description: draft.description.trim(),
  author: draft.author.trim(),
  plugin_type: draft.type,
})
const request = (): PluginProjectRequest => ({ parent_dir: parentDir.value.trim(), ...identity() })
function failure(error: unknown) {
  backendFailure.set(error)
}
async function pickParent() {
  if (busy.value) return
  busy.value = true
  backendFailure.clear()
  try {
    const selected = await pickProjectDirectory(
      parentDir.value.trim(),
      t('authoring.parentDirectory')
    )
    if (selected) parentDir.value = selected
  } catch (error) {
    failure(error)
  } finally {
    busy.value = false
  }
}
async function advance() {
  if (busy.value) return
  attempted.value = true
  if (error.value || !draft.name.trim() || !validId.value) return
  busy.value = true
  backendFailure.clear()
  try {
    if (step.value === 0) {
      preview.value = await previewPluginProject(request())
      step.value = 1
    } else {
      emit('created', await createPluginProject(request()))
      emit('update:visible', false)
    }
  } catch (error) {
    failure(error)
  } finally {
    busy.value = false
  }
}
</script>

<style>
.authoring-dialog {
  color: var(--nk-ink);
  display: flex;
  flex-direction: column;
  max-height: calc(100dvh - 32px);
}

.authoring-dialog .el-dialog__body {
  min-height: 0;
  overflow-y: auto;
}

.authoring-dialog .el-dialog__header,
.authoring-dialog .el-dialog__footer {
  flex-shrink: 0;
}
</style>

<style scoped>
.authoring-dialog-intro {
  margin: 0 0 var(--nk-s-4);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink-2);
}

/* ── Two-step wizard indicator (28px circles, pawprint on completed step) ── */
.authoring-wizard-steps {
  display: flex;
  align-items: center;
  gap: var(--nk-s-3);
  margin-bottom: var(--nk-s-5);
}

.authoring-wizard-step {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink-3);
}

.authoring-wizard-step.is-active,
.authoring-wizard-step.is-done {
  color: var(--nk-ink);
}

.authoring-wizard-step__circle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  flex-shrink: 0;
  border: var(--nk-stroke) solid var(--nk-edge);
  border-radius: 50%;
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink-2);
}

.authoring-wizard-step.is-active .authoring-wizard-step__circle,
.authoring-wizard-step.is-done .authoring-wizard-step__circle {
  border-color: transparent;
  background: var(--nk-lit);
  color: var(--nk-on-lit);
  box-shadow: var(--nk-lit-glow);
}

.authoring-wizard-step__paw {
  position: relative;
  display: inline-block;
  width: 15px;
  height: 15px;
}

.authoring-wizard-step__paw::before,
.authoring-wizard-step__paw::after {
  content: '';
  position: absolute;
  inset: 0;
}

.authoring-wizard-step__paw::before {
  background: var(--nk-on-lit-mark-shadow, transparent);
  mask: var(--nk-paw-shadow-mask) center / contain no-repeat;
}

.authoring-wizard-step__paw::after {
  background: var(--nk-on-lit-mark);
  mask: var(--nk-paw-mask) center / contain no-repeat;
}

.authoring-step-line {
  flex: 1;
  height: 2px;
  border-radius: var(--nk-r-pill);
  background: var(--nk-line);
  transition: background-color var(--nk-t-base) var(--nk-ease);
}

.authoring-step-line.is-done {
  background: var(--nk-primary);
}

.authoring-create-notice {
  margin-bottom: var(--nk-s-4);
}

.authoring-create-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1.05fr);
  gap: var(--nk-s-5);
  align-items: start;
}

.authoring-dialog-form {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  min-width: 0;
}

.authoring-dialog-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.authoring-dialog-pair {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: var(--nk-s-3);
  align-items: start;
}

.authoring-field-label {
  display: block;
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink-2);
}

.authoring-directory-field {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  min-width: 0;
}

.authoring-directory-field :deep(.el-input) {
  min-width: 0;
}

.authoring-directory-field :deep(.el-button) {
  flex-shrink: 0;
}

.authoring-mono-input :deep(.el-input__inner) {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}

.authoring-field-hint {
  margin: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.authoring-field-hint--error {
  color: var(--nk-danger);
}

.authoring-type-radios {
  display: flex;
  align-items: center;
  min-height: 32px;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
}

/* ── Preview code tray ── */
.authoring-source-preview {
  min-width: 0;
  padding: var(--nk-s-4);
  border: 1px solid var(--nk-line);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
}

.authoring-panel-title {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  margin-bottom: var(--nk-s-3);
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
}

.authoring-panel-title > .el-icon {
  color: var(--nk-primary-ink);
}

.authoring-source-tree {
  margin: 0;
  max-width: 100%;
  overflow: auto;
  color: var(--nk-ink-2);
  font: 400 var(--nk-fs-xs) / 1.8 var(--nk-font-mono);
  letter-spacing: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.authoring-source-entry {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: var(--nk-s-3);
  margin-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.authoring-source-entry__label {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.authoring-source-entry__code {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.authoring-dialog-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
}

.authoring-dialog-footer__main {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  justify-content: flex-end;
}

.authoring-dialog-footer__main :deep(.el-button + .el-button) {
  margin-left: 0;
}

@media (max-width: 680px) {
  .authoring-create-grid,
  .authoring-dialog-pair {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (prefers-reduced-motion: reduce) {
  .authoring-step-line {
    transition: none;
  }
}
</style>
