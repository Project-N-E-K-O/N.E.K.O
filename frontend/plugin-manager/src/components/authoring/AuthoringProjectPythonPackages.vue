<template>
  <div class="python-packages" data-testid="project-dependencies">
    <el-alert v-if="error" :title="errorText" type="error" :closable="false" show-icon>
      <details v-if="diagnostic" class="python-disclosure authoring-diagnostic">
        <summary><NekoIcon :icon="iconChevDown" class="fold-chev" />{{ t('pythonPackages.technical') }}</summary>
        <pre>{{ diagnostic }}</pre>
      </details>
    </el-alert>

    <div v-if="!snapshot && error" class="python-packages-actions">
      <el-button :icon="RefreshIcon" :loading="loading" @click="reload()">{{
        t('common.refresh')
      }}</el-button>
    </div>

    <div v-if="!snapshot && loading" class="python-skeleton nk-card">
      <el-skeleton :rows="5" animated />
    </div>

    <template v-if="snapshot">
      <details class="python-packages-environment">
        <summary class="python-packages-environment__summary">
          <NekoIcon :icon="iconChevDown" class="fold-chev" />
          <span class="python-env-label">{{ t('pythonPackages.environment') }}</span>
          <span class="python-env-sep" aria-hidden="true">·</span>
          <span class="python-env-mono">Python {{ snapshot.environment.python_version }}</span>
          <span class="python-env-sep" aria-hidden="true">·</span>
          <span class="python-env-mono"
            >{{ snapshot.environment.platform }} {{ snapshot.environment.architecture }}</span
          >
        </summary>
        <dl class="python-env-kv">
          <div class="python-env-kv__row">
            <dt>{{ t('pythonPackages.installer') }}</dt>
            <dd class="python-env-mono">{{ snapshot.environment.installer || '—' }}</dd>
          </div>
          <div class="python-env-kv__row">
            <dt>{{ t('pythonPackages.vendor') }}</dt>
            <dd><code>{{ snapshot.vendor_path }}</code></dd>
          </div>
        </dl>
      </details>

      <el-alert
        v-if="!snapshot.environment.can_sync"
        :title="t('pythonPackages.unavailable')"
        type="warning"
        :closable="false"
        show-icon
      >
        <p v-if="snapshot.environment.reason" class="python-alert-copy">
          {{ reasonText(snapshot.environment.reason) }}
        </p>
        <details v-if="snapshot.environment.tools.error_detail" class="python-disclosure">
          <summary><NekoIcon :icon="iconChevDown" class="fold-chev" />{{ t('pythonPackages.technical') }}</summary>
          <pre>{{ snapshot.environment.tools.error_detail }}</pre>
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
        <p v-if="toolsNotice.text" class="python-alert-copy">{{ toolsNotice.text }}</p>
        <details v-if="toolsNotice.detail" class="python-disclosure">
          <summary><NekoIcon :icon="iconChevDown" class="fold-chev" />{{ t('pythonPackages.technical') }}</summary>
          <pre>{{ toolsNotice.detail }}</pre>
        </details>
      </el-alert>

      <el-alert
        v-if="snapshot.running"
        :title="t('pythonPackages.running')"
        type="info"
        :closable="false"
        show-icon
      >
        <div v-if="project.plugin_id" class="python-running-action">
          <el-button size="small" :loading="stopping" :disabled="busy" @click="stop">{{
            t('pythonPackages.stop')
          }}</el-button>
        </div>
      </el-alert>

      <el-alert
        v-if="snapshot.operation && !active"
        :title="t('pythonPackages.busy')"
        type="info"
        :closable="false"
        show-icon
      />

      <div class="python-packages-toolbar">
        <el-button type="primary" plain :icon="PlusIcon" :disabled="busy" @click="openEditor()">{{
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
        <el-button
          class="python-packages-toolbar__refresh"
          :icon="RefreshIcon"
          :loading="loading"
          @click="reload()"
          >{{ t('common.refresh') }}</el-button
        >
      </div>

      <section class="authoring-details-panel python-panel nk-card">
        <header class="python-panel__header">
          <h3>
            <span class="nk-capbox">{{ t('pythonPackages.requirements') }}</span>
            <span class="python-panel__count">({{ draft.length }})</span>
          </h3>
        </header>

        <p v-if="!draft.length" class="python-panel__empty">
          {{ t('pythonPackages.noRequirements') }}
        </p>

        <ul v-else class="python-package-requirements">
          <li v-for="(requirement, index) in draft" :key="`${index}:${requirement}`">
            <div class="python-package-declaration">
              <code>{{ requirement }}</code>
              <span v-if="savedRequirement(requirement)" class="python-req-meta">
                <span
                  class="python-status-inline"
                  :class="`python-status-inline--${statusType(savedRequirement(requirement)!.status)}`"
                >
                  <span class="python-status-dot" aria-hidden="true" />
                  <span>{{ statusLabel(savedRequirement(requirement)!.status) }}</span>
                </span>
                <template v-if="savedRequirement(requirement)!.installed_version">
                  <span class="python-env-sep" aria-hidden="true">·</span>
                  <span class="python-env-mono">{{
                    savedRequirement(requirement)!.installed_version
                  }}</span>
                </template>
              </span>
            </div>
            <div class="python-packages-actions python-row-actions">
              <el-button
                size="small"
                :disabled="busy || !editable(requirement)"
                @click="openEditor(index)"
                >{{ t('common.edit') }}</el-button
              >
              <el-button
                v-if="canPin(requirement)"
                size="small"
                type="primary"
                plain
                :disabled="busy"
                @click="pin(index)"
                >{{ t('pythonPackages.pin') }}</el-button
              >
              <el-button size="small" type="danger" :disabled="busy" @click="remove(index)">{{
                t('pythonPackages.remove')
              }}</el-button>
            </div>
          </li>
        </ul>

        <div class="python-panel__notes">
          <p class="authoring-small authoring-muted">{{ t('pythonPackages.removeHint') }}</p>
          <p
            v-if="snapshot.requirements.some((item) => !item.editable)"
            class="authoring-small authoring-muted"
          >
            {{ t('pythonPackages.directSource') }}
          </p>
        </div>

        <div v-if="dirty" class="python-unsaved-bar">
          <el-alert :title="t('pythonPackages.unsaved')" type="info" :closable="false" />
          <div class="python-packages-actions python-unsaved-bar__actions">
            <el-button text :disabled="busy" @click="discard">{{
              t('pythonPackages.reload')
            }}</el-button>
            <el-button :loading="saving" :disabled="busy" @click="save()">{{
              t('pythonPackages.save')
            }}</el-button>
            <el-button type="primary" :disabled="!canSync" @click="save(true)">{{
              t('pythonPackages.saveSync')
            }}</el-button>
          </div>
        </div>
      </section>

      <PythonPackageExplorer :graph="snapshot.dependency_graph" :packages="snapshot.installed" />

      <section v-if="task" class="authoring-details-panel python-panel nk-card" aria-live="polite">
        <header class="python-panel__header">
          <h3>
            <span class="nk-capbox"
              >{{ t('pythonPackages.task') }} ·
              {{ t(`pythonPackages.${task.status === 'running' ? 'runningTask' : task.status}`) }}</span
            >
          </h3>
          <div v-if="active" class="python-task-live">
            <span class="python-task-phase"
              >{{ phaseLabel }} · {{ t('pythonPackages.elapsed', { seconds: elapsed }) }}</span
            >
            <el-button size="small" type="danger" :loading="saving" @click="cancel">{{
              t('pythonPackages.cancel')
            }}</el-button>
          </div>
        </header>

        <el-alert
          v-if="task.status === 'failed' && task.error_code"
          :title="reasonText(task.error_code)"
          type="error"
          :closable="false"
          show-icon
          data-testid="python-tools-error"
        />

        <details v-if="task.message" class="python-disclosure">
          <summary><NekoIcon :icon="iconChevDown" class="fold-chev" />{{ t('pythonPackages.technical') }}</summary>
          <pre class="python-package-log">{{ task.message }}</pre>
        </details>

        <details class="python-disclosure" :open="active || task.status === 'failed'">
          <summary><NekoIcon :icon="iconChevDown" class="fold-chev" />{{ t('pythonPackages.log') }}</summary>
          <pre class="python-package-log">{{ task.log.join('\n') || '—' }}</pre>
        </details>

        <div v-if="task.result?.changes?.length" class="python-task-changes">
          <h4>{{ t('pythonPackages.changes') }}</h4>
          <ul class="python-changes-list">
            <li v-for="change in task.result.changes" :key="change.name">
              <span class="python-changes-list__name">{{ change.name }}</span>
              <span class="python-env-sep" aria-hidden="true">·</span>
              <span class="python-changes-list__kind">{{
                t(
                  !change.before
                    ? 'pythonPackages.added'
                    : !change.after
                      ? 'pythonPackages.removed'
                      : 'pythonPackages.updated'
                )
              }}</span>
              <span class="python-changes-list__ver"
                >{{ change.before || '—' }} → {{ change.after || '—' }}</span
              >
            </li>
          </ul>
        </div>
      </section>

      <section class="authoring-details-panel python-panel nk-card">
        <header class="python-panel__header">
          <h3><span class="nk-capbox">{{ t('pythonPackages.checks') }}</span></h3>
        </header>

        <ul v-if="inspection.issues.length" class="python-issues-list">
          <li v-for="(issue, index) in inspection.issues" :key="index">
            <div class="python-issue-head">
              <span class="python-status-dot python-status-dot--warn" aria-hidden="true" />
              <span class="python-issue-label">{{ issueLabel(issue) }}</span>
              <code v-if="issue.package || issue.requirement"
                >{{ issue.package }} {{ issue.requirement }}</code
              >
            </div>
            <details v-if="issue.message" class="python-disclosure">
              <summary><NekoIcon :icon="iconChevDown" class="fold-chev" />{{ t('pythonPackages.technical') }}</summary>
              <pre class="python-package-log">{{ issue.message }}</pre>
            </details>
          </li>
        </ul>

        <p v-else class="python-checks-clean">
          <span
            class="python-status-dot"
            :class="checked ? 'python-status-dot--ok' : 'python-status-dot--off'"
            aria-hidden="true"
          />
          <span>{{ t(checked ? 'pythonPackages.noFindings' : 'pythonPackages.notChecked') }}</span>
        </p>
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
import { iconChevDown, iconPlus, iconRefresh } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { ElMessageBox } from 'element-plus'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import type { AuthoringProject } from '@/api/pluginProjects'
import { projectErrorCode } from '@/api/pluginProjects'
import type { PythonPackageIssue, PythonRequirement } from '@/api/projectPythonPackages'
import type { ToolProgress } from '@/api/pluginToolRuntime'
import { stopPlugin } from '@/api/plugins'
import { useProjectPythonPackages } from '@/composables/useProjectPythonPackages'
import { formatHttpError } from '@/utils/request'
import PythonPackageExplorer from './PythonPackageExplorer.vue'
import PythonRequirementEditor from './PythonRequirementEditor.vue'
const PlusIcon = nekoElIcon(iconPlus)
const RefreshIcon = nekoElIcon(iconRefresh)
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
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  max-width: 1080px;
  min-width: 0;
}

.python-skeleton {
  padding: var(--nk-s-5);
}

/* ── Collapsible environment summary strip (sunken disclosure tray, not pill card) ── */
.python-packages-environment {
  padding: var(--nk-s-2) var(--nk-s-4);
  border: 1px solid var(--nk-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  min-width: 0;
}

.python-packages-environment__summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  list-style: none;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  user-select: none;
}

.python-packages-environment__summary::-webkit-details-marker {
  display: none;
}

/* The fold arrow: the registry's chev-down, pointing right while closed and down when open. */
.python-packages-environment__summary > .fold-chev {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
  margin-right: 2px;
  color: var(--nk-ink-2);
  transform: rotate(-90deg);
  transition: transform var(--nk-t-base) var(--nk-ease);
}

.python-packages-environment[open] .python-packages-environment__summary > .fold-chev {
  transform: none;
}

.python-packages-environment__summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
  border-radius: var(--nk-r-mark);
}

