// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, reactive } from 'vue'
import type { Component } from 'vue'
import { createI18n } from 'vue-i18n'
import locale from '@/i18n/locales/en-US'
import ElementPlus from 'element-plus'
import words from '@/i18n/power/en-US'
import type { BoardAsk, BoardCard } from '@/api/console'
import AskBox from './AskBox.vue'
import { SETTLE_MS, answerBody, askFacts, askLines, askQuestions, askShape, askSummary, askWhole, describeAnswerError, rememberAsks, saysSomething } from './ask'
import ColonyAsk from './colony/ColonyAsk.vue'
import ColonyCanvas, { resetColonyMemory } from './colony/ColonyCanvas.vue'
import type { ColonyMember } from './colony/members'
import FamiliarCard from './home/FamiliarCard.vue'
import { sendAnswer, useAskAnswers } from './useAskAnswers'

const api = vi.hoisted(() => ({
  answerCommission: vi.fn(), getColonyLayout: vi.fn(async () => ({ positions: {} })), saveColonyLayout: vi.fn(async () => ({ positions: {} })),
  consoleErrorCode: (error: unknown) => (error as { code?: string })?.code ?? null,
}))
vi.mock('@/api/console', () => api)

let cleanup: Array<() => void> = []
async function flush() { for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick() } }
async function mount(component: Component, props: Record<string, unknown> = {}, extraPowerMessages?: Record<string, unknown>) {
  const container = document.createElement('div')
  document.body.append(container)
  const state = reactive({ props })
  const app = createApp({ render: () => h(component, state.props) })
  app.use(ElementPlus)
  const mergedPower = extraPowerMessages
    ? { ...words, ask: { ...words.ask, ...(extraPowerMessages.ask as Record<string, unknown> | undefined) } }
    : words
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power: mergedPower, common: locale.common } } }))
  app.mount(container)
  cleanup.push(() => { app.unmount(); container.remove() })
  await flush()
  return { container, state }
}
const t = (key: string) => key
const te = () => false
function typeInto(input: Element | null, value: string) {
  expect(input).toBeTruthy()
  ;(input as HTMLInputElement).value = value
  input!.dispatchEvent(new Event('input', { bubbles: true }))
}
const inputOf = (container: Element, testId: string) =>
  container.querySelector(`input[data-testid="${testId}"], [data-testid="${testId}"] input`)
async function press(element: Element | null | undefined) {
  expect(element).toBeTruthy()
  ;(element as HTMLElement).click()
  await flush()
}

const permission = (over: Partial<BoardAsk> = {}): BoardAsk => ({
  id: 'q1', kind: 'permission', category: 'run_command', detail: { command: 'npm run build' }, options: ['always', 'session', 'once', 'deny'], ...over,
})
const confirmation: BoardAsk = { id: 'q2', kind: 'confirmation', question: 'Send it to the group?' }
const oneQuestion: BoardAsk = {
  id: 'q3', kind: 'questions',
  questions: [{ id: 'theme', question: 'Which theme?', options: [{ label: 'Light', description: 'matches the logo' }, { label: 'Dark' }, 'System'] }],
}
const twoQuestions: BoardAsk = {
  id: 'q4', kind: 'questions',
  questions: [
    { id: 'same', question: 'Deploy where?', options: [{ label: 'Vercel' }, { label: 'Not now' }] },
    { id: 'same', question: 'Which tags?', options: ['a', 'b', 'Not now'], multi_select: true },
  ],
}
const inWords: BoardAsk = { id: 'q5', kind: 'report', question: 'Which file do I keep?' }

beforeEach(() => { api.answerCommission.mockReset(); resetColonyMemory() })
afterEach(() => {
  cleanup.forEach(done => done())
  cleanup = []
  vi.useRealTimers()
})

