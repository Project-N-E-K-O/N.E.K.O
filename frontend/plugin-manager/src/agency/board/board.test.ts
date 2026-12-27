// @vitest-environment happy-dom
import { createPinia } from 'pinia'
import { computed, createApp, defineComponent, h, nextTick, reactive, ref, shallowRef, watchEffect, getCurrentInstance } from 'vue'
import ElementPlus from 'element-plus'
import type { Component } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { i18n } from '@/i18n'
import type { Journal } from '../journal/journal'
import type { JournalEntry, PlanEntry, SessionRow } from '../journal/types'
import { AGENCY_WORDS, provideWords } from '../words'
import type { Words } from '../words'
import { getCommissionArtifacts, getCommissionDiff, getCommissionFileDiff, getCommissionPlan, getFamiliarPullRequest, listWorktrees } from '@/api/console'
import ChangesPanel from './ChangesPanel.vue'
import { getContextParts, getMeter } from './client'
import ContextCard from './ContextCard.vue'
import { againstBefore, brief, dayWords, depthsOf, heading, partOf } from './days'
import HourGrid from './HourGrid.vue'
import { useMade } from './made'
import { useMeter } from './meter'
import { amountWords, countWords, shareWords, standingOf, toneOf } from './numbers'
import { paceWords } from './pace'
import OverviewBar from './OverviewBar.vue'
import OverviewCards from './OverviewCards.vue'
import SessionTrees from './SessionTrees.vue'
import { planOf, readTask, stepsShown, taskOf } from './task'
import type { TaskView } from './task'
import TaskPanel from './TaskPanel.vue'
import TrendLine from './TrendLine.vue'
import type { DailyAllowance, MeterHelper, SessionMeter, UsageCount, UsageDay, UsageOverview } from './types'

vi.mock('./client', async (load) => ({ ...(await load<typeof import('./client')>()), getContextParts: vi.fn(), getMeter: vi.fn(), getRequests: vi.fn(async () => ({ requests: [], next: null })), getUsage: vi.fn() }))
vi.mock('@/api/console', async (load) => ({ ...(await load<typeof import('@/api/console')>()), getCommissionDiff: vi.fn(), getCommissionFileDiff: vi.fn(), getFamiliarPullRequest: vi.fn(async () => ({ pull_request: null })), listWorktrees: vi.fn(async () => ({ worktrees: [] })), getCommissionPlan: vi.fn(), getCommissionArtifacts: vi.fn() }))
const query = vi.hoisted(() => ({}) as { view?: string })
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }), useRoute: () => ({ query }) }))

/** The words of a language, without a page. */
function wordsOf(locale: keyof typeof AGENCY_WORDS): Pick<Words, 't'> {
  const find = (key: string) => key.split('.').reduce<unknown>((at, name) => (at as Record<string, unknown>)[name], AGENCY_WORDS[locale]) as string
  return { t: (key, values = {}) => find(key).replace(/\{(\w+)\}/g, (_, name: string) => String(values[name])) }
}
const settle = async () => { for (let turn = 0; turn < 6; turn += 1) { await Promise.resolve(); await nextTick() } }
let unmount: (() => void) | null = null
function show(component: Component, props: Record<string, unknown>) {
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp(defineComponent({ setup: () => { provideWords(); return () => h(component, props) } }))
  app.use(i18n)
  app.use(createPinia())
  app.mount(host)
  unmount = () => { app.unmount(); host.remove() }
  return host
}
beforeEach(() => { (i18n.global.locale as unknown as { value: string }).value = 'zh-CN' })
afterEach(() => { unmount?.(); unmount = null; vi.clearAllMocks() })

describe('amounts', () => {
  it('are written as the language writes them', () => {
    expect([amountWords(122_400, 'zh-CN'), amountWords(55_675_000, 'zh-CN'), amountWords(122_400, 'en-US'), amountWords(950, 'zh-CN')]).toEqual(['12.2 万', '5568 万', '122K', '950'])
    expect([countWords(3400, 'zh-CN'), countWords(12_000, 'zh-CN'), countWords(3400, 'en-US')]).toEqual(['3400', '12,000', '3,400'])
  })
  it('never round something to nothing, nor nearly all to all', () => {
    expect([shareWords(0, 'en-US'), shareWords(0.001, 'en-US'), shareWords(0.997, 'en-US'), shareWords(1, 'en-US')]).toEqual(['0%', '<1%', '99%', '100%'])
    expect([toneOf(0.5), toneOf(0.8), toneOf(1)]).toEqual(['plain', 'high', 'full'])
  })
})

const DAY = 86_400
/** Of a day that began at 0: how much of it is over, and how much of what there is was used. */
const daily = (elapsed: number, share: number, more: Partial<DailyAllowance> = {}): DailyAllowance => ({
  parts: [{ of: 'requests', used: share * 1000, limit: 1000 }, { of: 'read', used: 1, limit: 1000 }],
  tightest: 'requests', elapsed, resets_at: DAY, exceeded: false, ...more,
})
describe('the pace of a day', () => {
  it('is measured by the part that is used up the furthest', () => {
    expect(standingOf(daily(0.5, 0.25), 0.5 * DAY)).toMatchObject({ share: 0.25, state: 'slow', goneAt: null })
    expect(standingOf(daily(0.5, 0.52), 0.5 * DAY)!.state).toBe('even')
  })
  it('says when it is used up as it goes: three quarters at noon last until four', () => {
    const standing = standingOf(daily(0.5, 0.75), 0.5 * DAY)!
    expect(standing.state).toBe('fast')
    expect(standing.goneAt! / 3600).toBeCloseTo(16)
  })
  it('foretells nothing just after midnight', () => {
    expect(standingOf(daily(0.01, 0.05), 0.01 * DAY)).toMatchObject({ state: 'even', goneAt: null })
  })
  it('is over where the host says so, whatever the amounts', () => {
    expect(standingOf(daily(0.5, 0.4, { exceeded: true }), 0.5 * DAY)!.state).toBe('gone')
  })
  it('has no nested sentence in any language', () => {
    for (const locale of Object.keys(AGENCY_WORDS) as (keyof typeof AGENCY_WORDS)[]) {
      const said = [daily(0.5, 0.2), daily(0.5, 0.5), daily(0.5, 0.75), daily(0.5, 1)].flatMap((of) => [true, false].map((short) => paceWords(standingOf(of, 0.5 * DAY)!, of, locale, wordsOf(locale), short)))
      for (const words of said) expect(words, locale).not.toMatch(/undefined|[{}]/)
      expect(new Set(said).size, locale).toBe(7)
    }
  })
})

