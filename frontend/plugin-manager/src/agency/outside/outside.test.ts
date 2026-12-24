// @vitest-environment happy-dom
import { createPinia, getActivePinia, setActivePinia } from 'pinia'
import { createApp, defineComponent, h, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import request from '@/utils/request'
import AgencySession from '../AgencySession.vue'
import fixture from '../fixtures/outside.json'
import { getChanges, getJournal, getOutline, getSessions } from '../journal/client'
import type { SessionRow } from '../journal/types'
import { useAgencyStore } from '../store'
import { AGENCY_WORDS, provideWords } from '../words'
import type { Words } from '../words'
import ElsewherePage from './ElsewherePage.vue'
import { changeOutside, deleteOutside, getOutside, getOutsideSession, openOutside } from './client'
import { groupOutside, SHOWN } from './groups'
import { refusalOf, sessionOf, useOutsideStore } from './store'
import type { OutsideList, OutsideRow } from './types'

vi.mock('./client', () => ({
  getOutside: vi.fn(), openOutside: vi.fn(), changeOutside: vi.fn(), deleteOutside: vi.fn(), refreshOutside: vi.fn(), getOutsideSession: vi.fn(), shareOutside: vi.fn(),
}))
vi.mock('@/utils/request', () => ({ default: { get: vi.fn(() => new Promise(() => {})), request: vi.fn(() => new Promise(() => {})) } }))
vi.mock('../journal/client', async (load) => ({ ...(await load<typeof import('../journal/client')>()), getSessions: vi.fn(), getOutline: vi.fn(() => new Promise(() => {})), getJournal: vi.fn(() => new Promise(() => {})), getChanges: vi.fn(() => new Promise(() => {})) }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }) }))
const LIST = { total: 20, kinds: {}, ...fixture.list } as unknown as OutsideList
const row = (more: Partial<OutsideRow>): OutsideRow => ({ ...LIST.sessions[0]!, ...more })
const refused = (code: string, message = '') => ({ response: { data: { detail: { code, message } } } })

beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
  vi.clearAllMocks()
  vi.mocked(getOutside).mockResolvedValue(LIST)
})

describe('the groups', () => {
  it('goes by project, else by folder however it is written, the one last moved in first', () => {
    const rows = [
      row({ id: 'a', project: '', workdir: 'D:\\Shop\\', updated_at: 10 }), row({ id: 'b', project: '', workdir: 'd:/shop', updated_at: 30 }),
      row({ id: 'c', project: 'Move', workdir: 'D:\\x', updated_at: 20 }), row({ id: 'd', project: '', workdir: '', updated_at: 5 }),
    ]
    expect(groupOutside(rows, new Set()).map((group) => [group.name, group.rows.map((each) => each.id)])).toEqual([['shop', ['b', 'a']], ['Move', ['c']], ['', ['d']]])
  })
  it('shows a few of many, and does not hide a single one', () => {
    const many = (count: number) => Array.from({ length: count }, (_, at) => row({ id: `r${at}`, updated_at: at }))
    expect(groupOutside(many(SHOWN + 1), new Set())[0]!.shown).toHaveLength(SHOWN + 1)
    const [group] = groupOutside(many(SHOWN + 5), new Set())
    expect(group!.shown).toHaveLength(SHOWN)
    expect(groupOutside(many(SHOWN + 5), new Set([group!.key]))[0]!.shown).toHaveLength(SHOWN + 5)
  })
})

describe('the store', () => {
  it('keeps what the user left out and how far back, and not what was looked for once', async () => {
    const store = useOutsideStore()
    store.choice.off = ['codex']
    store.choice.days = 90
    store.choice.view = 'hidden'
    await Promise.resolve()
    setActivePinia(createPinia())
    expect(useOutsideStore().choice).toMatchObject({ off: ['codex'], days: 90, view: 'usual' })
  })
  it('shows the answer to the last question, whichever comes last', async () => {
    const store = useOutsideStore()
    let late: (value: OutsideList) => void = () => {}
    vi.mocked(getOutside).mockReturnValueOnce(new Promise((done) => { late = done }))
    const first = store.load()
    await store.load()
    late({ ...LIST, sessions: [] })
    await first
    expect(store.list?.sessions).toHaveLength(LIST.sessions.length)
  })
  it('says why one could not be read, with what the other program said', async () => {
    const store = useOutsideStore()
    vi.mocked(openOutside).mockRejectedValueOnce(refused('outside_not_signed_in', 'Authentication required'))
    expect(await store.open('o-1')).toBe(false)
    expect(store.unread.get('o-1')).toEqual({ code: 'not_signed_in', detail: 'Authentication required' })
    vi.mocked(openOutside).mockResolvedValueOnce({ session: row({ epoch: 2 }) })
    expect(await store.open('o-1')).toBe(true)
    expect([store.unread.size, store.rowOf('o-1')?.epoch]).toEqual([0, 2])
    expect(refusalOf(new Error('offline'))).toEqual({ code: 'failed', detail: '' })
  })
  it('leaves one where it is when its program would not delete it', async () => {
    const store = useOutsideStore()
    await store.load()
    vi.mocked(deleteOutside).mockRejectedValueOnce(refused('outside_in_use'))
    await expect(store.remove('o-1')).rejects.toBeTruthy()
    expect(store.rowOf('o-1')).not.toBeNull()
    vi.mocked(changeOutside).mockResolvedValueOnce({ session: row({ title: 'new' }), there: false })
    expect(await store.change('o-1', { title: 'new' })).toBe(false)
    expect(store.rowOf('o-1')?.title).toBe('new')
  })
})

