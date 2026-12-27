// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, markRaw, nextTick } from 'vue'
import type { Component } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import words from '@/i18n/power/en-US'
import type { Board, BoardCard } from '@/api/console'
import FamiliarBoard from './FamiliarBoard.vue'
import FamiliarCard from './FamiliarCard.vue'
import PowerBar from './PowerBar.vue'

const api = vi.hoisted(() => ({
  getBoard: vi.fn(),
  consoleErrorCode: (error: unknown) => (error as { code?: string })?.code ?? null,
}))
vi.mock('@/api/console', () => api)
const metrics = vi.hoisted(() => ({ getAllMetrics: vi.fn() }))
vi.mock('@/api/metrics', () => metrics)
const push = vi.fn()
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))

const card = (over: Partial<BoardCard> = {}): BoardCard => ({
  id: 's1', name: 'Ledger tool', kind: 'project', lanlan_name: 'Lan', runtime: 'builtin', workdir: 'D:/code/ledger-tool',
  preset: 'boss', avatar: 'boss', label: '', description: '', title: '', duty: 'Keeps the ledger tool working', duty_by: 'creator',
  doing: '', state: 'idle', leader: true, parent: null, model: 'agent-model', commission: null, ...over,
})
const board = (over: Partial<Board> = {}): Board => ({
  revision: 'r1',
  projects: [{
    name: 'Ledger tool', description: 'Keeps the books', workdir: 'D:/code/ledger-tool', archived: false, done_today: 5,
    members: [
      card({ state: 'working', doing: 'Adding an Excel export', commission: { id: 'c1', title: 'Add an export', status: 'working', started_at: 0 } }),
      card({ id: 's2', name: 'Look it up', kind: 'child', preset: 'scout', avatar: 'scout', leader: false, parent: 's1', state: 'working', duty: 'Finds how openpyxl merges cells' }),
    ],
  }, {
    name: 'Trip', description: '', workdir: null, archived: false, done_today: 0,
    members: [card({ id: 's3', name: 'Trip', state: 'waiting_user', commission: { id: 'c3', title: 'Book the train', status: 'waiting_user', started_at: 0, ask: { id: 'q1', question: 'Which day?' } } })],
  }, {
    name: 'Old', description: '', workdir: null, archived: true, done_today: 0, members: [card({ id: 's9' })],
  }],
  loose: [card({ id: 's4', name: 'Screenshot to table', kind: 'single', preset: 'general', avatar: 'general', leader: false, state: 'asleep' })],
  ...over,
})

let cleanup: (() => void) | undefined
const NativeMutationObserver = globalThis.MutationObserver
async function flush() { for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick() } }
async function mount(component: Component, props: Record<string, unknown> = {}, listeners: Record<string, unknown> = {}) {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp({ render: () => h(component, { ...props, ...listeners }) })
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power: words } } }))
  app.mount(container)
  cleanup = () => { app.unmount(); container.remove() }
  await flush()
  return container
}
const byTest = (id: string) => document.querySelector(`[data-testid="${id}"]`) as HTMLElement | null

beforeEach(() => {
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) { super(callback); markRaw(this) }
  })
  vi.clearAllMocks()
  metrics.getAllMetrics.mockResolvedValue({ metrics: [], count: 0, time: '' })
})
afterEach(() => { cleanup?.(); cleanup = undefined; document.body.innerHTML = ''; vi.useRealTimers(); vi.unstubAllGlobals() })

