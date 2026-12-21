<template>
  <!-- One pack, opened from its row: how she uses it, the documents it was made of, and exporting it.
       One section at a time under a row of section tabs. -->
  <ConsoleDrawer
    ref="drawer"
    :model-value="modelValue"
    :title="title"
    :close-label="t('common.close')"
    size="min(640px, calc(100vw - 48px))"
    drawer-class="knowledge-pack-drawer"
    testid="knowledge-pack-drawer"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <template #sub>
      <span v-if="pack" class="pack-summary">
        <StateDot v-if="pack.broken" kind="error" :text="t('knowledge.brokenTag')" />
        <StateDot v-else-if="!pack.retained" :kind="pack.enabled === false ? 'off' : 'on'" :text="pack.enabled === false ? w('pack.notUsed') : t('knowledge.packEnabled')" data-testid="pack-summary-state" />
        <span v-if="pack.broken || pack.retained">{{ t(pack.broken ? 'knowledge.brokenHint' : 'knowledge.retainedPack') }}</span>
        <span v-else class="pack-summary__count">{{ w('packs.rowCount', { count: pack.entries ?? 0 }, pack.entries ?? 0) }}<template v-if="pack.disabled_entries > 0"> · {{ w('overview.entriesOff', { count: pack.disabled_entries }) }}</template></span>
      </span>
    </template>

    <template #tabs>
      <SectionTabs v-if="tabs.length > 1" v-model="section" :items="tabs" :label="title" id-prefix="knowledge-pack" />
    </template>

    <div v-if="pack" id="knowledge-pack-panel" class="pack-drawer" role="tabpanel" :aria-labelledby="tabs.length > 1 ? `knowledge-pack-tab-${section}` : undefined">
      <MotionTransition preset="page" :side="side" @before-leave="rememberScroll" @leave="keepFrame">
        <div :key="section" class="pack-drawer__section" :data-section="section">
          <template v-if="section === 'settings'">
            <KnowledgeRow :name="t('knowledge.packEnabled')" :hint="w('pack.useHint')">
              <el-switch
                :model-value="pack.enabled !== false" :disabled="locked" :aria-label="t('knowledge.packEnabled')"
                data-testid="pack-drawer-enabled" @change="emit('enabled', pack, Boolean($event))"
              />
            </KnowledgeRow>
            <KnowledgeRow :name="t('knowledge.localVectors')">
              <template #hint>
                {{ t(modelIssue?.hint ?? 'knowledge.localVectorsHint') }}
                <span class="pack-drawer__index" data-testid="pack-drawer-index">
                  <StateDot :kind="indexKind" :text="vectorStateLabel(pack.vector_state)" />
                  <span v-if="pack.chunks_total > 0" :title="t('knowledge.vectorCounts', { ready: pack.chunks_ready, total: pack.chunks_total })">{{ pack.chunks_ready }} / {{ pack.chunks_total }}</span>
                  <span v-if="pack.chunks_failed > 0" class="pack-drawer__warn">{{ t('knowledge.chunksFailed', { count: pack.chunks_failed }) }}</span>
                </span>
              </template>
              <el-switch
                :model-value="pack.local_embedding === true" :disabled="locked" :aria-label="t('knowledge.localVectors')"
                data-testid="pack-drawer-vectors" @change="emit('index-policy', pack, Boolean($event))"
              />
            </KnowledgeRow>
            <KnowledgeRow :name="t('knowledge.autoContext')" :hint="t('knowledge.autoContextHint')">
              <el-switch
                :model-value="pack.auto_context === true" :disabled="locked" :aria-label="t('knowledge.autoContext')"
                data-testid="pack-drawer-auto" @change="emit('auto-context', pack, Boolean($event))"
              />
            </KnowledgeRow>
            <KnowledgeRow :name="t('knowledge.materialType')" :hint="w('pack.materialHint')">
              <el-select
                class="pack-drawer__material" :model-value="pack.material_type_override ?? MATERIAL_FOLLOW" :disabled="locked"
                :aria-label="t('knowledge.materialType')" data-testid="pack-drawer-material" @change="emit('material-type', pack, String($event))"
              >
                <el-option :value="MATERIAL_FOLLOW" :label="t('knowledge.materialFollow', { type: t(pack.declared_material_type === 'corpus' ? 'knowledge.typeCorpus' : 'knowledge.typeKnowledge') })" />
                <el-option value="knowledge" :label="t('knowledge.typeKnowledge')" />
                <el-option value="corpus" :label="t('knowledge.typeCorpus')" />
              </el-select>
            </KnowledgeRow>
            <dl class="pack-facts">
              <template v-for="fact in facts" :key="fact.id">
                <dt>{{ fact.label }}</dt>
                <dd :class="{ 'pack-facts__mono': fact.mono }">
                  <a v-if="fact.href" href="#" class="pack-facts__link" @click.prevent="openExternalUrl(fact.href)">{{ fact.value }}</a>
                  <template v-else>{{ fact.value }}</template>
                </dd>
              </template>
            </dl>
            <p v-if="pack.subscription" class="pack-drawer__subscribed">{{ t('knowledge.subscribedHint') }}</p>
            <KnowledgeRow v-if="packUpdate" class="pack-drawer__action" :name="t('knowledge.availableUpdates')">
              <template #hint>
                {{ t('knowledge.edition', { n: packUpdate.installed_number }) }} → {{ t('knowledge.edition', { n: packUpdate.release_number }) }}
              </template>
              <el-button type="primary" plain @click="updates?.manual(pack.pack_id)">
                {{ t('pluginUpdates.update') }}
              </el-button>
            </KnowledgeRow>
            <KnowledgeRow class="pack-drawer__action" :name="w('pack.removePack')" :hint="w('pack.removeHint')">
              <el-button type="danger" :disabled="pack.retained || busy" data-testid="pack-drawer-remove" @click="emit('remove-pack', pack)">
                {{ t('knowledge.remove') }}
              </el-button>
            </KnowledgeRow>
          </template>

          <template v-else-if="section === 'documents'">
            <div v-if="!pack.retained" class="pack-drawer__bar">
              <input ref="sourceInput" type="file" accept=".txt,.md,.docx,.pdf" hidden @change="selectSource" />
              <el-button size="small" data-testid="pack-drawer-add-document" @click="chooseSource()">{{ t('knowledge.addSource') }}</el-button>
            </div>
            <div v-loading="loading" class="pack-drawer__docs">
              <p v-if="!documents.length && !loading" class="pack-drawer__none">{{ t('knowledge.noSources') }}</p>
              <ul class="doc-rows">
                <li v-for="row in documents" :key="row.doc_id" class="doc-row" :data-doc-id="row.doc_id">
                  <div class="doc-row__main">
                    <div class="doc-row__name">{{ row.name }}</div>
                    <div class="doc-row__meta">
                      {{ row.current_version === null ? w('pack.docMetaRemoved', { chars: grouped(row.chars) }) : w('pack.docMeta', { chars: grouped(row.chars), version: row.current_version }) }}
                      <template v-if="row.removed"> · {{ t('knowledge.removedSource') }}</template>
                    </div>
                  </div>
                  <div class="doc-row__actions">
                    <el-button size="small" @click="showVersions(row)">{{ t('knowledge.sourceHistory') }}</el-button>
                    <template v-if="!pack.retained && !row.removed">
                      <el-button size="small" @click="chooseSource(row)">{{ t('knowledge.replaceSource') }}</el-button>
                      <KnowledgeIconButton :icon="iconTrash" danger :label="t('knowledge.remove')" :disabled="mutating" data-testid="pack-drawer-remove-document" @click="removeSource(row)" />
                    </template>
                  </div>
                </li>
              </ul>
            </div>
          </template>

          <template v-else>
            <!-- Export still uses the existing task and vector-readiness gate. -->
            <div v-if="!pack.retained" class="export-create">
              <p class="export-scope">{{ t('knowledge.exportScope') }} {{ t('knowledge.exportAutoVersionHint') }}</p>
              <div class="export-actions">
                <span class="export-readiness" role="status">
                  <StateDot :kind="exportReady ? 'on' : 'wait'"><span class="export-readiness__text">{{ t(exportReadinessHint) }}</span></StateDot>
                </span>
                <el-button type="primary" :loading="exporting" :disabled="exporting || !exportReady" @click="exportPack()">{{ t('knowledge.exportPackage') }}</el-button>
              </div>
            </div>
            <h3 class="pack-drawer__title">{{ t('knowledge.exportHistoryTitle') }}<span v-if="packExports.length" class="pack-drawer__title-count">{{ packExports.length }}</span></h3>
            <p v-if="!packExports.length" class="pack-drawer__none">{{ t('knowledge.exportEmpty') }}</p>
            <KnowledgeExportRows v-else class="pack-drawer__exports" :jobs="packExports" />
          </template>
        </div>
      </MotionTransition>
    </div>

    <KnowledgeSourceImport v-model="sourceDialog" :file="sourceFile" :pack="pack" :doc-id="replacing?.doc_id" @committed="sourceCommitted" />

    <el-dialog v-model="historyOpen" :title="t('knowledge.sourceHistory')" append-to-body width="min(600px, 94vw)">
      <div class="history">
        <template v-if="requiresAcknowledgment">
          <KnowledgeNote>{{ t('knowledge.enabledPackDisclosure') }}</KnowledgeNote>
          <el-checkbox v-model="acknowledged" class="history__check" data-testid="source-restore-privacy-confirm">
            {{ t('knowledge.acknowledgeEnabledPack') }}
          </el-checkbox>
        </template>
        <ul v-loading="versionsLoading" class="doc-rows history__rows">
          <li v-for="version in versions" :key="version.version" class="doc-row" :data-version="version.version">
            <div class="doc-row__main">
              <div class="history__version">
                <span>{{ w('pack.versionName', { version: version.version }) }}</span>
                <StateDot v-if="version.current" kind="on" :text="w('pack.current')" />
              </div>
              <div class="doc-row__meta">{{ version.name }} · {{ w('pack.docMetaRemoved', { chars: grouped(version.chars) }) }} · {{ formatKnowledgeTime(version.created_at) }}</div>
            </div>
            <div class="doc-row__actions">
              <el-button size="small" :disabled="version.current || mutating || (requiresAcknowledgment && !acknowledged)" @click="restore(version)">
                {{ t('knowledge.restoreSource') }}
              </el-button>
            </div>
          </li>
        </ul>
      </div>
    </el-dialog>
  </ConsoleDrawer>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useKnowledgeUpdates } from '@/composables/useKnowledgeUpdates'
