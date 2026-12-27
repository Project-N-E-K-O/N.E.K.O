// @vitest-environment happy-dom
/**
 * Several familiars at work in one project: what a familiar changed in a git worktree of its own and
 * what the user decides on it, one more familiar or a leader for a project, the landing settings,
 * looking for words in what was said, whose an archived familiar is, and whether another is to do
 * what waits for the one chosen, busy with something else.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, markRaw, nextTick, reactive } from 'vue'
import type { Component } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import words from '@/i18n/power/en-US'
import type { Board, BoardAsk, BoardCard, CommissionRow, SpaceProject, Worktree, WorktreePullRequest } from '@/api/console'
import FamiliarSpace from '@/views/FamiliarSpace.vue'
import LandingCard from '../LandingCard.vue'
import CrewTools from './CrewTools.vue'
import FamiliarsPane from './FamiliarsPane.vue'
import ProjectTrees from './ProjectTrees.vue'
import TranscriptPane from './TranscriptPane.vue'
import TreeActions from './TreeActions.vue'

const api = vi.hoisted(() => ({
  listProjects: vi.fn(), listStrayTopics: vi.fn(async () => ({ topics: [] as unknown[] })), setProjectWorkdir: vi.fn(), pickDirectory: vi.fn(), readRules: vi.fn(), writeRules: vi.fn(),
  getProjectBoard: vi.fn(),
  getFamiliarPullRequest: vi.fn(async (): Promise<{ pull_request: WorktreePullRequest | null }> => ({ pull_request: null })),
  writeCard: vi.fn(), tellCommission: vi.fn(), answerCommission: vi.fn(), stopCommission: vi.fn(),
  // Nobody is shelved, and nothing is on record, unless a test says so.
  getLibrary: vi.fn(async () => ({ familiars: [], total: 0 })), getResume: vi.fn(async () => null),
  getTranscript: vi.fn(), searchTranscript: vi.fn(), getSessionUsage: vi.fn(),
  listWorktrees: vi.fn(), landWorktree: vi.fn(), discardWorktree: vi.fn(), keepWorktree: vi.fn(), openWorktree: vi.fn(), repairWorktreePr: vi.fn(),
  setWorktreePrAutoRepair: vi.fn(),
  getLanding: vi.fn(), setLanding: vi.fn(), getTemplates: vi.fn(), addMember: vi.fn(), giveLeader: vi.fn(), listCommissions: vi.fn(),
  consoleErrorCode: (error: unknown) => (error as { code?: string })?.code ?? null,
}))
vi.mock('@/api/console', () => api)

const route = reactive<{ query: Record<string, string | undefined> }>({ query: {} })
const replace = vi.fn((to: { query: Record<string, string | undefined> }) => {
  route.query = Object.fromEntries(Object.entries(to.query).filter(([, value]) => value !== undefined))
  return Promise.resolve()
})
vi.mock('vue-router', () => ({ useRoute: () => route, useRouter: () => ({ replace }) }))

const refusal = (code: string, status = 409, more: Record<string, unknown> = {}) =>
  Object.assign(new Error(code), { code, response: { status, data: { detail: { code, ...more } } } })
const tree = (over: Partial<Worktree> = {}): Worktree => ({
  id: 't1', path: 'D:/wt/t1', workdir: 'D:/wt/t1/app', state: 'unlanded', rounds: 3, checks: 0, conflicts: ['a.py', 'b.py'],
  reason: 'conflict', project_dir: 'D:/code/app', commission_id: 'c1', session_id: 's2', lanlan_name: 'Lan', project: 'App',
  created_at: 0, updated_at: 0, title: 'Add an export', session_name: 'App/worker', ...over,
})
const card = (over: Partial<BoardCard> = {}): BoardCard => ({
  id: 's1', name: 'App', kind: 'line', lanlan_name: 'Lan', runtime: 'builtin', workdir: 'D:/code/app', preset: 'general',
  avatar: 'general', label: '', description: '', title: '', duty: '', duty_by: '', doing: '', state: 'idle', leader: false,
  parent: null, model: null, commission: null, ...over,
})
const board = (members: BoardCard[]): Board => ({
  revision: `r${members.length}`,
  projects: [{ name: 'App', description: '', workdir: 'D:/code/app', archived: false, done_today: 0, members }],
  loose: [],
})
const project = (over: Partial<SpaceProject> = {}): SpaceProject => ({
  name: 'App', description: '', workdir: 'D:/code/app', status: 'active', created_at: 0, last_commission_at: 0,
  commissions: 3, archived_at: null, archive_year: null, directory: null, ...over,
})

let cleanup: (() => void) | undefined
const NativeMutationObserver = globalThis.MutationObserver
async function flush() { for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick() } }
async function mount(component: Component, props: Record<string, unknown> = {}) {
  const container = document.createElement('div')
  document.body.append(container)
  const state = reactive({ props })
  const events: Array<[string, unknown[]]> = []
  const listeners = Object.fromEntries(['onChanged', 'onSelect'].map(name => [name, (...args: unknown[]) => events.push([name, args])]))
  const app = createApp({ render: () => h(component, { ...state.props, ...listeners }) })
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power: words, common: { cancel: 'Cancel', refresh: 'Refresh' } } } }))
  app.mount(container)
  cleanup = () => { app.unmount(); container.remove() }
  await flush()
  return { container, state, events }
}
const byTest = (id: string) => document.querySelector(`[data-testid="${id}"]`) as HTMLElement | null
async function click(element: Element | null | undefined) {
  expect(element).toBeTruthy()
  ;(element as HTMLElement).click()
  await flush()
}
async function type(testId: string, value: string) {
  const input = document.querySelector(`[data-testid="${testId}"] input, input[data-testid="${testId}"]`) as HTMLInputElement
  expect(input).toBeTruthy()
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await flush()
}

beforeEach(() => {
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) { super(callback); markRaw(this) }
  })
  vi.clearAllMocks()
  route.query = {}
})
afterEach(() => { cleanup?.(); cleanup = undefined; document.body.innerHTML = ''; vi.unstubAllGlobals() })

describe('what a familiar changed in a worktree of its own', () => {
  it('that was not merged offers to try again, discard, open and see to it, and says why and what clashed', async () => {
    await mount(TreeActions, { tree: tree(), title: 'Add an export' })
    const box = byTest('tree-actions')!
    expect(box.textContent).toContain(words.trees.states.unlanded)
    expect(box.textContent).toContain(words.trees.reasons.conflict)
    expect(byTest('tree-conflicts')?.textContent).toContain('a.py, b.py')
    expect(byTest('tree-path')?.textContent).toContain('D:/wt/t1/app')
    expect(byTest('tree-land')?.textContent?.trim()).toBe(words.trees.retry)
    for (const id of ['tree-discard', 'tree-open', 'tree-keep']) expect(byTest(id)).toBeTruthy()
  })

  it('that an inspector did not pass is merged, not tried again: the host merges it without another inspection', async () => {
    await mount(TreeActions, { tree: tree({ reason: 'inspection', conflicts: [] }) })
    expect(byTest('tree-land')?.textContent?.trim()).toBe(words.trees.land)
    expect(byTest('tree-actions')?.textContent).toContain(words.trees.reasons.inspection)
  })

  it('that waits for the user to say so offers to merge it, and one the user sees to is not offered to them again', async () => {
    await mount(TreeActions, { tree: tree({ state: 'held', reason: 'ask', conflicts: [] }) })
    expect(byTest('tree-land')?.textContent?.trim()).toBe(words.trees.land)
    // Asked first is what the state says already.
    expect(byTest('tree-actions')?.textContent).not.toContain(words.trees.reasons.ask)
    expect(byTest('tree-conflicts')).toBeNull()
    cleanup?.()
    await mount(TreeActions, { tree: tree({ state: 'kept' }) })
    expect(byTest('tree-land')).toBeTruthy()
    expect(byTest('tree-keep')).toBeNull()
  })

  it('lets the user stop waiting for a PR and offer the kept worktree for delivery again', async () => {
    const prTarget = { remote: 'origin', base_branch: 'main', repository: 'github.com/example/demo' }
    const kept = tree({ state: 'kept', reason: '', conflicts: [], pr_target: prTarget })
    api.keepWorktree.mockResolvedValue({ worktree: kept })
    const { state, events } = await mount(TreeActions, {
      tree: tree({ state: 'pr_open', reason: '', conflicts: [], pr_target: prTarget }),
    })
    expect(byTest('tree-land-pr')).toBeNull()
    expect(byTest('tree-discard')).toBeNull()
    await click(byTest('tree-stop-pr-waiting'))
    expect(api.keepWorktree).toHaveBeenCalledWith(kept.id)
    expect(events).toContainEqual(['onChanged', [kept.id, words.trees.keptNote]])
    state.props = { tree: kept }
    await flush()
    expect(byTest('tree-stop-pr-waiting')).toBeNull()
    expect(byTest('tree-land-pr')).toBeTruthy()
  })

  it('of which files were not carried over offers no merging again, and warns that discarding takes them too', async () => {
    api.discardWorktree.mockResolvedValue({ removed: true })
    await mount(TreeActions, { tree: tree({ reason: 'skipped', conflicts: ['big.bin'] }) })
    expect(byTest('tree-land')).toBeNull()
    expect(byTest('tree-keep')).toBeTruthy()
    expect(byTest('tree-actions')?.textContent).toContain(words.trees.reasons.skipped)
    expect(byTest('tree-conflicts')?.textContent).toContain(words.trees.skippedFiles.replace('{files}', 'big.bin'))
    await click(byTest('tree-discard'))
    expect(byTest('tree-discard-skipped')?.textContent).toBe(words.trees.discardSkipped.replace('{files}', 'big.bin'))
    cleanup?.()
    // Of another reason nothing of the kind is said.
    await mount(TreeActions, { tree: tree() })
    await click(byTest('tree-discard'))
    expect(byTest('tree-discard-skipped')).toBeNull()
  })

  it('that the user sees to keeps from being merged again what was not carried over, and is the user\'s to merge where it clashes', async () => {
    await mount(TreeActions, { tree: tree({ state: 'kept', reason: 'skipped', conflicts: ['big.bin'] }) })
    expect(byTest('tree-land')).toBeNull()
    expect(byTest('tree-conflicts')?.textContent).toContain(words.trees.skippedFiles.replace('{files}', 'big.bin'))
    cleanup?.()
    api.landWorktree.mockResolvedValue({ status: 'conflict', files: [], more: 0, conflicts: ['a.py'], resolving: false, detail: '' })
    await mount(TreeActions, { tree: tree({ state: 'kept', reason: 'conflict' }) })
    await click(byTest('tree-land'))
    expect(byTest('tree-note')?.textContent).toBe(words.trees.keptClashes)
    cleanup?.()
    // One not merged that clashes again and cannot go back: still the words for that.
    await mount(TreeActions, { tree: tree() })
    await click(byTest('tree-land'))
    expect(byTest('tree-note')?.textContent).toBe(words.trees.stillClashes)
  })

  it('that landed says what of it was outside the project folder and what was not carried over', async () => {
    api.landWorktree.mockResolvedValue({
      status: 'landed', files: [{ path: 'a.py' }], more: 0, conflicts: [], resolving: false, detail: '',
      outside: ['../tools/x.py'], skipped: ['big.bin'],
    })
    await mount(TreeActions, { tree: tree({ state: 'held', reason: 'ask' }) })
    await click(byTest('tree-land'))
    const said = byTest('tree-note')?.textContent ?? ''
    expect(said).toContain(words.trees.landed.replace('{count}', '1'))
    expect(said).toContain(words.trees.outsideNote.replace('{files}', '../tools/x.py'))
    expect(said).toContain(words.trees.skippedNote.replace('{files}', 'big.bin'))
  })

  it('says nothing of what came of a decision on one worktree once another is shown', async () => {
    let answer: (value: unknown) => void = () => {}
    api.landWorktree.mockReturnValue(new Promise(resolve => { answer = resolve }))
    const { state, events } = await mount(TreeActions, { tree: tree() })
    await click(byTest('tree-land'))
    state.props = { tree: tree({ id: 't2', state: 'held', reason: 'ask' }) }
    await flush()
    answer({ status: 'landed', files: [{ path: 'a.py' }], more: 0, conflicts: [], resolving: false, detail: '' })
    await flush()
    expect(byTest('tree-note')).toBeNull()
    // Read anew all the same, as of the one it was made on.
    expect(events).toEqual([['onChanged', ['t1', '']]])
  })

  it.each(['making', 'active', 'landing', 'resolving'])('at work (%s) offers nothing to decide', async state => {
    await mount(TreeActions, { tree: tree({ state, reason: '' }) })
    expect(byTest('tree-actions')?.textContent).toContain(words.trees.states[state as keyof typeof words.trees.states])
    expect(byTest('tree-land')).toBeNull()
    expect(byTest('tree-discard')).toBeNull()
  })

  it('is merged as asked, and what came of it is said', async () => {
    api.landWorktree.mockResolvedValueOnce({ status: 'landed', files: [{ path: 'a.py' }, { path: 'b.py' }], more: 3, conflicts: [], resolving: false, detail: '' })
    const { events } = await mount(TreeActions, { tree: tree() })
    await click(byTest('tree-land'))
    expect(api.landWorktree).toHaveBeenCalledWith('t1')
    expect(byTest('tree-note')?.textContent).toBe(words.trees.landed.replace('{count}', '5'))
    expect(events.map(([name]) => name)).toEqual(['onChanged'])
    api.landWorktree.mockResolvedValueOnce({ status: 'conflict', files: [], more: 0, conflicts: ['a.py'], resolving: true, detail: '' })
    await click(byTest('tree-land'))
    expect(byTest('tree-note')?.textContent).toBe(words.trees.resolving)
    api.landWorktree.mockResolvedValueOnce({ status: 'conflict', files: [], more: 0, conflicts: ['a.py'], resolving: false, detail: '' })
    await click(byTest('tree-land'))
    expect(byTest('tree-note')?.textContent).toBe(words.trees.stillClashes)
    api.landWorktree.mockResolvedValueOnce({ status: 'failed', files: [], more: 0, conflicts: [], resolving: false, detail: 'git broke', kept_copies: ['D:/kept'] })
    await click(byTest('tree-land'))
    expect(byTest('tree-note')?.textContent).toContain('git broke')
    expect(byTest('tree-note')?.textContent).toContain('D:/kept')
    api.landWorktree.mockResolvedValueOnce({ status: 'unchanged', files: [], more: 0, conflicts: [], resolving: false, detail: '' })
    await click(byTest('tree-land'))
    expect(byTest('tree-note')?.textContent).toBe(words.trees.unchanged)
  })

  it('shows the frozen PR destination before submitting draft delivery', async () => {
    const prTarget = { repository: 'github.com/example/app', remote: 'upstream', base_branch: 'release' }
    api.landWorktree.mockResolvedValueOnce({
      status: 'landed', files: [], more: 0, conflicts: [], resolving: false, detail: '',
      branch: 'nekopower/t1', pr_url: 'https://github.com/example/app/pull/9',
    })
    await mount(TreeActions, {
      tree: tree({ state: 'held', reason: 'pr_approval', conflicts: [], pr_target: prTarget }),
      title: 'Add an export',
    })
    expect(byTest('tree-land')).toBeNull()
    expect(byTest('tree-land-branch')).toBeNull()
    await click(byTest('tree-land-pr'))
    expect(api.landWorktree).not.toHaveBeenCalled()
    const destination = byTest('tree-pr-destination')?.textContent
    for (const part of [...Object.values(prTarget), 'nekopower/t1']) expect(destination).toContain(part)
    expect(byTest('tree-deliver-branch')).toBeNull()
    await click(byTest('tree-deliver-confirm'))
    expect(api.landWorktree).toHaveBeenCalledWith('t1', expect.objectContaining({
      strategy: 'pr', title: 'Add an export', draft: true,
    }))
  })

  it.each([
    ['the project is all of the repository', { path: 'D:\\wt\\t1', workdir: 'D:\\wt\\t1', project_dir: 'D:\\repo' }, 'D:\\repo'],
    ['the project is a directory within it', { path: 'D:\\wt\\t1', workdir: 'D:\\wt\\t1\\apps\\web', project_dir: 'D:\\repo\\Apps\\web' }, 'D:\\repo'],
    ['the repository is all of a drive', { path: 'C:\\wt\\t1', workdir: 'C:\\wt\\t1\\apps\\web', project_dir: 'D:\\apps\\web' }, 'D:\\'],
    ['the repository is everything there is', { path: '/wt/t1', workdir: '/wt/t1/apps/web', project_dir: '/apps/web' }, '/'],
    ['nobody can say where that begins', { path: '/wt/t1', workdir: '/wt/t1/apps/web', project_dir: '/linked' }, '/linked'],
  ])('says where merging it instead writes, where %s', async (_, where, written) => {
    await mount(TreeActions, { tree: tree({ state: 'held', reason: 'pr_approval', conflicts: [], pr_asked: true, ...where }) })
    await click(byTest('tree-land-instead'))
    expect(document.body.textContent).toContain(words.trees.landInsteadText.replace('{path}', written))
  })

  it('is merged instead of the pull request its familiar wanted only once that is confirmed, and only where nobody else wants one', async () => {
    api.landWorktree.mockResolvedValue({ status: 'landed', files: ['a.py'], more: 0, conflicts: [], resolving: false, detail: '' })
    const wanted = { state: 'held' as const, reason: 'pr_approval', conflicts: [], pr_target: { remote: 'origin', base_branch: 'main', repository: 'github.com/example/app' } }
    await mount(TreeActions, { tree: tree(wanted) })
    expect(byTest('tree-land-instead')).toBeNull()
    cleanup?.()
    const delivering = vi.fn()
    await mount(TreeActions, { tree: tree({ ...wanted, pr_asked: true, project_dir: 'D:/moving' }), onDelivering: delivering })
    await click(byTest('tree-land-instead'))
    // Kept in the list meanwhile, whatever a reading of it in between says.
    expect(delivering).toHaveBeenLastCalledWith('t1', true)
    expect(api.landWorktree).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain(words.trees.landInsteadText.replace('{path}', 'D:/moving'))
    await click(byTest('tree-land-instead-confirm'))
    expect(api.landWorktree).toHaveBeenCalledWith('t1', { strategy: 'working_files', instead_of_pr: true })
    expect(byTest('tree-note')?.textContent).toContain(words.trees.landed.replace('{count}', '1'))
    expect(delivering).toHaveBeenLastCalledWith('t1', false)
  })

  it('is discarded only once that is confirmed', async () => {
    api.discardWorktree.mockResolvedValue({ removed: true })
    await mount(TreeActions, { tree: tree() })
    await click(byTest('tree-discard'))
    expect(api.discardWorktree).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain(words.trees.discardTitle)
    await click(byTest('tree-discard-confirm'))
    expect(api.discardWorktree).toHaveBeenCalledWith('t1')
    expect(byTest('tree-note')?.textContent).toBe(words.trees.discarded)
    api.discardWorktree.mockResolvedValue({ removed: false })
    await click(byTest('tree-discard'))
    await click(byTest('tree-discard-confirm'))
    expect(byTest('tree-note')?.textContent).toBe(words.trees.discardedLater)
  })

  it('is kept for the user, opened in the file manager, and a refusal is said in words and read again', async () => {
    api.keepWorktree.mockResolvedValue({ worktree: tree({ state: 'kept' }) })
    api.openWorktree.mockResolvedValue({ success: true })
    const { events } = await mount(TreeActions, { tree: tree() })
    await click(byTest('tree-keep'))
    expect(api.keepWorktree).toHaveBeenCalledWith('t1')
    expect(byTest('tree-note')?.textContent).toBe(words.trees.keptNote)
    await click(byTest('tree-open'))
    expect(api.openWorktree).toHaveBeenCalledWith('t1')
    api.landWorktree.mockRejectedValueOnce(refusal('gone'))
    await click(byTest('tree-land'))
    expect(byTest('tree-error')?.textContent).toBe(words.errors.gone)
    // Whatever came of it, how it stands is read again.
    expect(events.length).toBe(3)
  })
})

describe('the worktrees of a project that wait for the user', () => {
  it('shows the first PR on the selected familiar after delivery from the project worktree list', async () => {
    const url = 'https://github.com/org/repo/pull/99'
    api.getProjectBoard.mockResolvedValue(board([card({ id: 's2', name: 'App/worker' })]))
    api.listWorktrees.mockResolvedValueOnce({ worktrees: [tree({ state: 'held', reason: 'ask' })] })
      .mockResolvedValue({ worktrees: [] })
    api.getFamiliarPullRequest.mockResolvedValueOnce({ pull_request: null })
      .mockResolvedValueOnce({ pull_request: { url, number: 99, state: 'draft', checks: null, review: null } })
    api.landWorktree.mockResolvedValueOnce({
      status: 'landed', files: [], more: 0, conflicts: [], resolving: false, detail: '',
      branch: 'neko/export', pr_url: url,
    })
    await mount(FamiliarsPane, { project: 'App', selectedId: 's2' })
    expect(byTest('familiar-pull-request')).toBeNull()
    await click(byTest('project-trees')?.querySelector('[data-testid="tree-land-pr"]'))
    await click(byTest('tree-deliver-confirm'))
    expect(api.getFamiliarPullRequest.mock.calls).toEqual([['s2'], ['s2']])
    expect(byTest('familiar-pull-request')?.querySelector('a')?.getAttribute('href')).toBe(url)
  })

  it('are listed apart from the familiars, read again when the board moves, and not the ones at work', async () => {
    api.listWorktrees.mockResolvedValue({ worktrees: [tree(), tree({ id: 't2', state: 'active', reason: '' }), tree({ id: 't3', state: 'held', reason: 'ask' })] })
    const { state } = await mount(ProjectTrees, { project: 'App', refresh: 'r1' })
    expect(api.listWorktrees).toHaveBeenCalledWith('App')
    expect([...document.querySelectorAll('[data-tree]')].map(item => item.getAttribute('data-tree'))).toEqual(['t1', 't3'])
    expect(byTest('project-trees')?.textContent).toContain(words.trees.waiting.replace('{count}', '2'))
    expect(document.querySelector('[data-tree="t1"]')?.textContent).toContain('App/worker · Add an export')
    state.props = { project: 'App', refresh: 'r2' }
    await flush()
    expect(api.listWorktrees).toHaveBeenCalledTimes(2)
  })

  it('lets the user enable and disable automatic repair for a tracked PR', async () => {
    const reviewing = tree({
      state: 'pr_open', reason: '', pr_url: 'https://github.com/example/app/pull/9',
      pr_target: { remote: 'origin', base_branch: 'main', repository: 'github.com/example/app' },
    })
    let enabled = false
    api.listWorktrees.mockImplementation(async () => ({ worktrees: [{ ...reviewing, pr_auto_repair: enabled }] }))
    api.setWorktreePrAutoRepair.mockImplementation(async (_id: string, value: boolean) => {
      enabled = value
      return { success: true }
    })
    await mount(ProjectTrees, { project: 'App' })
    expect(byTest('tree-auto-repair-pr')?.getAttribute('aria-pressed')).toBe('false')
    await click(byTest('tree-auto-repair-pr'))
    expect(api.setWorktreePrAutoRepair).toHaveBeenCalledWith(reviewing.id, true)
    expect(byTest('tree-auto-repair-pr')?.getAttribute('aria-pressed')).toBe('true')
    await click(byTest('tree-auto-repair-pr'))
    expect(api.setWorktreePrAutoRepair).toHaveBeenCalledWith(reviewing.id, false)
    expect(byTest('tree-auto-repair-pr')?.getAttribute('aria-pressed')).toBe('false')
    expect(api.repairWorktreePr).not.toHaveBeenCalled()
    expect(api.landWorktree).not.toHaveBeenCalled()
  })

  it.each([
    ['pr_checks_failed', 'landed'],
    ['pr_checks_failed', 'unchanged'],
    ['pr_review_feedback', 'landed'],
  ] as const)('continues a PR with %s and a confirmed %s update', async (reason, status) => {
    const prUrl = 'https://github.com/example/app/pull/9'
    const prTarget = { remote: 'origin', base_branch: 'main', repository: 'github.com/example/app' }
    const reviewing = tree({ state: 'pr_open', reason, pr_url: prUrl, pr_target: prTarget })
    const ready = { ...reviewing, state: 'held', reason: 'pr_approval' }
    api.listWorktrees.mockResolvedValueOnce({ worktrees: [reviewing] }).mockResolvedValueOnce({ worktrees: [ready] })
      .mockResolvedValue({ worktrees: [{ ...reviewing, reason: '' }] })
    api.repairWorktreePr.mockResolvedValue({ success: true })
    api.landWorktree.mockResolvedValue({
      status, files: [], more: 0, conflicts: [], resolving: false, detail: '',
      pr_url: prUrl, branch: 'nekopower/t1',
    })

    await mount(ProjectTrees, { project: 'App' })

    const signal = reason === 'pr_review_feedback' ? words.trees.reasons.pr_review_feedback : words.trees.pullRequest.checksFailed
    expect(byTest('tree-actions')?.textContent).toContain(signal)
    expect(byTest('tree-repair-pr')?.textContent).toContain(words.trees.repairPr)
    await click(byTest('tree-repair-pr'))
    expect(api.repairWorktreePr).toHaveBeenCalledWith(reviewing.id)
    expect(byTest('tree-land-pr')?.textContent).toContain(words.trees.updatePr)
    await click(byTest('tree-land-pr'))
    expect(byTest('tree-deliver-pr-title')).toBeNull()
    expect(api.landWorktree).not.toHaveBeenCalled()
    await click(byTest('tree-deliver-confirm'))
    expect(api.landWorktree).toHaveBeenCalledWith(reviewing.id, { strategy: 'update_pr' })
    expect(byTest('tree-repair-pr')).toBeNull()
    expect(byTest('tree-pr-link')?.getAttribute('href')).toBe(prUrl)
    const message = status === 'unchanged'
      ? words.trees.prUnchanged
      : words.trees.updatedPr.replace('{branch}', 'nekopower/t1')
    expect(byTest('tree-note')?.textContent).toContain(message)
  })

  it('detects a background repair ready to push without a familiar board update', async () => {
    vi.useFakeTimers()
    try {
      const prUrl = 'https://github.com/example/app/pull/9'
      const prTarget = { remote: 'origin', base_branch: 'main', repository: 'github.com/example/app' }
      const reviewing = tree({ state: 'pr_open', reason: 'pr_checks_failed', pr_url: prUrl, pr_target: prTarget })
      const repairing = { ...reviewing, state: 'active', reason: '' }
      const ready = { ...reviewing, state: 'held', reason: 'pr_approval' }
      api.listWorktrees.mockResolvedValueOnce({ worktrees: [reviewing] })
        .mockResolvedValueOnce({ worktrees: [repairing] }).mockResolvedValue({ worktrees: [ready] })
      api.repairWorktreePr.mockResolvedValue({ success: true })

      await mount(ProjectTrees, { project: 'App' })
      await click(byTest('tree-repair-pr'))
      expect(byTest('tree-land-pr')).toBeNull()
      await vi.advanceTimersByTimeAsync(15000)
      await flush()
      expect(byTest('tree-land-pr')?.textContent).toContain(words.trees.updatePr)
    } finally {
      vi.useRealTimers()
    }
  })

  it.each(['pr_update_closed', 'pr_update_merged'] as const)('shows %s without retrying delivery', async code => {
    const prTarget = { remote: 'origin', base_branch: 'main', repository: 'github.com/example/app' }
    const held = tree({ state: 'held', reason: 'pr_approval', pr_url: 'https://github.com/example/app/pull/9', pr_target: prTarget })
    api.landWorktree.mockRejectedValueOnce(refusal(code))
    const onDelivering = vi.fn()
    await mount(TreeActions, { tree: held, onDelivering })

    await click(byTest('tree-land-pr'))
    expect(onDelivering).toHaveBeenLastCalledWith(held.id, true)
    await click(byTest('tree-deliver-confirm'))
    expect(byTest('tree-error')?.textContent).toContain(words.errors[code])
    expect(onDelivering).toHaveBeenLastCalledWith(held.id, false)
    expect(api.landWorktree).toHaveBeenCalledTimes(1)
  })

  it('keeps the PR link and stop action available outside the familiar board', async () => {
    const prUrl = 'https://github.com/example/app/pull/9'
    const reviewing = tree({ state: 'pr_open', reason: '', conflicts: [], pr_url: prUrl })
    const kept = tree({ state: 'kept', reason: '', conflicts: [] })
    api.listWorktrees.mockResolvedValueOnce({ worktrees: [reviewing] }).mockResolvedValue({ worktrees: [kept] })
    api.keepWorktree.mockResolvedValue({ worktree: kept })

    await mount(ProjectTrees, { project: 'App' })

    expect(byTest('tree-pr-link')?.getAttribute('href')).toBe(prUrl)
    await click(byTest('tree-stop-pr-waiting'))
    expect(api.keepWorktree).toHaveBeenCalledWith(reviewing.id)
    expect(byTest('tree-stop-pr-waiting')).toBeNull()
    expect(byTest('trees-said')).toBeNull()
    expect(byTest('tree-note')?.textContent).toBe(words.trees.keptNote)
  })

  it('say what came of the last one dealt with, also once it is not listed any more', async () => {
    api.listWorktrees.mockResolvedValueOnce({ worktrees: [tree({ state: 'held', reason: 'ask' })] }).mockResolvedValue({ worktrees: [] })
    api.landWorktree.mockResolvedValue({ status: 'landed', files: [{ path: 'a.py' }], more: 0, conflicts: [], resolving: false, detail: '' })
    const { state } = await mount(ProjectTrees, { project: 'App' })
    await click(byTest('tree-land'))
    expect(document.querySelector('[data-tree]')).toBeNull()
    expect(byTest('trees-said')?.textContent).toBe(words.trees.landed.replace('{count}', '1'))
    // Of another project it is not said.
    state.props = { project: 'Other' }
    await flush()
    expect(byTest('project-trees')).toBeNull()
    cleanup?.()
    // One that is still listed says what came of it itself: not said twice.
    api.listWorktrees.mockResolvedValue({ worktrees: [tree()] })
    api.keepWorktree.mockResolvedValue({ worktree: tree({ state: 'kept' }) })
    await mount(ProjectTrees, { project: 'App' })
    await click(byTest('tree-keep'))
    expect(byTest('tree-note')?.textContent).toBe(words.trees.keptNote)
    expect(byTest('trees-said')).toBeNull()
  })

  it('once a project has all it may, say so and which ones hold the places', async () => {
    api.getLanding.mockResolvedValue({ mode: 'auto', inspect: false, worktrees_per_project: 2 })
    api.listWorktrees.mockResolvedValue({ worktrees: [tree({ state: 'kept' }), tree({ id: 't2', state: 'active', reason: '', title: 'Fix the footer' })] })
    await mount(ProjectTrees, { project: 'App' })
    expect(byTest('trees-full')?.textContent).toBe(words.trees.full.replace('{used}', '2').replace('{most}', '2'))
    expect([...document.querySelectorAll('[data-tree-held]')].map(item => item.getAttribute('data-tree-held'))).toEqual(['t2'])
    expect(document.querySelector('[data-tree-held="t2"]')?.textContent).toContain('Fix the footer')
    cleanup?.()
    // Room left: nothing is said of it.
    api.getLanding.mockResolvedValue({ mode: 'auto', inspect: false, worktrees_per_project: 3 })
    await mount(ProjectTrees, { project: 'App' })
    expect(byTest('trees-full')).toBeNull()
  })

  it('are not shown when none waits', async () => {
    api.listWorktrees.mockResolvedValue({ worktrees: [tree({ state: 'active', reason: '' })] })
    await mount(ProjectTrees, { project: 'App' })
    expect(byTest('project-trees')).toBeNull()
  })
})

describe('more familiars for a project', () => {
  beforeEach(() => {
    api.getTemplates.mockResolvedValue({ templates: [
      { name: 'boss', label: '', description: '', avatar: 'boss', source: 'builtin', valid: true, error: '' },
      { name: 'general', label: '', description: '', avatar: 'general', source: 'builtin', valid: true, error: '' },
      { name: 'scout', label: '', description: '', avatar: 'scout', source: 'builtin', valid: true, error: '' },
      { name: 'broken', label: '', description: '', avatar: '', source: 'user', valid: false, error: 'bad' },
    ] })
  })

  it('one more is summoned for the project, of a kind that works, and where it works is said', async () => {
    api.addMember.mockResolvedValue({ session_id: 's9', seat: 'tree' })
    const { events } = await mount(CrewTools, { project: 'App', hasLeader: false, lanlanName: 'Lan' })
    await click(byTest('member-add'))
    // A leader is not one of them: a project gets one with the other button.
    const offered = [...document.querySelectorAll('.el-select-dropdown__item')].map(item => item.textContent?.trim())
    expect(offered).toEqual([words.home.presets.general, words.home.presets.scout])
    await type('member-title', 'Exporter')
    await click(byTest('member-make'))
    expect(api.addMember).toHaveBeenCalledWith('App', { preset: 'general', title: 'Exporter', duty: '', lanlan_name: 'Lan' })
    expect(byTest('crew-note')?.textContent).toBe(words.crew.addedTree)
    expect(events).toEqual([['onChanged', ['s9']]])
    api.addMember.mockResolvedValue({ session_id: 's10', seat: '' })
    await click(byTest('member-add'))
    await click(byTest('member-make'))
    expect(byTest('crew-note')?.textContent).toBe(words.crew.added)
  })

  it('offers the kinds of this project, read again for another, and never opens on one it does not have', async () => {
    api.getTemplates.mockResolvedValue({ templates: [
      { name: 'scout', label: '', description: '', avatar: 'scout', source: 'builtin', valid: true, error: '' },
      { name: 'translator', label: 'Translator', description: '', avatar: '', source: 'project', valid: true, error: '' },
      { name: 'general', label: '', description: '', avatar: 'general', source: 'builtin', valid: false, error: 'broken here' },
    ] })
    api.addMember.mockResolvedValue({ session_id: 's9', seat: '' })
    const { state } = await mount(CrewTools, { project: 'App', hasLeader: true })
    await click(byTest('member-add'))
    expect(api.getTemplates).toHaveBeenCalledWith('App')
    const offered = [...document.querySelectorAll('.el-select-dropdown__item')].map(item => item.textContent?.trim())
    expect(offered).toEqual([words.home.presets.scout, 'Translator'])
    await click(byTest('member-make'))
    expect(api.addMember).toHaveBeenLastCalledWith('App', expect.objectContaining({ preset: 'scout' }))
    // Opened again: read once, and still not on the kind this project does not have.
    await click(byTest('member-add'))
    await click(byTest('member-make'))
    expect(api.addMember).toHaveBeenLastCalledWith('App', expect.objectContaining({ preset: 'scout' }))
    expect(api.getTemplates).toHaveBeenCalledTimes(1)
    state.props = { project: 'Other', hasLeader: true }
    await flush()
    await click(byTest('member-add'))
    expect(api.getTemplates).toHaveBeenLastCalledWith('Other')
  })

  it('sends nothing while the kinds of the project are read, and reads them again after a failure', async () => {
    let answer: (value: unknown) => void = () => {}
    api.getTemplates.mockReturnValueOnce(new Promise(resolve => { answer = resolve }))
    api.addMember.mockResolvedValue({ session_id: 's9', seat: '' })
    await mount(CrewTools, { project: 'App', hasLeader: true })
    const opening = click(byTest('member-add'))
    await flush()
    // Not read yet: the kind it opens with is not known to be one of this project's.
    expect(byTest('member-make')?.hasAttribute('disabled')).toBe(true)
    answer({ templates: [{ name: 'scout', label: '', description: '', avatar: 'scout', source: 'builtin', valid: true, error: '' }] })
    await opening
    await flush()
    expect(byTest('member-make')?.hasAttribute('disabled')).toBe(false)
    await click(byTest('member-make'))
    expect(api.addMember).toHaveBeenLastCalledWith('App', expect.objectContaining({ preset: 'scout' }))
    cleanup?.()
    // Could not be read: the kind every project has, and asked again the next time.
    api.getTemplates.mockRejectedValueOnce(new Error('down'))
    await mount(CrewTools, { project: 'App', hasLeader: true })
    await click(byTest('member-add'))
    expect(byTest('member-make')?.hasAttribute('disabled')).toBe(false)
    await click(document.querySelector('.el-dialog__headerbtn'))
    await click(byTest('member-add'))
    expect(api.getTemplates).toHaveBeenCalledTimes(3)
  })

  it('sends nothing for another project while its kinds are read, though the last project\'s are held', async () => {
    api.getTemplates.mockResolvedValueOnce({ templates: [{ name: 'general', label: '', description: '', avatar: 'general', source: 'builtin', valid: true, error: '' }] })
    const { state } = await mount(CrewTools, { project: 'App', hasLeader: true })
    await click(byTest('member-add'))
    await click(document.querySelector('.el-dialog__headerbtn'))
    let answer: (value: unknown) => void = () => {}
    api.getTemplates.mockReturnValueOnce(new Promise(resolve => { answer = resolve }))
    state.props = { project: 'Other', hasLeader: true }
    await flush()
    const opening = click(byTest('member-add'))
    await flush()
    expect(byTest('member-make')?.hasAttribute('disabled')).toBe(true)
    answer({ templates: [{ name: 'general', label: '', description: '', avatar: 'general', source: 'builtin', valid: true, error: '' }] })
    await opening
    await flush()
    expect(byTest('member-make')?.hasAttribute('disabled')).toBe(false)
  })

  it('does not keep the kinds read for a project the user has left meanwhile', async () => {
    let answer: (value: unknown) => void = () => {}
    api.getTemplates.mockReturnValueOnce(new Promise(resolve => { answer = resolve }))
    const { state } = await mount(CrewTools, { project: 'App', hasLeader: true })
    await click(byTest('member-add'))
    state.props = { project: 'Other', hasLeader: true }
    await flush()
    answer({ templates: [{ name: 'scout', label: '', description: '', avatar: 'scout', source: 'builtin', valid: true, error: '' }] })
    await flush()
    await click(byTest('member-add'))
    // Read for the project now shown.
    expect(api.getTemplates).toHaveBeenLastCalledWith('Other')
  })

  it('one that cannot be summoned says why and the form stays', async () => {
    api.addMember.mockRejectedValue(refusal('no_project', 404))
    await mount(CrewTools, { project: 'App', hasLeader: true })
    await click(byTest('member-add'))
    await click(byTest('member-make'))
    expect(byTest('crew-error')?.textContent).toContain(words.errors.no_project)
    expect(byTest('crew-note')).toBeNull()
  })

  it('a leader is offered only to a project that has none, and given once that is confirmed', async () => {
    api.giveLeader.mockResolvedValue({ session_id: 'boss1', made: true })
    await mount(CrewTools, { project: 'App', hasLeader: true })
    expect(byTest('leader-give')).toBeNull()
    cleanup?.()
    const { events } = await mount(CrewTools, { project: 'App', hasLeader: false, lanlanName: 'Lan' })
    await click(byTest('leader-give'))
    expect(api.giveLeader).not.toHaveBeenCalled()
    await click(byTest('leader-confirm'))
    expect(api.giveLeader).toHaveBeenCalledWith('App', 'Lan')
    expect(byTest('crew-note')?.textContent).toBe(words.crew.leaderMade)
    expect(events).toEqual([['onChanged', ['boss1']]])
  })

  it('a familiar summoned is shown up close only while its project is still the one shown', async () => {
    api.listWorktrees.mockResolvedValue({ worktrees: [] })
    api.getTemplates.mockResolvedValue({ templates: [{ name: 'general', label: '', description: '', avatar: 'general', source: 'builtin', valid: true, error: '' }] })
    api.addMember.mockResolvedValue({ session_id: 's9', seat: '' })
    api.getProjectBoard.mockResolvedValue(board([card()]))
    const { state, events } = await mount(FamiliarsPane, { project: 'App', selectedId: '' })
    let answer: (value: unknown) => void = () => {}
    api.getProjectBoard.mockReturnValueOnce(new Promise(resolve => { answer = resolve }))
    await click(byTest('member-add'))
    await click(byTest('member-make'))
    state.props = { project: 'Other', selectedId: '' }
    await flush()
    answer(board([card(), card({ id: 's9' })]))
    await flush()
    expect(events.filter(([name]) => name === 'onSelect')).toEqual([])
    cleanup?.()
    // Still the one shown: chosen.
    api.getProjectBoard.mockResolvedValue(board([card()]))
    const second = await mount(FamiliarsPane, { project: 'App', selectedId: '' })
    await click(byTest('member-add'))
    await click(byTest('member-make'))
    expect(second.events.filter(([name]) => name === 'onSelect')).toEqual([['onSelect', ['s9']]])
  })

  it('are offered on the familiars of a project, not on the loose ones, with what one chosen has in its worktree', async () => {
    api.listWorktrees.mockResolvedValue({ worktrees: [] })
    const member = card({ id: 's2', name: 'App/worker', state: 'unlanded', tree: tree({ state: 'unlanded' }) })
    api.getProjectBoard.mockResolvedValue(board([card(), member]))
    await mount(FamiliarsPane, { project: 'App', selectedId: 's2' })
    expect(byTest('crew-tools')).toBeTruthy()
    expect(byTest('leader-give')).toBeTruthy()
    expect(document.querySelector('[data-detail="s2"] [data-testid="tree-actions"]')).toBeTruthy()
    expect(document.querySelector('[data-familiar="s2"]')?.textContent).toContain(words.home.states.unlanded)
    // Let go from its card: once its worktree is gone from the card, what came of it is still said.
    api.discardWorktree.mockResolvedValue({ removed: true })
    api.getProjectBoard.mockResolvedValue(board([card(), { ...member, state: 'idle', tree: null }]))
    await click(document.querySelector('[data-detail="s2"] [data-testid="tree-discard"]'))
    await click(byTest('tree-discard-confirm'))
    expect(document.querySelector('[data-detail="s2"] [data-testid="tree-actions"]')).toBeNull()
    expect(byTest('tree-said')?.textContent).toBe(words.trees.discarded)
    cleanup?.()
    api.getProjectBoard.mockResolvedValue({ revision: 'r', projects: [], loose: [card()] })
    await mount(FamiliarsPane, { project: null, selectedId: '' })
    expect(byTest('crew-tools')).toBeNull()
  })
})

describe('what is merged instead of the pull request it was meant for, from the card of its familiar', () => {
  it.each([['left open', false], ['put away meanwhile', true]])('stays there while the board has it at work, its question %s, and says what came of it', async (_, away) => {
    const waits = tree({ state: 'held', reason: 'pr_approval', conflicts: [], pr_asked: true, pr_target: { remote: 'origin', base_branch: 'main', repository: 'github.com/example/app' } })
    const member = card({ id: 's2', name: 'App/worker', state: 'held', tree: waits })
    api.listWorktrees.mockResolvedValue({ worktrees: [] })
    api.getProjectBoard.mockResolvedValue(board([card(), member]))
    let done!: (landing: unknown) => void
    api.landWorktree.mockReturnValue(new Promise(resolve => { done = resolve }))
    await mount(FamiliarsPane, { project: 'App', selectedId: 's2' })
    await click(byTest('tree-land-instead'))
    await click(byTest('tree-land-instead-confirm'))
    if (away) await click(byTest('tree-land-instead-confirm')?.previousElementSibling)
    // The host is at it: the board has nothing for the user to decide on any more.
    api.getProjectBoard.mockResolvedValue(board([card(), { ...member, state: 'landing', tree: null }]))
    const read = api.getProjectBoard.mock.calls.length
    await vi.waitFor(() => expect(api.getProjectBoard.mock.calls.length).toBeGreaterThan(read), { timeout: 4000 })
    await flush()
    expect(document.querySelector('[data-detail="s2"] [data-testid="tree-actions"]')).toBeTruthy()
    done({ status: 'landed', files: [{ path: 'a.py' }], more: 0, conflicts: [], resolving: false, detail: '' })
    await flush()
    await flush()
    expect(document.querySelector('[data-detail="s2"] [data-testid="tree-actions"]')).toBeNull()
    expect(byTest('tree-said')?.textContent).toBe(words.trees.landed.replace('{count}', '1'))
  })

  it('is not shown as it was any more once its familiar was off the board meanwhile', async () => {
    const waits = tree({ state: 'held', reason: 'pr_approval', conflicts: [], pr_asked: true, pr_target: { remote: 'origin', base_branch: 'main', repository: 'github.com/example/app' } })
    const member = card({ id: 's2', name: 'App/worker', state: 'held', tree: waits })
    api.listWorktrees.mockResolvedValue({ worktrees: [] })
    api.getProjectBoard.mockResolvedValue(board([card(), member]))
    let done!: (landing: unknown) => void
    api.landWorktree.mockReturnValue(new Promise(resolve => { done = resolve }))
    await mount(FamiliarsPane, { project: 'App', selectedId: 's2' })
    await click(byTest('tree-land-instead'))
    await click(byTest('tree-land-instead-confirm'))
    api.getProjectBoard.mockResolvedValue(board([card()]))
    await vi.waitFor(() => expect(byTest('familiar-past')).toBeTruthy(), { timeout: 4000 })
    done({ status: 'landed', files: [{ path: 'a.py' }], more: 0, conflicts: [], resolving: false, detail: '' })
    api.getProjectBoard.mockResolvedValue(board([card(), { ...member, state: 'idle', tree: null }]))
    await vi.waitFor(() => expect(byTest('familiar-past')).toBeNull(), { timeout: 4000 })
    expect(document.querySelector('[data-detail="s2"]')).toBeTruthy()
    expect(document.querySelector('[data-detail="s2"] [data-testid="tree-actions"]')).toBeNull()
  })
})

describe('the landing settings', () => {
  it('are shown and each is saved as it is changed', async () => {
    api.getLanding.mockResolvedValue({ mode: 'auto', inspect: false })
    api.setLanding.mockResolvedValue({ mode: 'ask', inspect: false })
    await mount(LandingCard)
    expect(byTest('landing-settings')?.textContent).toContain(words.landing.autoHint)
    await click(byTest('landing-ask')?.querySelector('input') ?? byTest('landing-ask'))
    expect(api.setLanding).toHaveBeenCalledWith({ mode: 'ask' })
    expect(byTest('landing-settings')?.textContent).toContain(words.landing.askHint)
    api.setLanding.mockResolvedValue({ mode: 'ask', inspect: true })
    await click(byTest('landing-inspect'))
    expect(api.setLanding).toHaveBeenLastCalledWith({ inspect: true })
    expect(byTest('landing-note')?.textContent).toBe(words.landing.saved)
  })

  it('that could not be saved say so and stay as they were', async () => {
    api.getLanding.mockResolvedValue({ mode: 'auto', inspect: false })
    api.setLanding.mockRejectedValue(refusal('landing_not_saved'))
    await mount(LandingCard)
    await click(byTest('landing-inspect'))
    expect(byTest('landing-error')?.textContent).toContain(words.errors.landing_not_saved)
    expect(byTest('landing-settings')?.textContent).toContain(words.landing.autoHint)
  })
})

describe('looking for words in what was said', () => {
  beforeEach(() => {
    api.getTranscript.mockResolvedValue({ readable: true, before: null, entries: [
      { at: 0, role: 'user', text: 'plant the beans', cut: false, calls: [], tool: null, failed: false, pictures: 0, time: null },
    ] })
  })

  const entry = (at: number, text: string, cut = false) => ({
    at, role: 'user', text, cut, calls: [], tool: null, failed: false, pictures: 0, time: null,
  })
  function holdTranscript(method: 'getTranscript' | 'searchTranscript' = 'getTranscript') {
    let resolve!: (page: unknown) => void
    let reject!: (error: unknown) => void
    api[method].mockReturnValueOnce(new Promise((done, fail) => { resolve = done; reject = fail }))
    return { resolve, reject }
  }

  for (const next of ['refresh', 'search', 'return to the same familiar']) {
    it.each(['empty', 'other_runtime', 'error'])('ignores a late %s from a whole entry after ' + next, async reason => {
      api.getTranscript.mockResolvedValueOnce({ readable: true, before: null, entries: [entry(0, 'old preview', true)] })
      const { state } = await mount(TranscriptPane, { sessionId: 's1' })
      const old = holdTranscript()
      await click(document.querySelector('[data-whole="0"]'))
      expect(api.getTranscript).toHaveBeenLastCalledWith('s1', { at: 0 })

      if (next === 'search') {
        api.searchTranscript.mockResolvedValueOnce({ readable: true, total: 1, whole: true, hits: [
          { at: 120, role: 'user', tool: null, excerpt: 'fresh beans', time: null },
        ] })
        await type('transcript-query', 'beans')
        await click(byTest('transcript-search'))
      } else {
        if (next !== 'refresh') {
          state.props = { sessionId: 's2' }
          await flush()
          expect(api.getTranscript).toHaveBeenLastCalledWith('s2', { before: null })
        }
        api.getTranscript.mockResolvedValueOnce({ readable: true, before: null, entries: [entry(0, 'fresh beans')] })
        if (next === 'refresh') await click(byTest('transcript-latest'))
        else {
          state.props = { sessionId: 's1' }
          await flush()
        }
      }

      const result = next === 'search' ? '[data-hit="120"]' : '[data-entry="0"]'
      expect(document.querySelector(result)?.textContent).toContain('fresh beans')
      if (reason === 'error') old.reject(refusal('record_unreadable'))
      else old.resolve({ readable: false, reason, entries: [], before: null })
      await flush()
      expect(byTest('transcript-error')).toBeNull()
      expect(byTest('transcript-unreadable')).toBeNull()
      expect(document.querySelector(result)?.textContent).toContain('fresh beans')
    })
  }

  it.each(['other_runtime', 'error'])('keeps the new search after a late %s from the page refresh', async reason => {
    await mount(TranscriptPane, { sessionId: 's1' })
    const old = holdTranscript()
    await click(byTest('transcript-latest'))
    expect(api.getTranscript).toHaveBeenCalledTimes(2)
    api.searchTranscript.mockResolvedValueOnce({ readable: true, total: 1, whole: true, hits: [
      { at: 120, role: 'user', tool: null, excerpt: 'fresh beans', time: null },
    ] })
    await type('transcript-query', 'beans')
    await click(byTest('transcript-search'))
    expect(document.querySelector('[data-hit="120"]')?.textContent).toContain('fresh beans')
    if (reason === 'error') old.reject(refusal('record_unreadable'))
    else old.resolve({ readable: false, reason, entries: [], before: null })
    await flush()
    expect(byTest('transcript-error')).toBeNull()
    expect(byTest('transcript-unreadable')).toBeNull()
    expect(document.querySelector('[data-hit="120"]')?.textContent).toContain('fresh beans')
    await click(byTest('transcript-search-end'))
    expect(byTest('transcript-latest')?.classList.contains('is-loading')).toBe(false)
  })

  it.each(['other_runtime', 'error'])('keeps the refreshed page after a late %s from the search', async reason => {
    await mount(TranscriptPane, { sessionId: 's1' })
    const old = holdTranscript('searchTranscript')
    await type('transcript-query', 'beans')
    await click(byTest('transcript-search'))
    expect(api.searchTranscript).toHaveBeenCalledWith('s1', 'beans')
    api.getTranscript.mockResolvedValueOnce({ readable: true, before: null, entries: [entry(0, 'fresh beans')] })
    await click(byTest('transcript-latest'))
    expect(document.querySelector('[data-entry="0"]')?.textContent).toContain('fresh beans')
    if (reason === 'error') old.reject(refusal('record_unreadable'))
    else old.resolve({ readable: false, reason, total: 0, hits: [], whole: true })
    await flush()
    expect(byTest('transcript-error')).toBeNull()
    expect(byTest('transcript-unreadable')).toBeNull()
    expect(byTest('transcript-found')).toBeNull()
    expect(byTest('transcript-search')?.classList.contains('is-loading')).toBe(false)
    expect(document.querySelector('[data-entry="0"]')?.textContent).toContain('fresh beans')
  })

  it('keeps a new detail at the same position pending when an old success arrives', async () => {
    api.getTranscript.mockResolvedValueOnce({ readable: true, before: null, entries: [entry(0, 'old preview', true)] })
    await mount(TranscriptPane, { sessionId: 's1' })
    const button = () => document.querySelector<HTMLButtonElement>('[data-whole="0"]')
    const old = holdTranscript()
    await click(button())
    const refresh = holdTranscript()
    await click(byTest('transcript-latest'))
    expect(button()?.disabled).toBe(true)
    refresh.resolve({ readable: true, before: null, entries: [entry(0, 'new preview', true)] })
    await flush()
    const current = holdTranscript()
    await click(button())
    old.resolve({ readable: true, before: null, entries: [entry(0, 'old whole')] })
    await flush()
    expect(button()?.classList.contains('is-loading')).toBe(true)
    expect(document.querySelector('[data-entry="0"]')?.textContent).toContain('new preview')
    current.resolve({ readable: true, before: null, entries: [entry(0, 'new whole')] })
    await flush()
    expect(document.querySelector('[data-entry="0"]')?.textContent).toContain('new whole')
  })

  it('keeps the second whole entry loading when the earlier request finishes', async () => {
    api.getTranscript.mockResolvedValueOnce({ readable: true, before: null, entries: [
      entry(0, 'first preview', true), entry(120, 'second preview', true),
    ] })
    await mount(TranscriptPane, { sessionId: 's1' })
    const first = holdTranscript()
    await click(document.querySelector('[data-whole="0"]'))
    const second = holdTranscript()
    await click(document.querySelector('[data-whole="120"]'))
    expect(api.getTranscript).toHaveBeenLastCalledWith('s1', { at: 120 })
    const loading = () => document.querySelector('[data-whole="120"]')?.classList.contains('is-loading')
    expect(loading()).toBe(true)
    expect(document.querySelector('[data-whole="0"]')?.classList.contains('is-loading')).toBe(true)
    first.resolve({ readable: true, before: null, entries: [entry(0, 'first whole')] })
    await flush()
    expect(loading()).toBe(true)
    expect(document.querySelector('[data-entry="0"]')?.textContent).toContain('first whole')
    expect(document.querySelector('[data-entry="120"]')?.textContent).toContain('second preview')
    second.resolve({ readable: true, before: null, entries: [entry(120, 'second whole')] })
    await flush()
    expect(document.querySelector('[data-entry="0"]')?.textContent).toContain('first whole')
    expect(document.querySelector('[data-entry="120"]')?.textContent).toContain('second whole')
  })

  it('still reports an unavailable record when the current whole entry cannot be read', async () => {
    api.getTranscript.mockResolvedValueOnce({ readable: true, before: null, entries: [entry(0, 'old preview', true)] })
    await mount(TranscriptPane, { sessionId: 's1' })
    api.getTranscript.mockResolvedValueOnce({ readable: false, reason: 'other_runtime', entries: [], before: null })
    await click(document.querySelector('[data-whole="0"]'))
    expect(byTest('transcript-unreadable')?.textContent).toBe(words.transcript.inOtherRuntime)
    expect(document.querySelector('[data-entry]')).toBeNull()
  })

  it('reports a transcript now held elsewhere instead of showing zero matching words', async () => {
    api.searchTranscript.mockResolvedValueOnce({
      readable: false, reason: 'other_runtime', total: 0, whole: true, hits: [],
    })
    await mount(TranscriptPane, { sessionId: 's1' })
    await type('transcript-query', 'beans')
    await click(byTest('transcript-search'))
    expect(byTest('transcript-unreadable')?.textContent).toBe(words.transcript.inOtherRuntime)
    expect(byTest('transcript-found')).toBeNull()
    expect(document.querySelector('[data-entry]')).toBeNull()
  })

  it('names the places found, the latest first, and opens one whole', async () => {
    api.searchTranscript.mockResolvedValue({ readable: true, total: 60, whole: false, hits: [
      { at: 120, role: 'assistant', tool: null, excerpt: '…beans planted', time: null },
      { at: 0, role: 'user', tool: null, excerpt: 'plant the beans', time: null },
    ] })
    await mount(TranscriptPane, { sessionId: 's1' })
    await type('transcript-query', ' beans ')
    await click(byTest('transcript-search'))
    expect(api.searchTranscript).toHaveBeenCalledWith('s1', 'beans')
    const said = byTest('transcript-found')?.textContent ?? ''
    expect(said).toContain(words.transcript.found.replace('{count}', '60'))
    expect(said).toContain(words.transcript.foundShown.replace('{count}', '2'))
    expect(said).toContain(words.transcript.foundPart)
    expect([...document.querySelectorAll('[data-hit]')].map(item => item.getAttribute('data-hit'))).toEqual(['120', '0'])
    api.getTranscript.mockResolvedValueOnce({ readable: true, before: null, entries: [
      { at: 120, role: 'assistant', text: 'All the beans planted by the wall.', cut: false, calls: [], tool: null, failed: false, pictures: 0, time: null },
    ] })
    await click(document.querySelector('[data-hit-open="120"]'))
    expect(api.getTranscript).toHaveBeenLastCalledWith('s1', { at: 120 })
    expect(document.querySelector('[data-hit="120"]')?.textContent).toContain('All the beans planted by the wall.')
    // Back to the conversation as it was.
    await click(byTest('transcript-search-end'))
    expect(document.querySelector('[data-hit]')).toBeNull()
    expect(document.querySelector('[data-entry="0"]')).toBeTruthy()
  })

  it('of a place opened whole that is too long to show whole, still says where the words were found', async () => {
    api.searchTranscript.mockResolvedValue({ readable: true, total: 1, whole: true, hits: [
      { at: 120, role: 'tool_result', tool: 'read', excerpt: '…the needle is here', time: null },
    ] })
    await mount(TranscriptPane, { sessionId: 's1' })
    await type('transcript-query', 'needle')
    await click(byTest('transcript-search'))
    api.getTranscript.mockResolvedValueOnce({ readable: true, before: null, entries: [
      { at: 120, role: 'tool_result', text: 'a very long file, cut before the needle', cut: true, calls: [], tool: 'read', failed: false, pictures: 0, time: null },
    ] })
    await click(document.querySelector('[data-hit-open="120"]'))
    expect(byTest('transcript-hit-cut')?.textContent).toBe(words.transcript.hitCut)
    expect(document.querySelector('[data-hit="120"]')?.textContent).toContain('…the needle is here')
    // One shown whole has nothing of the kind.
    await click(document.querySelector('[data-hit-open="120"]'))
    api.getTranscript.mockResolvedValueOnce({ readable: true, before: null, entries: [
      { at: 120, role: 'tool_result', text: 'the needle is here', cut: false, calls: [], tool: 'read', failed: false, pictures: 0, time: null },
    ] })
    await click(document.querySelector('[data-hit-open="120"]'))
    expect(byTest('transcript-hit-cut')).toBeNull()
    // Arguments of a call cut short are as good as a cut text.
    await click(document.querySelector('[data-hit-open="120"]'))
    api.getTranscript.mockResolvedValueOnce({ readable: true, before: null, entries: [
      { at: 120, role: 'assistant', text: '', cut: false, calls: [{ name: 'write', arguments: '{...', cut: true }], tool: null, failed: false, pictures: 0, time: null },
    ] })
    await click(document.querySelector('[data-hit-open="120"]'))
    expect(byTest('transcript-hit-cut')).toBeTruthy()
  })

  it('shows the place asked to be opened last, whichever answer comes first', async () => {
    api.searchTranscript.mockResolvedValue({ readable: true, total: 2, whole: true, hits: [
      { at: 120, role: 'assistant', tool: null, excerpt: 'later beans', time: null },
      { at: 0, role: 'user', tool: null, excerpt: 'first beans', time: null },
    ] })
    await mount(TranscriptPane, { sessionId: 's1' })
    await type('transcript-query', 'beans')
    await click(byTest('transcript-search'))
    let late: (value: unknown) => void = () => {}
    api.getTranscript.mockReturnValueOnce(new Promise(resolve => { late = resolve }))
    api.getTranscript.mockResolvedValueOnce({ readable: true, before: null, entries: [
      { at: 0, role: 'user', text: 'the first beans, whole', cut: false, calls: [], tool: null, failed: false, pictures: 0, time: null },
    ] })
    await click(document.querySelector('[data-hit-open="120"]'))
    await click(document.querySelector('[data-hit-open="0"]'))
    late({ readable: true, before: null, entries: [
      { at: 120, role: 'assistant', text: 'the later beans, whole', cut: false, calls: [], tool: null, failed: false, pictures: 0, time: null },
    ] })
    await flush()
    expect(document.querySelector('[data-hit="0"]')?.textContent).toContain('the first beans, whole')
    expect(document.querySelector('[data-hit="120"]')?.textContent).not.toContain('the later beans, whole')
    // Asked to be opened, and searched anew before the answer came: the late answer opens nothing,
    // and the place is not shown as being opened any more.
    let older: (value: unknown) => void = () => {}
    api.getTranscript.mockReturnValueOnce(new Promise(resolve => { older = resolve }))
    await click(document.querySelector('[data-hit-open="120"]'))
    await click(byTest('transcript-search'))
    expect(document.querySelector('[data-hit-open="120"]')?.classList.contains('is-loading')).toBe(false)
    older({ readable: true, before: null, entries: [
      { at: 120, role: 'assistant', text: 'the later beans, whole', cut: false, calls: [], tool: null, failed: false, pictures: 0, time: null },
    ] })
    await flush()
    expect(document.querySelector('[data-hit="120"]')?.textContent).not.toContain('the later beans, whole')
    // Asked to be opened, then the search was left and done anew: the late answer opens nothing.
    let stale: (value: unknown) => void = () => {}
    api.getTranscript.mockReturnValueOnce(new Promise(resolve => { stale = resolve }))
    await click(document.querySelector('[data-hit-open="120"]'))
    await click(byTest('transcript-search-end'))
    expect(byTest('transcript-latest')?.classList.contains('is-loading')).toBe(false)
    await type('transcript-query', 'beans')
    await click(byTest('transcript-search'))
    stale({ readable: true, before: null, entries: [
      { at: 120, role: 'assistant', text: 'the later beans, whole', cut: false, calls: [], tool: null, failed: false, pictures: 0, time: null },
    ] })
    await flush()
    expect(document.querySelector('[data-hit="120"]')?.textContent).not.toContain('the later beans, whole')
  })

  it('leaves no place of the conversation shown as being opened once the search is left', async () => {
    api.getTranscript.mockResolvedValue({ readable: true, before: null, entries: [
      { at: 120, role: 'tool_result', text: 'a long result', cut: true, calls: [], tool: 'read', failed: false, pictures: 0, time: null },
    ] })
    api.searchTranscript.mockResolvedValue({ readable: true, total: 1, whole: true, hits: [
      { at: 120, role: 'tool_result', tool: 'read', excerpt: 'long', time: null },
    ] })
    await mount(TranscriptPane, { sessionId: 's1' })
    await type('transcript-query', 'long')
    await click(byTest('transcript-search'))
    api.getTranscript.mockReturnValueOnce(new Promise(() => {}))
    await click(document.querySelector('[data-hit-open="120"]'))
    await click(byTest('transcript-search-end'))
    // Back in the conversation: the same place is not being opened.
    expect(document.querySelector('[data-whole="120"]')?.classList.contains('is-loading')).toBe(false)
  })

  it('says when nothing was found, and a search of the familiar left is not shown for the next', async () => {
    api.searchTranscript.mockResolvedValueOnce({ readable: true, total: 0, whole: true, hits: [] })
    const { state } = await mount(TranscriptPane, { sessionId: 's1' })
    await type('transcript-query', 'cucumbers')
    await click(byTest('transcript-search'))
    expect(byTest('transcript-found')?.textContent?.trim()).toBe(words.transcript.foundNone)
    let answer: (value: unknown) => void = () => {}
    api.searchTranscript.mockReturnValueOnce(new Promise(resolve => { answer = resolve }))
    await type('transcript-query', 'beans')
    await click(byTest('transcript-search'))
    state.props = { sessionId: 's2' }
    await flush()
    answer({ readable: true, total: 1, whole: true, hits: [{ at: 0, role: 'user', tool: null, excerpt: 'beans', time: null }] })
    await flush()
    expect(byTest('transcript-found')).toBeNull()
  })
})

describe('a familiar of a project that was archived since', () => {
  beforeEach(() => {
    api.readRules.mockResolvedValue({ text: '' })
    api.getProjectBoard.mockResolvedValue({ revision: 'r', projects: [], loose: [] })
    api.getTranscript.mockResolvedValue({ readable: true, before: null, entries: [] })
    api.listWorktrees.mockResolvedValue({ worktrees: [] })
  })

  it('is said to be of that project, which is a click away; nothing is said of a project at work', async () => {
    api.listProjects.mockResolvedValue({ projects: [
      project({ name: 'Moving list', archive_year: '2025', directory: 'moving-list-1', archived_at: 1 }),
      project({ name: 'Moving list', archive_year: '2026', directory: 'moving-list', archived_at: 2 }),
    ] })
    route.query = { project: 'Moving list', familiar: 's7' }
    await mount(FamiliarSpace)
    expect(byTest('familiar-archived')?.textContent).toContain('"Moving list" (archived in 2026)')
    // The scope all familiars share is not shown as the one chosen.
    expect(document.querySelector('[data-scope=""]')?.classList.contains('on')).toBe(false)
    await click(byTest('familiar-archived-open'))
    expect(route.query).toEqual({ project: 'moving-list', year: '2026' })
    expect(byTest('familiar-archived')).toBeNull()
    cleanup?.()
    api.listProjects.mockResolvedValue({ projects: [project()] })
    route.query = { project: 'App', familiar: 's1' }
    await mount(FamiliarSpace)
    expect(byTest('familiar-archived')).toBeNull()
  })

  it('a project that is busy for what waits in its worktrees says so when its folder is to be changed', async () => {
    api.listProjects.mockResolvedValue({ projects: [project()] })
    api.setProjectWorkdir.mockRejectedValue(refusal('project_busy', 409, { reason: 'tree_not_landed' }))
    route.query = { project: 'App' }
    await mount(FamiliarSpace)
    await click(byTest('workdir-change'))
    await type('workdir-path', 'D:/elsewhere')
    await click(byTest('workdir-save'))
    expect(byTest('workdir-error')?.textContent).toContain(words.errors.project_busy_tree_not_landed)
    // Any other reason: the general words.
    api.setProjectWorkdir.mockRejectedValue(refusal('project_busy', 409, { reason: 'at_work' }))
    await click(byTest('workdir-save'))
    expect(byTest('workdir-error')?.textContent).toContain(words.errors.project_busy)
  })
})


describe('what is asked of opening another beside the one chosen, busy with something else', () => {
  const busy = (over: Partial<BoardCard> = {}) =>
    card({ state: 'working', commission: { id: 'c1', title: 'Add an export', status: 'working', started_at: 0 }, ...over })
  const beside = (over: Partial<BoardAsk['detail']> = {}): BoardAsk => ({
    id: 'q9', kind: 'permission', category: 'open_beside', options: ['always', 'session', 'once', 'deny'],
    detail: {
      tool: 'beside', title: 'Write the newsletter', preset: 'general', tree: true, member: 'App/general-2', project: 'App',
      beside: 'App', beside_session: 's1', at_hand: 'Add an export', ...over,
    },
  })
  const row = (ask: BoardAsk = beside()): CommissionRow => ({
    id: 'c9', title: 'Write the newsletter', status: 'waiting_user', reason: 'waiting for the user', result: '', source: 'dispatch',
    route: 'task_agent', project: 'App', lanlan_name: 'Lan', parent_id: null, session_id: null, session: null, runtime: null,
    plugin_id: null, entry_id: null, created_at: 0, started_at: null, ended_at: null, updated_at: 0, usage: { requests: 0, tokens: 0 }, ask,
  })
  const asked = (rows: CommissionRow[] = [row()]) => ({ commissions: rows, more: false })
  const choice = (option: string) => document.querySelector(`[data-testid="beside-ask"] [data-choice="${option}"]`) as HTMLElement | null

  beforeEach(() => {
    api.listWorktrees.mockResolvedValue({ worktrees: [] })
    api.getTemplates.mockResolvedValue({ templates: [] })
    api.getProjectBoard.mockResolvedValue(board([busy()]))
    api.listCommissions.mockResolvedValue(asked())
  })

  it('stands under it, answered with a button, and says why an answer was not taken', async () => {
    await mount(FamiliarsPane, { project: 'App', selectedId: 's1' })
    expect(api.listCommissions).toHaveBeenCalledWith({ status: ['waiting_user'] })
    const asking = document.querySelector('[data-detail="s1"] [data-testid="beside-ask"]')
    expect(asking?.textContent).toContain('App/general-2')
    expect(asking?.textContent).toContain(words.home.states.unborn)
    expect(asking?.textContent).toContain('Add an export')

    api.answerCommission.mockRejectedValueOnce(refusal('not_taken'))
    await click(choice('deny'))
    expect(byTest('beside-error')?.textContent).toContain(words.ask.stale)

    // On its way, its buttons wait; taken, the board and what is asked are read anew, and it is gone.
    let arrive: (value: unknown) => void = () => {}
    api.answerCommission.mockReturnValueOnce(new Promise(done => { arrive = done }))
    await click(choice('once'))
    expect(api.answerCommission).toHaveBeenLastCalledWith('c9', { choice: 'once', text: undefined, question_id: 'q9' })
    expect(choice('deny')?.hasAttribute('disabled')).toBe(true)
    expect(byTest('beside-error')).toBeNull()
    const boards = api.getProjectBoard.mock.calls.length
    api.listCommissions.mockResolvedValue(asked([]))
    arrive({ success: true })
    await flush()
    expect(api.getProjectBoard.mock.calls.length).toBeGreaterThan(boards)
    expect(byTest('beside-ask')).toBeNull()
    expect(document.querySelector('[data-detail="s1"] .besides')).toBeNull()
  })

  it('is not shown with another familiar', async () => {
    api.getProjectBoard.mockResolvedValue(board([busy(), busy({ id: 's3', name: 'App/scout' }), card({ id: 's2', name: 'App/idle' })]))
    const { state } = await mount(FamiliarsPane, { project: 'App', selectedId: 's2' })
    expect(document.querySelector('[data-detail="s2"]')).toBeTruthy()
    expect(byTest('beside-ask')).toBeNull()
    // Another that is at something is chosen: not shown with it either.
    state.props = { project: 'App', selectedId: 's3' }
    await flush()
    expect(document.querySelector('[data-detail="s3"]')).toBeTruthy()
    expect(api.listCommissions).toHaveBeenCalled()
    expect(byTest('beside-ask')).toBeNull()
  })

  it('is not looked for among the loose ones', async () => {
    api.getProjectBoard.mockResolvedValue({ ...board([busy()]), loose: [busy({ id: 'l1', name: 'Sort the photos', kind: 'single' })] })
    await mount(FamiliarsPane, { project: null, selectedId: 'l1' })
    expect(document.querySelector('[data-detail="l1"]')).toBeTruthy()
    expect(api.listCommissions).not.toHaveBeenCalled()
  })

  it('shows what NekoPower asks of a leader for the project above its familiars, whoever is chosen, and answers it', async () => {
    const leader: BoardAsk = { id: 'q7', kind: 'permission', category: 'staffing', options: ['once', 'deny'], detail: {
      tool: 'staff', action: 'leader', title: 'App', project: 'App', reason: 'third_member', by: 'host',
    } }
    // Nobody of the project is at anything: asked all the same, before the thing that brought it up starts.
    api.getProjectBoard.mockResolvedValue(board([card({ id: 's1', name: 'App/one' }), card({ id: 's2', name: 'App/two' })]))
    api.listCommissions.mockResolvedValue(asked([row(leader)]))
    api.answerCommission.mockResolvedValue({ success: true })
    await mount(FamiliarsPane, { project: 'App', selectedId: '' })
    const box = document.querySelector('[data-testid="leader-asks"] [data-testid="beside-ask"]')
    expect(box?.querySelector('.name')?.textContent).toBe(words.home.presets.boss)
    expect(box?.querySelector('strong')?.textContent).toBe(words.ask.beside.heading)
    expect(box?.querySelector('[data-testid="familiar-asked"]')?.textContent).toBe(words.ask.staffing.leader_host.replace('{project}', 'App'))
    expect([...(box?.querySelectorAll('[data-fact]') ?? [])].map(item => item.textContent))
      .toEqual([`${words.ask.facts.why}${words.ask.staffing.reasons.third_member}`])
    // This once or not: nothing allows it for good.
    expect([...(box?.querySelectorAll('[data-choice]') ?? [])].map(item => item.getAttribute('data-choice'))).toEqual(['once', 'deny'])
    await click(choice('once'))
    expect(api.answerCommission).toHaveBeenCalledWith('c9', expect.objectContaining({ choice: 'once', question_id: 'q7' }))
  })
})
