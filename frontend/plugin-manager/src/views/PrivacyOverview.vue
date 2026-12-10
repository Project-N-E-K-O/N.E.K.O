<template>
  <div class="privacy-page perm-palette">
    <section class="privacy-card privacy-overview" data-test="overview">
      <header v-if="!embedded" class="privacy-head">
        <h1>
          <span class="nk-capbox">{{ t('pluginConsent.privacy.title') }}</span>
        </h1>
      </header>
      <p v-if="!embedded" class="privacy-subtitle">{{ t('pluginConsent.privacy.subtitle') }}</p>

      <div v-if="loading && !overview" class="privacy-state">{{ t('pluginConsent.privacy.loading') }}</div>
      <div v-else-if="!overview" class="privacy-state" data-test="overview-failed">
        {{ t('pluginConsent.privacy.loadFailed') }}
        <el-button size="small" @click="load()">{{ t('pluginConsent.tab.retry') }}</el-button>
      </div>
      <template v-else>
        <p v-if="overview.checks_disabled" class="privacy-notice privacy-notice--alert" data-test="checks-disabled">
          {{ t('pluginConsent.privacy.checksDisabled') }}
        </p>
        <p v-if="overview.incomplete.length" class="privacy-notice" data-test="incomplete">
          {{ t('pluginConsent.privacy.incomplete', { n: overview.incomplete.length }) }}
        </p>

        <div v-if="pending.length" class="privacy-pending" data-test="pending">
          <span>
            {{ t('pluginConsent.privacy.pending.label') }}
            <template v-for="(part, index) in pending" :key="part.key">
              <template v-if="index">{{ t('pluginConsent.privacy.pending.separator') }}</template>
              <span :data-test="`pending-${part.key}`">{{ t(`pluginConsent.privacy.pending.${part.key}`, { n: part.n }) }}</span>
            </template>
          </span>
          <router-link class="privacy-link" to="/plugins" data-test="pending-go">
            {{ t('pluginConsent.privacy.pending.go') }} ›
          </router-link>
        </div>

        <div v-for="section in sections" :key="section.tier" class="privacy-section" :data-tier="section.tier">
          <button
            v-if="section.collapsed"
            class="privacy-tier privacy-tier--toggle"
            type="button"
            :aria-expanded="isOpen(section)"
            :data-test="`tier-${section.tier}`"
            @click="toggleTier(section.tier)"
          >
            <span class="privacy-tier__dot" />
            {{ t(`pluginConsent.tab.tiers.${section.tier}`) }} · {{ t('pluginConsent.tab.tierCount', { n: section.groups.length }) }}
            <span aria-hidden="true">{{ isOpen(section) ? '▴' : '▾' }}</span>
          </button>
          <div v-else class="privacy-tier" :data-test="`tier-${section.tier}`">
            <span class="privacy-tier__dot" />
            {{ t(`pluginConsent.tab.tiers.${section.tier}`) }}
          </div>
          <template v-if="isOpen(section)">
            <button
              v-for="group in section.groups"
              :key="group.group"
              type="button"
              class="privacy-row"
              :class="{ 'is-selected': group.group === selected }"
              :aria-pressed="group.group === selected"
              :data-test="`group-${group.group}`"
              @click="select(group.group)"
            >
              <span class="privacy-row__name">
                <strong>{{ groupName(group.group) }}</strong>
                <span v-if="group.partial_block" class="perm-tag" data-test="partial-block">
                  {{ t('pluginConsent.tab.partialBlock') }}
                </span>
              </span>
              <span class="privacy-row__count">{{ countText(group) }}</span>
              <span class="privacy-row__latest">{{ latestText(group) }}</span>
              <span class="privacy-row__chevron" aria-hidden="true">›</span>
            </button>
          </template>
        </div>

        <p v-for="combo in overview.combos" :key="combo.plugin_id" class="privacy-combo" data-test="combo">
          {{
            t('pluginConsent.privacy.combo', {
              plugin: nameOf(combo.plugin_id),
              reads: combo.reads.map(readName).join(t('pluginConsent.tab.listSeparator')),
              sends: combo.sends.map(label).join(t('pluginConsent.tab.listSeparator')),
            })
          }}
        </p>
      </template>
    </section>

    <section v-if="overview && selected" class="privacy-card privacy-detail" :data-tier="selectedTier" aria-live="polite" data-test="detail">
      <header class="privacy-head privacy-head--detail">
        <h2>{{ groupName(selected) }}</h2>
        <span v-if="selectedTier" class="perm-tag perm-tag--tier" data-test="detail-tier">{{ t(`pluginConsent.tab.tiers.${selectedTier}`) }}</span>
        <span v-if="selectedPartial" class="perm-tag" data-test="detail-partial-block">
          {{ t('pluginConsent.tab.partialBlock') }}
        </span>
      </header>
      <p v-if="PERSONAL_GROUPS.has(selected)" class="privacy-subtitle" data-test="personal-note">
        {{ t('pluginConsent.privacy.detail.personalNote') }}
      </p>

      <div v-if="detailLoading && !detail" class="privacy-state">{{ t('pluginConsent.privacy.detail.loading') }}</div>
      <div v-else-if="!detail" class="privacy-state" data-test="detail-failed">
        {{ t('pluginConsent.privacy.detail.loadFailed') }}
        <el-button size="small" @click="loadDetail(selected)">{{ t('pluginConsent.tab.retry') }}</el-button>
      </div>
      <template v-else>
        <p v-if="!lines.length" class="privacy-empty" data-test="detail-empty">{{ t('pluginConsent.privacy.detail.empty') }}</p>
        <div v-for="line in lines" :key="line.key" class="privacy-plugin" :data-test="`plugin-${line.pluginId}-${line.permission}`">
          <div class="privacy-plugin__name">
            <strong>{{ line.name }}</strong>
            <span v-if="multiPermission" class="perm-muted">{{ label(line.permission) }}</span>
          </div>
          <div class="privacy-plugin__condition">
            <span v-if="line.legacyAny" class="perm-tag" data-test="legacy">{{ t('pluginConsent.tab.legacyAny') }}</span>
            <span v-else-if="line.condition" data-test="condition">{{ t(`pluginConsent.tab.condition.${line.condition}`) }}</span>
            <span v-else class="perm-muted">—</span>
          </div>
          <div class="privacy-plugin__usage">
            <span v-if="!line.installed" class="perm-tag" data-test="uninstalled">{{ t('pluginConsent.privacy.detail.uninstalled') }}</span>
            <span v-if="line.state === 'undecided'" class="perm-tag" data-test="undecided">{{ t('pluginConsent.tab.undecided') }}</span>
            <span v-if="line.noPermission" data-test="no-permission">{{ t('pluginConsent.privacy.detail.noPermission') }}</span>
            <span v-if="usageText(line)" data-test="usage">{{ usageText(line) }}</span>
            <span v-if="line.usage?.kind === 'last' && line.usage.blocked" class="perm-tag" data-test="usage-would-block">
              {{ t('pluginConsent.tab.wouldBlock') }}
            </span>
            <span v-if="line.suggestOff" class="perm-tag privacy-suggest" data-test="suggest-off">{{ t('pluginConsent.privacy.detail.suggestOff') }}</span>
            <span v-if="enforcementTag({ enforced: line.enforced, usage_tracked: line.usageTracked })" class="perm-tag" data-test="enforcement">
              {{ t(`pluginConsent.tab.${enforcementTag({ enforced: line.enforced, usage_tracked: line.usageTracked })}`) }}
            </span>
          </div>
          <div class="privacy-plugin__switch">
            <el-switch
              v-if="line.switchable"
              :model-value="line.state === 'granted'"
              :loading="busy === line.key"
              :disabled="busy !== null"
              :aria-label="`${line.name} ${label(line.permission)}`"
              :data-test="`switch-${line.pluginId}-${line.permission}`"
              @update:model-value="(on: string | number | boolean) => toggle(line, Boolean(on))"
            />
          </div>
        </div>

        <div class="privacy-recent" data-test="recent">
          <div class="privacy-recent__head">
            <h3>{{ t('pluginConsent.privacy.recent.title') }}</h3>
            <label class="privacy-recent__filter nk-check">
              <input
                v-model="onlyWouldBlock"
                type="checkbox"
                data-test="only-would-block"
                @change="handleFilterCheckboxChange"
              />
              <i class="nk-pawmark" aria-hidden="true" />
              <span class="nk-capbox">{{ t('pluginConsent.privacy.recent.onlyWouldBlock') }}</span>
            </label>
          </div>
          <p v-if="!recent.length" class="privacy-empty" data-test="recent-empty">{{ recentEmptyText }}</p>
          <div
            v-for="run in recent"
            :key="run.key"
            class="privacy-use"
            :data-count="run.count"
            data-test="recent-use"
          >
            <span class="privacy-use__time" data-test="recent-time">{{ formatRunTime(run, t) }}</span>
            <span class="privacy-use__text">
              {{ useText(run) }}
              <span v-if="run.wouldBlock" class="perm-tag" data-test="recent-would-block">{{ t('pluginConsent.tab.wouldBlock') }}</span>
            </span>
          </div>
          <p class="privacy-footer">{{ t('pluginConsent.privacy.recent.footer') }}</p>
        </div>
      </template>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useConsoleEmbedded } from '@/components/layout/consoleNav'
