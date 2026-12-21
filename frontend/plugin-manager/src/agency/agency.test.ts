// @vitest-environment happy-dom
import { createPinia } from 'pinia'
import { createApp, defineComponent, h, nextTick, ref } from 'vue'
import type { Component } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { answerCommission, stopCommission } from '@/api/console'
import type { BoardAsk } from '@/api/console'
import { i18n } from '@/i18n'
import { AGENCY_SIZE, AGENCY_WINDOW, openAgency } from '@/utils/openAgency'
import AskCard from './components/AskCard.vue'
import ComposerBox from './components/ComposerBox.vue'
import ProcessGroup from './components/ProcessGroup.vue'
import ProseText from './components/ProseText'
import TurnTail from './components/TurnTail.vue'
import { DETAIL } from './detail'
import fixture from './fixtures/sessions.json'
import dsh from './fixtures/journal-dsh.json'
import asking from './fixtures/journal-dsh-asking.json'
import stuck from './fixtures/journal-dsh-stuck.json'
import runtimes from './fixtures/runtimes.json'
import { openStream } from './journal/client'
import { turnView } from './journal/turns'
import type { AskEntry, JournalEntry, KindAbilities, SessionRow, ToolEntry } from './journal/types'
import { AGENCY_WORDS, provideWords, russianForm } from './words'

vi.mock('@/api/console', async (load) => ({
  ...(await load<typeof import('@/api/console')>()),
  answerCommission: vi.fn(async () => ({ success: true })),
  stopCommission: vi.fn(async () => ({ status: 'cancelled' })),
}))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

const row = fixture.sessions[0] as unknown as SessionRow
const ABLE = runtimes.runtimes[0]!.capabilities as KindAbilities
const DSH = runtimes.runtimes[1]!.capabilities as KindAbilities
let unmount: (() => void) | null = null
/** Mounts a component as the agency's window does: with its words. */
function show(component: Component, props: Record<string, unknown>, provided: [symbol, unknown][] = []) {
  const live = ref(props)
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp(defineComponent({ setup: () => { provideWords(); return () => h(component, live.value) } }))
  app.config.globalProperties.$t = i18n.global.t
  for (const [key_, value] of provided) app.provide(key_, value)
  // Element Plus's list opens in a layer of its own; what is in it is what is tested here.
  app.component('ElDropdown', defineComponent({ emits: ['command'], setup: (_, { slots }) => () => h('div', [slots.default?.(), slots.dropdown?.()]) }))
  app.component('ElDropdownMenu', defineComponent({ setup: (_, { slots }) => () => h('ul', slots.default?.()) }))
  app.component('ElDropdownItem', defineComponent({ props: ['command'], setup: (_, { slots }) => () => h('li', slots.default?.()) }))
  app.use(i18n)
  app.use(createPinia())
  app.mount(host)
  unmount = () => { app.unmount(); host.remove() }
  return { host, set: async (more: Record<string, unknown>) => { live.value = { ...live.value, ...more }; await nextTick() } }
}
const get = (host: HTMLElement, id: string) => host.querySelector<HTMLElement>(`[data-testid="${id}"]`)
const key = (host: HTMLElement, name: string, more: KeyboardEventInit = {}) => host.dispatchEvent(new KeyboardEvent('keydown', { key: name, bubbles: true, cancelable: true, ...more }))
const settle = async () => { for (let at = 0; at < 6; at += 1) await Promise.resolve(); await nextTick() }

beforeEach(() => { vi.clearAllMocks() })
afterEach(() => { unmount?.(); unmount = null; vi.useRealTimers() })

describe('the words', () => {
  const leaves = (value: unknown, at = ''): [string, string][] =>
    typeof value === 'string' ? [[at, value]] : Object.entries(value as object).flatMap(([name, each]) => leaves(each, at ? `${at}.${name}` : name))
  const blanks = (text: string) => [...new Set([...text.matchAll(/\{(\w+)\}/g)].map((found) => found[1]))].sort()
  const english = new Map(leaves(AGENCY_WORDS['en-US']))
  it.each(Object.keys(AGENCY_WORDS) as (keyof typeof AGENCY_WORDS)[])('%s has every word, with the same blanks', (locale) => {
    const mine = new Map(leaves(AGENCY_WORDS[locale]))
    expect([...mine.keys()].sort()).toEqual([...english.keys()].sort())
    for (const [name, text] of mine) {
      expect(text.trim(), name).not.toBe('')
      // Each form of a counted word may leave the number out ("1 file"), none may bring in a blank nobody fills.
      const allowed = new Set([...blanks(english.get(name)!), ...(english.get(name)!.includes('|') ? ['count'] : [])])
      for (const blank of blanks(text)) expect(allowed.has(blank!), `${name}: {${blank}}`).toBe(true)
      expect(/主人|master|ご主人|주인|хозяин/i.test(text), name).toBe(false)
    }
  })
  it('counts in Russian', () => {
    expect([1, 2, 5, 11, 12, 21, 22, 25, 111].map((count) => russianForm(count, 3))).toEqual([0, 1, 2, 2, 2, 0, 1, 2, 2])
  })
})

