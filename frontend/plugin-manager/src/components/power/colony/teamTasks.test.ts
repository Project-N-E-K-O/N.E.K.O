// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, markRaw, nextTick, reactive } from 'vue'
import type { Component } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import words from '@/i18n/power/en-US'
import teamWords from '@/i18n/team-tasks/en-US'
import type { Board, BoardCard, TeamTask, TimelineEntry } from '@/api/console'
import ActivityFeed from './ActivityFeed.vue'
import ColonyTerritory from './ColonyTerritory.vue'
import type { ColonyMember, Territory } from './ColonyTerritory.vue'
import FamiliarColony from './FamiliarColony.vue'
import { membersOf, ofTeam, teamCommissions, teamScope } from './teamScope'
import { openBlockers, ownerCard, tally, tasksOf, tasksOwnedBy } from './teamTasks'
import { TEAM_TASK_MESSAGES } from './teamTaskWords'

const api = vi.hoisted(() => ({
  getBoard: vi.fn(), getTimeline: vi.fn(), getTimelineStart: vi.fn(), getWaits: vi.fn(), getTeamTasks: vi.fn(),
  getColonyLayout: vi.fn(), saveColonyLayout: vi.fn(),
  answerCommission: vi.fn(), archiveProject: vi.fn(),
  consoleErrorCode: (error: unknown) => (error as { code?: string })?.code ?? null,
}))
vi.mock('@/api/console', () => api)
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

const task = (over: Partial<TeamTask> = {}): TeamTask => ({
  id: '1', subject: 'Write the parser', status: 'pending', owner: '', blocked_by: [], blocks: [], description: '', description_cut: false, ...over,
})
// The parser is under way; the chart waits for it; the check waits for both and nobody took it.
const three: TeamTask[] = [
  task({ id: '1', subject: 'Write the parser', status: 'in_progress', owner: 'parser', blocks: ['2', '3'], description: 'Parse the CSV export.\nKeep the header row.' }),
  task({ id: '2', subject: 'Draw the chart', owner: 'chart', blocked_by: ['1'], blocks: ['3'], description: 'One bar per month.', description_cut: true }),
  task({ id: '3', subject: 'Check it', blocked_by: ['1', '2'] }),
]
const entry = (kind: string, over: Partial<TimelineEntry> = {}): TimelineEntry => ({
  cursor: `e${over.at ?? 0}.m0`, at: 0, kind, lanlan_name: 'Lan', project: 'Blog', session_id: 'lead', commission_id: 'c1',
  peer: null, text: '', detail: {}, ...over,
})
const formed = (over: Partial<TimelineEntry> = {}) => entry('team_formed', {
  at: 105,
  detail: {
    members: [
      { name: 'parser', preset: 'worker', commission_id: 'k1', writes: true },
      { name: 'chart', preset: 'scout', commission_id: 'k2', writes: false },
    ],
    inspect: false,
  },
  ...over,
})
// The leader forms a team; each member works; someone else, in another commission, works meanwhile.
const story: TimelineEntry[] = [
  entry('filed', { at: 100, text: 'Add a chart' }),
  entry('started', { at: 101 }),
  formed(),
  entry('started', { at: 110, session_id: 'kid1', commission_id: 'k1' }),
  entry('started', { at: 111, session_id: 'kid2', commission_id: 'k2' }),
  entry('filed', { at: 112, session_id: 'odd', commission_id: 'x9', project: null, text: 'Sort the photos' }),
  entry('message', { at: 120, session_id: 'odd', commission_id: 'x9', text: 'Need the parser?', peer: { type: 'session', session_id: 'kid1', commission_id: 'k1' } }),
  entry('reported', { at: 121, session_id: 'odd', commission_id: 'x9', text: 'Photos sorted' }),
]

