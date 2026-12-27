// @vitest-environment happy-dom
/** An answer given on a familiar's page, when the replies, what is pushed and what the user does come in any order. */
import { createPinia } from 'pinia'
import { createApp, defineComponent, h, nextTick } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { answerCommission, settleRequest, stopCommission } from '@/api/console'
import { i18n } from '@/i18n'
import AgencySession from './AgencySession.vue'
import fixture from './fixtures/sessions.json'
import { getSessions, openStream } from './journal/client'
import type { StreamHandlers } from './journal/client'
import type { SessionRow } from './journal/types'
import { useAgencyStore } from './store'
import { provideWords } from './words'

/** What stands on the page: the card of the question, as far as it matters here, and the line that says what went wrong. */
const page = vi.hoisted(() => ({ card: null as null | { answer: (given: object, andStop: boolean) => Promise<void>; $emit: (what: string) => void }, heed: '' }))
const empty = vi.hoisted(() => () => ({ default: { render: () => null, methods: { focus() {} } } }))
vi.mock('./components/AskCard.vue', () => ({ default: {
  props: ['row', 'ask', 'commission', 'quiet', 'stopping', 'answer'], emits: ['stop'], render: () => null,
  created() { page.card = this as never }, unmounted() { page.card = null },
} }))
vi.mock('./components/HeedLine.vue', () => ({ default: { props: ['said', 'bad', 'closes'], render(this: { said: string }) { page.heed = this.said; return null }, unmounted() { page.heed = '' } } }))
vi.mock('./components/TalkStream.vue', empty)
vi.mock('./components/ComposerBox.vue', empty)
vi.mock('./components/UnderBar.vue', empty)
vi.mock('./sessions/NoticeLine.vue', empty)
vi.mock('./board/OverviewBar.vue', empty)
vi.mock('./board/SmallNumbers.vue', empty)
vi.mock('./board/meter', () => ({ useMeter: () => ({ value: null }) }))
vi.mock('./board/made', () => ({ useMade: () => ({ value: [] }) }))
vi.mock('./board/task', () => ({ readTask: () => {}, taskOf: () => null }))
vi.mock('./quotaNote', () => ({ useQuotaNote: () => ({ said: { value: '' }, seen: () => {} }) }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useRoute: () => ({ query: {}, params: {} }) }))
vi.mock('./outside/client', () => ({ getOutside: vi.fn(async () => ({ sessions: [], abilities: [], next: null })), getOutsideSession: vi.fn(), openOutside: vi.fn(), deleteOutside: vi.fn(), changeOutside: vi.fn(), refreshOutside: vi.fn() }))
vi.mock('./journal/client', () => ({
  getSessions: vi.fn(), getKinds: vi.fn(async () => ({ default: 'builtin', runtimes: [] })), getOutline: vi.fn(async () => ({ turns: [], between: [], cursor: 0 })),
  getJournal: vi.fn(async () => ({ entries: [], before: null })), getChanges: vi.fn(async () => ({ entries: [], next: null })), pinSession: vi.fn(), markRead: vi.fn(async () => ({})), startCommission: vi.fn(), openStream: vi.fn(),
}))
vi.mock('@/api/console', async (load) => {
  const settle = vi.fn()
  return {
    ...(await load<typeof import('@/api/console')>()), answerCommission: vi.fn(), stopCommission: vi.fn(), settleRequest: settle,
    whatBecameOf: async (number: string, commission: string) => settle(number, commission).catch(() => null),
  }
})

