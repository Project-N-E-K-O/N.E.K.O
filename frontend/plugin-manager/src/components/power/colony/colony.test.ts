// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, markRaw, nextTick, provide, reactive, ref } from 'vue'
import type { Component } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import words from '@/i18n/power/en-US'
import type { Board, BoardCard, TimelineEntry } from '@/api/console'
import { CONSOLE_HEAD } from '@/components/layout/consoleNav'
import ActivityFeed from './ActivityFeed.vue'
import ColonyCanvas, { resetColonyMemory } from './ColonyCanvas.vue'
import FamiliarColony from './FamiliarColony.vue'
import FamiliarBoard from '../home/FamiliarBoard.vue'
import { SAID_SECONDS, describeEntry, firstSeen, ghostsOf, newLandingCues, sceneAt, toldInFeed } from './activity'
import type { ColonyEngine } from './canvas/engine'
import { resetColonyPlaces } from './canvas/places'
import type { ColonyMember, Territory } from './members'

const api = vi.hoisted(() => ({
  getBoard: vi.fn(), getTimeline: vi.fn(), getTimelineStart: vi.fn(), getWaits: vi.fn(),
  answerCommission: vi.fn(), archiveProject: vi.fn(), getColonyLayout: vi.fn(), saveColonyLayout: vi.fn(),
  consoleErrorCode: (error: unknown) => (error as { code?: string })?.code ?? null,
}))
vi.mock('@/api/console', () => api)
const push = vi.fn()
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))

const entry = (kind: string, over: Partial<TimelineEntry> = {}): TimelineEntry => ({
  cursor: `e${over.at ?? 0}.m0`, at: 0, kind, lanlan_name: 'Lan', project: 'Blog', session_id: 'lead', commission_id: 'c1',
  peer: null, text: '', detail: {}, ...over,
})
// A lead is given a job, sends out a scout that reports back, then asks the user and goes on.
const story: TimelineEntry[] = [
  entry('filed', { at: 100, text: 'Move the blog' }),
  entry('started', { at: 101 }),
  entry('child_started', { at: 110, text: 'Find the templates', peer: { type: 'session', session_id: 'scout', commission_id: 'c2' }, detail: { preset: 'scout' } }),
  entry('filed', { at: 110, session_id: 'scout', commission_id: 'c2', text: 'Find the templates' }),
  entry('started', { at: 111, session_id: 'scout', commission_id: 'c2' }),
  entry('message', { at: 120, session_id: 'scout', commission_id: 'c2', text: 'They are in themes/old', peer: { type: 'session', session_id: 'lead', commission_id: 'c1' } }),
  entry('child_returned', { at: 130, session_id: 'scout', commission_id: 'c2', text: 'done', peer: { type: 'session', session_id: 'lead', commission_id: 'c1' }, detail: { outcome: 'done' } }),
  entry('asked_user', { at: 200, text: 'Overwrite the old theme?', peer: { type: 'user' } }),
  entry('started', { at: 260, detail: { from: 'waiting_user' } }),
  entry('teams_joined', { at: 261, text: 'a kind this page was not told of' }),
  entry('ended', { at: 300, text: 'moved', detail: { outcome: 'done' } }),
]

const card = (over: Partial<BoardCard> = {}): BoardCard => ({
  id: 'lead', name: 'Blog', kind: 'project', lanlan_name: 'Lan', runtime: 'builtin', workdir: 'D:/blog', preset: 'boss', avatar: 'boss',
  label: '', description: '', title: '', duty: '', duty_by: '', doing: '', state: 'idle', leader: true, parent: null, model: 'agent-model',
  commission: null, ...over,
})
const board = (over: Partial<Board> = {}): Board => ({
  revision: 'r1',
  projects: [{
    name: 'Blog', description: '', workdir: 'D:/blog', archived: false, done_today: 0,
    members: [
      card({ state: 'working', commission: { id: 'c1', title: 'Move the blog', status: 'working', started_at: 0 } }),
      card({ id: 'kid', name: 'Swap the template', kind: 'child', preset: 'worker', avatar: 'worker', leader: false, parent: 'lead', state: 'waiting_user',
        commission: { id: 'c3', title: 'Swap the template', status: 'waiting_user', started_at: 0, ask: {
          id: 'q1', kind: 'permission', category: 'run_command', detail: { tool: 'bash', command: 'npm run build -- --mode production' }, options: ['once', 'deny'],
        } } }),
    ],
  }],
  loose: [card({ id: 'odd', name: 'Sort the photos', kind: 'single', preset: 'general', avatar: 'general', leader: false })],
  ...over,
})

let cleanup: (() => void) | undefined
const NativeMutationObserver = globalThis.MutationObserver
async function flush() {
  for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick() }
  // What is loaded when it is first needed (the dialogs) is there by then.
  await vi.dynamicImportSettled()
  for (let i = 0; i < 4; i++) { await Promise.resolve(); await nextTick() }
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
/** A familiar that is there (one that left walks off the canvas for a moment, and is no more there for that). */
const cat = (id: string) => document.querySelector(`[data-cat="${id}"]:not(.is-leaving)`) as HTMLElement | null
const tagOf = (key: string) => document.querySelector(`[data-tag="${key}"]:not(.is-leaving)`)
/** A press, move or lift of a pointer: on a familiar where it is pressed, on the window as it goes on (the drag listens there). */
function pointer(target: EventTarget | null, type: string, x: number, y: number, id = 1) {
  expect(target).toBeTruthy()
  const event = new MouseEvent(type, { bubbles: true, clientX: x, clientY: y, button: 0 })
  Object.defineProperty(event, 'pointerId', { value: id })
  target!.dispatchEvent(event)
}
/**
 * The canvas is 800 wide at the top left of the page (the page lays nothing out here, so it is told);
 * the gate's mouth is the 100 by 40 at its bottom right.
 */
function sized() {
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(function (this: HTMLElement) { return this.classList.contains('cc') ? 800 : 0 })
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const gate = this.hasAttribute('data-gate-mouth')
    const box = gate ? { left: 700, top: 460, width: 100, height: 40 } : { left: 0, top: 0, width: 800, height: 500 }
    return { ...box, right: box.left + box.width, bottom: box.top + box.height, x: box.left, y: box.top, toJSON: () => box } as DOMRect
  })
}
/** The frame loop of the canvas, once it was loaded (after the first screen). */
const colonyEngine = () => (byTest('colony-field') as (HTMLElement & { __colony?: ColonyEngine }) | null)?.__colony ?? null
async function engineThere() {
  await vi.waitFor(() => expect(colonyEngine()).toBeTruthy(), { timeout: 3000 })
  await frames()
}
/** Take a familiar to the gate and let go there: its body, which hangs below the pointer, in the middle of the mouth. */
async function toGate(id: string) {
  const size = colonyEngine()!.debug().cats.find(each => each.id === id)!.size
  const at = [750, 480 - size * 0.35] as const
  pointer(cat(id), 'pointerdown', 300, 300)
  pointer(window, 'pointermove', 320, 310)
  pointer(window, 'pointermove', ...at)
  await flush()
  return () => pointer(window, 'pointerup', ...at)
}
/** A few frames of the loop, and what the page does with them. */
async function frames() {
  await new Promise(resolve => setTimeout(resolve, 60))
  await flush()
}

beforeEach(() => {
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) { super(callback); markRaw(this) }
  })
  // Reset, not only cleared: an answer queued for a test that never asked for it is not the next one's.
  vi.resetAllMocks()
  localStorage.clear()
  // Where the groups were moved is kept while the page is open: each test starts from nothing moved.
  resetColonyMemory()
  resetColonyPlaces()
  api.getColonyLayout.mockResolvedValue({ positions: {} })
  api.saveColonyLayout.mockResolvedValue({ positions: {} })
  api.getBoard.mockResolvedValue(board())
  api.getTimelineStart.mockResolvedValue({ after: '', latest: 'e9.m0' })
  // All of it at first, and nothing new whenever it is asked again.
  api.getTimeline.mockResolvedValue({ entries: [], next: 'e9.m0', more: false, latest: 'e9.m0' })
  api.getTimeline.mockResolvedValueOnce({ entries: story, next: 'e9.m0', more: false, latest: 'e9.m0' })
  api.getWaits.mockResolvedValue({ waits: [], more: false })
})
afterEach(() => {
  cleanup?.(); cleanup = undefined; document.body.innerHTML = ''
  vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals()
})

const names: Record<string, string> = { lead: 'Blog', scout: 'Scout' }
const nameOf = (id: string | null | undefined) => names[id ?? ''] ?? 'a familiar'

describe('how the familiars stood at a moment of what happened', () => {
  it('is worked out from the entries up to it, one that asks the user waiting until it goes on', () => {
    expect([...sceneAt(story, 1)].map(([id, at]) => [id, at.look])).toEqual([['lead', 'working']])
    // The scout is there from the moment it is sent out, working once it started, idle once it handed back.
    expect(sceneAt(story, 2).get('scout')?.look).toBe('idle')
    expect(sceneAt(story, 4).get('scout')?.look).toBe('working')
    expect(sceneAt(story, 6).get('scout')?.look).toBe('idle')
    const asking = sceneAt(story, 7).get('lead')
    expect([asking?.look, asking?.said]).toEqual(['waiting_user', 'Overwrite the old theme?'])
    // What was asked through a tool is not recorded as answered: going on says it was.
    expect(sceneAt(story, 8).get('lead')?.look).toBe('working')
    // A kind the page does not know changes nothing.
    expect(sceneAt(story, 9).get('lead')?.look).toBe('working')
    expect(sceneAt(story, 10).get('lead')?.look).toBe('idle')
    expect(sceneAt([], 3).size).toBe(0)
  })

  it('keeps what a familiar said above it for a while and no longer', () => {
    expect(sceneAt(story, 5).get('scout')?.said).toBe('They are in themes/old')
    expect(sceneAt(story, 6).get('scout')?.said).toBe('They are in themes/old')
    // Seventy seconds on it is gone; what the user is asked stays for as long as it waits.
    expect(story[7].at - story[5].at).toBeGreaterThan(SAID_SECONDS)
    expect(sceneAt(story, 7).get('scout')?.said).toBe('')
    expect(sceneAt(story, 7).get('lead')?.said).toBe('Overwrite the old theme?')
    // Still waiting ten minutes on, while others went about their work: it is still what it asks.
    const waitingLong = [
      entry('asked_user', { at: 100, text: 'Which day?', peer: { type: 'user' } }),
      entry('started', { at: 700, session_id: 'other', commission_id: 'c9' }),
    ]
    expect(sceneAt(waitingLong, 1).get('lead')).toEqual({ look: 'waiting_user', said: 'Which day?', saidAt: 100 })
  })

  it('leaves one at work as it stands while the user is asked whether another is to do what waits for it', () => {
    const of = (kind: string, session: string, commission: string, at: number, over: Partial<TimelineEntry> = {}) =>
      entry(kind, { session_id: session, commission_id: commission, at, ...over })
    const asked = { text: 'open_beside', peer: { type: 'user' as const }, detail: { question_kind: 'permission' } }
    const answered = (choice: string) => ({ peer: { type: 'user' as const }, detail: { asked_by_tool: true, question_kind: 'permission', choice } })
    // Refused: what was asked is on record at the busy one, which is at its own all along and takes it up in its turn.
    const refused = [
      of('started', 'shop', 'c1', 1), of('queued', 'shop', 'c9', 2), of('asked_user', 'shop', 'c9', 3, asked),
      of('queued', 'shop', 'c9', 4), of('answered', 'shop', 'c9', 5, answered('deny')), of('ended', 'shop', 'c1', 6),
      of('started', 'shop', 'c9', 7),
    ]
    for (const at of [1, 2, 3, 4]) expect(sceneAt(refused, at).get('shop')?.look).toBe('working')
    expect(sceneAt(refused, 5).get('shop')?.look).toBe('idle')
    expect(sceneAt(refused, 6).get('shop')?.look).toBe('working')
    // Allowed: the one opened for it waits for the user, then for its turn, and is at work only once it starts.
    const allowed = [
      of('started', 'shop', 'c1', 1), of('asked_user', 'other', 'c9', 3, asked), of('queued', 'other', 'c9', 4),
      of('answered', 'other', 'c9', 5, answered('once')), of('started', 'other', 'c9', 6),
    ]
    expect(sceneAt(allowed, 1).get('other')?.look).toBe('waiting_user')
    expect(sceneAt(allowed, 3).get('other')?.look).toBe('queued')
    expect([sceneAt(allowed, 4).get('other')?.look, sceneAt(allowed, 4).get('shop')?.look]).toEqual(['working', 'working'])
  })

  it('leaves one at work as it stands when another commission waits for its turn in it or is called off', () => {
    const of = (kind: string, commission: string, at: number) => entry(kind, { commission_id: commission, at })
    const turns = [of('started', 'c1', 1), of('queued', 'c2', 2), of('ended', 'c2', 3), of('ended', 'c1', 4), of('queued', 'c3', 5)]
    expect(sceneAt(turns, 0).get('lead')?.look).toBe('working')
    // Another one waits for its turn behind the one it is at, and is called off: still at work.
    expect(sceneAt(turns, 1).get('lead')?.look).toBe('working')
    expect(sceneAt(turns, 2).get('lead')?.look).toBe('working')
    // The one it was at is over; the next one that comes waits for its turn with nobody at it.
    expect(sceneAt(turns, 3).get('lead')?.look).toBe('idle')
    expect(sceneAt(turns, 4).get('lead')?.look).toBe('queued')
  })

  it('keeps a pending worktree display intact when an older commission ends and expires', () => {
    const of = (kind: string, commission: string, at: number, detail: Record<string, unknown> = {}) =>
      entry(kind, { commission_id: commission, at, detail })
    const events = [
      of('started', 'c1', 1),
      of('landing_held', 'c1', 2, { tree: 'wt-a' }),
      of('ended', 'c1', 3, { outcome: 'blocked' }),
      of('started', 'c2', 4),
      of('landing_held', 'c2', 5, { tree: 'wt-b' }),
      of('ended', 'c2', 6, { outcome: 'blocked' }),
      // Older commission c1's worktree expires: emits ended (cancelled) then tree_expired for wt-a.
      of('ended', 'c1', 7, { outcome: 'cancelled' }),
      of('tree_expired', 'c1', 8, { tree: 'wt-a' }),
      // Finally c2's own worktree is resolved.
      of('tree_expired', 'c2', 9, { tree: 'wt-b' }),
    ]
    expect(sceneAt(events, 5).get('lead')?.look).toBe('held')
    expect(sceneAt(events, 6).get('lead')?.look).toBe('held')
    expect(sceneAt(events, 7).get('lead')?.look).toBe('held')
    expect(sceneAt(events, 8).get('lead')?.look).toBe('idle')
  })

  it('knows where each session is first named, and who is named that the board does not hold', () => {
    expect([...firstSeen(story, true)]).toEqual([['lead', 0], ['scout', 2]])
    // Entries that begin later than the record: only the one that was started among them is known to be new.
    expect([...firstSeen(story, false)]).toEqual([['scout', 2]])
    expect(ghostsOf(story, new Set(['lead']))).toEqual([
      { id: 'scout', name: 'Find the templates', preset: 'scout', project: 'Blog', parent: 'lead' },
    ])
    expect(ghostsOf(story, new Set(['lead', 'scout']))).toEqual([])
  })

  it('says an entry in a line, by its outcome where it has one, and names a kind it has no words for', () => {
    const i18n = createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power: words } } })
    const { t, te } = i18n.global
    const line = (index: number) => describeEntry(story[index], nameOf, t, te)
    expect(line(0)).toBe('Blog was given: Move the blog')
    expect(line(2)).toBe('Blog sent out Scout')
    expect(line(5)).toBe('Scout told Blog: They are in themes/old')
    expect(line(6)).toBe('Scout is done and handed its work back')
    expect(line(7)).toBe('Blog asks you: Overwrite the old theme?')
    expect(line(10)).toBe('Blog is done')
    expect(line(9)).toBe('Blog · teams_joined · a kind this page was not told of')
    // A request for approval is recorded by its kind: told in words, with the server where it names one.
    const approval = (text: string) => describeEntry(entry('asked_user', { text, detail: { question_kind: 'permission' } }), nameOf, t, te)
    expect(approval('run_command')).toBe(`Blog asks you: ${words.runtime.permissions.categories.run_command}`)
    expect(approval('mcp_server:notes')).toBe(`Blog asks you: ${words.ask.categories.mcp_server}: notes`)
    expect(approval('brand_new')).toBe('Blog asks you: brand_new')
    // With nothing said the colon goes too.
    expect(describeEntry(entry('reported'), nameOf, t, te)).toBe('Blog reports')
  })

  it('says how a project came to be and got its leader, and to whom a leader handed a commission over', () => {
    const i18n = createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power: words } } })
    const { t, te } = i18n.global
    const say = (kind: string, over: Partial<TimelineEntry> = {}) => describeEntry(entry(kind, over), nameOf, t, te)
    const lead = { type: 'session' as const, session_id: 'lead', commission_id: null }
    expect(say('family_formed', { text: 'Blog', detail: { project: 'Blog', members: ['a', 'b'] } }))
      .toBe('The familiars that did this before became the project "Blog"')
    // Why the project got its leader is said with it; a reason the page has no words for, in general words.
    for (const reason of ['git', 'third_member', 'busy', 'user'] as const) {
      expect(say('leader_derived', { text: 'Blog', peer: lead, detail: { project: 'Blog', reason } }))
        .toBe(words.activity.kinds[`leader_derived_${reason}`].replace('{text}', 'Blog'))
    }
    expect(say('leader_derived', { text: 'Blog', peer: lead, detail: { project: 'Blog', reason: 'later' } }))
      .toBe('"Blog" got a boss cat; from now on it hands out what comes there that no familiar is already on')
    // The reason is a leader's only: of another kind it is not what is said.
    expect(say('ended', { text: 'moved', detail: { outcome: 'done', reason: 'git' } })).toBe('Blog is done')
    expect(say('ended', { text: 'moved', detail: { reason: 'done' } })).toBe('Blog ended: moved')
    expect(say('handed_over', { text: 'Blog/worker', peer: { type: 'session', session_id: 'scout', commission_id: null }, detail: { preset: 'worker', new: true } }))
      .toBe('The boss cat handed this over to Scout')
    // What the user said to a change of who works on a project: what was proposed, and their answer.
    const you = { type: 'user' as const, session_id: null, commission_id: null }
    expect(say('staffing', { text: '', peer: you, detail: { action: 'leader', project: 'Blog', allowed: true, by: 'host', reason: 'busy' } }))
      .toBe('You allowed giving "Blog" a boss cat')
    expect(say('staffing', { text: 'Blog/old', peer: you, detail: { action: 'merge', project: 'Blog', allowed: false, by: 'session', into: 'Blog/new' } }))
      .toBe('You declined merging "Blog/old" into "Blog/new"')
    expect(say('staffing', { text: 'Blog/old', peer: you, detail: { action: 'retire', project: 'Blog', allowed: true } }))
      .toBe('You allowed retiring "Blog/old" to the library')
    // One the page has no words for is told by its kind.
    expect(say('staffing', { text: 'x', peer: you, detail: { action: 'later', allowed: true } })).toBe('Blog · staffing · x')
    expect(say('merged', { text: 'Blog/old', peer: { type: 'session', session_id: 'scout', commission_id: null }, detail: { from: 'old', by: 'user' } }))
      .toBe('"Blog/old" was merged into Scout, which has its work and its record from now on')
    expect(say('orchestrated', { peer: { type: 'session', session_id: 'scout', commission_id: null }, detail: { action: 'continue', placed: 'summon_stray' } }))
      .toBe('This went to Scout, not where it was first meant to go')
    // A familiar that was made another kind: both kinds by the names the page has, a template of the user's by its own.
    expect(say('duty_changed', { session_id: 'scout', detail: { from: 'scout', to: 'general', by: 'user' } }))
      .toBe(`Scout was changed from ${words.home.presets.scout} to ${words.home.presets.general}`)
    expect(say('duty_changed', { session_id: 'scout', detail: { from: 'general', to: 'translator', by: 'user' } }))
      .toBe(`Scout was changed from ${words.home.presets.general} to translator`)
  })

  it('has a line for where a commission was decided to go only when it went elsewhere', () => {
    const decided = (detail: Record<string, unknown>) => toldInFeed(entry('orchestrated', { detail }))
    expect(decided({ action: 'continue' })).toBe(false)
    expect(decided({ action: 'continue', direct: true })).toBe(false)
    // Gone on as decided, but in another familiar: the host says where only when it went elsewhere.
    expect(decided({ action: 'continue', placed: 'continue' })).toBe(true)
    expect(decided({ action: 'continue', placed: '' })).toBe(false)
    expect(decided({ action: 'continue', placed: 7 })).toBe(false)
    expect(decided({ action: 'continue', placed: 'summon_in_project' })).toBe(true)
    for (const kind of ['family_formed', 'leader_derived', 'handed_over', 'filed', 'kind_not_known']) {
      expect(toldInFeed(entry(kind))).toBe(true)
    }
  })
})