import { useI18n } from 'vue-i18n'
import { knowledgeApi, knowledgeFailureReason, type KnowledgeDocument, type KnowledgeDocumentVersion, type KnowledgeImportResponse, type KnowledgePack, type KnowledgePackJob, type KnowledgeVectorState } from '@/api/knowledge'
import ConsoleDrawer from '@/components/console/ConsoleDrawer.vue'
import SectionTabs, { type SectionTab } from '@/components/console/SectionTabs.vue'
import StateDot, { type StateKind } from '@/components/console/StateDot.vue'
import { useKnowledgeExports } from '@/composables/useKnowledgeExports'
import MotionTransition from '@/motion/MotionTransition.vue'
import { embeddingIssues, formatKnowledgeTime, vectorModelIssue } from '@/utils/knowledgeDisplay'
import { openExternalUrl } from '@/utils/openExternal'
import KnowledgeExportRows from './KnowledgeExportRows.vue'
import { iconTrash } from 'virtual:neko-icons'
import KnowledgeIconButton from './KnowledgeIconButton.vue'
import KnowledgeNote from './KnowledgeNote.vue'
import KnowledgeRow from './KnowledgeRow.vue'
import KnowledgeSourceImport from './KnowledgeSourceImport.vue'
import { useKnowledgeWords } from './words'