describe('how a question is answered', () => {
  it('tells the kinds of question apart, and names each question by where it stands', () => {
    expect([permission(), confirmation, oneQuestion, inWords].map(askShape)).toEqual(['permission', 'confirmation', 'questions', 'words'])
    // Questions that offer nothing to pick are answered in words.
    expect(askShape({ kind: 'questions', questions: [{ question: 'Why?' }] })).toBe('words')
    // By position: the model gave both the same id.
    expect(askQuestions(twoQuestions).map(item => [item.id, item.multi, item.options.map(option => option.label)])).toEqual([
      ['0', false, ['Vercel', 'Not now']], ['1', true, ['a', 'b', 'Not now']],
    ])
    expect(askQuestions(oneQuestion)[0].options).toEqual([
      { label: 'Light', description: 'matches the logo' }, { label: 'Dark', description: '' }, { label: 'System', description: '' },
    ])
  })

  it('sends an answer against the question that was shown, without what says nothing', () => {
    expect(answerBody({ choice: 'deny', note: '  use pnpm  ' }, permission())).toEqual({
      text: undefined, choice: 'deny', selected: undefined, note: 'use pnpm', question_id: 'q1',
    })
    expect(answerBody({ selected: { 0: ['Vercel'], 1: [] }, text: ' ' }, twoQuestions)).toEqual({
      text: undefined, choice: undefined, selected: { 0: ['Vercel'] }, note: undefined, question_id: 'q4',
    })
    expect([{}, { text: '  ' }, { selected: { 0: [] } }, { note: 'only a note' }].map(saysSomething)).toEqual([false, false, false, false])
    expect([{ choice: 'once' }, { text: 'x' }, { selected: { 0: ['a'] } }].map(saysSomething)).toEqual([true, true, true])
  })

  it('says of an answer that came too late that the question is another by now', async () => {
    expect(describeAnswerError({ code: 'not_taken' }, t, te)).toBe('power.ask.stale')
    // Any other refusal in the words the pages have for it.
    expect(describeAnswerError({ response: { status: 500 } }, t, te)).toBe('power.errors.generic')
    // The answer is in; the sentence that was to go with it was not taken.
    api.answerCommission.mockResolvedValue({ success: true, note_taken: false })
    expect(await sendAnswer('c1', { choice: 'deny', note: 'x' }, permission(), t)).toBe('power.ask.noteLost')
    expect(api.answerCommission).toHaveBeenCalledWith('c1', { text: undefined, choice: 'deny', selected: undefined, note: 'x', question_id: 'q1' })
    api.answerCommission.mockResolvedValue({ success: true })
    expect(await sendAnswer('c1', { choice: 'once' }, permission(), t)).toBe('')
  })
})