import { hasConsentWord, messageKeyReady } from '@/i18n'
import { ElMessage } from 'element-plus'
import { nkFlash, nkFlashOff } from '@/motion/nkFlash'
import '@/assets/styles/permissionPalette.css'
import {
  clearPermission,
  decidePermission,
  getPermissionCatalog,
  getPermissionPanel,
  getPrivacyGroup,
  getPrivacyOverview,
  type PermissionCatalog,
  type PrivacyGroupDetail,
  type PrivacyOverview,
  type RiskTier,
} from '@/api/pluginPermissions'
import { usePluginStore } from '@/stores/plugin'
import { capabilityMessageKey } from '@/utils/pluginCapabilities'
import {
  decisionErrorKey,
  enforcementTag,
  formatUseDate,
  formatUseTime,
  validCatalog,
  validPanel,
} from '@/utils/permissionTab'
import {
  ORIGIN_KINDS,
  PERSONAL_GROUPS,
  formatRunTime,
  mergeUses,
  overviewSections,
  pendingParts,
  pluginLines,
  pluginNames,
  recentUses,
  selectedGroup,
  switchRequest,
  validGroupDetail,
  validOverview,
  type OverviewGroup,
  type OverviewSection,
  type PluginLine,
  type UseRun,
} from '@/utils/privacyPage'

