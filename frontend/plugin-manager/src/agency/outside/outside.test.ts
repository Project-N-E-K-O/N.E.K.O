// @vitest-environment happy-dom
import { createPinia, setActivePinia } from 'pinia'
import { createApp, defineComponent, h } from 'vue'
import { createI18n } from 'vue-i18n'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import fixture from '../fixtures/outside.json'
import { AGENCY_WORDS, provideWords } from '../words'
import type { Words } from '../words'
import { changeOutside, deleteOutside, getOutside, openOutside } from './client'
import { groupOutside, SHOWN } from './groups'
import { refusalOf, sessionOf, useOutsideStore } from './store'
import type { OutsideList, OutsideRow } from './types'

vi.mock('./client', () => ({
  getOutside: vi.fn(), openOutside: vi.fn(), changeOutside: vi.fn(), deleteOutside: vi.fn(), refreshOutside: vi.fn(), getOutsideSession: vi.fn(), shareOutside: vi.fn(),
}))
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
