// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, markRaw, nextTick, reactive } from 'vue'
import type { Component } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import words from '@/i18n/power/en-US'
import type { Board, BoardCard, FamiliarResume, ShelvedFamiliar } from '@/api/console'
import NewFamiliarDialog from './home/NewFamiliarDialog.vue'
import FamiliarsPane from './space/FamiliarsPane.vue'
import LibraryPane from './space/LibraryPane.vue'
import ResumePane from './space/ResumePane.vue'

const api = vi.hoisted(() => ({
  getTemplates: vi.fn(), draftFamiliar: vi.fn(), makeFamiliar: vi.fn(), pickDirectory: vi.fn(),
  getProjectBoard: vi.fn(), getFamiliarPullRequest: vi.fn(), writeCard: vi.fn(), changeDuty: vi.fn(), tellCommission: vi.fn(), answerCommission: vi.fn(),
  stopCommission: vi.fn(),
  getTranscript: vi.fn(), getSessionUsage: vi.fn(),
  // Nobody is shelved, and nothing is on record, unless a test says so.
  getLibrary: vi.fn(), getResume: vi.fn(), dismissFamiliar: vi.fn(), recallFamiliar: vi.fn(), listProjects: vi.fn(),
  // No slot of the model panel, and no question at no familiar, unless a test says so.
  getRoleModels: vi.fn(), getRuntimes: vi.fn(), setFamiliarModel: vi.fn(), mergeFamiliar: vi.fn(), listCommissions: vi.fn(),
  consoleErrorCode: (error: unknown) => (error as { response?: { data?: { detail?: { code?: string } } } })?.response?.data?.detail?.code ?? null,
}))
vi.mock('@/api/console', () => api)

const refusal = (code: string, more: Record<string, unknown> = {}, status = 400) =>
  ({ response: { status, data: { detail: { code, ...more } } } })
const card = (over: Partial<BoardCard> = {}): BoardCard => ({
  id: 's1', name: 'Ledger tool', kind: 'project', lanlan_name: 'Lan', runtime: 'builtin', workdir: 'D:/code/ledger-tool',
  preset: 'boss', avatar: 'boss', label: '', description: '', title: 'Keeper of the books', duty: 'Keeps the ledger tool working',
  duty_by: 'user', doing: '', summary: '', state: 'asleep', leader: true, parent: null, model: 'agent-model', commission: null, ...over,
})
const boardOf = (members: BoardCard[], revision = 'r1'): Board => ({
  revision, projects: [{ name: 'Ledger tool', description: '', workdir: null, archived: false, done_today: 0, members }], loose: [],
})

let cleanup: (() => void) | undefined
const NativeMutationObserver = globalThis.MutationObserver
async function flush() { for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick() } }
async function mount(component: Component, props: Record<string, unknown> = {}) {
  const container = document.createElement('div')
  document.body.append(container)
  const state = reactive({ props })
  const app = createApp({ render: () => h(component, state.props) })
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power: words, common: { cancel: 'Cancel', refresh: 'Refresh', retry: 'Retry' } } } }))
  app.mount(container)
  cleanup = () => { app.unmount(); container.remove() }
  await flush()
  return { container, state }
}
const byTest = (id: string) => document.querySelector(`[data-testid="${id}"]`) as HTMLElement | null
const field = (id: string) => document.querySelector([
  `textarea[data-testid="${id}"]`, `input[data-testid="${id}"]`, `[data-testid="${id}"] textarea`, `[data-testid="${id}"] input`,
].join(', ')) as HTMLInputElement
async function click(element: Element | null | undefined) {
  expect(element).toBeTruthy()
  ;(element as HTMLElement).click()
  await flush()
}
async function type(id: string, value: string) {
  const input = field(id)
  expect(input, id).toBeTruthy()
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await flush()
}

beforeEach(() => {
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) { super(callback); markRaw(this) }
  })
  vi.clearAllMocks()
  api.getFamiliarPullRequest.mockResolvedValue({ pull_request: null })
  api.getLibrary.mockResolvedValue({ familiars: [], total: 0 })
  api.getResume.mockResolvedValue(null)
  api.getRuntimes.mockResolvedValue({ default: 'builtin', runtimes: [
    { name: 'builtin', capabilities: { per_session_model: true, native_tools: false } },
    { name: 'dsh', capabilities: { per_session_model: false, native_tools: true } },
    { name: 'third', capabilities: { per_session_model: true, native_tools: false } },
  ] })
  api.listProjects.mockResolvedValue({ projects: [] })
  api.getTemplates.mockResolvedValue({ templates: [
    { name: 'boss', label: '', description: '', avatar: 'boss', source: 'builtin', valid: true, error: '' },
    { name: 'general', label: '', description: '', avatar: 'general', source: 'builtin', valid: true, error: '' },
    { name: 'scout', label: '', description: '', avatar: 'scout', source: 'builtin', valid: true, error: '' },
    { name: 'translator', label: 'Translator', description: '', avatar: 'general', source: 'global', valid: true, error: '' },
    { name: 'broken', label: '', description: '', avatar: 'general', source: 'global', valid: false, error: 'unknown fields' },
  ] })
})
afterEach(() => { cleanup?.(); cleanup = undefined; document.body.innerHTML = ''; vi.useRealTimers(); vi.unstubAllGlobals() })

describe('making a familiar', () => {
  const made = vi.fn()
  const closed = vi.fn()
  const open = () => mount(NewFamiliarDialog, { modelValue: true, onMade: made, 'onUpdate:modelValue': closed })
  beforeEach(() => { made.mockClear(); closed.mockClear() })

  it('fills the form in from a sentence and a folder, and makes it with what the user left in it', async () => {
    api.pickDirectory.mockResolvedValue({ path: 'D:/code/ledger-tool' })
    api.draftFamiliar.mockResolvedValue({ draft: {
      name: 'Ledger tool', title: 'Keeper of the books', preset: 'scout', duty: 'Keeps the ledger tool working',
      description: 'A small bookkeeping program', rules: '- Use Decimal for money.',
    } })
    api.makeFamiliar.mockResolvedValue({ project: { name: 'Ledger tool' }, session_id: 's1' })
    await open()
    expect((byTest('familiar-fill') as HTMLButtonElement).disabled).toBe(true)
    await type('familiar-about', 'looks after my bookkeeping tool')
    await click(byTest('familiar-pick'))
    expect(field('familiar-folder').value).toBe('D:/code/ledger-tool')
    await click(byTest('familiar-fill'))
    expect(api.draftFamiliar).toHaveBeenCalledWith('looks after my bookkeeping tool', 'D:/code/ledger-tool')
    expect(field('familiar-name').value).toBe('Ledger tool')
    expect(field('familiar-rules').value).toBe('- Use Decimal for money.')

    // What was drafted is the user's to change before it is made.
    await type('familiar-title', 'Bookkeeper')
    await click(byTest('familiar-make'))
    expect(api.makeFamiliar).toHaveBeenCalledWith({
      name: 'Ledger tool', title: 'Bookkeeper', preset: 'scout', duty: 'Keeps the ledger tool working',
      description: 'A small bookkeeping program', rules: '- Use Decimal for money.', workdir: 'D:/code/ledger-tool',
    })
    expect(made).toHaveBeenCalledWith('Ledger tool', 's1')
    expect(closed).toHaveBeenCalledWith(false)
  })

  it('can be filled in by hand, and is not sent without a name', async () => {
    api.makeFamiliar.mockResolvedValue({ project: { name: 'Trip' }, session_id: 's2' })
    await open()
    await click(byTest('familiar-make'))
    expect(api.makeFamiliar).not.toHaveBeenCalled()
    expect(byTest('familiar-error')?.textContent).toContain(words.home.nameRequired)
    await type('familiar-name', '  Trip ')
    await click(byTest('familiar-make'))
    expect(api.makeFamiliar).toHaveBeenCalledWith({ name: 'Trip', title: '', preset: 'general', duty: '', description: '', rules: '', workdir: '' })
    expect(api.draftFamiliar).not.toHaveBeenCalled()
  })

  it('says why the form could not be filled in or the familiar not made, and keeps what was typed', async () => {
    api.draftFamiliar.mockRejectedValue(refusal('draft_failed', { reason: 'timeout' }, 502))
    api.makeFamiliar.mockRejectedValue(refusal('name_taken'))
    await open()
    await type('familiar-about', 'looks after my bookkeeping tool')
    await type('familiar-name', 'Ledger tool')
    await click(byTest('familiar-fill'))
    expect(byTest('familiar-error')?.textContent).toContain(words.home.drafts.timeout)
    expect(field('familiar-name').value).toBe('Ledger tool')
    await click(byTest('familiar-make'))
    expect(byTest('familiar-error')?.textContent).toContain(words.errors.name_taken)
    expect(made).not.toHaveBeenCalled()
    expect(closed).not.toHaveBeenCalled()
  })

  it('does not put a draft into a form that was closed and opened again meanwhile', async () => {
    let answer!: (value: unknown) => void
    api.draftFamiliar.mockReturnValue(new Promise(resolve => { answer = resolve }))
    const { state } = await mount(NewFamiliarDialog, { modelValue: true })
    await type('familiar-about', 'looks after the ledger tool')
    await click(byTest('familiar-fill'))
    state.props = { modelValue: false }
    await flush()
    state.props = { modelValue: true }
    await flush()
    await type('familiar-name', 'Travel plans')
    answer({ draft: { name: 'Ledger tool', title: 'Keeper of the books', preset: 'boss', duty: '', description: '', rules: '' } })
    await flush()
    expect(field('familiar-name').value).toBe('Travel plans')
    expect(field('familiar-title').value).toBe('')
  })

  it('keeps the kind that was chosen when the model drafts one that cannot be', async () => {
    api.draftFamiliar.mockResolvedValue({ draft: { name: 'N', title: '', preset: 'broken', duty: '', description: '', rules: '' } })
    api.makeFamiliar.mockResolvedValue({ project: { name: 'N' }, session_id: 's3' })
    await open()
    await type('familiar-about', 'something')
    await click(byTest('familiar-fill'))
    await click(byTest('familiar-make'))
    expect(api.makeFamiliar.mock.calls[0][0].preset).toBe('general')
  })

  it('is a worker until another kind is chosen, and says that a boss only hands the work on', async () => {
    api.draftFamiliar.mockResolvedValue({ draft: { name: 'N', title: '', preset: 'boss', duty: '', description: '', rules: '' } })
    await open()
    expect(byTest('familiar-preset')?.textContent).toContain(words.home.presets.general)
    expect(byTest('familiar-boss-hint')).toBeNull()
    await type('familiar-about', 'something')
    await click(byTest('familiar-fill'))
    expect(byTest('familiar-boss-hint')?.textContent).toBe(words.home.bossHint)
  })

  it('offers a worker when the kinds cannot be read', async () => {
    api.getTemplates.mockRejectedValue(new Error('down'))
    api.makeFamiliar.mockResolvedValue({ project: { name: 'N' }, session_id: 's4' })
    await open()
    expect(byTest('familiar-preset')?.textContent).toContain(words.home.presets.general)
    await type('familiar-name', 'N')
    await click(byTest('familiar-make'))
    expect(api.makeFamiliar.mock.calls[0][0].preset).toBe('general')
  })
})