const props = defineProps<{
  modelValue: boolean
  pack: KnowledgePack | null
  jobs: KnowledgePackJob[]
  /** A change to this pack is on its way to the server. */
  busy?: boolean
}>()
const emit = defineEmits<{
  'update:modelValue': [boolean]
  updated: [response?: KnowledgeImportResponse]
  enabled: [pack: KnowledgePack, enabled: boolean]
  'material-type': [pack: KnowledgePack, value: string]
  'index-policy': [pack: KnowledgePack, enabled: boolean]
  'auto-context': [pack: KnowledgePack, enabled: boolean]
  'remove-pack': [pack: KnowledgePack]
}>()
const MATERIAL_FOLLOW = '__follow__'
const { t, locale } = useI18n()
const { w } = useKnowledgeWords()
const grouped = (count: number) => new Intl.NumberFormat(locale.value).format(count)

// ── what is shown ────────────────────────────────────────────────────

const drawer = ref<InstanceType<typeof ConsoleDrawer> | null>(null)
// The name stays while the drawer slides out after its pack is gone.
const lastTitle = ref('')
const updates = useKnowledgeUpdates()
const packUpdate = computed(() => props.pack && updates?.find(props.pack.pack_id))
const title = computed(() => props.pack?.source?.name || props.pack?.pack_id || lastTitle.value)
watch(title, (name) => { lastTitle.value = name })

