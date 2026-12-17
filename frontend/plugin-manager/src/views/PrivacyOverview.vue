<template>
  <!-- Plugins · permission overview: by what can be touched, which plugins may, and who did lately.
       One sheet; each kind of data is a row that opens on the plugins that can use it. -->
  <div class="privacy-page perm-palette">
    <NavPage :items="navItems" :label="d('nav')" :frozen="leaving">
      <p class="privacy-lead">{{ t('pluginConsent.privacy.subtitle') }}</p>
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
        <div v-if="pending.length" class="privacy-notice privacy-notice--pending" data-test="pending">
          <span>
            {{ t('pluginConsent.privacy.pending.label') }}
            <template v-for="(part, index) in pending" :key="part.key">
              <template v-if="index">{{ t('pluginConsent.privacy.pending.separator') }}</template>
              <span :data-test="`pending-${part.key}`">{{ t(`pluginConsent.privacy.pending.${part.key}`, { n: part.n }) }}</span>
            </template>
          </span>
          <!-- Where to decide: each plugin's own permissions. -->
          <template v-if="waiting.length">
            <router-link
              v-for="id in waiting.slice(0, MAX_WAITING)"
              :key="id"
              class="privacy-link"
              :to="{ path: `/plugins/${encodeURIComponent(id)}`, query: { tab: 'permissions' } }"
              :data-test="`pending-plugin-${id}`"
            >{{ nameOf(id) }}</router-link>
            <span v-if="waiting.length > MAX_WAITING" class="perm-muted">{{ d('overview.more', { count: waiting.length - MAX_WAITING }) }}</span>
          </template>
          <router-link v-else class="privacy-link" to="/plugins" data-test="pending-go">
            {{ t('pluginConsent.privacy.pending.go') }}
          </router-link>
        </div>

        <div class="nk-card privacy-paper">
          <section v-for="section in sections" :id="`tier-${section.tier}`" :key="section.tier" class="privacy-section" :data-tier="section.tier" :data-test="`tier-${section.tier}`">
            <h2 class="privacy-section__title">
              <span class="privacy-section__dot" aria-hidden="true" />
              {{ t(`pluginConsent.tab.tiers.${section.tier}`) }}
            </h2>
            <FoldRow
              v-for="group in section.groups"
              :key="group.group"
              :open="opened.has(group.group)"
              :head-test="`group-${group.group}`"
              :data-test="`fold-${group.group}`"
              @update:open="setOpen(group.group, $event)"
            >
              <template #title>
                <span>{{ groupName(group.group) }}</span>
                <span v-if="group.partial_block" class="perm-tag" data-test="partial-block">{{ t('pluginConsent.tab.partialBlock') }}</span>
              </template>
              <template #hint>{{ countText(group) }} · {{ latestText(group) }}</template>
              <!-- Kept once read, so closing the row folds it away instead of emptying it first. -->
              <div v-if="opened.has(group.group) || detailOf(group.group)" class="privacy-group" :data-test="`detail-${group.group}`">
                <p v-if="PERSONAL_GROUPS.has(group.group)" class="perm-muted" data-test="personal-note">
                  {{ t('pluginConsent.privacy.detail.personalNote') }}
                </p>
                <div v-if="!detailOf(group.group) && loadingGroups.has(group.group)" class="privacy-state">{{ t('pluginConsent.privacy.detail.loading') }}</div>
                <div v-else-if="!detailOf(group.group)" class="privacy-state" data-test="detail-failed">
                  {{ t('pluginConsent.privacy.detail.loadFailed') }}
                  <el-button size="small" @click="loadDetail(group.group)">{{ t('pluginConsent.tab.retry') }}</el-button>
                </div>
                <template v-else>
                  <p v-if="!linesOf(group.group).length" class="perm-muted" data-test="detail-empty">{{ t('pluginConsent.privacy.detail.empty') }}</p>
                  <div v-for="line in linesOf(group.group)" :key="line.key" class="privacy-line" :data-test="`plugin-${line.pluginId}-${line.permission}`">
                    <div class="privacy-line__main">
                      <p class="privacy-line__name">
                        <router-link v-if="line.installed" class="privacy-line__link" :to="{ path: `/plugins/${encodeURIComponent(line.pluginId)}`, query: { tab: 'permissions' } }">{{ line.name }}</router-link>
                        <span v-else>{{ line.name }}</span>
                        <span v-if="multiPermission(group.group)" class="perm-muted">{{ label(line.permission) }}</span>
                        <span v-if="!line.installed" class="perm-tag" data-test="uninstalled">{{ t('pluginConsent.privacy.detail.uninstalled') }}</span>
                        <span v-if="line.state === 'undecided'" class="perm-tag" data-test="undecided">{{ t('pluginConsent.tab.undecided') }}</span>
                        <span v-if="line.legacyAny" class="perm-tag" data-test="legacy">{{ t('pluginConsent.tab.legacyAny') }}</span>
                        <span v-if="line.suggestOff" class="perm-tag privacy-suggest" data-test="suggest-off">{{ t('pluginConsent.privacy.detail.suggestOff') }}</span>
                        <span v-if="enforcementTag({ enforced: line.enforced, usage_tracked: line.usageTracked })" class="perm-tag" data-test="enforcement">
                          {{ t(`pluginConsent.tab.${enforcementTag({ enforced: line.enforced, usage_tracked: line.usageTracked })}`) }}
                        </span>
                      </p>
                      <p v-if="line.noPermission || usageText(line) || (line.condition && !line.legacyAny)" class="privacy-line__facts">
                        <span v-if="line.condition && !line.legacyAny" data-test="condition">{{ t(`pluginConsent.tab.condition.${line.condition}`) }}</span>
                        <span v-if="line.noPermission" data-test="no-permission">{{ t('pluginConsent.privacy.detail.noPermission') }}</span>
                        <span v-if="usageText(line)" data-test="usage">{{ usageText(line) }}</span>
                        <span v-if="line.usage?.kind === 'last' && line.usage.blocked" class="perm-tag" data-test="usage-would-block">{{ t('pluginConsent.tab.wouldBlock') }}</span>
                      </p>
                    </div>
                    <el-switch
                      v-if="line.switchable"
                      :model-value="line.state === 'granted'"
                      :loading="busy === line.key"
                      :disabled="busy !== null"
                      :aria-label="`${line.name} ${label(line.permission)}`"
                      :data-test="`switch-${line.pluginId}-${line.permission}`"
                      @update:model-value="(on: string | number | boolean) => toggle(group.group, line, Boolean(on))"
                    />
                  </div>
                </template>
              </div>
            </FoldRow>
          </section>

          <section v-if="overview.combos.length" class="privacy-section privacy-section--combos">
            <p v-for="combo in overview.combos" :key="combo.plugin_id" class="perm-muted" data-test="combo">
              {{
                t('pluginConsent.privacy.combo', {
                  plugin: nameOf(combo.plugin_id),
                  reads: combo.reads.map(readName).join(t('pluginConsent.tab.listSeparator')),
                  sends: combo.sends.map(label).join(t('pluginConsent.tab.listSeparator')),
                })
              }}
            </p>
          </section>

          <section id="recent" class="privacy-section" data-test="recent">
            <!-- Read when it is opened: it takes every kind's records. -->
            <FoldRow :open="recentOpen" head-test="recent-head" @update:open="openRecent">
              <template #title><h2 class="privacy-section__title">{{ t('pluginConsent.privacy.recent.title') }}</h2></template>
              <template #hint>{{ t('pluginConsent.privacy.recent.footer') }}</template>
              <template v-if="recentOpen">
                <label class="privacy-recent__filter nk-check">
                  <input v-model="onlyWouldBlock" type="checkbox" data-test="only-would-block" @change="handleFilterCheckboxChange" />
                  <i class="nk-pawmark" aria-hidden="true" />
                  <span class="nk-capbox">{{ t('pluginConsent.privacy.recent.onlyWouldBlock') }}</span>
                </label>
                <p v-if="recentReading && !recent.length" class="perm-muted">{{ t('pluginConsent.privacy.detail.loading') }}</p>
                <div v-else-if="recentIncomplete" class="privacy-state" data-test="recent-failed">
                  {{ t('pluginConsent.privacy.detail.loadFailed') }}
                  <el-button size="small" @click="openRecent(true)">{{ t('pluginConsent.tab.retry') }}</el-button>
                </div>
                <p v-else-if="!recent.length" class="perm-muted" data-test="recent-empty">{{ recentEmptyText }}</p>
                <div v-for="run in recent.slice(0, recentShown)" :key="run.key" class="privacy-use" :data-count="run.count" data-test="recent-use">
                  <span class="privacy-use__time" data-test="recent-time">{{ formatRunTime(run, t) }}</span>
                  <span class="privacy-use__text">
                    {{ useText(run) }}
                    <span v-if="run.wouldBlock" class="perm-tag" data-test="recent-would-block">{{ t('pluginConsent.tab.wouldBlock') }}</span>
                  </span>
                </div>
                <button v-if="recent.length > recentShown" type="button" class="privacy-link" data-test="recent-more" @click="recentShown += RECENT_STEP">
                  {{ d('overview.showMore') }}
                </button>
              </template>
            </FoldRow>
          </section>
        </div>
      </template>
    </NavPage>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import FoldRow from '@/components/console/FoldRow.vue'
