<template>
  <div class="authoring-page" data-testid="authoring-workbench">
    <header class="authoring-header" :class="{ 'authoring-header--project': !!current }">
      <div class="authoring-header__title">
        <el-button v-if="requestedProject" :icon="ChevLeftIcon" @click="goHome">{{
          t('authoring.back')
        }}</el-button>
        <div class="authoring-header__heading">
          <h2 :title="headerTitle"><span class="nk-capbox">{{ headerTitle }}</span></h2>
          <div v-if="current" class="authoring-header__meta">
            <AuthoringProjectStatus :project="current" />
            <template v-if="current.plugin_type">
              <span class="authoring-meta-sep" aria-hidden="true">·</span>
              <span class="authoring-header__type">{{
                t(current.plugin_type === 'adapter' ? 'plugins.typeAdapter' : 'plugins.typePlugin')
              }}</span>
            </template>
            <template v-if="current.version">
              <span class="authoring-meta-sep" aria-hidden="true">·</span>
              <span class="authoring-header__version">v{{ current.version }}</span>
            </template>
          </div>
        </div>
      </div>

      <div class="authoring-header__actions">
        <el-button
          v-if="!current || activeTab === 'overview'"
          :icon="RefreshIcon"
          :loading="loading"
          @click="refresh"
          >{{ t('authoring.refresh') }}</el-button
        >
        <template v-if="current">
          <el-button
            :icon="FolderIcon"
            :disabled="busy || current.status === 'missing'"
            @click="openFolder(current)"
            >{{ t('authoring.openFolder') }}</el-button
          >
          <el-button
            v-if="current.loaded"
            :icon="LogsIcon"
            :disabled="busy"
            @click="openLogs(current)"
            >{{ t('authoring.viewLogs') }}</el-button
          >
          <el-button
            v-if="current.loaded"
            type="primary"
            plain
            :icon="ExternalIcon"
            :disabled="busy"
            @click="openPluginPage(current)"
            >{{ t('authoring.openPluginPage') }}</el-button
          >
          <el-button
            type="danger"
            class="authoring-header__danger"
            :icon="TrashIcon"
            :disabled="busy"
            @click="confirmRemove(current)"
            >{{ t('authoring.removeProject') }}</el-button
          >
        </template>
        <template v-else-if="!requestedProject">
          <el-button @click="router.push('/workbench/feedback')">
            {{ t('marketFeedback.title') }}
          </el-button>
          <el-button
            tag="a"
            class="authoring-header__link"
            :href="tutorialUrl"
            target="_blank"
            rel="noopener noreferrer"
            :icon="HelpIcon"
            @click="handleExternalLinkClick($event, tutorialUrl)"
            @auxclick.middle="handleExternalLinkClick($event, tutorialUrl)"
          >{{
            t('authoring.help')
          }}</el-button>
          <el-button :icon="FolderPlusIcon" :disabled="busy" @click="addExisting">{{
            t('authoring.addExisting')
          }}</el-button>
          <el-button type="primary" :icon="PlusIcon" @click="createVisible = true">{{
            t('authoring.newProject')
          }}</el-button>
        </template>
      </div>
    </header>

    <el-alert
      v-if="loadError"
      :title="errorMessage(loadError, 'loadFailed')"
      type="error"
      :closable="false"
      show-icon
      class="authoring-notice"
    />

    <LoadingSpinner v-if="!loaded && !loadError" :loading="true" />

    <div v-else-if="current" class="authoring-workspace-body">
      <el-tabs v-model="activeTab" class="authoring-tabs">
        <el-tab-pane :label="t('authoring.tabOverview')" name="overview">
          <AuthoringProjectDetails
            :key="current.project_id"
            :project="current"
            @updated="onProjectUpdated"
            @dependencies="activeTab = 'dependencies'"
          />
        </el-tab-pane>
        <el-tab-pane :label="t('pythonPackages.tab')" name="dependencies" lazy>
          <AuthoringProjectPythonPackages
            ref="dependenciesPanel"
            :key="current.project_id"
            :project="current"
            @changed="onDependenciesChanged"
          />
        </el-tab-pane>
        <el-tab-pane :label="t('authoring.publishTab')" name="publish" lazy>
          <AuthoringProjectPublish
            ref="publishPanel"
            :key="current.project_id"
            :project-id="current.project_id"
            :plugin-name="current.name ?? ''"
            :plugin-description="current.description ?? ''"
            :dependency-revision="dependencyRevision"
            @dependencies="activeTab = 'dependencies'"
          />
        </el-tab-pane>
      </el-tabs>
    </div>

    <div v-else-if="requestedProject" class="authoring-empty-card nk-card">
      <EmptyState
        :description="loaded ? t('authoring.projectNotFound') : ''"
        :icon="iconFolderEntry"
      />
    </div>

    <AuthoringProjectList
      v-else-if="loaded"
      ref="projectList"
      :projects="projects"
      @open="openProject"
      @create="createVisible = true"
    />

    <CreatePluginDialog v-model:visible="createVisible" @created="onCreated" />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { iconChevLeft, iconExternal, iconFolder, iconFolderEntry, iconFolderPlus, iconHelp, iconLogs, iconPlus, iconRefresh, iconTrash } from 'virtual:neko-icons'