const locked = computed(() => Boolean(props.pack && (props.pack.broken || props.pack.retained || props.busy)))
const exportsDesk = useKnowledgeExports()
const packExports = computed(() => exportsDesk.ofPack(props.pack?.pack_id))

type Section = 'settings' | 'documents' | 'exports'
const tabs = computed<(SectionTab & { id: Section })[]>(() => {
  const pack = props.pack
  if (!pack) return []
  return [
    // A removed pack has only its documents and exports left.
    ...(pack.retained ? [] : [{ id: 'settings' as const, label: w('pack.settings') }]),
    ...(pack.sources_managed === true ? [{ id: 'documents' as const, label: t('knowledge.sourceDocuments') }] : []),
    { id: 'exports' as const, label: w('pack.exports'), count: packExports.value.length },
  ]
})
const section = ref('settings')
/** Which side the new section comes in from. */
const side = ref(0)
watch(section, (to, from) => {
  const order = tabs.value.map((tab) => tab.id as string)
  side.value = Math.sign(order.indexOf(to) - order.indexOf(from))
}, { flush: 'sync' })
// A section that is no longer there (the pack's documents gone) gives way to the first.
watch(tabs, (now) => {
  if (now.length && !now.some((tab) => tab.id === section.value)) section.value = now[0]!.id
})

/** A section switch goes back to the top; the one fading out stays where it was seen. */
let scrolled = 0
function rememberScroll() { scrolled = drawer.value?.body?.scrollTop ?? 0 }
function keepFrame(element: Element) {
  const body = drawer.value?.body
  if (!body || scrolled <= 0) return
  const leaving = element as HTMLElement
  leaving.style.top = `${(Number.parseFloat(leaving.style.top) || 0) - scrolled}px`
  body.scrollTop = 0
}

const modelIssue = computed(() => vectorModelIssue(props.pack?.vector_state))
const VECTOR_KEYS: Record<KnowledgeVectorState, string> = {
  // This is the same repair state already described by the pack badge.
  unavailable: 'knowledge.brokenTag',
  none: 'knowledge.vectorNone',
  complete: 'knowledge.vectorComplete',
  building: 'knowledge.vectorBuilding',
  waiting: 'knowledge.vectorWaiting',
  model_missing: embeddingIssues.model_missing.label,
  model_disabled: embeddingIssues.disabled.label,
  model_unavailable: embeddingIssues.unavailable.label,
  paused: 'knowledge.vectorPaused',
  off: 'knowledge.vectorOff',
  partial: 'knowledge.vectorPartial',
}
function vectorStateLabel(state: KnowledgeVectorState): string {
  return VECTOR_KEYS[state] ? t(VECTOR_KEYS[state]) : String(state || '—')
}
const indexKind = computed<StateKind>(() => {
  switch (props.pack?.vector_state) {
    case 'model_missing':
    case 'model_unavailable':
    case 'unavailable': return 'error'
    case 'complete': return 'on'
    case 'building': return 'update'
    case 'partial': return 'wait'
    default: return 'off'
  }
})

interface Fact { id: string; label: string; value: string; href?: string; mono?: boolean }
const facts = computed<Fact[]>(() => {
  const pack = props.pack
  if (!pack) return []
  const origin = pack.origin ?? (pack.subscription ? 'market' : 'builtin')
  const all: Fact[] = [
    { id: 'origin', label: w('pack.origin'), value: origin === 'imported' ? w('packs.own') : origin === 'market' ? w('packs.market') : t('knowledge.originBuiltin') },
    { id: 'version', label: w('pack.version'), value: pack.subscription?.version ?? '' },
    { id: 'license', label: t('knowledge.license'), value: pack.source?.license ?? '' },
    { id: 'homepage', label: t('knowledge.homepage'), value: pack.source?.homepage ?? '', href: pack.source?.homepage },
    { id: 'id', label: w('pack.id'), value: pack.pack_id, mono: true },
  ]
  return all.filter((fact) => fact.value)
})