import NavPage, { type NavPageItem } from '@/components/console/NavPage.vue'
import { usePluginDetailWords } from '@/components/plugin/detail/words'
import { hasConsentWord, messageKeyReady } from '@/i18n'
import { ElMessage } from 'element-plus'
import { nkFlash, nkFlashOff } from '@/motion/nkFlash'
import '@/assets/styles/permissionPalette.css'
import {
  clearPermission,
  decidePermission,
  getPermissionCatalog,
  getPendingPermissions,
  getPermissionPanel,
  getPrivacyGroup,
  getPrivacyOverview,
  type PermissionCatalog,
  type PrivacyGroupDetail,
  type PrivacyOverview,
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
  validPending,
} from '@/utils/permissionTab'
import {
  ORIGIN_KINDS,
  PERSONAL_GROUPS,
  formatRunTime,
  mergeUses,
  overviewSections,
  pendingParts,
  pendingPlugins,
  pluginLines,
  pluginNames,
  recentUses,
  switchRequest,
  validGroupDetail,
  validOverview,
  type OverviewGroup,
  type PluginLine,
  type UseRun,
} from '@/utils/privacyPage'

const { t } = useI18n()
const { d } = usePluginDetailWords()
const route = useRoute()
// It stays mounted while it fades out, over the next page: its navigation moves nothing any more.
const leaving = computed(() => route.name !== 'PrivacyOverview')
const pluginStore = usePluginStore()