const hours = (used: Record<number, number>): UsageCount[] => Array.from({ length: 24 }, (_, hour) => ({ requests: used[hour] ?? 0, tokens: (used[hour] ?? 0) * 1000 }))
const days: UsageDay[] = ['2026-12-22', '2026-12-23', '2026-12-24'].map((day, index) => ({ day, hours: hours(index === 1 ? { 9: 1, 14: 2, 15: 900 } : index === 2 ? { 10: 3, 11: 4 } : {}), kinds: {} }))
describe('the days', () => {
  it('are called today and yesterday, and by the day of the week before that', () => {
    expect(days.map(({ day }) => dayWords(day, days, 'zh-CN', wordsOf('zh-CN')))).toEqual(['周二', '昨天', '今天'])
    expect(heading(dayWords('2026-12-22', days, 'es', wordsOf('es'), 'long'), 'es')).toBe('Martes')
    expect([3, 6, 12, 13, 18].map(partOf)).toEqual(['night', 'morning', 'noon', 'afternoon', 'evening'])
  })
  it('have their squares by rank: one hour with far more than the others leaves them their colors', () => {
    const depths = depthsOf(days, 'requests')
    expect([depths[1]![9], depths[1]![14], depths[2]![10], depths[2]![11], depths[1]![15]]).toEqual([1, 2, 3, 4, 5])
    expect(depths[0]!.every((depth) => depth === 0)).toBe(true)
  })
  it('compare with those before only where there is something to compare', () => {
    const with_ = (tokens: number, before: number) => againstBefore({ total: { requests: tokens, tokens, read: 0, cached: 0, written: 0 }, before: { requests: before, tokens: before } })
    expect([with_(0, 5), with_(5, 0), with_(100, 50), with_(50, 100), with_(100, 95)]).toEqual(['nothing', 'first', 'more', 'less', 'same'])
  })
  it('cut a title short without leaving half a clause', () => {
    expect(brief('把厨房加进总表，导出成表格文件', 'zh-CN')).toBe('把厨房加进总表…')
    expect(brief('Pack', 'en-US')).toBe('Pack')
  })
})

let last = 0
const plan = (turn: string, at: number, ...steps: [string, PlanEntry['steps'][number]['status']][]) => ({ id: `p${last += 1}`, type: 'plan', turn, at, steps: steps.map(([text, status]) => ({ text, status })) }) as unknown as JournalEntry
const did = (turn: string, at: number, tool_kind = 'read') => ({ id: `t${last += 1}`, type: 'tool', turn, at, ended_at: at + 1, tool_kind, state: 'ok', subject: 'a.txt' }) as unknown as JournalEntry
const turn = (id: string, at: number, ended_at: number | null) => ({ id, type: 'turn', turn: id, at, ended_at, end: ended_at === null ? null : 'done' }) as unknown as JournalEntry
describe('the plan, and what was done in each step of it', () => {
  it('gives what lies between two lists to the step it was at then', () => {
    const look = did('u1', 5)
    const entries = [turn('u1', 0, 100), look, plan('u1', 10, ['read', 'in_progress'], ['write', 'pending']), did('u1', 12), did('u1', 20), plan('u1', 40, ['read', 'completed'], ['write', 'in_progress']), did('u1', 50, 'edit')]
    const { steps, before, past } = planOf(entries)
    expect(before).toEqual([look])
    expect(past).toEqual([])
    expect(steps.map(({ text, seconds, did: done, since }) => [text, seconds, done.length, since])).toEqual([['read', 30, 2, null], ['write', 60, 1, null]])
    // It leads to the list that began the step, or to the first thing done in it.
    expect(steps[0]!.place).toEqual({ turn: 'u1', entry: entries[3]!.id })
  })
  it('leaves out what is done once every step is: it belongs to none, least of all to the time before', () => {
    const { steps, before } = planOf([turn('u1', 0, 20), plan('u1', 1, ['read', 'in_progress']), did('u1', 2), plan('u1', 3, ['read', 'completed']), did('u1', 4)])
    expect(before).toEqual([])
    expect(steps.map(({ did: done, seconds }) => [done.length, seconds])).toEqual([[1, 2]])
  })
  it('stops with a turn that is over, also where the first entry of that was not read', () => {
    const hold = (id: string, at: number, ended_at: number, ...entries: JournalEntry[]) => ({ id, outline: { value: { commission: 'c1', at, ended_at, steps: 0, kinds: {} } }, entries: { value: entries }, loaded: { value: false }, view: { value: { briefs: [], at, endedAt: ended_at } } })
    const secondsOf = (...turns: ReturnType<typeof hold>[]) => taskOf({ turns: { value: turns } } as unknown as Journal, 'c1')!.steps.map(({ seconds, since }) => [seconds, since])
    expect(secondsOf(hold('u1', 0, 40, plan('u1', 10, ['read', 'in_progress'])))).toEqual([[30, null]])
    // Of the next turn nothing of the plan is known yet: what lies between the two is nobody's time all the same.
    expect(secondsOf(hold('u1', 0, 30, plan('u1', 10, ['read', 'in_progress'])), hold('u2', 1000, 1030, did('u2', 1020)))).toEqual([[50, null]])
  })
  it('counts what it did, and not its lists and questions, read or not', () => {
    const entries = [turn('u1', 0, 30), plan('u1', 1, ['read', 'in_progress']), did('u1', 2), did('u1', 3, 'todo'), did('u1', 4)]
    const outline = { commission: 'c1', steps: 7, kinds: { read: 1, todo: 2, thinking: 1, ask: 2 } }
    const journal = (loaded: boolean) => ({ turns: { value: [{ id: 'u1', outline: { value: outline }, entries: { value: loaded ? entries : [] }, loaded: { value: loaded }, view: { value: { briefs: [], at: 0, endedAt: 30 } } }] } }) as unknown as Journal
    expect([true, false].map((loaded) => taskOf(journal(loaded), 'c1')!.acts)).toEqual([2, 2])
  })
  it('shows the step it is at, wherever in the list that is', () => {
    const steps = Array.from({ length: 9 }, (_, index) => ({ text: String(index), status: index === 8 ? 'in_progress' as const : 'pending' as const }))
    expect(stepsShown(steps, 7).shown.map(({ text }) => text)).toEqual(['2', '3', '4', '5', '6', '7', '8'])
  })
  it('counts nobody’s time between two turns', () => {
    const { steps } = planOf([turn('u1', 0, 30), plan('u1', 10, ['read', 'in_progress']), turn('u2', 1000, null), did('u2', 1005), plan('u2', 1010, ['read', 'completed'], ['write', 'in_progress'])])
    expect(steps.map(({ seconds, since }) => [seconds, since])).toEqual([[30, null], [null, 1010]])
  })
  it('keeps a list that was rewritten, and says which of its steps are gone; ticking one off is no change', () => {
    const { steps, past } = planOf([turn('u1', 0, null), plan('u1', 1, ['read', 'in_progress'], ['CSV', 'pending']), plan('u1', 2, ['read', 'completed'], ['CSV', 'in_progress']), plan('u1', 3, ['read', 'completed'], ['table', 'in_progress'])])
    expect(steps.map(({ text }) => text)).toEqual(['read', 'table'])
    expect(past.map(({ until, steps: was }) => [until, was.map(({ text, dropped }) => [text, dropped])])).toEqual([[3, [['read', false], ['CSV', true]]]])
  })
  it('leads from a step to where it was done', async () => {
    const task = { told: 'x', ...planOf([turn('u1', 0, null), did('u1', 1), plan('u1', 2, ['read', 'in_progress'], ['write', 'pending']), did('u1', 3)]), acts: 2, from: 0, to: null, files: [], patches: new Map(), made: [], madeAt: 0 } as TaskView
    const seen = vi.fn()
    const host = show(TaskPanel, { task, plan: '', onShow: seen })
    host.querySelector<HTMLElement>('[data-step="in_progress"]')!.click()
    expect(seen).toHaveBeenCalledWith(task.steps[0]!.place)
    host.querySelector<HTMLElement>('[data-testid="task-before"]')!.click()
    expect(seen).toHaveBeenLastCalledWith({ turn: 'u1', entry: task.before[0]!.id })
    // One it did nothing for yet leads nowhere.
    expect(host.querySelector('[data-step="pending"]')!.tagName).toBe('DIV')
  })
})

