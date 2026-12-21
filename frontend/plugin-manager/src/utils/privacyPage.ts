/**
 * View model of the privacy page: one row per kind of data (left), the
 * plugins that can use the chosen one and its recent records (right).
 *
 * Pure functions over the server's answers, so every data state is unit
 * tested without the component. Nothing here concludes more than the server
 * said: where it gives no answer, nothing is shown.
 */
import type {
  PanelRow,
  PendingPermissions,
  PermissionState,
  PermissionCondition,
  PrivacyGroupDetail,
  PrivacyGroupItem,
  PrivacyGroupPlugin,
  PrivacyOverview,
  PrivacyUse,
  RiskTier,
  UsageHistory,
} from '@/api/pluginPermissions'
import dayjs from 'dayjs'
import { formatUseTime, grantCondition, LISTED_TIERS, NOT_REFUSABLE, usageLine, type UsageLine } from '@/utils/permissionTab'

/** Kinds of personal data: their count reads "N plugins can read". */
export const PERSONAL_GROUPS = new Set(['memory', 'conversations'])

/** Origin kinds with words of their own; others show no reason. */
export const ORIGIN_KINDS = new Set(['chat_tool', 'chat_hook', 'ui_action', 'run', 'plugin_self', 'system'])

export type OverviewGroup = PrivacyOverview['groups'][number]

export interface OverviewSection {
  tier: RiskTier
  groups: OverviewGroup[]
  /** Low risk starts folded, as on the design. */
  collapsed: boolean
}

/** High, medium, low with their groups in the server's order. */
export function overviewSections(overview: PrivacyOverview): OverviewSection[] {
  return LISTED_TIERS.map((tier) => ({
    tier,
    groups: overview.groups.filter((group) => group.tier === tier),
    collapsed: tier === 'low',
  })).filter((section) => section.groups.length > 0)
}

export type PendingKey = keyof PrivacyOverview['pending']
const PENDING_ORDER: PendingKey[] = ['to_confirm', 'upgraded', 'inferred', 'first_use']

/** The non-empty parts of "needs you", in a fixed order. */
export function pendingParts(overview: PrivacyOverview): Array<{ key: PendingKey; n: number }> {
  return PENDING_ORDER.map((key) => ({ key, n: overview.pending?.[key] ?? 0 })).filter((part) => part.n > 0)
}

/**
 * The plugins that wait for the user: never decided, with more to decide after an update, or that
 * used something while it was undecided. What the scan only inferred for plugins that declare
 * nothing is left out: it is asked about before such a plugin is started.
 */
export function pendingPlugins(pending: PendingPermissions): string[] {
  const ids = [
    ...(Array.isArray(pending.to_confirm) ? pending.to_confirm : []),
    ...(Array.isArray(pending.upgraded) ? pending.upgraded : []),
    ...pending.first_use,
  ].map((entry) => entry?.plugin_id)
  return [...new Set(ids.filter((id): id is string => typeof id === 'string' && id !== ''))]
}

export interface PluginLine {
  key: string
  pluginId: string
  name: string
  installed: boolean
  /** Shown next to the name when the group has more than one permission. */
  permission: string
  state: PermissionState | null
  /** "When it may", only for a granted item. */
  condition: PermissionCondition | null
  legacyAny: boolean
  enforced: boolean
  usageTracked: boolean
  /** The plugin cannot use any permission of this group now. */
  noPermission: boolean
  usage: UsageLine
  week: { count: number; atLeast: boolean } | null
  /** Granted and not used for 30 days: the one objective hint. */
  suggestOff: boolean
  /** Whether the switch is shown. */
  switchable: boolean
}

const WEEK_MS = 7 * 24 * 60 * 60 * 1000

/**
 * Uses in the last 7 days. Nothing when uses are not recorded or there were
 * none; "at least" while the complete history is shorter than 7 days, and
 * always for system uses: the plugin process reports those and may lose
 * some without the history start moving, and this page has no per-plugin
 * loss time.
 */