const overview = ref<PrivacyOverview | null>(null)
const catalog = ref<PermissionCatalog | null>(null)
/** What each kind of data's plugins and records are, by kind; kept while it is read again. */
const details = reactive(new Map<string, PrivacyGroupDetail>())
const loadingGroups = reactive(new Set<string>())
const loading = ref(false)
const opened = reactive(new Set<string>())
const recentOpen = ref(false)
const recentLoading = ref(false)
const onlyWouldBlock = ref(false)
const busy = ref<string | null>(null)
/** Plugins with something to decide, shown by name (a few). */
const waiting = ref<string[]>([])
const MAX_WAITING = 6
const RECENT_STEP = 40
const recentShown = ref(RECENT_STEP)
const detailRequests = new Map<string, number>()

const sections = computed(() => (overview.value ? overviewSections(overview.value) : []))
const pending = computed(() => (overview.value ? pendingParts(overview.value) : []))
const navItems = computed<NavPageItem[]>(() => (overview.value
  ? [
      ...sections.value.map((section) => ({ id: `tier-${section.tier}`, label: t(`pluginConsent.tab.tiers.${section.tier}`) })),
      { id: 'recent', label: t('pluginConsent.privacy.recent.title') },
    ]
  : []))
const detailOf = (group: string) => details.get(group) ?? null
const linesByGroup = computed(() => new Map([...details].map(([group, detail]) => [group, pluginLines(detail)])))
const linesOf = (group: string) => linesByGroup.value.get(group) ?? []
const names = computed(() => {
  const all = new Map<string, string>()
  for (const detail of details.values()) for (const [id, name] of pluginNames(detail)) all.set(id, name)
  return all
})
// From the catalog, or from the lines themselves when it could not be read.
const multiPermission = (group: string) =>
  groupPermissions(group).length > 1 || new Set(linesOf(group).map((line) => line.permission)).size > 1