const { t } = useI18n()
// Under its entry's head in the console (a tab of it), the page's own heading is left out.
const embedded = useConsoleEmbedded()
const pluginStore = usePluginStore()

const overview = ref<PrivacyOverview | null>(null)
const catalog = ref<PermissionCatalog | null>(null)
const detail = ref<PrivacyGroupDetail | null>(null)
const loading = ref(false)
const detailLoading = ref(false)
const chosen = ref<string | null>(null)
const opened = ref(new Set<RiskTier>())
const onlyWouldBlock = ref(false)
const busy = ref<string | null>(null)
let detailRequest = 0

const selected = computed(() => (overview.value ? selectedGroup(overview.value, chosen.value) : null))
const sections = computed(() => (overview.value ? overviewSections(overview.value) : []))
const pending = computed(() => (overview.value ? pendingParts(overview.value) : []))
const selectedInfo = computed(() => overview.value?.groups.find((group) => group.group === selected.value) ?? null)
const selectedTier = computed(() => selectedInfo.value?.tier ?? null)
const selectedPartial = computed(() => selectedInfo.value?.partial_block ?? false)
const lines = computed(() => (detail.value ? pluginLines(detail.value) : []))
const names = computed(() => pluginNames(detail.value))
// From the catalog, or from the lines themselves when it could not be read.
const multiPermission = computed(
  () => groupPermissions(selected.value).length > 1 || new Set(lines.value.map((line) => line.permission)).size > 1,
)
// Filtered first, then merged: what the filter leaves is merged the same way.
const recent = computed(() => (detail.value ? mergeUses(recentUses(detail.value, onlyWouldBlock.value)) : []))
const recentEmptyText = computed(() => {
  if (onlyWouldBlock.value && detail.value?.recent.length) return t('pluginConsent.privacy.recent.emptyFiltered')
  const since = detail.value?.history.since
  return since
    ? t('pluginConsent.privacy.recent.emptySince', { date: formatUseDate(since) })
    : t('pluginConsent.privacy.recent.empty')
})