describe('the box a question is answered in', () => {
  it('takes a sentence along with an approval, and never the sentence alone', async () => {
    const answers: unknown[] = []
    const { container } = await mount(AskBox, { ask: permission(), busy: '', onAnswer: (given: unknown) => answers.push(given) })
    typeInto(inputOf(container, 'familiar-note'), 'use pnpm instead')
    await flush()
    // Words alone would be read as a refusal: Enter sends nothing, and there is no button for them.
    inputOf(container, 'familiar-note')!.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true }))
    expect(answers).toEqual([])
    expect(container.querySelector('[data-testid="familiar-answer"]')).toBeNull()
    await press(container.querySelector('[data-choice="deny"]'))
    expect(answers).toEqual([{ choice: 'deny', note: 'use pnpm instead' }])
  })

  it('has no line for a sentence where a plugin does the work and no familiar could take one', async () => {
    const answers: unknown[] = []
    const { container } = await mount(AskBox, { ask: permission(), busy: '', noNote: true, onAnswer: (given: unknown) => answers.push(given) })
    expect(inputOf(container, 'familiar-note')).toBeNull()
    await press(container.querySelector('[data-choice="once"]'))
    expect(answers).toEqual([{ choice: 'once', note: undefined }])
  })

  it('answers a plugin that wants confirmation with yes or no, with words beside them', async () => {
    const answers: unknown[] = []
    const { container } = await mount(AskBox, { ask: confirmation, busy: '', onAnswer: (given: unknown) => answers.push(given) })
    expect(container.querySelector('[data-confirm="yes"]')?.textContent).toContain(words.ask.confirm.yes)
    await press(container.querySelector('[data-confirm="yes"]'))
    typeInto(inputOf(container, 'familiar-reply'), 'only the first two')
    await flush()
    await press(container.querySelector('[data-confirm="no"]'))
    await press(container.querySelector('[data-testid="familiar-answer"]'))
    expect(answers).toEqual([
      { choice: 'yes', text: undefined }, { choice: 'no', text: 'only the first two' }, { text: 'only the first two' },
    ])
  })

  it('answers the one question that offers one pick the moment an option is pressed', async () => {
    const answers: unknown[] = []
    const { container } = await mount(AskBox, { ask: oneQuestion, busy: '', onAnswer: (given: unknown) => answers.push(given) })
    // The options are buttons, said once: not printed into the question as well.
    expect(container.querySelector('[data-testid="familiar-asked"]')?.textContent).toBe('Which theme?')
    expect([...container.querySelectorAll('[data-option]')].map(option => option.getAttribute('data-option'))).toEqual(['Light', 'Dark', 'System'])
    expect(container.querySelector('[data-option="Light"]')?.textContent).toContain('matches the logo')
    typeInto(inputOf(container, 'familiar-reply'), 'bigger type too')
    await flush()
    await press(container.querySelector('[data-option="Dark"]'))
    expect(answers).toEqual([{ selected: { 0: ['Dark'] }, text: 'bigger type too' }])
  })

  it('lets several be picked where more is asked, and sends them together', async () => {
    const answers: unknown[] = []
    const { container } = await mount(AskBox, { ask: twoQuestions, busy: '', onAnswer: (given: unknown) => answers.push(given) })
    const option = (question: string, label: string) => container.querySelector(`[data-question="${question}"] [data-option="${label}"]`)
    const send = () => container.querySelector('[data-testid="familiar-answer"]') as HTMLButtonElement
    expect(send().disabled).toBe(true)
    await press(option('0', 'Vercel'))
    await press(option('0', 'Not now'))
    await press(option('1', 'a'))
    await press(option('1', 'Not now'))
    await press(option('1', 'a'))
    expect(answers).toEqual([])
    // One of the first (the later press took its place), any of the second; pressed again, off.
    expect(option('0', 'Vercel')?.getAttribute('aria-pressed')).toBe('false')
    expect(option('0', 'Not now')?.getAttribute('aria-pressed')).toBe('true')
    expect(option('1', 'a')?.getAttribute('aria-pressed')).toBe('false')
    expect(send().disabled).toBe(false)
    await press(send())
    expect(answers).toEqual([{ selected: { 0: ['Not now'], 1: ['Not now'] }, text: '' }])
  })

  it('holds its buttons back for a moment when another question takes the place of the one shown', async () => {
    vi.useFakeTimers()
    const answers: unknown[] = []
    const { container, state } = await mount(AskBox, { ask: permission(), busy: '', onAnswer: (given: unknown) => answers.push(given) })
    const once = () => container.querySelector('[data-choice="once"]') as HTMLButtonElement
    expect(once().disabled).toBe(false)
    state.props = { ...state.props, ask: permission({ id: 'q9', detail: { command: 'rm -rf dist' } }) }
    await flush()
    // The press that was on its way to the last question does not approve this one.
    expect(once().disabled).toBe(true)
    await press(once())
    expect(answers).toEqual([])
    vi.advanceTimersByTime(SETTLE_MS)
    await flush()
    expect(once().disabled).toBe(false)
    await press(once())
    expect(answers).toEqual([{ choice: 'once', note: undefined }])
  })
})