import EmptyState from '@/components/common/EmptyState.vue'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import AuthoringProjectList from '@/components/authoring/AuthoringProjectList.vue'
import AuthoringProjectDetails from '@/components/authoring/AuthoringProjectDetails.vue'
import AuthoringProjectPythonPackages from '@/components/authoring/AuthoringProjectPythonPackages.vue'
import AuthoringProjectPublish from '@/components/authoring/AuthoringProjectPublish.vue'
import AuthoringProjectStatus from '@/components/authoring/AuthoringProjectStatus.vue'
import CreatePluginDialog from '@/components/authoring/CreatePluginDialog.vue'
import { handleExternalLinkClick } from '@/utils/openExternal'
import {
  projectTitle,
  useAuthoringProjects,
  useProjectErrorMessage,
} from '@/composables/useAuthoringProjects'
import {
  openProjectDirectory,
  pickProjectDirectory,
  projectErrorCode,
  type AuthoringProject,
  type CreatedPluginProject,
} from '@/api/pluginProjects'
const ChevLeftIcon = nekoElIcon(iconChevLeft)
const ExternalIcon = nekoElIcon(iconExternal)
const FolderIcon = nekoElIcon(iconFolder)
const FolderPlusIcon = nekoElIcon(iconFolderPlus)
const HelpIcon = nekoElIcon(iconHelp)
const LogsIcon = nekoElIcon(iconLogs)
const PlusIcon = nekoElIcon(iconPlus)
const RefreshIcon = nekoElIcon(iconRefresh)
const TrashIcon = nekoElIcon(iconTrash)

const { t, locale } = useI18n()
const router = useRouter()
const route = useRoute()
const errorMessage = useProjectErrorMessage()
const { projects, loading, loaded, loadError, refresh, register, remove } = useAuthoringProjects()
const requestedProject = computed(() =>
  typeof route.query.project === 'string' ? route.query.project : undefined
)
const current = computed(() =>
  projects.value.find((project) => project.project_id === requestedProject.value)
)
const headerTitle = computed(() =>
  current.value ? projectTitle(current.value) : t('authoring.title')
)
const tutorialUrl = computed(() => {
  // The docs currently provide Chinese, Japanese and English (at the root).
  const prefix = ['zh-CN', 'zh-TW'].includes(locale.value)
    ? '/zh-CN'
    : locale.value === 'ja'
      ? '/ja'
      : ''
  return `https://project-neko.online${prefix}/plugins/`
})
const activeTab = ref('overview')
const dependencyRevision = ref(0)
const createVisible = ref(false)
const busy = ref(false)
const projectList = ref<InstanceType<typeof AuthoringProjectList>>()
const dependenciesPanel = ref<InstanceType<typeof AuthoringProjectPythonPackages>>()
const publishPanel = ref<InstanceType<typeof AuthoringProjectPublish>>()
onMounted(refresh)
// The lazy publish pane stays mounted across tab switches; coming back to it
// re-reads the status (a commit or push may have happened meanwhile). The first
// visit mounts the pane, which reads on its own.
watch(activeTab, (tab) => {
  if (tab === 'dependencies') void dependenciesPanel.value?.reload()
  if (tab === 'publish') void publishPanel.value?.reload()
})
// Another project opens on its overview, not on the tab the last one was left on.
watch(requestedProject, () => {
  activeTab.value = 'overview'
})

