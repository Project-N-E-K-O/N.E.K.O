// @vitest-environment happy-dom
import { createPinia } from 'pinia'
import { createApp, defineComponent, h, markRaw, nextTick, ref } from 'vue'
import type { Component } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { answerCommission } from '@/api/console'
import type { BoardAsk } from '@/api/console'
import { askFacts } from '@/components/power/ask'
import type { GivenAnswer } from '@/components/power/ask'
import { sendAnswer } from '@/components/power/useAskAnswers'
import { i18n } from '@/i18n'
import { AGENCY_SIZE, AGENCY_WINDOW, openAgency } from '@/utils/openAgency'
import { askLine, askTitle } from './asks'
import AskCard from './components/AskCard.vue'
import ComposerBox from './components/ComposerBox.vue'
import ProcessGroup from './components/ProcessGroup.vue'
import ProseText from './components/ProseText'
import StepDetail from './components/StepDetail.vue'
import TurnBlock from './components/TurnBlock.vue'
import TurnTail from './components/TurnTail.vue'
import { DETAIL } from './detail'
import fixture from './fixtures/sessions.json'
import dsh from './fixtures/journal-dsh.json'
import asking from './fixtures/journal-dsh-asking.json'
import stuck from './fixtures/journal-dsh-stuck.json'
import runtimes from './fixtures/runtimes.json'
import MadeList from './board/MadeList.vue'
import { SESSION, VIEW } from './here'
import { getWhole, openStream } from './journal/client'
import { openJournal } from './journal/journal'
import { measured } from './lengths'
import { turnView } from './journal/turns'
import type { AskEntry, BriefEntry, JournalEntry, KindAbilities, SessionRow, ToolEntry, TurnOutline } from './journal/types'
import { useRefusals } from './refusals'
import { useAgencyStore } from './store'
import type { KindAccount } from './summon/accounts'
import { checkAccount } from './summon/client'
import { AGENCY_WORDS, provideWords, russianForm } from './words'

vi.mock('@/api/console', async (load) => ({
  ...(await load<typeof import('@/api/console')>()),
  answerCommission: vi.fn(async () => ({ success: true })),
  whatBecameOf: vi.fn(async () => null),
}))
vi.mock('./summon/client', async (load) => ({ ...(await load<typeof import('./summon/client')>()), checkAccount: vi.fn() }))
vi.mock('./journal/client', async (load) => ({ ...(await load<typeof import('./journal/client')>()), getWhole: vi.fn(), startCommission: vi.fn(async () => ({ commission_id: 'c-new' })),
  getSessions: vi.fn(async () => ({ sessions: [], next: null, cursor: 0 })), getKinds: vi.fn(async () => ({ default: 'builtin', runtimes: [] })),
}))
const went = vi.hoisted(() => vi.fn())
vi.mock('vue-router', () => ({ useRouter: () => ({ push: went }) }))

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
  const stopped = vi.fn()
  const answer = (ask: BoardAsk) => async (given: GivenAnswer, andStop: boolean) => {
    await sendAnswer('c-2', given, ask, (key_) => key_)
    if (andStop) stopped()
  }
  const card = (ask: BoardAsk, more: Record<string, unknown> = {}) => show(AskCard, { row, ask, commission: 'c-2', quiet: 0, stopping: false, answer: answer(ask), ...more })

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
    expect(stopped).toHaveBeenCalledTimes(1)
  })
  it('does not stop it when the refusal was not taken', async () => {
    vi.mocked(answerCommission).mockRejectedValueOnce({ response: { data: { detail: { code: 'not_taken' } } } })
    const { host } = card(permission)
    get(host, 'ask-more')!.click()
    await nextTick()
    host.querySelector<HTMLElement>('[data-answer="stop"]')!.click()
    await settle()
    expect(stopped).not.toHaveBeenCalled()
    expect(host.querySelector('[role="alert"]')!.textContent).not.toBe('')
  })
  it('lets the next question be answered while the answer to the last one is still on its way', async () => {
    vi.useFakeTimers()
    const given: { text: GivenAnswer; done: () => void }[] = []
    const { host, set } = card(permission, { answer: (text: GivenAnswer) => new Promise<void>((done) => { given.push({ text, done }) }) })
    const main = () => get(host, 'ask-main') as HTMLButtonElement
    main().click()
    await nextTick()
    expect(main().disabled).toBe(true)
    await set({ ask: { ...permission, id: 'q-next' } })
    await vi.advanceTimersByTimeAsync(2_000)
    expect(main().disabled).toBe(false)
    main().click()
    await nextTick()
    expect(given).toHaveLength(2)
    // The first one's reply is not the second one's.
    given[0]!.done()
    await vi.advanceTimersByTimeAsync(10)
    expect(main().disabled).toBe(true)
    given[1]!.done()
    await vi.advanceTimersByTimeAsync(10)
    expect(main().disabled).toBe(false)
  })
  it('never offers for good what cannot be taken back', async () => {
    const { host } = card({ ...permission, detail: { ...permission.detail, irreversible: true } })
    expect(get(host, 'ask-main')!.className).toContain('nk-btn--danger')
    expect(host.querySelector('.ask__keys')!.textContent).not.toContain('Enter')
    get(host, 'ask-more')!.click()
    await nextTick()
    expect([...host.querySelectorAll<HTMLElement>('[data-answer]')].map((each) => each.dataset.answer)).toEqual(['stop'])
  })
  it('says whose settings would be changed, and which', () => {
    const change = (more: Record<string, unknown>): BoardAsk => ({
      id: 'q-whose', kind: 'permission', category: 'self_persona', options: ['once', 'deny'], question: '换一个人设？',
      detail: { setting_change: { setting_key: 'character.persona_preset', risk: 'persona', diffs: [{ field: 'character.persona_preset', before: null, after: 'elegant_butler' }], ...more } },
    })
    const { host } = card(change({ target_name: '小夜' }))
    expect(host.querySelector('.ask__why')!.textContent).toBe(`${i18n.global.t('power.settings.keys.character_persona_preset')} · 小夜`)
    unmount!()
    // Of one that says nothing of the kind, the question itself is all there is.
    const bare = card(change({ setting_key: '', diffs: [] })).host
    expect(bare.querySelector('.ask__why')!.textContent).toContain('换一个人设？')
  })
  it('names a preset the way the character it is for has it', () => {
    const change = (target_gender: string): BoardAsk => ({
      id: 'q-preset', kind: 'permission', category: 'self_persona', options: ['once', 'deny'],
      detail: { setting_change: { setting_key: 'character.persona_preset', risk: 'persona', target_gender, diffs: [{ field: 'character.persona_preset', before: 'elegant_butler', after: 'frail_younger_sister' }] } },
    })
    const said = (target_gender: string) => {
      const { host } = card(change(target_gender))
      const text = get(host, 'ask-changes')!.querySelector('ins')!.textContent
      unmount!()
      return text
    }
    expect(said('male')).toBe(i18n.global.t('power.settings.presets.frail_younger_sister_male'))
    expect(said('female')).toBe(i18n.global.t('power.settings.presets.frail_younger_sister'))
    expect(said('male')).not.toBe(said('female'))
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
  it('sends nothing by letting go of the Enter that opened the field for own words', async () => {
    const given = vi.fn(async () => {})
    const { host } = card({ id: 'q5', kind: 'questions', questions: [{ question: '哪天', options: [{ value: '周六' }, { value: '周日' }] }] }, { answer: given })
    const own = () => host.querySelector<HTMLElement>('[data-option="own"]')!
    own().click()
    await settle()
    const words = get(host, 'ask-words') as HTMLTextAreaElement
    words.value = '下周再说'
    words.dispatchEvent(new Event('input'))
    host.querySelector<HTMLElement>('[data-option="周六"]')!.click()
    await settle()
    // By the keys: Enter goes down on the line, and is let go in the field that has the keys by then.
    own().click()
    await settle()
    const field = get(host, 'ask-words') as HTMLTextAreaElement
    field.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true }))
    await settle()
    expect(given).not.toHaveBeenCalled()
    // Nor where a line was broken before, and Enter let go of before Shift.
    key(field, 'Enter', { shiftKey: true })
    field.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', shiftKey: true, bubbles: true }))
    host.querySelector<HTMLElement>('[data-option="周六"]')!.click()
    await settle()
    key(own(), 'Enter')
    own().click()
    await settle()
    get(host, 'ask-words')!.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true }))
    await settle()
    expect(given).not.toHaveBeenCalled()
    key(get(host, 'ask-words')!, 'Enter')
    get(host, 'ask-words')!.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true }))
    await settle()
    expect(given).toHaveBeenCalledTimes(1)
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
    // Own words may agree to it as well: the host takes "approve_keep" for what it says, typed or pressed.
    host.querySelector<HTMLElement>('[data-option="own"]')!.click()
    await nextTick()
    const field = get(host, 'ask-words') as HTMLTextAreaElement
    field.value = 'approve_keep'
    field.dispatchEvent(new Event('input'))
    await nextTick()
    expect((get(host, 'ask-main') as HTMLButtonElement).disabled).toBe(true)
    host.querySelector<HTMLElement>('.ask__fold')!.click()
    await nextTick()
    expect((get(host, 'ask-main') as HTMLButtonElement).disabled).toBe(false)
  })
})

