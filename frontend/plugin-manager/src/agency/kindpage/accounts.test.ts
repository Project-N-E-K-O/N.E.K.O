// @vitest-environment happy-dom
import ElementPlus from 'element-plus'
import { createPinia } from 'pinia'
import { createApp, defineComponent, h, nextTick } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { i18n } from '@/i18n'
import kinds from '../fixtures/kinds.json'
import runtimes from '../fixtures/runtimes.json'
import SessionHead from '../components/SessionHead.vue'
import type { SessionRow } from '../journal/types'
import type { KindAccount } from '../summon/accounts'
import { addKey, addSignIn, askOwn, changeKey, checkAccount, listAccounts, listKinds, readKind, removeAccount, renameAccount, signInAgain } from '../summon/client'
import type { KindRow } from '../summon/kindRow'
import { provideWords } from '../words'
import KindPage from './KindPage.vue'

const at_ = vi.hoisted(() => ({ query: {} as Record<string, string> }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }), useRoute: () => at_ }))
// The menu is Element Plus's own, with a layer and timers; what it offers, and what is done with what it says, is ours.
vi.mock('@/components/console/ActionMenu.vue', () => ({
  default: { props: ['items'], emits: ['select'], template: '<span><button v-for="item in items" type="button" :key="item.id" @click="$emit(\'select\', item.id)">{{ item.label }}</button></span>' },
}))
vi.mock('../summon/client', () => ({
  listKinds: vi.fn(), readKind: vi.fn(), listAccounts: vi.fn(), addSignIn: vi.fn(), addKey: vi.fn(), askOwn: vi.fn(), checkAccount: vi.fn(), signInAgain: vi.fn(), changeKey: vi.fn(), renameAccount: vi.fn(), removeAccount: vi.fn(),
}))

const ROWS = [...runtimes.runtimes, ...kinds.runtimes] as unknown as KindRow[]
/** As of now: what was to be full again a year ago is full again. */
const BY = Date.now() / 1000 - 1_766_300_000
const ACCOUNTS = JSON.parse(JSON.stringify(kinds.accounts), (key, value) => (['read_at', 'resets_at'].includes(key) && typeof value === 'number' ? value + BY : value)) as Record<string, KindAccount[]>
const made = (more: Partial<KindAccount> = {}): KindAccount => ({
  id: 'acc_new', name: '新的', login: 'subscription', state: 'signing_in', code: null, same_as: null, identity: null, quota: null, used_by: [], can: { rename: true, sign_in: false, delete: false, check: false }, ...more,
})
const refusal = (code: string) => ({ response: { status: 409, data: { detail: { code } } } })