function openProject(projectId: string) {
  void router.push({ path: '/workbench', query: { project: projectId } })
}
function goHome() {
  void router.push({ path: '/workbench' })
}
function onProjectUpdated(updated: AuthoringProject) {
  projects.value = projects.value.map((project) =>
    project.project_id === updated.project_id ? updated : project
  )
}
function onDependenciesChanged() {
  dependencyRevision.value += 1
  void refresh()
}
async function onCreated(project: CreatedPluginProject) {
  ElMessage.success(t('authoring.creationComplete'))
  await refresh()
  openProject(project.project_id)
}

async function action(
  run: () => Promise<void>,
  describe: (error: unknown) => string = (error) => errorMessage(error, 'actionFailed')
) {
  if (busy.value) return
  busy.value = true
  try {
    await run()
  } catch (error) {
    ElMessage.error(describe(error))
  } finally {
    busy.value = false
  }
}

function addExisting() {
  return action(async () => {
    const selected = await pickProjectDirectory('', t('authoring.addExistingTitle'))
    if (!selected) return
    const project = await register(selected)
    projectList.value?.resetFilters()
    ElMessage.success(t('authoring.projectAdded', { name: projectTitle(project) }))
  }, (error) => {
    const code = projectErrorCode(error)
    return code === 'DIRECTORY_PICKER_UNAVAILABLE' || code === 'DIRECTORY_PICKER_FAILED'
      ? t('authoring.projectPickerUnavailable')
      : errorMessage(error, 'actionFailed')
  })
}

function openFolder(project: AuthoringProject) {
  return action(
    () => openProjectDirectory(project.source_dir),
    (error) => errorMessage(error, 'openFolderFailed')
  )
}

function openPluginPage(project: AuthoringProject) {
  if (project.plugin_id) void router.push(`/plugins/${encodeURIComponent(project.plugin_id)}`)
}

function openLogs(project: AuthoringProject) {
  if (project.plugin_id) void router.push(`/logs/${encodeURIComponent(project.plugin_id)}`)
}

async function confirmRemove(project: AuthoringProject) {
  if (dependenciesPanel.value && !(await dependenciesPanel.value.confirmDiscard())) return
  try {
    await ElMessageBox.confirm(
      t('authoring.removeConfirm', { name: projectTitle(project), path: project.source_dir }),
      t('authoring.removeProject'),
      {
        type: 'warning',
        confirmButtonText: t('authoring.removeProject'),
        cancelButtonText: t('common.cancel'),
      }
    )
  } catch {
    return
  }
  await action(async () => {
    await remove(project.project_id)
    goHome()
    ElMessage.success(t('authoring.projectRemoved'))
  })
}
</script>

<style scoped>
.authoring-page {
  width: 100%;
  max-width: 1240px;
  margin: 0 auto;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-5);
  padding: var(--content-padding);
  min-width: 0;
  container: authoring / inline-size;
}

.authoring-page :deep(code) {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  letter-spacing: 0;
  overflow-wrap: anywhere;
}

.authoring-page :deep(.authoring-muted) {
  color: var(--nk-ink-2);
}