export function weekUses(
  item: PrivacyGroupItem,
  history: UsageHistory | null,
  now: Date = new Date(),
): { count: number; atLeast: boolean } | null {
  if (!item.usage_tracked || !(item.uses_7d > 0)) return null
  if (item.permission.startsWith('system.')) return { count: item.uses_7d, atLeast: true }
  const since = history?.since ? new Date(history.since) : null
  const complete = since !== null && !Number.isNaN(since.getTime()) && now.getTime() - since.getTime() >= WEEK_MS
  return { count: item.uses_7d, atLeast: !complete }
}

/**
 * The "last use" line, as on the permission tab. This page has no
 * per-plugin loss time: for system uses (reported by the plugin process,
 * which may lose some) nothing is claimed beyond the server's own answer.
 */
export function itemUsage(item: PrivacyGroupItem, history: UsageHistory | null): UsageLine {
  const lostAt = item.permission.startsWith('system.') ? 'unknown' : null
  return usageLine({ ...item, state: item.state ?? 'undecided' }, history, lostAt)
}

/** One line per plugin and permission of the group. */
export function pluginLines(detail: PrivacyGroupDetail, now: Date = new Date()): PluginLine[] {
  const lines: PluginLine[] = []
  for (const plugin of detail.plugins) {
    for (const item of plugin.items) {
      const usage = itemUsage(item, detail.history)
      const granted = item.state === 'granted'
      lines.push({
        key: `${plugin.plugin_id}\u0000${item.permission}`,
        pluginId: plugin.plugin_id,
        name: plugin.name || plugin.plugin_id,
        installed: plugin.installed,
        permission: item.permission,
        state: item.state,
        condition: granted ? item.condition : null,
        legacyAny: granted && item.legacy_any,
        enforced: item.enforced,
        usageTracked: item.usage_tracked,
        noPermission: plugin.installed && !plugin.has_permission,
        usage,
        week: weekUses(item, detail.history, now),
        suggestOff:
          granted && (usage?.kind === 'unused30d' || (usage?.kind === 'last' && usage.unused30d)),
        switchable: plugin.installed && item.state !== null,
      })
    }
  }
  return lines
}

/**
 * What switching a line on or off asks the server for. Granting takes its
 * condition from the plugin's permission tab row (``grantCondition``), so
 * both pages save the same thing; the privacy data does not carry the
 * declaration it depends on.
 */
export function switchRequest(
  line: Pick<PluginLine, 'permission'>,
  on: boolean,
  row?: PanelRow,
): { kind: 'decide'; state: 'granted' | 'denied'; condition: PermissionCondition } | { kind: 'clear' } {
  if (on) return { kind: 'decide', state: 'granted', condition: row ? grantCondition(row) : 'in_use' }
  if (NOT_REFUSABLE.has(line.permission)) return { kind: 'clear' }
  return { kind: 'decide', state: 'denied', condition: 'in_use' }
}

/**
 * Uses judged not allowed. The host only records them for now (no refusal
 * is carried out, so no ``blocked`` outcome is written): every one reads
 * "would be blocked", as on the permission tab.
 */
export function wouldBlock(use: Pick<PrivacyUse, 'outcome'>): boolean {
  return use.outcome !== 'allowed'
}

export function recentUses(detail: PrivacyGroupDetail, onlyWouldBlock: boolean): PrivacyUse[] {
  return onlyWouldBlock ? detail.recent.filter(wouldBlock) : detail.recent
}

/** Uses a record stands for: 1 when missing or not a positive whole number. */
function useCount(use: Pick<PrivacyUse, 'count'>): number {
  const count = use.count
  return typeof count === 'number' && Number.isInteger(count) && count > 0 ? count : 1
}

