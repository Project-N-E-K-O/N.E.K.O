<template>
  <el-drawer
    class="knowledge-pack-drawer"
    :model-value="modelValue"
    :title="exportsOnly ? t('knowledge.exportHistoryTitle') : pack?.source.name || pack?.pack_id"
    size="min(720px, 96vw)"
    @close="emit('update:modelValue', false)"
  >
    <div v-if="pack || exportsOnly" class="pack-drawer-body">
      <!-- Pure-typographic summary meta bar (preserves .pack-summary .el-tag DOM contract, visually de-pilled) -->
      <div v-if="pack && !exportsOnly" class="pack-summary">
        <el-tag
          class="pack-summary__state"
          :type="pack.enabled === false ? 'info' : 'success'"
        >{{ t(pack.enabled === false ? 'knowledge.entryDisabled' : 'knowledge.entryEnabled') }}</el-tag>
        <span class="pack-summary__sep" aria-hidden="true">·</span>
        <code class="pack-summary__id">{{ pack.pack_id }}</code>
        <span class="pack-summary__sep" aria-hidden="true">·</span>
        <span class="pack-summary__vectors">
          {{ t('knowledge.vectorCounts', { ready: pack.chunks_ready, total: pack.chunks_total }) }}
        </span>
      </div>

      <!-- Source documents section (single-layer flow, hairline table) -->
      <section v-if="pack && !exportsOnly && pack.sources_managed === true" class="drawer-section">
        <header class="drawer-section__head">
          <h3 class="drawer-section__title">
            <span class="nk-capbox">{{ t('knowledge.sourceDocuments') }}</span>
          </h3>
          <input ref="sourceInput" type="file" accept=".txt,.md,.docx,.pdf" hidden @change="selectSource" />
          <el-button v-if="!pack.retained" size="small" type="primary" plain @click="chooseSource()">
            {{ t('knowledge.addSource') }}
          </el-button>
        </header>

        <div class="drawer-table-wrap">
          <el-table :data="documents" v-loading="loading" :empty-text="t('knowledge.noSources')">
            <el-table-column :label="t('knowledge.sourceName')" min-width="210" show-overflow-tooltip>
              <template #default="scope">
                <code class="source-doc-name">{{ scope.row.name }}</code>
                <span v-if="scope.row.removed" class="source-removed-note">{{ t('knowledge.removedSource') }}</span>
              </template>
            </el-table-column>
            <el-table-column :label="t('knowledge.sourceChars')" width="78" align="right">
              <template #default="scope">
                <span class="drawer-num">{{ scope.row.chars }}</span>
              </template>
            </el-table-column>
            <el-table-column :label="t('knowledge.sourceVersion')" width="64" align="right">
              <template #default="scope">
                <span class="drawer-num">{{ scope.row.current_version ?? '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column :label="t('knowledge.actions')" min-width="206" align="right">
              <template #default="scope">
                <div class="source-actions">
                  <el-button size="small" @click="showVersions(scope.row)">{{ t('knowledge.sourceHistory') }}</el-button>
                  <el-button v-if="!pack.retained && !scope.row.removed" size="small" @click="chooseSource(scope.row)">
                    {{ t('knowledge.replaceSource') }}
                  </el-button>
                  <el-button
                    v-if="!pack.retained && !scope.row.removed"
                    size="small"
                    type="danger"
                    :disabled="mutating"
                    @click="removeSource(scope.row)"
                  >
                    {{ t('knowledge.remove') }}
                  </el-button>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </section>

      <!-- Export & Share section (single-layer accent strip + hairline artifact rows, zero card-in-drawer nesting) -->
      <section class="drawer-section export-panel">
        <div v-if="pack && !exportsOnly" class="export-create">
          <div class="export-heading">
            <div class="export-heading-copy">
              <h3 class="drawer-section__title">
                <span class="nk-capbox">{{ t('knowledge.exportTitle') }}</span>
              </h3>
              <p class="export-scope">{{ t('knowledge.exportScope') }}</p>
            </div>
            <div v-if="!pack.retained" class="export-actions">
              <!-- Export still uses the existing task and vector-readiness gate. -->
              <el-button type="primary" :loading="exporting" :disabled="exporting || !exportReady" @click="exportPack()">
                <el-icon><Download /></el-icon><span>{{ t('knowledge.exportPackage') }}</span>
              </el-button>
            </div>
          </div>

          <template v-if="!pack.retained">
            <div class="export-readiness" :class="{ 'is-ready': exportReady }" role="status">
              <el-icon aria-hidden="true"><CircleCheck v-if="exportReady" /><Clock v-else /></el-icon>
              <span>{{ t(exportReadinessHint) }}</span>
            </div>
            <p class="export-version-hint">{{ t('knowledge.exportAutoVersionHint') }}</p>
          </template>
        </div>

        <p v-if="exportsOnly" class="export-version-hint export-version-hint--standalone">
          {{ t('knowledge.retainedExportsHint') }}
        </p>

        <div class="export-history-block">
          <header class="export-history-heading">
            <h4><span class="nk-capbox">{{ t('knowledge.exportHistoryTitle') }}</span></h4>
            <span class="export-count">{{ exports.length }}</span>
          </header>

          <p v-if="!exports.length" class="export-empty">
            <el-icon :size="16" aria-hidden="true"><Document /></el-icon>
            <span>{{ t('knowledge.exportEmpty') }}</span>
          </p>

          <div v-else class="export-history">
            <article v-for="job in exports" :key="job.job_id" class="artifact-row">
              <div class="artifact-main">
                <div class="artifact-head">
                  <!-- Opaque task/release identities remain protocol metadata, never card titles. -->
                  <div class="artifact-name">{{ job.result?.name || pack?.source.name || t('knowledge.pack') }}</div>
                  <span
                    class="artifact-status"
                    :class="job.state === 'active' ? 'artifact-status--ok' : job.state === 'failed' ? 'artifact-status--danger' : 'artifact-status--muted'"
                  >
                    <span
                      class="artifact-dot"
                      :class="job.state === 'active' ? 'artifact-dot--ok' : job.state === 'failed' ? 'artifact-dot--danger' : 'artifact-dot--muted'"
                      aria-hidden="true"
                    />
                    <span class="nk-capbox">
                      {{ t(job.state === 'active' ? 'knowledge.exportCompleted' : `knowledge.${job.state === 'queued' ? 'jobQueued' : job.state === 'building' ? 'jobBuilding' : job.state === 'failed' ? 'jobFailed' : 'jobCancelled'}`) }}
                    </span>
                  </span>
                </div>

                <div class="artifact-meta">
                  <time class="drawer-num" :datetime="job.created_at" :title="t('knowledge.exportTime')">
                    {{ formatTime(job.created_at, true) }}
                  </time>
                  <template v-if="job.result">
                    <span class="pack-summary__sep" aria-hidden="true">·</span>
                    <span class="drawer-num" :title="t('knowledge.exportSize')">{{ formatSize(job.result.bytes) }}</span>
                    <span class="pack-summary__sep" aria-hidden="true">·</span>
                    <span class="artifact-format">ZIP</span>
                  </template>
                </div>
              </div>

              <div v-if="job.state === 'active' && job.result?.artifact_id" class="artifact-actions">
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="downloading === job.job_id"
                  :disabled="deleting === job.job_id"
                  @click="download(job)"
                >
                  <el-icon><Download /></el-icon><span>{{ t('knowledge.downloadExport') }}</span>
                </el-button>
                <el-button size="small" :disabled="deleting === job.job_id" @click="preparePublication(job)">
                  {{ t('knowledge.publishMarket') }}
                </el-button>
                <el-button
                  class="artifact-delete"
                  size="small"
                  type="danger"
                  :loading="deleting === job.job_id"
                  :disabled="downloading === job.job_id || publishing || (publicationOpen && publicationJob?.job_id === job.job_id)"
                  @click="deleteExport(job)"
                >
                  {{ t('knowledge.deleteExport') }}
                </el-button>
              </div>
            </article>
          </div>
        </div>
      </section>
    </div>

    <KnowledgeSourceImport v-model="sourceDialog" :file="sourceFile" :pack="pack" :doc-id="replacing?.doc_id" @committed="sourceCommitted" />

    <el-dialog v-model="historyOpen" :title="t('knowledge.sourceHistory')" append-to-body width="min(640px, 94vw)">
      <div class="dialog-flow">
        <template v-if="requiresAcknowledgment">
          <el-alert :title="t('knowledge.enabledPackDisclosure')" type="warning" :closable="false" show-icon />
          <el-checkbox v-model="acknowledged" class="dialog-check" data-testid="source-restore-privacy-confirm">
            {{ t('knowledge.acknowledgeEnabledPack') }}
          </el-checkbox>
        </template>
        <div class="drawer-table-wrap">
          <el-table :data="versions" v-loading="versionsLoading">
            <el-table-column :label="t('knowledge.sourceVersion')" width="84" align="right">
              <template #default="scope"><span class="drawer-num">{{ scope.row.version }}</span></template>
            </el-table-column>
            <el-table-column prop="name" :label="t('knowledge.sourceName')" min-width="150" />
            <el-table-column :label="t('knowledge.time')" min-width="156">
              <template #default="scope"><span class="drawer-num">{{ formatTime(scope.row.created_at) }}</span></template>
            </el-table-column>
            <el-table-column :label="t('knowledge.actions')" min-width="112" align="right">
              <template #default="scope">
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :disabled="scope.row.current || mutating || (requiresAcknowledgment && !acknowledged)"
                  @click="restore(scope.row)"
                >
                  {{ t('knowledge.restoreSource') }}
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </div>
    </el-dialog>

    <el-dialog
      v-model="publicationOpen"
      :title="t('knowledge.publishMarket')"
      append-to-body
      width="min(640px, 94vw)"
      :close-on-click-modal="!publishing"
      :close-on-press-escape="!publishing"
      :show-close="!publishing"
    >
      <div class="dialog-flow">
        <el-alert type="warning" :closable="false" show-icon :title="t('knowledge.publishDisclosure')" />
        <p class="publication-pack-name">{{ publicationJob?.result?.name || pack?.source.name || t('knowledge.pack') }}</p>
        <el-form label-position="top" class="dialog-form">
          <el-form-item :label="t('knowledge.publishTitle')">
            <el-input v-model="publicationTitle" :disabled="publicationStarted" maxlength="120" />
          </el-form-item>
          <el-form-item :label="t('knowledge.publishDescription')">
            <el-input v-model="publicationDescription" :disabled="publicationStarted" type="textarea" maxlength="2000" :rows="4" />
          </el-form-item>
          <el-checkbox
            v-if="publicationMarketReady"
            v-model="publicationConfirmed"
            class="dialog-check"
            data-testid="knowledge-publish-confirm"
          >
            {{ t('knowledge.publishConfirmation') }}
          </el-checkbox>
        </el-form>
        <p v-if="!publicationMarketReady" class="dialog-auth-note" role="status">
          {{ t(authCheck === 'loading' ? 'common.loading' : authCheck === 'unpaired' ? 'market.pairRequired' : authCheck === 'failed' ? 'market.loginFailed'
            : marketAuthStateMessageKey || (marketAuthBusy ? 'market.loginStarted' : 'knowledge.reasons.market_auth_required')) }}
        </p>
      </div>
      <template #footer>
        <el-button text :disabled="publishing" @click="publicationOpen = false">{{ t('common.cancel') }}</el-button>
        <el-button
          v-if="publicationMarketReady"
          type="primary"
          :disabled="!publicationConfirmed || !publicationTitle.trim()"
          :loading="publishing"
          @click="publish"
        >
          {{ t('knowledge.publishMarket') }}
        </el-button>
        <el-button
          v-else-if="authCheck === 'ready' && (!marketAuthStateMessageKey || marketAuth.market_state === 'token_rejected')"
          type="primary"
          :loading="marketAuthBusy"
          @click="startMarketLogin()"
        >
          {{ t('knowledge.loginToMarket') }}
        </el-button>
        <el-button v-else type="primary" :loading="authCheck === 'loading' || marketAuthBusy" @click="checkPublicationAuth">
          {{ t('common.refresh') }}
        </el-button>
      </template>
    </el-dialog>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { CircleCheck, Clock, Document, Download } from '@element-plus/icons-vue'
import { useI18n } from 'vue-i18n'
import dayjs from 'dayjs'
import { createKnowledgePublicationId, knowledgeApi, knowledgeFailureReason, type KnowledgeDocument, type KnowledgeDocumentVersion, type KnowledgeImportResponse, type KnowledgePack, type KnowledgePackJob } from '@/api/knowledge'
import KnowledgeSourceImport from './KnowledgeSourceImport.vue'
import { useMarketAuth } from '@/composables/useMarketAuth'

// The global export history has no live pack. Reuse this instance's existing
// deletion tombstones and frozen publication requests when switching modes.
const props = defineProps<{ modelValue: boolean; pack: KnowledgePack | null; jobs: KnowledgePackJob[]; exportsOnly?: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [boolean]; updated: [response?: KnowledgeImportResponse] }>()
const { t, locale } = useI18n()
const documents = ref<KnowledgeDocument[]>([])
const loading = ref(false)
const mutating = ref(false)
const sourceInput = ref<HTMLInputElement | null>(null)
const sourceFile = ref<File | null>(null)
const sourceDialog = ref(false)
const replacing = ref<KnowledgeDocument | null>(null)
const historyOpen = ref(false)
const historySource = ref<KnowledgeDocument | null>(null)
const acknowledged = ref(false)
const requiresAcknowledgment = computed(() => Boolean(props.pack && props.pack.enabled !== false))
const versions = ref<KnowledgeDocumentVersion[]>([])
const versionsLoading = ref(false)
const exporting = ref(false)
// Stored-vector provenance, rather than local indexing policy or the current
// encoder's ready count, determines whether a complete package can be exported.
const exportReady = computed(() => props.pack?.export_ready === true)
// A disabled local policy needs an explicit action; a broken pack needs repair instead.
const exportReadinessHint = computed(() => {
  if (exportReady.value) return 'knowledge.exportReadyHint'
  if (props.pack?.broken) return 'knowledge.brokenHint'
  // Only missing vectors can be filled by turning local vectors on; other
  // readiness gaps (a stale revision or mixed specs) keep the waiting hint.
  const pack = props.pack
  const missing = typeof pack?.chunks_ready === 'number' && typeof pack?.chunks_total === 'number'
    && pack.chunks_ready < pack.chunks_total
  return pack?.local_embedding === false && missing ? 'knowledge.exportLocalVectorsOff' : 'knowledge.exportVectorWaiting'
})
const downloading = ref('')
const deleting = ref('')
// A successful durable deletion must not reappear while parent polling catches up.
const deletedExports = ref(new Set<string>())
const publicationOpen = ref(false)
const publicationJob = ref<KnowledgePackJob | null>(null)
const publicationTitle = ref('')
const publicationDescription = ref('')
const publicationConfirmed = ref(false)
const publicationStarted = ref(false)
const publishing = ref(false)
const { marketAuth, marketAuthBusy, marketAuthCheck: authCheck, marketAuthStateMessageKey,
  loadMarketAuthStatus, startMarketLogin, onExternalAccountChange } = useMarketAuth()
const publicationMarketReady = computed(() => authCheck.value === 'ready' && marketAuth.value.authenticated && !marketAuthStateMessageKey.value)
let marketAccountGeneration = 0
let publicationId = ''
// Keep uncertain requests per immutable artifact, even after opening another form.
const publicationRequests = new Map<string, { id: string; title: string; description: string }>()
let generation = 0
let historyGeneration = 0
// Retain old tasks on disk without exposing a retired JSON artifact's download.
const exports = computed(() => props.jobs.filter(job => job.kind === 'pack_export'
  && (props.exportsOnly ? job.state === 'active' && Boolean(job.result?.artifact_id) : job.pack_id === props.pack?.pack_id)
  && !deletedExports.value.has(job.job_id)
  && (!job.result || job.result.format_version === 2)))

watch([() => props.modelValue, () => props.pack?.pack_id, () => props.exportsOnly], () => {
  generation += 1
  historyGeneration += 1
  documents.value = []
  historyOpen.value = false
  acknowledged.value = false
  sourceDialog.value = false
  if (props.modelValue && props.pack && !props.exportsOnly) void loadDocuments()
}, { immediate: true })
watch(requiresAcknowledgment, () => { acknowledged.value = false })
watch(publicationOpen, (open, _, onCleanup) => {
  if (!open) return
  onCleanup(onExternalAccountChange(() => {
    marketAccountGeneration += 1
    publicationConfirmed.value = false
    void loadMarketAuthStatus()
  }))
})
watch(() => props.jobs.map(job => `${job.job_id}:${job.state}`).join('|'), () => {
  if (props.modelValue && props.pack && !props.exportsOnly) void loadDocuments()
})
onBeforeUnmount(() => { generation += 1; historyGeneration += 1 })

function failure(error: unknown) { ElMessage.error(t(`knowledge.reasons.${knowledgeFailureReason(error)}`)) }
function formatTime(value: string, seconds = false) { const date = value ? dayjs(value) : null; return date?.isValid() ? date.format(seconds ? 'YYYY-MM-DD HH:mm:ss' : 'YYYY-MM-DD HH:mm') : '—' }
function formatSize(bytes: number) {
  if (!Number.isFinite(bytes) || bytes < 0) return '—'
  const unit = bytes >= 1024 * 1024 ? 'MiB' : bytes >= 1024 ? 'KiB' : 'B'
  const size = unit === 'MiB' ? bytes / (1024 * 1024) : unit === 'KiB' ? bytes / 1024 : bytes
  return `${new Intl.NumberFormat(locale.value, { maximumFractionDigits: 1 }).format(size)} ${unit}`
}

async function loadDocuments() {
  // Local source ownership is a fact about this installation, not the origin label.
  if (!props.pack || props.pack.sources_managed !== true) {
    documents.value = []
    loading.value = false
    return
  }
  const request = ++generation
  loading.value = true
  try {
    const response = await knowledgeApi.sources(props.pack.pack_id)
    if (request === generation) documents.value = response.sources ?? []
  } catch (error) { if (request === generation) failure(error) }
  finally { if (request === generation) loading.value = false }
}

function chooseSource(row?: KnowledgeDocument) {
  replacing.value = row ?? null
  sourceInput.value?.click()
}

function selectSource(event: Event) {
  const input = event.target as HTMLInputElement
  sourceFile.value = input.files?.[0] ?? null
  input.value = ''
  sourceDialog.value = Boolean(sourceFile.value)
}

function sourceCommitted(response: KnowledgeImportResponse) {
  // Keep the real admitted task across both source-import and drawer actions.
  emit('updated', response)
  void loadDocuments()
}

async function showVersions(row: KnowledgeDocument) {
  if (!props.pack) return
  const request = ++historyGeneration
  historySource.value = row
  acknowledged.value = false
  versions.value = []
  historyOpen.value = true
  versionsLoading.value = true
  try {
    const response = await knowledgeApi.sourceVersions({ pack_id: props.pack.pack_id, doc_id: row.doc_id })
    if (request === historyGeneration) versions.value = response.versions
  } catch (error) { if (request === historyGeneration) failure(error) }
  finally { if (request === historyGeneration) versionsLoading.value = false }
}

async function removeSource(row: KnowledgeDocument) {
  if (!props.pack || mutating.value) return
  const packId = props.pack.pack_id
  const docId = row.doc_id
  mutating.value = true
  try {
    try { await ElMessageBox.confirm(t('knowledge.removeSourceConfirm', { name: row.name }), t('common.warning'), { type: 'warning' }) }
    catch { return }
    // Polling or navigation must not retarget an already visible confirmation.
    if (!props.modelValue || props.pack?.pack_id !== packId) {
      ElMessage.error(t('knowledge.reasons.not_found'))
      return
    }
    const response = await knowledgeApi.removeSource({ pack_id: packId, doc_id: docId })
    sourceCommitted(response)
  }
  catch (error) { failure(error) }
  finally { mutating.value = false }
}

async function restore(version: KnowledgeDocumentVersion) {
  if (!props.pack || !historySource.value || mutating.value || (requiresAcknowledgment.value && !acknowledged.value)) return
  mutating.value = true
  const request = historyGeneration
  try {
    // History can include versions rejected on activation. Restoring into an
    // enabled pack needs the same document consent as appending a source.
    const response = await knowledgeApi.restoreSource({ pack_id: props.pack.pack_id, doc_id: historySource.value.doc_id, version: version.version,
      enabled_confirmed: requiresAcknowledgment.value && acknowledged.value })
    // A completed restore must not close another history opened in the meantime.
    if (request === historyGeneration) historyOpen.value = false
    ElMessage.success(t('knowledge.sourceQueued'))
    sourceCommitted(response)
  } catch (error) { failure(error) }
  finally { mutating.value = false }
}

async function exportPack() {
  if (!props.pack || exporting.value || !exportReady.value) return
  exporting.value = true
  try {
    // Release versions belong to the durable server task, not editable UI state.
    await knowledgeApi.exportPack({ pack_id: props.pack.pack_id })
    ElMessage.success(t('knowledge.exportQueued'))
    emit('updated')
  } catch (error) { failure(error) }
  finally { exporting.value = false }
}

async function download(job: KnowledgePackJob) {
  if (!job.result || downloading.value || deleting.value === job.job_id) return
  downloading.value = job.job_id
  try {
    const { blob, filename } = await knowledgeApi.artifact(job.result.artifact_id)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    // The response names the immutable artifact, including older exports whose
    // task records still contain internal identifiers in their old filenames.
    link.download = filename || job.result.filename
    link.click()
    // Let the browser start reading before releasing the local object URL.
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (error) { failure(error) }
  finally { downloading.value = '' }
}

async function deleteExport(job: KnowledgePackJob) {
  if (job.state !== 'active' || !job.result?.artifact_id || deleting.value || downloading.value === job.job_id
    || publishing.value || (publicationOpen.value && publicationJob.value?.job_id === job.job_id)) return
  // Reserve this row before confirmation to prevent duplicate dialogs/actions.
  deleting.value = job.job_id
  try {
    try {
      await ElMessageBox.confirm(t('knowledge.deleteExportConfirm', {
        name: job.result.name || props.pack?.source.name || t('knowledge.pack'), time: formatTime(job.created_at, true),
      }), t('knowledge.deleteExportTitle'), {
        type: 'warning', confirmButtonText: t('knowledge.deleteExport'), cancelButtonText: t('common.cancel'),
      })
    } catch { return }
    const result = await knowledgeApi.deleteExport({ job_id: job.job_id })
    deletedExports.value.add(job.job_id)
    ElMessage.success(t(result.artifact_retained ? 'knowledge.exportDeletedRetained' : 'knowledge.exportDeleted'))
    emit('updated')
  } catch (error) { failure(error) }
  finally { deleting.value = '' }
}

function checkPublicationAuth() {
  if (authCheck.value !== 'loading') void loadMarketAuthStatus()
}

function preparePublication(job: KnowledgePackJob) {
  if (!job.result || deleting.value === job.job_id) return
  const frozen = publicationRequests.get(job.result.artifact_id)
  publicationJob.value = job
  publicationId = frozen?.id ?? createKnowledgePublicationId()
  // Count Unicode code points like the market contract, preserving surrogate pairs.
  publicationTitle.value = frozen?.title ?? Array.from(job.result.name || props.pack?.source.name || job.pack_id).slice(0, 120).join('')
  publicationDescription.value = frozen?.description ?? ''
  publicationStarted.value = Boolean(frozen)
  publicationConfirmed.value = false
  publicationOpen.value = true
  void checkPublicationAuth()
}

async function publish() {
  const job = publicationJob.value
  if (!job?.result || !publicationMarketReady.value || !publicationConfirmed.value || publishing.value || !publicationTitle.value.trim()) return
  const accountGeneration = marketAccountGeneration
  publishing.value = true
  publicationStarted.value = true
  const frozen = publicationRequests.get(job.result.artifact_id) ?? {
    id: publicationId, title: publicationTitle.value.trim(), description: publicationDescription.value,
  }
  publicationRequests.set(job.result.artifact_id, frozen)
  try {
    // A retry reuses the frozen artifact, payload and UUID after a response loss.
    // Credentials remain in the existing plugin bridge, never in this form.
    await knowledgeApi.publish({
      pack_id: job.pack_id, artifact_id: job.result.artifact_id, publish_confirmed: true,
      client_request_id: frozen.id, title: frozen.title, description: frozen.description,
    })
    ElMessage.success(t('knowledge.publishSucceeded'))
    publicationOpen.value = false
  } catch (error) {
    if (knowledgeFailureReason(error) === 'market_auth_required') {
      // An account change already triggered a status check for the new session.
      if (accountGeneration !== marketAccountGeneration) return
      marketAuth.value = { authenticated: false }
      publicationConfirmed.value = false
    } else failure(error)
  }
  finally { publishing.value = false }
}
</script>

<style scoped>
:global(.knowledge-pack-drawer .el-drawer__header) {
  margin: 0;
  padding: var(--nk-s-5) var(--nk-s-6) var(--nk-s-4);
  border-bottom: 1px solid var(--nk-line);
}

:global(.knowledge-pack-drawer .el-drawer__body) {
  padding: var(--nk-s-4) var(--nk-s-6) var(--nk-s-8);
}

.pack-drawer-body {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

/* ── Top pure-typographic pack summary strip (preserves .pack-summary .el-tag DOM contract) ── */
.pack-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px var(--nk-s-2);
  padding-bottom: var(--nk-s-4);
  border-bottom: 1px solid var(--nk-line);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.pack-summary__state {
  height: auto;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  line-height: 1.3;
  --state-dot: var(--nk-ink-3);
}

.pack-summary__state.el-tag--success {
  color: var(--nk-ok);
  --state-dot: var(--nk-ok);
}

.pack-summary__state.el-tag--info {
  color: var(--nk-ink-2);
  --state-dot: var(--nk-ink-3);
}

.pack-summary__state::before {
  content: '';
  display: inline-block;
  width: 7px;
  height: 7px;
  margin-right: 6px;
  border-radius: 50%;
  background: var(--state-dot);
  vertical-align: middle;
}

.pack-summary__sep {
  color: var(--nk-ink-3);
  user-select: none;
}

.pack-summary__id {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
  overflow-wrap: anywhere;
}

.pack-summary__vectors {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink-2);
}

/* ── Single-layer drawer sections ── */
.drawer-section {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  min-width: 0;
  padding: var(--nk-s-5) 0;
}

.drawer-section:first-child {
  padding-top: 0;
}

.drawer-section + .drawer-section {
  border-top: 1px solid var(--nk-line);
}

.drawer-section__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2) var(--nk-s-3);
}

.drawer-section__title {
  margin: 0;
  color: var(--nk-ink);
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
}

.drawer-table-wrap {
  min-width: 0;
  overflow-x: auto;
}

.drawer-table-wrap :deep(.el-table) {
  --el-table-bg-color: transparent;
  --el-table-tr-bg-color: transparent;
  --el-table-border-color: var(--nk-line);
  --el-table-header-bg-color: transparent;
  --el-table-row-hover-bg-color: var(--nk-primary-soft);
}

.drawer-table-wrap :deep(.el-table__inner-wrapper::before) {
  display: none;
}

.drawer-table-wrap :deep(.el-table th.el-table__cell) {
  color: var(--nk-ink-3);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
}

.source-doc-name {
  color: var(--nk-ink);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: 0;
}

.source-removed-note {
  margin-left: var(--nk-s-2);
  color: var(--nk-ink-3);
  font-size: var(--nk-fs-xs);
}

.drawer-num {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
}

.source-actions {
  display: inline-flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 6px;
}

.source-actions .el-button + .el-button {
  margin-left: 0;
}

/* ── Export & share block (single-layer left-accented flow, no nested box) ── */
.export-panel {
  color: var(--nk-ink);
}

.export-create {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  padding-left: var(--nk-s-4);
  border-left: 3px solid var(--nk-primary);
}

.export-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--nk-s-3);
}