describe('a box drawn anew for a commission that showed another question a moment ago', () => {
  // A page that keeps which question each commission showed last, with one box (or bubble) at a time.
  const page = (component: Component) => defineComponent({
    props: { ask: { type: Object, default: null }, place: { type: String, default: 'c1' } },
    setup(props) {
      rememberAsks()
      return () => (props.ask ? h(component, { ask: props.ask as BoardAsk, busy: '', name: 'Tabby', error: '', place: props.place }) : null)
    },
  })
  const once = (container: Element) => container.querySelector('[data-choice="once"]') as HTMLButtonElement

  it.each([['the box', AskBox], ['the bubble beside one that waits', ColonyAsk]])('holds %s back too, though the last one was taken away in between', async (_, component) => {
    vi.useFakeTimers()
    const { container, state } = await mount(page(component as Component), { ask: permission() })
    // The first one shown is answered at once.
    expect(once(container).disabled).toBe(false)
    // Answered: taken away. Then the commission asks the next thing, and its box is drawn anew.
    state.props = { ask: null }
    await flush()
    state.props = { ask: permission({ id: 'q2', detail: { command: 'rm -rf dist' } }) }
    await flush()
    expect(once(container).disabled).toBe(true)
    vi.advanceTimersByTime(SETTLE_MS)
    await flush()
    expect(once(container).disabled).toBe(false)
    // The same question drawn again (the page read anew), or the first of another commission: not held back.
    state.props = { ask: null }
    await flush()
    state.props = { ask: permission({ id: 'q2', detail: { command: 'rm -rf dist' } }) }
    await flush()
    expect(once(container).disabled).toBe(false)
    state.props = { ask: null }
    await flush()
    state.props = { ask: permission({ id: 'q7' }), place: 'c9' }
    await flush()
    expect(once(container).disabled).toBe(false)
  })

  it.each([['the box', AskBox], ['the bubble beside one that waits', ColonyAsk]])('goes on holding %s back for what is left, taken away and drawn again before that moment is over', async (_, component) => {
    vi.useFakeTimers()
    const next = () => permission({ id: 'q2', detail: { command: 'rm -rf dist' } })
    const { container, state } = await mount(page(component as Component), { ask: permission() })
    state.props = { ask: null }
    await flush()
    state.props = { ask: next() }
    await flush()
    expect(once(container).disabled).toBe(true)
    // Another one's was opened in its stead, and then this one again: the press on its way is on its way still.
    vi.advanceTimersByTime(300)
    state.props = { ask: null }
    await flush()
    state.props = { ask: next() }
    await flush()
    expect(once(container).disabled).toBe(true)
    // For what was left of it, and not anew from where it was drawn again.
    vi.advanceTimersByTime(SETTLE_MS - 301)
    await flush()
    expect(once(container).disabled).toBe(true)
    vi.advanceTimersByTime(1)
    await flush()
    expect(once(container).disabled).toBe(false)
  })

  const heldAfterChange = async (_: string, component: Component) => {
    vi.useFakeTimers()
    const next = () => permission({ id: 'q2', detail: { command: 'rm -rf dist' } })
    const { container, state } = await mount(page(component as Component), { ask: permission() })
    // In the same box this time: the question changes where it stands.
    state.props = { ask: next() }
    await flush()
    expect(once(container).disabled).toBe(true)
    vi.advanceTimersByTime(300)
    state.props = { ask: null }
    await flush()
    state.props = { ask: next() }
    await flush()
    expect(once(container).disabled).toBe(true)
    vi.advanceTimersByTime(SETTLE_MS - 300)
    await flush()
    expect(once(container).disabled).toBe(false)
  }
  it.each([['the box', AskBox]])('holds %s back for what is left as well where the question changed in it and it is then drawn anew', heldAfterChange)
  it.each([['the bubble beside one that waits', ColonyAsk]])('holds %s back for what is left as well where the question changed in it and it is then drawn anew', heldAfterChange)

  it('is not held back where no page keeps what was shown', async () => {
    const { container } = await mount(AskBox, { ask: permission(), busy: '', place: 'c1' })
    expect(once(container).disabled).toBe(false)
    cleanup.forEach(done => done())
    cleanup = []
    const again = await mount(AskBox, { ask: permission({ id: 'q2' }), busy: '', place: 'c1' })
    expect(once(again.container).disabled).toBe(false)
  })
})

