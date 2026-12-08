<template>
  <div class="python-packages" data-testid="project-dependencies">
    <el-alert v-if="error" :title="errorText" type="error" :closable="false" show-icon>
      <details v-if="diagnostic" class="authoring-diagnostic">
        <summary>{{ t('pythonPackages.technical') }}</summary>
        <pre>{{ diagnostic }}</pre>
      </details>
    </el-alert>
    <el-button v-if="!snapshot && error" :icon="Refresh" :loading="loading" @click="reload()">{{
      t('common.refresh')
    }}</el-button>
    <el-skeleton v-if="!snapshot && loading" :rows="5" animated />
    <template v-if="snapshot">
      <details class="python-packages-environment">
        <summary>
          {{ t('pythonPackages.environment') }} · Python {{ snapshot.environment.python_version }} ·
          {{ snapshot.environment.platform }} {{ snapshot.environment.architecture }}
        </summary>
        <p>{{ t('pythonPackages.installer') }}: {{ snapshot.environment.installer || '—' }}</p>
        <p>
          {{ t('pythonPackages.vendor') }}: <code>{{ snapshot.vendor_path }}</code>
        </p>
      </details>
      <el-alert
        v-if="!snapshot.environment.can_sync"
        :title="t('pythonPackages.unavailable')"
        type="warning"
        :closable="false"
        show-icon
      >
        <p v-if="snapshot.environment.reason">{{ reasonText(snapshot.environment.reason) }}</p>
        <details v-if="snapshot.environment.tools.error_detail">
          <summary>{{ t('pythonPackages.technical') }}</summary>
          {{ snapshot.environment.tools.error_detail }}
        </details>
      </el-alert>
      <el-alert
        v-else-if="toolsNotice"
        :title="toolsNotice.title"
        :type="toolsNotice.type"
        :closable="false"
        show-icon
        data-testid="python-tools-status"
      >
        <p v-if="toolsNotice.text">{{ toolsNotice.text }}</p>
        <details v-if="toolsNotice.detail">
          <summary>{{ t('pythonPackages.technical') }}</summary>
          {{ toolsNotice.detail }}
        </details>
      </el-alert>
      <el-alert
        v-if="snapshot.running"
        :title="t('pythonPackages.running')"
        type="info"
        :closable="false"
        show-icon
      >
        <el-button v-if="project.plugin_id" :loading="stopping" :disabled="busy" @click="stop">{{
          t('pythonPackages.stop')
        }}</el-button>
      </el-alert>
      <el-alert
        v-if="snapshot.operation && !active"
        :title="t('pythonPackages.busy')"
        type="info"
        :closable="false"
        show-icon
      />
      <div class="python-packages-actions">
        <el-button :icon="Plus" :disabled="busy" @click="openEditor()">{{
          t('pythonPackages.add')
        }}</el-button>
        <el-button
          type="primary"
          :disabled="!canSync || dirty"
          :loading="active && task?.operation === 'sync'"
          @click="run('sync')"
          >{{ t('pythonPackages.sync') }}</el-button
        >
        <el-button :disabled="busy || dirty" @click="run('check')">{{
          t('pythonPackages.check')
        }}</el-button>
        <el-button :icon="Refresh" :loading="loading" @click="reload()">{{
          t('common.refresh')
        }}</el-button>
      </div>
      <section class="authoring-details-panel">
        <h3>{{ t('pythonPackages.requirements') }} ({{ draft.length }})</h3>
        <p v-if="!draft.length" class="authoring-muted">{{ t('pythonPackages.noRequirements') }}</p>
        <ul v-else class="python-package-requirements">
          <li v-for="(requirement, index) in draft" :key="`${index}:${requirement}`">
            <div class="python-package-declaration">
              <code>{{ requirement }}</code>
              <span v-if="savedRequirement(requirement)" class="authoring-small">
                <el-tag size="small" :type="statusType(savedRequirement(requirement)!.status)">{{
                  statusLabel(savedRequirement(requirement)!.status)
                }}</el-tag>
                {{ savedRequirement(requirement)!.installed_version || '' }}
              </span>
            </div>
            <div class="python-packages-actions">
              <el-button
                size="small"
                :disabled="busy || !editable(requirement)"
                @click="openEditor(index)"
                >{{ t('common.edit') }}</el-button
              >
              <el-button v-if="canPin(requirement)" size="small" :disabled="busy" @click="pin(index)">{{
                t('pythonPackages.pin')
              }}</el-button>
              <el-button size="small" type="danger" :disabled="busy" @click="remove(index)">{{
                t('pythonPackages.remove')
              }}</el-button>
            </div>
          </li>
        </ul>
        <p class="authoring-small authoring-muted">{{ t('pythonPackages.removeHint') }}</p>
        <p
          v-if="snapshot.requirements.some((item) => !item.editable)"
          class="authoring-small authoring-muted"
        >
          {{ t('pythonPackages.directSource') }}
        </p>
        <el-alert v-if="dirty" :title="t('pythonPackages.unsaved')" type="info" :closable="false" />
        <div v-if="dirty" class="python-packages-actions">
          <el-button :loading="saving" :disabled="busy" @click="save()">{{
            t('pythonPackages.save')
          }}</el-button>
          <el-button type="primary" :disabled="!canSync" @click="save(true)">{{
            t('pythonPackages.saveSync')
          }}</el-button>
          <el-button :disabled="busy" @click="discard">{{ t('pythonPackages.reload') }}</el-button>
        </div>
      </section>
      <PythonPackageExplorer :graph="snapshot.dependency_graph" :packages="snapshot.installed" />
      <section v-if="task" class="authoring-details-panel" aria-live="polite">
        <h3>
          {{ t('pythonPackages.task') }} ·
          {{ t(`pythonPackages.${task.status === 'running' ? 'runningTask' : task.status}`) }}
        </h3>
        <div class="python-packages-actions">
          <span v-if="active"
            >{{ phaseLabel }} · {{ t('pythonPackages.elapsed', { seconds: elapsed }) }}</span
          >
          <el-button v-if="active" :loading="saving" @click="cancel">{{
            t('pythonPackages.cancel')
          }}</el-button>
        </div>
        <el-alert
          v-if="task.status === 'failed' && task.error_code"
          :title="reasonText(task.error_code)"
          type="error"
          :closable="false"
          show-icon
          data-testid="python-tools-error"
        />
        <details v-if="task.message">
          <summary>{{ t('pythonPackages.technical') }}</summary>
          <pre>{{ task.message }}</pre>
        </details>
        <details :open="active || task.status === 'failed'">
          <summary>{{ t('pythonPackages.log') }}</summary>
          <pre class="python-package-log">{{ task.log.join('\n') || '—' }}</pre>
        </details>
        <div v-if="task.result?.changes?.length">
          <h4>{{ t('pythonPackages.changes') }}</h4>
          <ul>
            <li v-for="change in task.result.changes" :key="change.name">
              <strong>{{ change.name }}</strong> ·
              {{
                t(
                  !change.before
                    ? 'pythonPackages.added'
                    : !change.after
                      ? 'pythonPackages.removed'
                      : 'pythonPackages.updated'
                )
              }}: {{ change.before || '—' }} → {{ change.after || '—' }}
            </li>
          </ul>
        </div>
      </section>
      <section class="authoring-details-panel">
        <h3>{{ t('pythonPackages.checks') }}</h3>
        <ul v-if="inspection.issues.length">
          <li v-for="(issue, index) in inspection.issues" :key="index">
            {{ issueLabel(issue) }} <code>{{ issue.package }} {{ issue.requirement }}</code>
            <details v-if="issue.message">
              <summary>{{ t('pythonPackages.technical') }}</summary>
              <pre>{{ issue.message }}</pre>
            </details>
          </li>
        </ul>
        <p v-else>{{ t(checked ? 'pythonPackages.noFindings' : 'pythonPackages.notChecked') }}</p>
      </section>
    </template>
    <PythonRequirementEditor
      v-model="editorVisible"
      :declaration="editorIndex === null ? undefined : draft[editorIndex]"
      :saving="saving"
      :busy="busy"
      :can-install="canSync"
      :running="snapshot?.running"
      :error="error ? errorText : undefined"
      @submit="applyEdit"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, toRef, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessageBox } from 'element-plus'