.export-heading-copy {
  display: flex;
  flex-direction: column;
  gap: 4px;
  flex: 1 1 240px;
  min-width: 0;
}

.export-scope {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.55;
}

.export-actions {
  flex: 0 0 auto;
}

.export-actions .el-icon,
.artifact-actions .el-icon {
  margin-right: 6px;
}

.export-readiness {
  display: flex;
  align-items: flex-start;
  gap: var(--nk-s-2);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
  line-height: 1.55;
}

.export-readiness .el-icon {
  flex-shrink: 0;
  margin-top: 3px;
}

.export-readiness.is-ready {
  color: var(--nk-ink);
}

.export-readiness.is-ready .el-icon {
  color: var(--nk-ok);
}

.export-version-hint {
  margin: 0;
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.55;
}

.export-version-hint--standalone {
  margin-bottom: var(--nk-s-2);
}

/* ── Export history hairline rows (PackageArchiveListPanel cadence) ── */
.export-history-block {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  padding-top: var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
}

.export-history-heading {
  display: flex;
  align-items: baseline;
  gap: var(--nk-s-2);
}

.export-history-heading h4 {
  margin: 0;
  color: var(--nk-ink);
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
}

.export-count {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink-3);
}

.export-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--nk-s-2);
  margin: 0;
  padding: var(--nk-s-5) var(--nk-s-3);
  color: var(--nk-ink-3);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.export-history {
  display: flex;
  flex-direction: column;
}