describe('the bubble beside a familiar that waits', () => {
  const bubble = (ask: BoardAsk, more: Record<string, unknown> = {}) => mount(ColonyAsk, { ask, name: 'Tabby', busy: '', error: '', ...more })
  const shown = (container: Element) => [...container.querySelectorAll('[data-choice], [data-confirm], [data-option], [data-testid="bubble-answer"], [data-testid="bubble-more"]')]
    .map(element => element.getAttribute('data-choice') ?? element.getAttribute('data-confirm') ?? element.getAttribute('data-option') ?? element.getAttribute('data-testid'))

  it('offers an approval this once or not, saying no first, and the rest of it behind "more"', async () => {
    const answers: unknown[] = []
    let opened = 0
    const { container } = await bubble(permission(), { project: 'Blog', onAnswer: (given: unknown) => answers.push(given), onMore: () => { opened += 1 } })
    expect(container.querySelector('[data-testid="bubble-asked"]')?.textContent).toContain('npm run build')
    expect(container.textContent).toContain(words.colony.asksYou.replace('{name}', 'Tabby'))
    expect(container.textContent).toContain(words.colony.forProject.replace('{project}', 'Blog'))
    // Not for good, nor for all of the commission: those are given where all of it is shown.
    expect(shown(container)).toEqual(['bubble-more', 'deny', 'once'])
    // The approval is the lit one.
    expect(container.querySelector('[data-choice="once"]')?.classList.contains('el-button--primary')).toBe(true)
    expect(container.querySelector('[data-choice="deny"]')?.classList.contains('el-button--primary')).toBe(false)
    await press(container.querySelector('[data-choice="once"]'))
    await press(container.querySelector('[data-testid="bubble-more"]'))
    expect(answers).toEqual([{ choice: 'once' }])
    expect(opened).toBe(1)
  })

  it('approves nothing with one click while the page is shown inside another page’s frame', async () => {
    const top = Object.getOwnPropertyDescriptor(window, 'top')
    Object.defineProperty(window, 'top', { configurable: true, get: () => ({}) })
    try {
      // Saying no stays; approving, and yes or no, take the whole question.
      expect(shown((await bubble(permission())).container)).toEqual(['deny', 'bubble-answer'])
      expect(shown((await bubble(confirmation)).container)).toEqual(['bubble-answer'])
    } finally {
      if (top) Object.defineProperty(window, 'top', top)
      else delete (window as { top?: unknown }).top
    }
  })

  it('answers yes or no; anything else, a few options or words, is answered where the whole of it is shown', async () => {
    const answers: unknown[] = []
    let opened = 0
    const on = { onAnswer: (given: unknown) => answers.push(given), onMore: () => { opened += 1 } }
    const yesNo = await bubble(confirmation, on)
    expect(shown(yesNo.container)).toEqual(['bubble-more', 'no', 'yes'])
    await press(yesNo.container.querySelector('[data-confirm="no"]'))
    expect(answers).toEqual([{ choice: 'no', text: undefined }])
    for (const ask of [oneQuestion, twoQuestions, inWords]) {
      const other = await bubble(ask, on)
      // One button, no line to type in: it opens the whole question.
      expect(shown(other.container)).toEqual(['bubble-answer'])
      expect(other.container.querySelector('input')).toBeNull()
      await press(other.container.querySelector('[data-testid="bubble-answer"]'))
    }
    expect(opened).toBe(3)
    expect(answers).toHaveLength(1)
  })

  it('leaves an approval that must be read in full to the whole question, says no from here, and says why an answer was not taken', async () => {
    // Allowed for good only: nothing to give this once; saying no stays here.
    const forGood = await bubble(permission({ options: ['always', 'deny'] }), { error: 'Not delivered' })
    expect(shown(forGood.container)).toEqual(['deny', 'bubble-answer'])
    expect(forGood.container.querySelector('[data-testid="bubble-error"]')?.textContent).toBe('Not delivered')
    // A plan to approve is read first, though it asks with options.
    const plan = await bubble({ ...oneQuestion, plan_approval: true, plan_text: '# Plan' })
    expect(shown(plan.container)).toEqual(['bubble-answer'])
  })

  it('holds its buttons back while an answer is on its way', async () => {
    const answers: unknown[] = []
    const { container } = await bubble(permission(), { busy: 'choice:once', onAnswer: (given: unknown) => answers.push(given) })
    expect((container.querySelector('[data-choice="once"]') as HTMLButtonElement).disabled).toBe(true)
    await press(container.querySelector('[data-choice="once"]'))
    expect(answers).toEqual([])
  })
})

describe('the Enter that picks a word being composed', () => {
  const key = (type: string, init: KeyboardEventInit & { keyCode?: number } = {}) => {
    const event = new KeyboardEvent(type, { key: 'Enter', bubbles: true, cancelable: true, ...init })
    if (init.keyCode !== undefined) Object.defineProperty(event, 'keyCode', { value: init.keyCode })
    return event
  }

  it('sends nothing from the box, let go of as any Enter is', async () => {
    const answers: unknown[] = []
    const { container } = await mount(AskBox, { ask: inWords, busy: '', onAnswer: (given: unknown) => answers.push(given) })
    const input = inputOf(container, 'familiar-reply')!
    typeInto(input, '最新的')
    await flush()
    for (const down of [key('keydown', { isComposing: true }), key('keydown', { keyCode: 229 })]) {
      input.dispatchEvent(down)
      input.dispatchEvent(key('keyup'))
    }
    expect(answers).toEqual([])
    // The Enter after it sends.
    input.dispatchEvent(key('keydown'))
    input.dispatchEvent(key('keyup'))
    expect(answers).toEqual([{ text: '最新的' }])
  })
})