import { Plus, Refresh } from '@element-plus/icons-vue'
import type { AuthoringProject } from '@/api/pluginProjects'
import { projectErrorCode } from '@/api/pluginProjects'
import type { PythonPackageIssue, PythonRequirement } from '@/api/projectPythonPackages'
import type { ToolProgress } from '@/api/pluginToolRuntime'
import { stopPlugin } from '@/api/plugins'
import { useProjectPythonPackages } from '@/composables/useProjectPythonPackages'
import { formatHttpError } from '@/utils/request'
import PythonPackageExplorer from './PythonPackageExplorer.vue'
import PythonRequirementEditor from './PythonRequirementEditor.vue'
const props = defineProps<{ project: AuthoringProject }>()
const emit = defineEmits<{ changed: [] }>()
const { t } = useI18n()
const projectId = computed(() => props.project.project_id)
const editorVisible = ref(false)
watch(projectId, () => {
  editorVisible.value = false
})
const {
  snapshot,
  task,
  draft,
  dirty,
  active,
  busy,
  loading,
  saving,
  error,
  clock,
  reload,
  save,
  run,
  cancel,
} = useProjectPythonPackages(toRef(projectId), () => emit('changed'), editorVisible)
const stopping = ref(false)
const editorIndex = ref<number | null>(null)
const checked = computed(
  () =>
    task.value?.status === 'succeeded' &&
    !!task.value.result?.after &&
    task.value.result.after.revision === snapshot.value?.revision &&
    JSON.stringify(task.value.result.after.installed) === JSON.stringify(snapshot.value?.installed)
)
// A reused check keeps the current inspection's diagnostics (they can change,
// e.g. broken metadata, without changing the installed inventory) and adds the
// check's own findings, which depend on that inventory only.
const inspection = computed(() =>
  checked.value
    ? {
        ...snapshot.value!,
        issues: [...snapshot.value!.issues, ...(task.value!.result!.after.check_issues ?? [])],
      }
    : snapshot.value!
)
const canSync = computed(
  () =>
    !!snapshot.value?.environment.can_sync &&
    !snapshot.value.running &&
    !busy.value &&
    !stopping.value
)
const elapsed = computed(() =>
  Math.max(
    0,
    Math.floor(
      ((task.value?.finished_at ? task.value.finished_at * 1000 : clock.value) -
        (task.value?.started_at ?? clock.value / 1000) * 1000) /
        1000
    )
  )
)
const toolPhaseKeys: Record<string, string> = {
  downloading_uv: 'toolDownloadingUv',
  checking_uv: 'toolCheckingUv',
  installing_python: 'toolInstallingPython',
  checking_python: 'toolCheckingPython',
}
// Codes of the shared plugin tool layer (plus the source-only installer_missing).
const reasonKeys: Record<string, string> = {
  unsupported_platform: 'toolErrorUnsupportedPlatform',
  download_failed: 'toolErrorDownloadFailed',
  checksum_mismatch: 'toolErrorChecksumMismatch',
  python_install_failed: 'toolErrorPythonInstallFailed',
  python_mismatch: 'toolErrorPythonMismatch',
  timeout: 'toolErrorTimeout',
  internal_error: 'toolErrorInternal',
  installer_missing: 'installerMissing',
}
function reasonText(code: string) {
  return t(
    `pythonPackages.${Object.hasOwn(reasonKeys, code) ? reasonKeys[code] : 'toolErrorInternal'}`
  )
}
const megabytes = (bytes: number) => (bytes / (1024 * 1024)).toFixed(1)
function toolProgressLabel(progress: ToolProgress) {
  // Any phase without its own label shows as "Preparing".
  const key = Object.hasOwn(toolPhaseKeys, progress.phase)
    ? toolPhaseKeys[progress.phase]
    : 'prepare'
  const label = t(`pythonPackages.${key}`)
  if (progress.phase !== 'downloading_uv' || !progress.downloaded_bytes) return label
  const size = progress.total_bytes
    ? t('pythonPackages.toolBytes', {
        received: megabytes(progress.downloaded_bytes),
        total: megabytes(progress.total_bytes),
      })
    : t('pythonPackages.toolBytesUnknown', { received: megabytes(progress.downloaded_bytes) })
  return `${label} (${size})`
}
const phaseLabel = computed(() => {
  if (task.value?.phase === 'preparing' && task.value.tool_progress) {
    return toolProgressLabel(task.value.tool_progress)
  }
  return t(
    `pythonPackages.${{ preparing: 'prepare', installing: 'installing', checking: 'checking', replacing: 'replacing', refreshing: 'refreshing', finished: 'succeeded' }[task.value?.phase ?? 'preparing']}`
  )
})
// Packaged builds only: what the shared plugin tool layer says about uv and Python.
const toolsNotice = computed(() => {
  const tools = snapshot.value?.environment.tools
  if (!tools?.packaged || active.value) return null
  if (tools.state === 'missing') {
    return { title: t('pythonPackages.setupRequired'), type: 'info' as const, text: '', detail: '' }
  }
  if (tools.state === 'preparing') {
    return {
      title: t('pythonPackages.toolsPreparing'),
      type: 'info' as const,
      text: tools.progress ? toolProgressLabel(tools.progress) : '',
      detail: '',
    }
  }
  if (tools.state === 'failed' || tools.state === 'unsupported') {
    return {
      title: t('pythonPackages.toolsFailed'),
      type: 'warning' as const,
      text: tools.error_code ? reasonText(tools.error_code) : '',
      detail: tools.error_detail ?? '',
    }
  }
  return null
})
const errorKeys: Record<string, string> = {
  PYTHON_PACKAGES_RUNNING: 'running',
  PYTHON_PACKAGES_TASK_NOT_FOUND: 'taskMissing',
  PYTHON_PACKAGES_REVISION_CONFLICT: 'conflict',
  PYTHON_PACKAGES_REQUIREMENTS_INVALID: 'invalidRequirement',
  PYTHON_PACKAGES_REQUIREMENTS_DUPLICATE: 'alreadyAdded',
  PYTHON_PACKAGES_REQUIREMENT_SOURCE_UNSUPPORTED: 'sourceUnsupported',
  PYTHON_PACKAGES_FORMAT_UNSUPPORTED: 'formatUnsupported',
  PYTHON_PACKAGES_PROJECT_INVALID: 'fileFailed',
  PYTHON_PACKAGES_VENDOR_UNREADABLE: 'fileFailed',
  PYTHON_PACKAGES_WRITE_FAILED: 'fileFailed',
  PYTHON_PACKAGES_BUSY: 'busy',
  PLUGIN_OPERATION_BUSY: 'busy',
}
const errorText = computed(() => {
  const code = projectErrorCode(error.value) ?? ''
  return t(`pythonPackages.${Object.hasOwn(errorKeys, code) ? errorKeys[code] : 'actionFailed'}`)
})
const diagnostic = computed(
  () => formatHttpError(error.value) || (error.value instanceof Error ? error.value.message : '')
)
function savedRequirement(value: string) {
  return snapshot.value?.requirements.find((item) => item.requirement === value)
}
function editable(value: string) {
  return savedRequirement(value)?.editable ?? !value.includes('@')
}
function canPin(value: string) {
  const item = savedRequirement(value)
  return !!item?.editable && !!item.installed_version && item.status !== 'host_provided'
}
function statusLabel(status: PythonRequirement['status']) {
  return t(
    `pythonPackages.${{ satisfied: 'satisfied', missing: 'missing', version_mismatch: 'incompatible', not_applicable: 'inactive', host_provided: 'host', invalid_metadata: 'invalid' }[status]}`
  )
}
function statusType(status: PythonRequirement['status']): 'success' | 'warning' | 'info' {
  return status === 'satisfied'
    ? 'success'
    : ['missing', 'version_mismatch', 'invalid_metadata'].includes(status)
      ? 'warning'
      : 'info'
}
function openEditor(index: number | null = null) {
  editorIndex.value = index
  error.value = null
  editorVisible.value = true
}
function issueLabel(issue: PythonPackageIssue) {
  const keys: Record<string, string> = {
    missing: 'missing',
    version_mismatch: 'incompatible',
    invalid_requirement: 'invalidRequirement',
    invalid_metadata: 'invalid',
    duplicate_distribution: 'duplicateDistribution',
    python_version_mismatch: 'pythonVersionMismatch',
    dependency_missing: 'dependencyMissing',
    dependency_version_mismatch: 'dependencyVersionMismatch',
  }
  return t(
    'pythonPackages.' + (Object.hasOwn(keys, issue.code) ? keys[issue.code] : 'unknownIssue')
  )
}
async function applyEdit(value: string, install: boolean) {
  if (busy.value || (install && !canSync.value)) return
  const previous = [...draft.value]
  const projectAtSubmit = props.project.project_id
  if (editorIndex.value === null) draft.value.push(value)
  else draft.value[editorIndex.value] = value
  const saved = await save(install)
  if (props.project.project_id !== projectAtSubmit) return
  if (saved) editorVisible.value = false
  else draft.value = previous
}
function remove(index: number) {
  draft.value.splice(index, 1)
}
function pin(index: number) {
  const item = savedRequirement(draft.value[index] ?? '')
  if (!item?.editable || !item.installed_version) return
  draft.value[index] =
    `${item.name}${item.extras.length ? `[${item.extras.join(',')}]` : ''}==${item.installed_version}${item.marker ? `; ${item.marker}` : ''}`
}
async function stop() {
  if (!props.project.plugin_id || stopping.value) return
  stopping.value = true
  try {
    await stopPlugin(props.project.plugin_id)
    await reload()
    emit('changed')
  } catch (cause) {
    error.value = cause
  } finally {
    stopping.value = false
  }
}
async function confirmDiscard() {
  if (!dirty.value && !editorVisible.value) return true
  try {
    await ElMessageBox.confirm(t('pythonPackages.discard'), t('pythonPackages.tab'), {
      type: 'warning',
      confirmButtonText: t('common.confirm'),
      cancelButtonText: t('common.cancel'),
    })
    return true
  } catch {
    return false
  }
}
async function discard() {
  if (await confirmDiscard()) {
    editorVisible.value = false
    await reload(true)
  }
}
onBeforeRouteLeave(confirmDiscard)
onBeforeRouteUpdate((to, from) =>
  to.query.project === from.query.project ? true : confirmDiscard()
)
function beforeUnload(event: BeforeUnloadEvent) {
  if (dirty.value || editorVisible.value) {
    event.preventDefault()
    event.returnValue = ''
  }
}
window.addEventListener('beforeunload', beforeUnload)
onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))
defineExpose({ reload, dirty, confirmDiscard })
</script>

<style scoped>
.python-packages {
  display: grid;
  gap: var(--nk-s-4);
  min-width: 0;
}
.python-packages h3 {
  margin-top: 0;
}
.python-packages-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
}
.python-packages-actions .el-button + .el-button {
  margin-left: 0;
}
.python-package-requirements {
  padding: 0;
  list-style: none;
}
.python-package-requirements > li {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: var(--nk-s-2);
  padding: var(--nk-s-3) 0;
  border-bottom: 1px solid var(--nk-line);
}
.python-package-declaration {
  display: grid;
  gap: 6px;
  flex: 1 1 260px;
  min-width: 0;
}
summary {
  cursor: pointer;
  overflow-wrap: anywhere;
}
pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
}
.python-package-log {
  max-height: 320px;
  overflow: auto;
  background: var(--nk-surface-sunken);
  border-radius: var(--nk-r-ctl);
  padding: var(--nk-s-3);
}
</style>
