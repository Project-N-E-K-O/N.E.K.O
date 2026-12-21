<template>
  <div class="authoring-submission-draft">
    <el-alert v-if="actionError" :title="actionError" type="error" :closable="false" show-icon />
    <el-alert
      v-if="issues.length"
      :title="t('authoring.submissionPreflightIssues')"
      type="warning"
      :closable="false"
      show-icon
    >
      <ul class="authoring-submission-notes">
        <li v-for="issue in issues" :key="`${issue.field}:${issue.message}`">
          <span class="authoring-issue-msg">{{ issue.message }}</span>
          <code class="authoring-issue-field"> {{ issue.field }}</code>
          <span v-if="issue.current" class="authoring-small">
            · {{ t('authoring.submissionIssueCurrent', { value: issue.current }) }}</span
          >
          <span v-if="issue.expected" class="authoring-small">
            · {{ t('authoring.submissionIssueExpected', { value: issue.expected }) }}</span
          >
          <div v-if="issue.remedy" class="authoring-muted authoring-small">{{ issue.remedy }}</div>
        </li>
      </ul>
    </el-alert>
    <el-alert
      v-if="previewNotes.length"
      :title="t('authoring.submissionPreviewNotes')"
      type="warning"
      :closable="false"
      show-icon
    >
      <ul class="authoring-submission-notes">
        <li v-for="note in previewNotes" :key="note">{{ note }}</li>
      </ul>
    </el-alert>

    <el-form label-position="top" class="authoring-submission-form" @submit.prevent>
      <el-form-item v-if="!draft" :label="t('authoring.submissionPluginName')" required>
        <el-input
          v-model="pluginName"
          :maxlength="PLUGIN_NAME_MAX_LENGTH"
          :disabled="acting"
          show-word-limit
        />
      </el-form-item>
      <AuthoringSubmissionMetadata
        v-model:zone-slug="zoneSlug"
        v-model:tags="tags"
        :zones="zones"
        :zones-loading="zonesLoading"
        :zones-error="zonesError"
        :required="metadataRequired"
        :disabled="acting"
      />
    </el-form>
    <p v-if="metadataBlocking" class="authoring-muted authoring-small authoring-submission-hint">
      {{ t('authoring.submissionMetadataRequired') }}
    </p>
    <p v-if="!pushedHead" class="authoring-muted authoring-small authoring-submission-hint">
      {{ t('authoring.submissionHeadNotPushed') }}
    </p>

    <div class="authoring-precheck-actions">
      <el-button
        v-if="draft"
        type="primary"
        :icon="SendIcon"
        :loading="acting"
        :disabled="metadataBlocking || !pushedHead"
        @click="confirmSubmit"
      >
        {{ t('authoring.submissionSubmitReview') }}
      </el-button>
      <el-button v-if="draft && metadataDirty" :icon="SaveIcon" :disabled="acting" @click="saveMetadata">
        {{ t('authoring.submissionSaveMetadata') }}
      </el-button>
      <el-button
        v-if="!draft"
        type="primary"
        :icon="PlusIcon"
        :loading="acting"
        :disabled="metadataBlocking || !pushedHead || !pluginName.trim()"
        @click="createDraft"
      >
        {{ acting ? t('authoring.submissionCreatingDraft') : t('authoring.submissionCreateDraft') }}
      </el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { AuthoringMessageKey } from '@/i18n/authoring'
import { useLocalizedError } from '@/composables/useLocalizedError'
import { ElMessageBox } from 'element-plus'
import { iconPlus, iconSave, iconSend } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import AuthoringSubmissionMetadata from '@/components/authoring/AuthoringSubmissionMetadata.vue'
import { describeSubmissionError } from '@/components/authoring/submissionErrors'
import {
  MarketSubmissionError,
  PLUGIN_NAME_MAX_LENGTH,
  SHORT_DESCRIPTION_MAX_LENGTH,
  createSubmissionDraft,
  preflightSubmission,
  submitSubmission,
  updateSubmissionDraft,
  type MarketSubmission,
  type MarketZone,
  type PreflightIssue,
  type SubmissionDraftCreate,
  type SubmissionDraftUpdate,
} from '@/api/marketSubmissions'
const PlusIcon = nekoElIcon(iconPlus)
const SaveIcon = nekoElIcon(iconSave)
const SendIcon = nekoElIcon(iconSend)

/**
 * A new draft (when `draft` is null) or the author's open draft: plugin name,
 * zone and tags, then submit. Drafts change through PUT /draft and go to
 * review through /submit; /revision is only for submitted submissions.
 */
const props = defineProps<{
  draft: MarketSubmission | null
  repoUrl: string
  pluginId: string
  pluginName: string
  pluginDescription: string
  /** The commit the Market reviews; null until HEAD is pushed. */
  pushedHead: string | null
  zones: MarketZone[]
  zonesLoading: boolean
  zonesError: string
}>()
const emit = defineEmits<{
  (event: 'updated', submission: MarketSubmission): void
  (event: 'conflict', submissionId: number): void
}>()
const { t } = useI18n()