.python-env-label {
  color: var(--nk-ink);
  font-weight: 500;
}

.python-env-sep {
  color: var(--nk-ink-3);
  user-select: none;
}

.python-env-mono {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
  overflow-wrap: anywhere;
}

.python-env-kv {
  margin: var(--nk-s-3) 0 0;
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
}

.python-env-kv__row {
  display: grid;
  grid-template-columns: minmax(90px, 140px) minmax(0, 1fr);
  gap: var(--nk-s-1) var(--nk-s-4);
  align-items: baseline;
}

.python-env-kv__row dt {
  font: var(--nk-type-note);
  font-weight: 500;
  color: var(--nk-ink-2);
}

.python-env-kv__row dd {
  margin: 0;
  min-width: 0;
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.python-alert-copy {
  margin: var(--nk-s-1) 0 0;
  font: var(--nk-type-note);
  color: var(--nk-ink-2);
}

.python-running-action {
  margin-top: var(--nk-s-2);
}

/* ── Top command bar ── */
.python-packages-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
}

.python-packages-toolbar :deep(.el-button + .el-button) {
  margin-left: 0;
}

.python-packages-toolbar :deep(.el-button.python-packages-toolbar__refresh) {
  margin-inline-start: auto;
}

/* ── Panel cards ── */
.python-panel {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  padding: var(--nk-s-5);
  min-width: 0;
}