const offline = new Error('Network Error')
const NOT_STOPPED = '没能让它停下'
const settle = async () => { for (let round = 0; round < 12; round += 1) await Promise.resolve(); await nextTick(); await nextTick() }
let pushed: StreamHandlers | null = null
let rev = 5
let store: ReturnType<typeof useAgencyStore>
let leave = () => {}
/** As the host tells of it: what it asks, and how the work stands. */
const stands = async (ask: string | null, status = 'working') => {
  rev += 1
  const row = { ...(fixture.sessions[0] as unknown as SessionRow), id: 'a', rev, cursor: rev, state: ask ? 'waiting_user' : 'working', ask: ask ? { id: ask, kind: 'questions', questions: [] } : null, commission: { id: 'c1', title: '', run: 3, status: ask ? 'waiting_user' : status } } as unknown as SessionRow
  vi.mocked(getSessions).mockResolvedValue({ sessions: [row], next: null, cursor: rev })
  pushed?.sessions({ sessions: [row] })
  await settle()
}
const elsewhere = () => document.querySelector('[data-testid="ask-elsewhere"]')?.textContent ?? ''
/** Answered; what comes of it is not waited for. */
const give = async (andStop = false) => { void page.card!.answer({ choice: 'once' }, andStop).catch(() => {}); await settle() }
/** What became of each answer, by its number, in the order they were given: null where nobody can say yet. */
let becomes: (object | null)[] = []
const known = async (...states: (object | null)[]) => { becomes = states; await vi.advanceTimersByTimeAsync(3000); await settle() }

beforeEach(async () => {
  vi.useFakeTimers()
  i18n.global.locale.value = 'zh-CN'
  Object.assign(page, { card: null, heed: '' })
  becomes = []
  rev = 5
  pushed = null
  vi.mocked(openStream).mockImplementation((_session, handlers) => { pushed = handlers; return { close: vi.fn(), last: () => '' } })
  vi.mocked(answerCommission).mockReset().mockRejectedValue(offline)
  vi.mocked(stopCommission).mockReset().mockRejectedValue(offline)
  vi.mocked(settleRequest).mockReset().mockImplementation(async (number) => {
    const at = vi.mocked(answerCommission).mock.calls.findIndex((call) => call[1].request === number)
    if (!becomes[at]) throw offline
    return becomes[at] as never
  })
  const pinia = createPinia()
  store = useAgencyStore(pinia)
  await stands('q1')
  await store.start()
  pushed!.open()
  store.show('a')
  await settle()
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp(defineComponent({ setup: () => { provideWords(); return () => h(AgencySession) } }))
  app.use(i18n).use(pinia).mount(host)
  leave = () => { app.unmount(); host.remove() }
  await settle()
})
afterEach(() => { leave(); store.stop(); vi.useRealTimers() })

describe('an answer no reply came to', () => {
  it('is known as given from here once the host says so, and what did not stop is said', async () => {
    await give(true)
    await stands(null)
    expect(elsewhere()).toBe('')
    await known({ state: 'taken', stopped: false, code: 'not_stopped' })
    expect(page.heed).toContain(NOT_STOPPED)
  })
  it('given twice, that one of them did not get there does not hide what became of the other', async () => {
    await give(true)
    await give(true)
    await known(null, { state: 'not_taken' })
    await stands(null)
    expect(elsewhere()).toBe('')
    await known({ state: 'taken', stopped: false, code: 'not_stopped' }, { state: 'not_taken' })
    expect(page.heed).toContain(NOT_STOPPED)
  })
  it('and then the cross, which did not get there: it was not answered elsewhere, and that it was not stopped stays', async () => {
    await give()
    page.card!.$emit('stop')
    await settle()
    const why = page.heed
    expect(why).not.toBe('')
    await stands(null)
    expect(elsewhere()).toBe('')
    await known({ state: 'taken' })
    expect([page.heed, page.card]).toEqual([why, null])
  })
  it('and stopped by the cross since, it is not said that it could not be', async () => {
    await give(true)
    vi.mocked(stopCommission).mockResolvedValueOnce({ status: 'cancelled' })
    page.card!.$emit('stop')
    await settle()
    await stands(null, 'cancelled')
    await known({ state: 'taken', stopped: false, code: 'not_stopped' })
    expect(page.heed).toBe('')
  })
  it('gone with the work as the host was begun anew, nobody says that it was answered elsewhere', async () => {
    await give()
    await known({ state: 'not_taken' })
    await stands(null, 'failed')
    expect(elsewhere()).toBe('')
  })
  it.each(['working', 'done'])('and answered elsewhere, that is said: %s', async (status) => {
    await give()
    await known({ state: 'not_taken' })
    await stands(null, status)
    expect(elsewhere()).toContain('别处')
  })
})
