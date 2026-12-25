/**
 * What the stand-in host (agency-mock.mjs) says of how much was used. The shapes are those of
 * `nekopower/host/usage_board.py`, the numbers are made up, the same ones each time.
 */
const HOUR = 3600
/** The same row of numbers for the same seed. */
function dice(seed) {
  let at = seed
  return () => {
    at = (at * 1664525 + 1013904223) % 4294967296
    return at / 4294967296
  }
}
const dayName = (date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
function midnightBack(now, back) {
  const date = new Date(now * 1000)
  date.setHours(0, 0, 0, 0)
  date.setDate(date.getDate() - back)
  return date
}

export function dailyAllowance(now, { pace = 0.8 } = {}) {
  const from = midnightBack(now, 0).getTime() / 1000
  const until = midnightBack(now, -1).getTime() / 1000
  const elapsed = (now - from) / (until - from)
  const share = pace === null ? 1 : Math.min(1, elapsed * pace)
  return {
    parts: [
      { of: 'requests', used: Math.round(1000 * share), limit: 1000 },
      { of: 'read', used: Math.round(20_000_000 * share * 0.72), limit: 20_000_000 },
      { of: 'written', used: Math.round(800_000 * share * 0.41), limit: 800_000 },
    ],
    tightest: 'requests', elapsed, resets_at: until, exceeded: share >= 1,
  }
}

/** What each kind says of what it uses; one that is not here says nothing. */
const REPORTS = { builtin: 'full', dsh: 'full', codex: 'context' }
/** `reports`: what this kind says of itself. */
export function meterOf(row, sessions, now, { daily = dailyAllowance(now), accounts = {} } = {}) {
  const account = row.account && accounts[row.runtime]?.find((each) => each.id === row.account.id)
  const own = account?.quota ? { id: account.id, name: account.name, quota: account.quota } : null
  const reports = REPORTS[row.runtime] ?? 'none'
  const helpers = sessions.filter((each) => each.parent_id === row.id && each.commission).map((each) => ({
    commission_id: each.commission.id, session_id: each.id, name: each.name, kind: each.runtime, preset: each.preset, status: each.commission.status,
    tokens: ['builtin', 'dsh'].includes(each.runtime) ? 236_400 : null, requests: ['builtin', 'dsh'].includes(each.runtime) ? 9 : null,
  }))
  if (reports !== 'full') {
    const context = reports === 'context' ? { used: 87_300, window: 258_400, compact_at: null, cached: null, fresh: null } : null
    return { kind: row.runtime, reports, context, speed: null, allowance: own && { commission: null, own, daily: null }, helpers }
  }
  const house = row.runtime === 'builtin'
  const roll = dice(7)
  const reused = [0, 0.71, 0.86, 0.9, 0.92, 0.94, 0.05, 0.88, 0.93, 0.95, 0.96, 0.96, 0.97, 0.97]
  return {
    kind: row.runtime, reports,
    context: { used: 122_000, window: 200_000, compact_at: house ? 170_000 : null, cached: 118_600, fresh: 3400 },
    speed: {
      turn: { rate: 41.3, written: 5120, seconds: 124 }, last: { rate: 48.2, written: 612, seconds: 12.7 },
      first_output_ms: 1240, first_output_avg_ms: 1810, thinking_seconds: 96, doing_seconds: 276,
      recent: reused.map((share, index) => ({ at: now - (reused.length - index) * 31, rate: index === reused.length - 1 ? 48.2 : Math.round((34 + roll() * 22) * 10) / 10, reused: share })),
    },
    allowance: row.commission ? {
      commission: { id: row.commission.id, title: row.commission.title, status: row.commission.status, used: 1_604_000, limit: 5_000_000, requests: 34, started_at: row.commission.started_at, ended_at: null },
      own: null, daily,
    } : { commission: null, own: null, daily },
    helpers,
  }
}
export const contextOf = (row) => (row.runtime === 'builtin'
  ? { parts: { messages: 71_200, tools: 21_400, rules: 8600, brief: 20_800, free: 48_000, reserve: 30_000 }, estimated: false }
  : { parts: null, estimated: false })

const THINGS = [
  { id: 'c-2', title: '把厨房加进总表，导出成表格文件', session: { id: 's-xiaodi', name: '猫小弟' }, kind: 'builtin' },
  { id: 'c-3', title: '量每个房间的箱数', session: { id: 's-dagong', name: '打工猫' }, kind: 'builtin' },
  { id: 'c-5', title: '查周六的风力', session: { id: 's-zhencha', name: '侦察猫' }, kind: 'dsh' },
]
export function usageOf(days, now, { daily = dailyAllowance(now), empty = false } = {}) {
  const roll = dice(41)
  const nowHour = new Date(now * 1000).getHours()
  const list = Array.from({ length: days }, (_, index) => {
    const back = days - 1 - index
    const kinds = { builtin: { requests: 0, tokens: 0 }, dsh: { requests: 0, tokens: 0 } }
    const hours = Array.from({ length: 24 }, (_each, hour) => {
      // Awake from nine to midnight, most in the afternoon; little on the weekend.
      const date = midnightBack(now, back)
      const weekend = [0, 6].includes(date.getDay())
      const busy = hour < 9 ? 0.03 : hour < 12 ? 0.55 : hour < 14 ? 0.35 : hour < 19 ? 0.95 : 0.5
      const luck = roll()
      const requests = empty || (back === 0 && hour > nowHour) || luck > busy * (weekend ? 0.45 : 1) + 0.04 ? 0
        : Math.round(4 + roll() * 34 * busy + (back === 1 && hour === 15 ? 62 : 0))
      const tokens = Math.round(requests * (31_000 + roll() * 52_000))
      const kind = roll() > 0.74 ? 'dsh' : 'builtin'
      kinds[kind].requests += requests
      kinds[kind].tokens += tokens
      return { requests, tokens }
    })
    return { day: dayName(midnightBack(now, back)), hours, kinds }
  })
  const sum = (pick) => list.reduce((all, day) => all + pick(day), 0)
  const total = { requests: sum((day) => day.hours.reduce((all, hour) => all + hour.requests, 0)), tokens: sum((day) => day.hours.reduce((all, hour) => all + hour.tokens, 0)) }
  const peak = list.flatMap((day) => day.hours.map((hour, at) => ({ ...hour, day: day.day, hour: at }))).sort((a, b) => b.tokens - a.tokens)[0]
  const things = (count, seed, bad, quiet) => {
    const fate = dice(seed)
    return Array.from({ length: count }, (_, index) => {
      const luck = fate()
      const thing = THINGS[index % THINGS.length]
      return { id: `c-old-${seed}-${index}`, title: thing.title, session_id: thing.session.id, outcome: luck < bad ? 'failed' : luck < bad + quiet ? 'quiet' : 'done', at: now - index * 3.1 * HOUR - fate() * HOUR }
    })
  }
  const kindOf = (kind, reports, recent) => {
    const requests = sum((day) => day.kinds[kind]?.requests ?? 0)
    const tokens = sum((day) => day.kinds[kind]?.tokens ?? 0)
    const outcomes = { done: 0, failed: 0, quiet: 0 }
    for (const each of recent) outcomes[each.outcome] += 1
    const known = reports === 'full'
    return { kind, reports, requests: known ? requests : null, tokens: known ? tokens : null, read: known ? Math.round(tokens * 0.985) : null, cached: known ? Math.round(tokens * 0.86) : null, written: known ? Math.round(tokens * 0.015) : null, outcomes, recent, own: null, cost: null }
  }
  return {
    since: midnightBack(now, days - 1).getTime() / 1000, until: now, days: list,
    total: { ...total, read: Math.round(total.tokens * 0.985), cached: Math.round(total.tokens * 0.86), written: Math.round(total.tokens * 0.015) },
    before: empty ? { requests: 0, tokens: 0 } : { requests: Math.round(total.requests * 1.31), tokens: Math.round(total.tokens * 1.42) },
    peak: total.requests ? { ...peak, commission: { id: 'c-2', title: THINGS[0].title, session_id: 's-xiaodi' } } : null,
    daily,
    kinds: empty ? [] : [kindOf('builtin', 'full', things(46, 5, 0.09, 0.07)), kindOf('dsh', 'full', things(19, 11, 0.16, 0.1)), kindOf('codex', 'context', things(7, 23, 0.1, 0.1))],
  }
}
/** The same thing with more to it than there is room for: many files, several helpers, and what it changed waits for the user. */
export function crowded(sessions, entries) {
  const mine = sessions.find((row) => row.id === 's-xiaodi')
  const helper = sessions.find((row) => row.id === 's-dagong')
  Object.assign(mine, { unlanded: true, tree: 'unlanded' })
  sessions.push(
    { ...helper, id: 's-liangchi', name: '量尺猫', runtime: 'dsh', commission: { ...helper.commission, id: 'c-8', title: '量一遍厨房的柜子' }, doing: '在量厨房的柜子' },
    { ...helper, id: 's-bijia', name: '比价猫', preset: 'scout', avatar: 'scout', runtime: 'codex', state: 'idle', commission: { ...helper.commission, id: 'c-9', title: '比三家搬家公司的价', status: 'done' }, doing: '比完了' },
  )
  const like = entries.find((entry) => entry.type === 'tool' && entry.commission === 'c-2' && entry.subject === 'tools/export.py')
  const at = entries.indexOf(like)
  const more = ['清单/厨房.txt', '清单/书房.txt', 'tools/rooms.py', 'tools/check.py', '说明/搬家当天怎么装车和卸车.md'].map((path, index) => ({
    ...like, id: `c-2:9${index}`, call_id: `more-${index}`, subject: path, at: like.at + 2 + index * 5, ended_at: like.at + 3 + index * 5,
    files: [{ path, status: index === 4 ? 'added' : 'modified', added: 4 + index * 3, deleted: index % 3, patch: `--- a/${path}\n+++ b/${path}\n@@ -1,3 +1,4 @@\n 第一行\n-第二行\n+第二行改过了\n+又多了一行\n 第三行\n` }],
  }))
  entries.splice(at + 1, 0, ...more)
  return {
    trees: [{
      id: 't-1', path: 'D:\\搬家\\.trees\\t-1', workdir: 'D:\\搬家\\.trees\\t-1', kind: 'git', state: 'held', rounds: 0, checks: 1, conflicts: [], reason: 'ask', project_dir: 'D:\\搬家', commission_id: 'c-2',
      session_id: 's-xiaodi', lanlan_name: 'YUI', project: '搬家清单', created_at: mine.last_active_at - 300, updated_at: mine.last_active_at, title: mine.commission.title, session_name: mine.name,
    }],
    pullRequest: { url: 'https://example.com/moving/pull/12', number: 12, state: 'open', checks: 'checksPending', review: 'reviewRequired' },
  }
}

const HOW_MANY = 170
export function requestsOf(params, now) {
  const roll = dice(97)
  const rows = []
  let context = 38_000
  let at = now - 40
  for (let index = 0; index < HOW_MANY; index += 1) rows.push({ index, luck: roll(), more: roll(), wrote: roll(), pause: roll() })
  const all = rows.reverse().map(({ index, luck, more, wrote }) => {
    // One of the latest too, so that it is seen without going far back.
    const compacted = context > 168_000 || index === 4
    if (compacted) context = 24_000
    const fresh = Math.round(900 + more * 6200)
    const missed = luck < 0.05
    const cached = missed || compacted ? Math.round(context * 0.06) : context
    const read = context + fresh
    const written = Math.round(120 + wrote * wrote * 2600)
    const thing = THINGS[Math.floor(index / 23) % THINGS.length]
    const seconds = Math.round((1.6 + written / 52 + (missed ? 3 : 0)) * 10) / 10
    context = read + written
    return {
      id: 5000 - index, kind: thing.kind, session: thing.session, commission: { id: thing.id, title: thing.title },
      read, cached, fresh: read - cached, written, thought: wrote > 0.4 ? Math.round(written * 0.4) : null, seconds, first_output_ms: Math.round(800 + luck * 1700), rate: Math.round((written / seconds) * 10) / 10,
      context: read, window: 200_000, model: thing.kind === 'dsh' ? 'deepseek-chat' : 'free-agent', part: luck > 0.985 ? 'aside' : 'work', fallback: luck > 0.955 && luck < 0.97, missed, compacted,
    }
  }).reverse()
  for (const [index, row] of all.entries()) {
    row.at = at
    at -= 14 + rows[index].pause * 90 + (index % 23 === 22 ? 5400 : 0)
  }
  const limit = Number(params.get('limit') ?? 60)
  const before = Number(params.get('before') ?? Infinity)
  const left = all.filter((row) => row.id < before && (!params.get('kind') || row.kind === params.get('kind')) && (!params.get('session') || row.session.id === params.get('session')))
  const page = left.slice(0, limit)
  return { requests: page, next: left.length > page.length ? page[page.length - 1].id : null }
}
