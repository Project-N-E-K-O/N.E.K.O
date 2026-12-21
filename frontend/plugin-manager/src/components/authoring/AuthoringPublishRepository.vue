<template>
  <div class="authoring-publish-repository">
    <div class="authoring-precheck-actions">
      <el-button
        v-if="canCreate"
        type="primary"
        :icon="PlusIcon"
        :loading="creating"
        :disabled="environmentBlocked"
        @click="createRepo"
      >
        {{ creating ? t('authoring.publishCreatingRepo') : t('authoring.publishCreateRepo') }}
      </el-button>
      <el-button :loading="updating" @click="previewWorkflows">
        {{ t('authoring.workflowPreview') }}
      </el-button>
    </div>

    <div v-if="changes" class="authoring-workflow-preview">
      <ul class="authoring-workflow-list">
        <li v-for="change in changes" :key="change.path" class="authoring-workflow-row">
          <code class="authoring-workflow-row__path">{{ change.path }}</code>
          <span
            class="authoring-workflow-row__status"
            :class="`authoring-workflow-row__status--${change.status.toLowerCase()}`"
          >
            {{ change.status }}
          </span>
        </li>
      </ul>
      <div class="authoring-precheck-actions">
        <el-button
          type="primary"
          :plain="canCreate"
          :disabled="!canApply"
          :loading="updating"
          @click="updateWorkflows"
        >
          {{ t('authoring.workflowApply') }}
        </el-button>
      </div>
    </div>

    <el-alert v-if="workflowError" :title="workflowError" type="error" :closable="false" show-icon />
    <el-alert
      v-if="createdUrl"
      :title="t('authoring.publishRepoCreated', { repo: createdUrl })"
      type="success"
      :closable="false"
      show-icon
    />
    <el-alert
      v-if="manualSteps.length"
      :title="t('authoring.publishRepoManualTitle')"
      type="info"
      :closable="false"
      show-icon
    >
      <p class="authoring-small">{{ t('authoring.publishRepoManualHint') }}</p>
      <pre class="authoring-publish-manual">{{ manualSteps.join('\n') }}</pre>
    </el-alert>
    <el-alert v-if="createError" :title="createError" type="error" :closable="false" show-icon />
    <ul v-if="notes.length" class="authoring-publish-notes">
      <li v-for="note in notes" :key="note.key" class="authoring-muted authoring-small">
        {{ t(`authoring.${note.key}`, note.params ?? {}) }}
      </li>
    </ul>
  </div>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useLocalizedError } from '@/composables/useLocalizedError'
import { iconPlus } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import {
  applyProjectWorkflows,
  createPluginProjectRepo,
  previewProjectWorkflows,
  type ProjectWorkflowChange,
  type Toolchain,
} from '@/api/pluginProjects'
import type { FlowMessage } from '@/components/authoring/publishFlow'
import { useProjectErrorMessage } from '@/composables/useAuthoringProjects'
import { toolEnvironmentReady } from '@/components/authoring/toolEnvironment'
const PlusIcon = nekoElIcon(iconPlus)

/**
 * Step 1 extras: repository creation, offered only when the project is a git
 * repo with no origin yet (a foreign origin is reported in the step detail),
 * and the non-blocking repository notes.
 */
const props = defineProps<{
  projectId: string
  canCreate: boolean
  notes: FlowMessage[]
  environment?: Toolchain['tool_environment']
}>()
const emit = defineEmits<{ created: [] }>()
const { t } = useI18n()
const describeError = useProjectErrorMessage()
const creating = ref(false)
const createdUrl = ref('')
const manualSteps = ref<string[]>([])
const createFailure = useLocalizedError(describeError, 'repoCreateFailed')
const createError = createFailure.message
const workflowFailure = useLocalizedError(describeError, 'workflowUpdateFailed')
const workflowError = workflowFailure.message
const changes = ref<ProjectWorkflowChange[]>()
const updating = ref(false)
const canApply = computed(() =>
  changes.value?.some(change => change.status === 'ADD' || change.status === 'UPGRADE') &&
  !changes.value.some(change => change.status === 'CONFLICT')
)
// Unknown until the toolchain is read: the server refuses with a clear 503 then.
const environmentBlocked = computed(() => !!props.environment && !toolEnvironmentReady(props.environment))
let disposed = false
onUnmounted(() => {
  disposed = true
})

