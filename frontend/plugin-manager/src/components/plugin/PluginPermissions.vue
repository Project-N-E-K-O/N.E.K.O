<template>
  <!-- What a plugin may touch: one row per permission, its answer at the right. How the plugin's own
       declaration compares with what a scan of its code found, and what developers look at, are
       folded at the end. -->
  <div class="perm-tab perm-palette">
    <PluginLegacyConsentBanner :plugin-id="pluginId" @changed="load()" />
    <div v-if="loading && !panel" class="perm-tab__state">{{ t('pluginConsent.tab.loading') }}</div>
    <div v-else-if="!panel" class="perm-tab__state">
      {{ t('pluginConsent.tab.loadFailed') }}
      <el-button size="small" @click="load()">{{ t('pluginConsent.tab.retry') }}</el-button>
    </div>
    <template v-else>
      <p class="perm-lead">{{ d('permissions.lead') }}</p>
      <p v-if="!noPermission" class="perm-summary" data-test="summary">
        <span>
          {{ t('pluginConsent.tab.summary.granted') }}
          <span class="perm-summary__count">{{ panel.counts.granted }} / {{ panel.counts.total }}</span>
          <template v-if="panel.counts.undecided">
            · {{ t('pluginConsent.tab.summary.undecided', { n: panel.counts.undecided }) }}
          </template>
          <template v-if="panel.counts.undeclared_found">
            · {{ t('pluginConsent.tab.summary.undeclared', { n: panel.counts.undeclared_found }) }}
          </template>
        </span>
        <span v-if="isIncomplete" class="perm-tag" data-test="incomplete">
          {{ t('pluginConsent.tab.notices.incomplete') }}
        </span>
        <button v-if="nextDialog" type="button" class="perm-link" data-test="decide-items" @click="openDialog(nextDialog)">
          {{ t('pluginConsent.dialogs.decideItems') }}
        </button>
      </p>

      <p v-for="notice in notices" :key="notice.key" class="perm-notice" :data-test="notice.key">
        <span>{{ notice.text }}</span>
        <button v-if="notice.rescan" type="button" class="perm-link" :disabled="rescanning" data-test="rescan" @click="rescan">
          {{ t('pluginConsent.retry') }}
        </button>
      </p>

      <div v-if="noPermission" class="perm-none" data-test="no-permission">
        <p>{{ t('pluginConsent.tab.noPermission') }}</p>
        <!-- The sentence above leaves out files the scan does not read: said here, not only in the developer details. -->
        <p v-if="panel.blind_spots.not_analyzed_files" class="perm-muted" data-test="no-permission-not-analyzed">
          {{ t('pluginConsent.tab.blindSpots.notAnalyzed', { n: panel.blind_spots.not_analyzed_files }) }}
        </p>
      </div>

      <div v-else class="perm-list">
        <template v-for="section in sections" :key="section.tier">
          <p v-if="section.rows.length" class="perm-tier" :data-tier="section.tier" :data-test="`tier-${section.tier}`">
            <span class="perm-tier__dot" aria-hidden="true" />
            {{ t(`pluginConsent.tab.tiers.${section.tier}`) }} ·
            {{ t('pluginConsent.tab.tierCount', { n: section.rows.length }) }}
          </p>
          <button
            v-if="section.collapsed && !openTiers.has(section.tier)"
            type="button"
            class="perm-folded"
            :data-test="`folded-${section.tier}`"
            @click="openTiers.add(section.tier)"
          >
            <span>{{ t('pluginConsent.tab.tierFolded', { names: foldedNames(section.rows), n: section.rows.length }) }}</span>
            <NekoIcon :icon="iconChevDown" class="perm-folded__icon" />
          </button>
          <div
            v-for="row in section.collapsed && !openTiers.has(section.tier) ? [] : section.rows"
            :key="row.permission"
            class="perm-line"
            :data-state="row.state"
            :data-test="`row-${row.permission}`"
          >
            <div class="perm-line__main">
              <p class="perm-line__name">
                <span>{{ label(row.permission) }}</span>
                <span v-if="row.legacy_any" class="perm-tag" data-test="legacy">
                  {{ t('pluginConsent.tab.legacyAny') }}
                </span>
                <span v-if="enforcementTag(row)" class="perm-tag">
                  {{ t(`pluginConsent.tab.${enforcementTag(row)}`) }}
                </span>
              </p>
              <p class="perm-cell__line">
                {{ whyText(row) }}
                <span v-if="leftDeclared(row) && row.declared!.hosts.length">
                  {{ t('pluginConsent.tab.hosts', { hosts: row.declared!.hosts.join(', ') }) }}
                </span>
              </p>
              <RowFacts :row="row" />
            </div>
            <div class="perm-line__ctl">
              <!-- "When it may": only once the item is allowed; until then it keeps its place unseen,
                   so allowing moves nothing. -->
              <span
                v-if="hasConditionLine(row)"
                class="perm-when"
                :class="{ 'perm-hidden': !conditionEditable(row) }"
                :aria-hidden="conditionEditable(row) ? undefined : 'true'"
                :data-test="conditionEditable(row) ? `condition-${row.permission}` : `condition-off-${row.permission}`"
              >
                <el-select
                  class="perm-select perm-select--when select-fit"
                  :style="whenFit"
                  :model-value="row.condition ?? 'in_use'"
                  :disabled="!conditionEditable(row) || busy !== null"
                  :aria-label="`${label(row.permission)} · ${t('pluginConsent.tab.condition.label')}`"
                  :data-test="`condition-select-${row.permission}`"
                  @change="(value: PermissionCondition) => decide(row, 'granted', value)"
                >
                  <!-- "While in use" is what the plugin reports; only "any time" is ever locked: narrowing to
                       "while in use" stays possible. -->
                  <el-option value="in_use" :label="t('pluginConsent.tab.condition.in_use')">
                    <span class="perm-option">
                      <span>{{ t('pluginConsent.tab.condition.in_use') }}</span>
                      <small :data-test="`self-reported-${row.permission}`">{{ t('pluginConsent.tab.condition.selfReported') }}</small>
                    </span>
                  </el-option>
                  <el-option value="anytime" :label="t('pluginConsent.tab.condition.anytime')" :disabled="lockOf(row) !== null">
                    <span class="perm-option">
                      <span>{{ t('pluginConsent.tab.condition.anytime') }}</span>
                      <small v-if="lockOf(row)" :data-test="`condition-lock-${row.permission}`">{{ t(`pluginConsent.tab.condition.lock.${lockOf(row)}`) }}</small>
                    </span>
                  </el-option>
                </el-select>
              </span>
              <el-select
                class="perm-select perm-select--state select-fit"
                :style="stateFit"
                :class="`perm-select--${row.state}`"
                :model-value="row.state"
                :disabled="busy !== null"
                :aria-label="label(row.permission)"
                :data-test="`state-${row.permission}`"
                @change="(value: PermissionState) => setState(row, value)"
              >
                <el-option value="granted" :label="t('pluginConsent.tab.allow')" />
                <!-- Disclosure only: it cannot be refused, but an approval can be taken back. -->
                <el-option v-if="refusable(row)" value="denied" :label="t('pluginConsent.tab.refuse')" />
                <el-option value="undecided" :label="t('pluginConsent.tab.undecided')" />
              </el-select>
            </div>
          </div>
        </template>
      </div>
      <p class="perm-safe">{{ t('pluginConsent.tab.safe') }}</p>

      <div class="perm-folds">
        <FoldRow v-if="!noPermission" v-model:open="reconcileOpen" :title="d('permissions.reconcile')" :hint="d('permissions.reconcileHint')" head-test="reconcile-head">
          <div class="perm-table" data-test="reconcile">
            <div class="perm-head">
              <strong class="perm-head__cell">{{ t('pluginConsent.tab.declaredHeader') }}</strong>
              <span class="perm-head__mark" />
              <span class="perm-head__cell">
                <strong>{{ t('pluginConsent.tab.scannedHeader') }}</strong>
                <button type="button" class="perm-link" data-test="expand-all" @click="toggleAll">
                  {{ allExpanded ? t('pluginConsent.tab.collapseAll') : t('pluginConsent.tab.expandAll') }}
                </button>
              </span>
            </div>
            <div
              v-for="row in sections.flatMap((section) => section.rows)"
              :key="row.permission"
              class="perm-row"
              :data-reconcile="row.reconcile ?? 'unknown'"
              :data-test="`reconcile-${row.permission}`"
            >
              <!-- Left: what the plugin declares -->
              <div v-if="leftDeclared(row)" class="perm-cell">
                <p class="perm-cell__title">
                  <span>{{ label(row.permission) }}</span>
                  <span class="perm-tag">{{ t(`pluginConsent.tab.level.${row.declared!.level}`) }}</span>
                </p>
                <p class="perm-cell__line">{{ whyText(row) }}</p>
              </div>
              <div v-else class="perm-cell perm-cell--empty" data-test="left-empty">
                {{ panel.manifest === 'unavailable' ? t('pluginConsent.tab.manifestUnavailableCell') : t('pluginConsent.tab.notDeclared') }}
              </div>

              <div class="perm-mark" :data-mark="reconcileMark(row)">{{ reconcileMark(row) }}</div>

              <!-- Right: what the scan found -->
              <div v-if="row.scan || !leftDeclared(row)" class="perm-cell">
                <p v-if="!leftDeclared(row)" class="perm-cell__title">{{ label(row.permission) }}</p>
                <p class="perm-cell__scan">
                  <span v-if="row.scan" data-test="scan-found">
                    {{ t('pluginConsent.tab.foundByScan') }}
                    <template v-if="row.scan.possible_only">{{ t('pluginConsent.tab.scanPossible') }}</template>
                  </span>
                  <span v-else class="perm-muted">{{ scanEmptyText(row) }}</span>
                  <button v-if="row.scan" type="button" class="perm-link" :data-test="`expand-${row.permission}`" @click="toggleRow(row.permission)">
                    {{ expanded.has(row.permission) ? t('pluginConsent.tab.collapse') : t('pluginConsent.tab.expand') }}
                  </button>
                </p>
                <ul v-if="row.scan && expanded.has(row.permission)" class="perm-files" data-test="scan-files">
                  <li v-for="file in scanFiles(panel, row.permission)" :key="file.file">
                    <code>{{ file.file }}</code>
                    <span>{{ t('pluginConsent.tab.scanFileSites', { n: file.sites }) }}</span>
                    <code v-if="file.methods.length" class="perm-muted">{{ file.methods.join(' / ') }}</code>
                  </li>
                </ul>
              </div>
              <div v-else class="perm-cell perm-cell--empty" data-test="right-empty">
                {{ scanEmptyText(row) }}
              </div>
            </div>
          </div>
        </FoldRow>

        <FoldRow v-if="showSpots" :title="t('pluginConsent.tab.blindSpots.title', { n: spotFiles.length })" :hint="t('pluginConsent.tab.blindSpots.subtitle')" data-test="blind-spots">
          <ul class="perm-files">
            <li v-for="spot in spotFiles" :key="spot.file!">
              <code>{{ spot.file }}</code>
              <span>{{ spotText(spot.types) }}</span>
              <span v-if="spot.high_risk" class="perm-tag perm-tag--tier" data-tier="high">{{ t('pluginConsent.tab.tiers.high') }}</span>
            </li>
          </ul>
        </FoldRow>

        <FoldRow :title="t('pluginConsent.tab.developer.title')" data-test="developer">
          <PermissionDeveloper :panel="panel" :scan="scan" :no-permission="noPermission" />
        </FoldRow>
      </div>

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
  </div>