describe('what came of the work, a line each', () => {
  const NOON = DAY / 2
  const helper = (status: string, at = 1): MeterHelper => ({ commission_id: `h${at}`, session_id: null, name: `n${at}`, kind: 'builtin', preset: 'x', status, tokens: null, requests: null })
  const task = { told: 'x', steps: [], before: [], past: [], acts: 1, from: 0, to: 60, files: [], patches: new Map(), made: [], madeAt: 0 } as TaskView
  const mount = (meter: Partial<SessionMeter>, more: Partial<TaskView> = {}, fresh = false) => show(OverviewCards, {
    row: { id: 's1', commission: { id: 'c1', title: 'x' } } as SessionRow, task: { ...task, ...more }, planned: false, fresh,
    meter: { kind: 'builtin', reports: 'full', context: null, speed: null, allowance: null, helpers: [], ...meter },
  })
  const line = (host: HTMLElement, part: string) => { const said = host.querySelector<HTMLElement>(`[data-testid="board-${part}"] .quiet__said`); return said && [said.textContent!.trim(), said.dataset.tone ?? ''] }
  const used = (share: number) => ({ id: 'c1', title: 'x', status: 'working', used: share * 100, limit: 100, requests: 1, started_at: 0, ended_at: null })
  beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(NOON * 1000) })
  afterEach(() => { vi.useRealTimers() })

  it('leaves out what there is nothing of', () => {
    const host = mount({})
    expect(['changes', 'helpers', 'made', 'usage'].map((part) => line(host, part))).toEqual([null, null, null, null])
  })
  it('says how many are at it, and in color only what wants the user', () => {
    const tag = AGENCY_WORDS['zh-CN']
    const busy = mount({ helpers: [helper('working'), helper('done', 2)] })
    expect(line(busy, 'helpers')).toEqual([tag.home.tag.busy.replace('{count}', '1'), ''])
    unmount!()
    expect(line(mount({ helpers: [helper('done'), helper('done', 2)] }), 'helpers')).toEqual([tag.board.overview.count.replace('{count}', '2'), ''])
    unmount!()
    expect(line(mount({ helpers: [helper('working'), helper('blocked', 2)] }), 'helpers')).toEqual([tag.board.overview.stuck.replace('{count}', '1'), 'warn'])
    unmount!()
    // One that waits for an answer goes before one that is stuck.
    expect(line(mount({ helpers: [helper('blocked'), helper('waiting_user', 2)] }), 'helpers')).toEqual([tag.board.overview.asking.replace('{count}', '1'), 'warn'])
  })
  it('gives the number that stands under the input, and the day’s where that is what runs out', () => {
    expect(line(mount({ allowance: { commission: used(0.32), daily: daily(0.5, 0.4) } }), 'usage')).toEqual(['32%', ''])
    unmount!()
    expect(line(mount({ allowance: { commission: used(0.32), daily: daily(0.5, 1, { exceeded: true }) } }), 'usage')).toEqual(['今天 100%', 'warn'])
    unmount!()
    expect(line(mount({ allowance: { commission: used(0.9), daily: daily(0.5, 1, { exceeded: true }) } }), 'usage')).toEqual(['90%', 'warn'])
  })
  it('has what is left of its account, and a way to what is counted apart where nothing is known of the plan', () => {
    const own = (...pools: [id: string, used: number][]) => ({ commission: null, daily: null, own: { id: 'a', name: 'x', quota: { read_at: NOON, pools: pools.map(([id, used_percent]) => ({ id, label: id, state: 'available' as const, meters: [{ id: 'm', label: '', used_percent, window: 'P7D', resets_at: null, status: null }] })) } } })
    expect(line(mount({ kind: 'codex', allowance: own(['codex', 91]) }), 'usage')).toEqual(['还剩 9%', 'warn'])
    unmount!()
    const apart = mount({ kind: 'claude-code', allowance: own(['seven_day_fable', 91]) })
    expect(apart.querySelector('[data-testid="board-usage"]')).not.toBeNull()
    expect(apart.textContent).not.toContain('还剩 9%')
    unmount!()
    expect(mount({ kind: 'codex', allowance: own() }).querySelector('[data-testid="board-usage"]')).toBeNull()
  })
  it('is a card again once it is opened: her helpers by their faces, and what was added and taken away in all', async () => {
    const files = [{ path: 'a.py', status: 'modified', added: 3, deleted: 1 }, { path: 'b.py', status: 'modified', added: 7, deleted: 2 }] as unknown as TaskView['files']
    const host = mount({ helpers: [helper('working')] }, { files })
    const head = (part: string) => host.querySelector<HTMLElement>(`[data-testid="board-${part}"] .quiet__head`)!
    const { opened } = await import('./overview')
    try {
      expect(host.querySelector('.quiet.is-open')).toBeNull()
      expect(head('changes').textContent).not.toContain('+10')
      head('changes').click()
      head('helpers').click()
      await vi.advanceTimersByTimeAsync(400)
      expect(host.querySelectorAll('.quiet.is-open')).toHaveLength(2)
      expect(head('changes').textContent).toContain('+10−3')
      expect(host.querySelectorAll('[data-testid="board-helpers"] .nk-fam')).toHaveLength(1)
      head('helpers').click()
      await vi.advanceTimersByTimeAsync(800)
      expect(host.querySelectorAll('[data-testid="board-helpers"] .nk-fam')).toHaveLength(0)
    } finally {
      Object.assign(opened, { changes: false, helpers: false })
    }
  })
  it('marks what was handed over and not looked at', () => {
    const made = [{ name: 'a.png' }] as unknown as TaskView['made']
    expect(line(mount({}, { made, madeAt: 7 }), 'made')).toEqual(['1 件', ''])
    unmount!()
    expect(line(mount({}, { made, madeAt: 7 }, true), 'made')).toEqual(['1 件', 'new'])
  })
})