.authoring-page :deep(.authoring-small) {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

.authoring-page :deep(.authoring-error-text) {
  color: var(--nk-danger);
}

.authoring-page :deep(.authoring-precheck-actions) {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
}

.authoring-page :deep(.authoring-precheck-actions .el-button + .el-button) {
  margin-left: 0;
}

.authoring-page :deep(.el-skeleton) {
  --el-skeleton-color: var(--nk-surface-sunken);
  --el-skeleton-to-color: var(--nk-surface-2);
}

/* Enforce <= 500 weight ceiling across UA defaults and Element Plus inner titles */
.authoring-page :deep(:is(strong, b, th, h3, h4, h5, h6)),
.authoring-page :deep(.el-alert__title),
.authoring-page :deep(.el-form-item__label),
.authoring-page :deep(.el-tabs__item) {
  font-weight: 500;
}

/* ── Frameless hero header (matches Dashboard & PrivacyOverview cadence) ── */
.authoring-header {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--nk-s-3) var(--nk-s-4);
  padding: var(--nk-s-1) 0 var(--nk-s-3);
  border-bottom: 1px solid var(--nk-line);
}

/* Project detail header: two dedicated rows so title & status never squeeze against 5 actions */
.authoring-header--project {
  flex-direction: column;
  align-items: stretch;
  gap: var(--nk-s-3);
}

.authoring-header__title {
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: var(--nk-s-3);
  flex: 1 1 280px;
  min-width: 0;
}

.authoring-header--project .authoring-header__title {
  flex: none;
  width: 100%;
}

.authoring-header__heading {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  flex: 1 1 0;
}

.authoring-header__title h2 {
  margin: 0;
  min-width: 0;
  font: var(--nk-type-page-title);
  letter-spacing: var(--nk-type-page-title-track);
  color: var(--nk-ink);
  overflow-x: clip;
  overflow-y: visible;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.authoring-header__meta {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-1) var(--nk-s-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.authoring-header__meta :deep(.status-indicator) {
  white-space: nowrap;
  flex-shrink: 0;
}

.authoring-meta-sep {
  color: var(--nk-ink-3);
  user-select: none;
}

.authoring-header__type {
  color: var(--nk-ink-2);
  font-weight: 500;
  white-space: nowrap;
}

.authoring-header__version {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
  white-space: nowrap;
}

.authoring-header__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
  margin-left: auto;
}

.authoring-header--project .authoring-header__actions {
  margin-left: 0;
  width: 100%;
}

.authoring-header__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.authoring-header__link,
.authoring-header__link:hover,
.authoring-header__link:focus,
.authoring-header__link:visited {
  text-decoration: none;
}

.authoring-header__actions :deep(.el-button.authoring-header__danger) {
  margin-inline-start: auto;
}

.authoring-notice {
  margin: 0;
}

/* ── Project tabs directly on ice glass (no outer card wrapper) ── */
.authoring-workspace-body {
  min-width: 0;
}

.authoring-tabs :deep(.el-tabs__header) {
  margin: 0 0 var(--nk-s-4);
}

.authoring-tabs :deep(.el-tabs__content) {
  overflow: visible;
}

.authoring-tabs :deep(.el-tab-pane) {
  animation: authoring-pane-enter var(--nk-t-base) var(--nk-ease) backwards;
}

@keyframes authoring-pane-enter {
  from {
    opacity: 0;
    transform: translateY(calc(var(--nk-rise-shift, 14px) * 0.5));
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

.authoring-empty-card {
  padding: var(--nk-s-5);
}

@media (max-width: 768px) {
  .authoring-page {
    padding: var(--content-padding-compact);
    gap: var(--nk-s-4);
  }

  .authoring-header__actions {
    margin-left: 0;
    width: 100%;
  }

  .authoring-header__danger {
    margin-inline-start: auto;
  }
}

@media (prefers-reduced-motion: reduce) {
  .authoring-tabs :deep(.el-tab-pane) {
    animation: none;
  }
}
</style>