.artifact-row {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  padding: var(--nk-s-3) var(--nk-s-2);
  border-radius: var(--nk-r-row);
  transition: background-color var(--nk-t-fast) var(--nk-ease);
}

.artifact-row + .artifact-row {
  border-top: 1px solid var(--nk-line);
}

.artifact-row:hover {
  background: color-mix(in srgb, var(--nk-primary-soft) 50%, transparent);
}

.artifact-main {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.artifact-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2);
}

.artifact-name,
.publication-pack-name {
  margin: 0;
  font-size: var(--nk-fs-md);
  font-weight: 500;
  line-height: 1.45;
  overflow-wrap: anywhere;
  color: var(--nk-ink);
}

.artifact-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  font-weight: 500;
  flex-shrink: 0;
}

.artifact-status--ok {
  color: var(--nk-ok);
}

.artifact-status--danger {
  color: var(--nk-danger);
}

.artifact-status--muted {
  color: var(--nk-ink-2);
}

.artifact-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}

.artifact-dot--ok {
  background: var(--nk-ok);
}

.artifact-dot--danger {
  background: var(--nk-danger);
}

.artifact-dot--muted {
  background: var(--nk-ink-3);
}

.artifact-meta {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 4px 6px;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
  line-height: 1.4;
}

.artifact-format {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.artifact-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
}