describe('a question in the place of the input', () => {
  const permission: BoardAsk = {
    id: 'q1', kind: 'permission', category: 'run_command', options: ['once', 'session', 'always', 'deny'],
    detail: { command: `rm -r ${'very/long/'.repeat(60)}`, cwd: 'D:\\搬家', reason: '里面是上周的草稿' },
  }
  const card = (ask: BoardAsk, more: Record<string, unknown> = {}) => show(AskCard, { row, ask, commission: 'c-2', quiet: 0, ...more })

  it('shows a command whole, one lit answer, and the rest behind a word', async () => {
    const { host } = card(permission)
    expect(get(host, 'ask-whole')!.textContent).toContain((permission.detail!.command as string).trim())
    expect(host.querySelectorAll('.nk-btn--primary')).toHaveLength(1)
    expect(get(host, 'ask-main')!.textContent).toBe('只这一次')
    expect(host.querySelectorAll('[data-answer]')).toHaveLength(0)
    get(host, 'ask-more')!.click()
    await nextTick()
    expect([...host.querySelectorAll<HTMLElement>('[data-answer]')].map((each) => each.dataset.answer)).toEqual(['session', 'always', 'stop'])
  })
  it('answers by the keys: Enter allows once, Escape refuses', async () => {
    const { host } = card(permission)
    key(get(host, 'ask-card')!, 'Enter')
    await settle()
    expect(answerCommission).toHaveBeenLastCalledWith('c-2', expect.objectContaining({ choice: 'once', question_id: 'q1' }))
    key(get(host, 'ask-card')!, 'Escape')
    await settle()
    expect(answerCommission).toHaveBeenLastCalledWith('c-2', expect.objectContaining({ choice: 'deny' }))
  })
  it('lets keys go by for a moment where the user was typing', async () => {
    vi.useFakeTimers()
    const { host } = card(permission, { quiet: 600 })
    key(get(host, 'ask-card')!, 'Enter')
    await settle()
    expect(answerCommission).not.toHaveBeenCalled()
    vi.advanceTimersByTime(601)
    key(get(host, 'ask-card')!, 'Enter')
    await settle()
    expect(answerCommission).toHaveBeenCalledTimes(1)
  })
  it('refuses first and stops it then', async () => {
    const { host } = card(permission)
    get(host, 'ask-more')!.click()
    await nextTick()
    host.querySelector<HTMLElement>('[data-answer="stop"]')!.click()
    await settle()
    expect(answerCommission).toHaveBeenCalledWith('c-2', expect.objectContaining({ choice: 'deny' }))
    expect(stopCommission).toHaveBeenCalledWith('c-2')
    expect(vi.mocked(answerCommission).mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(stopCommission).mock.invocationCallOrder[0]!)
  })
  it('does not stop it when the refusal was not taken', async () => {
    vi.mocked(answerCommission).mockRejectedValueOnce({ response: { data: { detail: { code: 'not_taken' } } } })
    const { host } = card(permission)
    get(host, 'ask-more')!.click()
    await nextTick()
    host.querySelector<HTMLElement>('[data-answer="stop"]')!.click()
    await settle()
    expect(stopCommission).not.toHaveBeenCalled()
    expect(host.querySelector('[role="alert"]')!.textContent).not.toBe('')
  })
  it('never offers for good what cannot be taken back', async () => {
    const { host } = card({ ...permission, detail: { ...permission.detail, irreversible: true } })
    expect(get(host, 'ask-main')!.className).toContain('nk-btn--danger')
    get(host, 'ask-more')!.click()
    await nextTick()
    expect([...host.querySelectorAll<HTMLElement>('[data-answer]')].map((each) => each.dataset.answer)).toEqual(['stop'])
  })
  it('puts several questions one at a time, and sends all answers at the last', async () => {
    const { host } = card({
      id: 'q2', kind: 'questions', questions: [
        { question: '按哪天截？', options: [{ label: '周五' }, { label: '周日' }] },
        { question: '要哪几栏？', multi_select: true, options: [{ label: '进度' }, { label: '问题' }, { label: '下周' }] },
        { question: '发给谁？', options: [{ label: '小组' }] },
      ],
    })
    const ask = get(host, 'ask-card')!
    expect(get(host, 'ask-page')!.textContent).toBe('1 / 3')
    expect((get(host, 'ask-main') as HTMLButtonElement).disabled).toBe(true)
    key(ask, '2')
    await nextTick()
    expect(host.querySelector('[data-option="周日"]')!.getAttribute('aria-checked')).toBe('true')
    get(host, 'ask-main')!.click()
    await nextTick()
    key(ask, '1')
    key(ask, '3')
    await nextTick()
    get(host, 'ask-main')!.click()
    await nextTick()
    host.querySelector<HTMLElement>('[data-option="own"]')!.click()
    await nextTick()
    const field = get(host, 'ask-words') as HTMLTextAreaElement
    field.value = '发给全公司'
    field.dispatchEvent(new Event('input'))
    await nextTick()
    expect(answerCommission).not.toHaveBeenCalled()
    get(host, 'ask-main')!.click()
    await settle()
    expect(answerCommission).toHaveBeenCalledWith('c-2', { text: '3. 发给全公司', choice: undefined, note: undefined, selected: { 0: ['周日'], 1: ['进度', '下周'] }, question_id: 'q2' })
  })
  it('agrees to a plan only while it is unfolded', async () => {
    const { host } = card({
      id: 'q3', kind: 'questions', plan_approval: true, plan_text: '# 计划\n\n1. 先量\n2. 再搬', plan_title: '搬家',
      questions: [{ question: '看看这份计划', options: [{ value: 'approve_keep', label: '照办', role: 'approve' }, { value: 'revise', label: '改一改', role: 'revise' }] }],
    })
    expect(host.querySelector('.ask__plan')!.textContent).toContain('先量')
    host.querySelector<HTMLElement>('[data-option="approve_keep"]')!.click()
    await nextTick()
    expect((get(host, 'ask-main') as HTMLButtonElement).disabled).toBe(false)
    host.querySelector<HTMLElement>('.ask__fold')!.click()
    await nextTick()
    expect((get(host, 'ask-main') as HTMLButtonElement).disabled).toBe(true)
    host.querySelector<HTMLElement>('[data-option="revise"]')!.click()
    await nextTick()
    expect((get(host, 'ask-main') as HTMLButtonElement).disabled).toBe(false)
  })
})

