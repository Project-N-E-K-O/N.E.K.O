<template>
  <div class="authoring-details">
    <el-alert
      v-if="notice"
      :title="t(`authoring.${notice}`, { id: project.plugin_id ?? '' })"
      :type="project.problem === 'runtime_inactive' ? 'info' : 'warning'"
      :closable="false"
      show-icon
    >
      <details v-if="project.error" class="authoring-diagnostic">
        <summary><NekoIcon :icon="iconChevDown" class="fold-chev" />{{ t('authoring.technicalDetails') }}</summary>
        <code>{{ project.error }}</code>
      </details>
    </el-alert>

    <el-alert
      v-if="project.binding === 'invalid'"
      :title="t('authoring.bindingInvalidHint', { project: project.familiar_project ?? '' })"
      type="warning"
      :closable="false"
      show-icon
      data-testid="authoring-binding-invalid"
    />

    <section class="authoring-details-panel nk-card">
      <header class="authoring-details-header">
        <h3><span class="nk-capbox">{{ t('authoring.projectInfo') }}</span></h3>
        <div v-if="!editing" class="authoring-details-header__actions">
          <el-button size="small" @click="emit('dependencies')">{{
            t('pythonPackages.openDependencies')
          }}</el-button>
          <el-button
            size="small"
            :icon="WrenchIcon"
            :loading="packing"
            :disabled="project.status !== 'ok'"
            @click="buildPackage"
            >{{ t('authoring.buildPackage') }}</el-button
          >
          <el-button
            size="small"
            type="primary"
            plain
            :icon="EditIcon"
            :disabled="project.status !== 'ok'"
            @click="startEditing"
            >{{ t('common.edit') }}</el-button
          >
        </div>
      </header>

      <el-alert
        v-if="saveError"
        :title="saveError"
        type="error"
        :closable="false"
        show-icon
        class="authoring-details-error"
      />

      <form v-if="editing" class="authoring-form authoring-details-form" @submit.prevent="save">
        <label class="authoring-field" for="project-metadata-name">
          <span class="authoring-field__label">{{ t('authoring.name') }}</span>
          <el-input
            id="project-metadata-name"
            v-model="draft.name"
            maxlength="80"
            :disabled="saving"
          />
        </label>
        <div class="authoring-details-fields">
          <label class="authoring-field" for="project-metadata-version">
            <span class="authoring-field__label">{{ t('authoring.version') }}</span>
            <el-input
              id="project-metadata-version"
              v-model="draft.version"
              class="authoring-mono-input"
              maxlength="64"
              :disabled="saving"
            />
          </label>
          <label class="authoring-field" for="project-metadata-author">
            <span class="authoring-field__label">{{ t('authoring.author') }}</span>
            <el-input
              id="project-metadata-author"
              v-model="draft.author"
              maxlength="80"
              :disabled="saving"
            />
          </label>
        </div>
        <label class="authoring-field" for="project-metadata-description">
          <span class="authoring-field__label">{{ t('authoring.description') }}</span>
          <el-input
            id="project-metadata-description"
            v-model="draft.description"
            type="textarea"
            :rows="5"
            maxlength="250"
            show-word-limit
            :disabled="saving"
          />
        </label>
        <div class="authoring-details-actions">
          <el-button text :disabled="saving" @click="cancelEditing">{{
            t('common.cancel')
          }}</el-button>
          <el-button native-type="submit" type="primary" :loading="saving" :disabled="!canSave">
            {{ t('common.save') }}
          </el-button>
        </div>
      </form>

      <template v-else>
        <dl class="authoring-kv">
          <div class="authoring-kv__row">
            <dt class="authoring-kv__key">{{ t('authoring.version') }}</dt>
            <dd class="authoring-kv__val">
              <span v-if="project.version" class="authoring-kv__mono">{{ project.version }}</span>
              <span v-else class="authoring-muted">{{ t('common.noData') }}</span>
            </dd>
          </div>
          <div class="authoring-kv__row">
            <dt class="authoring-kv__key">{{ t('authoring.author') }}</dt>
            <dd class="authoring-kv__val">
              <span :class="{ 'authoring-muted': !project.author }">{{
                project.author || t('common.noData')
              }}</span>
            </dd>
          </div>
          <div class="authoring-kv__row">
            <dt class="authoring-kv__key">{{ t('authoring.description') }}</dt>
            <dd class="authoring-kv__val authoring-kv__val--prose">
              <span :class="{ 'authoring-muted': !project.description }">{{
                project.description || t('common.noData')
              }}</span>
            </dd>
          </div>
          <div class="authoring-kv__row">
            <dt class="authoring-kv__key">{{ t('authoring.id') }}</dt>
            <dd class="authoring-kv__val">
              <code v-if="project.plugin_id">{{ project.plugin_id }}</code>
              <span v-else class="authoring-muted">{{ t('common.noData') }}</span>
            </dd>
          </div>
          <div class="authoring-kv__row">
            <dt class="authoring-kv__key">{{ t('authoring.entry') }}</dt>
            <dd class="authoring-kv__val">
              <code v-if="project.entry">{{ project.entry }}</code>
              <span v-else class="authoring-muted">{{ t('common.noData') }}</span>
            </dd>
          </div>
          <div class="authoring-kv__row">
            <dt class="authoring-kv__key">{{ t('authoring.source') }}</dt>
            <dd class="authoring-kv__val">
              <code>{{ project.source_dir }}</code>
            </dd>
          </div>
          <div class="authoring-kv__row">
            <dt class="authoring-kv__key">{{ t('authoring.familiarProject') }}</dt>
            <dd class="authoring-kv__val">
              <AuthoringFamiliarTags v-if="project.familiar_project" :project="project" detailed />
              <span v-else class="authoring-muted">{{ t('common.noData') }}</span>
            </dd>
          </div>
        </dl>

        <div class="authoring-development">
          <div class="authoring-development__copy">
            <span class="authoring-development__label">{{ t('authoring.inDevelopment') }}</span>
            <span class="authoring-development__hint">{{ t('authoring.inDevelopmentHint') }}</span>
          </div>
          <el-switch
            :model-value="project.in_development"
            :loading="switchingDevelopment"
            :aria-label="t('authoring.inDevelopment')"
            data-testid="authoring-in-development-switch"
            @change="setDevelopment"
          />
        </div>
      </template>
    </section>

    <DeveloperAdvisoryList v-if="project.plugin_id" :plugin-id="project.plugin_id" compact />
  </div>