describe('one that is shown', () => {
  const SESSION = { id: 'o-1', rev: 1, name: 'Fix it', runtime: 'codex', state: 'idle', outside: true, last_active_at: 1, commission: null } as unknown as SessionRow
  async function talk() {
    const store = useAgencyStore()
    await store.loadSessions()
    store.show('o-1')
    const host = document.createElement('div')
    const app = createApp(defineComponent({ setup: () => { provideWords(); return () => h(AgencySession) } }))
    app.config.warnHandler = () => {}
    app.use(createI18n({ legacy: false, locale: 'zh-CN', messages: {}, missingWarn: false, fallbackWarn: false })).use(getActivePinia()!).mount(host)
    return { host, done: () => { app.unmount(); store.show(null) } }
  }
  it('is asked about again as the list changes, also where the list does not have it', async () => {
    const store = useOutsideStore()
    vi.mocked(openOutside).mockResolvedValueOnce({ session: row({ id: 'o-1', missing: false }) })
    await store.open('o-1')
    vi.mocked(getOutsideSession).mockResolvedValueOnce({ session: row({ id: 'o-1', missing: true }) })
    store.changed()
    await vi.waitFor(() => expect(store.rowOf('o-1')?.missing).toBe(true))
    expect(getOutside).not.toHaveBeenCalled()
  })
  it('is known to be gone where that is why it could not be read', async () => {
    const store = useOutsideStore()
    vi.mocked(openOutside).mockRejectedValueOnce(refused('outside_gone'))
    vi.mocked(getOutsideSession).mockResolvedValueOnce({ session: row({ id: 'o-1', missing: true }) })
    expect(await store.open('o-1')).toBe(false)
    expect(store.rowOf('o-1')?.missing).toBe(true)
  })
  it('is begun again where its own program wrote it anew, whichever answer tells of that', async () => {
    let epoch = 3
    vi.mocked(getOutline).mockImplementation(async () => ({ epoch, turns: [], between: [] }))
    vi.mocked(getJournal).mockImplementation(async () => ({ epoch, entries: [], before: null }))
    vi.mocked(getChanges).mockImplementation(async () => ({ epoch, entries: [], next: null }))
    const store = useAgencyStore()
    store.show('o-1')
    const before = store.journal!
    await store.readOn('o-1')
    await store.readOn('o-1')
    expect([store.journal === before, store.again]).toEqual([true, 0])
    // It was missed as it happened: what is asked for after a break in the connection tells of it.
    epoch = 4
    await before.load()
    expect([store.journal === before, store.again]).toEqual([false, 1])
    await vi.waitFor(() => expect(store.journal!.ready.value).toBe(true))
    expect(store.again).toBe(1)
    store.show(null)
  })
  it('is read on like any other once the user said something to it here', async () => {
    vi.mocked(getSessions).mockResolvedValue({ sessions: [SESSION], next: null, cursor: 1 } as never)
    vi.mocked(openOutside).mockResolvedValue({ session: row({ id: 'o-1', runtime: 'codex' }) })
    const { host, done } = await talk()
    await vi.waitFor(() => expect(openOutside).toHaveBeenCalledWith('o-1'))
    await vi.waitFor(() => expect(host.querySelector('textarea')?.placeholder).toBe('接着说，Codex 那边也会看到'))
    done()
  })
  it('can be stopped while something is in hand in it, also once it is gone there; then nothing more is said in it', async () => {
    for (const status of ['working', 'done']) {
      vi.mocked(getSessions).mockResolvedValue({ sessions: [{ ...SESSION, commission: { id: 'c-1', status } }], next: null, cursor: 1 } as never)
      vi.mocked(openOutside).mockResolvedValue({ session: row({ id: 'o-1', runtime: 'codex', missing: true }) })
      const { host, done } = await talk()
      await vi.waitFor(() => expect(useOutsideStore().rowOf('o-1')?.missing).toBe(true))
      await nextTick()
      const at = (id: string) => host.querySelector(`[data-testid="${id}"]`)
      expect([Boolean(at('composer-stop')), Boolean(at('outside-shut'))]).toEqual(status === 'working' ? [true, false] : [false, true])
      done()
      setActivePinia(createPinia())
    }
  })
})