describe('the input', () => {
  const box = (more: Record<string, unknown> = {}) => {
    const sent: unknown[][] = []
    const made = show(ComposerBox, {
      name: '猫小弟', busy: false, abilities: ABLE, stopping: false, modelValue: '排一下', onSend: (...args: unknown[]) => sent.push(args), ...more,
    })
    return { ...made, sent }
  }
  it('sends a new thing to do to one that has nothing in hand, and offers no way to stop it', () => {
    const { host, sent } = box()
    expect(get(host, 'composer-stop')).toBeNull()
    key(get(host, 'composer-field')!, 'Enter')
    expect(sent).toEqual([['排一下', 'start']])
  })
  it('sends nothing by the Enter that picks a word, nor by Shift and Enter', () => {
    const { host, sent } = box()
    key(get(host, 'composer-field')!, 'Enter', { isComposing: true })
    key(get(host, 'composer-field')!, 'Enter', { shiftKey: true })
    expect(sent).toEqual([])
  })
  it('offers at work only what its kind can do', async () => {
    const { host, sent, set } = box({ busy: true })
    expect([...host.querySelectorAll<HTMLElement>('[data-pick]')].map((each) => each.dataset.pick)).toEqual(['tell', 'redirect', 'aside'])
    await set({ abilities: DSH })
    expect(host.querySelectorAll('[data-pick]')).toHaveLength(0)
    expect(host.querySelector('.box__way')!.textContent).toBe('插句话')
    await set({ abilities: { ...DSH, steer_mid_turn: false } })
    expect(host.querySelector('.box__way')!.textContent).toBe('排在后面说')
    get(host, 'composer-send')!.click()
    expect(sent).toEqual([['排一下', 'tell']])
  })
  it('is lit only when there is something to send', () => {
    const { host } = box({ modelValue: '  ' })
    expect(get(host, 'composer-send')!.className).not.toContain('is-lit')
    expect((get(host, 'composer-send') as HTMLButtonElement).disabled).toBe(true)
  })
})