/** Uses in a row of one plugin and one permission, shown as one line. */
export interface UseRun {
  key: string
  pluginId: string
  permission: string
  /** The run's first and last use (the list is newest first). */
  earliest: string
  latest: string
  count: number
  wouldBlock: boolean
  target: string | null
  /** Kept only when every use of the run has the same one. */
  originKind: string | null
}

/**
 * Merges uses next to each other in the list (newest first) into runs. A run
 * is broken by a use of another plugin or another permission between them,
 * by a change between allowed and "would be blocked", and by another network
 * target. Filtering comes first: what is left after "only would be blocked"
 * is merged the same way. A run's count adds up the uses its records stand
 * for (a call's summary carries its total); a record without one counts 1.
 */
export function mergeUses(uses: PrivacyUse[]): UseRun[] {
  const runs: UseRun[] = []
  let last: UseRun | null = null
  for (const use of uses) {
    const blocked = wouldBlock(use)
    const target = use.target ?? null
    if (
      last
      && last.pluginId === use.plugin_id
      && last.permission === use.permission
      && last.wouldBlock === blocked
      && last.target === target
    ) {
      last.count += useCount(use)
      last.earliest = use.at
      if (last.originKind !== (use.origin_kind ?? null)) last.originKind = null
      continue
    }
    last = {
      key: `${use.at}\u0000${use.plugin_id}\u0000${use.permission}\u0000${runs.length}`,
      pluginId: use.plugin_id,
      permission: use.permission,
      earliest: use.at,
      latest: use.at,
      count: useCount(use),
      wouldBlock: blocked,
      target,
      originKind: use.origin_kind ?? null,
    }
    runs.push(last)
  }
  return runs
}

type Translate = (key: string, params?: Record<string, unknown>) => string

/**
 * "Today 22:34" for one use; "Today 22:34–22:59" for a run within a day,
 * else both ends written out. When the clock was turned back inside the run
 * (the two ends have different UTC offsets), each end gets its offset, so
 * "01:50–01:10" is not read as going backwards.
 */
export function formatRunTime(run: Pick<UseRun, 'earliest' | 'latest' | 'count'>, t: Translate, now: Date = new Date()): string {
  const start = formatUseTime(run.earliest, t, now)
  if (run.count === 1 || run.earliest === run.latest) return start
  const from = dayjs(run.earliest)
  const to = dayjs(run.latest)
  if (from.isValid() && to.isValid() && from.utcOffset() !== to.utcOffset()) {
    return `${start} (UTC${from.format('Z')})–${formatUseTime(run.latest, t, now)} (UTC${to.format('Z')})`
  }
  // Records within one minute would read "22:34–22:34".
  if (from.isValid() && to.isValid() && from.isSame(to, 'minute')) return start
  if (from.isValid() && to.isValid() && from.isSame(to, 'day')) return `${start}–${to.format('HH:mm')}`
  return `${start}–${formatUseTime(run.latest, t, now)}`
}

/** Plugin names known to the page, from the group's plugins. */
export function pluginNames(detail: PrivacyGroupDetail | null): Map<string, string> {
  return new Map((detail?.plugins ?? []).map((plugin: PrivacyGroupPlugin) => [plugin.plugin_id, plugin.name]))
}

const isObject = (value: unknown): value is Record<string, unknown> =>
  Boolean(value) && typeof value === 'object' && !Array.isArray(value)

/** Responses of another shape (an older or a stub server) count as missing. */
export function validOverview(value: unknown): value is PrivacyOverview {
  return isObject(value) && Array.isArray(value.groups) && Array.isArray(value.combos)
    && isObject(value.pending) && Array.isArray(value.incomplete)
}
export function validGroupDetail(value: unknown): value is PrivacyGroupDetail {
  return isObject(value) && typeof value.group === 'string' && isObject(value.history) && Array.isArray(value.plugins)
    && Array.isArray(value.recent) && Array.isArray(value.incomplete)
}