const member = (over: Partial<ColonyMember> = {}): ColonyMember => ({
  id: 'lead', name: 'Blog', avatar: 'boss', leader: true, parent: null, look: 'working', said: '', hidden: false, ...over,
})
const territory = (members: ColonyMember[], over: Partial<Territory> = {}): Territory => ({ key: 'project:Blog', name: 'Blog', loose: false, members, ...over })
const pair = () => territory([
  member(), member({ id: 'kid', name: 'Kid', avatar: 'worker', leader: false, parent: 'lead', look: 'waiting_user' }),
  member({ id: 'other', name: 'Other', avatar: 'general', leader: false, look: 'idle', said: 'found it' }),
])
/** The canvas with the props it needs, and what it says back. */
function canvas(lands: Territory[], over: Record<string, unknown> = {}) {
  const said: Record<string, unknown[][]> = {}
  const told = (name: string) => (...args: unknown[]) => { (said[name] ??= []).push(args) }
  const props = {
    lands, askId: null, replaying: false, answering: {}, failed: {}, parting: '',
    onOpen: told('open'), onOpenLand: told('openLand'), onAsk: told('ask'), onPickAsk: told('pickAsk'), onAnswer: told('answer'),
    onTeam: told('team'), onHolding: told('holding'), onPart: told('part'),
    ...over,
  }
  return { props, said }
}
const lines = () => [...document.querySelectorAll('[data-testid="colony-lines"] line')].map(line => line.getAttribute('data-line'))

