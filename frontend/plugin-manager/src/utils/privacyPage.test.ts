import { describe, expect, it } from 'vitest'
import type { PrivacyUse } from '@/api/pluginPermissions'
import {
  formatRunTime,
  itemUsage,
  mergeUses,
  overviewSections,
  pendingParts,
  pendingPlugins,
  pluginLines,
  recentUses,
  switchRequest,
  validGroupDetail,
  validOverview,
  weekUses,
} from './privacyPage'
import { covered, detail, ENV, item, MEMORY, NET, overview, plugin, PUSH, SPAWN } from './privacyPage.fixtures'
import { row } from './permissionTab.fixtures'

const NOW = new Date('2026-11-28T12:00:00Z')

describe('overviewSections', () => {
  it('groups by tier in the server order, low starts folded, empty tiers are left out', () => {
    const sections = overviewSections(overview())
    expect(sections.map((s) => [s.tier, s.groups.map((g) => g.group), s.collapsed])).toEqual([
      ['high', ['memory', 'conversations', 'network'], false],
      ['medium', ['fs_read'], false],
      ['low', ['listen', 'models'], true],
    ])
    const noMedium = overview({ groups: overview().groups.filter((g) => g.tier !== 'medium') })
    expect(overviewSections(noMedium).map((s) => s.tier)).toEqual(['high', 'low'])
  })
})

describe('pendingParts', () => {
  it('lists only non-empty parts, in a fixed order', () => {
    expect(pendingParts(overview())).toEqual([])
    expect(
      pendingParts(overview({ pending: { first_use: 4, inferred: 3, upgraded: 0, to_confirm: 2 } })),
    ).toEqual([
      { key: 'to_confirm', n: 2 },
      { key: 'inferred', n: 3 },
      { key: 'first_use', n: 4 },
    ])
  })
})

describe('pendingPlugins', () => {
  it('counts each waiting plugin once including inferred permissions', () => {
    const use = (plugin_id: string) => ({ plugin_id, permission: NET, at: '', count: 1, count_is_lower_bound: false })
    expect(pendingPlugins({
      to_confirm: [{ plugin_id: 'a', items: [NET] }],
      upgraded: [{ plugin_id: 'b', items: [NET] }],
      inferred_high: [{ plugin_id: 'c', items: [NET] }],
      inferred: [{ plugin_id: 'c', permission: NET }],
      first_use: [use('b'), use('d')],
      incomplete: ['e'],
    })).toEqual(['a', 'b', 'c', 'd'])
  })
  it('reads an older server, which leaves some lists out', () => {
    expect(pendingPlugins({ first_use: [], incomplete: [] })).toEqual([])
  })
})

describe('weekUses', () => {
  it('shows nothing when uses are not recorded or there were none', () => {
    expect(weekUses(item({ uses_7d: 0 }), covered, NOW)).toBeNull()
    expect(weekUses(item({ uses_7d: 5, usage_tracked: false }), covered, NOW)).toBeNull()
  })
  it('is always a lower bound for system uses, which the plugin process may lose', () => {
    expect(weekUses(item({ permission: NET, uses_7d: 12 }), covered, NOW)).toEqual({ count: 12, atLeast: true })
  })
  it('is exact with 7 days of history, a lower bound with less or none', () => {
    expect(weekUses(item({ uses_7d: 12 }), covered, NOW)).toEqual({ count: 12, atLeast: false })
    const short = { ...covered, since: '2026-11-25T00:00:00Z' }
    expect(weekUses(item({ uses_7d: 12 }), short, NOW)).toEqual({ count: 12, atLeast: true })
    expect(weekUses(item({ uses_7d: 12 }), { ...covered, since: null }, NOW)).toEqual({ count: 12, atLeast: true })
    expect(weekUses(item({ uses_7d: 12 }), null, NOW)).toEqual({ count: 12, atLeast: true })
  })
})