describe('a plan to be answered in words', () => {
  it('is not sent while the plan is folded away', async () => {
    const ask = { id: 'q4', kind: 'questions', plan_approval: true, plan_text: '# 计划\n\n1. 先量', plan_title: '搬家', questions: [{ question: '看看这份计划', options: [] }] } as unknown as BoardAsk
    const { host } = show(AskCard, { row, ask, commission: 'c-2', quiet: 0, answer: vi.fn() })
    const field = get(host, 'ask-words') as HTMLTextAreaElement
    field.value = '照办'
    field.dispatchEvent(new Event('input'))
    await nextTick()
    const main = get(host, 'ask-main') as HTMLButtonElement
    expect(main.disabled).toBe(false)
    host.querySelector<HTMLElement>('.ask__fold')!.click()
    await nextTick()
    expect(main.disabled).toBe(true)
  })
})

describe('the input', () => {
  const box = (more: Record<string, unknown> = {}) => {
    const sent: unknown[][] = []
    const made = show(ComposerBox, {
      name: '猫小弟', busy: false, abilities: ABLE, stoppable: false, stopping: false, modelValue: '排一下', onSend: (...args: unknown[]) => sent.push(args), ...more,
    })
    return { ...made, sent }
  }
  it('sends a new thing to do to one that has nothing in hand, and offers no way to stop it', () => {
    const { host, sent } = box()
    expect(get(host, 'composer-stop')).toBeNull()
    key(get(host, 'composer-field')!, 'Enter')
    expect(sent).toEqual([['排一下', 'start']])
  })
  it('sends nothing by the Enter that picks a word, nor by Shift and Enter, nor by one that is held down', () => {
    const { host, sent } = box()
    key(get(host, 'composer-field')!, 'Enter', { repeat: true })
    key(get(host, 'composer-field')!, 'Enter', { isComposing: true })
    key(get(host, 'composer-field')!, 'Enter', { shiftKey: true })
    expect(sent).toEqual([])
  })
  it('offers at work only what its kind can do', async () => {
    const { host, sent, set } = box({ busy: true })
    expect([...host.querySelectorAll<HTMLElement>('[data-pick]')].map((each) => each.dataset.pick)).toEqual(['tell', 'redirect', 'aside'])
    await set({ abilities: { ...DSH, steer_mid_turn: true } })
    expect(host.querySelectorAll('[data-pick]')).toHaveLength(0)
    expect(host.querySelector('.box__way')!.textContent).toBe('插句话')
    await set({ abilities: DSH })
    expect(host.querySelector('.box__way')!.textContent).toBe('排在后面说')
    get(host, 'composer-send')!.click()
    expect(sent).toEqual([['排一下', 'tell']])
  })
  it('has a word on what is likely more than is taken at once, before it is sent, and sends it all the same', async () => {
    const { host, sent, set } = box({ modelValue: '把搬家的事理一理。'.repeat(400) })
    expect(get(host, 'composer-long')).toBeNull()
    const much = '把搬家的事理一理。'.repeat(700)
    await set({ modelValue: much })
    expect(get(host, 'composer-long')!.textContent).toBe('可能太长了，分几次说更稳')
    get(host, 'composer-send')!.click()
    expect(sent).toEqual([[much, 'start']])
    // Told more while it is at work, it is given all of it.
    await set({ modelValue: much, busy: true })
    expect(get(host, 'composer-long')).toBeNull()
  })
  it('measures about as the host does, in whatever is written', () => {
    // What the host's own measure comes to (`tests/unit/nekopower/test_session_journal.py` holds these to it).
    for (const [text, told] of [
      ['把厨房那几箱再称一遍，顺便看看有没有漏记的。', 18],
      ['Weigh the boxes in the kitchen again, and see whether any was left out.', 17],
      ['台所の箱をもう一度量って、書き漏れがないか見てください。', 22],
      ['부엌에 있는 상자들을 다시 달아 보고 빠뜨린 것이 없는지 봐 주세요.', 22],
      ['Взвесьте коробки на кухне ещё раз', 11],
    ] as const) {
      expect(measured(text) / told, text).toBeGreaterThan(.7)
      expect(measured(text) / told, text).toBeLessThan(1.4)
    }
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
  it.each(['done', 'closed'])('does not fold away what the keyboard is in: %s', async (end) => {
    const { host, set } = show(ProcessGroup, { block, end: null })
    host.querySelector<HTMLElement>('.step button')!.focus()
    await set({ end })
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

describe('whom a step sent out', () => {
  const base = (dsh.entries as unknown as ToolEntry[]).find((entry) => entry.type === 'tool')!
  const one = (session_id: string, name: string, state: string) => ({ session_id, name, preset: 'general', avatar: 'general', runtime: 'builtin', state })
  const lines = (more: Record<string, unknown>) => {
    const entry = { ...base, id: 'x', tool: 'start_team', tool_kind: 'agent', state: 'ok', subject: '三个房间一起称', args: '', result: '', ...more } as unknown as ToolEntry
    const { host } = show(ProcessGroup, { block: { kind: 'process', id: 'p', steps: [entry] }, end: null })
    return { host, sent: [...host.querySelectorAll<HTMLElement>('[data-testid="step-sent"]')], said: [...host.querySelectorAll<HTMLElement>('.step__line')].map((each) => each.innerText ?? each.textContent) }
  }
  const team = [one('s-a', '书房猫', 'done'), one('s-b', '厨房猫', 'working'), one('', '阳台猫', 'waiting_user')]
  it('is every one of a team, each a way to that one where there is one to go to', () => {
    const { sent, said } = lines({ child: team[0], children: team })
    expect(said).toHaveLength(4)
    expect(said[0]).toMatch(/派了子使魔.*三个房间一起称.*3 只/s)
    expect(sent.map((each) => each.textContent)).toEqual([expect.stringMatching(/书房猫.*办完了/s), expect.stringMatching(/厨房猫.*在忙/s), expect.stringMatching(/阳台猫.*等你回话/s)])
    expect(sent.map((each) => each.tagName)).toEqual(['BUTTON', 'BUTTON', 'DIV'])
    sent[1]!.click()
    sent[2]!.click()
    expect(went.mock.calls).toEqual([[{ name: 'AgencySession', params: { session: 's-b' } }]])
  })
  it('is the one line where it is one, a team of one as well', () => {
    for (const more of [{ child: team[0] }, { child: team[0], children: [team[0]] }]) {
      const { said } = lines(more)
      expect(said).toEqual([expect.stringMatching(/派给书房猫.*三个房间一起称.*办完了/s)])
      unmount?.()
    }
  })
})

describe('what came of a step', () => {
  const base = (dsh.entries as unknown as ToolEntry[]).find((entry) => entry.type === 'tool')!
  it('is not said to have changed what it could not change; a command that failed was run', () => {
    for (const [tool_kind, state, said] of [['edit', 'failed', '没改成'], ['write', 'failed', '没写成'], ['edit', 'ok', '改了'], ['shell', 'failed', '跑了']] as const) {
      const { host } = show(ProcessGroup, { block: { kind: 'process', id: 'p', steps: [{ ...base, tool_kind, state }] }, end: null })
      expect(host.querySelector('.step__verb')!.textContent, `${tool_kind} ${state}`).toBe(said)
      unmount?.()
    }
  })
  it('leads nowhere but to the web', () => {
    const links = ['https://e.test/a', 'javascript:alert(1)', 'data:text/html,x', '/ui/'].map((url) => ({ title: url, url }))
    const { host } = show(StepDetail, { entry: { ...base, files: [], links } })
    expect([...host.querySelectorAll('a')].map((link) => link.getAttribute('href'))).toEqual(['https://e.test/a'])
    expect(host.querySelectorAll('li')).toHaveLength(4)
  })
  it('is said beside the changes: why an edit failed, what a command wrote; of an edit that went well they say it all', async () => {
    const files = [{ path: 'a.md', status: 'modified', added: 1, deleted: 1, patch: '@@ -1 +1 @@\n-旧的一行\n+新的一行\n' }]
    const edit = { ...base, tool_kind: 'edit', state: 'failed', args: '{"path": "a.md"}', result: 'ERROR: text not found', files, links: undefined } as ToolEntry
    const { host, set } = show(StepDetail, { entry: edit })
    expect(host.textContent).toContain('ERROR: text not found')
    expect(get(host, 'step-diff')!.textContent).toContain('新的一行')
    await set({ entry: { ...edit, state: 'ok', result: 'The file has been updated.' } })
    expect(get(host, 'step-output')).toBeNull()
    expect(get(host, 'step-diff')).not.toBeNull()
    await set({ entry: { ...edit, tool_kind: 'shell', state: 'ok', args: 'python tidy.py', result: '排好了 14 箱' } })
    expect(get(host, 'step-output')!.textContent).toContain('排好了 14 箱')
    expect(get(host, 'step-diff')).not.toBeNull()
  })
  it('is said beside the links where a search of the web broke off', async () => {
    const web = { ...base, tool_kind: 'web', state: 'failed', args: '搬家', result: '连接断了', files: [], links: [{ title: '一篇', url: 'https://e.test/a' }] } as ToolEntry
    const { host, set } = show(StepDetail, { entry: web })
    expect(host.textContent).toContain('连接断了')
    expect(host.querySelectorAll('li')).toHaveLength(1)
    await set({ entry: { ...web, state: 'ok' } })
    expect(get(host, 'step-output')).toBeNull()
  })
  it('is read whole of the session the page is of, once it is finished: until then it still changes', async () => {
    const full = { commission: 'c-1', seq: 7, field: 'result', size: 900 }
    vi.mocked(getWhole).mockResolvedValue({ text: '全文', next: null, size: 900 })
    const entry = { ...base, files: [], args: '', result: '开头', result_full: full, ended_at: null }
    const { host, set } = show(StepDetail, { entry }, [[SESSION as symbol, 's-mine']])
    expect(get(host, 'read-whole')).toBeNull()
    await set({ entry: { ...entry, ended_at: 9, result: '结尾' } })
    get(host, 'read-whole')!.click()
    await settle()
    expect(getWhole).toHaveBeenCalledWith('s-mine', full, 0)
    expect(host.textContent).toContain('全文')
    // Read to its end, there is no empty line under it.
    expect(host.querySelector('.nk-code__foot')).toBeNull()
  })
})

describe('between two turns', () => {
  it('nothing goes unsaid, an error least of all', () => {
    const base = { cursor: 9, at: 1, turn: null, commission: null }
    for (const entry of [
      { ...base, type: 'notice', id: 'n1', code: 'something_new', level: 'error', detail: '磁盘满了' },
      { ...base, type: 'notice', id: 'n2', code: 'woken', level: 'info' },
      { ...base, type: 'compacted', id: 'n3', tokens_before: 9, summary: 's' },
    ] as unknown as JournalEntry[]) {
      const journal = openJournal('s')
      journal.put(entry)
      const { host } = show(TurnBlock, { hold: markRaw(journal.turns.value[0]!), row, latest: false, fresh: false })
      expect(host.querySelectorAll('.note'), entry.id).toHaveLength(1)
      if (entry.id === 'n1') expect(host.textContent).toContain('磁盘满了')
      unmount?.()
      journal.close()
    }
  })
})

it('what the user said to one that waits for its turn is there meanwhile', () => {
  const journal = openJournal('s')
  const word = { type: 'brief', id: 'b1', cursor: 9, rev: 9, at: 1, turn: null, commission: 'c', from: 'user', human: true, unheard: true, text: '先称厨房那几箱' } as const
  journal.put(word)
  const back = vi.fn()
  const waits = { ...row, commission: { ...row.commission!, id: 'c', status: 'queued' } }
  const { host, set } = show(TurnBlock, { hold: markRaw(journal.turns.value[0]!), row: waits, latest: false, fresh: false, onBack: back })
  expect(get(host, 'brief')!.textContent).toMatch(/你.*先称厨房那几箱/s)
  expect(get(host, 'brief-queued')).toBeNull()
  return set({ queued: true }).then(async () => {
    expect(get(host, 'brief-queued')!.textContent).toBe('在排队放回输入框')
    get(host, 'brief-queued')!.querySelector('button')!.click()
    // The second of a double click: by then it may be on another one.
    get(host, 'brief-queued')!.querySelector('button')!.dispatchEvent(new MouseEvent('click', { bubbles: true, detail: 2 }))
    expect(back.mock.calls).toEqual([[expect.objectContaining({ id: 'b1' })]])
    await set({ taking: true })
    expect(get(host, 'brief-queued')!.querySelector('button')!.disabled).toBe(true)
    // Its session is at another one meanwhile, which it stands behind.
    await set({ taking: false, row: { ...waits, commission: { ...waits.commission, id: 'another', status: 'working' } } })
    expect(get(host, 'brief-queued')!.textContent).toBe('在排队放回输入框')
    // Said before it was at work last, its familiar may have it: it waits as well, and nothing is offered that the host would refuse.
    const { unheard: _heard, ...had } = word
    journal.put({ ...had, rev: 10 })
    await set({ taking: false })
    expect(get(host, 'brief-queued')!.textContent).toBe('在排队')
    // What it was given is another matter: that is all of it, which is stopped.
    journal.put({ ...had, given: true, rev: 11 })
    await set({ taking: false })
    expect(get(host, 'brief-queued')!.textContent).toBe('在排队放回输入框')
    journal.close()
  })
})
it('what the user said to one at work and it did not hear yet says so where it stands, and can be taken back', async () => {
  const journal = openJournal('s')
  const at = (id: string, cursor: number, more: object) => ({ id, cursor, rev: cursor, at: cursor, turn: 't1', commission: 'c', ...more }) as JournalEntry
  const word = (id: string, cursor: number, more: object = {}) => at(id, cursor, { type: 'brief', from: 'user', human: true, text: `${id} 的话`, ...more })
  journal.put(at('t1', 1, { type: 'turn', ended_at: null, end: null }))
  // Before it did anything, and in the midst of what it does; one it heard, and one that was taken back.
  for (const entry of [word('b1', 2, { unheard: true }), at('r1', 3, { type: 'reply', text: '在称了' }), word('b2', 4, { unheard: true }), word('b3', 5), word('b4', 6, { gone: true, text: '' })]) journal.put(entry)
  const back = vi.fn()
  const working = { ...row, commission: { ...row.commission!, id: 'c', status: 'working' } }
  const { host, set } = show(TurnBlock, { hold: markRaw(journal.turns.value[0]!), row: working, latest: true, fresh: false, onBack: back })
  const lines = () => [...host.querySelectorAll<HTMLElement>('[data-testid="brief-unheard"]')]
  expect([...host.querySelectorAll('[data-testid="brief"]')].map((each) => each.textContent!.replace(/^.*?(?=b\d)/s, ''))).toEqual([
    'b1 的话还没听到放回输入框', 'b2 的话还没听到放回输入框', 'b3 的话',
  ])
  lines()[1]!.querySelector('button')!.click()
  expect(back.mock.calls).toEqual([[expect.objectContaining({ id: 'b2' })]])
  await set({ taking: true })
  expect(lines().every((line) => line.querySelector('button')!.disabled)).toBe(true)
  // It hears it: that is all there is to say. Nor is anybody about to hear what was said to one that is over, or to another one.
  journal.put(word('b2', 4, { rev: 9 }))
  await set({ taking: false })
  expect(lines()).toHaveLength(1)
  await set({ row: { ...working, commission: { ...working.commission, status: 'failed' } } })
  expect(lines()).toHaveLength(0)
  await set({ row: { ...working, commission: { ...working.commission, id: 'c2' } } })
  expect(lines()).toHaveLength(0)
  journal.close()
})
it('what the user said and nobody heard says so once that is over, and can be said again', async () => {
  const journal = openJournal('s')
  const at = (id: string, cursor: number, more: object) => ({ id, cursor, rev: cursor, at: cursor, turn: 't1', commission: 'c', ...more }) as JournalEntry
  const word = (id: string, cursor: number, more: object = {}) => at(id, cursor, { type: 'brief', from: 'user', human: true, text: `${id} 的话`, ...more })
  const head = (end: string, rev = 1) => at('t1', 1, { type: 'turn', ended_at: 9, end, rev, reason: '没有回音' })
  for (const entry of [head('failed'), word('b1', 2), at('r1', 3, { type: 'reply', text: '在称了' }), word('b2', 4, { unsaid: true }), word('b3', 5, { unsaid: true })]) journal.put(entry)
  const again = vi.fn()
  const over = (status: string) => ({ ...row, commission: { ...row.commission!, id: 'c', status } })
  const { host, set } = show(TurnBlock, { hold: markRaw(journal.turns.value[0]!), row: over('failed'), latest: true, fresh: false, onAgainSaid: again })
  const lines = () => [...host.querySelectorAll<HTMLElement>('[data-testid="brief-unsaid"]')].map((line) => line.textContent)
  expect(lines()).toEqual(['没听到', '没听到'])
  // To try again is another thing, which is told what this one did not hear.
  expect(get(host, 'turn-unsaid')!.textContent).toContain('还有 2 句它没听到，再试一次会一起说')
  get(host, 'turn-unsaid-back')!.click()
  expect(again.mock.calls).toEqual([[['b2 的话', 'b3 的话']]])
  useAgencyStore().sayAgain(row.id, ['b2 的话', 'b3 的话'])
  await set({ latest: true })
  expect(useAgencyStore().drafts[row.id]).toBe('b2 的话\nb3 的话')
  expect((get(host, 'turn-unsaid-back') as HTMLButtonElement).disabled).toBe(true)
  // Taken up by one of the house it goes on as the same thing, which has them told.
  await set({ row: { ...over('blocked'), commission: { ...over('blocked').commission, stuck_on_runtime: { wanted: 'dsh', reason: 'gone' } } } })
  expect(get(host, 'turn-unsaid')!.textContent).toBe('还有 2 句它没听到，改用家里的办会一起说')
  // So it does where its sign-in is gone; to give it to another instead leaves the rest behind, and that way stands there as well.
  const gone = { ...over('blocked'), commission: { ...over('blocked').commission, stuck_on_runtime: { wanted: 'dsh', reason: 'gone', code: 'account_gone', builtin: true } } }
  await set({ row: gone })
  expect([get(host, 'trouble-another'), get(host, 'trouble-house')].every(Boolean)).toBe(true)
  expect(get(host, 'turn-unsaid')!.textContent).toBe('还有 2 句它没听到，改用家里的办会一起说放回输入框')
  await set({ row: { ...gone, parent_id: 'above' } })
  expect(get(host, 'trouble-another')).toBeNull()
  expect(get(host, 'turn-unsaid')!.textContent).toBe('还有 2 句它没听到，改用家里的办会一起说')
  await set({ latest: false, row: over('failed') })
  expect(get(host, 'turn-unsaid')!.textContent).toContain('还有 2 句它没听到放回输入框')
  // Done, there is no card: each has the way back beside it.
  journal.put(head('done', 9))
  useAgencyStore().drafts[row.id] = ''
  await set({ row: over('done') })
  expect(lines()).toEqual(['没听到放回输入框', '没听到放回输入框'])
  host.querySelector<HTMLElement>('[data-testid="brief-unsaid"] button')!.click()
  expect(again).toHaveBeenLastCalledWith(['b2 的话'])
  journal.close()
})
it('an answer nobody heard is told as well, and what was said before it began has a way back once nothing says it again', async () => {
  const journal = openJournal('s')
  const at = (id: string, cursor: number, more: object) => ({ id, cursor, rev: cursor, at: cursor, turn: 't1', commission: 'c', ...more }) as JournalEntry
  journal.put(at('t1', 1, { type: 'turn', ended_at: 9, end: 'failed', reason: '没有回音' }))
  journal.put(at('b1', 2, { type: 'brief', from: 'user', human: true, text: '排一下清单' }))
  journal.put(at('b2', 3, { type: 'brief', from: 'user', human: true, text: '编号也写上', unsaid: true }))
  journal.put(at('q1', 4, { type: 'ask', question_id: 'q', kind: 'questions', summary: '周报按哪天截？', state: 'answered', answer: '周五', unsaid: true }))
  const again = vi.fn()
  const { host, set } = show(TurnBlock, { hold: markRaw(journal.turns.value[0]!), row: { ...row, commission: { ...row.commission!, id: 'c', status: 'failed' } }, latest: true, fresh: false, onAgainSaid: again })
  expect(host.querySelector('[data-step="ask"]')!.textContent).toContain('周五没听到')
  // "Try again" says the last of what it was told before it began: only the answer is left.
  expect(get(host, 'turn-unsaid')!.textContent).toContain('还有 1 句它没听到，再试一次会一起说')
  await set({ latest: false })
  expect(get(host, 'turn-unsaid')!.textContent).toContain('还有 2 句它没听到放回输入框')
  get(host, 'turn-unsaid-back')!.click()
  expect(again.mock.calls).toEqual([[['编号也写上', '周五']]])
  // Done all the same there is no card: what was said has the way back beside it, and the answer one of its own.
  journal.put(at('t1', 1, { type: 'turn', ended_at: 9, end: 'done', rev: 9 }))
  await set({ row: { ...row, commission: { ...row.commission!, id: 'c', status: 'done' } } })
  expect(get(host, 'turn-trouble')).toBeNull()
  expect(get(host, 'turn-unsaid')!.textContent).toBe('还有 1 句它没听到放回输入框')
  get(host, 'turn-unsaid-back')!.click()
  expect(again).toHaveBeenLastCalledWith(['周五'])
  // Words that merely stand within others were not put back yet.
  const store = useAgencyStore()
  store.drafts[row.id] = '别忘了周五'
  store.sayAgain(row.id, ['周五'])
  store.sayAgain(row.id, ['周五'])
  expect(store.drafts[row.id]).toBe('别忘了周五\n周五')
  journal.close()
})
it('what was not heard is still offered where only the beginning of what was said since is here', () => {
  const long = '甲'.repeat(200)
  const at = (id: string, cursor: number, turn: string, more: object) => ({ id, cursor, rev: cursor, at: cursor, turn, commission: turn, ...more }) as JournalEntry
  const early = [at('t1', 1, 't1', { type: 'turn', ended_at: 9, end: 'failed' }), at('b1', 2, 't1', { type: 'brief', from: 'user', human: true, text: long, unsaid: true })]
  const said = at('b2', 11, 't2', { type: 'brief', from: 'user', human: true, text: `${long}乙` })
  const outline = { turn: 't2', commission: 't2', first: 10, last: 12, at: 10, from: 'user', human: true, brief: long, end: 'done', ended_at: 12, steps: 0, kinds: {} } as unknown as TurnOutline
  const hold = (id: string, entries: JournalEntry[], told: TurnOutline | null, loaded: boolean) => markRaw({ id, entries: ref(entries), view: ref(turnView(id, entries, [], told, loaded)) })
  const store = useAgencyStore(createPinia())
  const since = (...later: ReturnType<typeof hold>[]) => { store.journal = markRaw({ turns: ref([hold('t1', early, null, true), ...later]) }) as unknown as typeof store.journal }
  since(hold('t2', [], outline, false))
  expect(store.isSaidSince('t1', long)).toBe(false)
  since(hold('t2', [said], outline, true))
  expect(store.isSaidSince('t1', long)).toBe(false)
  expect(store.isSaidSince('t1', `${long}乙`)).toBe(true)
  store.journal = null
})
it('what was not heard and was said again since is not offered once more', async () => {
  const journal = openJournal('s')
  const at = (id: string, cursor: number, turn: string, more: object) => ({ id, cursor, rev: cursor, at: cursor, turn, commission: turn, ...more }) as JournalEntry
  const word = (id: string, cursor: number, turn: string, text: string, more: object = {}) => at(id, cursor, turn, { type: 'brief', from: 'user', human: true, text, ...more })
  for (const entry of [at('t1', 1, 't1', { type: 'turn', ended_at: 9, end: 'failed' }), word('b1', 2, 't1', '排一下清单'), word('b2', 3, 't1', '编号也写上', { unsaid: true }), at('r1', 4, 't1', { type: 'reply', text: '在排' }), word('b3', 5, 't1', '编号', { unsaid: true })]) journal.put(entry)
  const { host, set } = show(TurnBlock, { hold: markRaw(journal.turns.value[0]!), row, latest: false, fresh: false })
  useAgencyStore().journal = markRaw(journal)
  await set({ latest: false })
  expect(get(host, 'turn-unsaid')!.textContent).toContain('还有 2 句它没听到')
  // "Try again" said the last it was told before it began. (What merely stands within that is something else.)
  journal.put(at('t2', 6, 't2', { type: 'turn', ended_at: null, end: null }))
  journal.put(word('b4', 7, 't2', '编号也写上'))
  await set({ latest: false })
  expect(get(host, 'turn-unsaid')!.textContent).toContain('还有 1 句它没听到')
  // Neither what somebody else told it nor what the user took back is the user saying it again; to answer it is.
  journal.put(word('b5', 8, 't2', '编号', { from: 'schedule', human: false }))
  journal.put(word('b6', 9, 't2', '编号', { gone: true }))
  await set({ latest: false })
  expect(get(host, 'turn-unsaid')!.textContent).toContain('还有 1 句它没听到')
  journal.put(at('q1', 10, 't2', { type: 'ask', question_id: 'q', kind: 'questions', summary: '还缺什么？', state: 'answered', answer: '编号' }))
  await set({ latest: false })
  expect(get(host, 'turn-unsaid')).toBeNull()
  journal.close()
})
it('what somebody else gave it waits as well, and is not the user\'s to take back', () => {
  const journal = openJournal('s')
  journal.put({ type: 'brief', id: 'b1', cursor: 9, rev: 9, at: 1, turn: null, commission: 'c', from: 'character', human: false, given: true, text: '把清单排一下' })
  const { host } = show(TurnBlock, { hold: markRaw(journal.turns.value[0]!), row, latest: false, fresh: false, queued: true })
  expect(get(host, 'brief-queued')!.textContent).toBe('在排队')
  journal.close()
})

describe('why the host would not', () => {
  it('is said for each of its codes, and as elsewhere for any other', () => {
    const of = (code: string) => {
      const { host } = show(defineComponent({ setup: () => { const why = useRefusals(); return () => h('p', why({ response: { status: 409, data: { detail: { code } } } })) } }), {})
      const said = host.textContent
      unmount?.()
      return said
    }
    expect(['no_room', 'switched_off', 'too_long', 'session_busy', 'not_taking_work', 'begun', 'kept', 'stop_unclosed', 'outside_in_use', 'no_character'].map(of)).toEqual([
      '磁盘空间不够，没法开始', '喵能力关着，没法交代新事情', '太长了，分几次说', '它还在忙上一件，等一下再交代', '这个会话不接新的事情', '它已经开始办了，收不回来', '这句收不回，它会照常听到',
      '记成叫停了，但还有没关掉的，可以再叫停一次', expect.stringContaining('正在别处开着'), expect.stringContaining('不知道是替谁'),
    ])
  })
})

describe('a turn in which nothing is heard for long', () => {
  const START = 1_766_300_000
  const base = { turn: 'c/1', commission: 'c' }
  const line = (host: HTMLElement) => host.querySelector('.turn__writing, .still')?.textContent ?? ''
  /** A minute goes by, and so on: the clock of the window goes along. */
  const wait = async (seconds: number) => { await vi.advanceTimersByTimeAsync(seconds * 1000); await nextTick() }

  it('says how long, in the place of what else it says there, until something comes', async () => {
    vi.useFakeTimers({ now: START * 1000 })
    const journal = openJournal('s')
    const put = (type: string, id: string, cursor: number, more = {}) => journal.put({ ...base, type, id, cursor, rev: cursor, at: Date.now() / 1000, ...more } as unknown as JournalEntry)
    const say = (text: string, offset: number) => journal.add({ session: 's', entry: 'c:3', type: 'reply', ...base, offset, text })
    put('turn', 'c/1', 1, { ended_at: null, end: null })
    put('reply', 'c:3', 3, { text: '' })
    const { host, set } = show(TurnBlock, { hold: markRaw(journal.turns.value[0]!), row, latest: true, fresh: false, since: START })
    say('先看', 0)
    await wait(80)
    say('厨房', 2)
    await wait(1)
    expect(line(host)).toBe('正在写')
    // As long as words come it is writing, however long ago it began.
    await wait(85)
    expect(line(host)).toBe('正在写')
    await wait(10)
    expect(line(host)).toBe('已经 1 分钟没有动静')
    await wait(60)
    expect(line(host)).toBe('已经 2 分钟没有动静')
    // Not of one that is not at work or not listened to, nor of one that is not the last.
    await set({ since: null })
    expect(line(host)).toBe('正在写')
    await set({ since: START, latest: false })
    expect(line(host)).toBe('正在写')
    await set({ latest: true })
    expect(line(host)).toBe('已经 2 分钟没有动静')
    say('的箱子', 4)
    await wait(1)
    expect(line(host)).toBe('正在写')
    // In the midst of a step it is the step that takes long; that it tries again says more than either.
    put('reply', 'c:3', 4, { cursor: 3, text: '先看厨房的箱子' })
    put('tool', 'c:5', 5, { call_id: 'a', tool: 'bash', tool_kind: 'shell', state: 'running', ended_at: null, subject: 'npm ci', args: '', args_full: null, result: '', result_full: null })
    await wait(170)
    expect(line(host)).toBe('')
    await wait(490)
    expect(line(host)).toBe('这一步已经跑了 11 分钟')
    expect(host.querySelector('.still')!.getAttribute('data-still')).toBe('step')
    await wait(3600)
    expect(line(host)).toBe('这一步已经跑了 1 小时 11 分')
    put('retrying', 'c:6', 6)
    await wait(300)
    expect(host.querySelectorAll('.turn__writing, .still')).toHaveLength(1)
    expect(line(host)).toContain('正在重试')
    // Over, there is nothing left to wait for.
    put('turn', 'c/1', 7, { cursor: 1, ended_at: Date.now() / 1000, end: 'stopped' })
    await wait(300)
    expect(line(host)).toBe('')
    journal.close()
  })
})

describe('a turn that could not be read again', () => {
  it('says so also under what was read before, and only as long as something of it is missing', async () => {
    const view = turnView('c-1/1', dsh.entries as unknown as JournalEntry[], [], null, true)
    const again = vi.fn()
    const hold = (loaded: boolean) => markRaw({ id: 'c-1/1', view: ref(view), entries: ref([]), failed: ref(true), loaded: ref(loaded) })
    const { host, set } = show(TurnBlock, { hold: hold(false), row, latest: false, fresh: false, onAgain: again })
    expect(host.querySelector('.reply')).not.toBeNull()
    host.querySelector<HTMLElement>('.turn__failed button')!.click()
    expect(again).toHaveBeenCalledTimes(1)
    await set({ hold: hold(true) })
    expect(host.querySelector('.turn__failed')).toBeNull()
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
  it('is said in the page\'s words where its program stopped, or ours was closed', () => {
    const ended = (more: Record<string, unknown>) => {
      const turn = [{ turn: 't', commission: 'c', at: 1, type: 'turn', id: 't', cursor: 1, ended_at: 2, end: 'failed', ...more }]
      const { host } = show(TurnTail, { view: turnView('t', turn as unknown as JournalEntry[], [], null, true), row, latest: true })
      const said = get(host, 'turn-trouble')!.querySelector('p')!.textContent
      unmount?.()
      return said
    }
    expect(ended({ reason: 'the runtime process exited', code: 'process_exited' })).toBe('它的程序中途断掉了')
    expect(ended({ reason: 'the host process ended before this finished', code: 'host_ended' })).toBe('还没做完，N.E.K.O 就关掉了')
    expect(ended({ reason: 'no such model' })).toBe('no such model')
  })
  it('is said in the page\'s words by its code, and as the host wrote it only where there are none', () => {
    expect(why('runtime_not_installed', true)).toBe('它的程序没装，或者被移走了')
    expect(why('runtime_not_installed', false)).toBe('它的程序没装，或者被移走了')
    expect(why('something_new', true)).toBe('as the host wrote it')
    expect(why(null, true)).toBe('as the host wrote it')
  })
  it('is for the house to take over where the kind does not start, and to carry on where its account is the matter', () => {
    const offered = (code: string, more = {}) => {
      const mine = entries.filter((entry) => entry.turn === head.id)
      const view = { ...turnView(head.id, mine, [], null, true), briefs: [{ text: '排一下' }] } as unknown as ReturnType<typeof turnView>
      const commission = { ...row.commission!, id: head.commission!, status: 'blocked', stuck_on_runtime: { wanted: 'dsh', code, reason: 'x', ...more } }
      const { host } = show(TurnTail, { view, row: { ...row, commission }, latest: true })
      const said = [...host.querySelectorAll('.trouble__acts button')].map((one) => one.textContent!.trim())
      unmount?.()
      return said
    }
    expect(offered('runtime_not_installed')).toEqual(['改用家里的办'])
    expect(offered('account_needs_login', { builtin: true })).toEqual(['去登录', '接着办'])
    expect(offered('account_quota', { builtin: true })).toEqual(['接着办', '另请一只'])
    // With its account gone it is somebody else's; the house's only where nothing was said to it already: no button that is bound to fail.
    expect(offered('account_gone', { builtin: true })).toEqual(['另请一只', '改用家里的办'])
    expect(offered('account_gone', { builtin: false })).toEqual(['另请一只'])
    // The model set up with us: once the user has seen to that, it goes on where it was.
    expect(offered('host_model_free', { builtin: true })).toEqual(['接着办', '改用家里的办'])
    expect(offered('host_model_none', { builtin: false })).toEqual(['接着办'])
  })
})

describe('what a turn handed over', () => {
  const urlOf = (id: string) => expect.stringMatching(new RegExp(`/console/commissions/c%201/artifacts/${id}/content$`))
  const made = [['a0', '动线.webp', 'image/webp'], ['a1', '平面.png', 'IMAGE/PNG; q=1'], ['a2', '标志.svg', 'image/svg+xml'], ['a3', '搬家合同.pdf', 'application/pdf'], ['a4', '说明', 'text/plain']]
    .map(([id, name, mime]) => ({ id: id!, name: name!, mime: mime!, bytes: 2048 }))
  it('is a picture and nothing else where the host gives it out, opened beside the talk; a file has its size under its name', () => {
    const base = { turn: 't', commission: 'c 1', at: 1 }
    const entries = [{ ...base, type: 'turn', id: 't', cursor: 1, ended_at: 2, end: 'done' }, { ...base, type: 'report', id: 'r', cursor: 2, status: 'done', text: 'x', artifacts: made }]
    const look = vi.fn()
    const { host } = show(TurnTail, { view: turnView('t', entries as unknown as JournalEntry[], [], null, true), row, latest: true }, [[VIEW as symbol, look]])
    const said = [...host.querySelectorAll<HTMLElement>('[data-made]')]
    expect([...host.querySelectorAll('img')].map((img) => img.getAttribute('src'))).toEqual(['a0', 'a1'].map(urlOf))
    // What goes with a picture is for who cannot see it.
    expect(said.slice(0, 2).map((each) => each.textContent)).toEqual(['', ''])
    expect(host.querySelector('img')!.getAttribute('alt')).toBe('动线.webp')
    expect(said.slice(2).map((each) => [...each.querySelectorAll('.made__text > span')].map((line) => line.textContent))).toEqual([['标志.svg', 'SVG · 2.0 KB'], ['搬家合同.pdf', 'PDF · 2.0 KB'], ['说明', '2.0 KB']])
    said[1]!.querySelector('button')!.click()
    said[3]!.querySelector('button')!.click()
    expect(look.mock.calls).toEqual([[{ commission: 'c 1', made, at: 'a1', file: false }], [{ commission: 'c 1', made, at: 'a3', file: true }]])
  })
  it('opens larger beside the talk, and from there in a window of its own: that of the system on the desktop', async () => {
    const { host } = show(MadeList, { commission: 'c 1', made })
    expect([...host.querySelectorAll('a')].map((link) => link.getAttribute('href'))).toEqual(['a0', 'a1'].map(urlOf))
    // Named there, and no size beside it either.
    expect(host.querySelector('[data-made="a0"]')!.textContent).toBe('动线.webp')
    const openExternal = vi.fn()
    Object.assign(window, { electronShell: { openExternal } })
    host.querySelector('a')!.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }))
    expect(openExternal).toHaveBeenCalledWith(expect.stringContaining('/artifacts/a0/content'))
    Reflect.deleteProperty(window, 'electronShell')
    // One that cannot be fetched any more is a file like any other.
    host.querySelector('img')!.dispatchEvent(new Event('error'))
    await nextTick()
    expect(host.querySelector('[data-made="a0"] .made__size')!.textContent).toBe('WEBP · 2.0 KB')
  })
})

describe('what can be done about a turn that went wrong', () => {
  const failed = (briefs: string[]) => {
    const base = { turn: 't', commission: 'c', at: 1 }
    const entries = [{ ...base, type: 'turn', id: 't', cursor: 1, ended_at: 2, end: 'failed' }, ...briefs.map((text, at) => ({ ...base, type: 'brief', id: `b${at}`, cursor: 2 + at, from: 'user', human: true, text }))]
    return turnView('t', entries as unknown as JournalEntry[], [], null, true)
  }
  const acts = (briefs: string[], more: Partial<SessionRow> = {}) => {
    const { host } = show(TurnTail, { view: failed(briefs), row: { ...row, ...more }, latest: true })
    const there = get(host, 'trouble-act') !== null
    unmount?.()
    return there
  }
  it('is offered where it can be done: not of one that was put away, nor where it was told nothing', () => {
    expect(acts(['排一下'])).toBe(true)
    expect(acts(['排一下'], { archived: true })).toBe(false)
    expect(acts([])).toBe(false)
    expect(acts([' '])).toBe(false)
  })
})

describe('a turn its sign-in stopped', () => {
  const NOW = Date.now() / 1000
  const stopped = (code: string, more: Record<string, unknown> = {}) => {
    const base = { turn: 't', commission: 'c', at: 1 }
    const entries = [{ ...base, type: 'turn', id: 't', cursor: 1, ended_at: 2, end: 'blocked', reason: 'usage limit reached', code, account: { id: 'acc_1', name: '公司那个号' }, ...more }, { ...base, type: 'brief', id: 'b', cursor: 2, from: 'user', human: true, text: '排一下' }]
    return turnView('t', entries as unknown as JournalEntry[], [], null, true)
  }
  const told = (view: ReturnType<typeof stopped>, more: Partial<SessionRow> = {}) => {
    const { host } = show(TurnTail, { view, row: { ...row, runtime: 'codex', ...more }, latest: true })
    const said = { words: get(host, 'turn-trouble')!.textContent!, ways: [...host.querySelectorAll<HTMLElement>('.trouble__acts button')].map((one) => one.dataset.testid) }
    unmount?.()
    return said
  }
  it('says which and when it is back, and leaves it to the user what to do', () => {
    const quota = told(stopped('account_quota', { resets_at: NOW + 3 * 3600 }))
    expect(quota.words).toContain('用的是「公司那个号」 · 3 小时后回来')
    expect(quota.words).not.toContain('usage limit')
    expect(quota.ways).toEqual(['trouble-act', 'trouble-another'])
    // When it was to be back is past, or was not said.
    expect(told(stopped('account_quota', { resets_at: NOW - 60 })).words).not.toContain('小时后')
    expect(told(stopped('account_needs_login')).ways).toEqual(['trouble-signin', 'trouble-act'])
    // Nobody signs in with a key: it is said to be the matter, as on the page where it is changed.
    const key = told(stopped('account_needs_login'), { account: { id: 'acc_work', name: '公司那个号', key: true } })
    expect(key.words).toContain('它的密钥用不了')
    expect(key.words).toContain('换密钥')
    expect(key.words).not.toContain('登录')
    expect(key.ways).toEqual(['trouble-signin', 'trouble-act'])
    const model = told(stopped('host_model_free'), { account: { id: 'host', name: '' } })
    expect(model.words).toContain('「AI 服务」里的模型它用不了')
    expect(model.words).toContain('免费模型暂时给不了它')
    expect(model.words).not.toMatch(/起不来|登录|用的是/)
    expect(model.ways).toEqual(['trouble-act'])
    // One that is gone cannot go on; and what another sent out is not the user's to give to somebody else.
    expect(told(stopped('account_gone')).ways).toEqual(['trouble-another'])
    // Taken away since, there is nothing to sign in to where it is stuck on that; of a turn from before it is said what stopped it then.
    const gone = { account: { id: 'acc_1', name: '', gone: true } }
    const stuck = told(stopped('account_needs_login'), { ...gone, commission: { ...row.commission!, id: 'c', status: 'blocked', stuck_on_runtime: { wanted: 'codex', reason: 'x', code: 'account_needs_login', account: { id: 'acc_1', name: '公司那个号' } } } })
    expect(stuck.words).toContain('它的账号已经删了')
    expect(stuck.ways).toEqual(['trouble-another'])
    expect(told(stopped('account_quota'), gone).words).toContain('它的账号额度用完了')
    expect(told(stopped('account_quota'), { parent_id: 's-boss' }).ways).toEqual(['trouble-act'])
  })
  it('hands another familiar all it was told before it began, and not only what was said last', () => {
    const base = { turn: 't', commission: 'c', at: 1, type: 'brief', from: 'user', human: true }
    // (And nothing that the user took back.)
    const view = { ...stopped('account_gone'), briefs: [{ ...base, id: 'c:1', cursor: 2, text: '写页面', given: true }, { ...base, id: 'c:2', cursor: 3, text: '改成蓝色', earlier: true, unsaid: true }, { ...base, id: 'c:3', cursor: 4, text: '再加个边框', earlier: true, unsaid: true, given_up: true }] } as unknown as ReturnType<typeof stopped>
    const { host } = show(TurnTail, { view, row: { ...row, runtime: 'codex' }, latest: true })
    // (That alone is left behind, to be put back.)
    expect(get(host, 'turn-unsaid')!.textContent).toBe('还有 1 句它没听到放回输入框')
    get(host, 'trouble-another')!.click()
    expect(useAgencyStore().handing?.text).toBe('写页面\n\n改成蓝色')
  })
  it('says an answer that was carried along with what was asked, there and as it is tried again, and shows it as it was', async () => {
    const base = { turn: 't', commission: 'c', at: 1, type: 'brief', from: 'user', human: true }
    const briefs = [{ ...base, id: 'c:1', cursor: 2, text: '写页面', given: true }, { ...base, id: 'c:2', cursor: 3, text: '要绿的', earlier: true, asked: '用什么颜色？' }] as unknown as BriefEntry[]
    const codex = { ...row, runtime: 'codex' }
    const { host } = show(TurnTail, { view: { ...stopped('account_gone'), briefs }, row: codex, latest: true })
    get(host, 'trouble-another')!.click()
    expect(useAgencyStore().handing?.text).toBe('写页面\n\n用什么颜色？\n要绿的')
    unmount?.()
    const failed = show(TurnTail, { view: { ...stopped(''), end: 'failed', briefs }, row: codex, latest: true })
    const say = vi.spyOn(useAgencyStore(), 'say').mockResolvedValue()
    get(failed.host, 'trouble-act')!.click()
    expect(say).toHaveBeenCalledWith(row.id, '用什么颜色？\n要绿的', 'start', 'c:2')
    unmount?.()
    const journal = openJournal('s')
    for (const entry of [{ ...base, type: 'turn', id: 't', cursor: 1, rev: 1, ended_at: 9, end: 'done' }, ...briefs]) journal.put({ ...entry, rev: 1 } as unknown as JournalEntry)
    const { host: shown } = show(TurnBlock, { hold: markRaw(journal.turns.value[0]!), row, latest: true, fresh: false })
    expect(shown.querySelector('[data-step="ask"]')!.textContent).toBe('问了你用什么颜色？要绿的')
    expect(shown.querySelectorAll('[data-testid="brief"]')).toHaveLength(1)
    // Not heard, and got done without it: what was asked and answered has no way back beside it, and has it below as where it was asked.
    expect(get(shown, 'turn-unsaid')).toBeNull()
    journal.put({ ...briefs[1], rev: 2, unsaid: true } as unknown as JournalEntry)
    await nextTick()
    expect(get(shown, 'turn-unsaid')!.textContent).toBe('还有 1 句它没听到放回输入框')
    journal.close()
  })
  it('does not say that trying again tells it what the user had it leave off for something else, and has the way back for that', () => {
    const base = { turn: 't', commission: 'c', at: 1, type: 'brief', from: 'user', human: true }
    const briefs = (more: object) => ({ ...stopped('account_quota'), briefs: [{ ...base, id: 'c:1', cursor: 2, text: '写页面', unsaid: true, ...more }, { ...base, id: 'c:2', cursor: 3, text: '改成蓝色' }] }) as unknown as ReturnType<typeof stopped>
    const says = (view: ReturnType<typeof stopped>) => {
      const back = vi.fn()
      const { host } = show(TurnTail, { view, row: { ...row, runtime: 'codex' }, latest: true, onAgainSaid: back })
      const lines = ['turn-unsaid', 'turn-lost'].map((id) => get(host, id)?.textContent ?? null)
      get(host, 'turn-lost-back')?.click()
      unmount?.()
      return [...lines, back.mock.calls]
    }
    expect(says(briefs({}))).toEqual([expect.stringContaining('还有 1 句它没听到，接着办会一起说'), null, []])
    expect(says(briefs({ given_up: true }))).toEqual([null, '还有 1 句它没听到放回输入框', [[['写页面']]]])
  })
  const carryOn = async (view: ReturnType<typeof stopped>, read: Partial<KindAccount> | null) => {
    if (read) vi.mocked(checkAccount).mockResolvedValue({ account: { id: 'acc_1', state: 'ok', quota: null, used_by: [], ...read } as KindAccount })
    else vi.mocked(checkAccount).mockRejectedValue(new Error('no answer'))
    const { host } = show(TurnTail, { view, row: { ...row, runtime: 'codex' }, latest: true })
    const { startCommission } = await import('./journal/client')
    vi.mocked(startCommission).mockClear()
    get(host, 'trouble-act')!.click()
    for (let round = 0; round < 12; round += 1) await Promise.resolve()
    await nextTick()
    const came = { waits: get(host, 'trouble-wait')?.textContent ?? '', begun: vi.mocked(startCommission).mock.calls.length }
    unmount?.()
    return came
  }
  const pools = (state: string, resets_at: number | null) => [{ id: 'p', label: '', state, meters: [{ id: 'm', label: '', used_percent: state === 'exhausted' ? 100 : 4, window: 'PT5H', resets_at, status: state === 'exhausted' ? 'exceeded' : 'ok' }] }] as NonNullable<KindAccount['quota']>['pools']
  it('is not begun again before there is anything left: how long that takes is said where it stands', async () => {
    const quota = stopped('account_quota', { resets_at: NOW + 3 * 3600 })
    expect(await carryOn(quota, null)).toEqual({ waits: '还没到时候，3 小时后额度才回来，想现在试就再点一次', begun: 0 })
    expect(await carryOn(quota, { quota: { read_at: NOW, pools: pools('exhausted', NOW + 2 * 3600) } })).toEqual({ waits: '额度还没回来，2 小时后再来', begun: 0 })
    // Something left again before its time; and what was read before it stopped says nothing of now.
    expect(await carryOn(quota, { quota: { read_at: NOW, pools: pools('available', NOW + 5 * 3600) } })).toEqual({ waits: '', begun: 1 })
    expect(await carryOn(quota, { quota: { read_at: 0, pools: pools('available', NOW + 5 * 3600) } })).toEqual({ waits: '还没到时候，3 小时后额度才回来，想现在试就再点一次', begun: 0 })
    // Read while it was at work, before it stopped: neither.
    expect(await carryOn(stopped('account_quota', { resets_at: NOW + 3 * 3600, at: NOW - 600, ended_at: NOW }), { quota: { read_at: NOW - 300, pools: pools('available', NOW + 5 * 3600) } })).toEqual({ waits: '还没到时候，3 小时后额度才回来，想现在试就再点一次', begun: 0 })
    expect(await carryOn(stopped('account_quota', { resets_at: NOW - 60 }), null)).toEqual({ waits: '', begun: 1 })
    expect(await carryOn(stopped('account_quota'), { quota: { read_at: NOW, pools: pools('exhausted', null) } })).toEqual({ waits: '额度还没回来，过一会儿再来', begun: 0 })
  })
  it('is tried where the user asks for it a second time, and nobody could say whether there is anything left', async () => {
    // As with one that says it only while it is at work: what is read of it is of before.
    vi.mocked(checkAccount).mockResolvedValue({ account: { id: 'acc_1', state: 'ok', quota: { read_at: 1, pools: pools('exhausted', NOW + 3 * 3600) }, used_by: [] } as unknown as KindAccount })
    const { host } = show(TurnTail, { view: stopped('account_quota', { resets_at: NOW + 3 * 3600 }), row: { ...row, runtime: 'claude-code' }, latest: true })
    const { startCommission } = await import('./journal/client')
    vi.mocked(startCommission).mockClear()
    const pressed = async () => { get(host, 'trouble-act')!.click(); for (let round = 0; round < 12; round += 1) await Promise.resolve(); await nextTick() }
    await pressed()
    expect(startCommission).not.toHaveBeenCalled()
    await pressed()
    expect(startCommission).toHaveBeenCalledOnce()
    // Said once more, and not written anew: the host is told which entry it is of.
    expect(vi.mocked(startCommission).mock.lastCall).toEqual([row.id, '排一下', expect.any(String), 'b'])
    unmount?.()
  })
  it('that may as well be the network says so, is simply tried again, and leads to where one signs in', async () => {
    const either = stopped('account_or_network')
    const said = told(either, { runtime: 'opencode' })
    expect(said.words).toContain('它需要登录，或者连不上网')
    expect(said.words).not.toContain('要重新登录')
    expect(said.ways).toEqual(['trouble-act', 'trouble-signin'])
    vi.mocked(checkAccount).mockClear()
    expect(await carryOn(either, null)).toEqual({ waits: '', begun: 1 })
    expect(checkAccount).not.toHaveBeenCalled()
    const leads = (account: { id: string; name: string } | null) => {
      const { host } = show(TurnTail, { view: stopped('account_or_network', { account }), row: { ...row, runtime: 'opencode' }, latest: true })
      went.mockClear()
      get(host, 'trouble-signin')!.click()
      unmount?.()
      return went.mock.calls[0]![0]
    }
    // Its page knows nothing against the one that was there before us, and would not say how to sign in; one of ours has that in its menu.
    expect(leads({ id: 'own', name: '' })).toEqual({ name: 'AgencyKind', params: { kind: 'opencode' }, query: { signin: '1' } })
    expect(leads(null)).toMatchObject({ query: { signin: '1' } })
    expect(leads({ id: 'acc_1', name: 'x' })).toEqual({ name: 'AgencyKind', params: { kind: 'opencode' } })
  })
  it('is given to another once: not again while that is under way', async () => {
    const { host } = show(TurnTail, { view: stopped('account_quota', { resets_at: NOW + 3 * 3600 }), row: { ...row, runtime: 'codex' }, latest: true })
    const { useAgencyStore } = await import('./store')
    const store = useAgencyStore()
    const another = () => get(host, 'trouble-another') as HTMLButtonElement
    expect(another().disabled).toBe(false)
    store.handingOver.set(row.id, { session: row.id, text: '', make: 'n-1', give: 'n-2' })
    await nextTick()
    expect(another().disabled).toBe(true)
    // Nor is it gone on with here meanwhile: it would be done twice.
    expect((get(host, 'trouble-act') as HTMLButtonElement).disabled).toBe(true)
    store.handingOver.delete(row.id)
    unmount?.()
  })
  it('is not begun again before the user signed in', async () => {
    expect(await carryOn(stopped('account_needs_login'), { state: 'needs_login' })).toEqual({ waits: '还没登好，先去登录', begun: 0 })
    expect(await carryOn(stopped('account_needs_login'), { state: 'ok' })).toEqual({ waits: '', begun: 1 })
    expect(await carryOn(stopped('account_needs_login'), null)).toEqual({ waits: '', begun: 1 })
  })
  it('says the same where it could not begin at all', () => {
    const commission = { id: 'c', title: '', status: 'blocked', started_at: null, stuck_on_runtime: { wanted: 'codex', code: 'account_needs_login', reason: 'not signed in', account: { id: 'own', name: '' } } }
    const said = told(stopped('', { reason: '' }), { commission })
    expect(said.words).toContain('用的是「本机原来的登录」')
    expect(said.words).not.toContain('家里的')
    expect(said.ways).toEqual(['trouble-signin', 'trouble-act'])
  })
})

describe('what one that was sent out came back with', () => {
  it('stands in line with the steps it follows, and with what is said where it begins a turn', () => {
    const base = { turn: 't', commission: 'c', at: 1 }
    const came = { ...base, type: 'notice', id: 'n', cursor: 9, code: 'child_result', level: 'info', params: { name: '审稿猫/agent-1', status: 'done' }, detail: '改好了' }
    const call = { ...base, type: 'tool', id: 'k', cursor: 5, call_id: 'k', tool: 'read', tool_kind: 'read', state: 'ok', ended_at: 2, args: '{}', args_full: null, result: '', result_full: null }
    const placed = (more: unknown[]) => {
      const view = turnView('t', [{ ...base, type: 'turn', id: 't', cursor: 1, ended_at: 9, end: 'done' }, ...more, came] as unknown as JournalEntry[], [], null, true)
      const hold = markRaw({ id: 't', view: ref(view), entries: ref([]), failed: ref(false), loaded: ref(true) })
      const { host } = show(TurnBlock, { hold, row, latest: false, fresh: false })
      const under = host.querySelector('[data-notice="child_result"]')!.classList.contains('note--under')
      unmount?.()
      return under
    }
    expect(placed([call])).toBe(true)
    expect(placed([])).toBe(false)
  })
})

describe('a familiar that asks about N.E.K.O\'s own data', () => {
  const ask = (category: string, tool: string, own = true) => ({ category, options: ['once', 'deny'], detail: { tool, path: 'C:/Users/me/Documents', ...(own ? { own_data: true } : {}) } }) as unknown as BoardAsk
  it('is said to in every language, and not that it lies outside its folder', () => {
    for (const [locale, messages] of Object.entries(AGENCY_WORDS)) {
      const of = (key: string) => key.split('.').reduce<unknown>((at, part) => (at as Record<string, unknown> | undefined)?.[part], messages)
      const words = { t: (key: string, values: Record<string, unknown> = {}) => String(of(key)).replace(/\{(\w+)\}/g, (_, name: string) => String(values[name])), has: (key: string) => of(key) !== undefined }
      const said = (one: BoardAsk) => [askTitle(one, '猫小弟', words, (key) => key, () => false), askLine(one, words, (key) => key, () => false)]
      const read = said(ask('outside_read', 'grep')), write = said(ask('outside_write', 'write'))
      for (const each of [...read, ...write]) expect(each, locale).toContain('N.E.K.O')
      expect(read, locale).not.toEqual(write)
      // Asked about by the rule for its own files, where the settings are stricter there.
      expect(said(ask('workdir_files', 'read')), locale).toEqual(read)
      expect(said(ask('outside_read', 'grep', false)).join(' '), locale).not.toContain('N.E.K.O')
    }
    // The mark is no fact to be read out.
    expect(askFacts(ask('outside_read', 'grep'), (key) => key, () => false).map((fact) => fact.name)).toEqual([])
  })
})

describe('an agent of another maker that is to be called in', () => {
  const ask = { category: 'open_session', options: ['always', 'session', 'once', 'deny'], detail: { runtime: 'claude-code', partner: 'Claude Code', by: '审稿猫', title: '补登录页的用例', tool: 'hand_to_partner', preset: 'worker' } } as unknown as BoardAsk
  it('is named in what is asked, and what is known of it is not listed under names of ours', () => {
    const tt = (key: string) => key
    const of = (key: string) => key.split('.').reduce<unknown>((at, part) => (at as Record<string, unknown> | undefined)?.[part], AGENCY_WORDS['zh-CN'])
    const words = { t: (key: string, values: Record<string, unknown> = {}) => String(of(key)).replace(/\{(\w+)\}/g, (_, name: string) => String(values[name])), has: (key: string) => of(key) !== undefined }
    expect(askTitle(ask, '审稿猫', words, tt, () => false)).toBe('审稿猫想请 Claude Code 来帮忙')
    expect(askLine(ask, words, tt, () => false)).toBe('想请 Claude Code 来帮忙')
    expect(askFacts(ask, tt, () => false).map((fact) => fact.name)).toEqual(['by', 'title', 'preset'])
  })
  it('says whether it changes files, in place of what we call that', () => {
    const said = (preset: string) => {
      const { host } = show(AskCard, { row, ask: { ...ask, detail: { ...ask.detail, preset } }, commission: 'c', quiet: 0, stopping: false, answer: async () => {} })
      const text = get(host, 'ask-card')!.textContent!
      unmount?.()
      return text
    }
    expect(said('worker')).toContain('它会改文件')
    expect(said('worker')).toContain('补登录页的用例')
    expect(said('worker')).not.toContain('职能')
    expect(said('scout')).toContain('它只看')
    expect(said('brand_new')).not.toContain('kinds.asks')
  })
  it('is not let in by an Enter, and what it works with is said: the agents of the house are', async () => {
    vi.useFakeTimers()
    const answer = vi.fn(async () => {})
    const open = (detail: Record<string, unknown>) => show(AskCard, { row, ask: { ...ask, detail: { ...ask.detail, ...detail } }, commission: 'c', quiet: 0, stopping: false, answer })
    const enter = async (host: HTMLElement) => { get(host, 'ask-card')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })); await vi.advanceTimersByTimeAsync(10) }
    const { host, set } = open({})
    await vi.advanceTimersByTimeAsync(2_000)
    // Where another question stood a moment ago the buttons are held back: gone to once they can be.
    get(host, 'ask-card')!.focus()
    await set({ ask: { ...ask, id: 'q-after' } })
    await vi.advanceTimersByTimeAsync(2_000)
    expect(host.querySelector('.ask__caution')!.textContent).toBe('它不在我们的沙箱里，花的是你 Claude Code 账号上的额度')
    expect(host.querySelector('.ask__keys')!.textContent).not.toContain('Enter')
    expect(document.activeElement).toBe(get(host, 'ask-refuse'))
    // Not lit, and not red: that is for what is gone for good.
    expect(get(host, 'ask-main')!.className).toContain('nk-btn--secondary')
    await enter(host)
    expect(answer).not.toHaveBeenCalled()
    // For this project it may be allowed all the same: it can be taken back.
    get(host, 'ask-more')!.click()
    await nextTick()
    expect([...host.querySelectorAll<HTMLElement>('[data-answer]')].map((each) => each.dataset.answer)).toEqual(['session', 'always', 'stop'])
    get(host, 'ask-main')!.click()
    await vi.advanceTimersByTimeAsync(10)
    expect(answer).toHaveBeenCalledTimes(1)
    unmount?.()
    const ours = open({ runtime: 'builtin', partner: 'NekoPower' }).host
    await vi.advanceTimersByTimeAsync(2_000)
    expect(ours.querySelector('.ask__caution')).toBeNull()
    await enter(ours)
    expect(answer).toHaveBeenCalledTimes(2)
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
    const handlers = { open: vi.fn(), lost: vi.fn(), sessions: vi.fn(), item: vi.fn(), delta: vi.fn(), ask: vi.fn(), outside: vi.fn(), removed: vi.fn(), gap: vi.fn() }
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
  it('shows code letter by letter, and words as they were meant', () => {
    const { host } = show(ProseText, { text: '写 `&amp;` 得到 & 和 `a < b`' })
    expect([...host.querySelectorAll('code')].map((code) => code.textContent)).toEqual(['&amp;', 'a < b'])
    expect(host.textContent).toContain('得到 & 和')
  })
  it('has a list of things to do with its boxes, and nothing of how they were written', () => {
    for (const text of ['- [x] 量好\n- [ ] 再**搬**', '- [x] 量好\n\n- [ ] 再**搬**']) {
      const { host } = show(ProseText, { text })
      const items = [...host.querySelectorAll('li')]
      expect(items.map((item) => item.textContent)).toEqual(['量好', '再搬'])
      expect(items.map((item) => [...item.querySelectorAll('.prose-box')].map((box) => box.classList.contains('is-done')))).toEqual([[true], [false]])
      // In one line with the words, also where those are a paragraph.
      expect(items.every((item) => item.querySelector('.prose-box')!.nextSibling || item.querySelector('.prose-box')!.nextElementSibling)).toBe(true)
      expect(host.querySelector('strong')!.textContent).toBe('搬')
      unmount!()
    }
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
    const there = { closed: false, focus: vi.fn(), postMessage: vi.fn() }
    const open = vi.spyOn(window, 'open').mockReturnValue(there as unknown as Window)
    openAgency()
    openAgency()
    expect(open).toHaveBeenCalledTimes(1)
    expect(there.focus).toHaveBeenCalledTimes(2)
    // On the desktop that does not raise it: it is told to ask the shell for that itself, as the windows of the main page are.
    openAgency('s-xiaodi')
    expect(open).toHaveBeenCalledTimes(2)
    expect(there.postMessage.mock.calls).toEqual(Array(3).fill([{ type: 'neko:restore-window' }, window.location.origin]))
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