describe('a familiar up close', () => {
  it('keeps the latest GitHub PR visible after delivery and refreshes its state', async () => {
    const url = 'https://github.com/org/repo/pull/42'
    const delivered = { url, number: 42, state: 'open', checks: 'checksFailed', review: 'changesRequested' }
    api.getProjectBoard.mockResolvedValue(boardOf([card(), card({ id: 's2' })]))
    api.getFamiliarPullRequest
      .mockResolvedValueOnce({ pull_request: delivered })
      .mockResolvedValueOnce({ pull_request: { ...delivered, state: 'merged', checks: null, review: null } })
    const { state } = await mount(FamiliarsPane, { project: 'Ledger tool', selectedId: 's1' })
    const panel = byTest('familiar-pull-request')
    expect(panel?.querySelector('a')?.getAttribute('href')).toBe(url)
    expect(panel?.textContent).toContain(words.trees.pullRequest.checksFailed)
    expect(panel?.textContent).toContain(words.trees.pullRequest.changesRequested)
    await click(panel?.querySelector('button'))
    expect(panel?.textContent).toContain(words.trees.pullRequest.merged)
    state.props = { project: 'Ledger tool', selectedId: 's2' }
    await flush()
    expect(api.getFamiliarPullRequest).toHaveBeenLastCalledWith('s2')
    expect(byTest('familiar-pull-request')).toBeNull()
  })

  it('loads and refreshes the GitHub PR for a familiar off the board', async () => {
    const url = 'https://github.com/org/repo/pull/76'
    const delivered = { url, number: 76, state: 'draft', checks: null, review: null }
    api.getProjectBoard.mockResolvedValue(boardOf([card()]))
    api.getTranscript.mockResolvedValue({ readable: true, before: null, entries: [] })
    api.getFamiliarPullRequest
      .mockResolvedValueOnce({ pull_request: delivered })
      .mockResolvedValueOnce({ pull_request: { ...delivered, state: 'open' } })
    await mount(FamiliarsPane, { project: 'Ledger tool', selectedId: 's7' })
    const panel = byTest('familiar-past')?.querySelector('[data-testid="familiar-pull-request"]')
    expect(panel?.querySelector('a')?.getAttribute('href')).toBe(url)
    expect(panel?.textContent).toContain(words.trees.pullRequest.draft)
    await click(panel?.querySelector('button'))
    expect(api.getFamiliarPullRequest.mock.calls).toEqual([['s7'], ['s7']])
    expect(panel?.textContent).toContain(words.trees.pullRequest.open)
  })

  it.each([
    ['s1', { url: 'https://github.com/org/repo/pull/76', number: 76, state: 'draft', checks: null, review: null }],
    ['s7', null],
  ] as const)('allows retry after the initial PR query fails for %s', async (sessionId, delivered) => {
    api.getProjectBoard.mockResolvedValue(boardOf([card()]))
    api.getTranscript.mockResolvedValue({ readable: true, before: null, entries: [] })
    api.getFamiliarPullRequest.mockRejectedValueOnce(refusal('server_error', {}, 500))
      .mockResolvedValueOnce({ pull_request: delivered })
    await mount(FamiliarsPane, { project: 'Ledger tool', selectedId: sessionId })
    const panel = byTest('familiar-pull-request')
    expect(panel?.textContent).toContain(words.trees.pullRequest.unavailable)
    expect(panel?.querySelector('a')).toBeNull()
    expect(panel?.querySelector('button')?.textContent).toContain('Retry')
    await click(panel?.querySelector('button'))
    expect(api.getFamiliarPullRequest.mock.calls).toEqual([[sessionId], [sessionId]])
    expect(byTest('familiar-pull-request')?.querySelector('a')?.getAttribute('href') ?? null).toBe(delivered?.url ?? null)
    if (!delivered) expect(byTest('familiar-pull-request')).toBeNull()
  })

  const selected = vi.fn()
  const show = (members: BoardCard[], selectedId = 's1') => {
    api.getProjectBoard.mockResolvedValue(boardOf(members))
    return mount(FamiliarsPane, { project: 'Ledger tool', selectedId, onSelect: selected })
  }
  beforeEach(() => selected.mockClear())

  it('lists the familiars of the project and tells which one was chosen', async () => {
    const { container } = await show([card(), card({ id: 's2', name: 'Look it up', kind: 'child', preset: 'scout', leader: false, parent: 's1', title: '' })], '')
    expect(api.getProjectBoard).toHaveBeenCalledWith('Ledger tool', undefined)
    expect([...container.querySelectorAll('[data-familiar]')].map(item => item.getAttribute('data-familiar'))).toEqual(['s1', 's2'])
    expect(container.textContent).toContain(words.space.familiars.pick)
    await click(container.querySelector('[data-familiar="s2"]'))
    expect(selected).toHaveBeenCalledWith('s2')
  })

  it('shows what it has in hand, takes a sentence while it works, and stops it when asked', async () => {
    const working = card({ state: 'working', doing: 'Changed export.py', commission: { id: 'c1', title: 'Add an Excel export', status: 'working', started_at: 0 } })
    const { container } = await show([working])
    expect(container.querySelector('[data-detail="s1"]')?.textContent).toContain('Add an Excel export')
    // The runtime is named in the user's words, not by its key.
    expect(container.querySelector('[data-detail="s1"]')?.textContent).toContain(words.space.familiars.builtinRuntime)
    expect(container.querySelector('[data-detail="s1"]')?.textContent).not.toContain('builtin')
    expect(byTest('familiar-ask')).toBeNull()

    api.tellCommission.mockResolvedValue({ success: true })
    await type('familiar-say', 'use openpyxl')
    await click(byTest('familiar-send'))
    expect(api.tellCommission).toHaveBeenCalledWith('c1', 'use openpyxl')
    expect(byTest('familiar-note')?.textContent).toBe(words.space.familiars.sent)
    expect(field('familiar-say').value).toBe('')

    api.stopCommission.mockResolvedValue({ status: 'cancelled' })
    api.getProjectBoard.mockResolvedValue(boardOf([card({ state: 'idle' })], 'r2'))
    await click(byTest('familiar-stop'))
    await click(byTest('familiar-stop-confirm'))
    expect(api.stopCommission).toHaveBeenCalledWith('c1')
    // Shown as the service has it afterwards: nothing in hand.
    expect(byTest('familiar-idle')).toBeTruthy()
    expect(byTest('familiar-say')).toBeNull()
  })

  it('keeps what was typed and says why when a sentence was not taken', async () => {
    const working = card({ state: 'working', commission: { id: 'c1', title: 'Add an Excel export', status: 'working', started_at: 0 } })
    await show([working])
    api.tellCommission.mockRejectedValue(refusal('not_taken', {}, 409))
    await type('familiar-say', 'still there?')
    await click(byTest('familiar-send'))
    expect(byTest('familiars-error')?.textContent).toContain(words.errors.not_taken)
    expect(field('familiar-say').value).toBe('still there?')
  })

  it('passes a sentence on once however often Enter is pressed while it is on its way', async () => {
    const working = card({ state: 'working', commission: { id: 'c1', title: 'Add an Excel export', status: 'working', started_at: 0 } })
    await show([working])
    api.tellCommission.mockReturnValue(new Promise(() => {}))
    await type('familiar-say', 'use openpyxl')
    field('familiar-say').dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true }))
    field('familiar-say').dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true }))
    await flush()
    expect(api.tellCommission).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['isComposing', { key: 'Process', keyCode: 229, isComposing: true }],
    ['keyCode 229 alone', { key: 'Enter', keyCode: 229 }],
  ])('does not pass a sentence on at the Enter that picks a word of an input method (%s)', async (_name, picking) => {
    const working = card({ state: 'working', commission: { id: 'c1', title: 'Add an Excel export', status: 'working', started_at: 0 } })
    await show([working])
    api.tellCommission.mockResolvedValue({ success: true })
    await type('familiar-say', '用 openpyxl')
    // Only the way down says a word is being picked; let go, it is an Enter like any other.
    field('familiar-say').dispatchEvent(new KeyboardEvent('keydown', { ...picking, bubbles: true }))
    field('familiar-say').dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', keyCode: 13, bubbles: true }))
    await flush()
    expect(api.tellCommission).not.toHaveBeenCalled()
    expect(field('familiar-say').value).toBe('用 openpyxl')
    // Enter once more, with no word left to pick: now it is passed on.
    field('familiar-say').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true }))
    field('familiar-say').dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', keyCode: 13, bubbles: true }))
    await flush()
    expect(api.tellCommission).toHaveBeenCalledTimes(1)
    expect(api.tellCommission).toHaveBeenCalledWith('c1', '用 openpyxl')
  })

  it('shows a question with its choices and answers it by the one that was pressed', async () => {
    const asking = card({ state: 'waiting_user', commission: { id: 'c1', title: 'Add an Excel export', status: 'waiting_user', started_at: 0, ask: {
      id: 'q1', kind: 'permission', category: 'run_command', detail: { tool: 'bash', command: 'pip install openpyxl' }, options: ['always', 'session', 'once', 'deny'],
    } } })
    await show([asking])
    const shown = byTest('familiar-ask')?.textContent ?? ''
    expect(shown).toContain('pip install openpyxl')
    expect(shown).toContain(words.space.familiars.choices.session)
    // It is waiting, not working: there is nothing to pass a sentence to.
    expect(byTest('familiar-say')).toBeNull()
    api.answerCommission.mockResolvedValue({ success: true })
    await click(byTest('familiar-ask')?.querySelector('[data-choice="once"]'))
    expect(api.answerCommission).toHaveBeenCalledWith('c1', { choice: 'once', text: undefined, question_id: 'q1' })
  })

  it('says that a sentence added to an answer was not taken with the familiar that was answered, and no other', async () => {
    const ask = { id: 'q1', kind: 'permission', category: 'run_command', detail: { command: 'pip install openpyxl' }, options: ['once', 'deny'] }
    const waits = card({ state: 'waiting_user', commission: { id: 'c1', title: 'Add an Excel export', status: 'waiting_user', started_at: 0, ask } })
    const other = card({ id: 's2', name: 'Look it up', kind: 'child', preset: 'scout', leader: false, parent: 's1', title: '' })
    const { state } = await show([waits, other])
    let taken = (_: unknown) => {}
    api.answerCommission.mockReturnValue(new Promise(resolve => { taken = resolve }))
    await click(byTest('familiar-ask')?.querySelector('[data-choice="deny"]'))
    // Another familiar is chosen before the answer is back.
    state.props = { ...state.props, selectedId: 's2' }
    await flush()
    api.getProjectBoard.mockResolvedValue(boardOf([card({ state: 'working', commission: { id: 'c1', title: 'Add an Excel export', status: 'working', started_at: 0 } }), other], 'r2'))
    taken({ success: true, note_taken: false })
    await flush()
    expect(byTest('familiar-answer-note')).toBeNull()
    // Back with the one that was answered: said there, in whichever view.
    state.props = { ...state.props, selectedId: 's1' }
    await flush()
    expect(byTest('familiar-answer-note')?.textContent).toBe(words.ask.noteLost)
  })

  it('answers a question put in words with what the user typed', async () => {
    const asking = card({ state: 'waiting_user', commission: { id: 'c1', title: 'Book the train', status: 'waiting_user', started_at: 0, ask: { id: 'q2', question: 'Which day?' } } })
    await show([asking])
    expect(byTest('familiar-ask')?.textContent).toContain('Which day?')
    expect((byTest('familiar-answer') as HTMLButtonElement).disabled).toBe(true)
    api.answerCommission.mockResolvedValue({ success: true })
    await type('familiar-reply', ' Friday ')
    await click(byTest('familiar-answer'))
    expect(api.answerCommission).toHaveBeenCalledWith('c1', { text: 'Friday', question_id: 'q2' })
  })

  it('shows each of the questions it put with what it offers', async () => {
    const questions = [
      { id: 'a', question: 'Which day?', options: [{ label: 'Friday' }, { label: 'Saturday' }] },
      { id: 'b', question: 'Window seat?' },
    ]
    const asking = card({ state: 'waiting_user', commission: { id: 'c1', title: 'Book the train', status: 'waiting_user', started_at: 0, ask: { id: 'q3', kind: 'questions', questions } } })
    const { container } = await show([asking])
    const lines = [...container.querySelectorAll('[data-testid="familiar-asked"]')].map(line => line.textContent)
    expect(lines).toEqual(['1. Which day?', '2. Window seat?'])
    // What it offers is there to press, said once: not printed into the question as well.
    expect([...container.querySelectorAll('[data-option]')].map(option => option.getAttribute('data-option'))).toEqual(['Friday', 'Saturday'])
    // And it can be answered in words, like a question that is one.
    expect(byTest('familiar-reply')).toBeTruthy()
  })

  it('shows what was said in it and what it used when asked, and reads what it used anew as it uses more', async () => {
    vi.useFakeTimers()
    const working = (tokens: number) => card({
      state: 'working', usage: { requests: 3, tokens }, context_tokens: 900,
      commission: { id: 'c1', title: 'Add an Excel export', status: 'working', started_at: 0 },
    })
    api.getTranscript.mockResolvedValue({ readable: true, before: null, entries: [
      { at: 0, role: 'user', text: 'add an export', cut: false, calls: [], tool: null, failed: false, pictures: 0, time: null },
    ] })
    api.getSessionUsage.mockResolvedValue({
      session: { requests: 3, input: 100, output: 20, cache_read: 0, cache_write: 0, tokens: 120, context_tokens: 900 },
      window: null, commission: null,
    })
    await show([working(120)])
    // What it has in hand at first; neither of the other two was read for nothing.
    expect(byTest('familiar-summary')).toBeTruthy()
    expect(api.getTranscript).not.toHaveBeenCalled()
    expect(api.getSessionUsage).not.toHaveBeenCalled()
    await click(document.querySelector('[data-view="talk"]'))
    expect(api.getTranscript).toHaveBeenCalledWith('s1', { before: null })
    expect(byTest('transcript-pane')?.textContent).toContain('add an export')
    expect(byTest('familiar-summary')).toBeNull()
    await click(document.querySelector('[data-view="usage"]'))
    expect(api.getSessionUsage).toHaveBeenCalledTimes(1)

    // The board says it used more, the same thing still in hand: read again. Nothing new on it: not read again.
    api.getProjectBoard.mockResolvedValue(boardOf([working(120)], 'r2'))
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    expect(api.getSessionUsage).toHaveBeenCalledTimes(1)
    api.getProjectBoard.mockResolvedValue(boardOf([working(4_300)], 'r3'))
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    expect(api.getSessionUsage).toHaveBeenCalledTimes(2)
  })

  it('shows what was said in one that is not on the board any more, and what it used, by its session', async () => {
    api.getTranscript.mockResolvedValue({ readable: true, before: null, entries: [
      { at: 0, role: 'user', text: 'sort the photos', cut: false, calls: [], tool: null, failed: false, pictures: 0, time: null },
    ] })
    api.getSessionUsage.mockResolvedValue({
      session: { requests: 3, input: 100, output: 20, cache_read: 0, cache_write: 0, tokens: 120, context_tokens: 900 },
      window: null, commission: null,
    })
    // The address names a session whose work was over days ago: the board has no card of it.
    await show([card()], 'long-ago')
    expect(byTest('familiar-past')?.textContent).toContain(words.space.familiars.notOnBoard)
    expect(api.getTranscript).toHaveBeenCalledWith('long-ago', { before: null })
    expect(byTest('transcript-pane')?.textContent).toContain('sort the photos')
    // Nobody is asked to pick one: one was picked, by the address.
    expect(document.body.textContent).not.toContain(words.space.familiars.pick)
    await click(document.querySelector('[data-testid="familiar-past"] [data-view="usage"]'))
    expect(api.getSessionUsage).toHaveBeenCalledWith('long-ago')
    expect(byTest('usage-pane')).toBeTruthy()
    cleanup?.()
    // None named, or one that is on the board: nothing of the kind.
    await show([card()], '')
    expect(byTest('familiar-past')).toBeNull()
    expect(document.body.textContent).toContain(words.space.familiars.pick)
    cleanup?.()
    await show([card()])
    expect(byTest('familiar-past')).toBeNull()
  })

  it('does not say that a familiar is off the board when the board was not read, or is not the one that is meant', async () => {
    api.getTranscript.mockResolvedValue({ readable: true, before: null, entries: [] })
    // The board could not be read: nobody is on it, and nothing follows from that.
    api.getProjectBoard.mockRejectedValue(refusal('agent_unreachable', {}, 503))
    await mount(FamiliarsPane, { project: 'Ledger tool', selectedId: 's1', onSelect: selected })
    expect(byTest('familiars-error')).toBeTruthy()
    expect(byTest('familiar-past')).toBeNull()
    expect(api.getTranscript).not.toHaveBeenCalled()
    cleanup?.()
    // Whoever shows it does not know yet which project is meant: the board read meanwhile is
    // another's. Known, and the familiar is not on that one either: then it is said.
    api.getProjectBoard.mockResolvedValue(boardOf([]))
    const { state } = await mount(FamiliarsPane, { project: null, selectedId: 's1', settled: false, onSelect: selected })
    expect(byTest('familiar-past')).toBeNull()
    expect(api.getTranscript).not.toHaveBeenCalled()
    // Nor that nobody ever worked here, of a place that is not the one meant, with one named.
    expect(document.querySelector('.el-empty')).toBeNull()
    state.props = { project: 'Ledger tool', selectedId: 's1', settled: true, onSelect: selected }
    await flush()
    expect(byTest('familiar-past')).toBeTruthy()
    expect(api.getTranscript).toHaveBeenCalledWith('s1', { before: null })
  })

  it('opens another one that is off the board on what was said in it, whatever was looked at of the one before', async () => {
    api.getTranscript.mockResolvedValue({ readable: true, before: null, entries: [] })
    api.getSessionUsage.mockResolvedValue({
      session: { requests: 3, input: 100, output: 20, cache_read: 0, cache_write: 0, tokens: 120, context_tokens: 900 }, window: null, commission: null,
    })
    const { state } = await show([card()], 'long-ago')
    await click(document.querySelector('[data-testid="familiar-past"] [data-view="usage"]'))
    expect(byTest('usage-pane')).toBeTruthy()
    state.props = { ...state.props, selectedId: 'longer-ago' }
    await flush()
    expect(byTest('transcript-pane')).toBeTruthy()
    expect(byTest('usage-pane')).toBeNull()
  })

  it('shows the whole command it asks about, and says when its model is not the one that was set', async () => {
    const long = `npm run build ${'--flag '.repeat(200)}&& echo done`
    const asking = card({
      state: 'waiting_user', model_fallback: 'slot_not_found',
      commission: { id: 'c1', title: 'Build it', status: 'waiting_user', started_at: 0, ask: {
        id: 'q1', kind: 'permission', category: 'run_command', detail: { tool: 'bash', command: long, cwd: 'D:/code' }, options: ['once', 'deny'],
      } },
    })
    await show([asking])
    expect(byTest('ask-whole')?.textContent).toBe(long)
    expect(byTest('familiar-fallback')?.textContent).toBe(words.roles.fellBack)
    cleanup?.()
    await show([card()])
    expect(byTest('familiar-fallback')).toBeNull()
    expect(byTest('ask-whole')).toBeNull()
  })

  it('writes only the lines of the card that were changed', async () => {
    await show([card({ summary: 'Set up.' })])
    expect(byTest('familiar-summary')?.textContent).toBe('Set up.')
    api.writeCard.mockResolvedValue({ written: ['title'] })
    await click(byTest('card-edit'))
    expect(field('card-duty').value).toBe('Keeps the ledger tool working')
    await type('card-title', 'Bookkeeper')
    await click(byTest('card-save'))
    expect(api.writeCard).toHaveBeenCalledWith('s1', { title: 'Bookkeeper' })
    // Nothing changed: nothing is sent.
    await click(byTest('card-edit'))
    await click(byTest('card-save'))
    expect(api.writeCard).toHaveBeenCalledTimes(1)
  })

  it('makes a member another kind, says what that lets it do, and leaves a leader as it is', async () => {
    const kind = (name: string, changes_files: boolean, needs_builtin: boolean) =>
      ({ name, label: '', description: '', avatar: name, source: 'builtin', valid: true, error: '', changes_files, needs_builtin })
    api.getTemplates.mockResolvedValue({ templates: [
      kind('boss', false, true), kind('general', true, false), kind('scout', false, true),
      { ...kind('translator', true, false), label: 'Translator', source: 'project' },
      { ...kind('broken', true, false), valid: false, error: 'bad' },
    ] })
    const member = card({ kind: 'line', preset: 'scout', avatar: 'scout', leader: false, runtime: 'dsh' })
    await show([member])
    await click(byTest('card-edit'))
    expect(api.getTemplates).toHaveBeenCalledWith('Ledger tool')
    // Not the leader's, and none that cannot be used.
    const offered = () => [...document.querySelectorAll('.card-preset-options .el-select-dropdown__item')]
    expect(offered().map(item => item.textContent?.trim())).toEqual([words.home.presets.general, words.home.presets.scout, 'Translator'])
    expect(byTest('card-preset-widens')).toBeNull()
    // Nothing chosen: nothing is changed.
    await click(byTest('card-save'))
    expect(api.changeDuty).not.toHaveBeenCalled()

    await click(byTest('card-edit'))
    await click(offered().find(item => item.textContent?.trim() === words.home.presets.general))
    // From one that only reads to one that changes files: said before it is saved.
    expect(byTest('card-preset-widens')?.textContent).toBe(words.space.familiars.presetWidens)
    expect(byTest('card-preset-on-word')).toBeNull()
    api.changeDuty.mockRejectedValueOnce(refusal('tree_not_landed', {}, 409))
    await click(byTest('card-save'))
    expect(api.changeDuty).toHaveBeenCalledWith('s1', 'general')
    // Not taken: the editor stays open, and why is said in it.
    expect(byTest('card-error')?.textContent).toContain(words.errors.tree_not_landed)
    api.changeDuty.mockResolvedValue({ session_id: 's1', preset: 'general', was: 'scout', seat: '', changed: true, widened: true, at_work: false })
    await click(byTest('card-save'))
    expect(api.changeDuty).toHaveBeenCalledTimes(2)
    expect(byTest('card-error')).toBeNull()
    expect(api.writeCard).not.toHaveBeenCalled()
    cleanup?.()

    // Made another kind since it last started work: said with it, by the names of both kinds.
    await show([card({ kind: 'line', preset: 'scout', preset_was: 'general', leader: false, runtime: 'dsh' })])
    expect(byTest('familiar-kind-pending')?.textContent).toContain(
      words.space.familiars.presetPending.replace('{now}', words.home.presets.scout).replace('{was}', words.home.presets.general))
    cleanup?.()

    // Begun in a runtime with tools of its own, and to be a kind that withholds tools: it stays there, and that is
    // said. By what the runtime can do, not by its name: one no longer known has tools the host cannot take away.
    for (const [runtime, said] of [['dsh', true], ['third', false], ['gone', true], ['builtin', false], [null, false]] as const) {
      await show([card({ kind: 'single', preset: 'general', leader: false, runtime })])
      await click(byTest('card-edit'))
      await click(offered().find(item => item.textContent?.trim() === words.home.presets.scout))
      expect(byTest('card-preset-on-word')?.textContent ?? null).toBe(
        said ? words.space.familiars.presetOnWord.replaceAll('{runtime}', String(runtime)) : null)
      expect(byTest('card-preset-widens')).toBeNull()
      cleanup?.()
    }

    // A leader, a copy and one another familiar started are no kind the user changes here.
    api.getTemplates.mockClear()
    await show([card()])
    expect(byTest('familiar-kind-pending')).toBeNull()
    await click(byTest('card-edit'))
    expect(byTest('card-preset')).toBeNull()
    expect(api.getTemplates).not.toHaveBeenCalled()
  })

  it('warns of a kind that changes files also when the kind it has cannot be read', async () => {
    const kind = (name: string, changes_files: boolean | null, valid = true) =>
      ({ name, label: '', description: '', avatar: name, source: 'builtin', valid, error: valid ? '' : 'bad', changes_files, needs_builtin: false })
    api.getTemplates.mockResolvedValue({ templates: [kind('general', true), kind('scout', false), kind('broken', null, false)] })
    const offered = () => [...document.querySelectorAll('.card-preset-options .el-select-dropdown__item')]
    // Its template is wrong, or is not there at all: nothing says it changes files as it stands.
    for (const preset of ['broken', 'gone']) {
      await show([card({ kind: 'line', preset, leader: false })])
      await click(byTest('card-edit'))
      await click(offered().filter(item => item.textContent?.trim() === words.home.presets.general).at(-1))
      expect(byTest('card-preset-widens')?.textContent, preset).toBe(words.space.familiars.presetWidens)
      // To one that changes none there is nothing to warn of.
      await click(offered().filter(item => item.textContent?.trim() === words.home.presets.scout).at(-1))
      expect(byTest('card-preset-widens'), preset).toBeNull()
      cleanup?.()
    }
  })

  it('offers and says nothing by the kinds read for another editor while its own are read', async () => {
    const kind = (name: string, changes_files: boolean) =>
      ({ name, label: '', description: '', avatar: name, source: 'builtin', valid: true, error: '', changes_files, needs_builtin: false })
    const offered = () => [...new Set([...document.querySelectorAll('.card-preset-options .el-select-dropdown__item')].map(item => item.textContent?.trim()))]
    const select = () => byTest('card-preset')?.querySelector('input') as HTMLInputElement | null
    // Read for one familiar: here its kind changes files.
    api.getTemplates.mockResolvedValueOnce({ templates: [kind('general', true), kind('scout', true), kind('planner', false)] })
    const { state } = await show([
      card({ kind: 'line', preset: 'planner', leader: false }),
      card({ id: 's2', name: 'Other', kind: 'line', preset: 'scout', leader: false }),
    ])
    await click(byTest('card-edit'))
    expect(select()?.disabled).toBe(false)

    // The editor of another, whose kinds are still being read: not the list that was read before.
    let read!: (value: unknown) => void
    api.getTemplates.mockReturnValueOnce(new Promise(resolve => { read = resolve }))
    state.props = { ...state.props, selectedId: 's2' }
    await flush()
    await click(byTest('card-edit'))
    expect(select()?.disabled).toBe(true)
    expect(offered().filter(Boolean)).toEqual([words.home.presets.scout])
    // Read: chosen from, and what a kind can do is told by this list (here the kind it has changes none).
    read({ templates: [kind('general', true), kind('scout', false)] })
    await flush()
    await flush()
    expect(select()?.disabled).toBe(false)
    await click([...document.querySelectorAll('.card-preset-options .el-select-dropdown__item')]
      .filter(item => item.textContent?.trim() === words.home.presets.general).at(-1))
    expect(byTest('card-preset-widens')?.textContent).toBe(words.space.familiars.presetWidens)
  })

  it('keeps the kinds read for this opening of the editor when an earlier reading for the same familiar fails late', async () => {
    const kind = (name: string, changes_files: boolean) =>
      ({ name, label: '', description: '', avatar: name, source: 'builtin', valid: true, error: '', changes_files, needs_builtin: false })
    let fail!: (reason: unknown) => void
    api.getTemplates.mockReturnValueOnce(new Promise((_resolve, reject) => { fail = reject }))
    api.getTemplates.mockResolvedValueOnce({ templates: [kind('general', true), kind('scout', false)] })
    await show([card({ kind: 'line', preset: 'scout', leader: false })])
    // Opened, closed and opened again while the first reading is still on its way.
    await click(byTest('card-edit'))
    await click([...document.querySelectorAll('.el-dialog__footer button')].find(button => button.textContent?.trim() === 'Cancel'))
    await click(byTest('card-edit'))
    await flush()
    const offered = () => [...new Set([...document.querySelectorAll('.card-preset-options .el-select-dropdown__item')].map(item => item.textContent?.trim()))].filter(Boolean)
    expect(offered()).toEqual([words.home.presets.general, words.home.presets.scout])
    // The first reading fails now: it is not this opening's, and takes nothing of it away.
    fail(new Error('gone'))
    await flush()
    await flush()
    expect(offered()).toEqual([words.home.presets.general, words.home.presets.scout])
    expect((byTest('card-preset')?.querySelector('input') as HTMLInputElement | null)?.disabled).toBe(false)
  })

  it('a save that is under way sends what it was started with, not what another editor holds by then', async () => {
    const kind = (name: string, changes_files: boolean) =>
      ({ name, label: '', description: '', avatar: name, source: 'builtin', valid: true, error: '', changes_files, needs_builtin: false })
    api.getTemplates.mockResolvedValue({ templates: [kind('general', true), kind('scout', false), kind('planner', false)] })
    let written!: (value: { written: string[] }) => void
    api.writeCard.mockReturnValueOnce(new Promise(resolve => { written = resolve }))
    api.changeDuty.mockResolvedValue({ session_id: 's1', preset: 'general', was: 'scout', seat: '', changed: true, widened: true, at_work: false })
    const pick = (name: string) =>
      click([...document.querySelectorAll('.card-preset-options .el-select-dropdown__item')].filter(item => item.textContent?.trim() === name).at(-1))
    const { state } = await show([
      card({ kind: 'line', preset: 'scout', leader: false }),
      card({ id: 's2', name: 'Other', title: 'Other one', kind: 'line', preset: 'scout', leader: false }),
    ])
    await click(byTest('card-edit'))
    await type('card-title', 'Bookkeeper')
    await pick(words.home.presets.general)
    await click(byTest('card-save'))
    expect(api.writeCard).toHaveBeenCalledWith('s1', { title: 'Bookkeeper' })
    expect(api.changeDuty).not.toHaveBeenCalled()

    // While its card is being written the user turns to another familiar, and chooses a kind for that one.
    state.props = { ...state.props, selectedId: 's2' }
    await flush()
    await click(byTest('card-edit'))
    await pick(words.home.presets.planner)
    written({ written: ['title'] })
    await flush()
    await flush()

    // The first familiar is made what was chosen for it; the other's editor is open still, as it was.
    expect(api.changeDuty.mock.calls).toEqual([['s1', 'general']])
    expect(field('card-title').value).toBe('Other one')
    // (A dialog that is closed is on its way out here: nothing ends a transition in this environment.)
    const shown = () => !/leave/.test((byTest('card-save')?.closest('.el-overlay') as HTMLElement | null)?.className ?? 'leave')
    expect(shown()).toBe(true)
    api.changeDuty.mockResolvedValue({ session_id: 's2', preset: 'planner', was: 'scout', seat: '', changed: true, widened: false, at_work: false })
    await click(byTest('card-save'))
    expect(api.changeDuty.mock.calls).toEqual([['s1', 'general'], ['s2', 'planner']])
    expect(api.writeCard).toHaveBeenCalledTimes(1)
    // Its own save closes it.
    expect(shown()).toBe(false)
  })

  it('after a kind that was not taken, writes again only the lines that were not written yet', async () => {
    const kind = (name: string, changes_files: boolean) =>
      ({ name, label: '', description: '', avatar: name, source: 'builtin', valid: true, error: '', changes_files, needs_builtin: false })
    api.getTemplates.mockResolvedValue({ templates: [kind('general', true), kind('scout', false)] })
    api.writeCard.mockResolvedValue({ written: ['title'] })
    let refuse!: (reason: unknown) => void
    api.changeDuty.mockReturnValueOnce(new Promise((_resolve, reject) => { refuse = reject }))
    await show([card({ kind: 'line', preset: 'scout', leader: false })])
    await click(byTest('card-edit'))
    await type('card-title', 'Bookkeeper')
    await click([...document.querySelectorAll('.card-preset-options .el-select-dropdown__item')]
      .filter(item => item.textContent?.trim() === words.home.presets.general).at(-1))
    await click(byTest('card-save'))
    expect(api.writeCard.mock.calls).toEqual([['s1', { title: 'Bookkeeper' }]])
    // Typed while the kind was being changed: not written yet.
    await type('card-duty', 'Keeps the books')
    refuse(refusal('changed_meanwhile', {}, 409))
    await flush()
    await flush()
    expect(byTest('card-error')?.textContent).toContain(words.errors.changed_meanwhile)

    api.changeDuty.mockResolvedValue({ session_id: 's1', preset: 'general', was: 'scout', seat: '', changed: true, widened: true, at_work: false })
    await click(byTest('card-save'))
    // The title was written the first time; the line typed since goes now, and the kind once more.
    expect(api.writeCard.mock.calls).toEqual([['s1', { title: 'Bookkeeper' }], ['s1', { duty: 'Keeps the books' }]])
    expect(api.changeDuty).toHaveBeenCalledTimes(2)
  })

  it('sends only the lines the user changed, though the card changed under the open editor', async () => {
    await show([card({ summary: '' })])
    api.writeCard.mockResolvedValue({ written: ['title'] })
    await click(byTest('card-edit'))
    await type('card-title', 'Bookkeeper')
    // A review wrote the summary and the duty while the editor was open, and the board was read anew.
    api.getProjectBoard.mockResolvedValue(boardOf([card({ summary: 'Set up the export.', duty: 'Keeps the books' })], 'r2'))
    document.dispatchEvent(new Event('visibilitychange'))
    await flush()
    expect(api.getProjectBoard).toHaveBeenLastCalledWith('Ledger tool', 'r1')
    await click(byTest('card-save'))
    expect(api.writeCard).toHaveBeenCalledWith('s1', { title: 'Bookkeeper' })
  })

  it('writes a card for the familiar its editor was opened for, whichever is chosen by then', async () => {
    const other = card({ id: 's2', name: 'Look it up', kind: 'child', preset: 'scout', leader: false, parent: 's1', title: 'Scout' })
    const { state } = await show([card(), other])
    api.writeCard.mockResolvedValue({ written: ['title'] })
    await click(byTest('card-edit'))
    await type('card-title', 'Bookkeeper')
    state.props = { ...state.props, selectedId: 's2' }
    await flush()
    // The editor is on its way out; a press that still reaches it writes for the one it was opened for.
    const save = byTest('card-save')
    if (save) await click(save)
    expect(api.writeCard.mock.calls.every(call => call[0] === 's1')).toBe(true)
  })

  it('keeps the editor open with what was typed when the card was not taken', async () => {
    await show([card()])
    api.writeCard.mockRejectedValue(refusal('agent_unreachable', {}, 502))
    await click(byTest('card-edit'))
    await type('card-title', 'Bookkeeper')
    await click(byTest('card-save'))
    expect(api.writeCard).toHaveBeenCalledTimes(1)
    expect(field('card-title').value).toBe('Bookkeeper')
    // Given the time a closing editor takes to go: it is still shown.
    await new Promise(resolve => setTimeout(resolve, 120))
    await flush()
    const overlay = byTest('card-save')?.closest('.el-overlay') as HTMLElement | null
    expect(overlay).toBeTruthy()
    expect(overlay?.style.display).not.toBe('none')
    // Why it was not taken is said in the editor, not only on the page it covers.
    expect(byTest('card-error')?.textContent).toContain(words.errors.agent_unreachable)
    // It is the editor's own: the board being read anew does not take it away.
    document.dispatchEvent(new Event('visibilitychange'))
    await flush()
    expect(byTest('card-error')?.textContent).toContain(words.errors.agent_unreachable)
    // Still the same editor: pressed again, the same line is sent again.
    await click(byTest('card-save'))
    expect(api.writeCard).toHaveBeenCalledTimes(2)
    expect(api.writeCard).toHaveBeenLastCalledWith('s1', { title: 'Bookkeeper' })
  })

  it('shows those that belong to no project when no project is named, and reads anew for another', async () => {
    api.getProjectBoard.mockResolvedValue({ revision: 'r1', projects: [], loose: [card({ id: 's9', name: 'Screenshot to table', kind: 'single', preset: 'general', leader: false })] })
    const { container, state } = await mount(FamiliarsPane, { project: null, selectedId: 's9', onSelect: selected })
    expect(api.getProjectBoard).toHaveBeenCalledWith(null, undefined)
    expect(container.querySelector('[data-detail="s9"]')).toBeTruthy()
    api.getProjectBoard.mockResolvedValue(boardOf([card()]))
    state.props = { project: 'Ledger tool', selectedId: 's1', onSelect: selected }
    await flush()
    // Asked for the other project from the start, not as a change of what was shown.
    expect(api.getProjectBoard).toHaveBeenLastCalledWith('Ledger tool', undefined)
    expect(container.querySelector('[data-detail="s1"]')).toBeTruthy()
  })
})

