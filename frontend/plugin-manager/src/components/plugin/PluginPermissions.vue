<template>
  <section class="perm-tab perm-palette">
    <PluginLegacyConsentBanner :plugin-id="pluginId" @changed="load()" />
    <div v-if="loading && !panel" class="perm-tab__state">{{ t('pluginConsent.tab.loading') }}</div>
    <div v-else-if="!panel" class="perm-tab__state">
      {{ t('pluginConsent.tab.loadFailed') }}
      <el-button size="small" @click="load">{{ t('pluginConsent.tab.retry') }}</el-button>
    </div>
    <template v-else>
      <header v-if="!noPermission" class="perm-summary" data-test="summary">
        <strong class="perm-summary__text nk-capbox">
          <span>{{ t('pluginConsent.tab.summary.granted') }}</span>
          <span class="perm-summary__count">{{ panel.counts.granted }} / {{ panel.counts.total }}</span>
          <template v-if="panel.counts.undecided">
            · {{ t('pluginConsent.tab.summary.undecided', { n: panel.counts.undecided }) }}
          </template>
          <template v-if="panel.counts.undeclared_found">
            · {{ t('pluginConsent.tab.summary.undeclared', { n: panel.counts.undeclared_found }) }}
          </template>
        </strong>
        <span v-if="isIncomplete" class="perm-tag" data-test="incomplete">
          {{ t('pluginConsent.tab.notices.incomplete') }}
        </span>
        <el-button
          v-if="nextDialog"
          class="perm-summary__decide"
          type="primary"
          plain
          data-test="decide-items"
          @click="openDialog(nextDialog)"
        >
          {{ t('pluginConsent.dialogs.decideItems') }}
        </el-button>
        <el-button
          v-if="running"
          class="perm-summary__stop"
          :loading="stopAction.isStopping(pluginId)"
          data-test="stop-plugin"
          @click="stopAction.stop(pluginId)"
        >
          {{ t('pluginConsent.tab.stop') }}
        </el-button>
      </header>

      <!-- Nothing to decide: no summary, but a running plugin can still be stopped here. -->
      <div v-else-if="running" class="perm-run" data-test="run-controls">
        <el-button
          :loading="stopAction.isStopping(pluginId)"
          data-test="stop-plugin"
          @click="stopAction.stop(pluginId)"
        >
          {{ t('pluginConsent.tab.stop') }}
        </el-button>
      </div>

      <p v-for="notice in notices" :key="notice.key" class="perm-notice" :data-test="notice.key">
        <span>{{ notice.text }}</span>
        <el-button
          v-if="notice.rescan"
          size="small"
          :loading="rescanning"
          data-test="rescan"
          @click="rescan"
        >
          {{ t('pluginConsent.retry') }}
        </el-button>
      </p>

      <div class="perm-table">
        <div v-if="noPermission" class="perm-none" data-test="no-permission">
          <p>{{ t('pluginConsent.tab.noPermission') }}</p>
          <!-- The sentence above leaves out files the scan does not read: said here, not only in the developer details. -->
          <p v-if="panel.blind_spots.not_analyzed_files" class="perm-muted" data-test="no-permission-not-analyzed">
            {{ t('pluginConsent.tab.blindSpots.notAnalyzed', { n: panel.blind_spots.not_analyzed_files }) }}
          </p>
        </div>
        <div v-else class="perm-head">
          <div class="perm-head__cell">
            <strong>{{ t('pluginConsent.tab.declaredHeader') }}</strong>
          </div>
          <div class="perm-head__mark" />
          <div class="perm-head__cell">
            <strong>{{ t('pluginConsent.tab.scannedHeader') }}</strong>
            <a href="#" class="perm-link" data-test="expand-all" @click.prevent="toggleAll">
              {{ allExpanded ? t('pluginConsent.tab.collapseAll') : t('pluginConsent.tab.expandAll') }} ›
            </a>
          </div>
        </div>

        <template v-for="section in noPermission ? [] : sections" :key="section.tier">
          <div class="perm-tier" :data-tier="section.tier" :data-test="`tier-${section.tier}`">
            <span class="perm-tier__dot" />
            {{ t(`pluginConsent.tab.tiers.${section.tier}`) }} ·
            {{ t('pluginConsent.tab.tierCount', { n: section.rows.length }) }}
          </div>
          <button
            v-if="section.collapsed && !openTiers.has(section.tier)"
            class="perm-folded"
            :data-test="`folded-${section.tier}`"
            @click="openTiers.add(section.tier)"
          >
            {{ t('pluginConsent.tab.tierFolded', { names: foldedNames(section.rows), n: section.rows.length }) }} ▾
          </button>
          <div
            v-for="row in section.collapsed && !openTiers.has(section.tier) ? [] : section.rows"
            :key="row.permission"
            class="perm-row"
            :data-tier="row.tier"
            :data-reconcile="row.reconcile ?? 'unknown'"
            :data-test="`row-${row.permission}`"
          >
            <!-- Left: what the plugin declares -->
            <div v-if="leftDeclared(row)" class="perm-cell">
              <div class="perm-cell__title">
                <strong>{{ label(row.permission) }}</strong>
                <span class="perm-tag">
                  {{ t(`pluginConsent.tab.level.${row.declared!.level}`) }}
                </span>
                <span v-if="row.legacy_any" class="perm-tag" data-test="legacy">
                  {{ t('pluginConsent.tab.legacyAny') }}
                </span>
                <span v-if="enforcementTag(row)" class="perm-tag">
                  {{ t(`pluginConsent.tab.${enforcementTag(row)}`) }}
                </span>
                <!-- Kept in place when decided, so a decision never moves the row. -->
                <span
                  class="perm-tag"
                  :class="{ 'perm-hidden': row.state !== 'undecided' }"
                  :aria-hidden="row.state !== 'undecided'"
                  :data-test="row.state === 'undecided' ? 'undecided' : 'undecided-slot'"
                >
                  {{ t('pluginConsent.tab.undecided') }}
                </span>
                <el-switch
                  class="perm-cell__switch"
                  :model-value="row.state === 'granted'"
                  :loading="busy === row.permission"
                  :disabled="busy !== null"
                  :data-test="`switch-${row.permission}`"
                  :aria-label="label(row.permission)"
                  @update:model-value="(on: string | number | boolean) => toggle(row, Boolean(on))"
                />
              </div>
              <p class="perm-cell__line">
                {{
                  row.declared!.reason
                    ? t('pluginConsent.tab.pluginSays', { reason: row.declared!.reason })
                    : t('pluginConsent.tab.noReason')
                }}
                <span v-if="row.declared!.hosts.length">
                  {{ t('pluginConsent.tab.hosts', { hosts: row.declared!.hosts.join(', ') }) }}
                </span>
              </p>
              <RowFacts :row="row" />
            </div>
            <div v-else class="perm-cell perm-cell--empty" data-test="left-empty">
              {{
                panel.manifest === 'unavailable'
                  ? t('pluginConsent.tab.manifestUnavailableCell')
                  : t('pluginConsent.tab.notDeclared')
              }}
            </div>

            <div class="perm-mark" :data-mark="reconcileMark(row)">{{ reconcileMark(row) }}</div>

            <!-- Right: what the scan found -->
            <div v-if="row.scan || !leftDeclared(row)" class="perm-cell">
              <div v-if="!leftDeclared(row)" class="perm-cell__title">
                <strong>{{ label(row.permission) }}</strong>
                <span v-if="row.legacy_any" class="perm-tag" data-test="legacy">
                  {{ t('pluginConsent.tab.legacyAny') }}
                </span>
                <span v-if="enforcementTag(row)" class="perm-tag">
                  {{ t(`pluginConsent.tab.${enforcementTag(row)}`) }}
                </span>
                <span
                  class="perm-tag"
                  :class="{ 'perm-hidden': row.state !== 'undecided' }"
                  :aria-hidden="row.state !== 'undecided'"
                  :data-test="row.state === 'undecided' ? 'undecided' : 'undecided-slot'"
                >
                  {{ t('pluginConsent.tab.undecided') }}
                </span>
                <span class="perm-cell__buttons">
                  <el-button
                    size="small"
                    :type="row.state === 'granted' ? 'primary' : undefined"
                    :plain="row.state === 'granted'"
                    :disabled="busy !== null"
                    :data-test="`allow-${row.permission}`"
                    @click="decide(row, 'granted')"
                  >
                    {{ t('pluginConsent.tab.allow') }}
                  </el-button>
                  <el-button
                    v-if="refusable(row)"
                    size="small"
                    :type="row.state === 'denied' ? 'primary' : undefined"
                    :plain="row.state === 'denied'"
                    :disabled="busy !== null"
                    :data-test="`refuse-${row.permission}`"
                    @click="decide(row, 'denied')"
                  >
                    {{ t('pluginConsent.tab.refuse') }}
                  </el-button>
                  <!-- Disclosure only: it cannot be refused, but an approval can be taken back.
                       Always there (disabled until allowed), so allowing never moves the row. -->
                  <el-button
                    v-else
                    size="small"
                    :disabled="busy !== null || row.state !== 'granted'"
                    :data-test="row.state === 'granted' ? `undecide-${row.permission}` : `undecide-off-${row.permission}`"
                    @click="save(row, () => clearPermission(pluginId, row.permission))"
                  >
                    {{ t('pluginConsent.tab.undecide') }}
                  </el-button>
                </span>
              </div>
              <div class="perm-cell__scan">
                <span v-if="row.scan" data-test="scan-found">
                  {{ t('pluginConsent.tab.foundByScan') }}
                  <template v-if="row.scan.possible_only">{{ t('pluginConsent.tab.scanPossible') }}</template>
                </span>
                <span v-else class="perm-muted">{{ scanEmptyText(row) }}</span>
                <a
                  v-if="row.scan"
                  href="#"
                  class="perm-link"
                  :data-test="`expand-${row.permission}`"
                  @click.prevent="toggleRow(row.permission)"
                >
                  {{ expanded.has(row.permission) ? t('pluginConsent.tab.collapse') : t('pluginConsent.tab.expand') }} ›
                </a>
              </div>
              <ul v-if="row.scan && expanded.has(row.permission)" class="perm-files" data-test="scan-files">
                <li v-for="file in scanFiles(panel, row.permission)" :key="file.file">
                  <code>{{ file.file }}</code>
                  <span>{{ t('pluginConsent.tab.scanFileSites', { n: file.sites }) }}</span>
                  <code v-if="file.methods.length" class="perm-muted">{{ file.methods.join(' / ') }}</code>
                </li>
              </ul>
              <p v-if="row.reconcile === 'undeclared'" class="perm-cell__warn">
                {{ t('pluginConsent.tab.undeclaredWarning') }}
              </p>
              <RowFacts v-if="!leftDeclared(row)" :row="row" />
            </div>
            <div v-else class="perm-cell perm-cell--empty" data-test="right-empty">
              {{ scanEmptyText(row) }}
            </div>
          </div>
        </template>

        <div class="perm-foot">
          <p class="perm-safe">{{ t('pluginConsent.tab.safe') }}</p>
          <div v-if="showSpots" class="perm-spots" data-test="blind-spots">
            <div class="perm-spots__title">
              <strong class="perm-spots__heading">
                <el-icon class="perm-spots__icon" aria-hidden="true"><Warning /></el-icon>
                <span class="nk-capbox">{{ t('pluginConsent.tab.blindSpots.title', { n: spotFiles.length }) }}</span>
              </strong>
              <span class="perm-muted">{{ t('pluginConsent.tab.blindSpots.subtitle') }}</span>
            </div>
            <ul class="perm-spots__list">
              <li v-for="spot in spotFiles" :key="spot.file!">
                <code>{{ spot.file }}</code>
                <span>{{ spotText(spot.types) }}</span>
                <span v-if="spot.high_risk" class="perm-tag perm-tag--tier" data-tier="high">{{ t('pluginConsent.tab.tiers.high') }}</span>
              </li>
            </ul>
          </div>
        </div>
      </div>

      <details class="perm-dev" data-test="developer">
        <summary>
          <strong>{{ t('pluginConsent.tab.developer.title') }}</strong>
        </summary>
        <div class="perm-dev__body">
          <div class="perm-dev__table-wrap">
            <table class="perm-dev__table">
              <thead>
                <tr>
                  <th>{{ t('pluginConsent.tab.developer.name') }}</th>
                  <th>{{ t('pluginConsent.tab.developer.id') }}</th>
                  <th>{{ t('pluginConsent.tab.developer.declaration') }}</th>
                  <th>{{ t('pluginConsent.tab.developer.scan') }}</th>
                  <th>{{ t('pluginConsent.tab.developer.state') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in panel.rows" :key="row.permission">
                  <td>{{ label(row.permission) }}</td>
                  <td><code>{{ row.permission }}</code></td>
                  <td>
                    {{
                      row.declared
                        ? [row.declared.level, row.declared.background ? 'background' : null].filter(Boolean).join(' · ')
                        : t('pluginConsent.tab.developer.scanFound')
                    }}
                  </td>
                  <td :data-test="`dev-scan-${row.permission}`">
                    {{ row.scan ? t('pluginConsent.tab.scanSummary', { files: row.scan.files, sites: row.scan.sites }) : '—' }}
                  </td>
                  <td :data-test="`dev-state-${row.permission}`">
                    {{ [row.state, row.condition].filter(Boolean).join(' · ') }}
                    <span v-if="row.condition && hasConditionLine(row)" class="perm-tag">
                      {{ t('pluginConsent.tab.condition.selfReported') }}
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="perm-dev__side">
            <pre v-if="manifestText" class="perm-dev__toml">{{ manifestText }}</pre>
            <p v-else class="perm-muted">{{ t('pluginConsent.tab.developer.manifestNone') }}</p>
            <ul v-if="devLocations.length" class="perm-dev__locations">
              <li v-for="(item, index) in devLocations" :key="index"><code>{{ item }}</code></li>
            </ul>
            <ul v-if="scanWarnings.length" class="perm-dev__locations" data-test="scan-warnings">
              <li v-for="(item, index) in scanWarnings" :key="index">{{ item }}</li>
            </ul>
            <p v-if="panel.blind_spots.not_analyzed_files && !noPermission" class="perm-muted" data-test="not-analyzed">
              {{ t('pluginConsent.tab.blindSpots.notAnalyzed', { n: panel.blind_spots.not_analyzed_files }) }}
            </p>
          </div>
          <p class="perm-dev__footer" data-test="source-line">
            {{ sourceLine }}
            <span v-if="!panel.source.confirmed" class="perm-tag perm-tag--tier" data-tier="high" data-test="source-unconfirmed">
              {{ t('pluginConsent.tab.developer.sourceUnconfirmed') }}
            </span>
          </p>
        </div>
      </details>
      <PluginPermissionDialog
        v-if="dialog"
        :key="dialogKey"
        :panel="panel"
        :pending="pending"
        :request="dialog"
        :plugin-name="pluginName"
        :catalog="catalog"
        @result="closeDialog"
      />
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import type { PropType } from 'vue'
import { useI18n } from 'vue-i18n'
import { hasConsentWord, messageKeyReady } from '@/i18n'
import { ElMessage } from 'element-plus'
import { Warning } from '@element-plus/icons-vue'
import '@/assets/styles/permissionPalette.css'
import {
  clearPermission,
  decidePermission,
  getPendingPermissions,
  getPermissionAuditHistory,
  getPermissionCatalog,
  getPermissionPanel,
  type PanelRow,
  type PendingPermissions,
  type PermissionAuditPage,
  type PermissionCatalog,
  type PermissionCondition,
  type PermissionPanel,
} from '@/api/pluginPermissions'
import { usePluginStore } from '@/stores/plugin'
import { getPluginScan, rescanPlugin, type PluginScanRecord } from '@/api/pluginScan'
import { usePluginStopAction } from '@/composables/usePluginStopAction'
import { usePermissionStartDialog } from '@/stores/permissionStartDialog'
import PluginLegacyConsentBanner from './PluginLegacyConsentBanner.vue'
import PluginPermissionDialog from './PluginPermissionDialog.vue'
import { dialogFor, type DialogRequest } from '@/utils/permissionDialogs'
import { capabilityMessageKey } from '@/utils/pluginCapabilities'
import {
  blindSpotFiles,
  conditionEditable,
  conditionLock,
  controlSide,
  decisionErrorKey,
  enforcementTag,
  firstUse,
  grantCondition,
  hasConditionLine,
  incomplete,
  needsNoPermission,
  partialBlock,
  permissionsToml,
  reconcileMark,
  formatUseDate,
  formatUseTime,
  NOT_REFUSABLE,
  scanFiles,
  scanNotice,
  scanPending,
  tierSections,
  usageLine,
  validCatalog,
  validHistory,
  validPanel,
  validPending,
  withoutStartEntries,
  type UsageLine,
} from '@/utils/permissionTab'

const props = defineProps<{ pluginId: string }>()
const { t, locale } = useI18n()
const store = usePluginStore()
const stopAction = usePluginStopAction()
const startDialog = usePermissionStartDialog()

const panel = ref<PermissionPanel | null>(null)
const catalog = ref<PermissionCatalog | null>(null)
const audit = ref<PermissionAuditPage | null>(null)
const pending = ref<PendingPermissions | null>(null)
/** The last scan report, for its warnings; the panel does not carry them. */
const scan = ref<PluginScanRecord | null>(null)
const loading = ref(false)
const busy = ref<string | null>(null)
const rescanning = ref(false)
const expanded = reactive(new Set<string>())
const openTiers = reactive(new Set<string>())

const running = computed(() => store.getPluginById(props.pluginId)?.status === 'running')
const pluginName = computed(() => store.getPluginById(props.pluginId)?.name || props.pluginId)
/** What "Decide item by item" opens: ①, ③, or ② for the first item used while undecided. */
const nextDialog = computed(() => (panel.value ? dialogFor(panel.value, pending.value) : null))
const dialog = ref<DialogRequest | null>(null)
let dialogKey = 0
function openDialog(request: DialogRequest) {
  dialogKey++
  dialog.value = request
}
function closeDialog(result: { changed: boolean }) {
  dialog.value = null
  if (result.changed) void load()
}
const sections = computed(() => (panel.value ? tierSections(panel.value) : []))
const spotFiles = computed(() => (panel.value ? blindSpotFiles(panel.value) : []))
const isIncomplete = computed(() => (panel.value ? incomplete(panel.value, pending.value) : false))
/** No item to decide: one sentence instead of the summary, empty tiers and an empty table. */
const noPermission = computed(() => (panel.value ? needsNoPermission(panel.value, pending.value) : false))
const scannedRows = computed(() => panel.value?.rows.filter((row) => row.scan) ?? [])
const allExpanded = computed(
  () => scannedRows.value.length > 0 && scannedRows.value.every((row) => expanded.has(row.permission)),
)

async function optional<T>(request: Promise<T>): Promise<T | null> {
  try {
    return await request
  } catch {
    return null
  }
}

/** While the scan is queued or running, the panel is read again this often. */
const SCAN_POLL_MS = 5000
let loadSeq = 0
/** Saves in flight: a load answered meanwhile may predate them. */
let saving = 0
/** A load was dropped during a save: it runs again once the save is done. */
let reloadAfterSave = false
let pollTimer: ReturnType<typeof setTimeout> | null = null
/** Failed refreshes in a row: the next poll waits longer (up to a minute). */
let failedPolls = 0
/** Answers in a row with the declaration unreadable: read again less often too. */
let heldPolls = 0
const MAX_POLL_MS = 60000
let unmounted = false

/**
 * Whether the panel is read again on its own: a scan still to come, a
 * declaration held by a plugin operation for now, or a failed refresh.
 */
function needsRefresh(p: PermissionPanel | null): boolean {
  return Boolean(p && (scanPending(p) || p.manifest === 'unavailable' || failedPolls > 0))
}
/** A running scan is followed every 5 s; a failed refresh or a declaration still unreadable waits longer each time. */
function nextPollMs() {
  const held = panel.value && !scanPending(panel.value) ? heldPolls : 0
  return Math.min(SCAN_POLL_MS * 2 ** Math.max(failedPolls, held), MAX_POLL_MS)
}
/**
 * Only the timed reads of a finished scan move the backoff for an unreadable
 * declaration; a user action or a running scan starts it over.
 */
function shown(next: PermissionPanel, timed = false) {
  panel.value = next
  failedPolls = 0
  heldPolls = next.manifest === 'unavailable' && timed && !scanPending(next) ? heldPolls + 1 : 0
}
const poll = () => load(true)

function stopPolling() {
  if (pollTimer !== null) clearTimeout(pollTimer)
  pollTimer = null
}

async function load(timed = false) {
  if (saving > 0) {
    // Not even sent: its answer could arrive after the save and predate it.
    reloadAfterSave = true
    return
  }
  const seq = ++loadSeq
  stopPolling()
  loading.value = true
  try {
    const [nextPanel, nextCatalog, nextAudit, nextPending, nextScan] = await Promise.all([
      optional(getPermissionPanel(props.pluginId)),
      optional(getPermissionCatalog()),
      optional(getPermissionAuditHistory(props.pluginId)),
      optional(getPendingPermissions()),
      optional(getPluginScan(props.pluginId)),
    ])
    // A later load owns the view now; a save that started meanwhile asked for a new one.
    if (seq !== loadSeq || unmounted) return
    // A refresh that fails keeps what is shown: only the first load can fail the tab.
    if (validPanel(nextPanel)) {
      shown(nextPanel, timed)
    } else if (panel.value) {
      failedPolls++
    }
    if (validCatalog(nextCatalog)) catalog.value = nextCatalog
    if (nextScan?.analysis) scan.value = nextScan
    // Without a current answer, nothing is claimed about unused time.
    audit.value = validHistory(nextAudit) ? nextAudit : null
    if (validPending(nextPending)) pending.value = nextPending
    else if (pending.value) {
      // What waits for this plugin belongs to an older answer: "Decide item by item" does not use it.
      pending.value = { ...pending.value, ...withoutStartEntries(pending.value, props.pluginId) }
      if (validPanel(nextPanel)) {
        // The old counts belong to the rows before this answer: not shown for them.
        pending.value = {
          ...pending.value,
          first_use: pending.value.first_use.filter((use) => use.plugin_id !== props.pluginId),
          incomplete: pending.value.incomplete.filter((id) => id !== props.pluginId),
        }
      }
    }
    // Follow a running scan or a held declaration; retry a failed refresh too, waiting longer each time.
    if (needsRefresh(panel.value)) pollTimer = setTimeout(poll, nextPollMs())
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}
onMounted(() => load())
// Decisions saved in the dialog before a start are read again here.
watch(
  () => startDialog.saved,
  (saved) => {
    if (saved?.pluginId === props.pluginId) void load()
  },
)
// Declared reasons come in the UI language: read again when it changes,
// including when the saved language commits after the first load.
watch(locale, () => void load())
// Lets the detail page (and tests) read the tab again.
defineExpose({ load })
onBeforeUnmount(() => {
  unmounted = true
  stopPolling()
})

function label(permission: string) {
  const key = capabilityMessageKey(permission, 'title')
  return hasConsentWord(key) ? t(key) : permission
}
function leftDeclared(row: PanelRow) {
  return controlSide(row, panel.value!.manifest) === 'left'
}
function refusable(row: PanelRow) {
  return !NOT_REFUSABLE.has(row.permission)
}
function scanEmptyText(row: PanelRow) {
  switch (row.reconcile) {
    case 'unscanned':
      return t('pluginConsent.tab.scanNone')
    case 'scan_pending':
      return t('pluginConsent.tab.scanPending')
    case 'scan_unavailable':
      return t('pluginConsent.tab.scanUnavailable')
    default:
      return ''
  }
}
function foldedNames(rows: PanelRow[]) {
  return rows.slice(0, 2).map((row) => label(row.permission)).join(t('pluginConsent.tab.listSeparator'))
}
function spotText(types: Record<string, number>) {
  return Object.entries(types)
    .filter(([, n]) => n > 0)
    .map(([kind, n]) => {
      const key = `pluginConsent.tab.blindSpots.types.${kind}`
      return hasConsentWord(key) ? t(key, { n }) : `${kind} × ${n}`
    })
    .join(t('pluginConsent.tab.listSeparator'))
}
function formatTime(value: string) {
  return formatUseTime(value, t)
}
const formatDate = formatUseDate

const notices = computed(() => {
  const p = panel.value
  if (!p) return []
  const out: Array<{ key: string; text: string; rescan?: boolean }> = []
  if (p.manifest === 'unavailable')
    out.push({ key: 'notice-unavailable', text: t('pluginConsent.tab.notices.manifestUnavailable') })
  if (p.manifest === 'unusable')
    out.push({ key: 'notice-unusable', text: t('pluginConsent.tab.notices.manifestUnusable') })
  const scan = scanNotice(p)
  if (scan)
    out.push({
      key: `notice-scan-${scan}`,
      text: t(`pluginConsent.tab.notices.scan.${scan}`),
      rescan: scan === 'failed' || scan === 'partial',
    })
  if (p.grants_reset)
    out.push({
      key: 'notice-reset',
      text: p.grants_reset.at
        ? t('pluginConsent.tab.notices.grantsReset', { date: formatDate(p.grants_reset.at) })
        : t('pluginConsent.tab.notices.grantsResetPending'),
    })
  return out
})

/** Warnings of the last scan (budget, unreadable files). */
const scanWarnings = computed(() =>
  (scan.value?.analysis.warnings ?? []).map((warning) => {
    const key = `pluginConsent.warnings.${warning.code}`
    const text = hasConsentWord(key) ? t(key) : warning.code
    return warning.file ? `${text} (${warning.file})` : text
  }),
)

async function rescan() {
  rescanning.value = true
  try {
    const next = await rescanPlugin(props.pluginId)
    if (next?.analysis) scan.value = next
  } catch {
    // Not awaited: the handler goes on; the toast waits for its on-demand words.
    void messageKeyReady('pluginConsent.tab.errors.rescanFailed').then((key) => ElMessage.error(t(key)))
  } finally {
    rescanning.value = false
    await load()
  }
}

const manifestText = computed(() => permissionsToml(panel.value?.developer.manifest_permissions ?? null))
/** Only when the scan found files it cannot see into; "nothing hard to see" is not shown. */
const showSpots = computed(() => spotFiles.value.length > 0)

const devLocations = computed(() => {
  const p = panel.value
  if (!p) return []
  const out: string[] = []
  for (const [permission, findings] of Object.entries(p.developer.findings)) {
    for (const finding of findings) {
      out.push(`${permission}  ${finding.file ?? '?'}:${finding.line ?? '?'}  ${finding.method ?? ''}`.trim())
    }
  }
  for (const spot of p.developer.blind_spots) {
    out.push(`${spot.type}  ${spot.file ?? '?'}:${spot.line ?? '?'}`)
  }
  return out
})

const sourceLine = computed(() => {
  const p = panel.value!
  const unknown = t('pluginConsent.tab.developer.unknown')
  const parts = [
    t('pluginConsent.tab.developer.analyzer', { version: p.analysis.analyzer_version || unknown }),
    t('pluginConsent.tab.developer.scannedAt', {
      date: p.analysis.analyzed_at ? formatTime(p.analysis.analyzed_at) : unknown,
    }),
    t('pluginConsent.tab.developer.source', { channel: p.source.channel || unknown }) +
      (p.source.fingerprint8 ? t('pluginConsent.tab.developer.fingerprint', { fp: p.source.fingerprint8 }) : ''),
  ]
  return parts.join(' · ')
})

function toggleRow(permission: string) {
  if (expanded.has(permission)) expanded.delete(permission)
  else expanded.add(permission)
}
function toggleAll() {
  const open = !allExpanded.value
  for (const row of scannedRows.value) {
    if (open) {
      expanded.add(row.permission)
      // A folded tier would hide what was just expanded.
      openTiers.add(row.tier)
    } else {
      // Tiers the user opened stay open.
      expanded.delete(row.permission)
    }
  }
}

async function save(row: PanelRow, run: () => Promise<PermissionPanel>) {
  busy.value = row.permission
  // A load still on its way, or one a timer starts now, would put the old answer back.
  // A load on its way is dropped below; it was asked for, so it runs again after the save.
  if (loading.value) reloadAfterSave = true
  loadSeq++
  saving++
  stopPolling()
  loading.value = false
  try {
    const next = await run()
    if (validPanel(next)) {
      // The last-use history read before this answer may not match its rows.
      audit.value = null
      shown(next)
    }
    // Uses while undecided count from the last answer, and the last-use
    // coverage may have moved: both are read again.
    const [nextPending, nextAudit] = await Promise.all([
      optional(getPendingPermissions()),
      optional(getPermissionAuditHistory(props.pluginId)),
    ])
    if (validPending(nextPending)) pending.value = nextPending
    else if (pending.value) {
      // The old count belongs to the answer before this one: not shown for it.
      pending.value = {
        ...pending.value,
        ...withoutStartEntries(pending.value, props.pluginId),
        first_use: pending.value.first_use.filter(
          (use) => !(use.plugin_id === props.pluginId && use.permission === row.permission),
        ),
        // A panel that came back with this save says itself whether the declaration is read.
        incomplete: validPanel(next)
          ? pending.value.incomplete.filter((id) => id !== props.pluginId)
          : pending.value.incomplete,
      }
    }
    // Without a current answer, nothing is claimed about unused time.
    audit.value = validHistory(nextAudit) ? nextAudit : null
  } catch (error) {
    // Not awaited: the handler goes on; the toast waits for its on-demand words.
    void messageKeyReady(decisionErrorKey(error)).then((key) => ElMessage.error(t(key)))
    // The server may have stored the decision before the answer was lost: read what it holds.
    reloadAfterSave = true
  } finally {
    saving--
    busy.value = null
    if (!unmounted && saving === 0) {
      if (reloadAfterSave) {
        reloadAfterSave = false
        void load()
      } else if (pollTimer === null && needsRefresh(panel.value)) {
        // Resume what the save paused: following a running scan, or retrying a
        // failed refresh (with its backoff), also after a failed save.
        pollTimer = setTimeout(poll, nextPollMs())
      }
    }
  }
}
function decide(row: PanelRow, state: 'granted' | 'denied', condition?: PermissionCondition) {
  const keep = state === 'granted' ? grantCondition(row, condition) : 'in_use'
  return save(row, () => decidePermission(props.pluginId, row.permission, state, keep))
}
function toggle(row: PanelRow, on: boolean) {
  if (on) return decide(row, 'granted')
  if (!refusable(row)) return save(row, () => clearPermission(props.pluginId, row.permission))
  return decide(row, 'denied')
}

type FirstUse = NonNullable<ReturnType<typeof firstUse>>

/**
 * The last-use line and the "uses while undecided" line last shown on each
 * row. When a decision takes a line away, an invisible copy of it keeps its
 * place, as tall as it was (also when it ran over two lines), so the rows
 * below never move.
 */
const lastUsage = reactive(new Map<string, NonNullable<UsageLine>>())
const lastFirstUse = reactive(new Map<string, FirstUse>())
watch(
  [panel, audit, pending],
  () => {
    const p = panel.value
    if (!p) return
    for (const row of p.rows) {
      const usage = usageLine(row, audit.value?.history ?? null, audit.value?.lost_at ?? null)
      if (usage) lastUsage.set(row.permission, usage)
      const uses = firstUse(pending.value, p.plugin_id, row)
      if (uses) lastFirstUse.set(row.permission, uses)
    }
  },
  { immediate: true },
)

/** Stand-ins for lines never shown yet: the words they are most likely to show. */
const USAGE_STAND_IN: NonNullable<UsageLine> = { kind: 'unused30d' }
const FIRST_USE_STAND_IN: FirstUse = { count: 0, atLeast: false }

/** Attributes of a line, or of its invisible stand-in. */
function lineAttrs(testId: string, hidden: boolean) {
  return hidden
    ? { class: 'perm-cell__line perm-muted perm-hidden', 'aria-hidden': 'true', 'data-test': testId }
    : { class: 'perm-cell__line perm-muted', 'data-test': testId }
}

function usageNode(row: PanelRow, usage: NonNullable<UsageLine>, hidden: boolean) {
  let text = ''
  if (usage.kind === 'last') {
    text = t('pluginConsent.tab.lastUse', { time: formatTime(usage.at) })
  } else if (usage.kind === 'unusedSince') {
    text = t('pluginConsent.tab.unusedSince', { date: formatDate(usage.since) })
  }
  const unused = usage.kind === 'unused30d' || (usage.kind === 'last' && usage.unused30d)
  return h('p', lineAttrs(hidden ? `usage-slot-${row.permission}` : `usage-${row.permission}`, hidden), [
    text,
    usage.kind === 'last' && usage.blocked
      ? h('span', { class: 'perm-tag', 'data-test': hidden ? undefined : 'would-block' }, t('pluginConsent.tab.wouldBlock'))
      : null,
    unused ? h('span', { class: 'perm-tag', 'data-test': hidden ? undefined : 'unused30d' }, t('pluginConsent.tab.unused30d')) : null,
  ])
}

function firstUseNode(row: PanelRow, uses: FirstUse, hidden: boolean) {
  return h('p', lineAttrs(hidden ? `first-use-slot-${row.permission}` : `first-use-${row.permission}`, hidden), [
    t(uses.atLeast ? 'pluginConsent.tab.firstUseAtLeast' : 'pluginConsent.tab.firstUse', { n: uses.count }),
    h('span', { class: 'perm-tag', 'data-test': hidden ? undefined : 'would-block' }, t('pluginConsent.tab.wouldBlock')),
    ' ',
    hidden
      ? h('span', { class: 'perm-link' }, `${t('pluginConsent.dialogs.decideItems')} ›`)
      : h(
          'a',
          {
            href: '#',
            class: 'perm-link',
            'data-test': `first-use-decide-${row.permission}`,
            onClick: (event: Event) => {
              event.preventDefault()
              openDialog({ kind: 'firstUse', permission: row.permission })
            },
          },
          `${t('pluginConsent.dialogs.decideItems')} ›`,
        ),
  ])
}

/** Condition, last use, uses while undecided and notes under a row. */
const RowFacts = defineComponent({
  props: { row: { type: Object as PropType<PanelRow>, required: true } },
  setup(factProps) {
    return () => {
      const row = factProps.row
      const p = panel.value!
      const children = []
      if (hasConditionLine(row)) {
        // Always there; greyed out until the item is allowed.
        const editable = conditionEditable(row)
        const lock = conditionLock(row, p.manifest)
        children.push(
          h(
            'div',
            {
              class: ['perm-condition', { 'is-off': !editable }],
              'data-test': editable ? `condition-${row.permission}` : `condition-off-${row.permission}`,
            },
            [
              h('span', t('pluginConsent.tab.condition.label')),
              h('span', { class: 'perm-select-wrap' }, [
                h(
                  'select',
                  {
                    value: row.condition ?? 'in_use',
                    // Only "any time" is locked: narrowing to "while in use" stays possible.
                    disabled: !editable || busy.value !== null,
                    'aria-label': `${label(row.permission)} · ${t('pluginConsent.tab.condition.label')}`,
                    'data-test': `condition-select-${row.permission}`,
                    onChange: (event: Event) =>
                      decide(row, 'granted', (event.target as HTMLSelectElement).value as PermissionCondition),
                  },
                  (['in_use', 'anytime'] as const).map((value) =>
                    h(
                      'option',
                      { value, disabled: value === 'anytime' && lock !== null },
                      t(`pluginConsent.tab.condition.${value}`),
                    ),
                  ),
                ),
              ]),
              // "While in use" is what the plugin reports: said next to the choice.
              h(
                'span',
                { class: 'perm-muted perm-condition__basis', 'data-test': `self-reported-${row.permission}` },
                t('pluginConsent.tab.condition.selfReported'),
              ),
              // Said once the item is allowed; until then it keeps its place unseen,
              // so greyed rows do not all repeat it and allowing moves nothing.
              lock
                ? h(
                    'span',
                    {
                      class: ['perm-muted', { 'perm-hidden': !editable }],
                      'aria-hidden': editable ? undefined : 'true',
                      'data-test': `condition-lock-${row.permission}`,
                    },
                    t(`pluginConsent.tab.condition.lock.${lock}`),
                  )
                : null,
            ],
          ),
        )
      }
      const usage = usageLine(row, audit.value?.history ?? null, audit.value?.lost_at ?? null)
      if (usage) {
        children.push(usageNode(row, usage, false))
      } else if (row.usage_tracked) {
        // A recorded item always has this line: what it says may change with the
        // decision (or while the history is read again), its place does not.
        children.push(usageNode(row, lastUsage.get(row.permission) ?? USAGE_STAND_IN, true))
      }
      const uses = firstUse(pending.value, p.plugin_id, row)
      if (uses) {
        children.push(firstUseNode(row, uses, false))
      } else if (lastFirstUse.has(row.permission) || !refusable(row)) {
        // Once shown, or on the item that can go back to undecided (its count may come back).
        children.push(firstUseNode(row, lastFirstUse.get(row.permission) ?? FIRST_USE_STAND_IN, true))
      }
      if (partialBlock(catalog.value, row.permission)) {
        children.push(
          h(
            'p',
            { class: 'perm-cell__line perm-cell__note', 'data-test': `partial-${row.permission}` },
            t('pluginConsent.tab.partialBlock'),
          ),
        )
      }
      return h('div', { class: 'perm-facts' }, children)
    }
  },
})
</script>

<style scoped>
.perm-tab {
  display: grid;
  gap: var(--nk-s-3);
  color: var(--nk-ink);
}
.perm-tab code {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}
.perm-tab__state {
  display: flex;
  gap: var(--nk-s-3);
  align-items: center;
  color: var(--nk-ink-2);
}
.perm-summary {
  position: relative;
  overflow: hidden;
  display: flex;
  gap: var(--nk-s-3);
  align-items: center;
  /* As tall as with its buttons: one going away after a decision moves nothing. */
  box-sizing: border-box;
  min-height: 58px;
  padding: var(--nk-s-3) var(--nk-s-4);
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-card);
  box-shadow: var(--nk-card-shadow);
  color: var(--nk-ink);
}
.perm-summary::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  background: var(--nk-warn);
  pointer-events: none;
}
.perm-summary__text {
  min-width: 0;
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
}
.perm-summary__count {
  margin-left: var(--nk-s-1);
  color: var(--nk-warn);
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
}
.perm-summary__decide,
.perm-summary__stop {
  margin-left: auto;
}
.perm-summary__decide + .perm-summary__stop {
  margin-left: 0;
}
.perm-notice {
  position: relative;
  overflow: hidden;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
  margin: 0;
  padding: var(--nk-s-2) var(--nk-s-4);
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-card);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.perm-notice::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  background: var(--nk-warn);
  pointer-events: none;
}
.perm-table {
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  overflow: hidden;
  background: var(--nk-card);
  box-shadow: var(--nk-card-shadow);
}
.perm-head,
.perm-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 48px minmax(0, 1fr);
}
.perm-head {
  padding: 10px 0;
  border-bottom: 1px solid var(--nk-line);
  background: var(--nk-surface-2);
}
.perm-head__cell {
  display: flex;
  gap: var(--nk-s-3);
  justify-content: space-between;
  padding: 0 var(--nk-s-4);
  font-size: var(--nk-fs-sm);
}
.perm-none {
  display: grid;
  gap: var(--nk-s-1);
  padding: var(--nk-s-3) var(--nk-s-4);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.perm-none p {
  margin: 0;
}
.perm-run {
  display: flex;
  justify-content: flex-end;
}
.perm-tier {
  display: flex;
  gap: 6px;
  align-items: center;
  padding: 10px var(--nk-s-4) 6px;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.perm-tier__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--perm-tier-color);
}
.perm-folded {
  display: block;
  width: 100%;
  padding: var(--nk-s-2) var(--nk-s-4) var(--nk-s-3);
  border: 0;
  background: transparent;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  text-align: left;
  cursor: pointer;
  transition: background-color var(--nk-t-base) var(--nk-ease), color var(--nk-t-base) var(--nk-ease);
}
.perm-folded:hover {
  background: var(--nk-primary-soft);
  color: var(--nk-ink);
}
/* The tier colour stays on the tier title and the bar on the left only. */
.perm-row {
  border-left: 3px solid var(--perm-tier-color);
  border-top: 1px solid var(--nk-line);
}
.perm-cell {
  display: grid;
  gap: var(--nk-s-1);
  align-content: start;
  min-width: 0;
  padding: var(--nk-s-3) var(--nk-s-4);
}
.perm-cell--empty {
  color: var(--nk-ink-3);
  font-size: var(--nk-fs-sm);
  background: repeating-linear-gradient(
    135deg,
    transparent 0 8px,
    color-mix(in srgb, var(--nk-ink-3) 6%, transparent) 8px 16px
  );
}
.perm-cell__title {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.perm-cell__switch,
.perm-cell__buttons {
  margin-left: auto;
}
.perm-cell__buttons {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.perm-cell__buttons :deep(.el-button + .el-button) {
  margin-left: 0;
}
.perm-tab :deep(.perm-cell__line) {
  margin: 0;
  font-size: var(--nk-fs-sm);
  line-height: 20px;
  color: var(--nk-ink-2);
}
.perm-tab :deep(.perm-cell__note) {
  color: var(--nk-ink-3);
}
.perm-cell__warn {
  margin: 0;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
}
/* Keeps its place without being seen or read out. */
.perm-tab :deep(.perm-hidden) {
  visibility: hidden;
}
.perm-cell__scan {
  display: flex;
  gap: var(--nk-s-2);
  justify-content: space-between;
  font-size: var(--nk-fs-sm);
}
.perm-mark {
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: var(--nk-fs-lg);
  font-weight: 500;
}
.perm-mark[data-mark='='] {
  color: var(--nk-ok);
}
.perm-mark[data-mark='≠'] {
  color: var(--nk-danger);
}
.perm-mark[data-mark='?'] {
  color: var(--nk-ink-3);
}
.perm-tab :deep(.perm-tag) {
  display: inline-block;
  padding: 0 6px;
  border-radius: var(--nk-r-mark);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
  line-height: 20px;
  font-weight: 400;
  vertical-align: top;
}
.perm-tab :deep(.perm-tag--tier) {
  background: var(--perm-tier-tag, var(--nk-surface-sunken));
  color: var(--perm-tier-color, var(--nk-ink-2));
}
.perm-tab :deep(.perm-cell__line .perm-tag) {
  margin-left: 6px;
}
.perm-tab :deep(.perm-muted) {
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
}
.perm-link {
  color: var(--nk-primary-ink);
  white-space: nowrap;
  text-decoration: none;
}
.perm-link:hover {
  text-decoration: underline;
}
.perm-files,
.perm-spots__list,
.perm-dev__locations {
  margin: 0;
  padding: 0;
  list-style: none;
  display: grid;
  gap: var(--nk-s-1);
  font-size: var(--nk-fs-sm);
}
.perm-files li,
.perm-spots__list li {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  align-items: center;
}
.perm-tab :deep(.perm-select-wrap) {
  position: relative;
  display: inline-flex;
  align-items: center;
}
.perm-tab :deep(.perm-select-wrap::after) {
  content: "";
  position: absolute;
  right: 9px;
  width: 12px;
  height: 12px;
  pointer-events: none;
  background: var(--nk-ink-2);
  mask: var(--nk-caret-mask) center / contain no-repeat;
}
.perm-tab :deep(.perm-condition.is-off .perm-select-wrap::after) {
  opacity: 0.45;
}
.perm-tab :deep(.perm-condition select) {
  appearance: none;
  -webkit-appearance: none;
  box-sizing: border-box;
  height: 28px;
  padding: 0 26px 0 10px;
  border: var(--nk-stroke) solid var(--nk-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-solid);
  color: var(--nk-ink);
  font: var(--nk-fw-text) var(--nk-fs-sm) / 1 var(--nk-font);
  letter-spacing: calc(var(--nk-ls, 1) * .04em);
  cursor: pointer;
  transition: border-color var(--nk-t-base) var(--nk-ease), box-shadow var(--nk-t-base) var(--nk-ease);
}
.perm-tab :deep(.perm-condition select:not(:disabled):hover),
.perm-tab :deep(.perm-condition select:not(:disabled):focus-visible) {
  border-color: var(--nk-primary);
  box-shadow: var(--nk-hover-ring), 0 0 0 4px var(--nk-primary-soft);
  outline: none;
}
.perm-tab :deep(.perm-condition) {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  align-items: center;
  width: fit-content;
  margin-top: var(--nk-s-1);
  padding: var(--nk-s-1) 10px;
  border-radius: var(--nk-r-row);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.perm-tab :deep(.perm-condition.is-off) {
  color: var(--nk-ink-3);
}
.perm-tab :deep(.perm-condition select:disabled) {
  color: var(--nk-ink-3);
  background: var(--nk-surface-2);
  border-color: var(--nk-line);
  opacity: 0.65;
  cursor: not-allowed;
}
.perm-tab :deep(.perm-facts) {
  display: grid;
  gap: var(--nk-s-1);
}
.perm-foot {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: var(--nk-s-4);
  padding: var(--nk-s-3) var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
}
.perm-safe {
  margin: 0;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.perm-spots {
  display: grid;
  gap: 6px;
  padding: 10px var(--nk-s-4);
  border: 1px solid var(--nk-card-edge);
  border-left: 3px solid var(--nk-warn);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-card);
}
.perm-spots__title {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  align-items: baseline;
}
.perm-spots__heading {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--nk-warn);
}
.perm-spots__icon {
  color: var(--nk-warn);
  flex-shrink: 0;
}
.perm-dev {
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-card);
  box-shadow: var(--nk-card-shadow);
}
.perm-dev summary {
  padding: 10px var(--nk-s-4);
  cursor: pointer;
  color: var(--nk-ink);
}
.perm-dev__body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: var(--nk-s-4);
  padding: 0 var(--nk-s-4) var(--nk-s-3);
}
.perm-dev__table-wrap {
  min-width: 0;
  overflow-x: auto;
}
.perm-dev__side {
  min-width: 0;
}
.perm-dev__table {
  width: 100%;
  table-layout: auto;
  border-collapse: collapse;
  font-size: var(--nk-fs-sm);
  overflow-wrap: anywhere;
}
.perm-dev__table th,
.perm-dev__table td {
  padding: 6px var(--nk-s-2);
  border: 1px solid var(--nk-line);
  text-align: left;
  vertical-align: top;
}
.perm-dev__toml {
  margin: 0 0 var(--nk-s-2);
  padding: 10px;
  border: 1px solid var(--nk-line);
  border-radius: var(--nk-r-row);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  white-space: pre-wrap;
  word-break: break-all;
}
.perm-dev__footer {
  grid-column: 1 / -1;
  margin: 0;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
}
@media (max-width: 1100px) {
  .perm-head,
  .perm-row {
    grid-template-columns: minmax(0, 1fr);
  }
  .perm-mark {
    justify-content: flex-start;
    padding: 0 var(--nk-s-4);
  }
  .perm-foot,
  .perm-dev__body {
    grid-template-columns: minmax(0, 1fr);
  }
}
@media (prefers-reduced-motion: reduce) {
  .perm-folded,
  .perm-tab :deep(.perm-condition select) {
    transition: none;
  }
}
</style>
