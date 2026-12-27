// @vitest-environment happy-dom
import { ElButton, ElDialog, ElMessage } from 'element-plus'
import { createPinia, getActivePinia, setActivePinia } from 'pinia'
import { createApp, defineComponent, h, nextTick, ref } from 'vue'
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
import OutsideDialogs from './OutsideDialogs.vue'
import { changeOutside, deleteOutside, getOutside, getOutsideSession, openOutside, refreshOutside, shareOutside } from './client'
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

function mounted(of: () => ReturnType<typeof h>, real = false) {
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp(defineComponent({ setup: () => { provideWords(); return of } }))
  app.config.warnHandler = () => {}
  // As much of them as it takes to press a button in one.
  if (real) app.component('ElDialog', ElDialog).component('ElButton', ElButton)
  else app.component('ElDialog', (props: { modelValue?: boolean }, { slots }) => (props.modelValue ? h('div', [slots.default?.(), slots.footer?.()]) : null))
  if (!real) app.component('ElButton', (_props: object, { slots, attrs }) => h('button', { 'data-testid': attrs['data-testid'] }, slots.default?.()))
  app.use(createI18n({ legacy: false, locale: 'zh-CN', messages: {}, missingWarn: false, fallbackWarn: false })).use(getActivePinia()!).mount(host)
  return { host, done: () => { app.unmount(); host.remove() } }
}
const page = async () => mounted(() => h(ElsewherePage))
async function dialog(real = false) {
  const at = ref<{ share: (runtime: string) => void } | null>(null)
  return { ...mounted(() => h(OutsideDialogs, { ref: at }), real), dialogs: () => at.value! }
}