describe('itemUsage', () => {
  it('says nothing for items whose uses are not recorded', () => {
    expect(itemUsage(item({ usage_tracked: false, state: 'denied' }), covered)).toBeNull()
  })
  it('shows the last use and whether it would have been blocked', () => {
    const last = { at: '2026-11-28T06:00:00Z', origin_kind: 'chat_tool', outcome: 'would_block' as const }
    expect(itemUsage(item({ last_used: last }), covered)).toEqual({
      kind: 'last', at: last.at, outcome: last.outcome, unused30d: false,
    })
  })
  it('claims "unused for 30 days" only with 30 days of history', () => {
    expect(itemUsage(item({ state: 'denied' }), covered)).toEqual({ kind: 'unused30d' })
    const short = { ...covered, last_use_covers_30d: false, last_use_since: '2026-11-18T00:00:00Z' }
    expect(itemUsage(item({ state: 'denied' }), short)).toEqual({ kind: 'unusedSince', since: '2026-11-18T00:00:00Z' })
    expect(itemUsage(item({ state: 'granted', unused_30d: true }), short)).toEqual({ kind: 'unused30d' })
  })
  it('claims nothing about an unused system permission beyond the server answer', () => {
    // No per-plugin loss time here: the plugin process may have lost a use.
    expect(itemUsage(item({ permission: NET, state: 'denied' }), covered)).toBeNull()
    expect(itemUsage(item({ permission: NET, state: 'granted', unused_30d: true }), covered)).toEqual({ kind: 'unused30d' })
  })
  it('shows the last use of a system permission the server reports', () => {
    const last = { at: '2026-11-28T06:00:00Z', origin_kind: null, outcome: 'allowed' as const }
    expect(itemUsage(item({ permission: NET, last_used: last }), covered)).toMatchObject({ kind: 'last', at: last.at })
  })
})

describe('pluginLines', () => {
  it('one line per plugin and permission, with what the row shows', () => {
    const lines = pluginLines(
      detail({
        group: 'process_env',
        plugins: [
          plugin({ items: [item({ permission: SPAWN, condition: 'anytime' }), item({ permission: ENV, state: 'undecided', condition: null, enforced: false, usage_tracked: false })] }),
        ],
      }),
      NOW,
    )
    expect(lines.map((l) => [l.permission, l.state, l.condition, l.switchable])).toEqual([
      [SPAWN, 'granted', 'anytime', true],
      [ENV, 'undecided', null, true],
    ])
  })
  it('shows "when it may" and the earlier approval only for a granted item', () => {
    const [denied] = pluginLines(detail({ plugins: [plugin({ items: [item({ state: 'denied', legacy_any: true })] })] }), NOW)
    expect(denied!.condition).toBeNull()
    expect(denied!.legacyAny).toBe(false)
    const [legacy] = pluginLines(detail({ plugins: [plugin({ items: [item({ legacy_any: true })] })] }), NOW)
    expect(legacy!.legacyAny).toBe(true)
  })
  it('suggests turning off only a granted item unused for 30 days', () => {
    const lines = (state: 'granted' | 'denied', unused: boolean) =>
      pluginLines(detail({ plugins: [plugin({ items: [item({ state, unused_30d: unused })] })] }), NOW)[0]!
    expect(lines('granted', true).suggestOff).toBe(true)
    expect(lines('granted', false).suggestOff).toBe(false)
    expect(lines('denied', false).suggestOff).toBe(false)
    const lastOld = pluginLines(
      detail({ plugins: [plugin({ items: [item({ unused_30d: true, last_used: { at: '2026-09-02T00:00:00Z', origin_kind: null, outcome: 'allowed' } })] })] }),
      NOW,
    )[0]!
    expect(lastOld.suggestOff).toBe(true)
  })
  it('an uninstalled plugin has no switch; an installed one without the permission says so', () => {
    const [gone, none] = pluginLines(
      detail({
        plugins: [
          plugin({ plugin_id: 'old', installed: false, has_permission: false, items: [item({ state: null, condition: null, last_used: { at: '2026-11-20T00:00:00Z', origin_kind: null, outcome: 'allowed' } })] }),
          plugin({ plugin_id: 'translate', has_permission: false, items: [item({ state: 'denied' })] }),
        ],
      }),
      NOW,
    )
    expect([gone!.switchable, gone!.noPermission, gone!.installed]).toEqual([false, false, false])
    expect([none!.switchable, none!.noPermission]).toEqual([true, true])
  })
})