describe('what it remembers', () => {
  const context = { used: 100, window: 200, compact_at: null, cached: 90, fresh: 10 }
  it('names rules and brief together where the kind counts them together, and leaves none out', async () => {
    vi.mocked(getContextParts).mockResolvedValue({ parts: { messages: 60, tools: 20, rules: null, brief: 20, free: 80, reserve: 20 }, estimated: false })
    const host = show(ContextCard, { session: 's1', context })
    await settle()
    expect(host.querySelector('[data-part="rules"]')).toBeNull()
    expect(host.querySelector('[data-part="brief"]')!.textContent).toContain(AGENCY_WORDS['zh-CN'].board.context.briefAndRules)
  })
  it('reads its parts anew with every request, and lets go of an answer that comes late', async () => {
    const parts = (messages: number) => ({ parts: { messages, tools: 20, rules: 1, brief: 20, free: 80, reserve: 20 }, estimated: false })
    const answers: ((of: ReturnType<typeof parts>) => void)[] = []
    vi.mocked(getContextParts).mockReset().mockImplementation(() => new Promise((resolve) => { answers.push(resolve) }))
    const at = ref(context)
    const host = show(defineComponent({ setup: () => () => h(ContextCard, { session: 's1', context: at.value }) }), {})
    at.value = { ...context, used: 150 }
    await settle()
    expect(answers).toHaveLength(2)
    answers[1]!(parts(110))
    answers[0]!(parts(60))
    await settle()
    expect(host.querySelector('[data-part="messages"]')!.textContent).toContain('110')
    // Read anew, and come to the same number: its parts may be others all the same.
    at.value = { ...at.value }
    await settle()
    expect(answers).toHaveLength(3)
    answers[2]!(parts(120))
    await settle()
    expect(host.querySelector('[data-part="messages"]')!.textContent).toContain('120')
    // Those of before do not stand under a number that is newer.
    vi.mocked(getContextParts).mockRejectedValueOnce(new Error('gone'))
    at.value = { ...context, used: 160 }
    await settle()
    expect(host.querySelector('[data-part="messages"]')).toBeNull()
  })
})

describe('what it changed, file by file', () => {
  const words = AGENCY_WORDS['zh-CN'].board
  const row = { id: 's1', unlanded: null } as unknown as SessionRow
  const task = { files: [], patches: new Map() } as unknown as TaskView
  const patch = '@@ -1 +1 @@\n-old\n+new\n'
  beforeEach(() => { vi.stubGlobal('IntersectionObserver', undefined) })
  afterEach(() => { vi.unstubAllGlobals() })
  it('reads every one of them, however many, and one that fails keeps no other from it', async () => {
    const files = Array.from({ length: 45 }, (_, index) => ({ path: `f${index}.py`, status: 'M', additions: 1, deletions: 1 }))
    vi.mocked(getCommissionDiff).mockResolvedValue({ available: true, files, truncated: true })
    let down = true
    vi.mocked(getCommissionFileDiff).mockImplementation(async (_, path) => {
      if (path === 'f3.py' && down) throw new Error('down')
      if (path === 'f4.py') return { path, patch, truncated: true }
      if (path === 'f5.py') return { path, patch: '', truncated: true, omitted_by_budget: true }
      return { path, patch }
    })
    const host = show(ChangesPanel, { row, commission: 'c1', task })
    const of = (path: string) => host.querySelector<HTMLElement>(`[data-file="${path}"]`)!
    await vi.waitFor(() => expect(host.querySelectorAll('[data-state="read"], [data-state="unread"]')).toHaveLength(45))
    expect(host.querySelectorAll('[data-testid="step-diff"]')).toHaveLength(43)
    expect(of('f44.py').querySelector('[data-testid="step-diff"]')).not.toBeNull()
    expect(of('f4.py').textContent).toContain(words.overview.cut)
    expect(of('f5.py').textContent).toContain(words.overview.tooLarge)
    expect(host.textContent).toContain(words.overview.partly)
    expect(host.textContent).not.toContain(words.overview.noPatch)
    expect(of('f3.py').textContent).toContain(words.overview.unread)
    down = false
    of('f3.py').querySelector('button')!.click()
    await vi.waitFor(() => expect(of('f3.py').querySelector('[data-testid="step-diff"]')).not.toBeNull())
  })
})