</template>

<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconChevDown, iconEdit, iconWrench } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useLocalizedError } from '@/composables/useLocalizedError'
import { ElMessage } from 'element-plus'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { buildPluginCli, downloadPluginPackage } from '@/api/pluginCli'
import {
  listPluginProjects,
  setPluginProjectDevelopment,
  updatePluginProjectMetadata,
  type AuthoringProject,
  type PluginProjectMetadata,
} from '@/api/pluginProjects'
import AuthoringFamiliarTags from '@/components/authoring/AuthoringFamiliarTags.vue'
import DeveloperAdvisoryList from '@/components/runtime/DeveloperAdvisoryList.vue'
import { useProjectErrorMessage, projectDirectoryName } from '@/composables/useAuthoringProjects'
import { formatHttpError } from '@/utils/request'
const EditIcon = nekoElIcon(iconEdit)
const WrenchIcon = nekoElIcon(iconWrench)

const PROBLEM_HINTS = {
  id_taken: 'unloadedIdTaken',
  source_rejected: 'unloadedSourceRejected',
  config_rejected: 'unloadedConfigRejected',
  runtime_inactive: 'unloadedRuntimeInactive',
  not_registered: 'unloadedNotRegistered',
  load_failed: 'loadFailedHint',
  reload_failed: 'reloadFailedHint',
  startup_degraded: 'startupDegradedHint',
} as const