describe('a familiar on the board', () => {
  it('is named by its title once it has one, and by what kind it is until then', async () => {
    const page = await mount(FamiliarCard, { card: card() })
    expect(page.querySelector('.title')?.textContent).toBe(words.home.presets.boss)
    expect(page.querySelector('.line')?.textContent).toBe('Keeps the ledger tool working')
    cleanup?.()
    const titled = await mount(FamiliarCard, { card: card({ title: 'Keeper of the books', doing: 'Adding an Excel export' }) })
    expect(titled.querySelector('.title')?.textContent).toBe('Keeper of the books')
    // What it does now comes before what it is there for.
    expect(titled.querySelector('.line')?.textContent).toBe('Adding an Excel export')
  })

  it('made from a template of the user\'s goes by the template\'s own name, or its key', async () => {
    const named = await mount(FamiliarCard, { card: card({ preset: 'translator', avatar: 'general', label: 'Translator' }) })
    expect(named.querySelector('.title')?.textContent).toBe('Translator')
    cleanup?.()
    const bare = await mount(FamiliarCard, { card: card({ preset: 'translator', avatar: 'nothing-drawn-for-it', label: '' }) })
    expect(bare.querySelector('.title')?.textContent).toBe('translator')
    expect(bare.querySelector('.face .figure')).toBeTruthy()
  })

  it.each([
    ['working', null, 'working', words.home.states.working],
    ['waiting_user', null, 'waiting_user', words.home.states.waiting_user],
    ['compacting', null, 'compacting', words.home.states.compacting],
    ['asleep', null, 'asleep', words.home.states.asleep],
    ['asleep', 'resting', 'resting', words.home.states.resting],
    ['asleep', 'queued', 'queued', words.home.states.queued],
    // Of one in a git worktree of its own: what it changed is merged, clashed, or waits for the user.
    ['landing', null, 'landing', words.home.states.landing],
    ['resolving', null, 'resolving', words.home.states.resolving],
    ['held', null, 'held', words.home.states.held],
    ['unlanded', null, 'unlanded', words.home.states.unlanded],
    // One the page has no words for yet is shown as it came, and breaks nothing.
    ['brand_new', null, 'asleep', 'brand_new'],
  ])('in state %s with %s in hand is drawn as %s', async (state, status, look, label) => {
    const commission = status ? { id: 'c', title: 't', status, started_at: 0 } : null
    const page = await mount(FamiliarCard, { card: card({ state, commission }) })
    expect(page.querySelector('.familiar')?.getAttribute('data-state')).toBe(look)
    expect(page.querySelector('.state')?.textContent).toBe(label)
  })
})