async function previewWorkflows() {
  updating.value = true
  workflowFailure.clear()
  changes.value = undefined
  try {
    changes.value = await previewProjectWorkflows(props.projectId)
  } catch (error) {
    workflowFailure.set(error)
  } finally {
    updating.value = false
  }
}

async function updateWorkflows() {
  updating.value = true
  workflowFailure.clear()
  let applied: ProjectWorkflowChange[]
  try {
    applied = await applyProjectWorkflows(props.projectId)
  } catch (error) {
    // The server writes file by file without rolling back: a failed apply may
    // still have changed some of them, so the parent and preview re-read.
    workflowFailure.set(error)
    emit('created')
    await refreshPreview()
    updating.value = false
    return
  }
  if (applied.some(change => change.status === 'CONFLICT')) {
    // A conflict writes nothing.
    changes.value = applied
    updating.value = false
    return
  }
  // The files changed: refresh the parent even if the follow-up preview fails,
  // and never keep offering the changes just written.
  changes.value = undefined
  emit('created')
  try {
    changes.value = await previewProjectWorkflows(props.projectId)
  } catch (error) {
    workflowFailure.set(error)
  } finally {
    updating.value = false
  }
}

/** Re-read the preview after a failed apply; keep the apply's error if this fails too. */
async function refreshPreview() {
  try {
    changes.value = await previewProjectWorkflows(props.projectId)
  } catch {
    changes.value = undefined
  }
}

async function createRepo() {
  if (creating.value) return
  creating.value = true
  createdUrl.value = ''
  manualSteps.value = []
  createFailure.clear()
  try {
    const result = await createPluginProjectRepo(props.projectId)
    if (disposed) return
    if (result.status === 'created') {
      createdUrl.value = result.repository_url
      emit('created')
    } else if (result.status === 'manual') {
      // gh is unavailable: surface the steps the CLI printed so the user can
      // create the repository by hand, then refresh.
      manualSteps.value = result.log
    } else {
      createFailure.set(result.log.length ? new Error(result.log.join('\n')) : null)
    }
  } catch (error) {
    createFailure.set(error)
  } finally {
    creating.value = false
  }
}
</script>

<style scoped>
.authoring-publish-repository {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
}

.authoring-publish-repository:empty {
  display: none;
}

.authoring-workflow-preview {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  padding-top: var(--nk-s-2);
  border-top: 1px solid var(--nk-line);
}

.authoring-workflow-list {
  margin: 0;
  padding: 0;
  list-style: none;
  border-bottom: 1px solid var(--nk-line);
}

.authoring-workflow-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  padding: 7px 0;
  border-top: 1px solid var(--nk-line);
}

.authoring-workflow-row:first-child {
  border-top: 0;
}

.authoring-workflow-row__path {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  letter-spacing: 0;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.authoring-workflow-row__status {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.authoring-workflow-row__status--add,
.authoring-workflow-row__status--upgrade {
  color: var(--nk-primary-ink);
}

.authoring-workflow-row__status--conflict {
  color: var(--nk-danger);
}

.authoring-workflow-row__status--ok,
.authoring-workflow-row__status--unchanged {
  color: var(--nk-ok);
}

.authoring-publish-manual {
  margin: var(--nk-s-1) 0 0;
  padding: var(--nk-s-2) var(--nk-s-3);
  border: 1px solid var(--nk-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink-2);
  font: 400 var(--nk-fs-xs)/1.7 var(--nk-font-mono);
  letter-spacing: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.authoring-publish-notes {
  margin: 0;
  padding: var(--nk-s-2) 0 0 var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
</style>