describe('the groups', () => {
  it('goes by project, else by folder however it is written, the one last moved in first', () => {
    const rows = [
      row({ id: 'a', project: '', workdir: 'D:\\Shop\\', updated_at: 10 }), row({ id: 'b', project: '', workdir: 'd:/shop', updated_at: 30 }),
      row({ id: 'c', project: 'Move', workdir: 'D:\\x', updated_at: 20 }), row({ id: 'd', project: '', workdir: '', updated_at: 5 }),
    ]
    expect(groupOutside(rows, new Set()).map((group) => [group.name, group.rows.map((each) => each.id)])).toEqual([['shop', ['b', 'a']], ['Move', ['c']], ['', ['d']]])
  })
  it('keeps two folders apart that differ in a capital letter where that makes them two', () => {
    const rows = ['/work/Shop', '/work/shop/', '/work/shop', 'D:\\Shop', 'd:/shop/', '\\\\nas\\Shop', '//NAS/shop'].map((workdir, at) => row({ id: `${at}`, project: '', workdir, updated_at: 10 - at }))
    expect(groupOutside(rows, new Set()).map((group) => group.rows.map((each) => each.id))).toEqual([['0'], ['1', '2'], ['3', '4'], ['5'], ['6']])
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
  it('says nothing of a list that was had since of what could not be asked for before', async () => {
    const store = useOutsideStore()
    await store.load()
    let fail: (reason: unknown) => void = () => {}
    vi.mocked(refreshOutside).mockReturnValueOnce(new Promise((_done, no) => { fail = no }))
    const asking = store.refresh()
    store.choice.days = 90
    await store.load()
    fail(refused('agent_unreachable'))
    await asking
    expect(store.failure).toBeNull()
    vi.mocked(refreshOutside).mockRejectedValueOnce(refused('agent_unreachable'))
    await store.refresh()
    expect(store.failure).toBeTruthy()
  })
  it('goes by the last time one was opened, whatever comes of an earlier one', async () => {
    const store = useOutsideStore()
    const answers: { done: (of: { session: OutsideRow }) => void; fail: (reason: unknown) => void }[] = []
    vi.mocked(openOutside).mockImplementation(() => new Promise((done, fail) => { answers.push({ done, fail }) }))
    const [first, second] = [store.open('o-1'), store.open('o-1')]
    answers[0]!.fail(refused('outside_timeout'))
    expect(await first).toBe(false)
    // It is being read still, and nothing went wrong with that.
    expect([store.reading.has('o-1'), store.unread.size]).toEqual([true, 0])
    answers[1]!.done({ session: row({ epoch: 3 }) })
    expect(await second).toBe(true)
    expect([store.reading.has('o-1'), store.unread.size, store.rowOf('o-1')?.epoch]).toEqual([false, 0, 3])
    vi.mocked(openOutside).mockReset()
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

describe('what becomes of the list', () => {
  it('has one no more that was deleted, also where it cannot be asked for anew', async () => {
    const store = useOutsideStore()
    await store.load()
    const id = store.list!.sessions[0]!.id
    vi.mocked(deleteOutside).mockResolvedValueOnce({ success: true })
    vi.mocked(getOutside).mockRejectedValueOnce(refused('agent_unreachable'))
    await store.remove(id)
    await vi.waitFor(() => expect(store.failure).toBeTruthy())
    expect([store.rowOf(id), store.list!.sessions.length]).toEqual([null, LIST.sessions.length - 1])
  })
  it('is looked at for as long as its page is there', async () => {
    const store = useOutsideStore()
    const { done } = await page()
    expect(store.showing).toBe(true)
    done()
    expect(store.showing).toBe(false)
  })
  it('stays, and says so, where it could not be asked for anew', async () => {
    const store = useOutsideStore()
    const { host, done } = await page()
    await vi.waitFor(() => expect(store.list).toBeTruthy())
    expect(host.querySelector('[data-testid="outside-stale"]')).toBeNull()
    vi.mocked(refreshOutside).mockRejectedValueOnce(refused('agent_unreachable'))
    await store.refresh()
    await nextTick()
    expect(host.querySelector('[data-testid="outside-stale"]')?.textContent).toContain('下面还是之前找到的')
    await store.refresh()
    await nextTick()
    expect(host.querySelector('[data-testid="outside-stale"]')).toBeNull()
    vi.mocked(getOutside).mockRejectedValueOnce(refused('agent_unreachable'))
    store.choice.days = 90
    await vi.waitFor(() => expect(host.querySelector('[data-testid="outside-stale"]')).toBeTruthy())
    expect(store.list?.sessions).toHaveLength(LIST.sessions.length)
    done()
  })
  it('is where it was for whoever comes back', async () => {
    const store = useOutsideStore()
    await store.load()
    store.at = 420
    const { host, done } = await page()
    await vi.waitFor(() => expect(host.querySelector('.else__list')?.scrollTop).toBe(420))
    done()
  })
  it('is not empty where nobody says when one was used', async () => {
    vi.mocked(getOutside).mockResolvedValue({ ...LIST, sessions: [row({ id: 'q', updated_at: null })] })
    const { host, done } = await page()
    await vi.waitFor(() => expect(host.textContent).toContain('一共 1 个'))
    expect(host.textContent).not.toContain('这段时间里没有别处的会话')
    done()
  })
  it('hears nothing in one dialog of what was asked for in the one before', async () => {
    const { host, done, dialogs } = await dialog()
    await useOutsideStore().load()
    let late: (value: Awaited<ReturnType<typeof shareOutside>>) => void = () => {}
    vi.mocked(shareOutside).mockReturnValueOnce(new Promise((over) => { late = over }))
    const yes = () => document.querySelector<HTMLElement>('[data-testid="outside-share-yes"]')
    const [one, other] = LIST.abilities.map((each) => each.runtime)
    dialogs().share(one!)
    await vi.waitFor(() => expect(yes()).toBeTruthy())
    yes()!.click()
    await vi.waitFor(() => expect(shareOutside).toHaveBeenCalledTimes(1))
    dialogs().share(other!)
    late({ kept: ['C:/kept'], differing: [], skipped: [], elsewhere: [] })
    await new Promise((soon) => setTimeout(soon, 20))
    expect(document.body.textContent).not.toContain('C:/kept')
    expect(yes()).toBeTruthy()
    // Where the old folders are is told all the same, once that one is out of the way.
    ;(yes()!.previousElementSibling as HTMLElement).click()
    await vi.waitFor(() => expect(document.body.textContent).toContain('C:/kept'))
    expect(yes()).toBeNull()
    done()
    void host
  })
})

describe('the page was left before it was done', () => {
  it('tells what became of it once the user is back', async () => {
    const before = await dialog()
    await useOutsideStore().load()
    let late: (value: Awaited<ReturnType<typeof shareOutside>>) => void = () => {}
    vi.mocked(shareOutside).mockReturnValueOnce(new Promise((over) => { late = over }))
    before.dialogs().share(LIST.abilities[0]!.runtime)
    await vi.waitFor(() => expect(document.querySelector('[data-testid="outside-share-yes"]')).toBeTruthy())
    document.querySelector<HTMLElement>('[data-testid="outside-share-yes"]')!.click()
    await vi.waitFor(() => expect(shareOutside).toHaveBeenCalledTimes(1))
    before.done()
    late({ kept: ['C:/kept'], differing: ['a'], skipped: [], elsewhere: [] })
    await new Promise((soon) => setTimeout(soon, 20))
    const { done } = await dialog()
    await vi.waitFor(() => expect(document.body.textContent).toContain('C:/kept'))
    done()
    // Once is enough.
    const again = await dialog()
    await new Promise((soon) => setTimeout(soon, 20))
    expect(document.body.textContent).not.toContain('C:/kept')
    again.done()
  })
})

describe('what is said of sharing them, or keeping them apart', () => {
  async function asked(answer: () => Promise<Awaited<ReturnType<typeof shareOutside>>>) {
    const { done, dialogs } = await dialog()
    await useOutsideStore().load()
    vi.mocked(shareOutside).mockImplementationOnce(answer)
    dialogs().share(LIST.abilities[0]!.runtime)
    await vi.waitFor(() => expect(document.querySelector('[data-testid="outside-share-yes"]')).toBeTruthy())
    document.querySelector<HTMLElement>('[data-testid="outside-share-yes"]')!.click()
    await vi.waitFor(() => expect(shareOutside).toHaveBeenCalledTimes(1))
    await new Promise((soon) => setTimeout(soon, 20))
    return { text: document.body.textContent ?? '', done }
  }
  const nothing = { kept: [], differing: [], skipped: [], elsewhere: [] }
  const failed = (code: string, more: object = {}) => async () => { throw { response: { data: { detail: { code, message: 'in use', ...more } } } } }
  it('says where the part is that was split off for a moment, and how many of it are not the same', async () => {
    const { text, done } = await asked(failed('outside_in_use', { kept: ['C:/one.parting', 'C:/two.parting'], partly: [], differing: ['a', 'b'] }))
    expect(text).toContain('正在别处开着：in use\n中途分开过的那一份留作备份，在：C:/one.parting\nC:/two.parting\n2 个同名但内容不同')
    done()
  })
  it('says so where not all of that could be put with the others again, and what is known of it all the same', async () => {
    const { text, done } = await asked(failed('outside_in_use', { kept: ['C:/one.parting'], partly: ['C:/one.parting'], differing: ['a'] }))
    expect(text).toContain('在：C:/one.parting\n没能全部合回去，备份里可能有只在那里的内容\n1 个同名但内容不同')
    done()
  })
  it('says no more than why where nothing was left behind', async () => {
    const { text, done } = await asked(failed('outside_no_links', { kept: [], differing: [] }))
    expect(text).toContain('放会话的盘上建不了链接：in use')
    expect(text).not.toContain('备份，在')
    expect(text).not.toContain('内容不同')
    done()
  })
  it('does not say that it is done of those that lead elsewhere, but what to do', async () => {
    const { text, done } = await asked(async () => ({ ...nothing, elsewhere: ['Work', 'Home'] }))
    expect(text).toContain('还没分开：Work和Home。')
    expect(text).toContain('再点一次「共用」')
    expect(text).not.toContain('好了')
    done()
  })
  it.each([
    ['is told where the backup is once the user is back', { kept: ['C:/one.parting'], partly: ['C:/one.parting'], differing: ['a'] }],
    ['is said in passing where nothing was left behind', { kept: [], partly: [], differing: [] }],
  ])('that failed once nobody was there to see it, %s', async (_what, more) => {
    let fail: (reason: unknown) => void = () => {}
    const { done } = await asked(() => new Promise((_over, no) => { fail = no }))
    done()
    fail({ response: { data: { detail: { code: 'outside_in_use', message: 'in use', ...more } } } })
    await new Promise((soon) => setTimeout(soon, 20))
    const passing = [...document.querySelectorAll('.el-message')].map((each) => each.textContent).join()
    const back = await dialog()
    await new Promise((soon) => setTimeout(soon, 20))
    const seen = back.host.textContent ?? ''
    if (more.kept.length) {
      expect(passing).toBe('')
      expect(seen).toContain('正在别处开着：in use\n中途分开过的那一份留作备份，在：C:/one.parting\n没能全部合回去')
      expect(seen).toContain('1 个同名但内容不同')
      expect(seen).not.toContain('好了')
      expect(back.host.querySelector('[data-testid="outside-share-yes"]')).toBeNull()
    } else {
      expect(passing).toContain('正在别处开着：in use')
      expect(seen).toBe('')
    }
    back.done()
    ElMessage.closeAll()
    await vi.waitFor(() => expect(document.querySelector('.el-message')).toBeNull())
  })
  it('tells of those that lead elsewhere also where nobody was there to see it', async () => {
    let late: (value: Awaited<ReturnType<typeof shareOutside>>) => void = () => {}
    const { done } = await asked(() => new Promise((over) => { late = over }))
    done()
    late({ ...nothing, elsewhere: ['Work'] })
    await new Promise((soon) => setTimeout(soon, 20))
    const back = await dialog()
    await vi.waitFor(() => expect(document.body.textContent).toContain('还没分开：Work。'))
    back.done()
  })
})

describe('a dialog that is closed with its X, which hides itself first', () => {
  // Before the one it was asked for in is closed, or as that fades out.
  it.each([['before it is closed', true], ['as it is closed', true], ['as it is closed itself', false]])('tells what became of one, %s, and can be opened again', async (when, another) => {
    const { done, dialogs } = await dialog(true)
    await useOutsideStore().load()
    let late: (value: Awaited<ReturnType<typeof shareOutside>>) => void = () => {}
    vi.mocked(shareOutside).mockReturnValueOnce(new Promise((over) => { late = over }))
    const [one, other] = LIST.abilities.map((each) => each.runtime)
    const seen = () => [...document.querySelectorAll<HTMLElement>('.el-overlay')].find((each) => each.style.display !== 'none' && each.querySelector('.el-dialog__headerbtn'))
    const close = () => seen()!.querySelector<HTMLElement>('.el-dialog__headerbtn')!.click()
    const over = () => late({ kept: ['C:/kept'], differing: [], skipped: [], elsewhere: [] })
    dialogs().share(one!)
    await vi.waitFor(() => expect(seen()?.querySelector('[data-testid="outside-share-yes"]')).toBeTruthy())
    seen()!.querySelector<HTMLElement>('[data-testid="outside-share-yes"]')!.click()
    await vi.waitFor(() => expect(shareOutside).toHaveBeenCalledTimes(1))
    if (another) dialogs().share(other!)
    if (when.startsWith('before')) { over(); await new Promise((soon) => setTimeout(soon, 20)); close() } else { close(); over() }
    await vi.waitFor(() => expect(seen()?.textContent ?? '').toContain('C:/kept'), 2000)
    close()
    await vi.waitFor(() => expect(seen()).toBeUndefined(), 2000)
    dialogs().share(other!)
    await vi.waitFor(() => expect(seen()?.querySelector('[data-testid="outside-share-yes"]')).toBeTruthy(), 2000)
    done()
  })
})

describe('one that is shown', () => {
  const SESSION = { id: 'o-1', rev: 1, name: 'Fix it', runtime: 'codex', state: 'idle', outside: true, last_active_at: 1, commission: null } as unknown as SessionRow
  it('shows what was read before while its program is asked, and gives back what could not be sent', async () => {
    let answer: () => void = () => {}
    vi.mocked(getSessions).mockResolvedValue({ sessions: [], next: null, cursor: 1 } as never)
    vi.mocked(getOutsideSession).mockResolvedValue({ session: row({ id: 'o-1', runtime: 'codex' }) })
    vi.mocked(openOutside).mockReturnValue(new Promise((_done, fail) => { answer = () => fail(refused('outside_timeout')) }))
    const { host, done } = await talk()
    const reading = () => host.querySelector('[data-testid="outside-reading"]')
    await vi.waitFor(() => expect(reading()).toBeTruthy())
    const store = useAgencyStore()
    expect(reading()?.textContent).toContain('正在读')
    answer()
    await vi.waitFor(() => expect(reading()?.textContent).toContain('没读出来'))
    // Said all the same, and not taken: that is shown, with what to get it back by.
    store.sent.push({ id: 'x', session: 'o-1', text: 'my words', state: 'failed', failure: new Error('offline') } as never)
    await vi.waitFor(() => expect(host.textContent).toContain('my words'))
    // Seen, too: it does not wait for the conversation, which fades in once it was read.
    expect(host.querySelector('.stream__inner.is-drawn .stream__sent')?.textContent).toContain('my words')
    store.sent.splice(0)
    await vi.waitFor(() => expect(reading()).toBeTruthy())
    // What was read of it before is there at once, whether or not its program answers.
    store.journal!.put({ type: 'brief', from: 'user', id: 'b-1', turn: 't-1', cursor: 1, rev: 1, at: 1, text: 'kept from before' } as never)
    await vi.waitFor(() => expect(reading()).toBeNull())
    done()
  })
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
    vi.mocked(getOutline).mockImplementation(async () => ({ epoch, turns: [], between: [], cursor: 0 }))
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
    await real.startCommission('o-1', 'go on', 'n-1')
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
    // Whatever a name has in it is the name's.
    const odd = words!.said('outside.her.found', { kind: 'Codex', title: 'a\uE000b*\uE001' }, 20)
    expect(odd.map((piece) => piece.text).join('')).toContain('「a\uE000b*\uE001」')
    app.unmount()
  })
  it('marks as much in every language, each mark closed', () => {
    const marks = (text: string) => text.split(' | ').map((form) => form.split('**').length - 1)
    for (const words of Object.values(AGENCY_WORDS)) {
      for (const form of marks(words.outside.her.found)) expect(form).toBe(4)
      for (const form of marks(words.outside.her.some)) expect(form).toBe(2)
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