const card = (over: Partial<BoardCard> = {}): BoardCard => ({
  id: 'lead', name: 'Blog', kind: 'project', lanlan_name: 'Lan', runtime: 'builtin', workdir: 'D:/blog', preset: 'boss', avatar: 'boss',
  label: '', description: '', title: '', duty: '', duty_by: '', doing: '', state: 'working', leader: true, parent: null, model: 'agent-model',
  commission: { id: 'c1', title: 'Add a chart', status: 'working', started_at: 0 }, team: 'c1', ...over,
})
const kid = (id: string, name: string, preset: string, commission: string) => card({
  id, name: `Blog/${name}`, kind: 'child', preset, avatar: preset, leader: false, parent: 'lead', team: 'c1',
  commission: { id: commission, title: name, status: 'working', started_at: 0 },
})
const board = (over: Partial<Board> = {}): Board => ({
  revision: 'r1',
  projects: [{ name: 'Blog', description: '', workdir: 'D:/blog', archived: false, done_today: 0, members: [card(), kid('kid1', 'parser', 'worker', 'k1'), kid('kid2', 'chart', 'scout', 'k2')] }],
  loose: [],
  ...over,
})

let cleanup: (() => void) | undefined
const NativeMutationObserver = globalThis.MutationObserver
async function flush() {
  for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick() }
  await vi.dynamicImportSettled()
  for (let i = 0; i < 6; i++) { await Promise.resolve(); await nextTick() }
}
async function mount(component: Component, props: Record<string, unknown> = {}) {
  const container = document.createElement('div')
  document.body.append(container)
  const state = reactive({ props })
  const app = createApp({ render: () => h(component, state.props) })
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power: words, common: { cancel: 'Cancel' } } } }))
  app.mount(container)
  cleanup = () => { app.unmount(); container.remove() }
  await flush()
  return { container, state }
}
const byTest = (id: string) => document.querySelector(`[data-testid="${id}"]`) as HTMLElement | null
const tasksShown = () => [...document.querySelectorAll('[data-testid="team-tasks"] [data-task]')].map(item => item.getAttribute('data-task'))
const lines = () => [...document.querySelectorAll('[data-testid="activity-feed"] .row .pick .line')].map(item => item.textContent?.trim())

beforeEach(() => {
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) { super(callback); markRaw(this) }
  })
  vi.resetAllMocks()
  localStorage.clear()
  api.getBoard.mockResolvedValue(board())
  api.getTimelineStart.mockResolvedValue({ after: '', latest: 'e9.m0' })
  api.getTimeline.mockResolvedValue({ entries: [], next: 'e9.m0', more: false, latest: 'e9.m0' })
  api.getTimeline.mockResolvedValueOnce({ entries: story, next: 'e9.m0', more: false, latest: 'e9.m0' })
  api.getWaits.mockResolvedValue({ waits: [], more: false })
  api.getColonyLayout.mockResolvedValue({ positions: {} })
  api.getTeamTasks.mockResolvedValue({ tasks: three, more: 0, updated_at: 1_700_000_000 })
})
afterEach(() => {
  cleanup?.(); cleanup = undefined; document.body.innerHTML = ''
  vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals()
})