describe('a process', () => {
  const tools = (dsh.entries as unknown as ToolEntry[]).filter((entry) => entry.type === 'tool')
  const steps = Array.from({ length: 9 }, (_, at) => ({ ...tools[0]!, id: `s${at}`, subject: `f${at}` }))
  const block = { kind: 'process' as const, id: 'process:s0', steps }
  it('shows the last six steps while it goes on, and folds the moment it is done', async () => {
    const { host, set } = show(ProcessGroup, { block, end: null })
    expect(host.querySelectorAll('.step')).toHaveLength(6)
    expect(get(host, 'process-before')!.textContent).toBe('前面还有 3 步')
    await set({ end: 'done' })
    expect(get(host, 'process')!.dataset.open).toBe('false')
  })
  it('stays open when it was stopped, and as the user left it', async () => {
    const { host, set } = show(ProcessGroup, { block, end: null })
    await set({ end: 'stopped' })
    expect(get(host, 'process')!.dataset.open).toBe('true')
    const head = host.querySelector<HTMLElement>('.process__head')!
    head.click()
    head.click()
    await set({ end: 'done' })
    expect(get(host, 'process')!.dataset.open).toBe('true')
  })
  it('has the other two amounts of detail ready: no thoughts and nothing to open, or everything open', () => {
    const thought = { type: 'thinking', id: 't', at: 0, ended_at: 2, text: '先想想', full: null }
    const mixed = { ...block, steps: [thought, ...steps.slice(0, 2)] }
    const brief = show(ProcessGroup, { block: mixed, end: null }, [[DETAIL as symbol, ref('brief')]])
    expect([...brief.host.querySelectorAll<HTMLElement>('.step')].map((each) => each.dataset.step)).toEqual(['tool', 'tool'])
    expect(brief.host.querySelector('.step button')).toBeNull()
    unmount?.()
    const full = show(ProcessGroup, { block: mixed, end: 'done' }, [[DETAIL as symbol, ref('full')]])
    expect(get(full.host, 'process')!.dataset.open).toBe('true')
    expect(full.host.textContent).toContain('先想想')
  })
  it('says what was done in a line', () => {
    const { host } = show(ProcessGroup, { block: { ...block, steps: [...tools.slice(0, 6), ...tools.slice(-1)] }, end: 'done' })
    expect(host.querySelector('.process__what')!.textContent).toBe('看了 4 个文件，搜了 2 次，跑了 1 条命令')
  })
})

describe('what is asked for', () => {
  const ask = asking.entries.find((entry) => entry.type === 'ask') as unknown as AskEntry
  const isCode = (entry: AskEntry) => {
    const { host } = show(ProcessGroup, { block: { kind: 'process', id: 'p', steps: [entry] }, end: null, waiting: true })
    return host.querySelector('.step__what')!.classList.contains('is-code')
  }
  it('stands in the letters it is typed in where it is a command or a path, by what kind of thing it is', () => {
    expect(isCode(ask)).toBe(true)
    unmount?.()
    expect(isCode({ ...ask, tool_kind: 'plugin', summary: '记一笔' })).toBe(false)
    unmount?.()
    expect(isCode({ ...ask, tool_kind: undefined })).toBe(false)
  })
})

describe('why one is stuck', () => {
  const entries = stuck.entries as unknown as JournalEntry[]
  const head = entries.filter((entry) => entry.type === 'turn').pop()!
  const why = (code: string | null, latest: boolean) => {
    const mine = entries.filter((entry) => entry.turn === head.id).map((entry) => (entry.type === 'turn' ? { ...entry, code } : entry))
    const commission = { ...row.commission!, id: head.commission!, status: 'blocked', stuck_on_runtime: { wanted: 'dsh', code, reason: 'as the host wrote it' } }
    const { host } = show(TurnTail, { view: turnView(head.id, mine, [], null, true), row: { ...row, commission }, latest })
    const said = get(host, 'turn-trouble')!.querySelector('p')!.textContent
    unmount?.()
    return said
  }
  it('is said in the page\'s words by its code, and as the host wrote it only where there are none', () => {
    expect(why('runtime_not_installed', true)).toBe('它的程序没装，或者被移走了')
    expect(why('runtime_not_installed', false)).toBe('它的程序没装，或者被移走了')
    expect(why('something_new', true)).toBe('as the host wrote it')
    expect(why(null, true)).toBe('as the host wrote it')
  })
})