let unmount: (() => void) | null = null
const changed = vi.fn()
async function show(kind: string) {
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp(defineComponent({ setup: () => { provideWords(); return () => h(KindPage, { kind, onAccounts: changed }) } }))
  app.use(i18n).use(createPinia()).use(ElementPlus).mount(host)
  unmount = () => { app.unmount(); host.remove(); document.body.replaceChildren() }
  await settle()
}
const at = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`)
const line = (id: string) => document.querySelector<HTMLElement>(`.alist__row[data-account="${id}"]`)
const settle = async () => { for (let round = 0; round < 14; round += 1) await Promise.resolve(); await nextTick(); await nextTick() }
async function press(id: string) { at(id)!.click(); await settle() }
const go = () => press('account-go')
/** What an Enter in a field comes to. */
const enter = async () => { document.querySelector<HTMLFormElement>('form.desk')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); await settle() }
async function type(field: string, text: string) {
  const input = document.querySelector<HTMLInputElement>(`.desk__field[data-field="${field}"] input`)!
  input.value = text
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await settle()
}
async function choose(id: string, what: string) {
  [...line(id)!.querySelectorAll<HTMLElement>('button')].find((one) => one.textContent!.trim() === what)!.click()
  await settle()
}
const closed = () => vi.waitFor(() => expect(dialog()).toBeNull())
const dialog = () => [...document.querySelectorAll<HTMLElement>('.el-overlay')].find((one) => one.style.display !== 'none') ?? null

beforeEach(() => {
  vi.clearAllMocks()
  at_.query = {}
  vi.mocked(listKinds).mockResolvedValue({ default: 'builtin', runtimes: ROWS })
  vi.mocked(readKind).mockImplementation(async (name) => ROWS.find((row) => row.name === name)!)
  vi.mocked(listAccounts).mockImplementation(async (name) => ({ accounts: structuredClone(ACCOUNTS[name] ?? []), default: 'own' }))
  vi.mocked(checkAccount).mockImplementation(async (name, id) => ({ account: ACCOUNTS[name]!.find((each) => each.id === id)! }))
})
afterEach(() => { unmount?.(); unmount = null; vi.useRealTimers() })

describe('adding a sign-in', () => {
  it('says first what a second one does and does not do, and only then opens a window', async () => {
    vi.mocked(addSignIn).mockResolvedValue({ account: made(), window: true, command: 'x', then: null })
    await show('codex')
    await press('account-add')
    expect(at('account-second')!.textContent).toContain('没有任何办法保证账号不被封')
    await type('name', ' 家里的 ')
    // What was said there is agreed to with the button, not with an Enter that was meant for the field.
    await enter()
    expect(addSignIn).not.toHaveBeenCalled()
    await go()
    expect(addSignIn).toHaveBeenCalledWith('codex', '家里的', true)
    await closed()
    expect(line('acc_new')!.textContent).toContain('在等你登录')
    expect(changed).toHaveBeenCalled()
  })
  it('of the first says nothing of the kind, unless the host wants it said: then it is asked again', async () => {
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [structuredClone(ACCOUNTS['claude-code']![0]!)], default: 'own' })
    vi.mocked(addSignIn).mockRejectedValueOnce(refusal('account_confirm')).mockResolvedValueOnce({ account: made(), window: true, command: 'x', then: null })
    await show('claude-code')
    await press('account-add')
    expect(at('account-second')).toBeNull()
    await go()
    expect(addSignIn).toHaveBeenLastCalledWith('claude-code', '', false)
    expect(at('account-second')).not.toBeNull()
    expect(at('account-trouble')).toBeNull()
    await go()
    expect(addSignIn).toHaveBeenLastCalledWith('claude-code', '', true)
  })
  it('hands over the command where no window can be opened, and goes only once the sign-in is seen', async () => {
    vi.mocked(addSignIn).mockResolvedValue({ account: made({ can: { rename: true, sign_in: true, delete: true, check: true } }), window: false, command: 'codex-acp login', then: '/login' })
    await show('codex')
    await press('account-add')
    await go()
    expect(document.querySelector('.desk__command')!.textContent).toBe('codex-acp login')
    expect(dialog()!.textContent).toContain('打开以后输入 /login')
    vi.mocked(checkAccount).mockResolvedValueOnce({ account: made({ state: 'needs_login' }) })
    await go()
    expect(checkAccount).toHaveBeenLastCalledWith('codex', 'acc_new')
    expect(at('account-trouble')!.textContent).toContain('还没看到登录')
    vi.mocked(checkAccount).mockResolvedValueOnce({ account: made({ state: 'ok' }) })
    await go()
    await closed()
  })
  it('goes as well where its program does not say who is signed in: it can be worked with', async () => {
    vi.mocked(addSignIn).mockResolvedValue({ account: made({ can: { rename: true, sign_in: true, delete: true, check: true } }), window: false, command: 'codex-acp login', then: null })
    await show('codex')
    await press('account-add')
    await go()
    vi.mocked(checkAccount).mockResolvedValueOnce({ account: made({ state: 'unknown' }) })
    await go()
    await closed()
    expect(document.body.textContent).toContain('没查出来登没登好')
  })
  it('that was put away leaves alone what was opened after it', async () => {
    vi.mocked(addSignIn).mockResolvedValue({ account: made({ can: { rename: true, sign_in: true, delete: true, check: true } }), window: false, command: 'codex-acp login', then: null })
    await show('codex')
    await press('account-add')
    await go()
    let answer: (read: { account: KindAccount }) => void = () => {}
    vi.mocked(checkAccount).mockReturnValueOnce(new Promise((resolve) => { answer = resolve }))
    await go()
    ;[...dialog()!.querySelectorAll<HTMLElement>('button')].find((each) => each.textContent!.trim() === '先放着')!.click()
    await settle()
    await choose('acc_work', '改备注名')
    await type('name', '换个叫法')
    expect(at('account-go')!.classList.contains('is-loading')).toBe(false)
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [...structuredClone(ACCOUNTS.codex!), made({ state: 'ok' })], default: 'own' })
    answer({ account: made({ state: 'ok' }) })
    await settle()
    // One that closes is gone only a moment later.
    await new Promise((passed) => setTimeout(passed, 120))
    expect(dialog()).not.toBeNull()
    expect(document.querySelector<HTMLInputElement>('.desk__field[data-field="name"] input')!.value).toBe('换个叫法')
    // What came of it is on the page all the same.
    expect(line('acc_new')!.dataset.state).toBe('ok')
    // Neither does one that was to be signed in to and has no window turn into it.
    let begun: (sign: Awaited<ReturnType<typeof signInAgain>>) => void = () => {}
    vi.mocked(signInAgain).mockReturnValueOnce(new Promise((resolve) => { begun = resolve }))
    await choose('acc_spare', '重新登录')
    await choose('acc_work', '改备注名')
    begun({ account: { ...ACCOUNTS.codex![2]!, state: 'signing_in' }, window: false, command: 'x', then: null })
    await settle()
    expect(document.querySelector('.desk__command')).toBeNull()
  })
  it('that is changed twice has what was done last, whichever answer comes last', async () => {
    await show('codex')
    const named = (name: string) => ({ ...ACCOUNTS.codex![1]!, name })
    let first: (read: { account: KindAccount }) => void = () => {}
    vi.mocked(renameAccount).mockReturnValueOnce(new Promise((resolve) => { first = resolve })).mockResolvedValueOnce({ account: named('第二个') })
    await choose('acc_work', '改备注名')
    await type('name', '第一个')
    await go()
    ;[...dialog()!.querySelectorAll<HTMLElement>('button')].find((each) => each.textContent!.trim() === '取消')!.click()
    await settle()
    await choose('acc_work', '改备注名')
    await type('name', '第二个')
    await go()
    expect(line('acc_work')!.textContent).toContain('第二个')
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [ACCOUNTS.codex![0]!, named('第二个')], default: 'own' })
    first({ account: named('第一个') })
    await settle()
    expect(line('acc_work')!.textContent).toContain('第二个')
  })
  it('by key asks for what the kind takes, and sends only what was filled in', async () => {
    vi.mocked(addKey).mockResolvedValue({ account: made({ login: 'key', state: 'unknown', can: { rename: true, sign_in: true, delete: true, check: false } }) })
    await show('claude-code')
    await press('account-add')
    const title = document.querySelector('.el-dialog__title')!.textContent
    document.querySelector<HTMLElement>('[data-way="key"]')!.click()
    await settle()
    expect(document.querySelector('.el-dialog__title')!.textContent).toBe(title)
    // Whom it is handed to is said where it is typed.
    expect(at('account-key-note')!.textContent).toContain('它跑的命令也看得到')
    // It is covered as it is typed.
    expect(document.querySelector<HTMLInputElement>('.desk__field[data-field="key"] input')!.type).toBe('password')
    expect([...document.querySelectorAll<HTMLElement>('.desk__field')].map((one) => one.dataset.field)).toEqual(['key', 'base_url', 'model', 'name'])
    expect(at('account-second')).toBeNull()
    expect((at('account-go') as HTMLButtonElement).disabled).toBe(true)
    await type('key', ' sk-1 ')
    vi.mocked(addKey).mockRejectedValueOnce(refusal('account_bad_url'))
    await go()
    expect(at('account-trouble')!.textContent).toBe('地址要以 http:// 或 https:// 开头')
    await go()
    expect(addKey).toHaveBeenLastCalledWith('claude-code', '', { key: 'sk-1' })
    // It cannot be asked about, so nothing is said of it but that it has a key; and it can be given another.
    expect(line('acc_new')!.textContent).toContain('用密钥')
    expect(line('acc_new')!.querySelector('.alist__state')).toBeNull()
    vi.mocked(changeKey).mockResolvedValue({ account: made({ login: 'key', state: 'unknown' }) })
    await choose('acc_new', '换密钥')
    expect(document.querySelector<HTMLInputElement>('.desk__field[data-field="key"] input')!.value).toBe('')
    await type('model', 'm-2')
    await go()
    expect(changeKey).toHaveBeenCalledWith('claude-code', 'acc_new', { model: 'm-2' })
  })
  it('offers a key alone where the sign-in is the whole computer’s', async () => {
    vi.mocked(listKinds).mockResolvedValue({ default: 'builtin', runtimes: ROWS.map((row) => (row.name === 'codebuddy' ? { ...row, accounts: { ...row.accounts!, signed_in: 'unknown' as const } } : row)) })
    vi.mocked(readKind).mockResolvedValue({} as KindRow)
    await show('codebuddy')
    await press('account-add')
    expect(document.querySelector('.desk__ways')).toBeNull()
    expect(document.querySelector('.desk__field[data-field="region"] .el-select')).not.toBeNull()
  })
})

describe('where none of the sign-ins holds', () => {
  const LAPSED = [{ ...ACCOUNTS.codex![0]!, state: 'needs_login' as const, quota: null }, made({ state: 'needs_login', can: { rename: true, sign_in: true, delete: true, check: true } })]
  const codex = (signed_in: 'yes' | 'no') => { const row = ROWS.find((each) => each.name === 'codex')!; return { ...row, installation: { path: null, install_help: null, sign_in: { command: 'codex login', then: null } }, accounts: { ...row.accounts!, signed_in } } }
  beforeEach(() => {
    vi.mocked(listAccounts).mockResolvedValue({ accounts: structuredClone(LAPSED), default: 'own' })
    vi.mocked(listKinds).mockResolvedValue({ default: 'builtin', runtimes: [codex('no')] })
    vi.mocked(readKind).mockResolvedValue(codex('no'))
  })
  it('they can still be seen to, and the page goes on once one is signed in to again', async () => {
    await show('codex')
    expect(at('bring-signin')).not.toBeNull()
    expect(at('account-add')).not.toBeNull()
    vi.mocked(checkAccount).mockResolvedValue({ account: made({ state: 'ok' }) })
    vi.mocked(readKind).mockResolvedValue(codex('yes'))
    await choose('acc_new', '查一下')
    await settle()
    expect(at('bring-signin')).toBeNull()
    expect(at('kind-summon')).not.toBeNull()
  })
  it('it is said where they cannot be read, and they are there once they can be', async () => {
    const codex = ROWS.find((row) => row.name === 'codex')!
    vi.mocked(listKinds).mockResolvedValueOnce({ default: 'builtin', runtimes: [{ ...codex, accounts: null }] })
    vi.mocked(readKind).mockResolvedValueOnce({ ...codex, accounts: null })
    vi.mocked(listAccounts).mockResolvedValue({ accounts: structuredClone(ACCOUNTS.codex!), default: 'own' }).mockRejectedValueOnce(refusal('accounts_unreadable'))
    await show('codex')
    expect(at('accounts-unread')!.textContent).toContain('账号没读出来')
    expect(line('own')).toBeNull()
    at('accounts-unread')!.querySelector('button')!.click()
    await settle()
    expect(at('accounts-unread')).toBeNull()
    expect(line('own')).not.toBeNull()
  })
  it('it can come once one of them may well hold: its program does not say', async () => {
    await show('codex')
    expect(at('bring-signin')).not.toBeNull()
    vi.mocked(checkAccount).mockResolvedValueOnce({ account: { ...LAPSED[0]!, state: 'unknown' } })
    vi.mocked(readKind).mockResolvedValue(codex('yes'))
    await choose(LAPSED[0]!.id, '查一下')
    expect(at('bring-signin')).toBeNull()
  })
  it('what was read of the kind before the accounts changed once more is passed over', async () => {
    await show('codex')
    let slow: (read: KindRow) => void = () => {}
    vi.mocked(readKind).mockReturnValueOnce(new Promise((resolve) => { slow = resolve }))
    vi.mocked(addKey).mockResolvedValue({ account: made({ id: 'acc_key', login: 'key', state: 'unknown', can: { rename: true, sign_in: true, delete: true, check: false } }) })
    await press('account-add')
    document.querySelector<HTMLElement>('[data-way="key"]')!.click()
    await settle()
    await type('key', 'k')
    await go()
    vi.mocked(removeAccount).mockResolvedValue({ accounts: structuredClone(LAPSED), default: 'own' })
    await choose('acc_key', '删除')
    await go()
    slow(codex('yes'))
    await settle()
    expect(at('bring-signin')).not.toBeNull()
  })
  it('looking again asks the program whether the sign-in in the terminal holds, and does not only read what was known', async () => {
    await show('codex')
    vi.mocked(askOwn).mockResolvedValue({ ...ACCOUNTS.codex![0]!, state: 'ok' })
    vi.mocked(listKinds).mockResolvedValue({ default: 'builtin', runtimes: [codex('yes')] })
    vi.mocked(readKind).mockResolvedValue(codex('yes'))
    await press('bring-check')
    await settle()
    expect(askOwn).toHaveBeenCalledWith('codex')
    expect(line('own')!.dataset.state).toBe('ok')
    expect(at('kind-summon')).not.toBeNull()
  })
})

describe('looking after one', () => {
  it('asks once, as the page is opened, whether the sign-in that was there holds; not of others, nor again', async () => {
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [structuredClone(ACCOUNTS['claude-code']![0]!)], default: 'own' })
    let answer: (read: { account: KindAccount }) => void = () => {}
    vi.mocked(checkAccount).mockReturnValueOnce(new Promise((resolve) => { answer = resolve }))
    await show('claude-code')
    expect(vi.mocked(checkAccount).mock.calls).toEqual([['claude-code', 'own']])
    expect(line('own')!.textContent).toContain('正在问它')
    answer({ account: { ...ACCOUNTS['claude-code']![0]!, state: 'unknown' } })
    await settle()
    expect(line('own')!.textContent).toContain('没查过')
    // Nobody pressed anything, so it is not said that nothing came of it.
    expect(document.querySelector('.el-message')).toBeNull()
    expect(checkAccount).toHaveBeenCalledTimes(1)
    unmount!()
    vi.mocked(listAccounts).mockImplementation(async (name) => ({ accounts: ACCOUNTS[name]!, default: 'own' }))
    await show('codex')
    expect(checkAccount).toHaveBeenCalledTimes(1)
  })
  it('reads the list again while one is signed in to elsewhere, and no longer', async () => {
    vi.useFakeTimers()
    vi.mocked(listAccounts).mockResolvedValueOnce({ accounts: [ACCOUNTS.codex![0]!, made()], default: 'own' }).mockResolvedValueOnce({ accounts: [ACCOUNTS.codex![0]!, made()], default: 'own' })
      .mockResolvedValue({ accounts: [ACCOUNTS.codex![0]!, made({ state: 'ok' })], default: 'own' })
    await show('codex')
    await vi.advanceTimersByTimeAsync(2000)
    expect(listAccounts).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(2000)
    expect(line('acc_new')!.dataset.state).toBe('ok')
    await vi.advanceTimersByTimeAsync(9000)
    expect(listAccounts).toHaveBeenCalledTimes(3)
  })
  it('does not go back behind a change that was made while the list was read', async () => {
    vi.useFakeTimers()
    let late: (read: { accounts: KindAccount[]; default: string }) => void = () => {}
    vi.mocked(listAccounts).mockResolvedValueOnce({ accounts: [ACCOUNTS.codex![0]!, made({ can: { rename: true, sign_in: false, delete: false, check: false } })], default: 'own' }).mockReturnValueOnce(new Promise((resolve) => { late = resolve }))
    await show('codex')
    await vi.advanceTimersByTimeAsync(2000)
    vi.mocked(renameAccount).mockResolvedValue({ account: made({ name: '改过的' }) })
    await choose('acc_new', '改备注名')
    await type('name', '改过的')
    await enter()
    expect(renameAccount).toHaveBeenCalledWith('codex', 'acc_new', '改过的')
    late({ accounts: [ACCOUNTS.codex![0]!, made({ name: '旧的' })], default: 'own' })
    await settle()
    expect(line('acc_new')!.textContent).toContain('改过的')
  })
  it('opens a window again, or says why not', async () => {
    vi.mocked(signInAgain).mockRejectedValueOnce(refusal('account_in_use')).mockResolvedValueOnce({ account: { ...ACCOUNTS.codex![1]!, state: 'signing_in' }, window: true, command: 'x', then: null })
    await show('codex')
    await choose('acc_work', '重新登录')
    expect(document.querySelector('.el-message')!.textContent).toContain('有使魔正在用它干活')
    await choose('acc_work', '重新登录')
    expect(line('acc_work')!.textContent).toContain('在等你登录')
    expect(dialog()).toBeNull()
  })
  it('names who works with one before it is removed, and lets go of one that was not taken at once', async () => {
    vi.mocked(listAccounts).mockResolvedValue({ accounts: ACCOUNTS.codex!.map((each) => (each.id === 'acc_work' ? { ...each, used_by: [{ session_id: 'a', name: '审稿猫', state: 'idle' }, { session_id: 'b', name: '军师猫', state: 'asleep' }] } : each)), default: 'own' })
    vi.mocked(removeAccount).mockResolvedValue({ accounts: [ACCOUNTS.codex![0]!], default: 'own' })
    await show('codex')
    await choose('acc_work', '删除')
    expect(removeAccount).not.toHaveBeenCalled()
    expect(dialog()!.textContent).toContain('删除「公司那个号」')
    expect(dialog()!.textContent).toContain('审稿猫、军师猫在用它')
    expect([...document.querySelectorAll('.desk strong')].map((each) => each.textContent)).toEqual(['审稿猫', '军师猫'])
    await enter()
    expect(removeAccount).not.toHaveBeenCalled()
    await go()
    expect(removeAccount).toHaveBeenCalledWith('codex', 'acc_work')
    expect(line('acc_work')).toBeNull()
    unmount!()
    vi.mocked(listAccounts).mockResolvedValue({ accounts: structuredClone(ACCOUNTS['claude-code']!), default: 'own' })
    await show('claude-code')
    line('acc_twin')!.querySelector<HTMLElement>('button')!.click()
    await settle()
    expect(removeAccount).toHaveBeenLastCalledWith('claude-code', 'acc_twin')
    expect(dialog()).toBeNull()
  })
  it('does not say that it is deleted where not all of it could be, and where the rest is', async () => {
    const rest = 'C:/accounts/acc_work.leaving-0a1b2c.gone'
    const left = { accounts: [ACCOUNTS.codex![0]!], default: 'own', kept: [] as string[], undeleted: rest }
    vi.mocked(removeAccount).mockResolvedValueOnce(left)
    await show('codex')
    await choose('acc_work', '删除')
    await go()
    expect(dialog()!.textContent).toContain('文件夹还没删干净')
    expect(dialog()!.textContent).toContain('登录文件可能还在')
    expect(dialog()!.textContent).not.toContain('备份还在')
    expect(document.querySelector('.desk__command')!.textContent).toBe(rest)
    unmount!()
    // With a backup besides, both are said, and the folder that was to be deleted is the last.
    vi.mocked(removeAccount).mockResolvedValueOnce({ ...left, kept: ['C:/accounts/before-sharing/acc_work/projects.before-sharing'] })
    await show('codex')
    await choose('acc_work', '删除')
    await go()
    expect(dialog()!.textContent).toContain('可能有别处没有的对话')
    expect(document.querySelector('.desk__command')!.textContent!.split('\n')).toEqual(['C:/accounts/before-sharing/acc_work/projects.before-sharing', rest])
  })
  it('says where the backup is that was not removed with it, also to whoever put the dialog away', async () => {
    const gone = { accounts: [ACCOUNTS.codex![0]!, ACCOUNTS.codex![2]!], default: 'own', kept: ['C:/accounts/before-sharing/acc_work/projects.before-sharing'] }
    vi.mocked(removeAccount).mockResolvedValueOnce(gone)
    await show('codex')
    await choose('acc_work', '删除')
    // What goes with it is said before.
    expect(dialog()!.textContent).toContain('记在它名下的对话会一起删掉')
    await go()
    expect(line('acc_work')).toBeNull()
    expect(document.querySelector('.desk__command')!.textContent).toBe(gone.kept[0])
    expect(dialog()!.textContent).toContain('可能有别处没有的对话')
    expect(at('account-go')!.textContent!.trim()).toBe('知道了')
    await go()
    await closed()
    expect(removeAccount).toHaveBeenCalledTimes(1)
    unmount!()
    vi.mocked(removeAccount).mockResolvedValueOnce({ ...gone, kept_later: true })
    await show('codex')
    await choose('acc_work', '删除')
    await go()
    expect(dialog()!.textContent).toContain('下次启动时才会全挪到这里')
    unmount!()
    for (const away of [() => [...dialog()!.querySelectorAll<HTMLElement>('button')].find((each) => each.textContent!.trim() === '取消')!.click(), () => { unmount!(); unmount = null }]) {
      let answer: (left: typeof gone) => void = () => {}
      vi.mocked(removeAccount).mockReturnValueOnce(new Promise((resolve) => { answer = resolve }))
      await show('codex')
      await choose('acc_work', '删除')
      await go()
      away()
      await settle()
      const told = () => [...document.querySelectorAll('.el-message')].filter((each) => each.textContent!.includes(gone.kept[0]!)).length
      const before = told()
      answer(gone)
      await settle()
      expect(told()).toBe(before + 1)
      unmount?.()
    }
  })
  it('says of the one that was removed last where its backup is, whatever is heard of an earlier one', async () => {
    let first: (left: { accounts: KindAccount[]; default: string; kept: string[]; kept_later: boolean }) => void = () => {}
    vi.mocked(removeAccount)
      .mockReturnValueOnce(new Promise((resolve) => { first = resolve }))
      .mockResolvedValueOnce({ accounts: ACCOUNTS.codex!.slice(0, 2), default: 'own', kept: ['C:/kept/acc_spare'], kept_later: true })
    await show('codex')
    await choose('acc_work', '删除')
    await go()
    ;[...dialog()!.querySelectorAll<HTMLElement>('button')].find((each) => each.textContent!.trim() === '取消')!.click()
    await settle()
    await choose('acc_spare', '删除')
    await go()
    first({ accounts: ACCOUNTS.codex!.slice(0, 1), default: 'own', kept: ['C:/kept/acc_work'], kept_later: false })
    await settle()
    expect(dialog()!.textContent).toContain('下次启动时才会全挪到这里')
    expect(document.querySelector('.desk__command')!.textContent).toBe('C:/kept/acc_spare')
  })
  it('says what is waited for where it takes long, in the dialog and on the line', async () => {
    vi.useFakeTimers()
    vi.mocked(removeAccount).mockReturnValue(new Promise(() => {}))
    vi.mocked(signInAgain).mockReturnValue(new Promise(() => {}))
    await show('codex')
    await choose('acc_spare', '重新登录')
    await choose('acc_spare', '重新登录')
    expect(signInAgain).toHaveBeenCalledTimes(1)
    expect(line('acc_spare')!.textContent).not.toContain('在等程序退出')
    await vi.advanceTimersByTimeAsync(2100)
    expect(line('acc_spare')!.textContent).toContain('在等程序退出')
    await choose('acc_work', '删除')
    await go()
    expect(at('account-wait')).toBeNull()
    await vi.advanceTimersByTimeAsync(2100)
    expect(at('account-wait')!.textContent).toContain('在等正读着它对话的程序退出')
  })
  it('says that somebody else was signed in, and not merely that it lapsed', async () => {
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [ACCOUNTS.codex![0]!, made({ state: 'needs_login', code: 'account_other_person', can: { rename: true, sign_in: true, delete: true, check: true } })], default: 'own' })
    await show('codex')
    expect(line('acc_new')!.textContent).toContain('登成了别的账号')
  })
  it('says of one that was asked and holds that it does, though nothing is known of what is left', async () => {
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [ACCOUNTS.codex![0]!, made({ state: 'ok' })], default: 'own' })
    await show('codex')
    expect(line('acc_new')!.querySelector('.alist__state')!.textContent).toBe('登录着')
  })
  it('says of a sign-in as somebody else what it was, and not that there was none', async () => {
    vi.mocked(signInAgain).mockResolvedValue({ account: { ...ACCOUNTS.codex![1]!, state: 'signing_in' }, window: false, command: 'x', then: null })
    vi.mocked(checkAccount).mockResolvedValue({ account: { ...ACCOUNTS.codex![1]!, state: 'needs_login', code: 'account_other_person' } })
    await show('codex')
    await choose('acc_work', '重新登录')
    await go()
    expect(at('account-trouble')!.textContent).toContain('登成了别的账号')
  })
  it('does not ask for a sign-in that was just made, only to look who it was', async () => {
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [ACCOUNTS.codex![0]!, made({ state: 'needs_login', code: 'account_unconfirmed', can: { rename: true, sign_in: true, delete: true, check: true } })], default: 'own' })
    vi.mocked(checkAccount).mockResolvedValue({ account: made({ state: 'ok' }) })
    await show('codex')
    expect(line('acc_new')!.querySelector('.alist__state')!.textContent).toBe('还没认出登的是谁查一下')
    await press('account-check')
    expect(checkAccount).toHaveBeenCalledWith('codex', 'acc_new')
    expect(line('acc_new')!.dataset.state).toBe('ok')
  })
})

describe('the menu above a conversation', () => {
  const menuOf = (row: Partial<SessionRow>) => {
    const host = document.createElement('div')
    document.body.append(host)
    const app = createApp(defineComponent({ setup: () => { provideWords(); return () => h(SessionHead, { row: { id: 's', name: '审稿猫', runtime: 'codex', preset: 'general', state: 'idle', commission: null, ...row } as SessionRow }) } }))
    app.use(i18n).use(createPinia()).use(ElementPlus).mount(host)
    unmount = () => { app.unmount(); host.remove(); document.body.replaceChildren() }
    return host.textContent!
  }
  it('offers to say whom it may call in, but for one that goes on in another program: that has nothing to call with', () => {
    expect(menuOf({})).toContain('可以请谁帮忙')
    unmount!()
    expect(menuOf({ outside: true })).not.toContain('可以请谁帮忙')
  })
})

describe('the page of a kind', () => {
  const codex = ROWS.find((row) => row.name === 'codex')!
  it('hands a link to the browser of the user, as in the desktop app there would be no way back from it', async () => {
    const openExternal = vi.fn()
    vi.stubGlobal('electronShell', { openExternal })
    vi.mocked(readKind).mockResolvedValue({ ...codex, installation: { path: null, install_help: 'https://example.com/install', sign_in: null } })
    await show('codex')
    document.querySelector<HTMLElement>('[data-fact="help"] a')!.click()
    expect(openExternal).toHaveBeenCalledWith('https://example.com/install')
    vi.unstubAllGlobals()
  })
  it('lets what we installed beside a desktop app be removed also once that app has nothing for it, and only then', async () => {
    const gone = { ...codex, installed: false, managed: false, installable: false, problem: { code: 'runtime_desktop_gone', program: 'Codex', have: null, need: null } }
    const left = (adapter: boolean) => ({ ...gone, installation: { path: null, install_help: null, install: { can: true, installed: null, adapter, desktop: null, doing: null } } })
    vi.mocked(listKinds).mockResolvedValue({ default: 'builtin', runtimes: [gone] })
    vi.mocked(readKind).mockResolvedValue(left(true))
    await show('codex')
    expect(at('kind-uninstall')!.textContent).toBe('移除转接程序')
    expect(at('kind-update')).toBeNull()
    unmount!()
    vi.mocked(readKind).mockResolvedValue(left(false))
    await show('codex')
    expect(at('kind-uninstall')).toBeNull()
  })
  it('asks about the sign-in that was there before us once its program is here, if it was not yet', async () => {
    const away = { ...codex, installed: false, installable: false, problem: { code: 'runtime_not_installed', program: 'codex', have: null, need: null } }
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [{ ...ACCOUNTS.codex![0]!, state: 'unknown' }], default: 'own' })
    vi.mocked(listKinds).mockResolvedValue({ default: 'builtin', runtimes: [away] })
    vi.mocked(readKind).mockResolvedValue(away)
    await show('codex')
    expect(checkAccount).not.toHaveBeenCalled()
    vi.mocked(listKinds).mockResolvedValue({ default: 'builtin', runtimes: [codex] })
    vi.mocked(readKind).mockResolvedValue(codex)
    await press('bring-check')
    expect(checkAccount).toHaveBeenCalledWith('codex', 'own')
  })
  it('says how to sign in where one was sent here for that, though nothing is known against its sign-in, until it was looked at', async () => {
    const here = { ...codex, installation: { path: null, install_help: null, sign_in: { command: 'opencode auth login', then: null } } }
    vi.mocked(readKind).mockResolvedValue(here)
    vi.mocked(askOwn).mockResolvedValue({ ...ACCOUNTS.codex![0]!, state: 'unknown' })
    await show('codex')
    expect(at('bring-signin')).toBeNull()
    unmount!()
    at_.query = { signin: '1' }
    await show('codex')
    expect(at('bring-signin')).not.toBeNull()
    expect(document.querySelector('.bring__command')!.textContent).toBe('opencode auth login')
    // One button stands out, and that is this one.
    expect([...document.querySelectorAll<HTMLElement>('.kpage .nk-btn--primary')].map((each) => each.dataset.testid)).toEqual(['bring-signin'])
    await press('bring-check')
    expect(askOwn).toHaveBeenCalledWith('codex')
    expect(at('bring-signin')).toBeNull()
    expect(line('own')).not.toBeNull()
  })
  it('can be read again where it could not be read', async () => {
    vi.mocked(listKinds).mockRejectedValueOnce({ response: { status: 502 } })
    await show('codex')
    await press('kind-again')
    expect(document.querySelector('.kpage__hero')).not.toBeNull()
  })
})