// ── documents and exporting ──────────────────────────────────────────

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
  if (modelIssue.value) return modelIssue.value.hint
  // Only missing vectors can be filled by turning local vectors on; other
  // readiness gaps (a stale revision or mixed specs) keep the waiting hint.
  const pack = props.pack
  const missing = typeof pack?.chunks_ready === 'number' && typeof pack?.chunks_total === 'number'
    && pack.chunks_ready < pack.chunks_total
  return pack?.local_embedding === false && missing ? 'knowledge.exportLocalVectorsOff' : 'knowledge.exportVectorWaiting'
})
let generation = 0
let historyGeneration = 0

watch([() => props.modelValue, () => props.pack?.pack_id], () => {
  generation += 1
  historyGeneration += 1
  documents.value = []
  historyOpen.value = false
  acknowledged.value = false
  sourceDialog.value = false
  if (props.modelValue && props.pack) {
    section.value = tabs.value[0]?.id ?? 'settings'
    void loadDocuments()
  }
}, { immediate: true })
watch(requiresAcknowledgment, () => { acknowledged.value = false })
watch(() => props.jobs.map(job => `${job.job_id}:${job.state}`).join('|'), () => {
  if (props.modelValue && props.pack) void loadDocuments()
})
onBeforeUnmount(() => { generation += 1; historyGeneration += 1 })

function failure(error: unknown) { ElMessage.error(t(`knowledge.reasons.${knowledgeFailureReason(error)}`)) }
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
</script>

<style scoped>
.pack-summary { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 6px var(--nk-s-4); }
.pack-summary__count { font-variant-numeric: tabular-nums; }

.pack-drawer { position: relative; }
.pack-drawer__section { background: none; }
.pack-drawer__section > :deep(.knowledge-row:first-child) { padding-top: 0; }
.pack-drawer__material { width: 220px; }
.pack-drawer__index { display: flex; align-items: center; flex-wrap: wrap; gap: 4px var(--nk-s-4); margin-top: 8px; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); font-variant-numeric: tabular-nums; }
.pack-drawer__warn { color: var(--nk-warn); }

.pack-facts { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 8px var(--nk-s-5); margin: 0; padding: var(--nk-s-5) 0; border-top: 1px solid var(--nk-line); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.pack-facts dt { color: var(--nk-ink-3); }
.pack-facts dd { margin: 0; min-width: 0; color: var(--nk-ink); overflow-wrap: anywhere; }
.pack-facts__mono { font-family: var(--nk-font-mono); letter-spacing: 0; }
.pack-facts__link { color: var(--nk-primary-ink); letter-spacing: 0; }
.pack-drawer__subscribed { margin: calc(var(--nk-s-3) * -1) 0 var(--nk-s-5); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.pack-drawer__action { border-top: 1px solid var(--nk-line); }

.pack-drawer__bar { display: flex; justify-content: flex-end; margin-bottom: var(--nk-s-2); }
.pack-drawer__docs { min-height: 64px; }
.pack-drawer__none { margin: 0; padding: var(--nk-s-5) 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.doc-rows { margin: 0; padding: 0; list-style: none; }
.doc-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px var(--nk-s-4); padding: 12px 0; }
.doc-row + .doc-row { border-top: 1px solid var(--nk-line); }
.doc-row__main { flex: 1 1 200px; min-width: 0; }
.doc-row__name { color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); overflow-wrap: anywhere; }
.doc-row__meta { margin-top: 3px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.doc-row__actions { display: flex; align-items: center; gap: var(--nk-s-2); margin-inline-start: auto; }
.doc-row__actions :deep(.el-button + .el-button), .doc-row__actions .el-button + .el-button { margin-left: 0; }

.export-create { padding-bottom: var(--nk-s-5); border-bottom: 1px solid var(--nk-line); }
.export-scope { margin: 0 0 var(--nk-s-4); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.export-actions { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-3) var(--nk-s-5); }
.export-actions .el-button { margin-inline-start: auto; }
.export-readiness { flex: 1 1 220px; min-width: 0; }
.export-readiness :deep(.state-dot) { white-space: normal; }
.pack-drawer__title { display: flex; align-items: baseline; gap: 8px; margin: var(--nk-s-5) 0 0; color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.pack-drawer__title-count { color: var(--nk-ink-3); font: var(--nk-type-value); }
.pack-drawer__exports :deep(.artifact-row) { padding-inline: 0; }

.history { display: flex; flex-direction: column; gap: var(--nk-s-4); }
.history__check { height: auto; white-space: normal; }
.history__rows { min-height: 64px; }
.history__version { display: flex; align-items: center; gap: var(--nk-s-4); color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
</style>