.python-panel__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-2) var(--nk-s-3);
  padding-bottom: var(--nk-s-3);
  border-bottom: 1px solid var(--nk-line);
}

.python-panel__header h3 {
  margin: 0;
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}

.python-panel__count {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.python-panel__empty {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

/* ── Requirements hairline list ── */
.python-package-requirements {
  margin: 0;
  padding: 0;
  list-style: none;
}

.python-package-requirements > li {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: var(--nk-s-2) var(--nk-s-4);
  padding: var(--nk-s-3) 0;
  border-bottom: 1px solid var(--nk-line);
}

.python-package-declaration {
  display: flex;
  flex-direction: column;
  gap: 5px;
  flex: 1 1 240px;
  min-width: 0;
}

.python-package-declaration > code {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: 0;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.python-req-meta {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.python-status-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 500;
}

.python-status-inline--success {
  color: var(--nk-ok);
}

.python-status-inline--success .python-status-dot {
  background: var(--nk-dot-ok);
}

.python-status-inline--warning {
  color: var(--nk-warn);
}

.python-status-inline--warning .python-status-dot {
  background: var(--nk-dot-warn);
}

.python-status-inline--info {
  color: var(--nk-ink-2);
}

.python-status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--nk-dot-off);
}

.python-status-dot--ok {
  background: var(--nk-dot-ok);
}

.python-status-dot--warn {
  background: var(--nk-dot-warn);
}

.python-status-dot--off {
  background: var(--nk-dot-off);
}

.python-packages-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
}