describe('dismissing a familiar, the library, and what one has done', () => {
  const selected = vi.fn()
  const member = (over: Partial<BoardCard> = {}) =>
    card({ id: 's2', name: 'Ledger tool/worker', kind: 'line', preset: 'general', leader: false, title: 'Cart keeper', agent_id: 's2', shelved: '', ...over })
  const shelved = (over: Partial<ShelvedFamiliar> = {}): ShelvedFamiliar => ({
    session_id: 's7', agent_id: 's7', name: 'Ledger tool/old', kind: 'line', project: 'Ledger tool', lanlan_name: 'Lan',
    preset: 'scout', avatar: 'scout', label: '', title: '', duty: 'Looks things up', summary: '', shelved: 'dismissed',
    since: 1_700_000_000, done: 3, last_active_at: 1_700_000_000, ...over,
  })
  const resume = (over: Partial<FamiliarResume> = {}): FamiliarResume => ({
    agent: {
      id: 's2', name: 'Ledger tool/worker', lanlan_name: 'Lan', created_at: 1, dismissed_at: null, recalled_at: null,
      session_id: 's2', kind: 'line', project: 'Ledger tool', preset: 'general', title: 'Cart keeper', duty: '', summary: '', shelved: '',
    },
    sessions: [],
    counts: { all: 4, done: 2, failed: 1, cancelled: 0, blocked: 0, under_way: 1 },
    usage: { requests: 9, input: 1000, output: 200, cache_read: 0, cache_write: 0, tokens: 1200 },
    projects: [
      { project: 'Ledger tool', first_at: 1_700_000_000, last_at: 1_700_090_000, done: 2, commissions: 3, archived: false },
      { project: 'Old shop', first_at: 1_600_000_000, last_at: 1_600_090_000, done: 0, commissions: 1, archived: true },
    ],
    jobs: [
      { id: 'c3', title: 'Balance the books', project: 'Ledger tool', status: 'working', created_at: 1_700_090_000, started_at: 1_700_090_000, ended_at: null, result: '', session_id: 's2' },
      { id: 'c2', title: 'Fix the totals', project: 'Ledger tool', status: 'done', created_at: 1_700_000_000, started_at: 1_700_000_000, ended_at: 1_700_000_500, result: 'Totals add up again.', session_id: 's2' },
    ],
    next: 12, more: true,
    events: [
      { at: 1_700_050_000, kind: 'recalled', session_id: 's2', detail: { by: 'user', from_project: 'Old shop', project: 'Ledger tool' } },
      { at: 1_700_040_000, kind: 'dismissed', session_id: 's1', detail: { by: 'user' } },
      { at: 1_700_030_000, kind: 'duty_changed', session_id: 's1', detail: { from: 'scout', to: 'general', by: 'user' } },
    ],
    ...over,
  })
  const show = (members: BoardCard[], selectedId = 's2', project: string | null = 'Ledger tool') => {
    api.getProjectBoard.mockResolvedValue(boardOf(members))
    return mount(FamiliarsPane, { project, selectedId, onSelect: selected })
  }
  beforeEach(() => {
    selected.mockClear()
    api.getLibrary.mockResolvedValue({ familiars: [], total: 0 })
    api.getResume.mockResolvedValue(resume())
    api.listProjects.mockResolvedValue({ projects: [] })
  })

  it('dismisses one that works in a project once the user says so, and reads the library again', async () => {
    api.dismissFamiliar.mockResolvedValue({ session_id: 's2', agent_id: 's2', changed: true, dismissed_at: 5 })
    await show([card(), member()])
    expect(byTest('library-pane')).toBeNull()
    const reads = api.getLibrary.mock.calls.length
    await click(byTest('familiar-dismiss'))
    expect(api.dismissFamiliar).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain(words.space.familiars.dismissText)
    api.getLibrary.mockResolvedValue({ familiars: [shelved({ session_id: 's2', name: 'Ledger tool/worker' })], total: 1 })
    api.getProjectBoard.mockResolvedValue(boardOf([card()], 'r2'))
    await click(byTest('familiar-dismiss-confirm'))
    expect(api.dismissFamiliar).toHaveBeenCalledWith('s2')
    expect(api.getLibrary.mock.calls.length).toBeGreaterThan(reads)
    expect(byTest('library-pane')?.querySelector('[data-shelved="s2"]')).toBeTruthy()
  })

  it('says why one was not dismissed, in the dialog, and leaves it open', async () => {
    api.dismissFamiliar.mockRejectedValue(refusal('at_work', {}, 409))
    await show([card(), member()])
    await click(byTest('familiar-dismiss'))
    await click(byTest('familiar-dismiss-confirm'))
    expect(byTest('dismiss-error')?.textContent).toContain(words.errors.dismiss_at_work)
    expect(byTest('familiar-dismiss-confirm')).toBeTruthy()
  })

  it('offers to dismiss a leader, saying who has the work of its project then, and not one another familiar started', async () => {
    const child = card({ id: 's3', name: 'Look it up', kind: 'child', preset: 'scout', leader: false, parent: 's1' })
    const { state } = await show([card(), child], 's1')
    await click(byTest('familiar-dismiss'))
    expect(byTest('dismiss-leader')?.textContent).toBe(words.space.familiars.dismissLeaderText)
    await click(byTest('familiar-dismiss-confirm'))
    expect(api.dismissFamiliar).toHaveBeenCalledWith('s1')
    state.props = { ...state.props, selectedId: 's3' }
    await flush()
    expect(byTest('familiar-dismiss')).toBeNull()
  })

  it('says of one out of use for long that it takes no work, with the library to recall it from', async () => {
    api.getLibrary.mockResolvedValue({ familiars: [shelved({ session_id: 's2', shelved: 'idle', name: 'Ledger tool/worker' })], total: 1 })
    await show([card(), member({ shelved: 'idle' })])
    expect(byTest('familiar-shelved')?.textContent).toContain(words.space.familiars.shelvedIdle)
    expect(byTest('library-why')?.textContent).toBe(words.space.library.why.idle)
  })

  it('lists the shelved ones of the project and recalls one where it was', async () => {
    api.getLibrary.mockResolvedValue({ familiars: [shelved(), shelved({ session_id: 's8', name: 'Ledger tool/idle', shelved: 'idle' })], total: 5 })
    api.listProjects.mockResolvedValue({ projects: [
      { name: 'Ledger tool', archive_year: null }, { name: 'Blog', archive_year: null }, { name: 'Gone', archive_year: '2025' },
    ] })
    api.recallFamiliar.mockResolvedValue({ session_id: 's7', agent_id: 's7', was: 's7', project: 'Ledger tool', changed: true, anew: false })
    const { container } = await show([card()], '')
    expect(api.getLibrary).toHaveBeenCalledWith('Ledger tool', 0, 50)
    expect([...container.querySelectorAll('[data-shelved]')].map(item => item.getAttribute('data-shelved'))).toEqual(['s7', 's8'])
    expect(byTest('library-more')).toBeTruthy()
    // Opened up close by its name, like one on the board.
    await click(container.querySelector('[data-shelved="s7"] [data-testid="library-open"]'))
    expect(selected).toHaveBeenCalledWith('s7')

    await click(container.querySelector('[data-shelved="s7"] [data-testid="library-recall"]'))
    expect(api.listProjects).toHaveBeenCalled()
    await click(byTest('recall-confirm'))
    expect(api.recallFamiliar).toHaveBeenCalledWith('s7', undefined)
    expect(byTest('library-said')?.textContent).toContain('Ledger tool/old')
    // Back among the familiars shown here: chosen at once.
    expect(selected).toHaveBeenLastCalledWith('s7')
  })

  it('says why one was not recalled, in the words for recalling, and keeps the dialog', async () => {
    api.getLibrary.mockResolvedValue({ familiars: [shelved()], total: 1 })
    api.recallFamiliar.mockRejectedValue(refusal('tree_not_landed', {}, 409))
    const { container } = await show([card()], '')
    await click(container.querySelector('[data-testid="library-recall"]'))
    await click(byTest('recall-confirm'))
    expect(byTest('recall-error')?.textContent).toContain(words.errors.recall_tree_not_landed)
    expect(selected).not.toHaveBeenCalled()
  })

  it('reads the shelved ones that belong to no project where no project is shown', async () => {
    api.getProjectBoard.mockResolvedValue({ revision: 'r1', projects: [], loose: [] })
    await mount(FamiliarsPane, { project: null, selectedId: '', onSelect: selected })
    expect(api.getLibrary).toHaveBeenCalledWith(null, 0, 50)
  })

  it('shows what a familiar has done: how its things ended, its projects, the things, and what became of it', async () => {
    const { container } = await mount(ResumePane, { sessionId: 's2' })
    expect(api.getResume).toHaveBeenCalledWith('s2')
    const count = (name: string) => container.querySelector(`[data-count="${name}"] dd`)?.textContent
    expect([count('done'), count('failed'), count('under_way')]).toEqual(['2', '1', '1'])
    const projects = byTest('resume-projects')?.textContent ?? ''
    expect(projects).toContain('Ledger tool')
    expect(projects).toContain(words.space.resume.archived)
    expect([...container.querySelectorAll('[data-job]')].map(item => item.getAttribute('data-job'))).toEqual(['c3', 'c2'])
    expect(byTest('resume-jobs')?.textContent).toContain('Totals add up again.')
    const events = [...container.querySelectorAll('[data-event]')].map(item => item.textContent ?? '')
    expect(events[0]).toContain('Ledger tool')
    expect(events[1]).toContain(words.space.resume.kinds.dismissed)
    expect(events[2]).toContain('Scout')

    // The older ones are read after the ones shown, by where the page before ended.
    api.getResume.mockResolvedValue(resume({
      jobs: [{ id: 'c1', title: 'Set up', project: null, status: 'failed', created_at: 1_600_000_000, started_at: null, ended_at: 1_600_000_100, result: '', session_id: 's1' }],
      next: null, more: false,
    }))
    await click(byTest('resume-more'))
    expect(api.getResume).toHaveBeenLastCalledWith('s2', 12)
    expect([...container.querySelectorAll('[data-job]')].map(item => item.getAttribute('data-job'))).toEqual(['c3', 'c2', 'c1'])
    expect(byTest('resume-more')).toBeNull()
  })

  it('opens the record of a chosen familiar as one of its views, also of one that is off the board', async () => {
    const { container } = await show([card(), member()])
    await click(container.querySelector('[data-view="resume"]'))
    expect(byTest('resume-pane')).toBeTruthy()
    expect(api.getResume).toHaveBeenCalledWith('s2')
    cleanup?.()
    api.getTranscript.mockResolvedValue({ entries: [], more: false })
    const past = await show([card()], 's7')
    await click(past.container.querySelector('[data-testid="familiar-past"] [data-view="resume"]'))
    expect(api.getResume).toHaveBeenLastCalledWith('s7')
  })

  it('offers no record of one another familiar started or of a copy, which have none of their own', async () => {
    const child = card({ id: 's3', name: 'Look it up', kind: 'child', preset: 'scout', leader: false, parent: 's2', agent_id: null })
    const { container, state } = await show([card(), member(), child], 's2')
    await click(container.querySelector('[data-view="resume"]'))
    expect(byTest('resume-pane')).toBeTruthy()
    // Another is chosen that has none: its record is not a view of it, and the one open is left.
    state.props = { ...state.props, selectedId: 's3' }
    await flush()
    expect(container.querySelector('[data-detail="s3"] [data-view="resume"]')).toBeNull()
    expect(container.querySelector('[data-detail="s3"] [data-view="doing"]')).toBeTruthy()
    expect(byTest('resume-pane')).toBeNull()
  })

  it('says plainly of one that is off the board and has no record of its own that it has none', async () => {
    api.getResume.mockRejectedValue(refusal('no_familiar', {}, 404))
    await mount(ResumePane, { sessionId: 's3' })
    expect(byTest('resume-none')?.textContent).toContain(words.space.resume.none)
    expect(byTest('resume-error')).toBeNull()
  })

  it('reads the older things that were opened again with the first ones, so one that ended since shows as it stands', async () => {
    const queued = { id: 'c1', title: 'Set up', project: null, status: 'queued', created_at: 1_600_000_000, started_at: null, ended_at: null, result: '', session_id: 's1' }
    const pages = (old: typeof queued) => (_id: string, before?: number) =>
      Promise.resolve(before === 12 ? resume({ jobs: [old], next: null, more: false }) : resume())
    api.getResume.mockImplementation(pages(queued))
    const { container, state } = await mount(ResumePane, { sessionId: 's2', refresh: 'a' })
    await click(byTest('resume-more'))
    expect(container.querySelector('[data-job="c1"]')?.textContent).toContain(words.commissions.statuses.queued)

    api.getResume.mockClear()
    api.getResume.mockImplementation(pages({ ...queued, status: 'done', result: 'All set up.' }))
    state.props = { ...state.props, refresh: 'b' }
    await flush()
    expect(api.getResume.mock.calls).toEqual([['s2'], ['s2', 12]])
    expect([...container.querySelectorAll('[data-job]')].map(item => item.getAttribute('data-job'))).toEqual(['c3', 'c2', 'c1'])
    expect(container.querySelector('[data-job="c1"]')?.textContent).toContain('All set up.')
    expect(byTest('resume-more')).toBeNull()
  })

  it('reads a long library anew in pages the host hands over whole, and keeps all that were shown', async () => {
    const everyone = Array.from({ length: 260 }, (_, index) => shelved({ session_id: `s${index}`, name: `Old ${index}` }))
    // The host hands over two hundred at once at most, whatever it is asked for.
    api.getLibrary.mockImplementation((_project: string | null, offset = 0, limit = 50) =>
      Promise.resolve({ familiars: everyone.slice(offset, offset + Math.min(limit, 200)), total: everyone.length }))
    const { container, state } = await mount(LibraryPane, { project: 'Ledger tool', refresh: 'a' })
    for (let turn = 0; turn < 4; turn++) await click(byTest('library-more'))
    expect(container.querySelectorAll('[data-shelved]').length).toBe(250)

    api.getLibrary.mockClear()
    state.props = { ...state.props, refresh: 'b' }
    await flush()
    expect(api.getLibrary.mock.calls).toEqual([['Ledger tool', 0, 200], ['Ledger tool', 200, 50]])
    expect(container.querySelectorAll('[data-shelved]').length).toBe(250)
    expect(byTest('library-more')).toBeTruthy()
  })

  it('selects the recalled one by where it was sent when asked, whatever is chosen in the dialog meanwhile', async () => {
    api.getLibrary.mockResolvedValue({ familiars: [shelved()], total: 1 })
    api.listProjects.mockResolvedValue({ projects: [{ name: 'Ledger tool', archive_year: null }, { name: 'Blog', archive_year: null }] })
    let answer: (value: unknown) => void = () => {}
    api.recallFamiliar.mockReturnValue(new Promise(resolve => { answer = resolve }))
    const { container } = await show([card()], '')
    await click(container.querySelector('[data-testid="library-recall"]'))
    // Into another project: chosen as the dialog's select would, by what it is bound to.
    const select = byTest('recall-where') as unknown as { __vueParentComponent?: { emit: (name: string, value: string) => void } }
    select.__vueParentComponent?.emit('update:modelValue', 'Blog')
    await flush()
    await click(byTest('recall-confirm'))
    expect(api.recallFamiliar).toHaveBeenCalledWith('s7', 'Blog')
    // Changed back while the answer is on its way.
    select.__vueParentComponent?.emit('update:modelValue', '')
    await flush()
    answer({ session_id: 's99', agent_id: 's7', was: 's7', project: 'Blog', changed: true, anew: true })
    await flush()
    // It is a member of the other project: not chosen among the familiars of this one.
    expect(selected).not.toHaveBeenCalled()
  })

  it('asks for no older page while the record is read anew, and one asked for just before is brought by that reading', async () => {
    const old = { id: 'c1', title: 'Set up', project: null, status: 'done', created_at: 1_600_000_000, started_at: null, ended_at: 1_600_000_100, result: '', session_id: 's1' }
    const { container, state } = await mount(ResumePane, { sessionId: 's2', refresh: 'a' })
    expect(byTest('resume-more')).toBeTruthy()

    // Read anew, the answer still on its way: the button takes nothing.
    let first: (value: unknown) => void = () => {}
    api.getResume.mockClear()
    api.getResume.mockReturnValueOnce(new Promise(resolve => { first = resolve }))
    state.props = { ...state.props, refresh: 'b' }
    await flush()
    await click(byTest('resume-more'))
    expect(api.getResume.mock.calls).toEqual([['s2']])
    first(resume())
    await flush()
    expect([...container.querySelectorAll('[data-job]')].map(item => item.getAttribute('data-job'))).toEqual(['c3', 'c2'])

    // An older page asked for, and read anew before it came: the reading brings that page as well.
    let older: (value: unknown) => void = () => {}
    api.getResume.mockClear()
    api.getResume.mockReturnValueOnce(new Promise(resolve => { older = resolve }))
    await click(byTest('resume-more'))
    expect(api.getResume.mock.calls).toEqual([['s2', 12]])
    api.getResume.mockImplementation((_id: string, before?: number) =>
      Promise.resolve(before === 12 ? resume({ jobs: [old], next: null, more: false }) : resume()))
    state.props = { ...state.props, refresh: 'c' }
    await flush()
    older(resume({ jobs: [{ ...old, title: 'Of the reading before' }], next: null, more: false }))
    await flush()
    expect([...container.querySelectorAll('[data-job]')].map(item => item.getAttribute('data-job'))).toEqual(['c3', 'c2', 'c1'])
    expect(container.querySelector('[data-job="c1"]')?.textContent).toContain('Set up')
    expect(byTest('resume-more')).toBeNull()
  })

  it('says and selects nothing of a recall that is answered once another project is shown', async () => {
    api.getLibrary.mockImplementation((project: string | null) =>
      Promise.resolve(project === 'Ledger tool' ? { familiars: [shelved()], total: 1 } : { familiars: [], total: 0 }))
    let answer: (value: unknown) => void = () => {}
    api.recallFamiliar.mockReturnValue(new Promise(resolve => { answer = resolve }))
    const recalled = vi.fn()
    const { container, state } = await mount(LibraryPane, { project: 'Ledger tool', onRecalled: recalled })
    await click(container.querySelector('[data-testid="library-recall"]'))
    await click(byTest('recall-confirm'))
    expect(api.recallFamiliar).toHaveBeenCalledWith('s7', undefined)

    state.props = { ...state.props, project: 'Blog' }
    await flush()
    answer({ session_id: 's7', agent_id: 's7', was: 's7', project: 'Ledger tool', changed: true, anew: false })
    await flush()
    // The one recalled is the other project's: not chosen among this one's, and nothing is said of it here.
    expect(recalled).not.toHaveBeenCalled()
    expect(byTest('library-said')).toBeNull()
    expect(api.getLibrary).toHaveBeenLastCalledWith('Blog', 0, 50)

    // Back in its own project, one recalled there is chosen as before.
    state.props = { ...state.props, project: 'Ledger tool' }
    await flush()
    api.recallFamiliar.mockResolvedValue({ session_id: 's7', agent_id: 's7', was: 's7', project: 'Ledger tool', changed: true, anew: false })
    await click(container.querySelector('[data-testid="library-recall"]'))
    await click(byTest('recall-confirm'))
    expect(recalled).toHaveBeenCalledWith('s7')
  })

  it('keeps the library on the page when something done to a familiar was not taken', async () => {
    api.getLibrary.mockResolvedValue({ familiars: [shelved()], total: 1 })
    api.dismissFamiliar.mockRejectedValue(refusal('at_work', {}, 409))
    await show([card(), member()])
    expect(byTest('library-pane')).toBeTruthy()
    await click(byTest('familiar-dismiss'))
    await click(byTest('familiar-dismiss-confirm'))
    expect(byTest('dismiss-error')).toBeTruthy()
    // Why it was not is said; those that can be recalled are still there to be.
    expect(byTest('library-pane')?.querySelector('[data-shelved="s7"]')).toBeTruthy()
  })

  it('still says what came of recalling the last one of the library, which is empty by then', async () => {
    api.getLibrary.mockResolvedValueOnce({ familiars: [shelved()], total: 1 })
    api.getLibrary.mockResolvedValue({ familiars: [], total: 0 })
    api.recallFamiliar.mockResolvedValue({ session_id: 's99', agent_id: 's7', was: 's7', project: 'Blog', changed: true, anew: true })
    const { container } = await mount(LibraryPane, { project: 'Ledger tool' })
    await click(container.querySelector('[data-testid="library-recall"]'))
    await click(byTest('recall-confirm'))
    expect(container.querySelectorAll('[data-shelved]').length).toBe(0)
    expect(byTest('library-said')?.textContent).toContain('Ledger tool/old')
  })

  it('selects nothing of a recall where another project is shown by the time the library was read again', async () => {
    let listed: (value: unknown) => void = () => {}
    api.getLibrary.mockResolvedValueOnce({ familiars: [shelved()], total: 1 })
    // Read again after the recall: still on its way when another project is shown.
    api.getLibrary.mockReturnValueOnce(new Promise(resolve => { listed = resolve }))
    api.getLibrary.mockResolvedValue({ familiars: [], total: 0 })
    api.recallFamiliar.mockResolvedValue({ session_id: 's7', agent_id: 's7', was: 's7', project: 'Ledger tool', changed: true, anew: false })
    const recalled = vi.fn()
    const { container, state } = await mount(LibraryPane, { project: 'Ledger tool', onRecalled: recalled })
    await click(container.querySelector('[data-testid="library-recall"]'))
    await click(byTest('recall-confirm'))
    expect(api.recallFamiliar).toHaveBeenCalledWith('s7', undefined)
    expect(recalled).not.toHaveBeenCalled()

    state.props = { ...state.props, project: 'Blog' }
    await flush()
    listed({ familiars: [], total: 0 })
    await flush()
    expect(recalled).not.toHaveBeenCalled()
    expect(byTest('library-said')).toBeNull()
  })

  it('reads the page that was asked for as well where the board moves on before it is here', async () => {
    const everyone = Array.from({ length: 120 }, (_, index) => shelved({ session_id: `s${index}`, name: `Old ${index}` }))
    const page = (offset = 0, limit = 50) => ({ familiars: everyone.slice(offset, offset + Math.min(limit, 200)), total: everyone.length })
    api.getLibrary.mockImplementation((_project: string | null, offset = 0, limit = 50) => Promise.resolve(page(offset, limit)))
    const { container, state } = await mount(LibraryPane, { project: 'Ledger tool', refresh: 'a' })
    expect(container.querySelectorAll('[data-shelved]').length).toBe(50)

    // The next page is on its way when the board moves on.
    let next: (value: unknown) => void = () => {}
    api.getLibrary.mockReturnValueOnce(new Promise(resolve => { next = resolve }))
    await click(byTest('library-more'))
    api.getLibrary.mockClear()
    state.props = { ...state.props, refresh: 'b' }
    await flush()
    // Read anew with the page that was asked for; the answer that was on its way adds nothing twice.
    expect(api.getLibrary.mock.calls).toEqual([['Ledger tool', 0, 100]])
    expect(container.querySelectorAll('[data-shelved]').length).toBe(100)
    next(page(50, 50))
    await flush()
    expect(container.querySelectorAll('[data-shelved]').length).toBe(100)
    expect(byTest('library-more')).toBeTruthy()

    // Of another project a page is read, however many of this one were asked for.
    api.getLibrary.mockClear()
    state.props = { ...state.props, project: 'Blog' }
    await flush()
    expect(api.getLibrary.mock.calls).toEqual([['Blog', 0, 50]])
  })

  it('says that one takes work already where recalling it changed nothing', async () => {
    api.getLibrary.mockResolvedValue({ familiars: [shelved()], total: 1 })
    // (Recalled from another page meanwhile.)
    api.recallFamiliar.mockResolvedValue({ session_id: 's7', agent_id: 's7', was: 's7', project: 'Ledger tool', changed: false, anew: false })
    const { container } = await mount(LibraryPane, { project: 'Ledger tool' })
    await click(container.querySelector('[data-testid="library-recall"]'))
    await click(byTest('recall-confirm'))
    expect(byTest('library-said')?.textContent).toContain('"Ledger tool/old" already takes work')
    expect(byTest('library-said')?.textContent).not.toContain('is back')
  })

  it('reads what a familiar has done anew when it was in use between two readings of the board', async () => {
    vi.useFakeTimers()
    api.getResume.mockResolvedValue(resume())
    const idle = (last: number) => member({ last_active_at: last })
    const { container } = await show([card(), idle(100)])
    await click(container.querySelector('[data-view="resume"]'))
    expect(api.getResume).toHaveBeenCalledTimes(1)
    // The board moved on with nothing of this one changed: not read again.
    api.getProjectBoard.mockResolvedValue(boardOf([card(), idle(100)], 'r2'))
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    expect(api.getResume).toHaveBeenCalledTimes(1)
    // A commission of it began and was over meanwhile: nothing in hand, as before, and read again.
    api.getProjectBoard.mockResolvedValue(boardOf([card(), idle(250)], 'r3'))
    await vi.advanceTimersByTimeAsync(2100)
    await flush()
    expect(api.getResume).toHaveBeenCalledTimes(2)
  })

  it('reads what a familiar has done anew as it uses more, and as a copy of it goes on', async () => {
    vi.useFakeTimers()
    api.getResume.mockResolvedValue(resume())
    const working = (tokens: number) => member({
      state: 'working', usage: { requests: 3, tokens }, commission: { id: 'c2', title: 'Fix the cart', status: 'working', started_at: 0 },
    })
    const copy = (last: number) =>
      card({ id: 's5', name: 'copy', kind: 'fork', preset: 'general', leader: false, parent: 's2', title: '', last_active_at: last })
    const other = (tokens: number) => member({ id: 's3', name: 'Ledger tool/other', agent_id: 's3', usage: { requests: 1, tokens } })
    const helper = (tokens: number) =>
      card({ id: 's6', name: 'Look it up', kind: 'child', preset: 'scout', leader: false, parent: 's2', title: '', usage: { requests: 1, tokens } })
    const next = async (members: BoardCard[], revision: string) => {
      api.getProjectBoard.mockResolvedValue(boardOf(members, revision))
      await vi.advanceTimersByTimeAsync(2100)
      await flush()
    }
    const { container } = await show([card(), working(100), copy(10), other(5)])
    await click(container.querySelector('[data-view="resume"]'))
    expect(api.getResume).toHaveBeenCalledTimes(1)
    // The same commission still in hand, more used on it.
    await next([card(), working(900), copy(10), other(5)], 'r2')
    expect(api.getResume).toHaveBeenCalledTimes(2)
    // A commission of it was over in a copy of it: the copy's card says so, its own does not.
    await next([card(), working(900), copy(40), other(5)], 'r3')
    expect(api.getResume).toHaveBeenCalledTimes(3)
    // The copy is gone from the board.
    await next([card(), working(900), other(5)], 'r4')
    expect(api.getResume).toHaveBeenCalledTimes(4)
    // What another familiar does is nothing of its record.
    await next([card(), working(900), other(700)], 'r5')
    expect(api.getResume).toHaveBeenCalledTimes(4)
    // Nor what a familiar it started does, shown under it though that is: none of it is in its record.
    await next([card(), working(900), other(700), helper(10)], 'r6')
    await next([card(), working(900), other(700), helper(800)], 'r7')
    expect(api.getResume).toHaveBeenCalledTimes(4)
  })

  it('says why a familiar was not dismissed in its own dialog, and not in that of one chosen meanwhile', async () => {
    let refuse: (reason: unknown) => void = () => {}
    api.dismissFamiliar.mockReturnValue(new Promise((_resolve, reject) => { refuse = reject }))
    const other = member({ id: 's3', name: 'Ledger tool/other', agent_id: 's3' })
    const { state } = await show([card(), member(), other])
    await click(byTest('familiar-dismiss'))
    await click(byTest('familiar-dismiss-confirm'))
    expect(api.dismissFamiliar).toHaveBeenCalledWith('s2')
    // Another is chosen while the answer is on its way.
    state.props = { ...state.props, selectedId: 's3' }
    await flush()
    refuse(refusal('at_work', {}, 409))
    await flush()
    await click(byTest('familiar-dismiss'))
    expect(byTest('familiar-dismiss-confirm')).toBeTruthy()
    expect(byTest('dismiss-error')).toBeNull()
  })

  it('reads the library again now and then, and when the page is looked at again, with nothing new on the board', async () => {
    vi.useFakeTimers()
    await show([card(), member()])
    const read = () => api.getLibrary.mock.calls.length
    const first = read()
    // The board as it was: the library is not read for that.
    await vi.advanceTimersByTimeAsync(2100 * 3)
    await flush()
    expect(read()).toBe(first)
    // One that is off the board was shelved by its age meanwhile, which the board says nothing of.
    await vi.advanceTimersByTimeAsync(5 * 60_000)
    await flush()
    expect(read()).toBe(first + 1)
    // And when the page is looked at again.
    document.dispatchEvent(new Event('visibilitychange'))
    await flush()
    expect(read()).toBe(first + 2)
  })

  it('opens the dialog of a familiar with nothing in it, though one closed before was not taken since', async () => {
    let refuse: (reason: unknown) => void = () => {}
    api.dismissFamiliar.mockReturnValue(new Promise((_resolve, reject) => { refuse = reject }))
    const other = member({ id: 's3', name: 'Ledger tool/other', agent_id: 's3' })
    const { state } = await show([card(), member(), other])
    await click(byTest('familiar-dismiss'))
    await click(byTest('familiar-dismiss-confirm'))
    // Another is chosen, and then this one again: its dialog was closed with that.
    state.props = { ...state.props, selectedId: 's3' }
    await flush()
    state.props = { ...state.props, selectedId: 's2' }
    await flush()
    refuse(refusal('at_work', {}, 409))
    await flush()
    await click(byTest('familiar-dismiss'))
    expect(byTest('familiar-dismiss-confirm')).toBeTruthy()
    expect(byTest('dismiss-error')).toBeNull()
  })

  const slot = (slot_id: string, name: string, model: string | null) =>
    ({ slot_id, name, source: 'panel', host_api: null, model, configured: true, free: false, error_code: null })
  const models = () => [...document.querySelectorAll('.card-model-options .el-select-dropdown__item')]
  const model = (name: string) => click(models().filter(item => item.textContent?.trim() === name).at(-1))

  it('sets which model one familiar is sent to, whatever its kind, from the slots of the model panel', async () => {
    api.getRoleModels.mockResolvedValue({ presets: [], slots: [slot('fast', 'Fast', 'small-1'), slot('strong', 'Strong', 'big-2')], slots_error: null })
    api.setFamiliarModel.mockResolvedValue({ session_id: 's2', model_set: 'strong', was: null, model: 'big-2', changed: true, at_work: false })
    api.listCommissions.mockResolvedValue({ commissions: [], more: false })
    await show([card(), member()])
    // Not set: it goes by its kind, and nothing on its card says otherwise.
    expect(byTest('familiar-model-set')).toBeNull()
    await click(byTest('card-edit'))
    expect([...new Set(models().map(item => item.textContent?.trim()))])
      .toEqual([words.space.familiars.modelByKind, 'Fast (small-1)', 'Strong (big-2)'])
    // Nothing chosen: nothing is sent.
    await click(byTest('card-save'))
    expect(api.setFamiliarModel).not.toHaveBeenCalled()
    await click(byTest('card-edit'))
    await model('Strong (big-2)')
    await click(byTest('card-save'))
    expect(api.setFamiliarModel).toHaveBeenCalledWith('s2', 'strong')
    expect(api.writeCard).not.toHaveBeenCalled()
    expect(byTest('card-error')).toBeNull()
  })

  it('says on its card that a model is set for it, keeps a slot that is gone to be read, and takes the setting away', async () => {
    api.getRoleModels.mockResolvedValue({ presets: [], slots: [slot('fast', 'Fast', 'small-1')], slots_error: null })
    api.setFamiliarModel.mockRejectedValueOnce(refusal('changed_meanwhile', {}, 409))
    api.listCommissions.mockResolvedValue({ commissions: [], more: false })
    // A leader as well: its model is set like any other's.
    await show([card({ model_set: 'old-slot' }), member()], 's1')
    expect(byTest('familiar-model-set')?.textContent).toBe(words.space.familiars.modelSet)
    await click(byTest('card-edit'))
    expect([...new Set(models().map(item => item.textContent?.trim()))])
      .toEqual([words.space.familiars.modelByKind, words.roles.goneSlot, 'Fast (small-1)'])
    await model(words.space.familiars.modelByKind)
    await click(byTest('card-save'))
    expect(api.setFamiliarModel).toHaveBeenCalledWith('s1', null)
    // Not taken: said in the editor, which stays open.
    expect(byTest('card-error')?.textContent).toContain(words.errors.model_changed_meanwhile)
    api.setFamiliarModel.mockResolvedValue({ session_id: 's1', model_set: null, was: 'old-slot', model: 'agent-model', changed: true, at_work: false })
    await click(byTest('card-save'))
    expect(api.setFamiliarModel).toHaveBeenCalledTimes(2)
    expect(byTest('card-error')).toBeNull()
  })

  it('offers no model for one another familiar started', async () => {
    api.getRoleModels.mockResolvedValue({ presets: [], slots: [slot('fast', 'Fast', 'small-1')], slots_error: null })
    await show([card(), card({ id: 's3', name: 'Look it up', kind: 'child', preset: 'scout', leader: false, parent: 's1' })], 's3')
    await click(byTest('card-edit'))
    expect(byTest('card-model')).toBeNull()
    expect(api.getRoleModels).not.toHaveBeenCalled()
  })

  it('merges a member into another of its project, shows that one then, and says why it was not', async () => {
    api.listCommissions.mockResolvedValue({ commissions: [], more: false })
    const other = member({ id: 's3', name: 'Ledger tool/other', agent_id: 's3' })
    const idle = member({ id: 's4', name: 'Ledger tool/idle', agent_id: 's4', shelved: 'idle' })
    api.mergeFamiliar.mockRejectedValueOnce(refusal('at_work', {}, 409))
    await show([card(), member(), other, idle])
    await click(byTest('familiar-merge'))
    // Into a member that takes work: not the leader, not itself, not one that takes none.
    expect([...new Set([...document.querySelectorAll('.merge-into-options .el-select-dropdown__item')].map(item => item.textContent?.trim()))])
      .toEqual(['Ledger tool/other'])
    await click(byTest('familiar-merge-confirm'))
    expect(api.mergeFamiliar).toHaveBeenCalledWith('s2', 's3')
    expect(byTest('merge-error')?.textContent).toContain(words.errors.merge_at_work)
    expect(selected).not.toHaveBeenCalled()
    api.mergeFamiliar.mockResolvedValue({ session_id: 's3', merged: 's2', name: 'Ledger tool/worker', commissions: [] })
    await click(byTest('familiar-merge-confirm'))
    expect(selected).toHaveBeenCalledWith('s3')
    expect(byTest('merge-error')).toBeNull()
  })

  it('offers no merge to a leader, to the only member of a project, or among those of no project', async () => {
    api.listCommissions.mockResolvedValue({ commissions: [], more: false })
    const { state } = await show([card(), member()], 's1')
    expect(byTest('familiar-merge')).toBeNull()
    state.props = { ...state.props, selectedId: 's2' }
    await flush()
    expect(document.querySelector('[data-detail="s2"]')).toBeTruthy()
    expect(byTest('familiar-merge')).toBeNull()
  })

  it('recalls a leader to lead its own project only, and says when another leads it by now', async () => {
    api.getLibrary.mockResolvedValue({ familiars: [shelved({ kind: 'project', preset: 'boss', name: 'Ledger tool' })], total: 1 })
    api.listProjects.mockResolvedValue({ projects: [{ name: 'Ledger tool' }, { name: 'Other' }] })
    api.recallFamiliar.mockRejectedValue(refusal('leader_there', {}, 409))
    api.listCommissions.mockResolvedValue({ commissions: [], more: false })
    await show([member()])
    await click(byTest('library-recall'))
    expect(byTest('recall-leader')?.textContent).toBe(words.space.library.recallLeader)
    expect(byTest('recall-where')).toBeNull()
    await click(byTest('recall-confirm'))
    expect(api.recallFamiliar).toHaveBeenCalledWith('s7', undefined)
    expect(byTest('recall-error')?.textContent).toContain(words.errors.recall_leader_there)
  })

  it('says of what is on record of a familiar that a model was set for it, and that another was merged into it', async () => {
    api.listCommissions.mockResolvedValue({ commissions: [], more: false })
    api.getResume.mockResolvedValue(resume({ events: [
      { at: 1_700_000_300, kind: 'merged', session_id: 's2', detail: { name: 'Ledger tool/old', commissions: 2, by: 'user' } },
      { at: 1_700_000_200, kind: 'model_set', session_id: 's2', detail: { from: 'strong', to: '', by: 'user' } },
      { at: 1_700_000_100, kind: 'model_set', session_id: 's2', detail: { from: '', to: 'strong', by: 'user' } },
    ] }))
    await show([card(), member()])
    await click(document.querySelector('[data-view="resume"]'))
    const said = [...document.querySelectorAll('[data-testid="resume-events"] li > span:first-child')].map(item => item.textContent)
    expect(said).toEqual([
      words.space.resume.kinds.merged.replace('{name}', 'Ledger tool/old'),
      words.space.resume.kinds.model_cleared,
      words.space.resume.kinds.model_set.replace('{slot}', 'strong'),
    ])
  })
})