const props = defineProps<{ project: AuthoringProject }>()
const emit = defineEmits<{ updated: [project: AuthoringProject]; dependencies: [] }>()
const { t } = useI18n()
const describeError = useProjectErrorMessage()
const editing = ref(false)
const saving = ref(false)
const saveFailure = useLocalizedError(describeError, 'saveFailed')
const saveError = saveFailure.message
const packing = ref(false)
const switchingDevelopment = ref(false)
const draft = reactive<PluginProjectMetadata>({
  name: '',
  version: '',
  author: '',
  description: '',
})
const canSave = computed(() => !saving.value && !!draft.name.trim() && !!draft.version.trim())
/** The one problem the overview reports, as an `authoring.` key. */
const notice = computed(() => {
  const project = props.project
  if (project.status === 'missing') return 'statusMissingHint'
  if (project.status === 'invalid') return 'statusInvalidHint'
  return project.problem ? PROBLEM_HINTS[project.problem] : null
})

/** Build the project's .neko-plugin from its current source and download it; running or not. */
async function buildPackage() {
  // The CLI finds a workbench project by its physical folder name, which can be
  // kebab-case (`hello-world`) while the plugin ID is `hello_world`.
  const directoryName = projectDirectoryName(props.project)
  if (!directoryName || packing.value) return
  packing.value = true
  try {
    const result = await buildPluginCli({
      mode: 'single',
      plugin_ref: { root_id: 'project', directory_name: directoryName },
    }, { timeout: 300_000 })
    const [built] = result.built
    if (!built) {
      const detail = result.failed[0]?.error
      ElMessage.error(
        detail
          ? `${t('authoring.buildPackageFailed')} ${detail}`
          : t('authoring.buildPackageFailed')
      )
      return
    }
    downloadPluginPackage(built.package_path)
    ElMessage.success(t('authoring.buildPackageDone'))
  } catch (error) {
    const detail = formatHttpError(error)
    ElMessage.error(
      detail ? `${t('authoring.buildPackageFailed')} ${detail}` : t('authoring.buildPackageFailed')
    )
  } finally {
    packing.value = false
  }
}

/**
 * The project as it is right now: the listed one may be stale (started,
 * stopped or switched elsewhere since), and it decides which notice follows
 * the switch. Falls back to the listed one when the list cannot be read.
 */
async function currentProject(): Promise<AuthoringProject> {
  try {
    const current = (await listPluginProjects()).find(
      (project) => project.project_id === props.project.project_id
    )
    if (current) return current
  } catch {
    // Keep the listed state.
  }
  return props.project
}

/** Turn the development state on or off; the server reloads a running plugin once. */
async function setDevelopment(value: string | number | boolean) {
  if (switchingDevelopment.value) return
  switchingDevelopment.value = true
  try {
    const target = value === true
    const before = await currentProject()
    const updated = await setPluginProjectDevelopment(props.project.project_id, target)
    emit('updated', updated)
    // Running before and stopped in the answer: whatever happened in between,
    // the plugin did not come back, so that is reported from the answer itself.
    // A reload is only claimed when the state changed from the one just read
    // and the plugin still runs; otherwise the notice is the plain saved one.
    if (before.running && !updated.running) {
      ElMessage.warning(t('authoring.inDevelopmentReloadFailed'))
    } else {
      const reloaded = before.running && before.in_development !== target
      ElMessage.success(t(reloaded ? 'authoring.inDevelopmentReloaded' : 'authoring.saved'))
    }
  } catch (error) {
    ElMessage.error(describeError(error, 'saveFailed'))
  } finally {
    switchingDevelopment.value = false
  }
}

function startEditing() {
  Object.assign(draft, {
    name: props.project.name || '',
    version: props.project.version || '',
    author: props.project.author || '',
    description: props.project.description || '',
  })
  saveFailure.clear()
  editing.value = true
}