describe('what the pages work out of a team and its list', () => {
  it('reads the members a team was formed with, and nothing of another entry', () => {
    expect(membersOf(formed())).toEqual([
      { name: 'parser', preset: 'worker', commission_id: 'k1', writes: true },
      { name: 'chart', preset: 'scout', commission_id: 'k2', writes: false },
    ])
    expect(membersOf(entry('started', { detail: { members: [{ name: 'x' }] } }))).toEqual([])
    expect(membersOf(entry('team_formed', { detail: { members: 'many' } }))).toEqual([])
    expect(membersOf(entry('team_formed', { detail: { members: [null, 3, { name: 7, commission_id: '' }] } })))
      .toEqual([{ name: '', preset: '', commission_id: null, writes: false }])
  })

  it('keeps only what is a task of the list, whatever else the answer holds', () => {
    const read = tasksOf({ tasks: [three[0], { id: 2 }, null, { id: '9', subject: 'Odd', blocked_by: ['1', 4, ''], status: 7 }], more: 3, updated_at: 5 })
    expect(read.tasks.map(item => item.id)).toEqual(['1', '9'])
    expect(read.tasks[1]).toMatchObject({ status: 'pending', owner: '', blocked_by: ['1'], blocks: [], description: '', description_cut: false })
    expect([read.more, read.updated_at]).toEqual([3, 5])
    expect(tasksOf(undefined)).toEqual({ tasks: [], more: 0, updated_at: null })
    expect(tasksOf({ tasks: 'x', more: -1, updated_at: 'now' })).toEqual({ tasks: [], more: 0, updated_at: null })
  })

  it('says what a task still waits for, how many there are, and who took what', () => {
    expect(openBlockers(three[1], three)).toEqual(['1'])
    expect(openBlockers(three[2], three)).toEqual(['1', '2'])
    const done = three.map(item => (item.id === '1' ? { ...item, status: 'completed' } : item))
    expect(openBlockers(done[1], done)).toEqual([])
    // One it is blocked by that is not on the list holds nothing up.
    expect(openBlockers(task({ blocked_by: ['42'] }), three)).toEqual([])
    expect(tally(done)).toEqual({ count: 3, doing: 0, done: 1 })
    expect(tally(three)).toEqual({ count: 3, doing: 1, done: 0 })
    expect(tasksOwnedBy('parser', three).map(item => item.id)).toEqual(['1'])
    expect(tasksOwnedBy('', three)).toEqual([])
  })

  it('finds the card of the one that took a task by the name the host gives the members of a leader', () => {
    const cards = board().projects![0].members
    expect(ownerCard('chart', cards[0], cards)?.id).toBe('kid2')
    expect(ownerCard('nobody', cards[0], cards)).toBeUndefined()
    expect(ownerCard('chart', undefined, cards)).toBeUndefined()
    // Of another leader's, not.
    expect(ownerCard('chart', { id: 'other', name: 'Blog' }, cards)).toBeUndefined()
  })

  it('tells the entries of a team by the commissions of its leader and its members', () => {
    const second = formed({ at: 130, detail: { members: [{ name: 'check', preset: 'inspector', commission_id: 'k3' }] } })
    const elsewhere = formed({ at: 140, commission_id: 'c2', detail: { members: [{ name: 'other', commission_id: 'k8' }] } })
    expect([...teamCommissions([...story, second, elsewhere], 'c1')].sort()).toEqual(['c1', 'k1', 'k2', 'k3'])
    const scope = teamScope([...story, second, elsewhere], 'c1')
    expect(story.filter(item => ofTeam(item, scope)).map(item => item.at)).toEqual([100, 101, 105, 110, 111, 120])
  })

  it('keeps a note to one of the team that was not taken in yet, while that one was at the team’s work', () => {
    const note = (at: number, to: string) => entry('message', {
      at, session_id: 'odd', commission_id: 'x9', text: `note ${at}`, peer: { type: 'session', session_id: to, commission_id: null },
    })
    const lines = [
      note(108, 'kid1'), ...story, note(125, 'kid1'), note(126, 'lead'), note(127, 'odd2'),
      entry('ended', { at: 140, session_id: 'kid1', commission_id: 'k1', detail: { outcome: 'done' } }),
      note(150, 'kid1'), note(151, 'lead'),
      // The member taken up again for the team's commission: its notes are the team's once more.
      entry('started', { at: 160, session_id: 'kid1', commission_id: 'k1' }), note(161, 'kid1'),
    ]
    const scope = teamScope(lines, 'c1')
    const kept = lines.filter(item => item.kind === 'message' && ofTeam(item, scope)).map(item => item.at)
    // Before the member was at the team's commission, after it ended there, and to someone outside: not the team's.
    expect(kept).toEqual([120, 125, 126, 151, 161])
  })
})