describe('the folder a command is to be run in', () => {
  it('is said in the bubble beside the one that asks, where the command names one', async () => {
    const elsewhere = permission({ detail: { command: 'rm -rf dist', cwd: 'D:/another/project' } })
    const { container } = await mount(ColonyAsk, { ask: elsewhere, name: 'Tabby', busy: '', error: '' })
    expect(container.querySelector('[data-testid="bubble-cwd"]')?.textContent).toContain('D:/another/project')
    // None where it names none, nor for what is no approval.
    const plain = await mount(ColonyAsk, { ask: permission(), name: 'Tabby', busy: '', error: '' })
    expect(plain.container.querySelector('[data-testid="bubble-cwd"]')).toBeNull()
    const other = await mount(ColonyAsk, { ask: { ...confirmation, detail: { cwd: 'D:/x' } }, name: 'Tabby', busy: '', error: '' })
    expect(other.container.querySelector('[data-testid="bubble-cwd"]')).toBeNull()
  })
})

describe('where the cards are shown', () => {
  const member = (over: Partial<ColonyMember>): ColonyMember => ({
    id: 's1', name: 'Tabby', avatar: 'worker', leader: false, parent: null, look: 'waiting_user', said: '', hidden: false, ...over,
  })

  it('shows the question of the one the page opens it for beside it, not in its button, and a mark for the others', async () => {
    const given: unknown[] = []
    const asked: string[] = []
    const picked: string[] = []
    const lands = [{
      key: 'project:blog', name: 'blog', loose: false,
      members: [
        member({ ask: permission(), commission: 'c1' }),
        // Nothing known of what it asks (what happened is replayed): only that it waits.
        member({ id: 's2', name: 'Soot' }),
        member({ id: 's3', name: 'Ash', look: 'working', said: 'half way', ask: permission(), commission: 'c3' }),
        member({ id: 's4', name: 'Moss', ask: confirmation, commission: 'c4' }),
      ],
    }]
    const { container, state } = await mount(ColonyCanvas, {
      lands, askId: 's1', replaying: false, answering: { c1: '' }, failed: {},
      onAnswer: (id: string, answer: unknown) => given.push([id, answer]),
      onAsk: (id: string) => asked.push(id), onPickAsk: (id: string) => picked.push(id),
    })
    const card = container.querySelector('[data-ask-of="s1"]')
    expect(card).toBeTruthy()
    expect(card!.closest('button, [data-cat]')).toBeNull()
    expect(container.querySelectorAll('[data-ask-bubble]')).toHaveLength(1)
    // One at work asks nothing, whatever its card still carries; one that waits without a question has no mark.
    expect([...container.querySelectorAll('[data-ask-label]')].map(mark => mark.getAttribute('data-ask-label'))).toEqual(['s4'])
    expect(container.querySelector('[data-said="s3"]')?.textContent).toBe('half way')
    await press(card!.querySelector('[data-choice="deny"]'))
    await press(card!.querySelector('[data-testid="bubble-more"]'))
    await press(container.querySelector('[data-ask-label="s4"]'))
    expect(given).toEqual([['s1', { choice: 'deny' }]])
    expect(asked).toEqual(['s1'])
    expect(picked).toEqual(['s4'])
    // The page shows the other one's question instead: the first gets a mark.
    state.props = { ...state.props, askId: 's4' }
    await flush()
    expect(container.querySelector('[data-ask-of="s4"] [data-confirm="yes"]')).toBeTruthy()
    expect([...container.querySelectorAll('[data-ask-label]')].map(mark => mark.getAttribute('data-ask-label'))).toEqual(['s1'])
    // No question shown (what happened is replayed): no bubble at all.
    state.props = { ...state.props, askId: null, replaying: true }
    await flush()
    expect(container.querySelector('[data-ask-bubble]')).toBeNull()
  })

  it('tells whoever shows the questions that a sentence was not taken, where it asks to be told', async () => {
    const told: string[] = []
    let answers!: ReturnType<typeof useAskAnswers>
    let kept!: ReturnType<typeof useAskAnswers>
    await mount(defineComponent({
      setup() {
        answers = useAskAnswers(async () => {}, said => told.push(said))
        kept = useAskAnswers(async () => {})
        return () => null
      },
    }))
    api.answerCommission.mockResolvedValue({ success: true, note_taken: false })
    await answers.answer({ id: 'c1', ask: permission() }, { choice: 'deny', note: 'x' })
    await kept.answer({ id: 'c1', ask: permission() }, { choice: 'deny', note: 'x' })
    // Said elsewhere, since the card is gone with the answer; else kept with why answers were not taken.
    expect(told).toEqual([words.ask.noteLost])
    expect(answers.failedOf({ id: 'c1' })).toBe('')
    expect(kept.failedOf({ id: 'c1' })).toBe(words.ask.noteLost)
    // An answer that was not taken is kept with the question either way.
    api.answerCommission.mockRejectedValue({ code: 'not_taken' })
    await answers.answer({ id: 'c1', ask: permission() }, { choice: 'deny' })
    expect(answers.failedOf({ id: 'c1' })).toBe(words.ask.stale)
    expect(told.length).toBe(1)
  })

  it('answers in the card of the board, where pressing the card itself still opens the familiar', async () => {
    const card = {
      id: 's1', name: 'Tabby', preset: 'worker', avatar: 'worker', label: '', title: '', duty: '', doing: '', state: 'waiting_user', leader: false,
      commission: { id: 'c1', title: 'build the site', status: 'waiting_user', started_at: null, ask: confirmation },
    } as unknown as BoardCard
    const opened: unknown[] = []
    const answers: unknown[] = []
    const props = { card, answers: true, busy: '', error: 'It did not take that', onOpen: (which: unknown) => opened.push(which), onAnswer: (given: unknown) => answers.push(given) }
    const { container } = await mount(FamiliarCard, props)
    await press(container.querySelector('[data-confirm="yes"]'))
    expect(answers).toEqual([{ choice: 'yes', text: undefined }])
    expect(opened).toEqual([])
    expect(container.querySelector('[data-testid="familiar-card-error"]')?.textContent).toContain('It did not take that')
    await press(container.querySelector('[data-testid="familiar-open"]'))
    expect(opened).toEqual([card])
    // Where the card is one of a list to choose from, it only opens.
    const plain = await mount(FamiliarCard, { card })
    expect(plain.container.querySelector('[data-testid="familiar-ask"]')).toBeNull()
  })
})