</template>

<script setup lang="ts">
import { computed, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import type { PropType } from 'vue'
import { selectFit } from '@/utils/selectFit'
import { useI18n } from 'vue-i18n'
import { hasConsentWord, messageKeyReady } from '@/i18n'
import { ElMessage } from 'element-plus'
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
  type PermissionState,
} from '@/api/pluginPermissions'
import { usePluginStore } from '@/stores/plugin'
import { getPluginScan, rescanPlugin, type PluginScanRecord } from '@/api/pluginScan'
import { usePermissionStartDialog } from '@/stores/permissionStartDialog'
import { iconChevDown, iconChevRight } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import FoldRow from '@/components/console/FoldRow.vue'
import { usePluginDetailWords } from './detail/words'
import PermissionDeveloper from './PermissionDeveloper.vue'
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
const { d } = usePluginDetailWords()
const store = usePluginStore()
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
const reconcileOpen = ref(false)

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
/** What the two selects of a row may say: they keep room for the longest, so every row's stand in one column. */
const stateFit = computed(() => selectFit(['allow', 'refuse', 'undecided'].map((key) => t(`pluginConsent.tab.${key}`))))
const whenFit = computed(() => selectFit(['in_use', 'anytime'].map((key) => t(`pluginConsent.tab.condition.${key}`))))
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