const acting = ref(false)
const actionFailure = useLocalizedError<AuthoringMessageKey>(
  (error: unknown, fallback: AuthoringMessageKey) => describeSubmissionError(t, error, fallback),
  'submissionCreateFailed'
)
const actionError = actionFailure.message
const issues = ref<PreflightIssue[]>([])
const previewWarnings = ref<string[]>([])
const workflowMissing = ref(false)
const previewNotes = computed(() => [
  ...previewWarnings.value,
  ...(workflowMissing.value ? [t('authoring.submissionWorkflowMissing')] : []),
])
const pluginName = ref(props.pluginName.slice(0, PLUGIN_NAME_MAX_LENGTH))
const zoneSlug = ref('')
const tags = ref<string[]>([])

// A draft read from the Market shows its own zone and tags.
watch(
  () => props.draft?.current_snapshot,
  (snapshot) => {
    if (!snapshot) return
    zoneSlug.value = snapshot.zone_slug ?? ''
    tags.value = [...(snapshot.tags ?? [])]
  },
  { immediate: true }
)

/** The Market blocks a first approval without them; an already bound plugin keeps its own. */
const metadataRequired = computed(() => props.draft?.plugin_id == null)
const metadataBlocking = computed(
  () => metadataRequired.value && (!zoneSlug.value || tags.value.length === 0)
)
const metadataDirty = computed(() => {
  const snapshot = props.draft?.current_snapshot
  if (!snapshot) return false
  return (
    zoneSlug.value !== (snapshot.zone_slug ?? '') ||
    tags.value.join('\n') !== (snapshot.tags ?? []).join('\n')
  )
})

function metadataPayload(): Pick<SubmissionDraftUpdate, 'zone_slug' | 'tags'> {
  return { zone_slug: zoneSlug.value || undefined, tags: tags.value }
}

function startAction() {
  acting.value = true
  actionFailure.clear()
  issues.value = []
  previewWarnings.value = []
  workflowMissing.value = false
}

async function createDraft() {
  const head = props.pushedHead
  if (props.draft || !head || acting.value) return
  startAction()
  const description = props.pluginDescription.trim()
  // Pin the pushed HEAD: the first release lists at once only from the approved commit.
  const payload: SubmissionDraftCreate = {
    repo_url: props.repoUrl,
    plugin_name: pluginName.value.trim(),
    plugin_slug: props.pluginId,
    plugin_directory: '',
    description: description || undefined,
    ...metadataPayload(),
    submitted_ref: head,
    resolved_commit: head,
    metadata: { source: 'neko_plugin_workbench' },
  }
  try {
    const check = await preflightSubmission(payload)
    issues.value = check.issues
    const preview = check.preview
    if (preview) {
      previewWarnings.value = preview.warnings
      workflowMissing.value = preview.workflow_status !== 'available'
    }
    if (!check.ready || !preview) return
    // The Market's own resolution of the repository wins over what was sent.
    const created = await createSubmissionDraft({
      ...payload,
      submitted_ref: preview.submitted_ref,
      resolved_commit: preview.resolved_commit,
      commit_url: preview.commit_url,
      license_name: preview.license_name ?? undefined,
      short_description:
        preview.short_description || description.slice(0, SHORT_DESCRIPTION_MAX_LENGTH) || undefined,
    })
    emit('updated', created)
  } catch (error) {
    if (error instanceof MarketSubmissionError && error.code === 'open_submission_exists') {
      emit('conflict', Number(error.detail.submission_id))
      return
    }
    actionFailure.set(error, 'submissionCreateFailed')
  } finally {
    acting.value = false
  }
}

async function saveMetadata() {
  const current = props.draft
  if (!current || acting.value) return
  startAction()
  try {
    emit('updated', await updateSubmissionDraft(current.id, metadataPayload()))
  } catch (error) {
    actionFailure.set(error, 'submissionSaveMetadataFailed')
  } finally {
    acting.value = false
  }
}

async function confirmSubmit() {
  const current = props.draft
  const head = props.pushedHead
  if (!current || !head || acting.value || metadataBlocking.value) return
  try {
    await ElMessageBox.confirm(
      t('authoring.submissionConfirmSubmit'),
      t('authoring.submissionConfirmSubmitTitle'),
      {
        type: 'warning',
        confirmButtonText: t('authoring.submissionSubmitReview'),
        cancelButtonText: t('common.cancel'),
      }
    )
  } catch {
    return
  }
  startAction()
  try {
    // Submit re-resolves the stored ref and commit, so the draft first points
    // at the pushed HEAD and the current plugin ID.
    const snapshot = current.current_snapshot
    const update: SubmissionDraftUpdate = {}
    if (snapshot?.submitted_ref !== head || head.toLowerCase() !== (snapshot?.resolved_commit ?? '').toLowerCase()) {
      update.submitted_ref = head
      update.resolved_commit = head
    }
    if (props.pluginId !== snapshot?.plugin_slug) update.plugin_slug = props.pluginId
    if (metadataDirty.value) Object.assign(update, metadataPayload())
    if (Object.keys(update).length) emit('updated', await updateSubmissionDraft(current.id, update))
    emit('updated', await submitSubmission(current.id))
  } catch (error) {
    actionFailure.set(error, 'submissionSubmitFailed')
  } finally {
    acting.value = false
  }
}
</script>

<style scoped>
.authoring-submission-draft {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
}

.authoring-submission-form :deep(.el-form-item:last-child) {
  margin-bottom: 0;
}

.authoring-submission-notes {
  margin: 0;
  padding-left: var(--nk-s-4);
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.authoring-issue-msg {
  font-weight: 500;
  color: var(--nk-ink);
}

.authoring-issue-field {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.authoring-submission-hint {
  margin: 0;
}
</style>