.python-packages-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.python-row-actions {
  flex-shrink: 0;
}

.python-panel__notes {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.python-panel__notes p {
  margin: 0;
}

/* ── Unsaved changes footer bar ── */
.python-unsaved-bar {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.python-unsaved-bar__actions {
  justify-content: flex-end;
}

/* ── Task & checks ── */
.python-task-live {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
}

.python-task-phase {
  font: var(--nk-type-note);
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink-2);
}

.python-disclosure summary {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  list-style: none;
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink-2);
  overflow-wrap: anywhere;
}

.python-disclosure summary::-webkit-details-marker {
  display: none;
}

/* The fold arrow: the registry's chev-down, pointing right while closed and down when open. */
.python-disclosure summary > .fold-chev {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
  transform: rotate(-90deg);
  transition: transform var(--nk-t-base) var(--nk-ease);
}

.python-disclosure[open] > summary > .fold-chev {
  transform: none;
}

.python-disclosure summary:hover {
  color: var(--nk-ink);
}

.python-disclosure summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
  border-radius: var(--nk-r-mark);
}

.python-package-log,
.python-disclosure pre {
  margin: var(--nk-s-2) 0 0;
  max-height: 320px;
  overflow: auto;
  padding: var(--nk-s-3);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink-2);
  font: 400 var(--nk-fs-xs) / 1.7 var(--nk-font-mono);
  letter-spacing: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.python-task-changes h4 {
  margin: var(--nk-s-2) 0 var(--nk-s-2);
  font: var(--nk-type-group);
  letter-spacing: var(--nk-type-group-track);
  color: var(--nk-ink-2);
}

.python-changes-list,
.python-issues-list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.python-changes-list > li {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  padding: var(--nk-s-2) 0;
  border-bottom: 1px solid var(--nk-line);
  font-size: var(--nk-fs-sm);
}

.python-changes-list__name {
  font-family: var(--nk-font-mono);
  font-weight: 500;
  letter-spacing: 0;
  color: var(--nk-ink);
}

.python-changes-list__kind {
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
}

.python-changes-list__ver {
  margin-inline-start: auto;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.python-issues-list > li {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-1);
  padding: var(--nk-s-3) 0;
  border-bottom: 1px solid var(--nk-line);
}

.python-issue-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
  font-size: var(--nk-fs-sm);
}

.python-issue-label {
  font-weight: 500;
  color: var(--nk-warn);
}

.python-checks-clean {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  margin: 0;
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink-2);
}

@media (max-width: 640px) {
  .python-panel {
    padding: var(--nk-s-4);
  }

  .python-env-kv__row {
    grid-template-columns: minmax(0, 1fr);
  }

  .python-packages-toolbar__refresh {
    margin-inline-start: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .python-packages-environment__summary > .fold-chev,
  .python-disclosure summary > .fold-chev {
    transition: none;
  }
}
</style>