describe('the page of all of them', () => {
  it('lets go of an account that is asked for no more', async () => {
    const store = useOutsideStore()
    const place = (account: string) => ({ ...LIST.places[0]!, account })
    vi.mocked(getOutside).mockResolvedValue({ ...LIST, places: [place('own'), place('acct-x')] })
    const app = createApp(defineComponent({ setup: () => { provideWords(); return () => h(ElsewherePage) } }))
    app.config.warnHandler = () => {}
    app.use(createI18n({ legacy: false, locale: 'zh-CN', messages: {}, missingWarn: false, fallbackWarn: false })).use(getActivePinia()!).mount(document.createElement('div'))
    await vi.waitFor(() => expect(store.list?.places).toHaveLength(2))
    store.choice.account = 'acct-x'
    await nextTick()
    expect(store.choice.account).toBe('acct-x')
    // They were given one set of sessions: only the sign-in of this computer is asked from here on.
    vi.mocked(getOutside).mockResolvedValue({ ...LIST, places: [place('own')] })
    await store.load()
    await vi.waitFor(() => expect(store.choice.account).toBe(''))
    app.unmount()
  })
})

describe('what is asked', () => {
  it('leaves kinds out where the list is cut, and not after', async () => {
    const store = useOutsideStore()
    store.choice.off = ['codex']
    await store.load()
    expect(vi.mocked(getOutside).mock.calls[0]![0]).toMatchObject({ without: ['codex'] })
  })
  it('waits for what the user says as long as the host may take to read what came before it', async () => {
    const real = await vi.importActual<typeof import('../journal/client')>('../journal/client')
    vi.mocked(request.request).mockResolvedValueOnce({ commission_id: 'c' })
    await real.startCommission('o-1', 'go on')
    expect(vi.mocked(request.request).mock.calls[0]![0].timeout).toBeGreaterThanOrEqual(150_000)
  })
})

describe('the words', () => {
  it('has what matters most in what she says stand out, and nothing for the asterisks of a title', () => {
    let words: Words | undefined
    const app = createApp(defineComponent({ setup: () => { words = provideWords(); return () => h('i') } }))
    app.use(createI18n({ legacy: false, locale: 'zh-CN', messages: {} })).mount(document.createElement('div'))
    const said = words!.said('outside.her.found', { kind: 'Codex', title: 'fix **all** of it' }, 20)
    expect(said.filter((piece) => piece.strong).map((piece) => piece.text)).toEqual(['20 个', 'Codex'])
    expect(said.map((piece) => piece.text).join('')).toBe('一共 20 个，最近的是在 Codex 里聊的「fix **all** of it」。')
    app.unmount()
  })
  it('marks as much in every language, each mark closed', () => {
    const marks = (text: string) => text.split(' | ').map((form) => form.split('**').length - 1)
    for (const words of Object.values(AGENCY_WORDS)) {
      for (const form of marks(words.outside.her.found)) expect(form).toBe(4)
      const { oneWaits, manyWait, failed, someBusy } = words.home.her
      for (const text of [oneWaits, manyWait, failed, someBusy]) for (const form of marks(text)) expect(form).toBe(2)
    }
  })
  it('has one for every reason and ending there is, in every language', () => {
    const keys = (value: object): string[] => Object.entries(value).flatMap(([key, each]) => (typeof each === 'object' ? keys(each).map((below) => `${key}.${below}`) : [key]))
    const mine = keys(AGENCY_WORDS['en-US'].outside).sort()
    for (const words of Object.values(AGENCY_WORDS)) expect(keys(words.outside).sort()).toEqual(mine)
    for (const { deletes } of LIST.abilities) if (deletes) expect(mine).toContain(`remove.${deletes}`)
  })
  it('makes a line of the agency of one, that is nobody’s and has nothing in hand', () => {
    expect(sessionOf(row({ title: '' }), 'No title')).toMatchObject({ name: 'No title', preset: '', commission: null, state: 'idle' })
  })
})