async function optional<T>(request: Promise<T>, valid: (value: unknown) => value is T): Promise<T | null> {
  try {
    const value = await request
    return valid(value) ? value : null
  } catch {
    return null
  }
}

let loadRequest = 0
async function load() {
  const request = ++loadRequest
  loading.value = true
  const [next, nextCatalog] = await Promise.all([
    optional(getPrivacyOverview(), validOverview),
    catalog.value ? Promise.resolve(catalog.value) : optional(getPermissionCatalog(), validCatalog),
  ])
  // A later load wins over an answer that comes back late.
  if (request !== loadRequest) return
  loading.value = false
  catalog.value = nextCatalog
  // A failed reload keeps what is shown; only a first load shows the retry.
  if (next || !overview.value) overview.value = next
  // The shown group may be gone: never leave another group's rows under its title.
  if (detail.value && detail.value.group !== selected.value) clearDetail()
  if (selected.value) await loadDetail(selected.value)
}

async function loadDetail(group: string) {
  const request = ++detailRequest
  detailLoading.value = true
  const next = await optional(getPrivacyGroup(group), validGroupDetail)
  // A later choice wins over an answer that comes back late.
  if (request !== detailRequest) return
  detail.value = next && next.group === group ? next : null
  detailLoading.value = false
}

function clearDetail() {
  detail.value = null
  onlyWouldBlock.value = false
}

function handleFilterCheckboxChange(event: Event) {
  const input = event.target as HTMLInputElement | null
  const paw = input?.parentElement?.querySelector('.nk-pawmark')
  if (!input || !paw) return
  if (input.checked) nkFlash(paw)
  else nkFlashOff(paw)
}

function select(group: string) {
  if (group === selected.value) return
  chosen.value = group
  clearDetail()
  void loadDetail(group)
}

function isOpen(section: OverviewSection) {
  return !section.collapsed || opened.value.has(section.tier)
}
function toggleTier(tier: RiskTier) {
  const next = new Set(opened.value)
  if (next.has(tier)) next.delete(tier)
  else next.add(tier)
  opened.value = next
}

function label(permission: string) {
  const key = capabilityMessageKey(permission, 'title')
  return hasConsentWord(key) ? t(key) : permission
}
function groupPermissions(group: string | null): string[] {
  return catalog.value?.privacy_groups.find((item) => item.group === group)?.permissions ?? []
}
/** Personal data has a name of its own; the other groups are their permissions. */
function groupName(group: string) {
  const key = `pluginConsent.privacy.groups.${group}`
  if (hasConsentWord(key)) return t(key)
  const permissions = groupPermissions(group)
  return permissions.length ? permissions.map(label).join(t('pluginConsent.privacy.nameSeparator')) : group
}
function readName(permission: string) {
  const group = catalog.value?.permissions[permission]?.privacy_group
  return group && hasConsentWord(`pluginConsent.privacy.groups.${group}`) ? t(`pluginConsent.privacy.groups.${group}`) : label(permission)
}
function nameOf(pluginId: string) {
  return names.value.get(pluginId)
    ?? pluginStore.pluginSummariesWithStatus.find((plugin) => plugin.id === pluginId)?.name
    ?? pluginId
}
function countText(group: OverviewGroup) {
  if (!group.plugins) return t('pluginConsent.privacy.count.none')
  const key = PERSONAL_GROUPS.has(group.group) ? 'read' : 'use'
  return t(`pluginConsent.privacy.count.${key}`, { n: group.plugins })
}
function latestText(group: OverviewGroup) {
  if (!group.latest) return t('pluginConsent.privacy.latestNone')
  return t('pluginConsent.privacy.latest', { plugin: nameOf(group.latest.plugin_id), time: formatUseTime(group.latest.at, t) })
}
function usageText(line: PluginLine) {
  const parts: string[] = []
  const usage = line.usage
  if (usage?.kind === 'last') {
    parts.push(t('pluginConsent.tab.lastUse', { time: formatUseTime(usage.at, t) }))
  } else if (usage?.kind === 'unused30d') {
    parts.push(t('pluginConsent.tab.unused30d'))
  } else if (usage?.kind === 'unusedSince') {
    parts.push(t('pluginConsent.tab.unusedSince', { date: formatUseDate(usage.since) }))
  }
  if (line.week) {
    const key = line.week.atLeast ? 'weekAtLeast' : 'week'
    parts.push(t(`pluginConsent.privacy.detail.${key}`, { n: line.week.count }))
  }
  return parts.join(' · ')
}
function useText(run: UseRun) {
  const parts = [t('pluginConsent.privacy.recent.use', { plugin: nameOf(run.pluginId), permission: label(run.permission) })]
  if (run.target) parts.push(run.target)
  if (run.originKind && ORIGIN_KINDS.has(run.originKind)) parts.push(t(`pluginConsent.privacy.recent.origin.${run.originKind}`))
  if (run.count > 1) parts.push(t('pluginConsent.privacy.recent.times', { n: run.count }))
  return parts.join(' · ')
}

