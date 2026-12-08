<template>
  <el-drawer :model-value="modelValue" :title="exportsOnly ? t('knowledge.exportHistoryTitle') : pack?.source.name || pack?.pack_id" size="min(760px, 96vw)" @close="emit('update:modelValue', false)">
    <template v-if="pack || exportsOnly">
      <div v-if="pack && !exportsOnly" class="pack-summary">
        <el-tag :type="pack.enabled === false ? 'info' : 'success'">{{ t(pack.enabled === false ? 'knowledge.entryDisabled' : 'knowledge.entryEnabled') }}</el-tag>
        <span>{{ t('knowledge.vectorCounts', { ready: pack.chunks_ready, total: pack.chunks_total }) }}</span>
      </div>
      <template v-if="pack && !exportsOnly && pack.sources_managed === true">
      <h3>{{ t('knowledge.sourceDocuments') }}</h3>
      <input ref="sourceInput" type="file" accept=".txt,.md,.docx,.pdf" hidden @change="selectSource" />
      <el-button v-if="!pack.retained" type="primary" plain @click="chooseSource()">{{ t('knowledge.addSource') }}</el-button>
      <el-table :data="documents" v-loading="loading" :empty-text="t('knowledge.noSources')">
        <el-table-column :label="t('knowledge.sourceName')" min-width="180"><template #default="scope">{{ scope.row.name }} <el-tag v-if="scope.row.removed" type="info" size="small">{{ t('knowledge.removedSource') }}</el-tag></template></el-table-column>
        <el-table-column prop="chars" :label="t('knowledge.sourceChars')" width="100" />
        <el-table-column :label="t('knowledge.sourceVersion')" width="90"><template #default="scope">{{ scope.row.current_version ?? '—' }}</template></el-table-column>
        <el-table-column :label="t('knowledge.actions')" min-width="240">
          <template #default="scope">
            <div class="source-actions">
              <el-button size="small" @click="showVersions(scope.row)">{{ t('knowledge.sourceHistory') }}</el-button>
              <el-button v-if="!pack.retained && !scope.row.removed" size="small" @click="chooseSource(scope.row)">{{ t('knowledge.replaceSource') }}</el-button>
              <el-button v-if="!pack.retained && !scope.row.removed" size="small" type="danger" :disabled="mutating" @click="removeSource(scope.row)">{{ t('knowledge.remove') }}</el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>
      </template>

      <section class="export-panel">
        <div v-if="pack && !exportsOnly" class="export-create">
          <div class="export-heading">
            <span class="export-icon" aria-hidden="true"><el-icon :size="22"><FolderOpened /></el-icon></span>
            <div class="export-heading-copy">
              <h3>{{ t('knowledge.exportTitle') }}</h3>
              <p>{{ t('knowledge.exportScope') }}</p>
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
              <el-icon><CircleCheck v-if="exportReady" /><Clock v-else /></el-icon>
              <span>{{ t(exportReadinessHint) }}</span>
            </div>
            <p class="export-version-hint">{{ t('knowledge.exportAutoVersionHint') }}</p>
          </template>
        </div>
        <p v-if="exportsOnly" class="export-version-hint">{{ t('knowledge.retainedExportsHint') }}</p>
        <div class="export-history-heading">
          <h4>{{ t('knowledge.exportHistoryTitle') }}</h4>
          <span class="export-count">{{ exports.length }}</span>
        </div>
        <div v-if="!exports.length" class="export-empty">
          <el-icon :size="24" aria-hidden="true"><Document /></el-icon>
          <span>{{ t('knowledge.exportEmpty') }}</span>
        </div>
        <div class="export-history">
          <article v-for="job in exports" :key="job.job_id" class="artifact-row">
            <span class="artifact-icon" aria-hidden="true"><el-icon :size="22"><Document /></el-icon></span>
            <div class="artifact-info">
              <!-- Opaque task/release identities remain protocol metadata, never card titles. -->
              <div class="artifact-name">{{ job.result?.name || pack?.source.name || t('knowledge.pack') }}</div>
              <div class="artifact-meta">
                <time :datetime="job.created_at" :title="t('knowledge.exportTime')">{{ formatTime(job.created_at, true) }}</time>
                <span v-if="job.result" :title="t('knowledge.exportSize')">{{ formatSize(job.result.bytes) }}</span>
                <span v-if="job.result" class="artifact-format">ZIP</span>
              </div>
            </div>
            <el-tag class="artifact-status" :type="job.state === 'active' ? 'success' : job.state === 'failed' ? 'danger' : 'info'" effect="light">
              {{ t(job.state === 'active' ? 'knowledge.exportCompleted' : `knowledge.${job.state === 'queued' ? 'jobQueued' : job.state === 'building' ? 'jobBuilding' : job.state === 'failed' ? 'jobFailed' : 'jobCancelled'}`) }}
            </el-tag>
            <div v-if="job.state === 'active' && job.result?.artifact_id" class="artifact-actions">
              <el-button size="small" type="primary" plain :loading="downloading === job.job_id" :disabled="deleting === job.job_id" @click="download(job)">
                <el-icon><Download /></el-icon><span>{{ t('knowledge.downloadExport') }}</span>
              </el-button>
              <el-button size="small" :disabled="deleting === job.job_id" @click="preparePublication(job)">{{ t('knowledge.publishMarket') }}</el-button>
              <el-button class="artifact-delete" size="small" type="danger" :loading="deleting === job.job_id"
                :disabled="downloading === job.job_id || publishing || (publicationOpen && publicationJob?.job_id === job.job_id)"
                @click="deleteExport(job)">{{ t('knowledge.deleteExport') }}</el-button>
            </div>
          </article>
        </div>
      </section>
    </template>
    <KnowledgeSourceImport v-model="sourceDialog" :file="sourceFile" :pack="pack" :doc-id="replacing?.doc_id" @committed="sourceCommitted" />
    <el-dialog v-model="historyOpen" :title="t('knowledge.sourceHistory')" append-to-body width="min(640px, 94vw)">
      <template v-if="requiresAcknowledgment">
        <el-alert :title="t('knowledge.enabledPackDisclosure')" type="warning" :closable="false" show-icon />
        <el-checkbox v-model="acknowledged" data-testid="source-restore-privacy-confirm">{{ t('knowledge.acknowledgeEnabledPack') }}</el-checkbox>
      </template>
      <el-table :data="versions" v-loading="versionsLoading">
        <el-table-column prop="version" :label="t('knowledge.sourceVersion')" width="90" />
        <el-table-column prop="name" :label="t('knowledge.sourceName')" min-width="160" />
        <el-table-column :label="t('knowledge.time')" min-width="170"><template #default="scope">{{ formatTime(scope.row.created_at) }}</template></el-table-column>
        <el-table-column :label="t('knowledge.actions')" min-width="120"><template #default="scope"><el-button size="small" type="primary" plain :disabled="scope.row.current || mutating || (requiresAcknowledgment && !acknowledged)" @click="restore(scope.row)">{{ t('knowledge.restoreSource') }}</el-button></template></el-table-column>
      </el-table>
    </el-dialog>
    <el-dialog v-model="publicationOpen" :title="t('knowledge.publishMarket')" append-to-body width="min(640px, 94vw)" :close-on-click-modal="!publishing" :close-on-press-escape="!publishing" :show-close="!publishing">
      <el-alert type="warning" :closable="false" show-icon :title="t('knowledge.publishDisclosure')" />
      <p class="publication-pack-name">{{ publicationJob?.result?.name || pack?.source.name || t('knowledge.pack') }}</p>
      <el-form label-position="top">
        <el-form-item :label="t('knowledge.publishTitle')"><el-input v-model="publicationTitle" :disabled="publicationStarted" maxlength="120" /></el-form-item>
        <el-form-item :label="t('knowledge.publishDescription')"><el-input v-model="publicationDescription" :disabled="publicationStarted" type="textarea" maxlength="2000" :rows="4" /></el-form-item>
        <el-checkbox v-if="publicationMarketReady" v-model="publicationConfirmed" data-testid="knowledge-publish-confirm">{{ t('knowledge.publishConfirmation') }}</el-checkbox>
      </el-form>
      <p v-if="!publicationMarketReady" role="status">
        {{ t(authCheck === 'loading' ? 'common.loading' : authCheck === 'unpaired' ? 'market.pairRequired' : authCheck === 'failed' ? 'market.loginFailed'
          : marketAuthStateMessageKey || (marketAuthBusy ? 'market.loginStarted' : 'knowledge.reasons.market_auth_required')) }}
      </p>
      <template #footer>
        <el-button text :disabled="publishing" @click="publicationOpen = false">{{ t('common.cancel') }}</el-button>
        <el-button v-if="publicationMarketReady" type="primary" :disabled="!publicationConfirmed || !publicationTitle.trim()" :loading="publishing" @click="publish">{{ t('knowledge.publishMarket') }}</el-button>
        <el-button v-else-if="authCheck === 'ready' && (!marketAuthStateMessageKey || marketAuth.market_state === 'token_rejected')"
          type="primary" :loading="marketAuthBusy" @click="startMarketLogin()">{{ t('knowledge.loginToMarket') }}</el-button>
        <el-button v-else type="primary" :loading="authCheck === 'loading' || marketAuthBusy" @click="checkPublicationAuth">{{ t('common.refresh') }}</el-button>
      </template>
    </el-dialog>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { CircleCheck, Clock, Document, Download, FolderOpened } from '@element-plus/icons-vue'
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
.pack-summary { display: flex; gap: var(--nk-s-3); align-items: center; flex-wrap: wrap; }
.source-actions { display: inline-flex; flex-wrap: wrap; gap: 6px; }
.source-actions .el-button + .el-button { margin-left: 0; }
.export-panel { margin-top: var(--nk-s-6); color: var(--nk-ink); }
.export-create { padding: var(--nk-s-5); border: 1px solid var(--nk-card-edge); border-left: 3px solid var(--nk-primary); border-radius: var(--nk-r-card); background: var(--nk-card); }
.export-heading { display: flex; align-items: flex-start; gap: var(--nk-s-3); }
.export-icon, .artifact-icon { display: inline-flex; align-items: center; justify-content: center; flex: 0 0 auto; width: 44px; height: 44px; border-radius: var(--nk-r-ctl); background: var(--nk-primary-soft); color: var(--nk-primary-ink); }
.export-heading-copy { flex: 1; min-width: 0; }
.export-heading h3 { margin: 0 0 7px; font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); color: var(--nk-ink); }
.export-heading p { margin: 0; color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.65; }
.export-actions { flex: 0 0 auto; padding-top: 2px; }
.export-actions .el-icon, .artifact-actions .el-icon { margin-right: 6px; }
.export-readiness { display: flex; align-items: flex-start; gap: 7px; margin-top: var(--nk-s-4); color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; }
.export-readiness .el-icon { flex-shrink: 0; margin-top: 3px; }
.export-readiness.is-ready { color: var(--nk-ink); }
.export-readiness.is-ready .el-icon { color: var(--nk-ok); }
.export-version-hint { margin: 6px 0 0 21px; color: var(--nk-ink-2); font-size: var(--nk-fs-xs); line-height: 1.6; }
.export-history-heading { display: flex; align-items: center; gap: var(--nk-s-2); margin: var(--nk-s-6) 0 var(--nk-s-3); }
.export-history-heading h4 { margin: 0; font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); color: var(--nk-ink); }
.export-count { display: inline-flex; align-items: center; justify-content: center; min-width: 22px; height: 22px; padding: 0 6px; border-radius: var(--nk-r-pill); background: var(--nk-surface-sunken); color: var(--nk-ink-2); font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; font-size: var(--nk-fs-xs); }
.export-history { display: grid; gap: var(--nk-s-3); }
.artifact-row { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: var(--nk-s-3); align-items: start; padding: var(--nk-s-4); border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-ctl); background: var(--nk-card); }
.artifact-icon { width: 40px; height: 44px; border-radius: var(--nk-r-ctl); background: var(--nk-surface-sunken); }
.artifact-info { min-width: 0; }
.artifact-name, .publication-pack-name { font-size: var(--nk-fs-md); font-weight: 500; line-height: 1.55; overflow-wrap: anywhere; color: var(--nk-ink); }
.artifact-meta { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-2) var(--nk-s-3); margin-top: 7px; color: var(--nk-ink-2); font-size: var(--nk-fs-xs); line-height: 1.5; }
.artifact-format { padding: 0 6px; border: 1px solid var(--nk-line); border-radius: var(--nk-r-pill); font-family: var(--nk-font-mono); font-size: var(--nk-fs-xs); letter-spacing: 0; }
.artifact-status { margin-top: 1px; }
.artifact-status.el-tag--success { color: var(--nk-ok); }
.artifact-actions { grid-column: 2 / -1; display: flex; flex-wrap: wrap; justify-content: flex-end; gap: var(--nk-s-2); padding-top: 2px; }
.artifact-actions .el-button + .el-button { margin-left: 0; }
.export-empty { display: flex; align-items: center; justify-content: center; gap: var(--nk-s-3); padding: var(--nk-s-6) var(--nk-s-4); border: 1px dashed var(--nk-line); border-radius: var(--nk-r-ctl); color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; }
@media (max-width: 600px) {
  .export-create { padding: var(--nk-s-4); }
  .export-heading { flex-wrap: wrap; gap: var(--nk-s-3); }
  .export-icon { width: 38px; height: 38px; }
  .export-heading-copy { flex-basis: calc(100% - 50px); }
  .export-actions { width: 100%; padding-top: 4px; }
  .export-actions .el-button { width: 100%; }
  .artifact-row { grid-template-columns: minmax(0, 1fr) auto; gap: 10px; padding: var(--nk-s-3); }
  .artifact-icon { display: none; }
  .artifact-actions { grid-column: 1 / -1; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .artifact-actions .el-button { flex: 1; min-width: 0; height: auto; white-space: normal; }
  .artifact-actions .artifact-delete { grid-column: 1 / -1; justify-self: end; }
}
</style>