describe('the record of a long commission', () => {
  it('is read one turn at a time, the latest first', async () => {
    const turns = ['u1', 'u2', 'u3', 'u4'].map((id) => ({ id, outline: ref({ commission: 'c1' }), view: ref({}), loaded: ref(id === 'u3'), failed: ref(false) }))
    const asked: string[] = []
    const journal = { turns: { value: turns }, ensure: async (id: string) => { asked.push(id) } } as unknown as Journal
    const stop = watchEffect(() => readTask(journal, 'c1'))
    try {
      expect(asked).toEqual(['u4'])
      turns[3]!.loaded.value = true
      await settle()
      expect(asked).toEqual(['u4', 'u2'])
      // One that cannot be read keeps none before it from being read.
      turns[1]!.failed.value = true
      await settle()
      expect(asked).toEqual(['u4', 'u2', 'u1'])
    } finally {
      stop()
    }
  })
})

describe('the plan the user agreed to', () => {
  const agreed = (content: string) => ({ available: true, content, truncated: false, approved_at: 5 })
  const proposed = (content: string) => ({ ...agreed(content), approved_at: null })
  const task = { told: 'x', steps: [], before: [], past: [], acts: 1, from: 0, to: null, files: [], patches: new Map(), made: [], madeAt: 0 } as TaskView
  it('is shown once they agreed, never while they are asked, and as they agreed to it', async () => {
    const at = reactive({ status: 'working', acts: 1 })
    vi.mocked(getCommissionPlan).mockReset().mockResolvedValue({ available: false, content: '' })
    const host = show(defineComponent({ setup: () => () => h(OverviewBar, {
      row: { id: 's1', commission: { id: 'c1', title: 'x', status: at.status } } as SessionRow, task: { ...task, acts: at.acts }, meter: null, fresh: false, panel: 'task',
    }) }), {})
    const says = async (change: Partial<typeof at>, found: Awaited<ReturnType<typeof getCommissionPlan>>) => {
      vi.mocked(getCommissionPlan).mockResolvedValue(found)
      Object.assign(at, change)
      await settle()
      return host.textContent!
    }
    expect(await says({ status: 'waiting_user' }, proposed('first'))).not.toContain('first')
    // Sent back, and put to them again.
    expect(await says({ status: 'working' }, proposed('first'))).not.toContain('first')
    expect(await says({ status: 'waiting_user' }, proposed('second'))).not.toContain('second')
    // They agreed; that is written down only after it is at work again.
    expect(await says({ status: 'working' }, proposed('second'))).not.toContain('second')
    expect(await says({ acts: 2 }, agreed('second'))).toContain('second')
    const reads = vi.mocked(getCommissionPlan).mock.calls.length
    await says({ acts: 3 }, agreed('second'))
    expect(getCommissionPlan).toHaveBeenCalledTimes(reads)
    // It may think for long before it does the next thing: looked at again after a while all the same, until it is settled.
    vi.useFakeTimers()
    try {
      Object.assign(at, { status: 'waiting_user' })
      vi.mocked(getCommissionPlan).mockResolvedValue(proposed('third'))
      await vi.advanceTimersByTimeAsync(10)
      const asked = vi.mocked(getCommissionPlan).mock.calls.length
      await vi.advanceTimersByTimeAsync(90_000)
      expect(getCommissionPlan).toHaveBeenCalledTimes(asked)
      Object.assign(at, { status: 'working' })
      await vi.advanceTimersByTimeAsync(10)
      expect(host.textContent).not.toContain('third')
      vi.mocked(getCommissionPlan).mockResolvedValue(agreed('third'))
      await vi.advanceTimersByTimeAsync(31_000)
      expect(host.textContent).toContain('third')
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('what it handed over', () => {
  it('is read from the record of the commission, anew when that ends, and is as new as the report it came with', async () => {
    const row = reactive({ commission: { id: 'c1', status: 'working' } }) as unknown as SessionRow
    vi.mocked(getCommissionArtifacts).mockReset().mockResolvedValue({ items: [] })
    let made!: ReturnType<typeof useMade>
    show(defineComponent({ setup: () => { made = useMade(() => row, () => true); return () => null } }), {})
    await settle()
    expect(made.value).toEqual([])
    vi.mocked(getCommissionArtifacts).mockResolvedValue({ items: [{ artifact_id: 'a0-1', name: 'pic.png', mime: 'image/png', size_bytes: 9, exists: true }, { artifact_id: 'a1-2', name: 'gone.png', mime: 'image/png', exists: false }] })
    row.commission!.status = 'done'
    await settle()
    expect(made.value).toEqual([{ id: 'a0-1', name: 'pic.png', mime: 'image/png', bytes: 9 }])
    // A commission that is over changes no more: what could not be read is read again all the same, once.
    vi.useFakeTimers()
    try {
      vi.mocked(getCommissionArtifacts).mockRejectedValueOnce(new Error('down'))
      Object.assign(row, { commission: { id: 'c2', status: 'done' } })
      await vi.advanceTimersByTimeAsync(10)
      expect(made.value).toEqual([])
      const reads = vi.mocked(getCommissionArtifacts).mock.calls.length
      await vi.advanceTimersByTimeAsync(31_000)
      expect(made.value).toHaveLength(1)
      await vi.advanceTimersByTimeAsync(120_000)
      expect(getCommissionArtifacts).toHaveBeenCalledTimes(reads + 1)
    } finally {
      vi.useRealTimers()
    }
    // The journal's own reports name nothing.
    const report = (cursor: number, status: string) => ({ id: `r${cursor}`, type: 'report', turn: 'u1', at: 1, cursor, status, text: '', artifacts: [] }) as unknown as JournalEntry
    const journal = { turns: { value: [{ id: 'u1', outline: { value: { commission: 'c1' } }, entries: { value: [turn('u1', 0, 9), report(3, 'progress'), report(7, 'done'), report(8, 'progress')] }, loaded: { value: true }, view: { value: { briefs: [], at: 0, endedAt: 9 } } }] } } as unknown as Journal
    expect([taskOf(journal, 'c1', made.value)!, taskOf(journal, 'c1')!].map((task) => [task.made.length, task.madeAt])).toEqual([[1, 7], [0, 0]])
    // What it was given, and not what was said to an earlier one before that; of one whose beginning is not here, the first there is.
    const { view } = journal.turns.value[0]!
    const told = (...briefs: object[]) => { Object.assign(view.value, { briefs }); return taskOf(journal, 'c1')!.told }
    expect([told({ text: '留着标志', earlier: true }, { text: '用绿色', given: true }), told({ text: '改成蓝的' }), told()]).toEqual(['用绿色', '改成蓝的', ''])
  })
})

describe('what it changed, while the panel is open', () => {
  it('is read again once the commission is over, and once its copy was merged', async () => {
    const task = { told: 'x', steps: [], before: [], past: [], acts: 1, from: 0, to: 60, files: [], patches: new Map(), made: [], madeAt: 0 } as TaskView
    vi.stubGlobal('IntersectionObserver', undefined)
    const row = reactive({ id: 's1', project: 'p', tree: null as SessionRow['tree'], commission: { id: 'c1', status: 'working' } })
    const kept = (additions: number) => ({ available: true, files: [{ path: 'a.py', status: 'M', additions, deletions: 0 }] })
    vi.mocked(getCommissionDiff).mockReset().mockResolvedValue({ available: false, files: [] })
    vi.mocked(getCommissionFileDiff).mockReset().mockImplementation(async (_, path) => ({ path, patch: '@@ -0,0 +1 @@\n+first\n' }))
    try {
      const host = show(defineComponent({ setup: () => () => h(ChangesPanel, { row: { ...row, commission: { ...row.commission } } as unknown as SessionRow, commission: 'c1', task }) }), {})
      await settle()
      expect(host.querySelector('[data-file]')).toBeNull()
      row.commission.status = 'waiting_user'
      await settle()
      expect(getCommissionDiff).toHaveBeenCalledTimes(1)
      vi.mocked(getCommissionDiff).mockResolvedValue(kept(1))
      row.commission.status = 'done'
      row.tree = 'held'
      await settle()
      expect(host.querySelector('[data-file="a.py"]')!.textContent).toContain('first')
      vi.mocked(getCommissionDiff).mockResolvedValue(kept(1))
      vi.mocked(getCommissionFileDiff).mockImplementation(async (_, path) => ({ path, patch: '@@ -0,0 +1 @@\n+merged\n' }))
      row.tree = null
      await settle()
      expect(host.querySelector('[data-file="a.py"]')!.textContent).toContain('merged')
    } finally {
      vi.unstubAllGlobals()
    }
  })
})

describe('what it left in a copy of its own', () => {
  it('is read anew when that stands otherwise, and an answer that comes late is let go of', async () => {
    const answers: ((number: number) => void)[] = []
    vi.mocked(getFamiliarPullRequest).mockReset().mockImplementation(() => new Promise((resolve) => { answers.push((number) => resolve({ pull_request: { number, url: 'https://x.test', state: 'open' } } as unknown as Awaited<ReturnType<typeof getFamiliarPullRequest>>)) }))
    const row = reactive({ id: 's1', project: 'p', tree: 'held' })
    const host = show(defineComponent({ setup: () => () => h(SessionTrees, { row: { ...row } as unknown as SessionRow }) }), {})
    row.tree = 'kept'
    await settle()
    expect(answers).toHaveLength(2)
    answers[1]!(22)
    await settle()
    answers[0]!(11)
    await settle()
    const said = host.querySelector('[data-testid="familiar-pull-request"]')!.textContent!
    expect(said).toContain('22')
    expect(said).not.toContain('11')
    // Of two copies the other one may have changed, in another window: its row says nothing of that.
    window.dispatchEvent(new Event('focus'))
    await settle()
    expect(answers).toHaveLength(3)
    unmount!()
    unmount = null
    window.dispatchEvent(new Event('focus'))
    expect(answers).toHaveLength(3)
  })
  it('says that the copy could not be read, apart from its pull request, and reads it again when asked to', async () => {
    vi.mocked(getFamiliarPullRequest).mockReset().mockResolvedValue({ pull_request: null } as Awaited<ReturnType<typeof getFamiliarPullRequest>>)
    vi.mocked(listWorktrees).mockRejectedValueOnce(new Error('down')).mockRejectedValueOnce(new Error('down'))
    const none = show(SessionTrees, { row: { id: 's1', project: 'p', tree: null } })
    await settle()
    expect(none.querySelector('[data-testid="trees-lost"]')).toBeNull()
    unmount!()
    const host = show(SessionTrees, { row: { id: 's1', project: 'p', tree: 'held' } })
    await settle()
    expect(host.querySelector('[data-testid="familiar-pull-request"]')).toBeNull()
    host.querySelector<HTMLElement>('[data-testid="trees-lost"] button')!.click()
    await settle()
    expect(host.querySelector('[data-testid="trees-lost"]')).toBeNull()
  })
  it('shows what became of one of two copies in another window, once the user comes back', async () => {
    const copy = (id: string, state: string) => ({ id, state, path: `/${id}`, workdir: `/${id}`, project_dir: '/p', session_id: 's1', commission_id: null, title: id, reason: '', conflicts: [], rounds: 0, checks: 0 })
    const list = (...copies: ReturnType<typeof copy>[]) => ({ worktrees: copies }) as unknown as Awaited<ReturnType<typeof listWorktrees>>
    vi.mocked(getFamiliarPullRequest).mockReset().mockResolvedValue({ pull_request: null } as Awaited<ReturnType<typeof getFamiliarPullRequest>>)
    vi.mocked(listWorktrees).mockResolvedValueOnce(list(copy('t1', 'held'), copy('t2', 'held'))).mockResolvedValueOnce(list(copy('t1', 'held'), copy('t2', 'kept')))
    const host = show(SessionTrees, { row: { id: 's1', project: 'p', tree: 'held' } })
    const canBeKept = () => [...host.querySelectorAll<HTMLElement>('[data-tree]')].map((each) => [each.dataset.tree, each.querySelector('[data-testid="tree-keep"]') !== null])
    await settle()
    expect(canBeKept()).toEqual([['t1', true], ['t2', true]])
    window.dispatchEvent(new Event('focus'))
    await settle()
    expect(canBeKept()).toEqual([['t1', true], ['t2', false]])
  })
  it('keeps a copy it is asked about, whatever a reading of them in between says, and lets it go once that is over', async () => {
    const copy = (state: string) => ({ id: 't1', state, path: '/t1', workdir: '/t1', project_dir: '/p', session_id: 's1', commission_id: null, title: 't1', reason: 'pr_approval', conflicts: [], rounds: 0, checks: 0, pr_asked: true, pr_target: { remote: 'origin', base_branch: 'main', repository: 'x/y' } })
    const list = (...copies: ReturnType<typeof copy>[]) => ({ worktrees: copies }) as unknown as Awaited<ReturnType<typeof listWorktrees>>
    vi.mocked(getFamiliarPullRequest).mockReset().mockResolvedValue({ pull_request: null } as Awaited<ReturnType<typeof getFamiliarPullRequest>>)
    vi.mocked(listWorktrees).mockResolvedValueOnce(list(copy('held'))).mockResolvedValue(list(copy('landing')))
    const host = show(defineComponent({ setup: () => { getCurrentInstance()!.appContext.app.use(ElementPlus); return () => h(SessionTrees, { row: { id: 's1', project: 'p', tree: 'held' } as unknown as SessionRow }) } }), {})
    await settle()
    host.querySelector<HTMLElement>('[data-testid="tree-land-instead"]')!.click()
    await settle()
    window.dispatchEvent(new Event('focus'))
    await settle()
    expect(host.querySelector('[data-tree="t1"]')).not.toBeNull()
    document.querySelector<HTMLElement>('.el-dialog__footer .is-text')!.click()
    await settle()
    await settle()
    expect(host.querySelector('[data-tree="t1"]')).toBeNull()
  })
  it('leads to the changes, though no file of it is known, and stays there while its pull request is open', async () => {
    const words = AGENCY_WORDS['zh-CN'].board.overview
    const task = { told: 'x', steps: [], before: [], past: [], acts: 1, from: 0, to: 60, files: [], patches: new Map(), made: [], madeAt: 0 } as TaskView
    const cards = (tree: SessionRow['tree']) => show(OverviewCards, { row: { id: 's1', tree, commission: { id: 'c1', title: 'x' } }, task, meter: null, planned: false, fresh: false })
    expect(cards('kept').querySelector('[data-testid="board-changes"] .quiet__said')!.textContent).toBe(words.unmerged)
    unmount!()
    expect(cards(null).querySelector('[data-testid="board-changes"]')).toBeNull()
    unmount!()
    vi.mocked(getCommissionDiff).mockResolvedValue({ available: false, files: [] })
    vi.mocked(getFamiliarPullRequest).mockResolvedValue({ pull_request: { number: 7, url: 'https://x.test/7', state: 'open' } } as unknown as Awaited<ReturnType<typeof getFamiliarPullRequest>>)
    const host = show(ChangesPanel, { row: { id: 's1', project: 'p', unlanded: false, tree: 'pr_open' }, commission: 'c1', task })
    await settle()
    expect(host.querySelector('[data-testid="familiar-pull-request"]')!.textContent).toContain('7')
  })
  it('says that its pull request could not be read, and reads it again when asked to', async () => {
    vi.mocked(listWorktrees).mockResolvedValue({ worktrees: [] } as unknown as Awaited<ReturnType<typeof listWorktrees>>)
    vi.mocked(getFamiliarPullRequest).mockRejectedValueOnce(new Error('down')).mockResolvedValue({ pull_request: null } as Awaited<ReturnType<typeof getFamiliarPullRequest>>)
    const host = show(SessionTrees, { row: { id: 's1', project: 'p' } })
    await settle()
    const said = host.querySelector('[data-testid="familiar-pull-request"]')
    expect(said).not.toBeNull()
    said!.querySelector<HTMLElement>('.pull-request__act')!.click()
    await settle()
    expect(host.querySelector('[data-testid="familiar-pull-request"]')).toBeNull()
  })
})

describe('the two charts, by the keys', () => {
  const press = (of: Element, key: string) => of.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }))
  it('goes from square to square, and says each', async () => {
    const host = show(HourGrid, { days, total: { requests: 910, tokens: 910_000, read: 0, cached: 0, written: 0 } })
    const grid = host.querySelector<HTMLElement>('.hours__grid')!
    const said = () => host.querySelector('.hours__said')!.textContent
    const all = said()
    grid.focus()
    await nextTick()
    const first = said()
    expect(first).not.toBe(all)
    press(grid, 'ArrowUp')
    await nextTick()
    expect(host.querySelectorAll('.is-hot[data-at]')).toHaveLength(1)
    expect(said()).not.toBe(first)
    grid.blur()
    await nextTick()
    expect(said()).toBe(all)
  })
  it('goes from one request to the next, and no further than the last', () => {
    const hot = vi.fn()
    const host = show(TrendLine, { label: 'x', values: [1, 2, 3], color: 'red', say: String, hot: null, onHot: hot })
    const line = host.querySelector('[role="slider"]')!
    expect([line.getAttribute('aria-valuenow'), line.getAttribute('aria-valuetext')]).toEqual(['3', '3'])
    press(line, 'ArrowLeft')
    press(line, 'ArrowRight')
    press(line, 'Home')
    expect(hot.mock.calls).toEqual([[1], [2], [0]])
  })
})

describe('how it stands', () => {
  it('is read again now and then, for others use up the same day', async () => {
    vi.useFakeTimers()
    try {
      vi.mocked(getMeter).mockReset().mockResolvedValue({} as SessionMeter)
      show(defineComponent({ setup: () => { useMeter('s1', () => null, () => null); return () => null } }), {})
      await vi.advanceTimersByTimeAsync(10)
      expect(getMeter).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(61_000)
      expect(getMeter).toHaveBeenCalledTimes(2)
      unmount!()
      unmount = null
      await vi.advanceTimersByTimeAsync(120_000)
      expect(getMeter).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })
  it('is read again with each request of its turn, and with whatever its session says of itself where no request is known of', async () => {
    vi.useFakeTimers()
    try {
      const says = { reports: 'full' } as SessionMeter
      vi.mocked(getMeter).mockReset().mockImplementation(async () => ({ ...says }))
      const turn = shallowRef({ type: 'turn', id: 't1', rev: 5, ended_at: null as number | null })
      const journal = { turns: shallowRef([{ id: 't1', entries: computed(() => [turn.value]) }]) } as unknown as Journal
      const row = shallowRef({ id: 's1', rev: 5 } as SessionRow)
      show(defineComponent({ setup: () => { useMeter('s1', () => journal, () => row.value); return () => null } }), {})
      let read = 0
      /** How often it was read since the last time this was asked. */
      const anew = async () => { await vi.advanceTimersByTimeAsync(5000); const all = vi.mocked(getMeter).mock.calls.length; const more = all - read; read = all; return more }
      await anew()
      turn.value = { ...turn.value, rev: 9 }
      expect(await anew()).toBe(1)
      // Every word it says makes its session newer: that is not read for.
      row.value = { ...row.value, rev: 12 }
      expect(await anew()).toBe(0)
      turn.value = { ...turn.value, rev: 13, ended_at: 1 }
      expect(await anew()).toBeGreaterThan(0)
      row.value = { ...row.value, rev: 14 }
      expect(await anew()).toBe(1)
      // Of another kind: how full its context is comes with the row of its session, also while it is at it.
      says.reports = 'context'
      turn.value = { ...turn.value, rev: 15, ended_at: null }
      await anew()
      row.value = { ...row.value, rev: 16 }
      expect(await anew()).toBe(1)
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('the page of all of them', () => {
  const usage = (more: Partial<UsageOverview> = {}): UsageOverview => ({
    since: 0, until: 1, days, total: { requests: 910, tokens: 910_000, read: 900_000, cached: 800_000, written: 10_000 }, before: { requests: 10, tokens: 10_000 },
    peak: { day: '2026-12-23', hour: 15, requests: 900, tokens: 900_000, commission: { id: 'c1', title: '理清单', session_id: 's1' } }, daily: daily(0.5, 0.25), kinds: [], ...more,
  })
  const none = { requests: 0, tokens: 0 }
  /** Anew each time: the page keeps what it read last. */
  async function page(of: UsageOverview) {
    vi.resetModules()
    const { default: UsagePage } = await import('./UsagePage.vue')
    vi.mocked((await import('./client')).getUsage).mockResolvedValue(of)
    const host = show(UsagePage, {})
    await settle()
    return host
  }
  it('lights nothing but her button, and marks the hour she speaks of', async () => {
    const host = await page(usage())
    expect(host.querySelector('[data-testid="usage-pill"]')!.textContent).toContain(AGENCY_WORDS['zh-CN'].board.usage.pill.slow)
    expect(host.textContent).toContain('昨天下午用得最多，是「理清单」那件事')
    expect(host.querySelectorAll('.nk-btn--lit, .nk-btn--primary')).toHaveLength(1)
  })
  it('says of one that was never used just that, and nothing of its pace', async () => {
    const host = await page(usage({ days: days.map((day) => ({ ...day, hours: hours({}) })), total: { ...none, read: 0, cached: 0, written: 0 }, before: none, peak: null, daily: daily(0.5, 0) }))
    const pill = host.querySelector('[data-testid="usage-pill"]')!.textContent!
    expect(pill).toContain(AGENCY_WORDS['zh-CN'].board.usage.pill.never)
    expect(pill).not.toContain('匀速')
    // Its squares are there, empty.
    expect(host.querySelectorAll('[data-at]')).toHaveLength(days.length * 24)
  })
  it('first says that today’s is used up, and from when on there is more', async () => {
    const host = await page(usage({ daily: daily(0.5, 1) }))
    expect(host.textContent).toContain('那时再叫它们接着办')
    expect(host.textContent).not.toContain('用得最多')
  })
  it('says that the requests could not be read, and reads them when asked again', async () => {
    query.view = 'more'
    try {
      vi.resetModules()
      const client = await import('./client')
      const { default: UsagePage } = await import('./UsagePage.vue')
      vi.mocked(client.getUsage).mockResolvedValue(usage())
      vi.mocked(client.getRequests).mockRejectedValueOnce(new Error('down'))
      const host = show(UsagePage, {})
      await settle()
      const said = host.querySelector('[data-testid="usage-missed"]')
      expect(said).not.toBeNull()
      expect(host.querySelector('[data-testid="request-table"]')).toBeNull()
      said!.querySelector('button')!.click()
      await settle()
      expect(host.querySelector('[data-testid="usage-missed"]')).toBeNull()
      expect(host.querySelector('[data-testid="request-table"]')).not.toBeNull()
    } finally {
      delete query.view
    }
  })
  it('changes what the squares count by two plain tabs', async () => {
    const host = show(HourGrid, { days, total: usage().total })
    const tabs = [...host.querySelectorAll<HTMLElement>('[data-measure]')]
    expect(tabs.map((tab) => tab.getAttribute('aria-pressed'))).toEqual(['true', 'false'])
    tabs[1]!.click()
    await nextTick()
    expect(tabs.map((tab) => tab.getAttribute('aria-pressed'))).toEqual(['false', 'true'])
  })
})