describe('the name of a team in the colony', () => {
  const member = (over: Partial<ColonyMember>): ColonyMember => ({
    id: 'lead', name: 'Blog', avatar: 'boss', leader: true, parent: null, look: 'working', said: '', hidden: false, team: 'c1', ...over,
  })
  const territory = (members: ColonyMember[]): Territory => ({ key: 'project:Blog', name: 'Blog', loose: false, members })

  it('opens the list its leader shares, and is only a name without the leader there', async () => {
    const team = vi.fn()
    const { state } = await mount(ColonyTerritory, {
      territory: territory([member({}), member({ id: 'kid1', name: 'Parser', leader: false, parent: 'lead' })]), onTeam: team,
    })
    const button = document.querySelector('[data-team-list="c1"]') as HTMLButtonElement
    expect(button.textContent).toContain(words.colony.teamTasks)
    expect(button.getAttribute('aria-label')).toBe(words.colony.teamTasksOpen)
    expect(button.getAttribute('aria-expanded')).toBe('false')
    button.click()
    expect(team).toHaveBeenCalledWith('c1', 'lead')

    state.props = { ...state.props, openedTeam: 'c1' }
    await flush()
    expect(document.querySelector('[data-team-list="c1"]')?.getAttribute('aria-expanded')).toBe('true')

    // Two members and no leader: a team all the same, with nothing to open.
    state.props = { territory: territory([member({ id: 'a', leader: false }), member({ id: 'b', leader: false })]), onTeam: team }
    await flush()
    expect(document.querySelector('[data-team-list]')).toBeNull()
    expect(document.querySelector('[data-team="c1"]')?.textContent).toContain(words.colony.team)
  })
})