/** Only when the scan found files it cannot see into; "nothing hard to see" is not shown. */
const showSpots = computed(() => spotFiles.value.length > 0)

function toggleRow(permission: string) {
  if (expanded.has(permission)) expanded.delete(permission)
  else expanded.add(permission)
}
function toggleAll() {
  const open = !allExpanded.value
  for (const row of scannedRows.value) {
    if (open) {
      expanded.add(row.permission)
    } else {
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
/** The three answers; "undecided" takes an earlier one back. */
function setState(row: PanelRow, state: PermissionState) {
  if (state === row.state) return
  if (state === 'undecided') return save(row, () => clearPermission(props.pluginId, row.permission))
  return decide(row, state)
}
function lockOf(row: PanelRow) {
  return conditionLock(row, panel.value!.manifest)
}
/** The line under a permission's name: the plugin's own reason, or that it gives none. */
function whyText(row: PanelRow) {
  if (leftDeclared(row)) {
    return row.declared!.reason
      ? t('pluginConsent.tab.pluginSays', { reason: row.declared!.reason })
      : t('pluginConsent.tab.noReason')
  }
  return t(panel.value!.manifest === 'unavailable' ? 'pluginConsent.tab.manifestUnavailableCell' : 'pluginConsent.tab.undeclaredWarning')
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
    text ? `${text} ` : '',
    usage.kind === 'last' && usage.blocked
      ? h('span', { class: 'perm-tag', 'data-test': hidden ? undefined : 'would-block' }, t('pluginConsent.tab.wouldBlock'))
      : null,
    unused && usage.kind === 'last' && usage.blocked ? ' ' : '',
    unused ? h('span', { class: 'perm-tag', 'data-test': hidden ? undefined : 'unused30d' }, t('pluginConsent.tab.unused30d')) : null,
  ])
}

function firstUseNode(row: PanelRow, uses: FirstUse, hidden: boolean) {
  return h('p', lineAttrs(hidden ? `first-use-slot-${row.permission}` : `first-use-${row.permission}`, hidden), [
    t(uses.atLeast ? 'pluginConsent.tab.firstUseAtLeast' : 'pluginConsent.tab.firstUse', { n: uses.count }),
    ' ',
    h('span', { class: 'perm-tag', 'data-test': hidden ? undefined : 'would-block' }, t('pluginConsent.tab.wouldBlock')),
    ' ',
    hidden
      ? h('span', { class: 'perm-link' }, decideWords())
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
          decideWords(),
        ),
  ])
}