.artifact-actions .el-button + .el-button {
  margin-left: 0;
}

.artifact-actions .el-button.artifact-delete {
  margin-inline-start: auto;
}

/* ── Nested dialogs single-layer form flow ── */
.dialog-flow {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
}

.dialog-form :deep(.el-form-item) {
  margin-bottom: var(--nk-s-4);
}

.dialog-form :deep(.el-form-item:last-of-type) {
  margin-bottom: var(--nk-s-2);
}

.dialog-form :deep(.el-form-item__label) {
  color: var(--nk-ink-2);
  font-weight: 500;
  font-size: var(--nk-fs-sm);
}

.dialog-check {
  height: auto;
  white-space: normal;
  align-items: flex-start;
}

.dialog-auth-note {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

@media (max-width: 600px) {
  :global(.knowledge-pack-drawer .el-drawer__header) {
    padding: var(--nk-s-4);
  }

  :global(.knowledge-pack-drawer .el-drawer__body) {
    padding: var(--nk-s-3) var(--nk-s-4) var(--nk-s-6);
  }

  .export-actions {
    width: 100%;
  }

  .export-actions .el-button {
    width: 100%;
  }

  .artifact-actions .el-button.artifact-delete {
    margin-inline-start: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .artifact-row {
    transition: none;
  }
}
</style>