/** The plugin's permission tab row: granting takes its condition from it. */
async function panelRow(line: PluginLine) {
  const panel = await getPermissionPanel(line.pluginId)
  if (!validPanel(panel)) throw new Error('panel')
  const row = panel.rows.find((item) => item.permission === line.permission)
  if (!row) throw new Error('row')
  return row
}

async function toggle(line: PluginLine, on: boolean) {
  if (busy.value) return
  busy.value = line.key
  try {
    try {
      const request = switchRequest(line, on, on ? await panelRow(line) : undefined)
      if (request.kind === 'clear') await clearPermission(line.pluginId, line.permission)
      else await decidePermission(line.pluginId, line.permission, request.state, request.condition)
    } catch (error) {
      // Not awaited: the handler goes on; the toast waits for its on-demand words.
      void messageKeyReady(decisionErrorKey(error)).then((key) => ElMessage.error(t(key)))
    }
    // Switches stay locked until the saved state is read back.
    await load()
  } finally {
    busy.value = null
  }
}

onMounted(() => {
  void load()
  if (pluginStore.pluginSummariesWithStatus.length === 0) {
    void pluginStore.fetchPluginSummaries().catch(() => undefined)
  }
})
</script>

<style scoped>
.privacy-page {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: var(--nk-s-5);
  align-items: start;
  padding: var(--content-padding);
  box-sizing: border-box;
}
@media (max-width: 1100px) {
  .privacy-page {
    grid-template-columns: minmax(0, 1fr);
  }
}
@media (max-width: 640px) {
  .privacy-page {
    padding: var(--content-padding-compact);
  }
}
.privacy-card {
  display: grid;
  gap: var(--nk-s-3);
  min-width: 0;
  padding: var(--nk-s-6) 0 var(--nk-s-5);
  border-radius: var(--nk-r-card);
  background: var(--nk-card);
  box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
  color: var(--nk-ink);
}
.privacy-card > * {
  margin: 0 var(--nk-s-6);
}
.privacy-card > .privacy-section,
.privacy-card > .privacy-plugin,
.privacy-card > .privacy-recent {
  margin: 0;
}
.privacy-head {
  display: flex;
  gap: var(--nk-s-2);
  align-items: center;
  flex-wrap: wrap;
}
.privacy-overview > .privacy-head {
  margin: 0;
  padding: 0 var(--nk-s-6) var(--nk-s-3);
  border-bottom: 1px solid var(--nk-line);
}
.privacy-head h1 {
  margin: 0;
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  font: var(--nk-type-page-title);
  letter-spacing: var(--nk-type-page-title-track);
  color: var(--nk-ink);
}
.privacy-head h2 {
  margin: 0;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}
.privacy-subtitle {
  margin-top: 0;
  margin-bottom: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}