// Every kind's records in one list, newest first. Filtered first, then merged: what the filter leaves is merged the same way.
const records = computed(() => [...details.values()].flatMap((detail) => recentUses(detail, onlyWouldBlock.value)))
const recent = computed(() => mergeUses(records.value.slice().sort((a, b) => Date.parse(b.at) - Date.parse(a.at))))
/** Some kind's records are still on their way: read for the list, or for a row opened just before. */
const recentReading = computed(() => recentLoading.value || loadingGroups.size > 0)
/** Some kind's records could not be read: what is listed is not all. */
const recentIncomplete = computed(() => !recentReading.value && !!overview.value?.groups.some((group) => !details.has(group.group)))
const recentEmptyText = computed(() => {
  if (onlyWouldBlock.value && [...details.values()].some((detail) => detail.recent.length)) return t('pluginConsent.privacy.recent.emptyFiltered')
  const since = overview.value?.history?.since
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
  // A kind that is gone takes its plugins and records with it.
  const groups = new Set(overview.value?.groups.map((group) => group.group))
  for (const group of [...details.keys()]) if (!groups.has(group)) details.delete(group)
}

let pendingRequest = 0
async function loadPending() {
  const request = ++pendingRequest
  const answer = await optional(getPendingPermissions(), validPending)
  if (request !== pendingRequest) return
  waiting.value = answer ? pendingPlugins(answer) : []
}

async function loadDetail(group: string) {
  const request = (detailRequests.get(group) ?? 0) + 1
  detailRequests.set(group, request)
  loadingGroups.add(group)
  const next = await optional(getPrivacyGroup(group), validGroupDetail)
  // A later read of the same kind wins over an answer that comes back late.
  if (request !== detailRequests.get(group)) return
  loadingGroups.delete(group)
  // Nothing is shown of a kind that cannot be read now: its switches could be out of date.
  if (next && next.group === group) details.set(group, next)
  else details.delete(group)
}

function setOpen(group: string, open: boolean) {
  if (!open) {
    opened.delete(group)
    return
  }
  if (opened.has(group)) return
  opened.add(group)
  if (!details.has(group)) void loadDetail(group)
}

async function openRecent(open: boolean) {
  recentOpen.value = open
  // Opened again while they are still being read: the first reading goes on.
  if (!open || recentLoading.value) return
  const missing = (overview.value?.groups ?? []).map((group) => group.group).filter((group) => !details.has(group) && !loadingGroups.has(group))
  recentLoading.value = true
  try {
    // One after another: each reads every plugin's permissions on the server.
    for (const group of missing) await loadDetail(group)
  } finally {
    recentLoading.value = false
  }
}

function handleFilterCheckboxChange(event: Event) {
  const input = event.target as HTMLInputElement | null
  const paw = input?.parentElement?.querySelector('.nk-pawmark')
  if (!input || !paw) return
  if (input.checked) nkFlash(paw)
  else nkFlashOff(paw)
}

function label(permission: string) {
  const key = capabilityMessageKey(permission, 'title')
  return hasConsentWord(key) ? t(key) : permission
}
function groupPermissions(group: string): string[] {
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

async function toggle(group: string, line: PluginLine, on: boolean) {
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
    await Promise.all([load(), loadDetail(group), loadPending()])
  } finally {
    busy.value = null
  }
}

onMounted(() => {
  void load()
  void loadPending()
  if (pluginStore.pluginSummariesWithStatus.length === 0) {
    void pluginStore.fetchPluginSummaries().catch(() => undefined)
  }
})
</script>

<style scoped>
.privacy-page { min-width: 0; padding-bottom: var(--nk-s-10); color: var(--nk-ink); }
.privacy-page p { margin: 0; }
.privacy-page .privacy-lead { margin: 0 4px var(--nk-s-4); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.privacy-state { display: flex; align-items: center; gap: var(--nk-s-3); padding: var(--nk-s-2) 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
/* One line of words with a small dot each, not banners. */
.privacy-page .privacy-notice { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px var(--nk-s-3); margin: 0 4px var(--nk-s-4); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.privacy-notice::before { content: ""; flex: none; align-self: center; width: 8px; height: 8px; border-radius: 50%; background: var(--nk-dot-warn); }
.privacy-notice--alert { color: var(--nk-danger); }
.privacy-notice--alert::before { background: var(--nk-danger); }
.privacy-notice--pending::before { background: var(--nk-primary); }
.privacy-link {
  padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: var(--nk-type-hint); font-weight: 500; letter-spacing: var(--nk-type-hint-track);
  text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px;
}
.privacy-link:hover { text-decoration-color: currentColor; }
.privacy-link:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 3px; border-radius: 4px; }

.privacy-paper { padding: 0 var(--nk-s-10); }
.privacy-section { padding: var(--nk-s-6) 0 var(--nk-s-3); }
.privacy-section + .privacy-section { border-top: 1px solid var(--nk-line); }
.privacy-section--combos { display: grid; gap: 6px; padding: var(--nk-s-5) 0; }
.privacy-section__title { display: flex; align-items: center; gap: 10px; margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.privacy-section__dot { flex: none; width: 8px; height: 8px; border-radius: 50%; background: var(--perm-tier-color); }

.privacy-group { padding-inline-start: var(--nk-s-5); box-shadow: inset 1.5px 0 0 var(--nk-line); }
.privacy-line { display: flex; align-items: center; gap: var(--nk-s-4); min-height: 48px; padding: 6px 0; }
.privacy-line__main { flex: 1; min-width: 0; display: grid; gap: 2px; }
.privacy-line__name { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; font: var(--nk-type-hint); font-size: var(--nk-fs-md); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.privacy-line__link { color: var(--nk-ink); text-decoration: none; }
.privacy-line__link:hover { color: var(--nk-primary-ink); text-decoration: underline; text-underline-offset: 4px; }
.privacy-line__facts { display: flex; align-items: center; flex-wrap: wrap; gap: 2px 10px; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }

.privacy-recent__filter { display: inline-flex; margin-bottom: var(--nk-s-2); color: var(--nk-ink-2); font-size: var(--nk-fs-sm); }
.privacy-use { display: grid; grid-template-columns: 150px minmax(0, 1fr); gap: var(--nk-s-3); padding: 9px 0; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.privacy-use + .privacy-use { border-top: 1px solid var(--nk-line); }
.privacy-use__time { color: var(--nk-ink-3); font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; letter-spacing: 0; }
.privacy-use__text { min-width: 0; overflow-wrap: anywhere; }
.privacy-use__text .perm-tag { margin-inline-start: 6px; }
.perm-tag { display: inline-block; padding: 0 6px; border-radius: var(--nk-r-mark); background: var(--nk-surface-sunken); color: var(--nk-ink-2); font: 400 var(--nk-fs-xs) / 20px var(--nk-font); letter-spacing: var(--nk-type-note-track); }
.privacy-suggest { background: var(--nk-warn-soft); color: var(--nk-warn); }
.perm-muted { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }

@media (max-width: 1180px) { .privacy-paper { padding: 0 var(--nk-s-8); } }
@media (max-width: 640px) {
  .privacy-paper { padding: 0 var(--nk-s-4); }
  .privacy-use { grid-template-columns: minmax(0, 1fr); gap: 2px; }
}
</style>