describe('the connection', () => {
  class Source extends EventTarget {
    static CLOSED = 2
    static all: Source[] = []
    readyState = 1
    constructor(readonly url: string) { super(); Source.all.push(this) }
    close() { this.readyState = 2 }
    hear(name: string, lastEventId: string) { this.dispatchEvent(new MessageEvent(name, { data: '{}', lastEventId })) }
  }
  const after = (source: Source) => new URL(source.url, 'http://host').searchParams.get('after')
  it('made anew asks to go on from the last thing that was heard', () => {
    vi.useFakeTimers()
    Source.all = []
    vi.stubGlobal('EventSource', Source)
    const handlers = { open: vi.fn(), lost: vi.fn(), sessions: vi.fn(), item: vi.fn(), delta: vi.fn(), ask: vi.fn(), gap: vi.fn() }
    const line = openStream('s-xiaodi', handlers)
    const first = Source.all[0]!
    expect(after(first)).toBeNull()
    first.hear('item', '41')
    // What is only passing carries no number: the browser goes on giving the one before.
    first.hear('delta', '41')
    first.close()
    first.dispatchEvent(new Event('error'))
    vi.advanceTimersByTime(2_000)
    expect(after(Source.all[1]!)).toBe('41')
    line.close()
    const other = openStream('s-zhencha', handlers, line.last())
    expect(after(Source.all[2]!)).toBe('41')
    expect(new URL(Source.all[2]!.url, 'http://host').searchParams.get('session')).toBe('s-zhencha')
    other.close()
    vi.unstubAllGlobals()
  })
})

describe('what a familiar writes', () => {
  it('is never markup of its own', () => {
    const { host } = show(ProseText, { text: '<img src=x onerror="alert(1)"> **粗** <b>x</b>\n\n<script>alert(1)</script>\n\n![图](https://e.test/a.png) [坏](javascript:alert(1)) [好](https://e.test/)' })
    expect(host.querySelector('img, script, b')).toBeNull()
    expect(host.querySelector('strong')!.textContent).toBe('粗')
    expect(host.textContent).toContain('<script>alert(1)</script>')
    expect([...host.querySelectorAll('a')].map((link) => link.getAttribute('href'))).toEqual(['https://e.test/a.png', 'https://e.test/'])
  })
  it('keeps the nodes of what stands while more is written', async () => {
    const { host, set } = show(ProseText, { text: '第一段\n\n第二' })
    const first = host.querySelector('p')
    await set({ text: '第一段\n\n第二段，写完了' })
    expect(host.querySelector('p')).toBe(first)
    expect(host.querySelectorAll('p')[1]!.textContent).toBe('第二段，写完了')
  })
})

describe('its window', () => {
  it('only comes to the front when it is there and nobody in particular was asked for', () => {
    const there = { closed: false, focus: vi.fn() }
    const open = vi.spyOn(window, 'open').mockReturnValue(there as unknown as Window)
    openAgency()
    openAgency()
    expect(open).toHaveBeenCalledTimes(1)
    expect(there.focus).toHaveBeenCalledTimes(2)
    openAgency('s-xiaodi')
    expect(open).toHaveBeenCalledTimes(2)
    there.closed = true
    openAgency()
    expect(open).toHaveBeenCalledTimes(3)
  })
  it('is one, found again by its name, of the size the design gives', () => {
    const opened = vi.spyOn(window, 'open').mockReturnValue(null)
    vi.spyOn(window, 'screen', 'get').mockReturnValue({ availWidth: 2560, availHeight: 1400 } as Screen)
    openAgency('a b')
    expect(opened).toHaveBeenCalledWith(expect.stringMatching(/agency\/s\/a%20b$/), AGENCY_WINDOW, `popup,width=1440,height=900,left=560,top=250`)
    vi.spyOn(window, 'screen', 'get').mockReturnValue({ availWidth: 1000, availHeight: 700 } as Screen)
    openAgency()
    expect(opened.mock.lastCall![2]).toContain(`width=${AGENCY_SIZE.minWidth},height=${AGENCY_SIZE.minHeight}`)
  })
})