.privacy-state,
.privacy-empty {
  display: flex;
  gap: var(--nk-s-3);
  align-items: center;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.privacy-notice {
  position: relative;
  overflow: hidden;
  display: flex;
  align-items: baseline;
  gap: var(--nk-s-2);
  margin-top: 0;
  margin-bottom: 0;
  padding: var(--nk-s-3) var(--nk-s-4);
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-card);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
  --notice-accent: var(--nk-warn);
}
.privacy-notice::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  background: var(--notice-accent);
  pointer-events: none;
}
.privacy-notice::after {
  content: "";
  order: -1;
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--notice-accent);
  align-self: center;
}
.privacy-notice--alert {
  --notice-accent: var(--nk-danger);
}
.privacy-pending {
  display: flex;
  gap: var(--nk-s-3);
  align-items: baseline;
  justify-content: space-between;
  padding: var(--nk-s-3) var(--nk-s-4);
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  line-height: 1.6;
}
.privacy-link {
  color: var(--nk-primary-ink);
  white-space: nowrap;
  text-decoration: none;
}
.privacy-link:hover {
  text-decoration: underline;
}
.privacy-tier {
  display: flex;
  gap: 6px;
  align-items: center;
  padding: var(--nk-s-3) var(--nk-s-6) 6px;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.privacy-tier--toggle {
  width: 100%;
  border: 0;
  background: none;
  cursor: pointer;
  text-align: left;
  transition: color var(--nk-t-fast) var(--nk-ease);
}
.privacy-tier--toggle:hover {
  color: var(--nk-ink);
}
.privacy-tier__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--perm-tier-color);
  flex-shrink: 0;
}
.privacy-row {
  display: grid;
  grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr) minmax(0, 1.5fr) 16px;
  gap: var(--nk-s-3);
  align-items: center;
  width: 100%;
  padding: var(--nk-s-3) var(--nk-s-6);
  border: 0;
  border-top: 1px solid var(--nk-line);
  border-left: 3px solid var(--perm-tier-color);
  background: none;
  color: var(--nk-ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--nk-t-fast) var(--nk-ease), box-shadow var(--nk-t-fast) var(--nk-ease);
}
.privacy-row:hover {
  background: var(--nk-primary-soft);
}
.privacy-row.is-selected {
  background: var(--nk-primary-soft);
  box-shadow: inset -3px 0 0 var(--nk-primary);
}
.privacy-row__name {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.privacy-row__count,
.privacy-row__latest {
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.privacy-row__latest {
  color: var(--nk-ink-3);
}
.privacy-row__chevron {
  color: var(--nk-ink-3);
}
.privacy-combo {
  margin-top: var(--nk-s-1);
  margin-bottom: 0;
  padding: var(--nk-s-3) var(--nk-s-4);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.privacy-plugin {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1.6fr) 64px;
  gap: var(--nk-s-3);
  align-items: center;
  padding: var(--nk-s-3) var(--nk-s-6);
  border-bottom: 1px solid var(--nk-line);
}
.privacy-plugin__name {
  display: grid;
  gap: 2px;
}
.privacy-plugin__usage {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.privacy-plugin__switch {
  display: flex;
  justify-content: flex-end;
}
.privacy-recent {
  display: grid;
  gap: 0;
  padding-top: var(--nk-s-2);
}
.privacy-recent__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  padding: var(--nk-s-2) var(--nk-s-6);
}
.privacy-recent__head h3 {
  margin: 0;
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
}
.privacy-recent__filter {
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
}
.privacy-recent > .privacy-empty {
  padding: var(--nk-s-2) var(--nk-s-6);
  margin: 0;
}
.privacy-use {
  display: grid;
  grid-template-columns: 150px minmax(0, 1fr);
  gap: var(--nk-s-3);
  padding: var(--nk-s-3) var(--nk-s-6);
  border-bottom: 1px dashed var(--nk-line);
  font-size: var(--nk-fs-sm);
}
.privacy-use__time {
  color: var(--nk-ink-2);
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
}
.privacy-use__text .perm-tag {
  margin-left: 6px;
}
.privacy-footer {
  margin: var(--nk-s-6) var(--nk-s-6) 0;
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
  text-align: right;
}
.perm-tag {
  display: inline-block;
  padding: 0 var(--nk-s-2);
  border-radius: var(--nk-r-pill);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
  line-height: 20px;
  font-weight: 500;
}
.perm-tag--tier {
  background: var(--perm-tier-tag, var(--nk-surface-sunken));
  color: var(--perm-tier-color, var(--nk-ink-2));
}
.privacy-suggest {
  background: var(--nk-warn-soft);
  color: var(--nk-warn);
}
.perm-muted {
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
}

@media (prefers-reduced-motion: reduce) {
  .privacy-tier--toggle,
  .privacy-row {
    transition: none;
  }
}
</style>