describe('the list a team shares, under the colony', () => {
  async function opened() {
    const mounted = await mount(FamiliarColony)
    ;(document.querySelector('[data-team-list="c1"]') as HTMLButtonElement).click()
    await flush()
    return mounted
  }

  it('shows each task with how it stands, who took it, what it waits for and its brief', async () => {
    await opened()
    expect(api.getTeamTasks).toHaveBeenCalledWith('lead')
    const panel = byTest('team-tasks')!
    expect(panel.textContent).toContain(teamWords.title)
    expect(byTest('team-tasks-now')?.textContent).toContain(teamWords.now)
    expect(tasksShown()).toEqual(['1', '2', '3'])
    expect(byTest('team-tasks-summary')?.textContent).toBe('3 in all · 1 in progress · 0 done')
    const row = (id: string) => panel.querySelector(`[data-task="${id}"]`) as HTMLElement
    expect(row('1').textContent).toContain(teamWords.statuses.in_progress)
    // By the name the leader gave it, with the kind of familiar it is.
    expect(row('1').querySelector('.meta')?.textContent).toBe(`parser · ${words.home.presets.worker}`)
    expect(row('2').querySelector('.meta')?.textContent).toBe(`chart · ${words.home.presets.scout} · Waits for #1`)
    expect(row('3').querySelector('.meta')?.textContent).toBe(`${teamWords.nobody} · Waits for #1 #2`)
    // The brief is folded, whole within the page's cap, and says where the host cut it.
    const brief = row('1').querySelector('details') as HTMLDetailsElement
    expect(brief.open).toBe(false)
    expect(brief.querySelector('.brief-text')?.textContent).toBe('Parse the CSV export.\nKeep the header row.')
    expect(row('1').textContent).not.toContain(teamWords.briefCut)
    expect(row('2').textContent).toContain(teamWords.briefCut)
    expect(row('3').querySelector('details')).toBeNull()
    expect(byTest('team-tasks-replaying')).toBeNull()
  })

  it('is said to be the list as it stands now while a moment of the past is replayed', async () => {
    await opened()
    const slider = byTest('replay-slider') as HTMLInputElement
    slider.value = '2'
    slider.dispatchEvent(new Event('input'))
    await flush()
    expect(byTest('team-tasks-replaying')?.textContent).toContain('this is the list as it stands now, not as it stood then')
    expect(tasksShown()).toEqual(['1', '2', '3'])
    ;(byTest('replay-now') as HTMLButtonElement).click()
    await flush()
    expect(byTest('team-tasks-replaying')).toBeNull()
  })

  it('closes from itself and from the name of the team', async () => {
    // Gone once its way out has played: waited for, not timed.
    const gone = () => vi.waitFor(() => expect(byTest('team-tasks')).toBeNull(), { timeout: 2000 })
    await opened()
    ;(byTest('team-tasks-close') as HTMLButtonElement).click()
    await gone()
    ;(document.querySelector('[data-team-list="c1"]') as HTMLButtonElement).click()
    await flush()
    expect(byTest('team-tasks')).toBeTruthy()
    ;(document.querySelector('[data-team-list="c1"]') as HTMLButtonElement).click()
    await gone()
  })

  it('says a list nobody wrote yet is empty, and one that cannot be read that it cannot', async () => {
    api.getTeamTasks.mockResolvedValue({ tasks: [], more: 0, updated_at: null })
    await opened()
    expect(byTest('team-tasks-empty')?.textContent).toBe(teamWords.empty)
    cleanup?.(); cleanup = undefined
    api.getTimeline.mockResolvedValueOnce({ entries: story, next: 'e9.m0', more: false, latest: 'e9.m0' })
    api.getTeamTasks.mockRejectedValue(Object.assign(new Error('gone'), { code: 'no_familiar' }))
    await opened()
    expect(byTest('team-tasks-error')?.textContent).toBe(teamWords.unreadable)
  })

  it('says how many tasks were left out', async () => {
    api.getTeamTasks.mockResolvedValue({ tasks: three, more: 4, updated_at: 1 })
    await opened()
    expect(byTest('team-tasks-more')?.textContent).toBe('4 more not shown')
  })

  it('is read again while it is shown, and not once it is closed', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    await opened()
    const asked = api.getTeamTasks.mock.calls.length
    api.getTeamTasks.mockResolvedValue({ tasks: [{ ...three[0], status: 'completed' }, three[1], three[2]], more: 0, updated_at: 2 })
    await vi.advanceTimersByTimeAsync(3100)
    await flush()
    expect(api.getTeamTasks.mock.calls.length).toBe(asked + 1)
    expect(byTest('team-tasks-summary')?.textContent).toBe('3 in all · 0 in progress · 1 done')
    ;(byTest('team-tasks-close') as HTMLButtonElement).click()
    await flush()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(api.getTeamTasks.mock.calls.length).toBe(asked + 1)
  })

  it('asks no more once closed while a read was on its way', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    await opened()
    let answer: (value: unknown) => void = () => {}
    api.getTeamTasks.mockImplementation(() => new Promise(resolve => { answer = resolve }))
    await vi.advanceTimersByTimeAsync(3100)
    const asked = api.getTeamTasks.mock.calls.length
    ;(byTest('team-tasks-close') as HTMLButtonElement).click()
    await flush()
    answer({ tasks: three, more: 0, updated_at: 3 })
    await flush()
    await vi.advanceTimersByTimeAsync(20_000)
    expect(api.getTeamTasks.mock.calls.length).toBe(asked)
  })
})