describe('structured Plan Approval localization, stable value submission, and wording-based permission compatibility', () => {
  const planApprovalAsk = (over: Partial<BoardAsk> = {}): BoardAsk => ({
    id: 'q-plan-1',
    kind: 'questions',
    plan_approval: true,
    plan_title: 'Refactor auth',
    plan_steps: 3,
    plan_path: 'plans/auth.md',
    plan_text: '# Plan\n1. Split module\n2. Wire API\n3. Verify',
    header: 'Plan Approval',
    header_key: 'agent.ask.planApproval.header',
    question: 'Plan Approval: Refactor auth (3 steps)',
    question_key: 'agent.ask.planApproval.titleWithSteps',
    question_params: { title: 'Refactor auth', steps: 3 },
    questions: [{
      id: 'plan_decision',
      header: 'Plan Approval',
      header_key: 'agent.ask.planApproval.header',
      question: 'Plan Approval: Refactor auth (3 steps)',
      question_key: 'agent.ask.planApproval.titleWithSteps',
      question_params: { title: 'Refactor auth', steps: 3 },
      options: [
        {
          value: 'approve_keep',
          label: 'Approve and keep context (Recommended)',
          label_key: 'agent.ask.planApproval.approveKeepLabel',
          description: 'Lift the write lock and keep context.',
          description_key: 'agent.ask.planApproval.approveKeepDesc',
          role: 'approve',
        },
        {
          value: 'approve_clear',
          label: 'Approve and clear exploration context',
          label_key: 'agent.ask.planApproval.approveClearLabel',
          description: 'Lift the write lock and clear exploration history.',
          description_key: 'agent.ask.planApproval.approveClearDesc',
          role: 'approve',
        },
        {
          value: 'revise',
          label: 'Request revisions',
          label_key: 'agent.ask.planApproval.reviseLabel',
          description: 'Keep plan mode active to revise.',
          description_key: 'agent.ask.planApproval.reviseDesc',
          role: 'revise',
        },
      ],
    }],
    ...over,
  })

  const planLocale = {
    ask: {
      planApproval: {
        header: '方案审批',
        titleWithSteps: '方案审批：{title}（共 {steps} 步）',
        titleOnly: '方案审批：{title}',
        stepsOnly: '方案审批（共 {steps} 步）',
        fallbackQuestion: '请审核方案：{path}',
        approveKeepLabel: '批准并保留上下文（推荐）',
        approveKeepDesc: '解除写锁并沿用当前上下文。',
        approveClearLabel: '批准并清空上下文',
        approveClearDesc: '解除写锁并清空探索上下文。',
        reviseLabel: '要求修改',
        reviseDesc: '先修改方案。',
      },
    },
  }

  it('maps agent.ask.planApproval.* to power.ask.planApproval.* in AskBox and the bubble, and submits stable option.value', async () => {
    const answers: unknown[] = []
    const { container } = await mount(
      AskBox,
      { ask: planApprovalAsk(), busy: '', onAnswer: (given: unknown) => answers.push(given) },
      planLocale,
    )
    expect(container.querySelector('strong')?.textContent).toBe('方案审批')
    expect(container.querySelector('[data-testid="familiar-asked"]')?.textContent).toBe('方案审批：Refactor auth（共 3 步）')
    const keepBtn = container.querySelector('[data-option="approve_keep"]') as HTMLButtonElement
    expect(keepBtn).toBeTruthy()
    expect(keepBtn.textContent).toContain('批准并保留上下文（推荐）')
    expect(keepBtn.textContent).toContain('解除写锁并沿用当前上下文。')
    await press(keepBtn)
    // Submits stable value `approve_keep`, NOT the localized Chinese label!
    expect(answers).toEqual([{ selected: { 0: ['approve_keep'] }, text: '' }])

    // The bubble's summary also renders localized planApproval text, and leaves the picking to the whole question.
    const bubble = await mount(
      ColonyAsk,
      { ask: planApprovalAsk(), name: 'Planner', busy: '', error: '' },
      planLocale,
    )
    expect(bubble.container.querySelector('[data-testid="bubble-asked"]')?.textContent).toBe('方案审批：Refactor auth（共 3 步）')
    expect(bubble.container.querySelector('[data-option]')).toBeNull()
    expect(bubble.container.querySelector('[data-testid="bubble-answer"]')).toBeTruthy()
  })

  it('falls back cleanly to English payload copy when power.ask.planApproval keys are absent and keeps value=revise clickable without plan_text', async () => {
    const answers: unknown[] = []
    const noRoleNoPlan = planApprovalAsk({
      plan_text: '',
      questions: [{
        ...(planApprovalAsk().questions![0] as Record<string, unknown>),
        options: ((planApprovalAsk().questions![0] as { options: Array<Record<string, unknown>> }).options)
          .map(option => { const copy = { ...option }; delete copy.role; return copy }),
      }],
    })
    const { container } = await mount(
      AskBox,
      { ask: noRoleNoPlan, busy: '', onAnswer: (given: unknown) => answers.push(given) },
      { ask: { planApproval: undefined } },
    )
    expect(container.querySelector('strong')?.textContent).toBe('Plan Approval')
    expect(container.querySelector('[data-testid="familiar-asked"]')?.textContent).toBe('Plan Approval: Refactor auth (3 steps)')
    expect((container.querySelector('[data-option="approve_keep"]') as HTMLButtonElement).disabled).toBe(true)
    expect((container.querySelector('[data-option="approve_clear"]') as HTMLButtonElement).disabled).toBe(true)
    const reviseBtn = container.querySelector('[data-option="revise"]') as HTMLButtonElement
    expect(reviseBtn.disabled).toBe(false)
    await press(reviseBtn)
    expect(answers).toEqual([{ selected: { 0: ['revise'] }, text: '' }])
  })

  it('remains 100% compatible with structured page_question() permissions (wording/subject*, no lines)', async () => {
    const structuredPerm: BoardAsk = {
      id: 'q-perm-new',
      kind: 'permission',
      category: 'run_command',
      options: ['always', 'session', 'once', 'deny'],
      wording: 'run_command',
      subject: 'pytest -q',
      subject_cut: false,
      line: 'run the command pytest -q',
      line_cut: false,
      detail: { command: 'pytest -q', cwd: 'D:/repo', tool: 'bash' },
    }
    const i18n = createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power: words } } })
    const tr = (key: string, named?: Record<string, unknown>) => (named ? i18n.global.t(key, named) : i18n.global.t(key))
    const exists = (key: string) => i18n.global.te(key)
    expect(askWhole(structuredPerm)).toEqual({ kind: 'command', text: 'pytest -q' })
    expect(askLines(structuredPerm, tr, exists)[0]).toContain('bash')
    expect(askSummary(structuredPerm, tr, exists)).toContain('pytest -q')
    expect(askFacts(structuredPerm, tr, exists).some(f => f.name === 'cwd' && f.value === 'D:/repo')).toBe(true)

    const { container } = await mount(AskBox, { ask: structuredPerm, busy: '' })
    expect(container.querySelector('[data-testid="ask-whole"]')?.textContent).toBe('pytest -q')
    expect(container.querySelector('[data-choice="once"]')).toBeTruthy()
  })
})