describe('switchRequest', () => {
  it('grants with the kept condition and refuses when switched off', () => {
    // Granting saves what the permission tab saves for the same row.
    const required = row({ permission: MEMORY, state: 'undecided', condition: null, anytime_allowed: true, declared: { level: 'require', reason: null, background: true, background_reason: null, hosts: [] } })
    expect(switchRequest({ permission: MEMORY }, true, required)).toEqual({ kind: 'decide', state: 'granted', condition: 'anytime' })
    const optional = row({ permission: MEMORY, state: 'denied', condition: null, anytime_allowed: true, declared: { level: 'ask', reason: null, background: true, background_reason: null, hosts: [] } })
    expect(switchRequest({ permission: MEMORY }, true, optional)).toEqual({ kind: 'decide', state: 'granted', condition: 'in_use' })
    expect(switchRequest({ permission: MEMORY }, false)).toEqual({ kind: 'decide', state: 'denied', condition: 'in_use' })
    expect(switchRequest({ permission: PUSH }, false)).toEqual({ kind: 'decide', state: 'denied', condition: 'in_use' })
  })

  it('keeps a stored "any time" while the declaration cannot be read', () => {
    const held = row({ permission: MEMORY, state: 'denied', condition: 'anytime', anytime_allowed: null })
    expect(switchRequest({ permission: MEMORY }, true, held)).toEqual({ kind: 'decide', state: 'granted', condition: 'anytime' })
  })

  it('does not send a stored "any time" the server no longer allows', () => {
    const legacy = row({ permission: MEMORY, state: 'denied', condition: 'anytime', anytime_allowed: false, legacy_any: true })
    expect(switchRequest({ permission: MEMORY }, true, legacy)).toEqual({ kind: 'decide', state: 'granted', condition: 'in_use' })
  })
})

describe('recentUses', () => {
  it('filters to uses that would have been blocked', () => {
    const recent = [
      { at: '2026-11-28T06:00:00Z', plugin_id: 'weather', permission: MEMORY, outcome: 'allowed' as const, origin_kind: null, target: null },
      { at: '2026-11-27T06:00:00Z', plugin_id: 'translate', permission: MEMORY, outcome: 'would_block' as const, origin_kind: null, target: null },
      { at: '2026-11-26T06:00:00Z', plugin_id: 'translate', permission: MEMORY, outcome: 'blocked' as const, origin_kind: null, target: null },
    ]
    expect(recentUses(detail({ recent }), false)).toHaveLength(3)
    expect(recentUses(detail({ recent }), true).map((u) => u.outcome)).toEqual(['would_block', 'blocked'])
  })
})

const use = (at: string, over: Partial<PrivacyUse> = {}): PrivacyUse => ({
  at,
  plugin_id: 'weather',
  permission: MEMORY,
  outcome: 'allowed',
  origin_kind: 'plugin_self',
  target: null,
  ...over,
})