describe('a team that was formed, in the list of what happened', () => {
  const nameOf = (id: string | null | undefined) => ({ lead: 'Blog', kid1: 'Parser', kid2: 'Chart', odd: 'Odd' } as Record<string, string>)[id ?? ''] ?? 'someone'

  it('opens who took which part, the briefs taken from the list as it stands now', async () => {
    await mount(ActivityFeed, { entries: story, current: null, nameOf, teamNow: (id: string) => (id === 'lead' ? 'c1' : null) })
    const toggle = byTest('team-split-toggle') as HTMLButtonElement
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    expect(api.getTeamTasks).not.toHaveBeenCalled()
    toggle.click()
    await flush()
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    expect(api.getTeamTasks).toHaveBeenCalledWith('lead')
    const split = byTest('team-split')!
    const member = (name: string) => split.querySelector(`[data-member="${name}"]`) as HTMLElement
    expect(member('parser').querySelector('.kind')?.textContent).toBe(`${words.home.presets.worker} · ${teamWords.writes}`)
    expect([...member('parser').querySelectorAll('[data-task]')].map(item => item.getAttribute('data-task'))).toEqual(['1'])
    expect([...member('chart').querySelectorAll('[data-task]')].map(item => item.getAttribute('data-task'))).toEqual(['2'])
    expect(member('chart').querySelector('.brief-text')?.textContent).toBe('One bar per month.')
    // What nobody took is under its own heading.
    expect([...member('').querySelectorAll('[data-task]')].map(item => item.getAttribute('data-task'))).toEqual(['3'])
    expect(byTest('team-split-source')?.textContent?.trim()).toBe(teamWords.briefsNow)
    toggle.click()
    await flush()
    expect(byTest('team-split')).toBeNull()
  })

  it('reads the list once the board says it is the team’s, though the split was opened before', async () => {
    let now: string | null = null
    const { state } = await mount(ActivityFeed, { entries: story, current: null, nameOf, teamNow: () => now })
    ;(byTest('team-split-toggle') as HTMLButtonElement).click()
    await flush()
    expect(api.getTeamTasks).not.toHaveBeenCalled()
    expect(byTest('team-split-source')?.textContent?.trim()).toBe(teamWords.briefsGone)
    now = 'c1'
    state.props = { ...state.props, teamNow: () => now }
    await flush()
    expect(api.getTeamTasks).toHaveBeenCalledWith('lead')
    expect(byTest('team-split')?.querySelectorAll('[data-task]').length).toBe(3)
    expect(byTest('team-split-source')?.textContent?.trim()).toBe(teamWords.briefsNow)
  })

  it('shows no answer to a read that was overtaken by a later one', async () => {
    const answers: Array<(value: unknown) => void> = []
    api.getTeamTasks.mockImplementation(() => new Promise(resolve => { answers.push(resolve) }))
    const { state } = await mount(ActivityFeed, { entries: story, current: null, nameOf, teamNow: () => 'c1' })
    ;(byTest('team-split-toggle') as HTMLButtonElement).click()
    await flush()
    // The leader was at another commission for a moment, and back: the list is read again.
    state.props = { ...state.props, teamNow: () => 'c7' }
    await flush()
    state.props = { ...state.props, teamNow: () => 'c1' }
    await flush()
    expect(answers).toHaveLength(2)
    answers[1]!({ tasks: three, more: 0, updated_at: 2 })
    await flush()
    // The first read comes back last, with what the list held before.
    answers[0]!({ tasks: [three[0]], more: 0, updated_at: 1 })
    await flush()
    expect(byTest('team-split')?.querySelectorAll('[data-task]').length).toBe(3)
    // And while the list is another commission's, nothing of it is shown, whenever its answer comes.
    state.props = { ...state.props, teamNow: () => 'c7' }
    await flush()
    expect(byTest('team-split')?.querySelector('[data-task]')).toBeNull()
    expect(byTest('team-split-source')?.textContent?.trim()).toBe(teamWords.briefsGone)
  })

  it('shows only who was in a team its leader is past, without the list of the commission it is at now', async () => {
    for (const teamNow of [(id: string) => (id === 'lead' ? 'c7' : null), () => null, undefined]) {
      await mount(ActivityFeed, { entries: story, current: null, nameOf, ...(teamNow ? { teamNow } : {}) })
      ;(byTest('team-split-toggle') as HTMLButtonElement).click()
      await flush()
      expect(api.getTeamTasks).not.toHaveBeenCalled()
      expect(byTest('team-split')?.querySelectorAll('[data-member]').length).toBe(2)
      expect(byTest('team-split')?.querySelector('[data-task]')).toBeNull()
      expect(byTest('team-split-source')?.textContent?.trim()).toBe(teamWords.briefsGone)
      cleanup?.(); cleanup = undefined; document.body.innerHTML = ''
    }
  })

  it('lists only what the team did and what was said to it, and everyone again when asked', async () => {
    await mount(ActivityFeed, { entries: story, current: null, nameOf, teamNow: () => 'c1' })
    expect(lines()).toHaveLength(story.length)
    ;(byTest('team-split-toggle') as HTMLButtonElement).click()
    await flush()
    ;(byTest('team-only') as HTMLButtonElement).click()
    await flush()
    expect(byTest('activity-only-team')?.textContent).toContain('Only Blog’s team')
    // The other commission's own lines are left out; what it said to a member is not.
    expect(lines()).toHaveLength(6)
    expect(lines().join('\n')).toContain('Need the parser?')
    expect(lines().join('\n')).not.toContain('Photos sorted')
    expect(byTest('team-only')?.textContent?.trim()).toBe(words.activity.allTeams)
    ;(byTest('activity-all') as HTMLButtonElement).click()
    await flush()
    expect(byTest('activity-only-team')).toBeNull()
    expect(lines()).toHaveLength(story.length)
  })

  it('marks the moment replayed on the line of the team, whichever lines are listed', async () => {
    const { state } = await mount(ActivityFeed, { entries: story, current: null, nameOf, teamNow: () => 'c1' })
    ;(byTest('team-split-toggle') as HTMLButtonElement).click()
    await flush()
    ;(byTest('team-only') as HTMLButtonElement).click()
    await flush()
    // The moment of a line of another commission: the team's line before it is marked.
    state.props = { ...state.props, current: 7 }
    await flush()
    const marked = document.querySelector('[data-testid="activity-feed"] .row.now .line')?.textContent ?? ''
    expect(marked).toContain('Need the parser?')
  })
})