/** "Decide…" and the arrow into the dialog. */
function decideWords() {
  return [t('pluginConsent.dialogs.decideItems'), h(NekoIcon, { icon: iconChevRight, class: 'perm-link__icon' })]
}

/** Last use, uses while undecided and notes under a row. */
const RowFacts = defineComponent({
  props: { row: { type: Object as PropType<PanelRow>, required: true } },
  setup(factProps) {
    return () => {
      const row = factProps.row
      const p = panel.value!
      const children = []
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
.perm-tab { min-width: 0; color: var(--nk-ink); }
.perm-tab code { font-family: var(--nk-font-mono); letter-spacing: 0; }
.perm-tab p { margin: 0; }
.perm-tab > .legacy-consent { margin-top: var(--nk-s-3); }
.perm-tab__state { display: flex; align-items: center; gap: var(--nk-s-3); margin-top: var(--nk-s-4); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.perm-tab .perm-lead { margin-top: 6px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.perm-tab .perm-summary { display: flex; align-items: center; flex-wrap: wrap; gap: 6px var(--nk-s-3); margin-top: var(--nk-s-4); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.perm-summary__count { font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; }
.perm-tab .perm-notice { display: flex; align-items: center; flex-wrap: wrap; gap: 6px var(--nk-s-3); margin-top: var(--nk-s-2); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.perm-notice::before { content: ""; flex: none; width: 8px; height: 8px; border-radius: 50%; background: var(--nk-dot-warn); }
.perm-none { display: grid; gap: var(--nk-s-1); margin-top: var(--nk-s-3); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }

/* ── One row per permission ── */
.perm-list { margin-top: var(--nk-s-2); container: perm-list / inline-size; }
.perm-tab .perm-tier { display: flex; align-items: center; gap: 8px; padding: var(--nk-s-4) 0 0; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.perm-tier__dot { width: 8px; height: 8px; border-radius: 50%; background: var(--perm-tier-color); }
.perm-line { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 4px var(--nk-s-5); align-items: start; padding: 14px 0; }
.perm-line + .perm-line { border-top: 1px solid var(--nk-line); }
.perm-line__main { min-width: 0; display: grid; gap: 3px; }
.perm-tab .perm-line__name { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; min-height: 32px; font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.perm-line__ctl { display: flex; align-items: center; gap: var(--nk-s-1); }
.perm-folded {
  display: flex; align-items: center; gap: var(--nk-s-2); width: 100%; padding: 14px 0; border: 0; background: none; cursor: pointer; text-align: left;
  color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); transition: color var(--nk-t-base) var(--nk-ease);
}
.perm-folded:hover { color: var(--nk-ink); }
.perm-folded__icon { width: 14px; height: 14px; }
.perm-folded:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 2px; border-radius: var(--nk-r-row); }

/* Quiet selects: no frame until pointed at or open. */
.perm-select { min-width: 108px; }
.perm-select--when { min-width: 148px; }
.perm-select :deep(.el-select__wrapper) { box-shadow: none; background: transparent; }
.perm-select :deep(.el-select__wrapper:hover),
.perm-select :deep(.el-select__wrapper.is-focused) { box-shadow: 0 0 0 var(--nk-stroke, 1px) var(--nk-primary) inset; background: var(--nk-surface-solid); }
.perm-select--denied :deep(.el-select__selected-item) { color: var(--nk-danger); }
.perm-select--undecided :deep(.el-select__selected-item) { color: var(--nk-warn); }
.perm-select--when :deep(.el-select__selected-item) { color: var(--nk-ink-2); }
.perm-option { display: flex; align-items: baseline; justify-content: space-between; gap: var(--nk-s-5); }
.perm-option small { color: var(--nk-ink-3); font-size: var(--nk-fs-xs); }

.perm-tab :deep(.perm-cell__line) { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.perm-tab :deep(.perm-cell__note) { color: var(--nk-ink-3); }
.perm-tab :deep(.perm-facts) { display: grid; gap: 2px; }
.perm-tab :deep(.perm-facts .perm-cell__line) { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); line-height: 20px; }
/* Keeps its place without being seen or read out. */
.perm-tab :deep(.perm-hidden) { visibility: hidden; }
.perm-tab :deep(.perm-tag) { display: inline-block; padding: 0 6px; border-radius: var(--nk-r-mark); background: var(--nk-surface-sunken); color: var(--nk-ink-2); font: 400 var(--nk-fs-xs) / 20px var(--nk-font); letter-spacing: var(--nk-type-note-track); vertical-align: top; }
.perm-tab :deep(.perm-tag--tier) { background: var(--perm-tier-tag, var(--nk-surface-sunken)); color: var(--perm-tier-color, var(--nk-ink-2)); }
.perm-tab :deep(.perm-muted) { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.perm-tab :deep(.perm-link) {
  padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: inherit; font-weight: 500; letter-spacing: inherit; white-space: nowrap;
  text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px;
}
.perm-tab :deep(.perm-link:hover) { text-decoration-color: currentColor; }
.perm-tab :deep(.perm-link__icon) { display: inline-block; width: 12px; height: 12px; margin-inline-start: 2px; vertical-align: middle; }
.perm-tab :deep(.perm-link:disabled) { cursor: default; opacity: .6; }
.perm-tab .perm-safe { padding-top: var(--nk-s-2); color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }

/* ── Folded at the end ── */
.perm-folds { margin-top: var(--nk-s-5); border-top: 1px solid var(--nk-line); }
.perm-head, .perm-row { display: grid; grid-template-columns: minmax(0, 1fr) 40px minmax(0, 1fr); gap: 0 var(--nk-s-2); }
.perm-head { padding-bottom: 8px; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.perm-head strong { font-weight: 500; }
.perm-head__cell { display: flex; align-items: baseline; justify-content: space-between; gap: var(--nk-s-3); }
.perm-row { padding: 12px 0; border-top: 1px solid var(--nk-line); }
.perm-cell { display: grid; gap: 3px; align-content: start; min-width: 0; }
.perm-cell--empty { color: var(--nk-ink-3); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.perm-tab .perm-cell__title { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; font: var(--nk-type-hint); font-weight: 500; letter-spacing: var(--nk-type-hint-track); color: var(--nk-ink); }
.perm-tab .perm-cell__scan { display: flex; justify-content: space-between; gap: var(--nk-s-2); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.perm-mark { display: grid; place-items: start center; color: var(--nk-ink-3); font-size: var(--nk-fs-md); font-weight: 500; }
.perm-mark[data-mark='='] { color: var(--nk-ok); }
.perm-mark[data-mark='≠'] { color: var(--nk-danger); }
.perm-files { display: grid; gap: 6px; margin: 0; padding: 0; list-style: none; color: var(--nk-ink-2); font-size: var(--nk-fs-sm); }
.perm-files li { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-2); overflow-wrap: anywhere; }

@media (max-width: 760px) {
  .perm-line { grid-template-columns: minmax(0, 1fr); }
  .perm-line__ctl { margin-inline-start: -12px; flex-flow: row-reverse wrap; justify-content: flex-end; }
  .perm-head { display: none; }
  .perm-row { grid-template-columns: minmax(0, 1fr); gap: 6px; }
  .perm-mark { place-items: start; }
}
/* Outside Chinese the two selects are wider: they go under the words while the list still has a page beside it. */
@container perm-list (max-width: 600px) {
  .perm-line:not(:lang(zh)) { grid-template-columns: minmax(0, 1fr); }
  .perm-line:not(:lang(zh)) .perm-line__ctl { margin-inline-start: -12px; flex-flow: row-reverse wrap; justify-content: flex-end; }
}
@media (prefers-reduced-motion: reduce) { .perm-folded { transition: none; } }
</style>