describe('the board', () => {
  it('groups the familiars by project, the lead first, and leaves out archived projects', async () => {
    api.getBoard.mockResolvedValue(board())
    const page = await mount(FamiliarBoard)
    expect([...page.querySelectorAll('[data-hive]')].map(hive => hive.getAttribute('data-hive'))).toEqual([
      'project:Ledger tool', 'project:Trip', 'loose',
    ])
    const ledger = page.querySelector('[data-hive="project:Ledger tool"]')!
    expect([...ledger.querySelectorAll('[data-familiar]')].map(item => item.getAttribute('data-familiar'))).toEqual(['s1', 's2'])
    expect(ledger.textContent).toContain('D:/code/ledger-tool')
    expect(ledger.textContent).toContain('5 done today')
    expect(page.querySelector('[data-hive="project:Trip"]')?.textContent).toContain(words.home.defaultWorkdir)
    expect(page.querySelector('[data-hive="loose"]')?.textContent).toContain(words.home.loose)
    expect(byTest('board-tally')?.textContent).toContain('2 working')
    expect(byTest('board-tally')?.textContent).toContain('1 waiting for you')
  })

  it('draws the others of a project under its leader, and none so in a project with no leader', async () => {
    api.getBoard.mockResolvedValue(board({ projects: [board().projects![0], {
      name: 'Garden', description: '', workdir: null, archived: false, done_today: 0,
      members: [
        card({ id: 's5', name: 'Garden', kind: 'line', preset: 'general', avatar: 'general', leader: false }),
        card({ id: 's6', name: 'Garden 2', kind: 'line', preset: 'scout', avatar: 'scout', leader: false }),
      ],
    }] }))
    const page = await mount(FamiliarBoard)
    const under = (id: string) => page.querySelector(`[data-familiar="${id}"]`)!.classList.contains('sub')
    expect(['s1', 's2', 's5', 's6', 's4'].map(under)).toEqual([false, true, false, false, false])
  })

  it('opens the conversation of a familiar in the agency, and of one that carries messages here: the agency does not list those', async () => {
    api.getBoard.mockResolvedValue(board({ channels: [{ card: card({ id: 'm1', name: 'Post', kind: 'dialogue', preset: 'messenger' }) }] } as never))
    const page = await mount(FamiliarBoard)
    const opened = vi.spyOn(window, 'open').mockReturnValue(null)
    ;(page.querySelector('[data-familiar="s2"]') as HTMLElement).click()
    expect(opened).toHaveBeenLastCalledWith(expect.stringMatching(/agency\/s\/s2$/), 'neko_agency', expect.any(String))
    expect(push).not.toHaveBeenCalled()
    ;(page.querySelector('[data-familiar="m1"]') as HTMLElement).click()
    expect(push).toHaveBeenLastCalledWith({ path: '/familiars/space', query: { familiar: 'm1' } })
    expect(opened).toHaveBeenCalledTimes(1)
    opened.mockRestore()
  })

  it('asks again with what it has, and keeps showing it while nothing changed', async () => {
    vi.useFakeTimers()
    api.getBoard.mockResolvedValueOnce(board())
    api.getBoard.mockResolvedValueOnce({ revision: 'r1', unchanged: true })
    api.getBoard.mockResolvedValueOnce(board({ revision: 'r2', projects: [], loose: [] }))
    const page = await mount(FamiliarBoard)
    expect(api.getBoard).toHaveBeenLastCalledWith(undefined)
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(api.getBoard).toHaveBeenLastCalledWith('r1')
    expect(page.querySelectorAll('[data-familiar]').length).toBe(4)
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(page.querySelectorAll('[data-familiar]').length).toBe(0)
    expect(byTest('board-empty')).toBeTruthy()
  })

  it('says so when the service has no board to give, and asks less often then', async () => {
    vi.useFakeTimers()
    api.getBoard.mockRejectedValue({ response: { status: 404, data: { detail: 'Not Found' } } })
    await mount(FamiliarBoard)
    expect(byTest('board-error')?.textContent).toContain(words.home.unavailable)
    expect(byTest('board-empty')).toBeNull()
    await vi.advanceTimersByTimeAsync(10000)
    expect(api.getBoard).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(5000)
    expect(api.getBoard).toHaveBeenCalledTimes(2)
  })

  it('stops asking once it is gone, also when an answer was still on its way', async () => {
    vi.useFakeTimers()
    api.getBoard.mockResolvedValueOnce(board())
    await mount(FamiliarBoard)
    let answer: (value: Board) => void = () => {}
    api.getBoard.mockReturnValueOnce(new Promise<Board>((resolve) => { answer = resolve }))
    await vi.advanceTimersByTimeAsync(2000)
    expect(api.getBoard).toHaveBeenCalledTimes(2)
    cleanup?.()
    cleanup = undefined
    answer({ revision: 'r1', unchanged: true })
    await flush()
    await vi.advanceTimersByTimeAsync(10000)
    expect(api.getBoard).toHaveBeenCalledTimes(2)
  })
})

describe('what NekoPower takes of the machine', () => {
  // The switch itself is in the window's titlebar now (components/layout/TitlebarPower.test.ts).
  it('shows the two meters when there are some, and nothing before', async () => {
    metrics.getAllMetrics.mockResolvedValueOnce({ metrics: [], count: 0, time: '' })
    await mount(PowerBar)
    expect(byTest('power-meters')).toBeNull()
    expect(byTest('power-switch')).toBeNull()
    cleanup?.()
    metrics.getAllMetrics.mockResolvedValue({
      metrics: [], count: 0, time: '',
      global: { total_cpu_percent: 23.4, total_memory_mb: 512, total_memory_percent: 12, total_threads: 9, active_plugins: 2 },
    })
    await mount(PowerBar)
    expect(byTest('power-meters')?.textContent).toContain('23%')
    expect(byTest('power-meters')?.textContent).toContain('512 MB')
  })
})