function cancelEditing() {
  editing.value = false
  saveFailure.clear()
}

async function save() {
  if (!canSave.value) return
  saving.value = true
  saveFailure.clear()
  try {
    const updated = await updatePluginProjectMetadata(props.project.project_id, { ...draft })
    emit('updated', updated)
    editing.value = false
    ElMessage.success(t('authoring.saved'))
  } catch (error) {
    saveFailure.set(error)
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.authoring-details {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  max-width: 1080px;
}

.authoring-details-panel {
  padding: var(--nk-s-5);
}

.authoring-details-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-3);
  padding-bottom: var(--nk-s-4);
  border-bottom: 1px solid var(--nk-line);
}

.authoring-details-header h3 {
  margin: 0;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}

.authoring-details-header__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
}

.authoring-details-header__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.authoring-details-error {
  margin-top: var(--nk-s-4);
}

/* ── Hairline .nk-kv key-value list ── */
.authoring-kv {
  margin: 0;
  padding: 0;
}

.authoring-kv__row {
  display: grid;
  grid-template-columns: minmax(110px, 160px) minmax(0, 1fr);
  gap: var(--nk-s-2) var(--nk-s-5);
  align-items: baseline;
  padding: var(--nk-s-3) 0;
  border-bottom: 1px solid var(--nk-line);
}

.authoring-kv__key {
  font: var(--nk-type-note);
  font-weight: 500;
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.authoring-kv__val {
  margin: 0;
  min-width: 0;
  font-size: var(--nk-fs-sm);
  line-height: 1.55;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.authoring-kv__val--prose {
  line-height: 1.65;
}

.authoring-kv__mono,
.authoring-kv__val code {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  letter-spacing: 0;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

/* ── Standard paw-pad switch setting row ── */
.authoring-development {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-4);
  padding-top: var(--nk-s-4);
}

.authoring-development__copy {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.authoring-development__label {
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
}

.authoring-development__hint {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  line-height: 1.55;
}

/* ── Inline edit form ── */
.authoring-details-form {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  padding-top: var(--nk-s-4);
}

.authoring-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.authoring-field__label {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink-2);
}

.authoring-mono-input :deep(.el-input__inner) {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}

.authoring-details-fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--nk-s-4);
}

.authoring-details-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--nk-s-2);
  padding-top: var(--nk-s-2);
  border-top: 1px solid var(--nk-line);
}

.authoring-details-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

/* ── Collapsible diagnostic inside alert ── */
.authoring-diagnostic {
  margin-top: var(--nk-s-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

.authoring-diagnostic summary {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  list-style: none;
  color: var(--nk-ink-2);
  font-weight: 500;
}

.authoring-diagnostic summary::-webkit-details-marker {
  display: none;
}

/* The fold arrow: the registry's chev-down, pointing right while closed and down when open. */
.authoring-diagnostic summary > .fold-chev {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
  transform: rotate(-90deg);
  transition: transform var(--nk-t-base) var(--nk-ease);
}

.authoring-diagnostic[open] summary > .fold-chev {
  transform: none;
}

.authoring-diagnostic code {
  display: block;
  margin-top: var(--nk-s-2);
  padding: var(--nk-s-2) var(--nk-s-3);
  border-radius: var(--nk-r-row);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink-2);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

@container authoring (max-width: 640px) {
  .authoring-kv__row {
    grid-template-columns: minmax(0, 1fr);
    gap: var(--nk-s-1);
  }

  .authoring-details-fields {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 640px) {
  .authoring-kv__row {
    grid-template-columns: minmax(0, 1fr);
    gap: var(--nk-s-1);
  }

  .authoring-details-fields {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (prefers-reduced-motion: reduce) {
  .authoring-diagnostic summary > .fold-chev {
    transition: none;
  }
}
</style>
