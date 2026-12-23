<template>
  <!-- The knowledge base: three tabs of its entry (the head and the row of tabs are the console's,
       KnowledgeHeadActions the head's buttons), and what opens over them. -->
  <div class="knowledge-manager">
    <div v-if="updates.available.length || updates.incomplete || Object.keys(updates.running).length" class="knowledge-update-actions">
      <span v-if="Object.keys(updates.running).length" role="status">
        {{ t('knowledge.updatingPack') }} ({{ Object.keys(updates.running).length }})
      </span>
      <el-button v-if="updates.available.length" text type="primary" @click="updates.manual()">
        {{ t('knowledge.availableUpdates') }} ({{ updates.available.length }})
      </el-button>
      <el-button v-if="updates.incomplete" text @click="updates.check()">{{ t('knowledge.checkIncomplete') }} · {{ t('common.retry') }}</el-button>
    </div>
    <MotionTransition preset="page" :side="side" @before-leave="rememberFrame" @leave="backToTopKeepingFrame">
      <div :key="activeTab" class="knowledge-tab" :data-tab-panel="activeTab">
        <KnowledgeOverview
          v-if="activeTab === 'overview'"
          :status="status" :packs="packs" :loading="loading" :packs-loaded="packsLoaded" :saving-enabled="savingEnabled" :pending-packs="pendingPacks"
          @enabled="setGlobalEnabled" @pack-enabled="setPackEnabled" @open-pack="openPack" @retry="refreshAll"
        />
        <KnowledgeEntries
          v-else-if="activeTab === 'entries'"
          v-model:query="query" v-model:pack-filter="packFilter"
          :packs="packs" :entries="entries" :entries-loading="entriesLoading" :offset="offset"
          :total-entries="totalEntries" :has-more="hasMore" :narrowed="Boolean(query.trim() || packFilter)" :not-ready="notReady"
          @search="loadEntries(true)" @previous="previousPage" @next="nextPage"
          @open-entry="openEntry"
        />
        <KnowledgePacks
          v-else
          :packs="packs" :packs-loaded="packsLoaded" :packs-loading="packsLoading" :not-ready="notReady" :jobs="packJobs" :retried-jobs="retriedJobs"
          :pending-jobs="pendingJobs" :pending-packs="pendingPacks"
          @cancel-job="cancelJob" @retry-job="retryJob" @discard-job="discardJob"
          @enabled="setPackEnabled" @open-pack="openPack" @retry="refreshAll"
        />
      </div>
    </MotionTransition>

    <KnowledgeEntryDrawer
      v-model="drawerOpen" :selected-entry="selectedEntry"
      :pending="Boolean(selectedEntry && pendingEntries.has(knowledgeEntryKey(selectedEntry)))" @toggle="toggleEntry"
    />
    <KnowledgePackDrawer
      v-model="packDrawerOpen" :pack="selectedPack" :jobs="packJobs" :busy="pendingPacks.has(selectedPackId)"
      @updated="sourceCommitted" @enabled="setPackEnabled" @material-type="setPackMaterialType" @index-policy="setPackIndexPolicy"
      @auto-context="setPackAuto" @remove-pack="removePack"
    />
    <KnowledgePublishDialog />
    <KnowledgeUpdateDialog />
    <KnowledgeSourceImport v-model="sourceDialogOpen" :file="sourceFile" :packs="packs" @committed="sourceCommitted" />
  </div>
</template>

<script setup lang="ts">
/**
 * Knowledge page coordinator: one overview epoch, admission snapshot and poll
 * lifecycle across tabs. Children render those shared snapshots and emit intent;
 * they never start parallel polling or resolve consent against copied pack rows.
 */
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { KNOWLEDGE_TABS, useConsoleHead, useConsolePlace } from '@/components/layout/consoleNav'
import { backToTopKeepingFrame, rememberFrame } from '@/components/layout/tabScroll'
import MotionTransition from '@/motion/MotionTransition.vue'
import {
  createMarketPairing,
  isKnownKnowledgeReason,
  KnowledgeApiError,
  knowledgeApi,
  knowledgeFailureReason,
  knowledgeMarketUrl,
  type KnowledgeImportResponse,
  type KnowledgePack,
  type KnowledgePackJob,
  type KnowledgeStatus,
} from '@/api/knowledge'
import { createLatestRequestGate } from '@/utils/latestRequest'
import { createOverviewRequestGate, type OverviewRequestTicket } from '@/utils/overviewRequestGate'
import {
  finishedJobTransitions,
  jobStateSnapshot,
  knowledgeEntryKey,
  nextKnowledgePollDelay,
} from '@/utils/knowledgeDisplay'
import { prepareExternalWindow } from '@/utils/openExternal'
import { getMarketUrl } from '@/api/market'
import KnowledgePackDrawer from '@/components/knowledge/KnowledgePackDrawer.vue'
import KnowledgeSourceImport from '@/components/knowledge/KnowledgeSourceImport.vue'
import KnowledgeEntryDrawer from '@/components/knowledge/KnowledgeEntryDrawer.vue'
import KnowledgeUpdateDialog from '@/components/knowledge/KnowledgeUpdateDialog.vue'
import { provideKnowledgeUpdates } from '@/composables/useKnowledgeUpdates'
import KnowledgePublishDialog from '@/components/knowledge/KnowledgePublishDialog.vue'
import KnowledgePacks from '@/components/knowledge/KnowledgePacks.vue'
import KnowledgeEntries from '@/components/knowledge/KnowledgeEntries.vue'
import KnowledgeOverview from '@/components/knowledge/KnowledgeOverview.vue'
import { claimKnowledgeHead, knowledgeView } from '@/components/knowledge/knowledgeView'
import { useKnowledgeWords } from '@/components/knowledge/words'
import { useKnowledgeCatalog } from '@/composables/useKnowledgeCatalog'
import { provideKnowledgeExports } from '@/composables/useKnowledgeExports'

// Load failures caused by the service not being ready are already explained
// by the status card; do not stack a toast on top of it.
const QUIET_LOAD_REASONS = new Set(['knowledge_starting', 'knowledge_unavailable'])

const { t } = useI18n()
const { w } = useKnowledgeWords()

// The head's tabs choose what is shown (`?tab=`). Once the head moved on to another entry this page
// is on its way out: it keeps the tab it had.
const place = useConsolePlace()
const TAB_IDS: readonly string[] = KNOWLEDGE_TABS.map(({ id }) => id)
const activeTab = ref<string>(TAB_IDS[0]!)
/** Which side the next tab's page comes in from. */
const side = ref(0)
watch(() => place?.value.tab, (tab) => {
  if (!tab || !TAB_IDS.includes(tab)) return
  side.value = Math.sign(TAB_IDS.indexOf(tab) - TAB_IDS.indexOf(activeTab.value))
  activeTab.value = tab
}, { immediate: true, flush: 'sync' })

const loading = ref(false)
const status = ref<KnowledgeStatus | null>(null)
const savingEnabled = ref(false)

// The catalog owns its two request gates; this page retains cross-tab refresh.
const {
  query, packFilter, entries, entriesLoading, offset, hasMore, totalEntries,
  pendingEntries, drawerOpen, selectedEntry,
  loadEntries, previousPage, nextPage, openEntry, toggleEntry, dispose: disposeCatalog,
} = useKnowledgeCatalog({
  reportLoadFailure,
  reportError: (error) => ElMessage.error(errorMessage(error)),
  refreshAfterMutation,
})

const packs = ref<KnowledgePack[]>([])
const packsLoading = ref(false)
/** The packs were read at least once: an empty list means there are none. */
const packsLoaded = ref(false)
const pendingPacks = reactive(new Set<string>())
const packJobs = ref<KnowledgePackJob[]>([])
const pendingJobs = reactive(new Set<string>())
// A successful handoff consumes this row locally; a stale poll cannot reoffer it.
const retriedJobs = reactive(new Set<string>())
// Keep newly admitted jobs visible until polling acknowledges their IDs.
// A snapshot captured before admission must not hide the only cancellable row.
const unconfirmedJobs = new Map<string, KnowledgePackJob>()
const importing = ref(false)
const marketOpening = ref(false)
const sourceFile = ref<File | null>(null)
const sourceDialogOpen = ref(false)
const packDrawerOpen = ref(false)
const selectedPackId = ref('')
const selectedPack = computed(() => packs.value.find(row => row.pack_id === selectedPackId.value) ?? null)

// One instance of the exported files and their publication, for the packs tab and a pack's drawer.
const exports = provideKnowledgeExports({
  jobs: () => packJobs.value,
  packName: (packId) => packs.value.find(row => row.pack_id === packId)?.source?.name,
  updated: () => { if (!disposed) refreshAfterMutation() },
})

const updates = provideKnowledgeUpdates(() => packs.value,
  () => drawerOpen.value || sourceDialogOpen.value || packDrawerOpen.value || importing.value || exports.publicationOpen
    || pendingPacks.size > 0 || pendingJobs.size > 0 || Boolean(exports.deleting),
  activated => {
    refreshAfterMutation()
    // A fast update can finish before the jobs list ever observes it in progress.
    if (activated && activeTab.value === 'entries') void loadEntries()
  })
watch(packsLoaded, loaded => { if (loaded) void updates.check() }, { once: true })

const overviewGate = createOverviewRequestGate()
const jobsGate = createLatestRequestGate()

let lastJobStates = new Map<string, string>()
let pollTimer: number | null = null
let pollTimerDelay = 0
let pollInFlight = false
let disposed = false

// ── derived state ────────────────────────────────────────────────────

/** How many entries she can look up now, said in the head; nothing while that is not known. */
const statusLine = computed(() => {
  if (status.value?.state !== 'ready' || status.value.enabled !== true || !packsLoaded.value || !packs.value.length) return ''
  const count = packs.value.reduce((sum, row) => sum + (row.enabled === false ? 0 : Math.max(0, (row.entries ?? 0) - (row.disabled_entries ?? 0))), 0)
  return w('status', { count }, count)
})

/** Why there is nothing to list yet: the knowledge base is still starting, or could not. */
const notReady = computed(() => {
  if (status.value?.state === 'starting') return t('knowledge.startingHint')
  return status.value?.state === 'unavailable' ? t('knowledge.unavailableHint') : ''
})

const hasBackgroundProgress = computed(() => {
  const current = status.value
  if (!current) return false
  if (current.state === 'starting') return true
  if (current.state !== 'ready') return false
  if (current.embedding?.state === 'loading') return true
  return packs.value.some((pack) => pack.vector_state === 'building')
})

// ── labels ───────────────────────────────────────────────────────────

function reasonMessage(reason: unknown): string {
  const key = isKnownKnowledgeReason(reason) ? reason : 'operation_failed'
  return t(`knowledge.reasons.${key}`)
}

function errorMessage(error: unknown): string {
  return reasonMessage(knowledgeFailureReason(error))
}

function isCancelled(error: unknown): boolean {
  return error === 'cancel' || error === 'close'
}

// ── loading ──────────────────────────────────────────────────────────

function isCurrent(resource: 'status' | 'packs', ticket: OverviewRequestTicket): boolean {
  return !disposed && overviewGate.isCurrent(resource, ticket)
}

function reportLoadFailure(error: unknown) {
  const reason = knowledgeFailureReason(error)
  if (QUIET_LOAD_REASONS.has(reason)) return
  ElMessage.error(`${t('knowledge.loadFailed')}: ${reasonMessage(reason)}`)
}

async function loadStatus(options: { silent?: boolean } = {}) {
  const ticket = overviewGate.begin('status')
  if (!ticket || disposed) return
  if (!options.silent) loading.value = true
  try {
    const response = await knowledgeApi.status()
    if (!isCurrent('status', ticket)) return
    const becameReady = status.value?.state !== 'ready' && response.status?.state === 'ready'
    status.value = response.status ?? null
    // The packs request sent alongside this one may have been refused while
    // the service was still starting; fetch them again now that it is ready.
    if (becameReady) void loadPacks({ silent: true })
  } catch (error) {
    if (isCurrent('status', ticket) && !options.silent) reportLoadFailure(error)
  } finally {
    if (isCurrent('status', ticket)) loading.value = false
  }
}

async function loadPacks(options: { silent?: boolean } = {}) {
  const ticket = overviewGate.begin('packs')
  if (!ticket || disposed) return
  if (!options.silent) packsLoading.value = true
  try {
    const response = await knowledgeApi.packs()
    if (!isCurrent('packs', ticket)) return
    packs.value = response.packs ?? []
    packsLoaded.value = true
    // Its pack gone (removed here, or in another window): nothing left to show. Not while the list
    // could not be read, where it comes back.
    if (!selectedPack.value) packDrawerOpen.value = false
  } catch (error) {
    if (!isCurrent('packs', ticket)) return
    if (QUIET_LOAD_REASONS.has(knowledgeFailureReason(error))) packs.value = []
    if (!options.silent) reportLoadFailure(error)
  } finally {
    if (isCurrent('packs', ticket)) packsLoading.value = false
  }
}

function applyJobs(jobs: KnowledgePackJob[]) {
  for (const job of jobs) unconfirmedJobs.delete(job.job_id)
  jobs = [...unconfirmedJobs.values(), ...jobs]
  const transitions = finishedJobTransitions(lastJobStates, jobs)
  for (const { job, outcome } of transitions) {
    // The update dialog reports the installed digest, independently of staging.
    if (job.is_update) continue
    const name = job.pack_id || job.job_id
    if (outcome === 'active') {
      ElMessage.success(t(job.kind === 'pack_export' ? 'knowledge.exportReady' : 'knowledge.importDone', { name }))
    } else if (outcome === 'failed') {
      ElMessage.error(t(job.kind === 'pack_export' ? 'knowledge.exportFailed' : 'knowledge.importFailed', { name, reason: reasonMessage(job.reason) }))
    } else {
      ElMessage.info(t(job.kind === 'pack_export' ? 'knowledge.exportCancelled' : 'knowledge.importCancelled', { name }))
    }
  }
  lastJobStates = jobStateSnapshot(jobs)
  packJobs.value = jobs
  // Status and packs were fetched in parallel with these jobs and may predate
  // the finish; once no job is running nothing else would reload them.
  if (transitions.length) {
    void Promise.allSettled([loadStatus({ silent: true }), loadPacks({ silent: true })])
    // A finished import changes the catalog too; the open page would
    // otherwise keep showing the rows from before it.
    if (activeTab.value === 'entries' && transitions.some(({ outcome }) => outcome === 'active')) {
      void loadEntries()
    }
  }
}

async function loadJobs(options: { silent?: boolean } = {}) {
  const requestId = jobsGate.begin()
  try {
    const response = await knowledgeApi.packJobs()
    if (disposed || !jobsGate.isLatest(requestId)) return
    applyJobs(response.jobs ?? [])
  } catch (error) {
    if (!disposed && jobsGate.isLatest(requestId) && !options.silent) reportLoadFailure(error)
  }
}

async function refreshOverview(options: { silent?: boolean } = {}) {
  await Promise.allSettled([loadStatus(options), loadPacks(options), loadJobs(options)])
}

async function refreshAll() {
  await refreshOverview()
  void updates.check()
  if (activeTab.value === 'entries') await loadEntries()
}

/** After a successful write: drop in-flight reads that predate it, then reload quietly. */
function refreshAfterMutation() {
  overviewGate.invalidate()
  loading.value = false
  packsLoading.value = false
  void refreshOverview({ silent: true })
}

function registerImportJob(response: KnowledgeImportResponse, kind: KnowledgePackJob['kind']) {
  const jobId = response.job_id
  if (disposed || response.unchanged || !jobId || packJobs.value.some(job => job.job_id === jobId)) return
  // Observe the admitted state before reading the overview. Otherwise its
  // first terminal snapshot cannot trigger the normal completion reload.
  const admitted: KnowledgePackJob = {
    job_id: jobId, pack_id: response.pack_id, kind, state: response.state, reason: response.reason ?? '',
    entries_total: Number(response.entries_total) || 0, chunks_total: Number(response.chunks_total) || 0,
    created_at: '', updated_at: '',
  }
  lastJobStates.set(jobId, admitted.state)
  // Keep the admitted result until the server lists its ID, even if it has
  // already failed. Its real terminal state never creates synthetic busy work.
  unconfirmedJobs.set(jobId, admitted)
  packJobs.value = [admitted, ...packJobs.value]
}

function sourceCommitted(response?: KnowledgeImportResponse) {
  if (disposed) return
  if (response) registerImportJob(response, 'import_commit')
  refreshAfterMutation()
  // A source change can finish inside the request (e.g. removing the last
  // source) and be admitted as `active`; no later job transition would then
  // reload a catalog the user opened meanwhile. loadEntries() supersedes any
  // catalog read that predates the change.
  if (response?.state === 'active' && !response.unchanged && activeTab.value === 'entries') void loadEntries()
}

// ── polling ──────────────────────────────────────────────────────────

function clearPollTimer() {
  if (pollTimer !== null) window.clearTimeout(pollTimer)
  pollTimer = null
  pollTimerDelay = 0
}

function schedulePoll() {
  if (disposed || pollInFlight) return
  const delay = nextKnowledgePollDelay({
    jobs: packJobs.value,
    backgroundProgress: hasBackgroundProgress.value,
    showsVectorProgress: activeTab.value === 'overview' || activeTab.value === 'packs',
    serviceStarting: status.value?.state === 'starting',
  })
  if (delay === null) {
    clearPollTimer()
    return
  }
  if (pollTimer !== null && pollTimerDelay <= delay) return
  clearPollTimer()
  pollTimerDelay = delay
  pollTimer = window.setTimeout(runPoll, delay)
}

async function runPoll() {
  pollTimer = null
  pollTimerDelay = 0
  if (disposed) return
  pollInFlight = true
  try {
    await refreshOverview({ silent: true })
  } finally {
    pollInFlight = false
  }
  schedulePoll()
}

// ── writes ───────────────────────────────────────────────────────────

async function setGlobalEnabled(enabled: boolean) {
  if (!status.value || savingEnabled.value) return
  savingEnabled.value = true
  try {
    const response = await knowledgeApi.setEnabled(enabled)
    if (disposed) return
    if (status.value) status.value = { ...status.value, enabled: response.enabled ?? enabled }
    ElMessage.success(enabled ? t('knowledge.enabledSaved') : t('knowledge.disabledSaved'))
    refreshAfterMutation()
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    savingEnabled.value = false
  }
}

async function openKnowledgeMarket() {
  // Before any await: a browser only allows a popup inside the click itself.
  const target = prepareExternalWindow()
  if (target.blocked) {
    // No window to show the Market in: do not issue a pairing code for nothing.
    ElMessage.error(t('knowledge.marketPopupBlocked'))
    return
  }
  marketOpening.value = true
  try {
    const base = await getMarketUrl()
    if (!base) {
      target.cancel()
      ElMessage.error(t('knowledge.marketUnavailable'))
      return
    }
    target.open(knowledgeMarketUrl(base, await createMarketPairing()))
  } catch {
    target.cancel()
    ElMessage.error(t('knowledge.marketPairFailed'))
  } finally {
    marketOpening.value = false
  }
}

async function importSelectedPack(file: File) {
  if (importing.value) return
  // JSON and ZIP already describe a pack. Documents require an explicit local
  // preview and retrieval/privacy choice before they join the shared index.
  if (!/\.(json|zip)$/i.test(file.name)) {
    sourceFile.value = file
    sourceDialogOpen.value = true
    return
  }
  importing.value = true
  try {
    const response = await knowledgeApi.importPack(file)
    if (disposed) return
    if (response.unchanged) {
      ElMessage.info(t('knowledge.importUnchanged', { name: response.pack_id }))
    } else {
      ElMessage.success(t('knowledge.importQueued', { name: response.pack_id }))
      registerImportJob(response, 'pack_import')
    }
    refreshAfterMutation()
  } catch (error) {
    ElMessage.error(t('knowledge.importRejected', { reason: errorMessage(error) }))
  } finally {
    importing.value = false
  }
}

async function cancelJob(job: KnowledgePackJob) {
  if (pendingJobs.has(job.job_id)) return
  const name = job.pack_id || job.job_id
  const exporting = job.kind === 'pack_export'
  pendingJobs.add(job.job_id)
  try {
    await ElMessageBox.confirm(
      exporting ? w('packs.cancelExportConfirm', { name }) : t('knowledge.cancelJobConfirm', { name }),
      t('common.warning'),
      { type: 'warning', confirmButtonText: exporting ? w('packs.cancelExport') : t('knowledge.cancelJob'), cancelButtonText: t('common.cancel') },
    )
  } catch {
    pendingJobs.delete(job.job_id)
    return
  }
  try {
    await knowledgeApi.cancelPackJob({ job_id: job.job_id })
    refreshAfterMutation()
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    pendingJobs.delete(job.job_id)
  }
}

async function discardJob(job: KnowledgePackJob) {
  if (pendingJobs.has(job.job_id) || retriedJobs.has(job.job_id)) return
  pendingJobs.add(job.job_id)
  try {
    await knowledgeApi.discardPackJob({ job_id: job.job_id })
    jobsGate.invalidate()
    // A discarded job must not be merged back from its unconfirmed local row.
    unconfirmedJobs.delete(job.job_id)
    packJobs.value = packJobs.value.filter((item) => item.job_id !== job.job_id)
    lastJobStates.delete(job.job_id)
  } catch (error) {
    ElMessage.error(errorMessage(error))
    // A refused discard can mean the original export was recovered.
    if (job.kind === 'pack_export') void loadJobs({ silent: true })
  } finally {
    pendingJobs.delete(job.job_id)
  }
}

async function retryJob(job: KnowledgePackJob) {
  if (job.is_update) {
    await updates.retry(job.pack_id)
    return
  }
  if (pendingJobs.has(job.job_id) || retriedJobs.has(job.job_id) || !['failed', 'cancelled'].includes(job.state)) return
  pendingJobs.add(job.job_id)
  try {
    // Only terminal tasks reach this action; busy work stays in its original queue.
    const response = await knowledgeApi.retryPackJob({ job_id: job.job_id })
    const retryId = response.job_id
    // Only a replacement task supersedes this row.
    if (retryId && retryId !== job.job_id) retriedJobs.add(job.job_id)
    else if (response.unchanged) ElMessage.info(t('knowledge.importUnchanged', { name: response.pack_id || job.pack_id }))
    jobsGate.invalidate()
    const index = retryId ? packJobs.value.findIndex(item => item.job_id === retryId) : -1
    // Show the retry response while the list refresh is pending or unavailable.
    if (retryId && (index === -1 || retryId === job.job_id)) {
      const retry = { ...job, ...response, job_id: retryId, reason: response.reason ?? '' }
      unconfirmedJobs.set(retry.job_id, retry)
      lastJobStates.set(retry.job_id, retry.state)
      packJobs.value = index === -1
        ? [retry, ...packJobs.value]
        : packJobs.value.map((item, position) => position === index ? retry : item)
    }
    refreshAfterMutation()
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    pendingJobs.delete(job.job_id)
  }
}

async function mutatePack(row: KnowledgePack, mutation: () => Promise<void>) {
  if (pendingPacks.has(row.pack_id)) return
  pendingPacks.add(row.pack_id)
  try {
    await mutation()
    refreshAfterMutation()
  } catch (error) {
    if (!isCancelled(error)) ElMessage.error(errorMessage(error))
  } finally {
    pendingPacks.delete(row.pack_id)
  }
}

function openPack(row: KnowledgePack) {
  selectedPackId.value = row.pack_id
  packDrawerOpen.value = true
}

function setPackEnabled(row: KnowledgePack, enabled: boolean) {
  // Consent belongs to the body shown when the user opens the confirmation,
  // not a newer row installed by polling while that confirmation is pending.
  const packId = row.pack_id
  const confirmedDigest = row.pack_sha256
  return mutatePack(row, async () => {
    try {
      if (enabled) {
        if (!confirmedDigest) throw new KnowledgeApiError('pack_content_changed')
        await ElMessageBox.confirm(t('knowledge.cloudDisclosure'), t('common.warning'), { type: 'warning' })
      }
      const response = await knowledgeApi.setPackEnabled({
        pack_id: packId, enabled, ...(enabled ? { expected_pack_sha256: confirmedDigest } : {}),
      })
      // A newer observed policy wins even for the same body. Counters from
      // different service lifetimes cannot be ordered; keep that refreshed row.
      const current = packs.value.find(pack => pack.pack_id === packId)
      const saved = response.policy_revision
      const observed = current?.policy_revision
      if (current && current.pack_sha256 === confirmedDigest && saved && observed
          && saved.epoch === observed.epoch && observed.counter <= saved.counter) {
        current.enabled = response.pack_enabled ?? enabled
        current.policy_revision = saved
      }
    } catch (error) {
      if (knowledgeFailureReason(error) === 'pack_content_changed') await loadPacks({ silent: true })
      throw error
    }
  })
}

function setPackMaterialType(row: KnowledgePack, value: string) {
  const materialType = value === 'knowledge' || value === 'corpus' ? value : null
  return mutatePack(row, async () => {
    const response = await knowledgeApi.setPackMaterialType({ pack_id: row.pack_id, material_type: materialType })
    row.material_type_override = response.material_type_override ?? null
    if (response.effective_material_type) row.effective_material_type = response.effective_material_type
  })
}

function setPackIndexPolicy(row: KnowledgePack, enabled: boolean) {
  return mutatePack(row, async () => {
    const response = await knowledgeApi.setPackIndexPolicy({ pack_id: row.pack_id, local_embedding_enabled: enabled })
    row.local_embedding = response.local_embedding ?? enabled
  })
}

function setPackAuto(row: KnowledgePack, enabled: boolean) {
  return mutatePack(row, async () => {
    const response = await knowledgeApi.setPackAutoContext({ pack_id: row.pack_id, enabled })
    row.auto_context = response.auto_context ?? enabled
  })
}

function removePack(row: KnowledgePack) {
  return mutatePack(row, async () => {
    // Broken rows report usable entries as zero, not their retained contents.
    // Warn about removing that content without claiming the pack is empty.
    await ElMessageBox.confirm(
      t(row.broken ? 'knowledge.removeBrokenConfirm' : 'knowledge.removeConfirm', {
        name: row.source?.name || row.pack_id, count: row.entries ?? 0,
      }),
      t('common.warning'),
      { type: 'warning', confirmButtonText: t('knowledge.remove'), cancelButtonText: t('common.cancel') },
    )
    await knowledgeApi.removePack({ pack_id: row.pack_id })
    packs.value = packs.value.filter((pack) => pack.pack_id !== row.pack_id)
    if (selectedPackId.value === row.pack_id) packDrawerOpen.value = false
    if (packFilter.value === row.pack_id) packFilter.value = ''
    if (!disposed && activeTab.value === 'entries') void loadEntries(true)
    ElMessage.success(t('knowledge.removed', { name: row.source?.name || row.pack_id }))
  })
}

// ── lifecycle ────────────────────────────────────────────────────────

watch(activeTab, (tab) => {
  if (tab === 'entries') void loadEntries(true)
  if (tab === 'packs') {
    void loadPacks({ silent: packs.value.length > 0 })
    void loadJobs({ silent: true })
  }
})

// The head: its buttons act through this page, its line says what this page knows.
let releaseHead = () => {}
watch([importing, marketOpening, () => loading.value || packsLoading.value, () => packDrawerOpen.value || drawerOpen.value], ([busy, opening, refreshing, open]) => {
  if (!disposed) Object.assign(knowledgeView, { importing: busy, marketOpening: opening, refreshing, drawerOpen: open })
})
const consoleHead = useConsoleHead()
watch(statusLine, (line) => { if (consoleHead && !disposed) consoleHead.status.value = line || null })

watch([packJobs, hasBackgroundProgress, activeTab], schedulePoll)

// A tab opened while the service was starting got its first request refused;
// load it again once the service is ready.
watch(
  () => status.value?.state,
  (state, previous) => {
    if (state !== 'ready' || previous === 'ready' || previous === undefined) return
    if (activeTab.value === 'entries') void loadEntries()
  },
)

onMounted(() => {
  releaseHead = claimKnowledgeHead({
    importFile: (file) => void importSelectedPack(file),
    openMarket: () => void openKnowledgeMarket(),
    refresh: () => void refreshAll(),
  })
  void refreshOverview()
  // Opened straight on the entries (a link): the watch above only sees the head move on.
  if (activeTab.value === 'entries') void loadEntries(true)
})

onUnmounted(() => {
  disposed = true
  clearPollTimer()
  overviewGate.invalidate()
  jobsGate.invalidate()
  disposeCatalog()
  releaseHead()
})
</script>

<style scoped>
/* The stage sets the width and the margins; one tab's page fades out over the next one's here. */
.knowledge-manager { position: relative; width: 100%; min-width: 0; box-sizing: border-box; padding-bottom: 72px; }
.knowledge-update-actions { display: flex; flex-wrap: wrap; align-items: center; gap: var(--nk-s-2); margin-bottom: var(--nk-s-3); }
.knowledge-tab { min-width: 0; }
</style>