describe('the colony canvas', () => {
  it('draws each familiar by how it stands, with what it said above it, and none that is not there now', async () => {
    const { props } = canvas([pair()])
    const { state } = await mount(ColonyCanvas, props)
    expect([...document.querySelectorAll('[data-cat]')].map(element => [element.getAttribute('data-cat'), element.getAttribute('data-look'), element.getAttribute('data-group')])).toEqual([
      ['lead', 'working', 'project:Blog'], ['kid', 'waiting_user', 'project:Blog'], ['other', 'idle', 'project:Blog'],
    ])
    expect(document.querySelector('[data-said="other"]')?.textContent).toBe('found it')
    expect(document.querySelector('[data-said="lead"]')).toBeNull()
    // Named for whoever reads the page aloud, with how it stands.
    expect(cat('kid')?.getAttribute('aria-label')).toBe(words.colony.catLabel.replace('{name}', 'Kid').replace('{state}', words.home.states.waiting_user))
    // One pad and one tag for the project; the one that waits makes it a group that waits.
    expect(document.querySelector('path[data-pad="project:Blog"]')?.getAttribute('class')).toContain('cc-pad--ask')
    const tag = document.querySelector('[data-tag="project:Blog"]')
    expect(tag?.querySelector('.cc-tag__name')?.textContent).toBe('Blog')
    expect(tag?.querySelector('.cc-tag__note')?.textContent).toBe(words.colony.tags.waiting)
    // It waits without a question to show: no bubble, no mark.
    expect(document.querySelector('[data-ask-of]')).toBeNull()
    expect(document.querySelector('[data-ask-label]')).toBeNull()
    // Nothing is drawn between them while none is held, and nothing is offered to put back before anything was moved.
    expect(lines()).toEqual([])
    expect(byTest('colony-tidy')).toBeNull()
    expect(byTest('colony-gate')?.classList.contains('on')).toBe(false)
    const now = pair()
    now.members[2]!.hidden = true
    state.props = { ...state.props, lands: [now] }
    await flush()
    expect(cat('other')).toBeNull()
    expect(document.querySelector('[data-said="other"]')).toBeNull()
    // Where the frame loop is there it walks off first: no more to be pressed or reached with the keys meanwhile.
    const going = document.querySelector('[data-cat="other"]')
    if (going) {
      expect(going.classList.contains('is-leaving')).toBe(true)
      expect(going.getAttribute('tabindex')).toBe('-1')
    }
  })

  it('opens a familiar that is pressed, or has the focus when Enter or Space is pressed, and a project by its name', async () => {
    const loose = territory([member({ id: 'odd', name: 'Odd', avatar: 'general', leader: false, look: 'idle' })], { key: 'loose', name: 'Loose', loose: true })
    const { props, said } = canvas([pair(), loose])
    await mount(ColonyCanvas, props)
    cat('kid')!.click()
    cat('lead')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    cat('odd')!.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true }))
    // Another key opens nothing.
    cat('odd')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', bubbles: true }))
    expect(said.open).toEqual([['project:Blog', 'kid'], ['project:Blog', 'lead'], ['loose', 'odd']])
    const projectName = document.querySelector('[data-tag="project:Blog"] .cc-tag__main') as HTMLElement
    expect(projectName.tagName).toBe('BUTTON')
    projectName.click()
    // The loose ones are no project: their name is only a name.
    const looseName = document.querySelector('[data-tag="loose"] .cc-tag__main') as HTMLElement
    expect(looseName.tagName).toBe('SPAN')
    looseName.click()
    expect(said.openLand).toEqual([['project:Blog']])
  })


  it('takes a group that is leaving out of the keyboard’s way while its tag fades', async () => {
    const loose = territory([member({ id: 'odd', name: 'Odd', avatar: 'general', leader: false, look: 'idle' })], { key: 'loose', name: 'Loose', loose: true })
    sized()
    const { props } = canvas([pair(), loose])
    const { state } = await mount(ColonyCanvas, props)
    await engineThere()
    expect(tagOf('loose')?.hasAttribute('inert')).toBe(false)
    state.props = { ...state.props, lands: [pair()] }
    await flush()
    // Still there a moment, fading: nothing in it is reached with the keys.
    const going = document.querySelector('[data-tag="loose"]')
    expect(going?.classList.contains('is-leaving')).toBe(true)
    expect(going?.hasAttribute('inert')).toBe(true)
    expect(tagOf('project:Blog')?.hasAttribute('inert')).toBe(false)
  })
  it('lets one that came back and left again go its whole way, not cut short by the first time it left', async () => {
    const loose = territory([member({ id: 'odd', name: 'Odd', avatar: 'general', leader: false, look: 'idle' })], { key: 'loose', name: 'Loose', loose: true })
    sized()
    const { props } = canvas([pair(), loose])
    const { state } = await mount(ColonyCanvas, props)
    await engineThere()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const show = async (lands: Territory[]) => { state.props = { ...state.props, lands }; await flush() }
    const later = async (ms: number) => { vi.advanceTimersByTime(ms); await flush() }
    const tag = () => document.querySelector('[data-tag="loose"]')
    const odd = () => document.querySelector('[data-cat="odd"]')
    await show([pair()])
    await later(1000)
    await show([pair(), loose])
    await show([pair()])
    // 1.7 seconds after it first left, 0.7 after it left again: its tag still fades, it still walks.
    await later(700)
    expect(tag()).not.toBeNull()
    expect(odd()).not.toBeNull()
    // 4.2 seconds after it first left: the tag is gone, it walks on.
    await later(2500)
    expect(tag()).toBeNull()
    expect(odd()).not.toBeNull()
    await later(1000)
    expect(odd()).toBeNull()
  })

  it('shows what one asks beside it, a mark at the shoulders of the others, and answers from there', async () => {
    const ask = (id: string) => ({ id, kind: 'permission', category: 'run_command', detail: { command: `npm run ${id}` }, options: ['once', 'deny'] })
    const lands = [territory([
      member({ id: 's1', name: 'Tabby', avatar: 'worker', leader: false, look: 'waiting_user', ask: ask('q1'), commission: 'c1' }),
      member({ id: 's2', name: 'Soot', avatar: 'worker', leader: false, look: 'waiting_user', ask: ask('q2'), commission: 'c2' }),
      // At work again, whatever its card still carries: it asks nothing.
      member({ id: 's3', name: 'Ash', avatar: 'general', leader: false, look: 'working', said: 'half way', ask: ask('q3'), commission: 'c3' }),
      // Not there yet: what it asks is answered in full.
      member({ id: 'beside:c9', name: 'Newcomer', avatar: 'general', leader: false, parent: 's1', look: 'unborn' }),
    ])]
    const { props, said } = canvas(lands, { askId: 's1' })
    await mount(ColonyCanvas, props)
    const bubble = document.querySelector('[data-ask-of="s1"]')!
    expect(bubble).toBeTruthy()
    // Beside its button, not in it: a press in it neither picks the familiar up nor opens it.
    expect(bubble.closest('[data-cat]')).toBeNull()
    expect(bubble.querySelector('[data-testid="bubble-asked"]')?.textContent).toContain('npm run q1')
    expect([...document.querySelectorAll('[data-ask-label]')].map(mark => mark.getAttribute('data-ask-label'))).toEqual(['s2', 'beside:c9'])
    expect(document.querySelector('[data-said="s3"]')?.textContent).toBe('half way')
    ;(document.querySelector('[data-ask-label="s2"]') as HTMLElement).click()
    ;(document.querySelector('[data-ask-label="beside:c9"]') as HTMLElement).click()
    expect(said.pickAsk).toEqual([['s2']])
    ;(bubble.querySelector('[data-choice="deny"]') as HTMLElement).click()
    ;(bubble.querySelector('[data-testid="bubble-more"]') as HTMLElement).click()
    expect(said.answer).toEqual([['s1', { choice: 'deny' }]])
    expect(said.ask).toEqual([['beside:c9'], ['s1']])
    expect(said.open).toBeUndefined()
  })

  it('marks one that waits without a question to show as well, and opens its talk from there', async () => {
    const lands = [territory([
      member(), member({ id: 'kid', name: 'Kid', avatar: 'worker', leader: false, parent: 'lead', look: 'waiting_user', ask: null, commission: 'c1' }),
    ])]
    const { props, said } = canvas(lands)
    await mount(ColonyCanvas, props)
    // Nothing for the bubble: the mark at its shoulder is how it is answered.
    expect(document.querySelector('[data-ask-of]')).toBeNull()
    const mark = document.querySelector('[data-ask-label="kid"]') as HTMLElement | null
    expect(mark).toBeTruthy()
    mark!.click()
    // Waiting for a word in its talk: that is where it is answered.
    expect(said.open).toEqual([['project:Blog', 'kid']])
    expect(said.ask).toBeUndefined()
    expect(said.pickAsk).toBeUndefined()
  })

  it('makes room for the bubble anew when it grows (another question of the same familiar)', async () => {
    sized()
    let tall = 150
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) { return this.classList.contains('cc-ask') ? 260 : 0 })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.classList.contains('cc-ask') ? tall : 0 })
    const watched: Array<{ el: Element; tell: () => void }> = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(private callback: ResizeObserverCallback) {}
      observe(el: Element) { watched.push({ el, tell: () => this.callback([], this as unknown as ResizeObserver) }) }
      disconnect() {}
      unobserve() {}
    })
    const ask = { id: 'q1', kind: 'permission', category: 'run_command', detail: { command: 'npm run q1' }, options: ['once', 'deny'] }
    const lands = [territory([
      member(), member({ id: 'kid', name: 'Kid', avatar: 'worker', leader: false, parent: 'lead', look: 'waiting_user', ask, commission: 'c1' }),
    ])]
    await mount(ColonyCanvas, canvas(lands, { askId: 'kid' }).props)
    const frame = document.querySelector('[data-ask-of="kid"]') as HTMLElement
    const before = frame.style.transform
    expect(before).toContain('translate')
    // The same one asks something longer: the bubble is higher, and stands where that fits.
    tall = 420
    for (const each of watched.filter(item => item.el === frame)) each.tell()
    await flush()
    expect(frame.style.transform).not.toBe(before)
  })

  it('puts what one says where it belongs at once, while the loop stands still with reduced motion', async () => {
    sized()
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query.includes('reduce'), media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }))
    const { props } = canvas([pair()])
    const { state } = await mount(ColonyCanvas, props)
    await engineThere()
    await frames()
    expect(colonyEngine()!.running).toBe(false)
    const now = pair()
    now.members[0]!.said = 'finished the draft'
    state.props = { ...state.props, lands: [now] }
    await flush()
    await frames()
    expect((document.querySelector('[data-said="lead"]') as HTMLElement | null)?.style.transform).toContain('translate')
  })

  it('carries a familiar that is dragged, draws whom it has to do with while it is held, and opens nothing with the click that ends it', async () => {
    sized()
    const { props, said } = canvas([pair()], { links: { lead: ['other'] } })
    await mount(ColonyCanvas, props)
    await engineThere()
    pointer(cat('lead'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 320, 310)
    pointer(window, 'pointermove', 120, 150)
    await frames()
    // To the one it started and the one it waits for: two lines; held, it is drawn as held.
    expect(lines().sort()).toEqual(['kid', 'other'])
    expect(said.holding).toEqual([[true]])
    expect(cat('lead')?.classList.contains('is-held')).toBe(true)
    pointer(window, 'pointerup', 120, 150)
    cat('lead')!.click()
    await frames()
    expect(lines()).toEqual([])
    expect(said.holding).toEqual([[true], [false]])
    // The click that ends a drag opens nothing; a click a while later does.
    expect(said.open).toBeUndefined()
    await new Promise(resolve => setTimeout(resolve, 150))
    cat('lead')!.click()
    expect(said.open).toEqual([['project:Blog', 'lead']])
  })

  it('keeps the gate in view where the window gets lower than the canvas while a familiar is held', async () => {
    sized()
    let high = 1000
    vi.spyOn(window, 'innerHeight', 'get').mockImplementation(() => high)
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const height = this.classList.contains('cc') ? parseFloat(this.style.height) : high
      return { left: 0, top: 0, width: 800, height, right: 800, bottom: height, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
    })
    await mount(ColonyCanvas, canvas([pair()]).props)
    await engineThere()
    const lift = () => parseFloat(byTest('colony-gate')!.style.getPropertyValue('--cc-gate-lift') || '0')
    pointer(cat('lead'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 320, 310)
    pointer(window, 'pointermove', 220, 250)
    await frames()
    expect(byTest('colony-gate')?.classList.contains('on')).toBe(true)
    expect(lift()).toBe(0)
    // Lower than the canvas gets: the gate stands at the window's foot, not where the canvas's was.
    high = 400
    window.dispatchEvent(new Event('resize'))
    await flush()
    const canvasHigh = parseFloat(byTest('colony-field')!.style.height)
    expect(canvasHigh).toBeGreaterThan(400)
    expect(canvasHigh).toBeLessThan(900)
    expect(lift()).toBe(canvasHigh - 400)
  })

  it('keeps where a group was dragged to: the group gathers there, it is sent to the host, and can be put back', async () => {
    sized()
    const { props } = canvas([pair()])
    await mount(ColonyCanvas, props)
    await engineThere()
    const before = (colonyEngine()!.debug().cats as Array<{ id: string; ax: number }>).find(each => each.id === 'lead')!.ax
    // The leader dragged far to the left: the whole group follows it there once it was let go.
    pointer(cat('lead'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 310, 300)
    pointer(window, 'pointermove', 100, 300)
    pointer(window, 'pointerup', 100, 300)
    expect(colonyEngine()!.debug().pending).toEqual(['project:Blog'])
    await vi.waitFor(() => expect(byTest('colony-tidy')).toBeTruthy(), { timeout: 3000 })
    await vi.waitFor(() => expect(api.saveColonyLayout).toHaveBeenCalled(), { timeout: 3000 })
    const [sent, how] = api.saveColonyLayout.mock.calls[0]!
    expect(how).toEqual({ merge: true })
    // One key for the group, of its own kind; nothing of the familiars one by one.
    expect(Object.keys(sent)).toEqual(['colony.group:project:Blog'])
    expect((sent as Record<string, { x: number }>)['colony.group:project:Blog']!.x).toBeLessThan(before / 8)
    // Put back: the place is forgotten at the host, and nothing is offered to put back any more.
    byTest('colony-tidy')!.click()
    await flush()
    expect(byTest('colony-tidy')).toBeNull()
    await vi.waitFor(() => expect(api.saveColonyLayout).toHaveBeenLastCalledWith({ 'colony.group:project:Blog': null }, { merge: true }), { timeout: 3000 })
  })

  it('moves no group before where they were left was read from the host', async () => {
    sized()
    let answer: (value: unknown) => void = () => {}
    api.getColonyLayout.mockReturnValue(new Promise(resolve => { answer = resolve }))
    const { props } = canvas([pair()])
    await mount(ColonyCanvas, props)
    await engineThere()
    const press = () => {
      const key = new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true })
      cat('kid')!.dispatchEvent(key)
      return key.defaultPrevented
    }
    // Still on its way: the keys are the page's, and nothing is moved (nor sent).
    expect(press()).toBe(false)
    // A swipe from a pad scrolls the page then (nothing would be dragged).
    const touch = () => {
      const start = new Event('touchstart', { bubbles: true, cancelable: true })
      document.querySelector('path[data-pad="project:Blog"]')!.dispatchEvent(start)
      return start.defaultPrevented
    }
    expect(touch()).toBe(false)
    pointer(cat('lead'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 320, 300)
    pointer(window, 'pointermove', 100, 300)
    pointer(window, 'pointerup', 100, 300)
    await flush()
    expect(colonyEngine()!.debug().manual).toBe(false)
    expect(api.saveColonyLayout).not.toHaveBeenCalled()
    answer({ positions: {} })
    await flush()
    expect(touch()).toBe(true)
    expect(press()).toBe(true)
    expect(colonyEngine()!.debug().manual).toBe(true)
  })

  it('moved after the first read failed: sends only that group, and the others stand where the host kept them once read', async () => {
    sized()
    let answer: (value: unknown) => void = () => {}
    api.getColonyLayout.mockRejectedValueOnce(new Error('offline')).mockReturnValue(new Promise(resolve => { answer = resolve }))
    const loose = territory([member({ id: 'odd', name: 'Odd', avatar: 'general', leader: false, look: 'idle' })], { key: 'loose', name: 'Loose', loose: true })
    const { props } = canvas([pair(), loose])
    await mount(ColonyCanvas, props)
    await engineThere()
    cat('kid')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    await flush()
    await vi.waitFor(() => expect(api.saveColonyLayout).toHaveBeenCalledTimes(1), { timeout: 3000 })
    // Not the loose ones too, though they stand somewhere: where the host keeps them is not known yet.
    expect(Object.keys(api.saveColonyLayout.mock.calls[0]![0])).toEqual(['colony.group:project:Blog'])
    const blog = (colonyEngine()!.debug().pads as Record<string, { cx: number }>)['project:Blog']!.cx
    // The window grows higher meanwhile; then the host is read again (the network is back), and answers.
    vi.spyOn(window, 'innerHeight', 'get').mockReturnValue(1500)
    window.dispatchEvent(new Event('resize'))
    await flush()
    window.dispatchEvent(new Event('online'))
    answer({ positions: { 'colony.group:loose': { x: 15, y: 85 }, 'colony.group:project:Blog': { x: 5, y: 5 } } })
    await vi.waitFor(() => {
      const d = colonyEngine()!.debug()
      // Where the loose one is to stand: where the host keeps it, on the canvas as it is drawn now (not as high as it was).
      const odd = (d.cats as Array<{ id: string; ax: number; ay: number }>).find(each => each.id === 'odd')!
      expect(Math.abs(odd.ax / d.W - 0.15)).toBeLessThan(0.04)
      expect(Math.abs(odd.ay / d.H - 0.85)).toBeLessThan(0.04)
      // The group moved here stays where it was moved to.
      expect(Math.abs((d.pads as Record<string, { cx: number }>)['project:Blog']!.cx - blog)).toBeLessThan(40)
    }, { timeout: 3000 })
  })

  // Clear of the Blog group and of the edges, so that nothing but the scale decides where it is drawn.
  const PLACE = { x: 25, y: 25 }
  it('puts places read late on the canvas as drawn now, also where the window got narrower and the colony is drawn smaller', async () => {
    sized()
    let wide = 800
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(function (this: HTMLElement) { return this.classList.contains('cc') ? wide : 0 })
    // The host as it is: it keeps what it is sent (merged) and answers with all it keeps.
    const kept: Record<string, unknown> = { 'colony.group:loose': { ...PLACE } }
    api.saveColonyLayout.mockImplementation(async (changes: Record<string, unknown>) => {
      for (const [key, value] of Object.entries(changes)) { if (value === null) delete kept[key]; else kept[key] = value }
      return { positions: { ...kept } }
    })
    let answer: (value: unknown) => void = () => {}
    api.getColonyLayout.mockRejectedValueOnce(new Error('offline')).mockReturnValue(new Promise(resolve => { answer = resolve }))
    const loose = territory([member({ id: 'odd', name: 'Odd', avatar: 'general', leader: false, look: 'idle' })], { key: 'loose', name: 'Loose', loose: true })
    await mount(ColonyCanvas, canvas([pair(), loose]).props)
    await engineThere()
    cat('kid')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    await flush()
    const s0 = colonyEngine()!.debug().s
    // Narrower: the colony as the user left it no longer fits, and is drawn smaller.
    wide = 520
    window.dispatchEvent(new Event('resize'))
    await flush()
    expect(colonyEngine()!.debug().s).toBeLessThan(s0 - 10)
    window.dispatchEvent(new Event('online'))
    answer({ positions: { ...kept } })
    await flush()
    // Where the loose group is laid out to stand (its familiars walk there in their own time), as the host keeps it.
    const odd = () => {
      const d = colonyEngine()!.debug()
      const at = (d.middles as Record<string, { x: number; y: number }>).loose!
      return { x: (100 * at.x) / d.W, y: (100 * at.y) / d.H }
    }
    await vi.waitFor(() => {
      expect(Math.abs(odd().x - PLACE.x)).toBeLessThan(4)
      expect(Math.abs(odd().y - PLACE.y)).toBeLessThan(4)
    }, { timeout: 3000 })
    // Another step of the Blog group: the loose ones are not sent anywhere else than where the host keeps them.
    api.saveColonyLayout.mockClear()
    cat('kid')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }))
    await vi.waitFor(() => expect(api.saveColonyLayout).toHaveBeenCalled(), { timeout: 3000 })
    // What the host keeps of them afterwards: still where it kept them (sent again only within rounding, if at all).
    await flush()
    const now = kept['colony.group:loose'] as { x: number; y: number }
    expect(Math.abs(now.x - PLACE.x)).toBeLessThan(2)
    expect(Math.abs(now.y - PLACE.y)).toBeLessThan(2)
  })

  it('leaves a group the user put somewhere where it is, when places read late come in', async () => {
    sized()
    // The host as it is: it keeps what it is sent (merged) and answers with all it keeps. B is kept far to the right.
    const kept: Record<string, unknown> = { 'colony.group:project:B': { x: 94, y: 50 } }
    api.saveColonyLayout.mockImplementation(async (changes: Record<string, unknown>) => {
      for (const [key, value] of Object.entries(changes)) { if (value === null) delete kept[key]; else kept[key] = value }
      return { positions: { ...kept } }
    })
    let answer: (value: unknown) => void = () => {}
    api.getColonyLayout.mockRejectedValueOnce(new Error('offline')).mockReturnValue(new Promise(resolve => { answer = resolve }))
    const one = (key: string, id: string) => territory([member({ id, name: id, avatar: 'general', leader: false, look: 'idle' })], { key: `project:${key}`, name: key })
    await mount(ColonyCanvas, canvas([one('A', 'a1'), one('B', 'b1')]).props)
    await engineThere()
    // A taken to the left edge.
    for (let step = 0; step < 8; step += 1) {
      cat('a1')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }))
      await flush()
    }
    const mid = () => (colonyEngine()!.debug().middles as Record<string, { x: number; y: number }>)['project:A']!
    const before = mid()
    const s0 = colonyEngine()!.debug().s
    // Read at last: with B far to the right, the colony as it stands then is wider than before.
    window.dispatchEvent(new Event('online'))
    answer({ positions: { ...kept } })
    await flush()
    expect((colonyEngine()!.debug().middles as Record<string, { x: number }>)['project:B']!.x / 800).toBeGreaterThan(0.85)
    const after = mid()
    // Drawn the same size as before, and A where the user left it.
    expect(colonyEngine()!.debug().s).toBeCloseTo(s0, 3)
    expect(Math.abs(after.x - before.x)).toBeLessThan(1)
    expect(Math.abs(after.y - before.y)).toBeLessThan(1)
  })

  /** The host is read again (the network is back) while the Blog group is dragged by its pad; then it is put down or called off. */
  async function readWhileDragged(end: 'pointerup' | 'pointercancel', loosePlace = { x: 8, y: 8 }) {
    sized()
    let answer: (value: unknown) => void = () => {}
    api.getColonyLayout.mockRejectedValueOnce(new Error('offline')).mockReturnValue(new Promise(resolve => { answer = resolve }))
    const loose = territory([member({ id: 'odd', name: 'Odd', avatar: 'general', leader: false, look: 'idle' })], { key: 'loose', name: 'Loose', loose: true })
    await mount(ColonyCanvas, canvas([pair(), loose]).props)
    await engineThere()
    const middle = () => {
      const blog = (colonyEngine()!.debug().cats as Array<{ ax: number; group: string }>).filter(each => each.group === 'project:Blog')
      return blog.reduce((sum, each) => sum + each.ax, 0) / blog.length
    }
    const before = middle()
    const pad = document.querySelector('path[data-pad="project:Blog"]')
    pointer(pad, 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 310, 300)
    pointer(window, 'pointermove', 360, 300)
    window.dispatchEvent(new Event('online'))
    // By default far from where Blog is dragged to (so it is not put against it): only where each is kept matters here.
    const origin = () => ({ ...(colonyEngine()!.debug().pos as Record<string, { x: number; y: number }>)['project:Blog']! })
    const startedAt = origin()
    answer({ positions: { 'colony.group:project:Blog': { x: 85, y: 85 }, 'colony.group:loose': loosePlace } })
    await flush()
    const originWhileHeld = origin()
    // Where the group is laid out to stand (its middle, in percent of the canvas), as the host keeps it.
    const laidOut = () => {
      const d = colonyEngine()!.debug()
      const at = (d.middles as Record<string, { x: number; y: number }>)['project:Blog']!
      return { x: (100 * at.x) / d.W, y: (100 * at.y) / d.H }
    }
    const held = laidOut()
    pointer(window, end, 360, 300)
    // How far that went the moment it is let go (before anything else lays the canvas out again).
    const now = laidOut()
    const atRelease = { x: now.x - held.x, y: now.y - held.y }
    await flush()
    await frames()
    return { before, middle, atRelease, startedAt, originWhileHeld }
  }

  it('keeps a group dragged while the host is read where the user puts it, and the others where the host kept them', async () => {
    const { middle } = await readWhileDragged('pointerup')
    await vi.waitFor(() => {
      const d = colonyEngine()!.debug()
      // Where the drag took it (and put against the loose ones, as a drop near them is), not to where the host kept it
      // (far right, far down).
      expect(middle() / d.W).toBeLessThan(0.72)
      expect((d.pads as Record<string, { cy: number }>)['project:Blog']!.cy / d.H).toBeLessThan(0.75)
      // The loose ones, not in hand, where the host kept them (top left, as far as the canvas lets them go).
      const odd = (d.cats as Array<{ id: string; ax: number; ay: number }>).find(each => each.id === 'odd')!
      expect(odd.ax / d.W).toBeLessThan(0.2)
      expect(odd.ay / d.H).toBeLessThan(0.3)
    }, { timeout: 3000 })
    await vi.waitFor(() => expect(api.saveColonyLayout).toHaveBeenCalled(), { timeout: 3000 })
    const sent = api.saveColonyLayout.mock.calls.at(-1)![0] as Record<string, { x: number } | null>
    expect(sent['colony.group:project:Blog']!.x).toBeLessThan(70)
  })

  it('lets a group dragged while the host is read take the host’s place once the drag is called off', async () => {
    const { atRelease } = await readWhileDragged('pointercancel')
    // Not moved by the user: as soon as it is let go, towards where the host kept it (right and down, as far as the
    // canvas lets a group this large go).
    expect(atRelease.x).toBeGreaterThan(5)
    expect(atRelease.y).toBeGreaterThan(5)
    expect(api.saveColonyLayout).not.toHaveBeenCalled()
  })

  it('makes the others give way to a group in hand when the host is read, so the drag goes on from where it began', async () => {
    // The host keeps the loose ones right where Blog stands as it is picked up.
    const { startedAt, originWhileHeld } = await readWhileDragged('pointerup', { x: 60, y: 64 })
    // Where it began, within the rounding of laying the canvas out again (a fiftieth of a body).
    expect(Math.abs(originWhileHeld.x - startedAt.x)).toBeLessThan(0.02)
    expect(Math.abs(originWhileHeld.y - startedAt.y)).toBeLessThan(0.02)
  })

  it('leaves a group in hand where it is, and how large all are drawn, though many more come; once let go all are laid out anew', async () => {
    sized()
    const { props } = canvas([pair()])
    const { state } = await mount(ColonyCanvas, props)
    await engineThere()
    const now = () => {
      const d = colonyEngine()!.debug()
      return { s: d.s, at: { ...(d.middles as Record<string, { x: number; y: number }>)['project:Blog']! } }
    }
    const before = now()
    pointer(document.querySelector('path[data-pad="project:Blog"]'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 310, 300)
    pointer(window, 'pointermove', 340, 300)
    const more = Array.from({ length: 4 }, (_, i) => territory([member({ id: `lead-${i}` }), member({ id: `kid-${i}`, leader: false, parent: `lead-${i}` })], { key: `project:P${i}`, name: `P${i}` }))
    state.props = { ...state.props, lands: [...more, pair()] }
    await flush()
    const held = now()
    expect(held.s).toBe(before.s)
    expect(Math.hypot(held.at.x - before.at.x, held.at.y - before.at.y)).toBeLessThan(0.5)
    // The drag is called off: now there are more than fit as large as that.
    pointer(window, 'pointercancel', 340, 300)
    await flush()
    expect(now().s).toBeLessThan(before.s)
  })

  it('parts two groups that came to crowd each other while both were in hand, once the drag of one is called off', async () => {
    sized()
    const trip = (n: number) => territory([
      member({ id: 'guide', name: 'Guide' }), ...Array.from({ length: n }, (_, i) => member({ id: `g${i}`, name: `G${i}`, leader: false, parent: 'guide' })),
    ], { key: 'project:Trip', name: 'Trip' })
    const { props } = canvas([pair(), trip(1)])
    const { state } = await mount(ColonyCanvas, props)
    await engineThere()
    const at = (key: string) => (colonyEngine()!.debug().middles as Record<string, { x: number; y: number }>)[key]!
    const gap = () => colonyEngine()!.gapOf('project:Blog', 'project:Trip')!
    const dragPad = (key: string, dx: number, dy: number) => {
      pointer(document.querySelector(`path[data-pad="${key}"]`), 'pointerdown', 300, 300)
      pointer(window, 'pointermove', 310, 300)
      pointer(window, 'pointermove', 300 + dx, 300 + dy)
    }
    // One moved up against the other: from now on the groups stand where the user puts them.
    const from = at('project:Trip'), to = at('project:Blog')
    dragPad('project:Trip', (to.x - from.x) * 0.5, (to.y - from.y) * 0.5)
    pointer(window, 'pointerup', 300 + (to.x - from.x) * 0.5, 300 + (to.y - from.y) * 0.5)
    await flush()
    expect(colonyEngine()!.debug().manual).toBe(true)
    // One of Blog's just put down (its group gathers a moment later), and Trip picked up: both are in hand.
    pointer(cat('other'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 310, 300)
    pointer(window, 'pointermove', 330, 300)
    pointer(window, 'pointerup', 330, 300)
    dragPad('project:Trip', 40, 0)
    expect([...colonyEngine()!.inHand()].sort()).toEqual(['project:Blog', 'project:Trip'])
    state.props = { ...state.props, lands: [pair(), trip(8)] }
    await flush()
    expect(gap()).toBeLessThan(-0.1)
    pointer(window, 'pointercancel', 340, 300)
    await flush()
    expect(colonyEngine()!.debug().pending).toEqual(['project:Blog'])
    expect(gap()).toBeGreaterThan(-2e-3)
  })

  it('does not send where a group held back in hand stands, when another group is moved meanwhile', async () => {
    sized()
    let answer: (value: unknown) => void = () => {}
    api.getColonyLayout.mockRejectedValueOnce(new Error('offline')).mockReturnValue(new Promise(resolve => { answer = resolve }))
    const loose = territory([member({ id: 'odd', name: 'Odd', avatar: 'general', leader: false, look: 'idle' })], { key: 'loose', name: 'Loose', loose: true })
    await mount(ColonyCanvas, canvas([pair(), loose]).props)
    await engineThere()
    pointer(document.querySelector('path[data-pad="project:Blog"]'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 310, 300)
    window.dispatchEvent(new Event('online'))
    answer({ positions: { 'colony.group:project:Blog': { x: 85, y: 85 } } })
    await flush()
    // Blog still in hand; the loose ones moved with the keys.
    cat('odd')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
    await vi.waitFor(() => expect(api.saveColonyLayout).toHaveBeenCalled(), { timeout: 3000 })
    pointer(window, 'pointercancel', 310, 300)
    await flush()
    for (const [changes] of api.saveColonyLayout.mock.calls) expect(Object.keys(changes as object)).not.toContain('colony.group:project:Blog')
  })

  it('leaves the arrow keys to the page until the frame loop is there', async () => {
    sized()
    const { props } = canvas([pair()])
    await mount(ColonyCanvas, props)
    const press = () => {
      const key = new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true })
      cat('kid')!.dispatchEvent(key)
      return key.defaultPrevented
    }
    expect(colonyEngine()).toBeNull()
    expect(press()).toBe(false)
    await engineThere()
    expect(press()).toBe(true)
  })

  it('moves the whole group of the familiar that has the focus with the arrow keys', async () => {
    sized()
    const { props } = canvas([pair()])
    await mount(ColonyCanvas, props)
    await engineThere()
    cat('kid')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', bubbles: true }))
    await flush()
    expect(byTest('colony-tidy')).toBeNull()
    cat('kid')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    await flush()
    expect(byTest('colony-tidy')).toBeTruthy()
    expect(colonyEngine()!.debug().manual).toBe(true)
    await vi.waitFor(() => expect(api.saveColonyLayout).toHaveBeenCalledWith(
      { 'colony.group:project:Blog': expect.objectContaining({ x: expect.any(Number), y: expect.any(Number) }) }, { merge: true },
    ), { timeout: 3000 })
  })

  it('sends where a group was put on the way out when the page is left, and again once the network is back', async () => {
    sized()
    api.saveColonyLayout.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ positions: {} })
    const { props } = canvas([pair()])
    await mount(ColonyCanvas, props)
    await engineThere()
    cat('kid')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    await flush()
    expect(api.saveColonyLayout).not.toHaveBeenCalled()
    // Left before the moment it would have been sent: it is sent on the way out.
    cleanup?.()
    cleanup = undefined
    await vi.waitFor(() => expect(api.saveColonyLayout).toHaveBeenCalledTimes(1))
    const sent = api.saveColonyLayout.mock.calls[0]![0]
    // Not taken: back on the page, it goes again once the network is back, and the group is where it was put.
    await mount(ColonyCanvas, canvas([pair()]).props)
    expect(byTest('colony-tidy')).toBeTruthy()
    window.dispatchEvent(new Event('online'))
    await vi.waitFor(() => expect(api.saveColonyLayout).toHaveBeenCalledTimes(2))
    expect(api.saveColonyLayout.mock.calls[1]![0]).toEqual(sent)
  })

  it('puts the project away when one of it is dropped at the gate, and only a project, and not while replayed', async () => {
    sized()
    const loose = territory([member({ id: 'odd', name: 'Odd', avatar: 'general', leader: false, look: 'idle' })], { key: 'loose', name: 'Loose', loose: true })
    const { props, said } = canvas([pair(), loose])
    const { state } = await mount(ColonyCanvas, props)
    await engineThere()
    pointer(cat('kid'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 320, 310)
    await flush()
    expect(byTest('colony-gate')?.classList.contains('on')).toBe(true)
    expect(byTest('colony-gate')?.classList.contains('is-over')).toBe(false)
    pointer(window, 'pointercancel', 320, 310)
    const drop = await toGate('kid')
    expect(byTest('colony-gate')?.classList.contains('is-over')).toBe(true)
    drop()
    // It is drawn in first; asked about once it is inside.
    expect(said.part).toBeUndefined()
    await vi.waitFor(() => expect(said.part).toEqual([['Blog']]), { timeout: 2000 })
    state.props = { ...state.props, parting: 'Blog' }
    await flush()
    // There it stays, in an open gate, until it is said what becomes of it; the group is not gathered elsewhere for it.
    expect(cat('kid')!.classList.contains('is-inside')).toBe(true)
    expect(byTest('colony-gate')?.classList.contains('on')).toBe(true)
    expect(colonyEngine()!.debug().pending).toEqual([])
    state.props = { ...state.props, parting: '' }
    await flush()
    expect(cat('kid')!.classList.contains('is-inside')).toBe(false)
    await vi.waitFor(() => expect(byTest('colony-gate')?.classList.contains('on')).toBe(false), { timeout: 2000 })
    // Dropped anywhere else it is only put down.
    pointer(cat('kid'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 320, 310)
    pointer(window, 'pointerup', 200, 200)
    await flush()
    expect(said.part).toEqual([['Blog']])
    // The loose ones are no project: no gate, nothing put away.
    pointer(cat('odd'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 320, 310)
    await flush()
    expect(byTest('colony-gate')?.classList.contains('on')).toBe(false)
    pointer(window, 'pointerup', 750, 480)
    await flush()
    expect(said.part).toEqual([['Blog']])
    // While what happened is replayed nobody is picked up at all.
    const held = said.holding.length
    state.props = { ...state.props, replaying: true }
    await flush()
    pointer(cat('kid'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 750, 480)
    pointer(window, 'pointerup', 750, 480)
    await flush()
    expect(said.holding.length).toBe(held)
    expect(said.part).toEqual([['Blog']])
  })

  it('is moved only by the pointer that picked it up, whatever another finger does meanwhile', async () => {
    sized()
    const { props, said } = canvas([pair()])
    await mount(ColonyCanvas, props)
    await engineThere()
    pointer(cat('kid'), 'pointerdown', 300, 300)
    // A second finger comes down on another one, lifts, is taken away: none of that is this drag.
    pointer(cat('other'), 'pointerdown', 400, 300, 2)
    pointer(window, 'pointermove', 320, 330)
    pointer(window, 'pointerup', 400, 300, 2)
    pointer(window, 'pointercancel', 400, 300, 2)
    await flush()
    expect(said.holding).toEqual([[true]])
    expect(cat('kid')?.classList.contains('is-held')).toBe(true)
    expect(cat('other')?.classList.contains('is-held')).toBe(false)
    pointer(window, 'pointerup', 320, 330)
    await flush()
    expect(said.holding).toEqual([[true], [false]])
  })

  it('ends the drag, and says so, when what is held goes away', async () => {
    sized()
    const { props, said } = canvas([pair()])
    const { state } = await mount(ColonyCanvas, props)
    await engineThere()
    pointer(cat('kid'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 360, 350)
    expect(said.holding).toEqual([[true]])
    const without = pair()
    without.members = without.members.filter(each => each.id !== 'kid')
    state.props = { ...state.props, lands: [without] }
    await flush()
    expect(said.holding).toEqual([[true], [false]])
    // The whole canvas goes while one of it is held (the page is left).
    pointer(cat('other'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 360, 350)
    expect(said.holding).toEqual([[true], [false], [true]])
    cleanup?.()
    cleanup = undefined
    expect(said.holding).toEqual([[true], [false], [true], [false]])
  })
})

describe('the list of what happened', () => {
  it('lists the entries a line each, marks the moment shown, and asks to be shown the one pressed', async () => {
    const picked: number[] = []
    const { state } = await mount(ActivityFeed, { entries: story, current: null, nameOf, onPick: (index: number) => picked.push(index) })
    const rows = [...document.querySelectorAll('.row')]
    expect(rows.length).toBe(story.length)
    expect(rows[0].textContent).toContain('Blog was given: Move the blog')
    expect(document.querySelector('.row.now')).toBeNull()
    ;(rows[2].querySelector('button') as HTMLElement).click()
    expect(picked).toEqual([2])
    state.props = { entries: story, current: 2, nameOf }
    await flush()
    expect(document.querySelector('.row.now')?.textContent).toContain('Blog sent out Scout')
    expect(document.querySelectorAll('.row.later').length).toBe(story.length - 3)
  })

  it('says so while nothing is there, and draws only the latest of very many', async () => {
    const { state } = await mount(ActivityFeed, { entries: [], current: null, nameOf, loading: true })
    expect(byTest('activity-feed')?.textContent).toContain(words.activity.loading)
    state.props = { entries: [], current: null, nameOf, loading: false }
    await flush()
    expect(byTest('activity-feed')?.textContent).toContain(words.activity.nothing)
    const many = Array.from({ length: 450 }, (_, n) => entry('started', { at: n, cursor: `e${n}.m0` }))
    state.props = { entries: many, current: null, nameOf }
    await flush()
    expect(document.querySelectorAll('.row').length).toBe(200)
    expect(byTest('activity-feed')?.textContent).toContain(words.activity.earlierLeftOut.replace('{count}', '250'))
    // The ones before them are drawn when asked for, two hundred at a time, until all are there.
    byTest('activity-earlier')!.click()
    await flush()
    expect(document.querySelectorAll('.row').length).toBe(400)
    expect(byTest('activity-feed')?.textContent).toContain(words.activity.earlierLeftOut.replace('{count}', '50'))
    byTest('activity-earlier')!.click()
    await flush()
    expect(document.querySelectorAll('.row').length).toBe(450)
    expect(byTest('activity-earlier')).toBeNull()
  })

  it('leaves out where a commission was decided to go unless it went elsewhere, and keeps each moment where it is', async () => {
    const decided = (at: number, placed?: string) => entry('orchestrated', {
      at, cursor: `e${at}.m0`, peer: { type: 'session', session_id: 'scout', commission_id: null },
      detail: placed ? { action: 'continue', placed } : { action: 'continue' },
    })
    const entries = [
      decided(1), entry('filed', { at: 2, cursor: 'e2.m0', text: 'Move the blog' }), decided(3, 'summon_stray'),
      decided(4), entry('started', { at: 5, cursor: 'e5.m0' }),
    ]
    const picked: number[] = []
    const { state } = await mount(ActivityFeed, { entries, current: null, nameOf, onPick: (index: number) => picked.push(index) })
    const rows = [...document.querySelectorAll('.row')]
    expect(rows.map(row => row.getAttribute('data-entry'))).toEqual(['filed', 'orchestrated', 'started'])
    // Pressed, a line asks for its own moment: those left out are still there to replay.
    ;(rows[0].querySelector('button') as HTMLElement).click()
    ;(rows[2].querySelector('button') as HTMLElement).click()
    expect(picked).toEqual([1, 4])
    // A moment replayed that the list has no line for: the line of what happened last before it is the one marked.
    state.props = { entries, current: 3, nameOf }
    await flush()
    expect(document.querySelector('.row.now')?.getAttribute('data-entry')).toBe('orchestrated')
    expect([...document.querySelectorAll('.row.later')].map(row => row.getAttribute('data-entry'))).toEqual(['started'])
    state.props = { entries, current: 0, nameOf }
    await flush()
    expect(document.querySelector('.row.now')).toBeNull()
    expect(document.querySelectorAll('.row.later').length).toBe(3)
    // Those it has no line for are not counted among those left out.
    const many = [
      ...Array.from({ length: 100 }, (_, n) => decided(n)),
      ...Array.from({ length: 300 }, (_, n) => entry('started', { at: 100 + n, cursor: `e${100 + n}.m0` })),
    ]
    state.props = { entries: many, current: null, nameOf }
    await flush()
    expect(document.querySelectorAll('.row').length).toBe(200)
    expect(byTest('activity-feed')?.textContent).toContain(words.activity.earlierLeftOut.replace('{count}', '100'))
    // However many of those come last, the latest lines before them are drawn, and those before these are offered.
    const buried = [
      ...Array.from({ length: 300 }, (_, n) => entry('started', { at: n, cursor: `e${n}.m0` })),
      ...Array.from({ length: 250 }, (_, n) => decided(300 + n)),
    ]
    state.props = { entries: buried, current: null, nameOf, onPick: (index: number) => picked.push(index) }
    await flush()
    const drawn = [...document.querySelectorAll('.row')]
    expect(drawn.length).toBe(200)
    expect(byTest('activity-feed')?.textContent).toContain(words.activity.earlierLeftOut.replace('{count}', '100'))
    ;(drawn[199].querySelector('button') as HTMLElement).click()
    expect(picked.at(-1)).toBe(299)
    state.props = { entries: buried.slice(290), current: null, nameOf }
    await flush()
    expect(document.querySelectorAll('.row').length).toBe(10)
    expect(byTest('activity-earlier')).toBeNull()
  })
})

describe('the colony on the home page', () => {
  it.each(['translator', 'shadow', 'scout'])('replays a departed %s with its own costume or the shadow source', async preset => {
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValue({ entries: [
      entry('child_started', { cursor: 'e1.m0', peer: { type: 'session', session_id: 'gone' }, detail: { preset } }),
      entry('child_returned', { cursor: 'e2.m0', session_id: 'gone', peer: { type: 'session', session_id: 'lead' } }),
    ], next: 'e2.m0', more: false })
    await mount(FamiliarColony)
    const slider = byTest('replay-slider') as HTMLInputElement
    slider.value = '0'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    const sprite = cat('gone')?.querySelector('.sprite')
    expect(sprite?.getAttribute('data-role')).toBe(preset === 'shadow' ? 'boss' : preset === 'scout' ? 'scout' : 'general')
    expect(Boolean(sprite?.querySelector('[data-part="crown"]'))).toBe(preset === 'shadow')
  })
  it('shows the projects as groups with what the one that waits asks beside it', async () => {
    await mount(FamiliarColony)
    expect([...document.querySelectorAll('[data-tag]')].map(element => element.getAttribute('data-tag'))).toEqual(['project:Blog', 'loose'])
    expect(cat('lead')?.getAttribute('data-look')).toBe('working')
    expect(cat('kid')?.getAttribute('data-look')).toBe('waiting_user')
    // What it said long ago is not above it now.
    expect(document.querySelector('[data-said="lead"]')).toBeNull()
    const asked = document.querySelector('[data-ask-of="kid"]')
    // One that another familiar started is called by what kind it is: its own name is the starter's with a number.
    expect(asked?.textContent).toContain(words.colony.asksYou.replace('{name}', words.home.presets.worker))
    expect(cat('kid')?.getAttribute('aria-label')).toContain(words.home.presets.worker)
    expect(cat('lead')?.getAttribute('aria-label')).toContain('Blog')
    expect(asked?.querySelector('[data-testid="bubble-asked"]')?.textContent).toContain('npm run build -- --mode production')
    expect(asked?.textContent).toContain(words.colony.forProject.replace('{project}', 'Blog'))
    // What happened last is said below the colony, the latest first, as the list of what happened says it.
    const said = [...document.querySelectorAll('[data-testid="activity-feed"] .row .line')].map(line => line.textContent ?? '')
    const recent = [...document.querySelectorAll('[data-testid="colony-recent"] .recent__item')].map(item => item.textContent)
    expect(recent).toEqual([said[said.length - 1], said[said.length - 2]])
    // It began where the host said to, and read on from there.
    expect(api.getTimeline).toHaveBeenCalledWith({ project: null, after: undefined, limit: 1000 })
    expect(document.querySelectorAll('.row').length).toBe(story.length)
    // Where it began is the beginning: there is nothing earlier to offer.
    expect(byTest('replay-whole')).toBeNull()
  })

  it('calls a familiar by the title it earned, and shows what one said lately only while it is fresh', async () => {
    const titled = board()
    titled.projects![0].members[1].title = 'Build checker'
    api.getBoard.mockResolvedValue(titled)
    // Said long ago by the clock on the wall, though it is the last thing that happened.
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e1.m0', more: false, latest: 'e1.m0' })
    api.getTimeline.mockResolvedValueOnce({ next: 'e1.m0', more: false, latest: 'e1.m0', entries: [entry('reported', { at: 100, text: 'half way' })] })
    await mount(FamiliarColony)
    expect(cat('kid')?.getAttribute('aria-label')).toContain('Build checker')
    expect(document.querySelector('[data-ask-of="kid"]')?.textContent).toContain('Build checker')
    expect(document.querySelector('[data-said="lead"]')).toBeNull()
    // Replayed to the moment it was said, it is above it.
    ;(document.querySelector('.row button') as HTMLElement).click()
    await flush()
    expect(document.querySelector('[data-said="lead"]')?.textContent).toBe('half way')
  })

  it('does not show a familiar of the board at a moment before it was first named', async () => {
    const withScout = board()
    withScout.projects![0].members.push(card({ id: 'scout', name: 'Blog/agent-1', kind: 'child', preset: 'scout', avatar: 'scout', leader: false, parent: 'lead' }))
    api.getBoard.mockResolvedValue(withScout)
    await mount(FamiliarColony)
    expect(cat('scout')).toBeTruthy()
    const slider = byTest('replay-slider') as HTMLInputElement
    slider.value = '1'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    expect(cat('scout')).toBeNull()
    slider.value = '4'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    expect(cat('scout')?.getAttribute('data-look')).toBe('working')
  })

  it('shows one that stood by before the entries begin, where they do not begin at the beginning', async () => {
    // Only the last stretch was read: the first of it that names the leader is something it said.
    api.getTimelineStart.mockResolvedValue({ after: 'e50.m2', latest: 'e99.m9' })
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e99.m9', more: false, latest: 'e99.m9' })
    api.getTimeline.mockResolvedValueOnce({ next: 'e99.m9', more: false, latest: 'e99.m9', entries: [
      entry('reported', { session_id: 'kid', at: 10, cursor: 'e60.m0', text: 'the template is in' }),
      entry('reported', { at: 20, cursor: 'e61.m0', text: 'half way' }),
    ] })
    await mount(FamiliarColony)
    const slider = byTest('replay-slider') as HTMLInputElement
    slider.value = '0'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    // Not named yet at that moment, and there all the same.
    expect(cat('lead')?.getAttribute('data-look')).toBe('idle')
    expect(cat('kid')).toBeTruthy()
  })

  it('shows a familiar from the moment it is first named, whatever kind of entry names it', async () => {
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e9.m0', more: false, latest: 'e9.m0' })
    api.getTimeline.mockResolvedValueOnce({ next: 'e9.m0', more: false, latest: 'e9.m0', entries: [
      // A kind this page was not told of: it changes nothing about how anyone stands.
      entry('teams_joined', { session_id: 'kid', at: 10, cursor: 'e1.m0' }),
      entry('reported', { at: 20, cursor: 'e2.m0', text: 'half way' }),
    ] })
    await mount(FamiliarColony)
    const slider = byTest('replay-slider') as HTMLInputElement
    slider.value = '0'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    // Named by then, and so there; the one named only afterwards is not there yet.
    expect(cat('kid')?.getAttribute('data-look')).toBe('idle')
    expect(cat('lead')).toBeNull()
    slider.value = '1'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    expect(cat('lead')).toBeTruthy()
  })

  it('draws the lines of the read that was asked for last, whichever answers first', async () => {
    sized()
    const withPeer = board()
    withPeer.projects![0].members.push(card({ id: 'peer', name: 'Peer', kind: 'single', preset: 'general', avatar: 'general', leader: false, parent: null }))
    api.getBoard.mockResolvedValue(withPeer)
    let late: (answer: unknown) => void = () => {}
    api.getWaits.mockReset()
    api.getWaits.mockReturnValueOnce(new Promise(resolve => { late = resolve }))
    api.getWaits.mockResolvedValueOnce({ more: false, waits: [
      { kind: 'session', waiter: { session_id: 'peer' }, target: { type: 'session', session_id: 'lead' }, since: 0, text: '', projects: [] },
    ] })
    await mount(FamiliarColony)
    await engineThere()
    // Picked up, put down, picked up again: the first read is still out when the second answers.
    pointer(cat('peer'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 360, 350)
    pointer(window, 'pointerup', 360, 350)
    pointer(cat('peer'), 'pointerdown', 360, 350)
    pointer(window, 'pointermove', 380, 360)
    await frames()
    expect(api.getWaits).toHaveBeenCalledTimes(2)
    // It waits for the leader: one line, to it.
    expect(lines()).toEqual(['lead'])
    late({ more: false, waits: [] })
    await frames()
    expect(lines()).toEqual(['lead'])

    // The same when the read that was asked for first fails after the other answered.
    pointer(window, 'pointerup', 380, 360)
    let fail: (why: unknown) => void = () => {}
    api.getWaits.mockReturnValueOnce(new Promise((_resolve, reject) => { fail = reject }))
    api.getWaits.mockResolvedValueOnce({ more: false, waits: [
      { kind: 'session', waiter: { session_id: 'peer' }, target: { type: 'session', session_id: 'lead' }, since: 0, text: '', projects: [] },
    ] })
    pointer(cat('peer'), 'pointerdown', 380, 360)
    pointer(window, 'pointermove', 400, 370)
    pointer(window, 'pointerup', 400, 370)
    pointer(cat('peer'), 'pointerdown', 400, 370)
    pointer(window, 'pointermove', 420, 380)
    await frames()
    expect(lines()).toEqual(['lead'])
    fail(new Error('Network Error'))
    await frames()
    expect(lines()).toEqual(['lead'])
  })

  it('answers a familiar that waits from the colony, with what it asks shown whole', async () => {
    api.answerCommission.mockResolvedValue({ success: true })
    await mount(FamiliarColony)
    ;(document.querySelector('[data-ask-of="kid"] [data-testid="bubble-more"]') as HTMLElement).click()
    await flush()
    expect(byTest('ask-whole')?.textContent).toBe('npm run build -- --mode production')
    ;(byTest('ask-whole')!.closest('.el-dialog')!.querySelector('[data-choice="once"]') as HTMLElement).click()
    await flush()
    expect(api.answerCommission).toHaveBeenCalledWith('c3', { choice: 'once', text: undefined, question_id: 'q1' })
    expect(api.getBoard).toHaveBeenCalledTimes(2)
  })

  it('opens the talk of one that waits with no question to show, from the mark at its shoulder', async () => {
    const quiet = board()
    quiet.projects![0]!.members[1]!.commission = { id: 'c3', title: 'Swap the template', status: 'waiting_user', started_at: 0, ask: null }
    api.getBoard.mockResolvedValue(quiet)
    await mount(FamiliarColony)
    expect(document.querySelector('[data-ask-of]')).toBeNull()
    const opened = vi.spyOn(window, 'open').mockReturnValue(null)
    ;(document.querySelector('[data-ask-label="kid"]') as HTMLElement).click()
    await flush()
    expect(opened).toHaveBeenCalledWith(expect.stringMatching(/agency\/s\/kid$/), 'neko_agency', expect.any(String))
    expect(push).not.toHaveBeenCalled()
    opened.mockRestore()
    // No dialog with nothing in it to answer.
    expect(document.querySelector('.el-dialog')).toBeNull()
  })

  it('answers this once from beside the one that asks, without opening anything', async () => {
    api.answerCommission.mockResolvedValue({ success: true })
    await mount(FamiliarColony)
    ;(document.querySelector('[data-ask-of="kid"] [data-choice="once"]') as HTMLElement).click()
    await flush()
    expect(api.answerCommission).toHaveBeenCalledWith('c3', expect.objectContaining({ choice: 'once', question_id: 'q1' }))
    expect(byTest('ask-whole')).toBeNull()
    expect(push).not.toHaveBeenCalled()
  })

  it('closes the question of one that waits no more, and does not open it by itself when it asks again', async () => {
    vi.useFakeTimers()
    await mount(FamiliarColony)
    ;(document.querySelector('[data-ask-of="kid"] [data-testid="bubble-more"]') as HTMLElement).click()
    await flush()
    expect(byTest('ask-whole')).toBeTruthy()
    // Answered elsewhere: it works on.
    const went = board({ revision: 'r2' })
    went.projects![0].members[1] = card({
      ...went.projects![0].members[1], state: 'working', commission: { id: 'c3', title: 'Swap the template', status: 'working', started_at: 0 },
    })
    api.getBoard.mockResolvedValue(went)
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    expect(byTest('ask-whole')).toBeNull()
    expect(document.querySelector('[data-ask-of]')).toBeNull()
    // It asks the next thing: said beside it, and opened in full only when the user asks for it.
    api.getBoard.mockResolvedValue(board({ revision: 'r3' }))
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    expect(document.querySelector('[data-ask-of="kid"]')).toBeTruthy()
    expect(byTest('ask-whole')).toBeNull()
  })

  it('replays what happened: each familiar as the entries leave it, those gone since back where they were', async () => {
    await mount(FamiliarColony)
    const slider = byTest('replay-slider') as HTMLInputElement
    const to = async (index: number) => {
      slider.value = String(index)
      slider.dispatchEvent(new Event('input', { bubbles: true }))
      await flush()
    }
    await to(1)
    expect(cat('lead')?.getAttribute('data-look')).toBe('working')
    // The scout is not on the board any more and was not sent out yet; the kid the entries never name stands by.
    expect(cat('scout')).toBeNull()
    expect(cat('kid')?.getAttribute('data-look')).toBe('idle')
    // Nobody is asked to answer what is long over.
    expect(document.querySelector('[data-ask-of]')).toBeNull()
    expect(document.querySelector('[data-ask-label]')).toBeNull()
    expect(byTest('replay-moment')?.textContent).toContain(words.colony.at.split('{')[0].trim())

    await to(4)
    expect(cat('scout')?.getAttribute('data-look')).toBe('working')
    expect(cat('scout')?.getAttribute('aria-label')).toContain('Find the templates')
    // One that left the board since may be one the agency has no more: what was said in it is shown here, in its project.
    const opened = vi.spyOn(window, 'open').mockReturnValue(null)
    cat('scout')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    expect(push).toHaveBeenLastCalledWith({ path: '/familiars/space', query: { project: 'Blog', familiar: 'scout' } })
    expect(opened).not.toHaveBeenCalled()
    cat('lead')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    expect(opened).toHaveBeenCalledWith(expect.stringMatching(/agency\/s\/lead$/), 'neko_agency', expect.any(String))
    opened.mockRestore()
    await to(7)
    expect(cat('lead')?.getAttribute('data-look')).toBe('waiting_user')
    expect(document.querySelector('.row.now')?.textContent).toContain('Blog asks you')

    byTest('replay-now')!.click()
    await flush()
    expect(cat('scout')).toBeNull()
    expect(cat('kid')?.getAttribute('data-look')).toBe('waiting_user')
    expect(document.querySelector('[data-ask-of="kid"]')).toBeTruthy()
    expect(byTest('replay-moment')?.textContent).toBe(words.colony.live)
  })

  it('stays at the moment that is replayed when the oldest entries are let go for new ones', async () => {
    vi.useFakeTimers()
    const step = (n: number) => entry('reported', { at: n, cursor: `e${n}.m0`, text: `step ${n}` })
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e9.m0', more: false, latest: 'e9.m0' })
    // As many as are held at most, then five more with the next read.
    api.getTimeline.mockResolvedValueOnce({ entries: Array.from({ length: 3000 }, (_, n) => step(n)), next: 'e9.m0', more: false, latest: 'e9.m0' })
    await mount(FamiliarColony)
    const slider = byTest('replay-slider') as HTMLInputElement
    slider.value = '100'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    expect(document.querySelector('.row.now')?.textContent).toContain('step 100')
    api.getTimeline.mockResolvedValueOnce({ entries: Array.from({ length: 5 }, (_, n) => step(3000 + n)), next: 'e9.m0', more: false, latest: 'e9.m0' })
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    // Five were let go at the front: the same entry is five places further to the front.
    expect(slider.value).toBe('95')
    expect(document.querySelector('.row.now')?.textContent).toContain('step 100')
    expect(byTest('replay-gone')).toBeNull()

    // A moment among the oldest goes with them: the oldest that is left is shown, and it is said.
    slider.value = '2'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    expect(document.querySelector('.row.now')?.textContent).toContain('step 7')
    api.getTimeline.mockResolvedValueOnce({ entries: Array.from({ length: 5 }, (_, n) => step(3005 + n)), next: 'e9.m0', more: false, latest: 'e9.m0' })
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    expect(slider.value).toBe('0')
    expect(document.querySelector('.row.now')?.textContent).toContain('step 10')
    expect(byTest('replay-gone')?.textContent).toBe(words.colony.momentGone)
    // Another moment is asked for: nothing is said of the one before.
    slider.value = '50'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    expect(byTest('replay-gone')).toBeNull()
  })

  it('plays through to the end and comes back to now', async () => {
    vi.useFakeTimers()
    await mount(FamiliarColony)
    byTest('replay-play')!.click()
    await flush()
    expect(byTest('replay-play')?.textContent?.trim()).toBe(words.colony.pause)
    expect(cat('kid')?.getAttribute('data-look')).toBe('idle')
    await vi.advanceTimersByTimeAsync(700 * (story.length + 1))
    await flush()
    expect(byTest('replay-play')?.textContent?.trim()).toBe(words.colony.replay)
    expect(byTest('replay-moment')?.textContent).toBe(words.colony.live)
  })

  it('does not take one that stands where the gate is about to open, lifted into view: the gate is put there first', async () => {
    sized()
    vi.spyOn(window, 'innerHeight', 'get').mockImplementation(() => 360)
    const { props, said } = canvas([pair()])
    await mount(ColonyCanvas, props)
    await engineThere()
    // The canvas runs on below the window by 140 px: the gate is lifted by as much, and its mouth is then where the familiar stands.
    const kid = colonyEngine()!.debug().cats.find(each => each.id === 'kid')!
    const rects = vi.mocked(HTMLElement.prototype.getBoundingClientRect).getMockImplementation()!
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (!this.hasAttribute('data-gate-mouth')) return rects.call(this)
      const lift = parseFloat(byTest('colony-gate')!.style.getPropertyValue('--cc-gate-lift') || '0')
      return { left: kid.x - 60, top: kid.y + 140 - lift - 60, width: 120, height: 120 } as DOMRect
    })
    const at = [kid.x, kid.y - kid.size * 0.35] as const
    pointer(cat('kid'), 'pointerdown', ...at)
    pointer(window, 'pointermove', at[0] + 8, at[1] + 4)
    await flush()
    expect(byTest('colony-gate')?.classList.contains('on')).toBe(true)
    expect(byTest('colony-gate')?.classList.contains('is-over')).toBe(false)
    pointer(window, 'pointermove', at[0] + 10, at[1] + 5)
    pointer(window, 'pointerup', at[0] + 10, at[1] + 5)
    await new Promise(resolve => setTimeout(resolve, 1000))
    expect(said.part).toBeUndefined()
  })

  it('has no gate where whoever shows the colony puts nothing away', async () => {
    sized()
    const { props, said } = canvas([pair()])
    await mount(ColonyCanvas, { ...props, parting: undefined })
    await engineThere()
    pointer(cat('kid'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 320, 310)
    pointer(window, 'pointermove', 750, 440)
    await flush()
    expect(byTest('colony-gate')).toBeNull()
    pointer(window, 'pointerup', 750, 440)
    await frames()
    expect(said.part).toBeUndefined()
    expect(cat('kid')!.classList.contains('is-inside')).toBe(false)
  })

  it('sends a project away only once the user said so, and says why when it stays', async () => {
    sized()
    await mount(FamiliarColony)
    await engineThere()
    const drop = await toGate('lead')
    // Whom it waits for is read when it is picked up, and the gate shows.
    expect(api.getWaits).toHaveBeenCalledTimes(1)
    expect(byTest('colony-gate')?.classList.contains('on')).toBe(true)
    drop()
    const asked = () => expect(document.body.textContent).toContain(words.colony.partTitle.replace('{project}', 'Blog'))
    await vi.waitFor(asked, { timeout: 2000 })
    await flush()
    expect(api.archiveProject).not.toHaveBeenCalled()
    expect(cat('lead')!.classList.contains('is-inside')).toBe(true)
    // Said no: it comes out of the gate again.
    ;(byTest('colony-part-confirm')!.previousElementSibling as HTMLButtonElement).click()
    await flush()
    expect(cat('lead')!.classList.contains('is-inside')).toBe(false)
    await vi.waitFor(() => expect(byTest('colony-gate')?.classList.contains('on')).toBe(false), { timeout: 2000 })
    ;(await toGate('lead'))()
    await vi.waitFor(asked, { timeout: 2000 })
    await flush()

    api.archiveProject.mockRejectedValueOnce({ code: 'project_busy', response: { status: 409 } })
    byTest('colony-part-confirm')!.click()
    await flush()
    expect(api.archiveProject).toHaveBeenCalledWith('Blog')
    expect(byTest('colony-part-error')?.textContent).toContain(words.errors.project_busy)
    // Not put away, and still asked about: it stays in the gate.
    expect(cat('lead')!.classList.contains('is-inside')).toBe(true)

    api.archiveProject.mockResolvedValueOnce({ project: {} })
    api.getBoard.mockResolvedValue(board({ projects: [] }))
    byTest('colony-part-confirm')!.click()
    await flush()
    expect(tagOf('project:Blog')).toBeNull()
    expect(tagOf('loose')).toBeTruthy()
  })

  it('has a project that was put away go at once, however long the board takes to be read again', async () => {
    sized()
    await mount(FamiliarColony)
    await engineThere()
    ;(await toGate('lead'))()
    await vi.waitFor(() => expect(byTest('colony-part-confirm')).toBeTruthy(), { timeout: 2000 })
    api.archiveProject.mockResolvedValueOnce({ project: {} })
    api.getBoard.mockReturnValue(new Promise(() => {}))
    byTest('colony-part-confirm')!.click()
    await flush()
    expect(tagOf('project:Blog')).toBeNull()
    // The rest of it on the way through the gate; once they are through it closes, still with nothing read.
    expect(document.querySelectorAll('[data-cat].is-leaving').length).toBeGreaterThan(0)
    await vi.waitFor(() => expect(byTest('colony-gate')?.classList.contains('on')).toBe(false), { timeout: 4000 })
  })

  it.each(['done', 'refused'] as const)('takes nothing back when the dialog is closed after the yes: %s, and it is seen what came of it', async (outcome) => {
    sized()
    await mount(FamiliarColony)
    await engineThere()
    ;(await toGate('lead'))()
    await vi.waitFor(() => expect(byTest('colony-part-confirm')).toBeTruthy(), { timeout: 2000 })
    let settle: () => void = () => {}
    api.archiveProject.mockImplementationOnce(() => new Promise((resolve, reject) => { settle = () => (outcome === 'done' ? resolve({ project: {} }) : reject({ code: 'project_busy', response: { status: 409 } })) }))
    byTest('colony-part-confirm')!.click()
    await flush()
    ;(byTest('colony-part-confirm')!.previousElementSibling as HTMLButtonElement).click()
    await flush()
    // On its way: still in the gate, out of reach of the keys as well.
    expect(cat('lead')!.classList.contains('is-inside')).toBe(true)
    expect(cat('lead')!.hasAttribute('inert')).toBe(true)
    if (outcome === 'done') api.getBoard.mockResolvedValue(board({ revision: 'r2', projects: [] }))
    settle()
    await flush()
    if (outcome === 'done') {
      expect(tagOf('project:Blog')).toBeNull()
      // Read anew as a whole, not as what changed since a board that still had it.
      expect(api.getBoard).toHaveBeenLastCalledWith('')
    } else {
      expect(byTest('colony-ask-notice')?.textContent).toContain(words.errors.project_busy)
      await vi.waitFor(() => expect(cat('lead')!.hasAttribute('inert')).toBe(false), { timeout: 2000 })
      // Tried again: why the last try was refused is said no more.
      await vi.waitFor(() => expect(byTest('colony-gate')!.classList.contains('on')).toBe(false), { timeout: 2000 })
      ;(await toGate('lead'))()
      await vi.waitFor(() => {
        byTest('colony-part-confirm')!.click()
        expect(api.archiveProject).toHaveBeenCalledTimes(2)
      }, { timeout: 2000 })
      await flush()
      expect(byTest('colony-ask-notice')).toBeNull()
    }
  })

  it('keeps what the user was writing to one of a project that was put away and is there again by the time that is told', async () => {
    sized()
    await mount(FamiliarColony)
    await engineThere()
    ;(await toGate('lead'))()
    await vi.waitFor(() => expect(byTest('colony-part-confirm')).toBeTruthy(), { timeout: 2000 })
    let settle: () => void = () => {}
    api.archiveProject.mockImplementationOnce(() => new Promise(resolve => { settle = () => resolve({ project: {} }) }))
    byTest('colony-part-confirm')!.click()
    await flush()
    ;(byTest('colony-part-confirm')!.previousElementSibling as HTMLButtonElement).click()
    await flush()
    ;(document.querySelector('[data-ask-of="kid"] [data-testid="bubble-more"]') as HTMLElement).click()
    await flush()
    const note = () => { const at = byTest('familiar-note')!; return (at.matches('input') ? at : at.querySelector('input')) as HTMLInputElement }
    note().value = 'Only on the test site'
    note().dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    api.getBoard.mockResolvedValue(board({ revision: 'r2' }))
    settle()
    await flush()
    expect(api.getBoard).toHaveBeenLastCalledWith('')
    expect(note().value).toBe('Only on the test site')
  })

  it('lets the familiars of the last project there is go through the gate before it says nobody is there', async () => {
    sized()
    const all = await api.getBoard()
    api.getBoard.mockResolvedValue({ ...all, loose: [], channels: [] })
    await mount(FamiliarColony)
    await engineThere()
    const others = [...document.querySelectorAll('[data-cat]')].length - 1
    expect(others).toBeGreaterThan(0)
    ;(await toGate('lead'))()
    await vi.waitFor(() => expect(byTest('colony-part-confirm')).toBeTruthy(), { timeout: 2000 })
    api.archiveProject.mockResolvedValueOnce({ project: {} })
    api.getBoard.mockResolvedValue(board({ projects: [], loose: [], channels: [] }))
    byTest('colony-part-confirm')!.click()
    await flush()
    // The others are still on their way: the canvas is there for them, the gate open.
    expect(document.querySelectorAll('[data-cat].is-leaving').length).toBe(others)
    expect(byTest('colony-gate')?.classList.contains('on')).toBe(true)
    expect(byTest('board-empty')).toBeNull()
    await vi.waitFor(() => expect(byTest('board-empty')).toBeTruthy(), { timeout: 4000 })
    expect(byTest('colony-field')).toBeNull()
  })

  it('does not offer to send the loose ones away, nor anything while what happened is replayed', async () => {
    sized()
    await mount(FamiliarColony)
    await engineThere()
    pointer(cat('odd'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 320, 310)
    pointer(window, 'pointermove', 750, 480)
    await flush()
    expect(byTest('colony-gate')?.classList.contains('on')).toBe(false)
    pointer(window, 'pointerup', 750, 480)
    await flush()
    expect(document.body.textContent).not.toContain(words.colony.partText)
    // Nor a project while a moment of the past is shown: nobody is picked up then.
    const slider = byTest('replay-slider') as HTMLInputElement
    slider.value = '2'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    const reads = api.getWaits.mock.calls.length
    pointer(cat('lead'), 'pointerdown', 300, 300)
    pointer(window, 'pointermove', 750, 480)
    pointer(window, 'pointerup', 750, 480)
    await flush()
    expect(api.getWaits.mock.calls.length).toBe(reads)
    expect(document.body.textContent).not.toContain(words.colony.partText)
    expect(api.archiveProject).not.toHaveBeenCalled()
  })

  it('says where things stand beside the page’s title: who waits first, then how many are at what', async () => {
    const status = ref<string | null>(null)
    const head = { status, actions: ref(null) }
    const Under = { setup: () => { provide(CONSOLE_HEAD, head); return () => h(FamiliarColony) } }
    await mount(Under)
    expect(status.value).toBe(words.colony.status.withRest
      .replace('{lead}', words.colony.status.waitingOne.replace('{name}', words.home.presets.worker))
      .replace('{rest}', [words.colony.status.busy.replace('{count}', '1'), words.colony.status.idle.replace('{count}', '1')].join(words.colony.status.sep)))
    // Gone with the page: the head says its own line again.
    cleanup?.()
    cleanup = undefined
    expect(status.value).toBeNull()
  })

  it('leaves the line beside the title to the newer page while the one switched away from fades out', async () => {
    const status = ref<string | null>(null)
    const head = { status, actions: ref(null) }
    const Under = { setup: () => { provide(CONSOLE_HEAD, head); return () => h(FamiliarColony) } }
    await mount(Under)
    const leaving = cleanup!
    cleanup = undefined
    // Switched away and back at once: the new page is there before the old one is gone.
    await mount(Under)
    const said = status.value
    expect(said).toBeTruthy()
    leaving()
    await flush()
    expect(status.value).toBe(said)
  })

  it('draws the sleeper of an empty colony by its stand-in first, and by its artwork only after the first screen', async () => {
    // As first opened: what the page keeps from one visit to the next is of no visit yet.
    vi.resetModules()
    const { default: Opened } = await import('./FamiliarColony.vue')
    vi.useFakeTimers()
    api.getBoard.mockResolvedValue(board({ projects: [], loose: [] }))
    await mount(Opened)
    const sleeper = () => document.querySelector('[data-testid="board-empty"] .empty__cat')!
    const plain = () => !!sleeper().querySelector('.placeholder')
    await vi.advanceTimersByTimeAsync(1100)
    await flush()
    expect(sleeper().children).toHaveLength(1)
    expect(plain()).toBe(true)
    await vi.advanceTimersByTimeAsync(200)
    await flush()
    expect(sleeper().children).toHaveLength(1)
    expect(plain()).toBe(false)
    // Back on the page later: no stand-in again.
    cleanup?.()
    await mount(Opened)
    expect(plain()).toBe(false)
  })

  it('says so when there are no familiars, and when the service has no board', async () => {
    api.getBoard.mockResolvedValue(board({ projects: [], loose: [] }))
    await mount(FamiliarColony)
    expect(byTest('board-empty')?.textContent).toContain(words.home.empty)
    expect(byTest('colony-field')).toBeNull()
    // What happened before can still be looked at: those who took part stand there while it is replayed.
    expect(document.querySelectorAll('.row').length).toBe(story.length)
    const slider = byTest('replay-slider') as HTMLInputElement
    slider.value = '4'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    expect(cat('scout')?.getAttribute('data-look')).toBe('working')
    expect(byTest('board-empty')).toBeNull()
    expect(byTest('colony-field')).toBeTruthy()
    cleanup?.()
    // Nobody and nothing that happened: nothing to replay either.
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e0.m0', more: false, latest: 'e0.m0' })
    await mount(FamiliarColony)
    expect(byTest('board-empty')).toBeTruthy()
    expect(byTest('colony-replay')).toBeNull()
    expect(byTest('timeline-error')).toBeNull()
    cleanup?.()
    // Nobody, and what happened could not be read: said, so that it is not taken for nothing having happened.
    api.getTimelineStart.mockRejectedValue({ code: 'agent_unreachable', response: { status: 503, data: { detail: { code: 'agent_unreachable' } } } })
    await mount(FamiliarColony)
    expect(byTest('board-empty')).toBeTruthy()
    expect(byTest('timeline-error')?.textContent).toBeTruthy()
    expect(byTest('colony-replay')).toBeNull()
    cleanup?.()
    api.getBoard.mockRejectedValue({ response: { status: 404 } })
    await mount(FamiliarColony)
    expect(byTest('board-error')?.textContent).toBe(words.home.unavailable)
  })

  it('reads the whole of what happened when asked to, having begun with the last stretch of it', async () => {
    api.getTimelineStart.mockResolvedValue({ after: 'e50.m2', latest: 'e99.m9' })
    await mount(FamiliarColony)
    expect(api.getTimeline).toHaveBeenCalledWith({ project: null, after: 'e50.m2', limit: 1000 })
    api.getTimeline.mockClear()
    api.getTimeline.mockResolvedValueOnce({ entries: story, next: 'e9.m0', more: false, latest: 'e9.m0' })
    byTest('replay-whole')!.click()
    await flush()
    expect(api.getTimeline).toHaveBeenCalledWith({ project: null, after: undefined, limit: 1000 })
    // All of it is held now: there is nothing more to offer.
    expect(document.querySelectorAll('.row').length).toBe(story.length)
    expect(byTest('replay-whole')).toBeNull()
    expect(byTest('timeline-capped')).toBeNull()
  })

  it('says from the start that only the latest are kept when more came before than reading from the beginning would hold', async () => {
    api.getTimelineStart.mockResolvedValue({ after: 'e50.m2', latest: 'e99.m9', before: 2999, scene: [] })
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e99.m9', more: false, latest: 'e99.m9' })
    api.getTimeline.mockResolvedValueOnce({ entries: story.slice(0, 2), next: 'e99.m9', more: false, latest: 'e99.m9' })
    await mount(FamiliarColony)
    // 2999 before and 2 held: from the beginning would be more than is kept, and end the same.
    expect(byTest('replay-whole')).toBeNull()
    expect(byTest('timeline-capped')?.textContent).toBe(words.activity.onlyLatest.replace('{count}', '3000'))
    cleanup?.()
    // As many as are kept: offered.
    api.getTimelineStart.mockResolvedValue({ after: 'e50.m2', latest: 'e99.m9', before: 2998, scene: [] })
    api.getTimeline.mockResolvedValueOnce({ entries: story.slice(0, 2), next: 'e99.m9', more: false, latest: 'e99.m9' })
    await mount(FamiliarColony)
    expect(byTest('replay-whole')).toBeTruthy()
    expect(byTest('timeline-capped')).toBeNull()
  })

  it('having read from the beginning, does not take what lay before where it began for more than is kept', async () => {
    api.getTimelineStart.mockResolvedValue({ after: 'e50.m2', latest: 'e99.m9', before: 2998, scene: [] })
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e99.m9', more: false, latest: 'e99.m9' })
    api.getTimeline.mockResolvedValueOnce({ entries: story.slice(0, 2), next: 'e99.m9', more: false, latest: 'e99.m9' })
    await mount(FamiliarColony)
    api.getTimeline.mockResolvedValueOnce({ entries: story.slice(0, 3), next: 'e99.m9', more: false, latest: 'e99.m9' })
    byTest('replay-whole')!.click()
    await flush()
    // All of it is held: nothing is said of only the latest being kept.
    expect(byTest('timeline-capped')).toBeNull()
  })

  it('no longer replays from where the entries began once the first of them were let go', async () => {
    const step = (n: number) => entry('reported', { session_id: 'kid', commission_id: 'c2', at: n, cursor: `e${n}.m0`, text: `step ${n}` })
    api.getTimelineStart.mockResolvedValue({ after: 'e50.m2', latest: 'e99.m9', before: 0, scene: [
      { session_id: 'lead', commission_id: 'c1', look: 'waiting_user', since: 1 },
    ] })
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e9.m0', more: false, latest: 'e9.m0' })
    api.getTimeline.mockResolvedValueOnce({ entries: Array.from({ length: 3001 }, (_, n) => step(n)), next: 'e9.m0', more: false, latest: 'e9.m0' })
    await mount(FamiliarColony)
    const slider = byTest('replay-slider') as HTMLInputElement
    slider.value = '0'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    // What it was at where the entries began is not where they begin now.
    expect(cat('lead')?.getAttribute('data-look')).toBe('idle')
  })

  it('replays from how the familiars stood where the entries begin', async () => {
    api.getTimelineStart.mockResolvedValue({ after: 'e50.m2', latest: 'e99.m9', before: 40, scene: [
      { session_id: 'lead', commission_id: 'c1', look: 'waiting_user', since: 1 },
      { session_id: 'kid', commission_id: 'c2', look: 'working', since: 2 },
    ] })
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e99.m9', more: false, latest: 'e99.m9' })
    api.getTimeline.mockResolvedValueOnce({ next: 'e99.m9', more: false, latest: 'e99.m9', entries: [
      entry('reported', { session_id: 'kid', commission_id: 'c2', at: 10, cursor: 'e60.m0', text: 'the template is in' }),
      entry('answered', { at: 20, cursor: 'e61.m0', detail: { asked_by_tool: true, choice: 'once' } }),
    ] })
    await mount(FamiliarColony)
    const slider = byTest('replay-slider') as HTMLInputElement
    slider.value = '0'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    // Asking and at work already when the entries begin, not idle.
    expect(cat('lead')?.getAttribute('data-look')).toBe('waiting_user')
    expect(cat('kid')?.getAttribute('data-look')).toBe('working')
    slider.value = '1'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    // Answered: at work again.
    expect(cat('lead')?.getAttribute('data-look')).toBe('working')
    // Read from the beginning: how they stood where the last stretch began is no part of it.
    api.getTimeline.mockResolvedValueOnce({ next: 'e99.m9', more: false, latest: 'e99.m9', entries: [
      entry('reported', { session_id: 'lead', commission_id: 'c1', at: 1, cursor: 'e1.m0', text: 'first' }),
      entry('reported', { session_id: 'lead', commission_id: 'c1', at: 2, cursor: 'e2.m0', text: 'second' }),
    ] })
    // Back to now first: while a moment is shown, that is what is offered.
    byTest('replay-now')!.click()
    await flush()
    byTest('replay-whole')!.click()
    await flush()
    slider.value = '0'
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    expect(cat('kid')?.getAttribute('data-look')).toBe('idle')
  })

  it('says that only the latest are kept, and offers no reading from the beginning, when more happened than is held', async () => {
    const step = (n: number) => entry('reported', { at: n, cursor: `e${n}.m0`, text: `step ${n}` })
    api.getTimelineStart.mockResolvedValue({ after: 'e50.m2', latest: 'e99.m9' })
    await mount(FamiliarColony)
    expect(byTest('replay-whole')).toBeTruthy()
    // From the beginning there is more than is held: what is left is the latest again.
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e9.m0', more: false, latest: 'e9.m0' })
    api.getTimeline.mockResolvedValueOnce({ entries: Array.from({ length: 1000 }, (_, n) => step(n)), next: 'e1.m0', more: true, latest: 'e9.m0' })
    api.getTimeline.mockResolvedValueOnce({ entries: Array.from({ length: 1000 }, (_, n) => step(1000 + n)), next: 'e2.m0', more: true, latest: 'e9.m0' })
    api.getTimeline.mockResolvedValueOnce({ entries: Array.from({ length: 1000 }, (_, n) => step(2000 + n)), next: 'e3.m0', more: true, latest: 'e9.m0' })
    api.getTimeline.mockResolvedValueOnce({ entries: Array.from({ length: 500 }, (_, n) => step(3000 + n)), next: 'e9.m0', more: false, latest: 'e9.m0' })
    byTest('replay-whole')!.click()
    await flush()
    await flush()
    expect(api.getTimeline).toHaveBeenCalledTimes(4)
    // Pressing it again would end the same: it is not offered, and why is said.
    expect(byTest('replay-whole')).toBeNull()
    expect(byTest('timeline-capped')?.textContent).toBe(words.activity.onlyLatest.replace('{count}', '3000'))
  })

  it('leaves the list of what happened where the user reads it, and follows what is new only from its end', async () => {
    const some = (count: number) => Array.from({ length: count }, (_, n) => entry('reported', { at: n, cursor: `e${n}.m0`, text: `step ${n}` }))
    const { state } = await mount(ActivityFeed, { entries: some(5), current: null, nameOf })
    const box = document.querySelector('.rows') as HTMLElement
    let top = 0
    Object.defineProperty(box, 'scrollHeight', { configurable: true, get: () => 1000 })
    Object.defineProperty(box, 'clientHeight', { configurable: true, get: () => 200 })
    Object.defineProperty(box, 'scrollTop', { configurable: true, get: () => top, set: (value: number) => { top = value } })
    // Gone up to read what came before: what is new does not pull the list down.
    top = 300
    state.props = { entries: some(6), current: null, nameOf }
    await flush()
    expect(top).toBe(300)
    // At its end (or all but): it follows.
    top = 770
    state.props = { entries: some(7), current: null, nameOf }
    await flush()
    expect(top).toBe(1000)
    // A moment is replayed, which leaves the list somewhere in the middle; back to now, it is at its end.
    state.props = { entries: some(7), current: 2, nameOf }
    await flush()
    top = 120
    state.props = { entries: some(7), current: null, nameOf }
    await flush()
    expect(top).toBe(1000)
  })
})

describe('several familiars at work in one project', () => {
  const look = (key: string) => key.split('.').slice(1).reduce<unknown>((at, part) => (at as Record<string, unknown> | undefined)?.[part], words)
  const t = (key: string, named: Record<string, unknown> = {}) =>
    String(look(key) ?? key).replace(/\{(\w+)\}/g, (_, name: string) => String(named[name] ?? ''))
  const te = (key: string) => look(key) !== undefined
  const nameOf = (id: string | null | undefined) => (id === 'kid' ? 'Kid' : id === 'lead' ? 'Blog' : 'someone')

  it('tells what came of what a familiar changed in its worktree, why, and whether the user had it done', () => {
    const files = [{ path: 'a' }, { path: 'b' }]
    const landed = describeEntry(entry('landed', { session_id: 'kid', detail: { files, more: 1, lines_added: 7, lines_deleted: 2, by_user: false } }), nameOf, t, te)
    expect(landed).toBe(t('power.activity.kinds.landed', { who: 'Kid', files: 3, added: 7, deleted: 2 }))
    const byUser = describeEntry(entry('landed', { session_id: 'kid', detail: { files, more: 0, lines_added: 1, lines_deleted: 0, by_user: true } }), nameOf, t, te)
    expect(byUser).toBe(t('power.activity.kinds.landed_user', { who: 'Kid', files: 2, added: 1, deleted: 0 }))
    const clash = describeEntry(entry('landing_conflict', { session_id: 'kid', detail: { conflicts: ['a', 'b'], round: 2, by_user: false } }), nameOf, t, te)
    expect(clash).toBe(t('power.activity.kinds.landing_conflict', { who: 'Kid', conflicts: 2, round: 2 }))
    for (const reason of ['conflict', 'failed', 'inspection', 'stopped', 'restart']) {
      const said = describeEntry(entry('not_landed', { session_id: 'kid', text: 'D:/wt/t1', detail: { reason } }), nameOf, t, te)
      expect(said).toBe(t(`power.activity.kinds.not_landed_${reason}`, { who: 'Kid', text: 'D:/wt/t1' }))
    }
    // A reason the page has no words for: the words of the kind.
    expect(describeEntry(entry('not_landed', { session_id: 'kid', text: 'D:/wt', detail: { reason: 'new' } }), nameOf, t, te))
      .toBe(t('power.activity.kinds.not_landed', { who: 'Kid', text: 'D:/wt' }))
    // What landed outside the project folder, and what was not carried over, is said after it.
    const outside = describeEntry(entry('landed', { session_id: 'kid', detail: { files, more: 0, lines_added: 1, lines_deleted: 0, outside: ['x', 'y'], skipped: ['z'] } }), nameOf, t, te)
    expect(outside).toBe([
      t('power.activity.kinds.landed', { who: 'Kid', files: 2, added: 1, deleted: 0 }),
      t('power.activity.landedOutside', { count: 2 }), t('power.activity.landedSkipped', { count: 1 }),
    ].join(' '))
    expect(describeEntry(entry('not_landed', { session_id: 'kid', text: 'D:/wt', detail: { reason: 'skipped' } }), nameOf, t, te))
      .toBe(t('power.activity.kinds.not_landed_skipped', { who: 'Kid', text: 'D:/wt' }))
    for (const verdict of ['pass', 'fail', 'none']) {
      const said = describeEntry(entry('inspected', { session_id: 'kid', detail: { verdict, round: 1 } }), nameOf, t, te)
      expect(said).toBe(t(`power.activity.kinds.inspected_${verdict}`, { who: 'Kid', round: 1 }))
    }
    for (const kind of ['landing_held', 'tree_discarded', 'tree_kept']) {
      expect(describeEntry(entry(kind, { session_id: 'kid', text: 'D:/wt' }), nameOf, t, te)).not.toContain(kind)
    }
  })

  it('tells who formed a team, how many and of what kinds, and that a leader was reminded', () => {
    const members = [{ name: 'Blog/worker', preset: 'worker' }, { name: 'Blog/x', preset: 'translator' }, 'not one']
    const team = describeEntry(entry('team_formed', { detail: { members, inspect: false } }), nameOf, t, te)
    expect(team).toBe(t('power.activity.kinds.team_formed', { who: 'Blog', count: 2, names: `${words.home.presets.worker} · Blog/x` }))
    expect(describeEntry(entry('stall_reminded', { detail: { members: 3 } }), nameOf, t, te))
      .toBe(t('power.activity.kinds.stall_reminded', { who: 'Blog' }))
  })

  it('replays one whose changes clashed, waited for the user, and were decided on', () => {
    const kid = { session_id: 'kid', commission_id: 'k1' }
    const lines = [
      entry('started', { ...kid }),
      entry('landing_conflict', { ...kid, detail: { round: 1 } }),
      entry('not_landed', { ...kid, detail: { reason: 'conflict' } }),
      entry('ended', { ...kid, detail: { outcome: 'blocked' } }),
      entry('landed', { ...kid, detail: { by_user: true } }),
    ]
    expect(sceneAt(lines, 1).get('kid')?.look).toBe('resolving')
    expect(sceneAt(lines, 2).get('kid')?.look).toBe('unlanded')
    // Stuck over it: still drawn as waiting for the user.
    expect(sceneAt(lines, 3).get('kid')?.look).toBe('unlanded')
    expect(sceneAt(lines, 4).get('kid')?.look).toBe('idle')
    const held = [
      entry('started', { ...kid }), entry('landing_held', { ...kid }), entry('ended', { ...kid, detail: { outcome: 'blocked' } }),
      entry('tree_discarded', { ...kid }),
    ]
    expect(sceneAt(held, 2).get('kid')?.look).toBe('held')
    expect(sceneAt(held, 3).get('kid')?.look).toBe('idle')
    // Of one at another commission by then, that one says how it stands.
    const later = [
      entry('started', { ...kid }), entry('not_landed', { ...kid }), entry('ended', { ...kid, detail: { outcome: 'blocked' } }),
      entry('started', { session_id: 'kid', commission_id: 'k2' }), entry('tree_kept', { ...kid }), entry('landing_held', { ...kid }),
      entry('not_landed', { ...kid }), entry('landing_conflict', { ...kid }),
    ]
    for (const at of [4, 5, 6, 7]) expect(sceneAt(later, at).get('kid')?.look).toBe('working')
    // A member of a team hands its work back stuck over its worktree: waiting for the user as well.
    const member = [entry('started', { ...kid }), entry('not_landed', { ...kid }), entry('child_returned', { ...kid, detail: { outcome: 'blocked' } })]
    expect(sceneAt(member, 2).get('kid')?.look).toBe('unlanded')
    // One handed back of another commission than the one it is at changes nothing.
    const atAnother = [entry('started', { ...kid }), entry('child_returned', { session_id: 'kid', commission_id: 'k9', detail: { outcome: 'done' } })]
    expect(sceneAt(atAnother, 1).get('kid')?.look).toBe('working')
    // Its worktree decided on afterwards: at rest, its commission being over.
    expect(sceneAt([...member, entry('tree_kept', { ...kid })], 3).get('kid')?.look).toBe('idle')
    const handedBack = [entry('started', { ...kid }), entry('not_landed', { ...kid }), entry('child_returned', { ...kid, detail: { outcome: 'done' } })]
    expect(sceneAt(handedBack, 2).get('kid')?.look).toBe('idle')
    // Ended otherwise: at rest, whatever it was before.
    const done = [entry('started', { ...kid }), entry('landing_conflict', { ...kid }), entry('ended', { ...kid, detail: { outcome: 'failed' } })]
    expect(sceneAt(done, 2).get('kid')?.look).toBe('idle')
  })

  it('replays from how they stood where the entries begin, and an answer to what a tool asked puts it back to work', () => {
    const base = [
      { session_id: 'kid', commission_id: 'k1', look: 'waiting_user', since: 1 },
      { session_id: 'queued', commission_id: 'q1', look: 'queued', since: 1 },
      { session_id: 'odd', commission_id: 'o1', look: 'dancing', since: 1 },
      { session_id: '', commission_id: 'x', look: 'working', since: 1 },
    ]
    const lines = [
      entry('reported', { session_id: 'lead', text: 'x' }),
      entry('answered', { session_id: 'kid', commission_id: 'k1', detail: { asked_by_tool: true, choice: 'once' } }),
      entry('ended', { session_id: 'kid', commission_id: 'k1', detail: { outcome: 'done' } }),
    ]
    const first = sceneAt(lines, 0, base)
    expect(first.get('kid')?.look).toBe('waiting_user')
    expect(first.get('queued')?.look).toBe('queued')
    // What the host has no look for, or names nobody, is passed over.
    expect(first.has('odd')).toBe(false)
    expect(first.has('')).toBe(false)
    expect(sceneAt(lines, 1, base).get('kid')?.look).toBe('working')
    // Ended from what it was at where the entries begin.
    expect(sceneAt(lines, 2, base).get('kid')?.look).toBe('idle')
    // Without where they stood: not there until named.
    expect(sceneAt(lines, 0).has('kid')).toBe(false)
    // An answer of another commission than the one it is at changes nothing.
    const other = [entry('answered', { session_id: 'kid', commission_id: 'k9' })]
    expect(sceneAt(other, 0, base).get('kid')?.look).toBe('waiting_user')
    // A choice is said in words.
    const said = describeEntry(entry('answered', { session_id: 'kid', text: '', detail: { choice: 'once' } }), nameOf, t, te)
    expect(said).toBe(t('power.activity.kinds.answered', { who: 'Kid', text: words.space.familiars.choices.once }))
    // Words that were answered are said as they are.
    expect(describeEntry(entry('answered', { session_id: 'kid', text: 'the blue one', detail: { choice: 'once' } }), nameOf, t, te))
      .toBe(t('power.activity.kinds.answered', { who: 'Kid', text: 'the blue one' }))
  })

  it('offers the list of a team of two or more with its leader there, beside the project’s name, and keeps each one’s own artwork', async () => {
    const lead = member({ team: 'c1' })
    const kid = member({ id: 'kid', name: 'Kid', leader: false, parent: 'lead', look: 'resolving', team: 'c1' })
    const other = member({ id: 'other', name: 'Other', leader: false, look: 'unlanded', team: null })
    const alone = member({ id: 'alone', name: 'Alone', leader: false, look: 'held', team: 'c9' })
    const { props } = canvas([territory([lead, kid, other, alone])])
    const { state } = await mount(ColonyCanvas, props)
    expect([...document.querySelectorAll('[data-team-list]')].map(button => button.getAttribute('data-team-list'))).toEqual(['c1'])
    expect(document.querySelector('[data-tag="project:Blog"] [data-team-list="c1"]')?.textContent).toContain(words.colony.team)
    expect(cat('kid')?.getAttribute('data-look')).toBe('resolving')
    expect(cat('other')?.classList.contains('cc-cat--unlanded')).toBe(true)
    expect(cat('kid')?.querySelector('.figure--resolving')).toBeTruthy()
    expect(cat('other')?.querySelector('.figure--working')).toBeNull()
    // Being dragged is not what one waiting for the user to merge looks like.
    expect(document.querySelector('.cc-cat.is-held')).toBeNull()
    // One that is not there at the moment shown leaves a team of one: nothing to open.
    state.props = { ...state.props, lands: [territory([lead, { ...kid, hidden: true }, other])] }
    await flush()
    expect(document.querySelector('[data-team-list]')).toBeNull()
  })

  it('renders bound dialogue channel cards from board.channels in their own territory', async () => {
    const messenger = card({
      id: 'dlg-1',
      name: 'messenger-main-main',
      kind: 'dialogue',
      preset: 'messenger',
      avatar: 'messenger',
      leader: false,
      state: 'idle',
      commission: null,
    })
    api.getBoard.mockResolvedValue({
      revision: 'r-chan',
      projects: [],
      loose: [],
      channels: [
        {
          id: 1,
          lanlan_name: 'Xiao8',
          channel_kind: 'main',
          session_key: 'main',
          session_id: 'dlg-1',
          runtime_set: 'builtin',
          memory_policy: { scope: 'main' },
          created_at: 1,
          updated_at: 1,
          card: messenger,
        },
      ],
    })
    await mount(FamiliarColony)
    expect(cat('dlg-1')).toBeTruthy()
    expect(document.body.textContent).toContain(words.home.presets.messenger)
  })
})

describe('successful delivery feedback', () => {
  it('compares server event row IDs numerically and independently of message cursors', () => {
    expect([...newLandingCues([], [
      entry('landed', { cursor: 'e9.m999', session_id: 'old' }),
      entry('landed', { cursor: 'e10.m1', session_id: 'new' }),
      entry('landed', { cursor: 'invalid', session_id: 'invalid' }),
    ], 'e9.m100')]).toEqual([['new', 'e10.m1']])
    expect([...newLandingCues([], [entry('landed', { cursor: 'e9007199254740993.m0' })], 'e9007199254740992.m0')]).toEqual([['lead', 'e9007199254740993.m0']])
    expect(newLandingCues([], [entry('landed', { cursor: 'e10.m0' })], 'invalid').size).toBe(0)
  })
  it('uses unseen landed cursors only and excludes cancellation, retention, expiry and repeated polls', () => {
    const previous = [entry('landed', { cursor: 'e1.m0', session_id: 'old' })]
    const current = [...previous,
      entry('tree_discarded', { cursor: 'e2.m0' }),
      entry('tree_kept', { cursor: 'e3.m0' }),
      entry('tree_expired', { cursor: 'e4.m0' }),
      entry('not_landed', { cursor: 'e5.m0' }),
      entry('landed', { cursor: 'e6.m0', session_id: 'worker' }),
    ]
    expect([...newLandingCues(previous, current)]).toEqual([['worker', 'e6.m0']])
    expect(newLandingCues(current, current).size).toBe(0)
    expect(newLandingCues(current, current.slice(2)).size).toBe(0)
  })
})

describe('delivery cues after an initial timeline failure', () => {
  it('ignores recovered history, then celebrates a genuinely new successful delivery', async () => {
    vi.useFakeTimers()
    api.getTimelineStart.mockRejectedValueOnce({ code: 'agent_unreachable' })
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValue({ entries: [entry('landed', { cursor: 'e1.m0', at: (Date.now() + 15000) / 1000 })], next: 'e1.m0', more: false, latest: 'e1.m0' })
    await mount(FamiliarColony)
    expect(byTest('timeline-error')).toBeTruthy()
    await vi.advanceTimersByTimeAsync(15000)
    await flush()
    expect(byTest('timeline-error')).toBeNull()
    expect(document.querySelector('.pose-success')).toBeNull()
    api.getTimeline.mockResolvedValueOnce({ entries: [entry('landed', { cursor: 'e2.m0', at: (Date.now() + 2000) / 1000 })], next: 'e2.m0', more: false, latest: 'e2.m0' })
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(cat('lead')?.querySelector('.pose-success')).toBeTruthy()
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(cat('lead')?.querySelector('.pose-working')).toBeTruthy()
  })
})

describe.each([['colony', FamiliarColony], ['list', FamiliarBoard]] as const)('delivery recovery in the %s', (_name, component) => {
  it('lets a delayed animation finish after the real parent cue expires', async () => {
    vi.useFakeTimers()
    const waiting = board()
    waiting.projects![0].members[0].state = 'held'
    api.getBoard.mockResolvedValue(waiting)
    await mount(component)
    api.getTimeline.mockResolvedValueOnce({ entries: [entry('landed', { cursor: 'e1000.m0', at: (Date.now() + 2000) / 1000 })], next: 'e1000.m0', more: false })
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e1000.m0', more: false })
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(document.querySelector('.pose-success')).toBeNull()
    const ready = board()
    ready.projects![0].members[0].state = 'idle'
    api.getBoard.mockResolvedValue(ready)
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(document.querySelectorAll('.pose-success')).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(200)
    await flush()
    expect(document.querySelectorAll('.pose-success')).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(1749)
    expect(document.querySelectorAll('.pose-success')).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(1)
    await flush()
    expect(document.querySelector('.pose-success')).toBeNull()
  })
  it('celebrates events created during a slow read while excluding old catch-up history', async () => {
    vi.useFakeTimers()
    const oldDelivery = entry('landed', { cursor: 'e1000.m0', session_id: 'odd', at: Date.now() / 1000 - 60 })
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValueOnce({ entries: [oldDelivery], next: 'e1000.m0', more: false })
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e1000.m0', more: false })
    await mount(component)
    let finish!: (page: unknown) => void
    api.getTimeline.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    await vi.advanceTimersByTimeAsync(2000)
    const started = Date.now()
    await vi.advanceTimersByTimeAsync(8000)
    finish({ entries: [
      oldDelivery,
      entry('landed', { cursor: 'e1001.m0', at: started / 1000 + 1 }),
    ], next: 'e1001.m0', more: false })
    await flush()
    expect(document.querySelectorAll('.pose-success')).toHaveLength(1)
    const old = document.querySelector('[data-cat="odd"], [data-familiar="odd"]')
    expect(old?.querySelector('.pose-success')).toBeNull()
    await vi.advanceTimersByTimeAsync(2200)
    await flush()
    expect(document.querySelector('.pose-success')).toBeNull()
  })
  it('keeps resumed initial history silent until every page has been read', async () => {
    vi.useFakeTimers()
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    let firstPage!: (page: unknown) => void
    api.getTimeline.mockReset()
    api.getTimeline.mockReturnValueOnce(new Promise(resolve => { firstPage = resolve }))
    await mount(component)
    hidden.mockReturnValue(true)
    firstPage({ entries: [entry('started', { cursor: 'e1000.m0' })], next: 'e1000.m0', more: true })
    await flush()
    expect(api.getTimeline).toHaveBeenCalledTimes(1)
    api.getTimeline.mockResolvedValueOnce({ entries: [entry('landed', { cursor: 'e1001.m0', at: Date.now() / 1000 })], next: 'e1001.m0', more: false })
    hidden.mockReturnValue(false)
    document.dispatchEvent(new Event('visibilitychange'))
    await flush()
    expect(api.getTimeline).toHaveBeenLastCalledWith({ project: null, after: 'e1000.m0', limit: 1000 })
    expect(document.querySelector('.pose-success')).toBeNull()
    api.getTimeline.mockResolvedValueOnce({ entries: [entry('landed', { cursor: 'e1002.m0', at: (Date.now() + 2000) / 1000 })], next: 'e1002.m0', more: false })
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e1002.m0', more: false })
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(document.querySelectorAll('.pose-success')).toHaveLength(1)
  })
  it('keeps the initial history silent and celebrates fresh increments after a later failure', async () => {
    vi.useFakeTimers()
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValueOnce({ entries: [entry('landed', { cursor: 'e1.m0', at: Date.now() / 1000 })], next: 'e1.m0', more: false })
    api.getTimeline.mockRejectedValueOnce({ code: 'agent_unreachable' })
    api.getTimelineStart.mockResolvedValue({ after: '', latest: 'e1.m0' })
    await mount(component)
    expect(document.querySelector('.pose-success')).toBeNull()
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    api.getTimeline.mockResolvedValueOnce({ entries: [entry('landed', { cursor: 'e2.m0', at: (Date.now() + 15000) / 1000 })], next: 'e2.m0', more: false })
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e2.m0', more: false })
    await vi.advanceTimersByTimeAsync(15000)
    await flush()
    expect(document.querySelectorAll('.pose-success')).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(2200)
    await flush()
    expect(document.querySelector('.pose-success')).toBeNull()
  })
  it('ignores old catch-up deliveries while celebrating a recent one', async () => {
    vi.useFakeTimers()
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    await mount(component)
    hidden.mockReturnValue(true)
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(2000)
    api.getTimelineStart.mockResolvedValue({ after: '', latest: 'e1000.m0' })
    api.getTimeline.mockResolvedValueOnce({ entries: [
      entry('landed', { cursor: 'e1000.m0', session_id: 'odd', at: Date.now() / 1000 - 60 }),
      entry('landed', { cursor: 'e1001.m0', at: (Date.now() + 2000) / 1000 }),
    ], next: 'e1001.m0', more: false })
    hidden.mockReturnValue(false)
    document.dispatchEvent(new Event('visibilitychange'))
    await flush()
    expect(document.querySelectorAll('.pose-success')).toHaveLength(1)
    const old = document.querySelector('[data-cat="odd"], [data-familiar="odd"]')
    expect(old?.querySelector('.pose-success')).toBeNull()
  })
  it.each([-3600, 3600])('celebrates new server cursors with a %ss client/server clock difference', async skew => {
    vi.useFakeTimers()
    const serverTime = Date.now() / 1000 + skew
    api.getTimeline.mockReset()
    api.getTimeline.mockResolvedValueOnce({ entries: [entry('landed', { cursor: 'e9.m8', at: serverTime })], next: 'e9.m8', more: false })
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e9.m8', more: false })
    await mount(component)
    expect(document.querySelector('.pose-success')).toBeNull()
    api.getTimeline.mockResolvedValueOnce({ entries: [entry('landed', { cursor: 'e10.m8', at: serverTime + 1 })], next: 'e10.m8', more: false })
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(document.querySelectorAll('.pose-success')).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(2200)
    await flush()
    expect(document.querySelector('.pose-success')).toBeNull()
  })
  it('retries a stale resume snapshot after another background interval', async () => {
    vi.useFakeTimers()
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    await mount(component)
    hidden.mockReturnValue(true)
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(2000)
    let snapshot!: (answer: unknown) => void
    api.getTimelineStart.mockReturnValueOnce(new Promise(resolve => { snapshot = resolve }))
    hidden.mockReturnValue(false)
    document.dispatchEvent(new Event('visibilitychange'))
    await flush()
    const calls = api.getTimeline.mock.calls.length
    hidden.mockReturnValue(true)
    document.dispatchEvent(new Event('visibilitychange'))
    hidden.mockReturnValue(false)
    document.dispatchEvent(new Event('visibilitychange'))
    snapshot({ after: '', latest: 'e9.m0' })
    await flush()
    expect(api.getTimeline).toHaveBeenCalledTimes(calls)
    api.getTimelineStart.mockResolvedValueOnce({ after: '', latest: 'e1000.m0' })
    api.getTimeline.mockResolvedValueOnce({ entries: [
      entry('landed', { cursor: 'e1000.m0', session_id: 'odd' }),
      entry('landed', { cursor: 'e1001.m0' }),
    ], next: 'e1001.m0', more: false })
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e1001.m0', more: false })
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(document.querySelectorAll('.pose-success')).toHaveLength(1)
    const old = document.querySelector('[data-cat="odd"], [data-familiar="odd"]')
    expect(old?.querySelector('.pose-success')).toBeNull()
  })
})

describe('live success during replay', () => {
  it('cancels an animation on entering replay even when the replay has the same idle look', async () => {
    vi.useFakeTimers()
    const idle = board()
    idle.projects![0].members[0].state = 'idle'
    api.getBoard.mockResolvedValue(idle)
    await mount(FamiliarColony)
    api.getTimeline.mockResolvedValueOnce({ entries: [entry('landed', { cursor: 'e1000.m0', at: (Date.now() + 2000) / 1000 })], next: 'e1000.m0', more: false })
    api.getTimeline.mockResolvedValue({ entries: [], next: 'e1000.m0', more: false })
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(cat('lead')?.querySelector('.pose-success')).toBeTruthy()
    const slider = byTest('replay-slider') as HTMLInputElement
    slider.value = String(Number(slider.max))
    slider.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    expect(cat('lead')?.querySelector('.pose-idle')).toBeTruthy()
    expect(document.querySelector('.pose-success')).toBeNull()
    byTest('replay-now')!.click()
    await flush()
    expect(document.querySelector('.pose-success')).toBeNull()
  })
})