describe('mergeUses', () => {
  it('merges uses next to each other of one plugin and permission, with the first and last time', () => {
    const runs = mergeUses([use('2026-11-28T22:59:00Z'), use('2026-11-28T22:58:00Z'), use('2026-11-28T22:34:00Z')])
    expect(runs).toHaveLength(1)
    expect(runs[0]).toMatchObject({
      pluginId: 'weather',
      permission: MEMORY,
      count: 3,
      latest: '2026-11-28T22:59:00Z',
      earliest: '2026-11-28T22:34:00Z',
      outcome: 'allowed',
      originKind: 'plugin_self',
    })
  })

  it('breaks on another plugin, another permission, another outcome or another target in between', () => {
    const counts = (uses: PrivacyUse[]) => mergeUses(uses).map((run) => run.count)
    const a = use('2026-11-28T10:03:00Z')
    const b = use('2026-11-28T10:01:00Z')
    expect(counts([a, use('2026-11-28T10:02:00Z', { plugin_id: 'diary' }), b])).toEqual([1, 1, 1])
    expect(counts([a, use('2026-11-28T10:02:00Z', { permission: ENV }), b])).toEqual([1, 1, 1])
    expect(counts([a, use('2026-11-28T10:02:00Z', { outcome: 'would_block' }), b])).toEqual([1, 1, 1])
    // An observed denial and an enforced denial need separate labels.
    expect(counts([use('1', { outcome: 'would_block' }), use('0', { outcome: 'blocked' })])).toEqual([1, 1])
    expect(counts([use('2', { permission: NET, target: 'a.example' }), use('1', { permission: NET, target: 'b.example' })])).toEqual([1, 1])
    expect(counts([use('2', { permission: NET, target: 'a.example' }), use('1', { permission: NET, target: 'a.example' })])).toEqual([2])
  })

  it('keeps the origin only when every use of the run has it', () => {
    const [run] = mergeUses([use('2', { origin_kind: 'chat_tool' }), use('1', { origin_kind: 'plugin_self' })])
    expect(run!.count).toBe(2)
    expect(run!.originKind).toBeNull()
  })

  it('adds up the uses each record stands for, reading a missing or invalid count as 1', () => {
    const counts = (uses: PrivacyUse[]) => mergeUses(uses).map((run) => run.count)
    expect(counts([use('2', { count: 10 }), use('1', { count: 5 })])).toEqual([15])
    expect(counts([use('3', { count: 10 }), use('2'), use('1', { count: 5 })])).toEqual([16])
    expect(counts([use('1', { count: 10 })])).toEqual([10])
    expect(counts([use('2'), use('1')])).toEqual([2])
    expect(counts([use('3', { count: 0 }), use('2', { count: -4 }), use('1', { count: 2.5 })])).toEqual([3])
  })

  it('gives each run its own key', () => {
    const runs = mergeUses([use('1'), use('1', { plugin_id: 'diary' }), use('1')])
    expect(new Set(runs.map((run) => run.key)).size).toBe(3)
    expect(mergeUses([])).toEqual([])
  })
})

describe('formatRunTime', () => {
  const t = (key: string, params?: Record<string, unknown>) => `${key.split('.').pop()} ${params?.time ?? ''}`.trim()
  const local = (day: number, hour: number, minute: number) => new Date(2026, 10, day, hour, minute).toISOString()
  const now = new Date(2026, 10, 28, 23, 30)

  it('writes one time for one use and a span within a day', () => {
    expect(formatRunTime({ earliest: local(28, 22, 34), latest: local(28, 22, 34), count: 1 }, t, now)).toBe('today 22:34')
    expect(formatRunTime({ earliest: local(28, 22, 34), latest: local(28, 22, 59), count: 26 }, t, now)).toBe('today 22:34–22:59')
    const seconds = (s: number) => new Date(2026, 10, 28, 22, 34, s).toISOString()
    expect(formatRunTime({ earliest: seconds(10), latest: seconds(50), count: 2 }, t, now)).toBe('today 22:34')
  })

  it('writes each end with its offset when the clock was turned back inside the run', () => {
    const zone = process.env.TZ
    process.env.TZ = 'America/New_York'
    try {
      // 05:50Z and 06:10Z on 2026-11-01 are 01:50 EDT and 01:10 EST.
      const run = { earliest: '2026-11-01T05:50:00Z', latest: '2026-11-01T06:10:00Z', count: 3 }
      const text = formatRunTime(run, t, new Date('2026-11-01T12:00:00Z'))
      expect(text).toBe('today 01:50 (UTC-04:00)–today 01:10 (UTC-05:00)')
    } finally {
      if (zone === undefined) delete process.env.TZ
      else process.env.TZ = zone
    }
  })

  it('writes both ends when the run crosses midnight', () => {
    expect(formatRunTime({ earliest: local(27, 23, 50), latest: local(28, 0, 10), count: 3 }, t, now)).toBe('yesterday 23:50–today 00:10')
  })
})

describe('validOverview / validGroupDetail', () => {
  it('treats other shapes as missing', () => {
    expect(validOverview(overview())).toBe(true)
    expect(validOverview({ groups: [] })).toBe(false)
    expect(validOverview(null)).toBe(false)
    expect(validGroupDetail(detail())).toBe(true)
    expect(validGroupDetail({ group: 'memory', plugins: [] })).toBe(false)
    expect(validGroupDetail({ group: 'memory', plugins: [], recent: [], incomplete: [] })).toBe(false)
    expect(validGroupDetail(detail({ history: { since: null, covers_30d: false, last_use_since: null, last_use_covers_30d: false } }))).toBe(true)
  })
})