describe('the words of the list', () => {
  const PLACEHOLDER = /\{(\w+)\}/g
  const leaves = (value: unknown, prefix = ''): Array<[string, string]> => (value && typeof value === 'object'
    ? Object.entries(value as Record<string, unknown>).flatMap(([key, inner]) => leaves(inner, prefix ? `${prefix}.${key}` : key))
    : [[prefix, String(value)]])
  const holes = (text: string) => [...text.matchAll(PLACEHOLDER)].map(match => match[1]).sort().join(',')

  it('are there in every language the pages speak, with the same blanks to fill', () => {
    const want = leaves(TEAM_TASK_MESSAGES['en-US'])
    expect(want.length).toBeGreaterThan(15)
    expect(Object.keys(TEAM_TASK_MESSAGES).sort()).toEqual(['en-US', 'es', 'ja', 'ko', 'pt', 'ru', 'zh-CN', 'zh-TW'])
    for (const [lang, messages] of Object.entries(TEAM_TASK_MESSAGES)) {
      const got = leaves(messages)
      expect(got.map(([key]) => key), lang).toEqual(want.map(([key]) => key))
      for (const [index, [key, text]] of got.entries()) {
        expect(text, `${lang} ${key}`).not.toBe('')
        expect(holes(text), `${lang} ${key}`).toBe(holes(want[index]![1]))
      }
    }
  })

  it('leave the first screen only the few its buttons need', async () => {
    const eager = (pack: typeof words) => ({
      colony: [pack.colony.teamTasks, pack.colony.teamTasksOpen],
      activity: [pack.activity.split, pack.activity.splitHide, pack.activity.onlyTeam, pack.activity.allTeams],
    })
    for (const lang of ['zh-CN', 'zh-TW', 'ja', 'ko', 'es', 'pt', 'ru']) {
      const other = (await import(`../../../i18n/power/${lang}.ts`)).default as typeof words
      const got = eager(other)
      expect([...got.colony, ...got.activity].every(text => typeof text === 'string' && text !== ''), lang).toBe(true)
      expect(holes(got.activity[2]!), lang).toBe('name')
      expect(Object.hasOwn(other, 'teamTasks'), lang).toBe(false)
    }
    expect(Object.hasOwn(words, 'teamTasks')).toBe(false)
  })
})
