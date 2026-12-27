// @vitest-environment happy-dom
import ElementPlus from 'element-plus'
import { createPinia } from 'pinia'
import { createApp, defineComponent, h, nextTick, reactive } from 'vue'
import type { Component } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { draftFamiliar, getRuntime, getTemplates, installDsh, makeFamiliar, pickDirectory, setDefaultRuntime } from '@/api/console'
import { i18n } from '@/i18n'
import { openExternalUrl } from '@/utils/openExternal'
import UnderBar from '../components/UnderBar.vue'
import kinds from '../fixtures/kinds.json'
import runtimes from '../fixtures/runtimes.json'
import sessions from '../fixtures/sessions.json'
import AccountList from '../kindpage/AccountList.vue'
import KindPage from '../kindpage/KindPage.vue'
import PartnerDrawer from '../partners/PartnerDrawer.vue'
import type { Handing, HandingOver, Sent } from '../store'
import { provideWords } from '../words'
import { bestOf, metersOf, spentUntil, usable } from './accounts'
import type { KindAccount } from './accounts'
import BringIn from './BringIn.vue'
import { askOwn, listAccounts, listKinds, readInstall, readKind, readPartners, changePartners } from './client'
import { canCome, markFor, stateOf, toneOf } from './kindRow'
import type { KindRow } from './kindRow'
import SummonScreen from './SummonScreen.vue'

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), query: {} as Record<string, string> }))
const loadSessions = vi.hoisted(() => vi.fn(async () => true))
/** What the host says at last of what no reply came to. */
const whenKnown = vi.hoisted(() => vi.fn<(request: string) => Promise<{ state: string } | null>>())
/** What is said to a familiar goes through the store, as it does from its own page; `fails`: why it did not go. */
const said = vi.hoisted(() => vi.fn<(session: string, text: string, how: string, entry?: string, request?: string) => Promise<void>>())
let fails: unknown = null
const held = vi.hoisted(() => ({ handing: null as null | Handing, handingOver: new Map<string, HandingOver>(), drafts: {} as Record<string, string>, sent: [] as Partial<Sent>[] }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: router.push, replace: router.replace }), useRoute: () => ({ query: router.query }) }))
vi.mock('../store', async () => {
  const live = (await import('vue')).shallowReactive(held)
  const takeBack = (id: number) => {
    const [mine] = held.sent.splice(held.sent.findIndex((each) => each.id === id), 1)
    held.drafts[mine!.session!] = [held.drafts[mine!.session!], mine!.text].filter(Boolean).join('\n')
  }
  return { useAgencyStore: () => Object.assign(live, { loadSessions, say: said, takeBack, whenKnown }) }
})
vi.mock('@/utils/openExternal', () => ({ openExternalUrl: vi.fn() }))
vi.mock('./client', () => ({ readInstall: vi.fn(), startInstall: vi.fn(async () => ({})), askOwn: vi.fn(async () => null), listKinds: vi.fn(), readKind: vi.fn(), listAccounts: vi.fn(), readPartners: vi.fn(), changePartners: vi.fn() }))
vi.mock('@/api/console', async (load) => ({
  ...(await load<typeof import('@/api/console')>()),
  draftFamiliar: vi.fn(), getRuntime: vi.fn(), getTemplates: vi.fn(), installDsh: vi.fn(), makeFamiliar: vi.fn(), pickDirectory: vi.fn(), setDefaultRuntime: vi.fn(),
}))

const ROWS = [...runtimes.runtimes, ...kinds.runtimes] as unknown as KindRow[]
/** As of now: what was to be full again a year ago is full again. */
const BY = Date.now() / 1000 - 1_766_300_000
const ACCOUNTS = JSON.parse(JSON.stringify(kinds.accounts), (key, value) => (['read_at', 'resets_at'].includes(key) && typeof value === 'number' ? value + BY : value)) as Record<string, KindAccount[]>
const INSTALLATION = kinds.installation as unknown as Record<string, NonNullable<KindRow['installation']>>
const rowOf = (name: string, more: Partial<KindRow> = {}): KindRow => ({ ...ROWS.find((row) => row.name === name)!, installation: INSTALLATION[name] ?? null, ...more })
const refusal = (code: string, more: Record<string, unknown> = {}) => ({ response: { status: 400, data: { detail: { code, ...more } } } })

let unmount: (() => void) | null = null
function show(component: Component, props: Record<string, unknown> = {}) {
  const live = reactive(props)
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp(defineComponent({ setup: () => { provideWords(); return () => h(component, live) } }))
  app.use(i18n).use(createPinia()).use(ElementPlus).mount(host)
  unmount = () => { app.unmount(); host.remove(); document.body.replaceChildren() }
  return { host, live }
}
const at = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`)
const settle = async () => { for (let round = 0; round < 12; round += 1) await Promise.resolve(); await nextTick(); await nextTick() }
async function press(id: string) { at(id)!.click(); await settle() }
async function type(id: string, text: string) {
  const found = at(id)!
  const field = (found.matches('input, textarea') ? found : found.querySelector('input, textarea')) as HTMLInputElement
  field.value = text
  field.dispatchEvent(new Event('input', { bubbles: true }))
  await settle()
}
async function choose(kind: string) { document.querySelector<HTMLElement>(`.tile[data-kind="${kind}"]`)!.click(); await settle() }

beforeEach(() => {
  vi.clearAllMocks()
  router.query = {}
  Object.assign(held, { handing: null, handingOver: reactive(new Map()), drafts: {}, sent: [] })
  fails = null
  whenKnown.mockImplementation(() => new Promise(() => {}))
  said.mockImplementation(async (session, text, _how, _entry, request) => { if (fails) held.sent.push({ id: 1, request, session, text, state: 'failed', failure: fails }) })
  vi.mocked(listKinds).mockResolvedValue({ default: 'builtin', runtimes: ROWS })
  vi.mocked(readKind).mockImplementation(async (name) => rowOf(name))
  vi.mocked(listAccounts).mockImplementation(async (name) => ({ accounts: ACCOUNTS[name] ?? [], default: 'own' }))
  vi.mocked(getTemplates).mockResolvedValue({ templates: [{ name: 'general', valid: true }, { name: 'boss', valid: true }, { name: 'messenger', valid: true }] } as never)
  vi.mocked(makeFamiliar).mockResolvedValue({ project: { name: '搬家' }, session_id: 's-new' } as never)
})
afterEach(() => { unmount?.(); unmount = null; vi.useRealTimers() })

describe('how a kind stands', () => {
  it('goes by the code of what is wrong with it, and is locked only where every sign-in was asked and none holds', () => {
    expect(Object.fromEntries(ROWS.map((row) => [row.name, stateOf(row)]))).toEqual({
      builtin: 'house', dsh: 'ready', codex: 'ready', 'claude-code': 'ready', codebuddy: 'signin', 'qwen-code': 'old', opencode: 'away',
    })
    const broken = (code: string) => stateOf(rowOf('codex', { installed: false, problem: { code, program: 'x', have: null, need: null } }))
    expect(['runtime_version_unknown', 'runtime_node_too_old', 'runtime_not_started', 'runtime_not_installed'].map(broken)).toEqual(['unread', 'node', 'broken', 'away'])
  })
  it('is still there while another version of it is fetched', () => {
    expect(stateOf(rowOf('codex', { installed: true, installing: true }))).toBe('ready')
    expect(stateOf(rowOf('codebuddy', { installed: true, installing: true }))).toBe('signin')
    expect(stateOf(rowOf('codex', { installed: false, installing: true }))).toBe('coming')
  })
  it('lets one that did not start the last time be tried again: the host forgets it only once it has', () => {
    const state = stateOf(rowOf('codex', { last_error: 'exit 1' }))
    expect([state, canCome(state), toneOf(state), markFor(state)]).toEqual(['tripped', true, 'warn', null])
  })
})

describe('one that was not seen at work yet', () => {
  it('is said to be so, and not what its papers say it asks before', async () => {
    const codex = rowOf('codex')
    const row = rowOf('codex', { accounts: { ...codex.accounts!, count: 1 }, capabilities: { ...codex.capabilities, tried: false } })
    vi.mocked(listKinds).mockResolvedValue({ default: 'codex', runtimes: [row] })
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [{ ...ACCOUNTS.codex![0]!, used_by: [] }], default: 'own' })
    show(SummonScreen)
    await settle()
    const heeds = [...document.querySelectorAll('.stage__can .is-heed')].map((each) => each.textContent)
    expect(heeds).toContain('我们还没试过这一种，它动手前可能不会先问你')
    expect(heeds).not.toContain('文件夹里的读写不一定先问')
    expect(document.querySelector('.nk-guide__say')!.textContent).toBe('我们还没试过这一种，它动手前可能不会先问你')
  })
})

describe('which account to begin with', () => {
  const [own, work, spare] = ACCOUNTS.codex as [KindAccount, KindAccount, KindAccount]
  it('is one that is free before one with more left, and never one that is used up', () => {
    expect(bestOf([own, work, spare])?.id).toBe('acc_work')
    expect(bestOf([own, spare])?.id).toBe('own')
    expect(bestOf([spare])).toBeNull()
    expect(spentUntil(spare)?.at).toBe(spare.quota!.pools[0]!.meters[0]!.resets_at)
  })
  it('is the one used last where nothing is said of what is left, unless somebody works with it', () => {
    const plain = (id: string, busy = false) => ({ ...own, id, quota: null, used_by: busy ? own.used_by : [] })
    expect(bestOf([plain('a'), plain('b'), plain('c')], 'b')?.id).toBe('b')
    expect(bestOf([plain('a'), plain('b', true), plain('c')], 'b')?.id).toBe('a')
  })
})

describe('summoning one', () => {
  it('of another program, with the account that was picked, and goes to it', async () => {
    show(SummonScreen)
    await settle()
    await choose('codex')
    document.querySelector<HTMLElement>('[data-account="own"]')!.click()
    await settle()
    await press('summon-take')
    expect((at('summon-make') as HTMLButtonElement).disabled).toBe(true)
    await type('summon-about', '  把清单按重量排好  ')
    await type('summon-name', ' 搬家 ')
    await press('summon-make')
    expect(makeFamiliar).toHaveBeenCalledWith(expect.objectContaining({ name: '搬家', runtime: 'codex', account: 'own', preset: 'general', duty: '把清单按重量排好' }))
    expect(loadSessions).toHaveBeenCalledTimes(1)
    expect(router.push).toHaveBeenCalledWith({ name: 'AgencySession', params: { session: 's-new' } })
  })
  it('names no account for a kind that has none, and keeps what was written when it is refused', async () => {
    vi.mocked(makeFamiliar).mockRejectedValueOnce(refusal('runtime_one_model'))
    show(SummonScreen)
    await settle()
    await press('summon-take')
    await type('summon-name', '搬家')
    await press('summon-make')
    expect(vi.mocked(makeFamiliar).mock.lastCall![0]).toMatchObject({ runtime: 'builtin', account: undefined })
    expect(at('summon-trouble')!.textContent).toBe('它只能用统一的使魔模型，这一只单独设了一个')
    expect(router.push).not.toHaveBeenCalled()
    expect((at('summon-name')!.matches('input') ? at('summon-name') : at('summon-name')!.querySelector('input')) as HTMLInputElement).toHaveProperty('value', '搬家')
  })
  it('does not fetch back whoever left meanwhile', async () => {
    let done: (made: unknown) => void = () => {}
    vi.mocked(makeFamiliar).mockReturnValueOnce(new Promise((resolve) => { done = resolve }) as never)
    show(SummonScreen)
    await settle()
    await press('summon-take')
    await type('summon-name', '搬家')
    await press('summon-make')
    unmount!()
    unmount = null
    done({ project: { name: '搬家' }, session_id: 's-new' })
    await settle()
    expect(router.push).not.toHaveBeenCalled()
  })
  it('has the rest filled in, but for a role that cannot be chosen, and takes the folder that was picked', async () => {
    vi.mocked(draftFamiliar).mockResolvedValue({ draft: { name: '搬家', title: '', preset: 'messenger', duty: '管清单', description: '', rules: '' } })
    vi.mocked(pickDirectory).mockResolvedValue({ path: 'D:\\home' })
    show(SummonScreen)
    await settle()
    await press('summon-take')
    await type('summon-about', '管搬家清单')
    await press('summon-pick')
    await press('summon-fill')
    expect(draftFamiliar).toHaveBeenCalledWith('管搬家清单', 'D:\\home')
    await press('summon-make')
    expect(makeFamiliar).toHaveBeenCalledWith(expect.objectContaining({ name: '搬家', preset: 'general', duty: '管清单', workdir: 'D:\\home' }))
  })
  it('says why nothing was filled in', async () => {
    vi.mocked(draftFamiliar).mockRejectedValue(refusal('draft_failed', { reason: 'timeout' }))
    show(SummonScreen)
    await settle()
    await press('summon-take')
    await type('summon-about', '管搬家清单')
    await press('summon-fill')
    expect(at('summon-trouble')!.textContent).toBe(i18n.global.t('power.home.drafts.timeout'))
  })
  /** None of them is one the host fetches: the user installs it as its maker says. */
  function byTheUser() {
    vi.mocked(listKinds).mockResolvedValue({ default: 'builtin', runtimes: ROWS.map((row) => ({ ...row, installable: false })) })
    vi.mocked(readKind).mockResolvedValue(rowOf('opencode', { installable: false }))
  }
  it('has one fetched that is not here, and says how it is signed in to once it is', async () => {
    const install = { can: true, version: '2.6.7', download_bytes: 1, unpacked_bytes: 1, installed: null, update: false, doing: null }
    vi.mocked(readKind).mockResolvedValue(rowOf('opencode'))
    vi.mocked(readInstall).mockResolvedValueOnce({ installing: false, install, install_error: null, install_problem: null })
    show(SummonScreen)
    await settle()
    await choose('opencode')
    await press('summon-take')
    const there = rowOf('opencode', { installed: true, managed: true, problem: null })
    vi.mocked(readKind).mockResolvedValue({ ...there, accounts: { ...there.accounts!, signed_in: 'no' }, installation: { ...there.installation!, sign_in: { command: 'opencode auth login', then: null } } })
    vi.mocked(readInstall).mockResolvedValue({ installing: false, install: { ...install, installed: '2.6.7' }, install_error: null, install_problem: null })
    await press('bring-fetch')
    await settle()
    expect(document.querySelector('[data-step="fetch"]')).toBeNull()
    expect(document.querySelector('[data-step="install"]')!.textContent).toContain('我们装的')
    expect(document.querySelector('[data-step="signin"] code')!.textContent).toBe('opencode auth login')
    expect(at('bring-signin')).not.toBeNull()
  })
  it('brings one that is not here first, and counts that as a step', async () => {
    byTheUser()
    show(SummonScreen)
    await settle()
    await choose('opencode')
    await press('summon-take')
    expect(document.querySelector('.nk-chip')!.textContent).toBe('召唤使魔 · 第 2 步')
    await press('bring-install')
    expect(openExternalUrl).toHaveBeenCalledWith('https://opencode.ai/docs/')
    await press('bring-check')
    expect(at('summon-about')).toBeNull()
    vi.mocked(readKind).mockResolvedValue(rowOf('opencode', { installed: true, installable: false, problem: null }))
    await press('bring-check')
    expect(at('summon-about')).not.toBeNull()
    expect(document.querySelector('.nk-chip')!.textContent).toBe('召唤使魔 · 第 3 步')
  })
  it('starts at what it is for when it was sent here for one, unless that one cannot come', async () => {
    router.query = { kind: 'codex', step: 'what' }
    show(SummonScreen)
    await settle()
    expect(at('summon-about')).not.toBeNull()
    unmount!()
    router.query = { kind: 'opencode', step: 'what' }
    byTheUser()
    show(SummonScreen)
    await settle()
    expect(at('summon-about')).toBeNull()
    expect(at('bring-install')).not.toBeNull()
  })
  it('has her say something of every kind, however it stands', async () => {
    const stands = [{ last_error: 'exit 1' }, { installing: true, installed: false }, ...['runtime_not_installed', 'runtime_too_old', 'runtime_version_unknown', 'runtime_node_too_old', 'runtime_not_started'].map((code) => ({ installed: false, problem: { code, program: 'x', have: null, need: null } }))]
    for (const stand of stands) {
      vi.mocked(listKinds).mockResolvedValue({ default: 'codex', runtimes: [rowOf('codex', { ...stand, accounts: null } as Partial<KindRow>)] })
      show(SummonScreen)
      await settle()
      expect(document.querySelector('.summon__her, [class*="guide"]')!.textContent).toMatch(/[\u4e00-\u9fff]/)
      expect(document.body.textContent).not.toMatch(/kinds\.|kind\./)
      unmount!()
    }
  })
  it('says so when the kinds cannot be read', async () => {
    vi.mocked(listKinds).mockRejectedValue({ response: { status: 502 } })
    show(SummonScreen)
    await settle()
    expect(at('summon')!.textContent).toContain(i18n.global.t('power.errors.agent_unreachable'))
    vi.mocked(listKinds).mockResolvedValue({ default: 'builtin', runtimes: ROWS })
    await press('summon-again')
    expect(document.querySelector('.roster')).not.toBeNull()
  })
  it('loses nothing of what it was said to be for: what does not fit waits in its input', async () => {
    const summoned = async (about: string, duty = '') => {
      held.drafts = {}
      vi.mocked(makeFamiliar).mockClear()
      show(SummonScreen)
      await settle()
      await press('summon-take')
      await type('summon-about', about)
      await type('summon-name', '搬家')
      if (duty) await type('summon-duty', duty)
      await press('summon-make')
      unmount!()
      return { duty: vi.mocked(makeFamiliar).mock.calls[0]![0].duty, draft: held.drafts['s-new'] }
    }
    const long = '把清单排好。'.repeat(60)
    expect(await summoned(long)).toEqual({ duty: long.slice(0, 200), draft: long })
    expect(await summoned('排清单')).toEqual({ duty: '排清单', draft: undefined })
    expect(await summoned('排清单', '管搬家')).toEqual({ duty: '管搬家', draft: '排清单' })
  })
})

describe('what was read of an account a while ago', () => {
  const spent = (resets_at: number): KindAccount => ({ ...ACCOUNTS.codex![2]!, quota: { read_at: 1, pools: [{ id: 'p', label: '', state: 'exhausted', meters: [{ id: 'm', label: '', used_percent: 100, window: 'PT5H', resets_at, status: 'exceeded' }] }] } })
  it('holds until it was to be full again, and no longer', () => {
    const now = Date.now() / 1000
    expect(usable(spent(now + 60))).toBe(false)
    expect(usable(spent(now - 60))).toBe(true)
    // Nor is it said that nothing is left.
    expect(metersOf(spent(now - 60))).toEqual([])
  })
  it('is not held against it for good where nobody said when it is full again', () => {
    const now = Date.now() / 1000
    const read = (hours: number, window: string | null) => ({ ...spent(0), quota: { read_at: now - hours * 3600, pools: [{ id: 'p', label: '', state: 'exhausted', meters: [{ id: 'm', label: '', used_percent: 100, window, resets_at: null, status: 'exceeded' }] }] } }) as KindAccount
    expect([read(4, 'PT5H'), read(6, 'PT5H'), read(100, 'P7D'), read(200, 'P7D'), read(20, null), read(30, null)].map(usable)).toEqual([false, true, false, true, false, true])
  })
  it('is let go of then too, though the page was open all the while', async () => {
    vi.useFakeTimers()
    const meters = [{ id: 'm', label: '', used_percent: 100, window: 'PT5H', resets_at: null, status: 'exceeded' as const }]
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [{ ...spent(0), quota: { read_at: Date.now() / 1000 - 5 * 3600 + 90, pools: [{ id: 'p', label: '', state: 'exhausted', meters }] } }], default: 'own' })
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(true)
    await vi.advanceTimersByTimeAsync(92_000)
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(false)
  })
  it('is let go of as that moment comes, though the page was open all the while', async () => {
    vi.useFakeTimers()
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [spent(Date.now() / 1000 + 90)], default: 'own' })
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(true)
    await vi.advanceTimersByTimeAsync(92_000)
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(false)
  })
  it.each([['own', 'own'], ['host', 'host']])('gives its place back once a sign-in can be used, where nobody chose the model set up with us (used last: %s)', async (last, then) => {
    vi.useFakeTimers()
    const own = { ...spent(Date.now() / 1000 + 90), id: 'own', login: 'own' as const, used_by: [] }
    const host = { ...own, id: 'host', login: 'host' as const, state: 'ok' as const, code: null, quota: null, model: 'deepseek-v4.1' }
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [own, host], default: last })
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    const chosen = () => document.querySelector<HTMLElement>('[role="radio"][aria-checked="true"]')?.dataset.account
    expect(chosen()).toBe('host')
    await vi.advanceTimersByTimeAsync(92_000)
    expect(chosen()).toBe(then)
  })
  it.each([[false, true], [true, undefined]])('says of the model set up with us whether the user took it (chosen: %s)', async (chosen, unasked) => {
    const own = { ...spent(Date.now() / 1000 + 900), id: 'own', login: 'own' as const, used_by: [] }
    const host = { ...own, id: 'host', login: 'host' as const, state: 'ok' as const, code: null, quota: null, model: 'deepseek-v4.1' }
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [own, host], default: 'own' })
    vi.mocked(makeFamiliar).mockClear()
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    if (chosen) document.querySelector<HTMLElement>('[data-account="host"]')!.click()
    at('summon-take')!.click()
    await settle()
    const name = at('summon-name')!
    const input = (name.matches('input') ? name : name.querySelector('input')) as HTMLInputElement
    input.value = '新来的'
    input.dispatchEvent(new Event('input'))
    await settle()
    at('summon-make')!.click()
    await settle()
    const asked = vi.mocked(makeFamiliar).mock.lastCall![0] as { account?: string; account_unasked?: boolean }
    expect([asked.account, asked.account_unasked]).toEqual(['host', unasked])
  })
  it('keeps the model set up with us where the user chose it, whatever can be used since', async () => {
    vi.useFakeTimers()
    const own = { ...spent(Date.now() / 1000 + 90), id: 'own', login: 'own' as const, used_by: [] }
    const host = { ...own, id: 'host', login: 'host' as const, state: 'ok' as const, code: null, quota: null, model: 'deepseek-v4.1' }
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [own, host], default: 'own' })
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    document.querySelector<HTMLElement>('[data-account="host"]')!.click()
    await vi.advanceTimersByTimeAsync(92_000)
    expect(document.querySelector<HTMLElement>('[role="radio"][aria-checked="true"]')?.dataset.account).toBe('host')
  })
  it('is not put in the place of what was read later, when one kind is looked at, another, and the first again', async () => {
    const slow: ((read: { accounts: KindAccount[]; default: string }) => void)[] = []
    vi.mocked(listAccounts).mockImplementation((name) => (name === 'codex' ? new Promise((resolve) => { slow.push(resolve) }) : Promise.resolve({ accounts: ACCOUNTS[name]!, default: 'own' })))
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    await choose('claude-code')
    await choose('codex')
    slow[1]!({ accounts: ACCOUNTS.codex!, default: 'own' })
    await settle()
    slow[0]!({ accounts: [], default: 'own' })
    await settle()
    expect(document.querySelectorAll('.accounts__row')).toHaveLength(3)
  })
})

describe('going through the kinds by the keys', () => {
  it('an Enter on one gone to with Tab shows that one, and the next takes it: never the one that was shown before', async () => {
    show(SummonScreen)
    await settle()
    const enter = async () => { document.querySelector<HTMLElement>('.tile[data-kind="codex"]')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })); await settle() }
    await enter()
    expect(document.querySelector('.stage')!.getAttribute('data-kind')).toBe('codex')
    await enter()
    expect(document.querySelector('.summon--what')).not.toBeNull()
    expect(document.querySelector('.summon__one')!.textContent).toContain('Codex')
  })
})

describe('what she says of the accounts', () => {
  it('has the names stand out', async () => {
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    expect([...document.querySelectorAll('.nk-guide__say strong')].map((each) => each.textContent)).toEqual(['原来那个', '审稿猫', '公司那个号'])
    expect(at('her-word')!.textContent!.trim()).toBe('原来那个有审稿猫在用，这次用公司那个号吧')
  })
})

describe('with which sign-in, before that is settled', () => {
  it('nobody is summoned while they are being read: the host would take the one used last', async () => {
    let answer: (read: { accounts: KindAccount[]; default: string }) => void = () => {}
    vi.mocked(listAccounts).mockReturnValue(new Promise((resolve) => { answer = resolve }))
    router.query = { kind: 'codex', step: 'what' }
    show(SummonScreen)
    await settle()
    await type('summon-name', '搬家')
    expect((at('summon-make') as HTMLButtonElement).disabled).toBe(true)
    answer({ accounts: ACCOUNTS.codex!, default: 'own' })
    await settle()
    await press('summon-make')
    expect(makeFamiliar).toHaveBeenCalledWith(expect.objectContaining({ account: 'acc_work' }))
  })
  it('says how much is left of the week only where that is what all of them count by', async () => {
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    const head = () => document.querySelector('.accounts__head small')!.textContent
    expect(head()).toBe('这一周还剩')
    unmount!()
    const hours = structuredClone(ACCOUNTS.codex!).map((each) => ({ ...each, quota: each.quota && { ...each.quota, pools: each.quota.pools.map((pool) => ({ ...pool, meters: pool.meters.filter((meter) => meter.window === 'PT5H') })) } }))
    vi.mocked(listAccounts).mockResolvedValue({ accounts: hours, default: 'own' })
    show(SummonScreen)
    await settle()
    expect(head()).toBe('还剩')
  })
  it('it is said where they could not be read, and they can be asked for again', async () => {
    vi.mocked(listAccounts).mockRejectedValueOnce({ response: { status: 502 } })
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(true)
    expect(at('accounts-unread')!.textContent).toContain('账号没读出来')
    at('accounts-unread')!.querySelector('button')!.click()
    await settle()
    expect(at('accounts-unread')).toBeNull()
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(false)
  })
  it('it is said as well beside those that were read before, where reading them again came to nothing', async () => {
    router.query = { kind: 'codebuddy' }
    vi.mocked(askOwn).mockResolvedValue(null)
    show(SummonScreen)
    await settle()
    await press('summon-take')
    vi.mocked(listAccounts).mockRejectedValue({ response: { status: 502 } })
    vi.mocked(readKind).mockResolvedValue(rowOf('codebuddy', { accounts: { ...rowOf('codebuddy').accounts!, signed_in: 'yes' } }))
    await press('bring-check')
    document.querySelector<HTMLElement>('.summon__head button, [data-testid="summon-back"]')?.click()
    await settle()
    expect(document.querySelectorAll('.accounts__row').length).toBeGreaterThan(0)
    expect(at('accounts-unread')).not.toBeNull()
  })
  it('one whose cannot be read is not taken for one that has none, though the list has nothing of them either way', async () => {
    vi.mocked(listKinds).mockResolvedValue({ default: 'codex', runtimes: [rowOf('codex', { accounts: null })] })
    vi.mocked(listAccounts).mockRejectedValueOnce(refusal('accounts_unreadable'))
    vi.mocked(readKind).mockResolvedValue(rowOf('codex'))
    show(SummonScreen)
    await settle()
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(true)
    at('accounts-unread')!.querySelector('button')!.click()
    await settle()
    expect(readKind).toHaveBeenCalledWith('codex')
    expect(document.querySelectorAll('.accounts__row').length).toBeGreaterThan(1)
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(false)
  })
  it('that the user went on with is never changed to another by itself: the user says which', async () => {
    vi.useFakeTimers()
    const [own, work, spare] = structuredClone(ACCOUNTS.codex!) as [KindAccount, KindAccount, KindAccount]
    // One is being signed in to, so they are read again and again.
    const listed = (more: Partial<KindAccount>) => ({ accounts: [own, { ...work, ...more }, { ...spare, state: 'signing_in' as const }], default: 'own' })
    vi.mocked(listAccounts).mockResolvedValue(listed({}))
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    await press('summon-take')
    await type('summon-name', '搬家')
    vi.mocked(listAccounts).mockResolvedValue(listed({ quota: { read_at: Date.now() / 1000, pools: [{ id: 'p', label: '', state: 'exhausted', meters: [{ id: 'm', label: '', used_percent: 100, window: 'P7D', resets_at: Date.now() / 1000 + 3600, status: 'exceeded' }] }] } }))
    await vi.advanceTimersByTimeAsync(2100)
    await settle()
    await press('summon-make')
    expect(makeFamiliar).not.toHaveBeenCalled()
    // Back to which: none is marked, and it goes on only with one that is.
    expect(document.querySelector('.accounts__row[aria-checked="true"]')).toBeNull()
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(true)
    document.querySelector<HTMLElement>('.accounts__row[data-account="own"]')!.click()
    await settle()
    await press('summon-take')
    await press('summon-make')
    expect(makeFamiliar).toHaveBeenCalledWith(expect.objectContaining({ name: '搬家', account: 'own' }))
  })
  it('that the user went on with is missed also where none is left at all: it is not begun with whichever the host takes', async () => {
    vi.useFakeTimers()
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [structuredClone(ACCOUNTS.codex![1]!), { ...structuredClone(ACCOUNTS.codex![2]!), state: 'signing_in' }], default: 'own' })
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    await press('summon-take')
    await type('summon-name', '搬家')
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [], default: null })
    await vi.advanceTimersByTimeAsync(2100)
    await settle()
    await press('summon-make')
    expect(makeFamiliar).not.toHaveBeenCalled()
    // Back to who comes, where there is none to be picked: gone on with from there, it is begun.
    await press('summon-take')
    await press('summon-make')
    expect(makeFamiliar).toHaveBeenCalledTimes(1)
  })
  it('nor where it was to go on to what it comes for at once', async () => {
    vi.mocked(listKinds).mockResolvedValue({ default: 'codex', runtimes: [rowOf('codex', { accounts: null })] })
    vi.mocked(listAccounts).mockRejectedValue(refusal('accounts_unreadable'))
    router.query = { kind: 'codex', step: 'what' }
    show(SummonScreen)
    await settle()
    await type('summon-name', '搬家')
    await press('summon-make')
    expect(makeFamiliar).not.toHaveBeenCalled()
  })
  it('one that the host says is given none is held up by nothing', async () => {
    vi.mocked(listKinds).mockResolvedValue({ default: 'codex', runtimes: [rowOf('codex', { accounts: null })] })
    vi.mocked(listAccounts).mockRejectedValue(refusal('accounts_none'))
    show(SummonScreen)
    await settle()
    expect(at('accounts-unread')).toBeNull()
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(false)
  })
  it('it is said where they cannot be read again and again while one is signed in to, and no more once they can', async () => {
    vi.useFakeTimers()
    const there = { accounts: [structuredClone(ACCOUNTS.codex![0]!), { ...structuredClone(ACCOUNTS.codex![1]!), state: 'signing_in' as const }], default: 'own' }
    vi.mocked(listAccounts).mockResolvedValue(there)
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    vi.mocked(listAccounts).mockRejectedValue({ response: { status: 502 } })
    // One that did not come is made up for by the next.
    await vi.advanceTimersByTimeAsync(2100)
    await settle()
    expect(at('accounts-unread')).toBeNull()
    await vi.advanceTimersByTimeAsync(4100)
    await settle()
    expect(at('accounts-unread')).not.toBeNull()
    expect(document.querySelectorAll('.accounts__row')).toHaveLength(2)
    vi.mocked(listAccounts).mockResolvedValue(there)
    await vi.advanceTimersByTimeAsync(2100)
    await settle()
    expect(at('accounts-unread')).toBeNull()
  })
  it('a kind that has none is held up by nothing', async () => {
    vi.mocked(listAccounts).mockRejectedValue({ response: { status: 502 } })
    show(SummonScreen)
    await settle()
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(false)
  })
  it('the program is asked about a sign-in in the terminal, and its accounts are read anew', async () => {
    router.query = { kind: 'codebuddy' }
    show(SummonScreen)
    await settle()
    await press('summon-take')
    vi.mocked(askOwn).mockClear()
    vi.mocked(listAccounts).mockClear()
    await press('bring-check')
    expect(askOwn).toHaveBeenCalledWith('codebuddy')
    expect(listAccounts).toHaveBeenCalledWith('codebuddy')
  })
})

describe('summoning another to take something over', () => {
  const handing = () => { router.query = { kind: 'codex', hand: 's-old' }; held.handing = { session: 's-old', kind: 'codex', text: '把总表按重量排一下', workdir: 'D:/搬家', spent: null } }
  const filled = async () => { await press('summon-take'); await type('summon-name', '接手的') }
  it('gives it what the other could not go on with, in the same folder', async () => {
    handing()
    show(SummonScreen)
    await settle()
    await filled()
    expect(at('summon-make')!.textContent).toBe('召唤并交给它')
    await press('summon-make')
    // What it is to do once is not what it looks after.
    expect(makeFamiliar).toHaveBeenCalledWith(expect.objectContaining({ runtime: 'codex', account: 'acc_work', workdir: 'D:/搬家', duty: '' }))
    expect(said).toHaveBeenCalledWith('s-new', '把总表按重量排一下', 'start', undefined, expect.any(String))
    expect(held.handing).toBeNull()
    expect(router.push).toHaveBeenLastCalledWith({ name: 'AgencySession', params: { session: 's-new' } })
  })
  it('is said there as the user says it: where no answer came, it stands there as not sent until that is known, and not in the input', async () => {
    handing()
    fails = { message: 'timeout' }
    show(SummonScreen)
    await settle()
    await filled()
    await press('summon-make')
    expect([held.drafts, held.sent.map((each) => each.state)]).toEqual([{}, ['failed']])
    expect(router.push).toHaveBeenLastCalledWith({ name: 'AgencySession', params: { session: 's-new' } })
  })
  it('is in the input, where it is kept, once the host says that it did not take it; and is left where that is not so, or it was seen to since', async () => {
    const back = [{ 's-new': '把总表按重量排一下' }, []]
    for (const [later, since, stands] of [
      [{ state: 'not_taken' }, () => {}, back],
      [{ state: 'taken' }, () => {}, [{}, ['failed']]],
      [null, () => {}, [{}, ['failed']]],
      // The user had it back, or it is about to be said with something else.
      [{ state: 'not_taken' }, () => { held.sent.splice(0) }, [{}, []]],
      [{ state: 'not_taken' }, () => { held.sent.push({ id: 2, session: 's-new', state: 'going', first: [{ id: 1, under: '' }] }) }, [{}, ['failed', 'going']]],
    ] as const) {
      handing()
      Object.assign(held, { drafts: {}, sent: [] })
      fails = { message: 'timeout' }
      let tell: (what: { state: string } | null) => void = () => {}
      whenKnown.mockImplementationOnce(() => new Promise((known) => { tell = known }))
      show(SummonScreen)
      await settle()
      await filled()
      await press('summon-make')
      expect(whenKnown).toHaveBeenLastCalledWith(said.mock.calls[said.mock.calls.length - 1]![4])
      // (The page is left by then: they are at the new one.)
      unmount!()
      since()
      tell(later)
      await settle()
      expect([held.drafts, held.sent.map((each) => each.state)]).toEqual(stands)
    }
  })
  it('is in the input where it was refused, though it is on record, under what the user wrote there meanwhile', async () => {
    for (const code of ['switched_off', 'no_room', 'not_taken']) {
      handing()
      Object.assign(held, { drafts: { 's-new': '先别动总表' }, sent: [] })
      fails = refusal(code)
      show(SummonScreen)
      await settle()
      await filled()
      await press('summon-make')
      expect([held.drafts, held.sent]).toEqual([{ 's-new': '先别动总表\n把总表按重量排一下' }, []])
      unmount!()
    }
  })
  it('is begun once, also where the page it was begun from was left and is come back to', async () => {
    handing()
    let go: () => void = () => {}
    vi.mocked(makeFamiliar).mockImplementationOnce(() => new Promise((done) => { go = () => done({ session_id: 's-new' } as never) }))
    show(SummonScreen)
    await settle()
    await filled()
    await press('summon-make')
    unmount!()
    show(SummonScreen)
    await settle()
    await filled()
    await press('summon-make')
    expect(makeFamiliar).toHaveBeenCalledTimes(1)
    go()
    await settle()
    expect([...held.handingOver]).toEqual([])
    // There is nothing left to give: the page that was come back to goes where the one before would have, and gives it to nobody else.
    expect(router.push).not.toHaveBeenCalled()
    expect(router.replace.mock.calls).toEqual([[{ name: 'AgencySession', params: { session: 's-new' } }]])
    await press('summon-make')
    expect(makeFamiliar).toHaveBeenCalledTimes(1)
  })
  it('is given as it was when that was pressed, though no answer came: what the user made of it since waits in the input', async () => {
    // (Or nothing, and it was cleared.)
    for (const since of ['别动总表', null, '']) {
      handing()
      held.drafts = {}
      let tell: (what: { state: string; session_id?: string } | null) => void = () => {}
      whenKnown.mockImplementationOnce(() => new Promise((known) => { tell = known }))
      vi.mocked(makeFamiliar).mockRejectedValueOnce({ message: 'timeout' })
      show(SummonScreen)
      await settle()
      await filled()
      await type('summon-about', '只排厨房的')
      await press('summon-make')
      expect(at('summon-trouble')!.textContent).not.toBe('')
      if (since !== null) await type('summon-about', since)
      tell({ state: 'taken', session_id: 's-new' })
      await settle()
      expect(said).toHaveBeenLastCalledWith('s-new', '只排厨房的', 'start', undefined, expect.any(String))
      expect([held.drafts, router.replace.mock.calls[router.replace.mock.calls.length - 1]]).toEqual([since ? { 's-new': since } : {}, [{ name: 'AgencySession', params: { session: 's-new' } }]])
      unmount!()
    }
  })
  it('is given as it was when that was pressed also where the answer comes: what was changed on the way of that waits in the input', async () => {
    handing()
    let go: () => void = () => {}
    vi.mocked(makeFamiliar).mockImplementationOnce(() => new Promise((done) => { go = () => done({ session_id: 's-new' } as never) }))
    show(SummonScreen)
    await settle()
    await filled()
    await press('summon-make')
    await type('summon-about', '别动总表')
    go()
    await settle()
    expect(said.mock.calls.map(([, text]) => text)).toEqual(['把总表按重量排一下'])
    expect(held.drafts).toEqual({ 's-new': '别动总表' })
    expect([router.push.mock.calls, router.replace.mock.calls]).toEqual([[[{ name: 'AgencySession', params: { session: 's-new' } }]], []])
  })
  it('leaves alone what another could not go on with since', async () => {
    handing()
    let go: () => void = () => {}
    said.mockImplementationOnce(() => new Promise((done) => { go = done }))
    show(SummonScreen)
    await settle()
    await filled()
    await press('summon-make')
    const later = { session: 's-other', kind: 'codex', text: '别的事', workdir: '', spent: null }
    held.handing = later
    go()
    await settle()
    expect(held.handing).toBe(later)
  })
  it('may take the one that was used up once it is full again, though the page was open all the while', async () => {
    vi.useFakeTimers()
    handing()
    const until = Date.now() / 1000 + 90
    const find = at
    held.handing!.spent = { id: 'own', at: until, since: Date.now() / 1000 }
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [{ ...ACCOUNTS.codex![0]!, quota: null }], default: 'own' })
    show(SummonScreen)
    await settle()
    expect((find('summon-take') as HTMLButtonElement).disabled).toBe(true)
    await vi.advanceTimersByTimeAsync(92_000)
    expect((find('summon-take') as HTMLButtonElement).disabled).toBe(false)
  })
  it('is under way until it is handed over: pressed again it asks for nobody else', async () => {
    handing()
    let go: () => void = () => {}
    said.mockImplementationOnce(() => new Promise((done) => { go = done }))
    show(SummonScreen)
    await settle()
    await filled()
    await press('summon-make')
    expect((at('summon-make') as HTMLButtonElement).disabled).toBe(true)
    await press('summon-make')
    expect(makeFamiliar).toHaveBeenCalledTimes(1)
    go()
    await settle()
    expect(router.push).toHaveBeenLastCalledWith({ name: 'AgencySession', params: { session: 's-new' } })
  })
  it('leaves the sign-in to the user, and never takes the one that was just used up', async () => {
    handing()
    // What was read of it before it stopped still has something left in it.
    held.handing!.spent = { id: 'acc_work', at: Date.now() / 1000 + 3 * 3600, since: Date.now() / 1000 }
    show(SummonScreen)
    await settle()
    const used = document.querySelector<HTMLButtonElement>('[data-account="acc_work"]')!
    expect(used.disabled).toBe(true)
    expect(used.textContent).toContain('用完了，3 小时后回来')
    expect(document.querySelector('[data-account="own"]')!.getAttribute('aria-checked')).toBe('true')
    unmount!()
    // Of another kind it says nothing, though the sign-in there goes by the same id.
    held.handing!.spent!.id = 'own'
    router.query = { kind: 'claude-code', hand: 's-old' }
    show(SummonScreen)
    await settle()
    expect(document.querySelector<HTMLButtonElement>('[data-account="own"]')!.disabled).toBe(false)
  })
  it('goes no further with a kind of which nothing can be used now', async () => {
    handing()
    held.handing!.spent = { id: 'own', at: null, since: Date.now() / 1000 }
    vi.mocked(listAccounts).mockResolvedValue({ accounts: [ACCOUNTS.codex![0]!], default: 'own' })
    show(SummonScreen)
    await settle()
    // The only one, and it is shown all the same: it is why.
    expect(document.querySelector('[data-account="own"]')!.textContent).toContain('用完了')
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(true)
    await choose('builtin')
    expect((at('summon-take') as HTMLButtonElement).disabled).toBe(false)
  })
  it('goes without the folder that was the other’s own', async () => {
    handing()
    vi.mocked(makeFamiliar).mockRejectedValueOnce(refusal('host_directory'))
    show(SummonScreen)
    await settle()
    await filled()
    await press('summon-make')
    expect(at('summon-trouble')!.textContent).toContain('是上一只自己的')
    await press('summon-make')
    expect(makeFamiliar).toHaveBeenLastCalledWith(expect.objectContaining({ workdir: '' }))
  })
  it('is not what somebody summoned otherwise comes for', async () => {
    handing()
    router.query = { kind: 'codex' }
    show(SummonScreen)
    await settle()
    await filled()
    expect(at('summon-make')!.textContent).toBe('召唤')
    await press('summon-make')
    expect(said).not.toHaveBeenCalled()
  })
})

describe('bringing one here', () => {
  it('hands over the command that signs in, with what is typed after it', async () => {
    const writeText = vi.fn(async () => {})
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
    show(BringIn, { row: rowOf('codebuddy') })
    expect(document.querySelector('[data-step="signin"]')!.textContent).toContain('/login')
    await press('bring-signin')
    expect(writeText).toHaveBeenCalledWith(INSTALLATION.codebuddy!.sign_in!.command)
    expect(at('bring-signin')!.textContent).toBe('复制好了')
    vi.unstubAllGlobals()
  })
  it('of an old one says from which version on, and asks for no sign-in', () => {
    show(BringIn, { row: rowOf('qwen-code') })
    expect([...document.querySelectorAll<HTMLElement>('[data-step]')].map((step) => step.dataset.step)).toEqual(['install', 'check'])
    expect(document.querySelector('[data-step="install"]')!.textContent).toContain('1.2.0')
  })
  it('that is ours is asked after anew where nothing could be read of it, before it can be fetched', async () => {
    vi.mocked(getRuntime).mockRejectedValueOnce({ response: { status: 502 } })
    show(BringIn, { row: rowOf('dsh', { installed: false }) })
    await settle()
    expect(at('bring-fetch')!.textContent).toBe('再读一次')
    vi.mocked(getRuntime).mockResolvedValueOnce({ dsh: { supported: true, installed: false, downloading: false, download_bytes: 98_500_000, downloaded_bytes: null, last_error_code: null } } as never)
    await press('bring-fetch')
    expect(installDsh).not.toHaveBeenCalled()
    expect(at('bring-fetch')!.textContent).not.toBe('再读一次')
  })
  it('that is ours can be looked at once more where it is here and that was not seen', async () => {
    vi.mocked(getRuntime).mockResolvedValue({ dsh: { supported: true, installed: true, downloading: false, download_bytes: null, downloaded_bytes: null, last_error_code: null } } as never)
    const onLook = vi.fn()
    show(BringIn, { row: rowOf('dsh', { installed: false }), onLook })
    await settle()
    expect(onLook).toHaveBeenCalledTimes(1)
    expect(at('bring-fetch')!.textContent).toBe('再读一次')
    await press('bring-fetch')
    expect(onLook).toHaveBeenCalledTimes(2)
    expect(installDsh).not.toHaveBeenCalled()
  })
  it('fetches the one that is ours, says how far it is, and goes on once it is there', async () => {
    vi.useFakeTimers()
    const dsh = (more: Record<string, unknown>) => ({ dsh: { supported: true, installed: false, downloading: false, download_bytes: 98_500_000, downloaded_bytes: null, last_error_code: null, ...more } }) as never
    vi.mocked(getRuntime).mockResolvedValueOnce(dsh({}))
    vi.mocked(installDsh).mockResolvedValue(dsh({ downloading: true }))
    const onLook = vi.fn()
    show(BringIn, { row: rowOf('dsh', { installed: false }), onLook })
    await settle()
    await press('bring-fetch')
    expect(at('bring-fetch')).toBeNull()
    vi.mocked(getRuntime).mockResolvedValueOnce(dsh({ downloading: true, downloaded_bytes: 9_850_000 }))
    await vi.advanceTimersByTimeAsync(1500)
    await settle()
    expect(document.querySelector('[data-step="fetch"]')!.textContent).toContain('9.4 MB')
    expect(onLook).not.toHaveBeenCalled()
    vi.mocked(getRuntime).mockResolvedValueOnce(dsh({ installed: true }))
    await vi.advanceTimersByTimeAsync(1500)
    expect(onLook).toHaveBeenCalledTimes(1)
  })
})

describe('the page of a kind', () => {
  it('has new work go to it first when it is told so', async () => {
    vi.mocked(setDefaultRuntime).mockResolvedValue({ default: 'codex', runtimes: [] })
    show(KindPage, { kind: 'codex' })
    await settle()
    await press('kind-default')
    expect(setDefaultRuntime).toHaveBeenCalledWith('codex')
    expect(at('kind-default')).toBeNull()
    expect(document.querySelector('.kpage__default')).not.toBeNull()
  })
  it('has her speak of what is left only where it is known', async () => {
    const said = async (kind: string) => { show(KindPage, { kind }); await settle(); const words = document.querySelector('.kpage__her')!.textContent!; unmount!(); return words }
    expect(await said('codex')).toContain('哪个快用完了')
    expect(await said('claude-code')).not.toContain('哪个快用完了')
  })
  it('says once what cannot be had of it, and whose twin a refused sign-in is', () => {
    const ways = (name: string) => rowOf(name).accounts!
    show(AccountList, { accounts: ACCOUNTS.codebuddy, ways: { ...ways('codebuddy'), key: false }, asking: new Set(), waiting: new Set() })
    expect(document.querySelector('.alist__head')!.textContent).toContain('这一种不报额度 · 它的登录是全机一份，分不开')
    expect(at('account-add')).toBeNull()
    unmount!()
    show(AccountList, { accounts: ACCOUNTS['claude-code'], ways: ways('claude-code'), asking: new Set(), waiting: new Set() })
    expect(at('account-add')).not.toBeNull()
    expect(document.querySelector('[data-state="refused"]')!.textContent).toContain('和「本机原来的登录」是同一个号')
  })
})

describe('whom a familiar may call in', () => {
  const mates = () => ({ ...structuredClone(kinds.partners['s-codex']), applies: 'next_commission' as const })
  const ticks = () => [...document.querySelectorAll<HTMLElement>('.mates li')].filter((line) => line.classList.contains('is-in')).map((line) => line.dataset.kind)
  /** A host that keeps what it is given. */
  function hosted() {
    let kept = mates()
    vi.mocked(readPartners).mockImplementation(async () => structuredClone(kept))
    vi.mocked(changePartners).mockImplementation(async (_session, changes) => {
      const list = new Map(kept.partners.map((each) => [each.runtime, each]))
      for (const { runtime, does, note, was } of changes) {
        if (does === 'remove') list.delete(runtime)
        else if (does === 'add' || (list.has(runtime) && (!was || was.includes(list.get(runtime)!.note)))) list.set(runtime, { runtime, note, display: null, available: true, code: null } as unknown as typeof kept.partners[number])
      }
      kept = { ...kept, partners: [...list.values()] }
      return structuredClone(kept)
    })
    return { elsewhere: (without: string) => { kept = { ...kept, partners: kept.partners.filter((each) => each.runtime !== without) } }, list: () => kept.partners.map((each) => each.runtime), noteOf: (runtime: string) => kept.partners.find((each) => each.runtime === runtime)?.note, noted: (runtime: string, note: string) => { kept = { ...kept, partners: kept.partners.map((each) => (each.runtime === runtime ? { ...each, note } : each)) } } }
  }
  it('leaves a note alone that is being written while they are read again', async () => {
    hosted()
    const { live } = show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    live.modelValue = false
    await settle()
    let kindsCome: () => void = () => {}
    vi.mocked(listKinds).mockReturnValueOnce(new Promise((done) => { kindsCome = () => done({ default: 'builtin', runtimes: ROWS }) }))
    live.modelValue = true
    await settle()
    const field = document.querySelector<HTMLInputElement>('.mates__note input')!
    field.value = '审代码'
    field.dispatchEvent(new Event('input', { bubbles: true }))
    await settle()
    kindsCome()
    await settle()
    expect(document.querySelector<HTMLInputElement>('.mates__note input')!.value).toBe('审代码')
  })
  it('gives nobody leave again by a note that is changed here, where that was taken away in another window', async () => {
    const host = hosted()
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    host.elsewhere('claude-code')
    const field = document.querySelector<HTMLInputElement>('.mates li[data-kind="claude-code"] .mates__note input')!
    field.value = '审代码'
    field.dispatchEvent(new Event('input', { bubbles: true }))
    field.dispatchEvent(new Event('change', { bubbles: true }))
    await settle()
    expect(changePartners).toHaveBeenLastCalledWith('s-codex', [{ runtime: 'claude-code', does: 'note', note: '审代码', was: ['改前端的活给它'] }])
    expect(host.list()).toEqual(['builtin'])
    expect(ticks()).toEqual(['builtin'])
  })
  async function note(kind: string, said: string) {
    const field = document.querySelector<HTMLInputElement>(`.mates li[data-kind="${kind}"] .mates__note input`)!
    field.value = said
    field.dispatchEvent(new Event('input', { bubbles: true }))
    field.dispatchEvent(new Event('change', { bubbles: true }))
    await settle()
  }
  it('is not added once more by what is said of it while it was on its way: it may be gone again by then', async () => {
    const host = hosted()
    let go: () => void = () => {}
    const write = vi.mocked(changePartners).getMockImplementation()!
    vi.mocked(changePartners).mockImplementationOnce(async (session, changes) => { const kept = await write(session, changes); await new Promise<void>((done) => { go = done }); return kept })
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    await tick('codex')
    await note('codex', '审代码')
    host.elsewhere('codex')
    go()
    await settle()
    await settle()
    expect(changePartners).toHaveBeenLastCalledWith('s-codex', [{ runtime: 'codex', does: 'note', note: '审代码', was: [''] }])
    expect(host.list()).not.toContain('codex')
    expect(ticks()).toEqual(['builtin', 'claude-code'])
  })
  it('has what was said of it meanwhile where it was added after all, and only the answer was lost', async () => {
    const host = hosted()
    let lose: () => void = () => {}
    const write = vi.mocked(changePartners).getMockImplementation()!
    vi.mocked(changePartners).mockImplementationOnce(async (session, changes) => { await write(session, changes); await new Promise<void>((_done, failing) => { lose = () => failing(new Error('timeout')) }); throw new Error('never') })
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    await tick('codex')
    await note('codex', '审代码')
    lose()
    await settle()
    await settle()
    expect(changePartners).toHaveBeenLastCalledWith('s-codex', [{ runtime: 'codex', does: 'note', note: '审代码', was: [''] }])
    expect(host.list()).toContain('codex')
    expect(document.querySelector<HTMLInputElement>('.mates li[data-kind="codex"] .mates__note input')!.value).toBe('审代码')
    expect(document.querySelector('.mates__trouble')).toBeNull()
  })
  it('is nothing to speak of where only the answer was lost to a note for one that is gone', async () => {
    const host = hosted()
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    host.elsewhere('claude-code')
    vi.mocked(changePartners).mockRejectedValueOnce(new Error('timeout'))
    await note('claude-code', '审代码')
    await settle()
    expect(ticks()).toEqual(['builtin'])
    expect(document.querySelector('.mates__trouble')).toBeNull()
  })
  it('is said not to have been kept until the user does something more, though another one was kept since', async () => {
    const host = hosted()
    let fail: () => void = () => {}
    vi.mocked(changePartners).mockImplementationOnce(() => new Promise((_done, failing) => { fail = () => failing({ response: { status: 502 } }) }))
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    await tick('codex')
    await note('codex', '审代码')
    await tick('builtin')
    fail()
    await settle()
    await settle()
    expect(host.list()).toEqual(['claude-code'])
    expect(ticks()).toEqual(['claude-code'])
    expect(document.querySelector('.mates__trouble')).not.toBeNull()
    await tick('codex')
    expect(document.querySelector('.mates__trouble')).toBeNull()
  })
  it('has what was said of it meanwhile also where nobody could say whether it was added', async () => {
    const host = hosted()
    let lose: () => void = () => {}
    const write = vi.mocked(changePartners).getMockImplementation()!
    vi.mocked(changePartners).mockImplementationOnce(async (session, changes) => { await write(session, changes); await new Promise<void>((_done, failing) => { lose = () => failing(new Error('timeout')) }); throw new Error('never') })
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    await tick('codex')
    await note('codex', '审代码')
    vi.mocked(readPartners).mockRejectedValueOnce(new Error('timeout'))
    lose()
    await settle()
    await settle()
    expect(host.list()).toContain('codex')
    expect(document.querySelector<HTMLInputElement>('.mates li[data-kind="codex"] .mates__note input')!.value).toBe('审代码')
    // The host has it, as is seen by then: nothing is left to be said.
    expect(document.querySelector('.mates__trouble')).toBeNull()
  })
  it('leaves a note that was written in another window meanwhile, and says so', async () => {
    const host = hosted()
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    host.noted('claude-code', '写测试')
    await note('claude-code', '审代码')
    await settle()
    const field = () => document.querySelector<HTMLInputElement>('.mates li[data-kind="claude-code"] .mates__note input')!.value
    expect(field()).toBe('写测试')
    expect(document.querySelector('.mates__trouble')!.textContent).toContain('在别的窗口改过了')
    // Now that it was seen, it can be written over.
    await note('claude-code', '审代码')
    await settle()
    expect(field()).toBe('审代码')
    expect(document.querySelector('.mates__trouble')).toBeNull()
  })
  it('says that also where the answer was lost, and it is seen as they are read again', async () => {
    const host = hosted()
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    host.noted('claude-code', '写测试')
    const write = vi.mocked(changePartners).getMockImplementation()!
    vi.mocked(changePartners).mockImplementationOnce(async (session, changes) => { await write(session, changes); throw new Error('timeout') })
    await note('claude-code', '审代码')
    await settle()
    expect(document.querySelector<HTMLInputElement>('.mates li[data-kind="claude-code"] .mates__note input')!.value).toBe('写测试')
    expect(document.querySelector('.mates__trouble')!.textContent).toContain('在别的窗口改过了')
  })
  it('leaves one that was written elsewhere while the user was at theirs, though it came here with something else', async () => {
    const host = hosted()
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    const field = () => document.querySelector<HTMLInputElement>('.mates li[data-kind="claude-code"] .mates__note input')!
    field().value = '审代码'
    field().dispatchEvent(new Event('input', { bubbles: true }))
    await settle()
    host.noted('claude-code', '写测试')
    await tick('codex')
    await settle()
    expect(field().value).toBe('审代码')
    field().dispatchEvent(new Event('change', { bubbles: true }))
    await settle()
    expect(changePartners).toHaveBeenLastCalledWith('s-codex', [{ runtime: 'claude-code', does: 'note', note: '审代码', was: ['改前端的活给它'] }])
    expect(field().value).toBe('写测试')
    expect(document.querySelector('.mates__trouble')!.textContent).toContain('在别的窗口改过了')
  })
  it('is written over the one before it, whether or not that was kept, and says nothing of another window', async () => {
    // Read again, it is seen that it was not; or it cannot be read, and may have been.
    for (const [read, kept] of [[true, false], [false, false], [false, true]]) {
      const host = hosted()
      let fail: () => void = () => {}
      const write = vi.mocked(changePartners).getMockImplementation()!
      vi.mocked(changePartners).mockImplementationOnce(async (session, changes) => { if (kept) await write(session, changes); return new Promise((_done, failing) => { fail = () => failing(new Error('timeout')) }) })
      show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
      await settle()
      await note('claude-code', '审代码')
      await note('claude-code', '审代码和文案')
      if (!read) vi.mocked(readPartners).mockRejectedValueOnce(new Error('timeout'))
      fail()
      await settle()
      await settle()
      expect(document.querySelector<HTMLInputElement>('.mates li[data-kind="claude-code"] .mates__note input')!.value).toBe('审代码和文案')
      expect(host.noteOf('claude-code')).toBe('审代码和文案')
      expect(document.querySelector('.mates__trouble')?.textContent ?? '').not.toContain('在别的窗口改过了')
      unmount!()
    }
  })
  it('is kept where the one before it was as well, and nobody could say so', async () => {
    const host = hosted()
    const write = vi.mocked(changePartners).getMockImplementation()!
    vi.mocked(changePartners).mockImplementationOnce(async (session, changes) => { await write(session, changes); throw new Error('timeout') })
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    vi.mocked(readPartners).mockRejectedValueOnce(new Error('timeout'))
    await note('claude-code', '审代码')
    await settle()
    expect(document.querySelector('.mates__trouble')).not.toBeNull()
    await note('claude-code', '审代码和文案')
    await settle()
    expect(host.noteOf('claude-code')).toBe('审代码和文案')
    expect(document.querySelector('.mates__trouble')).toBeNull()
  })
  it('is kept in place of that also where nothing was heard of something else in between', async () => {
    const host = hosted()
    const write = vi.mocked(changePartners).getMockImplementation()!
    const unheard = async (session: string, changes: Parameters<typeof changePartners>[1]) => { await write(session, changes); throw new Error('timeout') }
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    vi.mocked(changePartners).mockImplementationOnce(unheard).mockImplementationOnce(unheard)
    vi.mocked(readPartners).mockRejectedValueOnce(new Error('timeout')).mockRejectedValueOnce(new Error('timeout'))
    await note('claude-code', '审代码')
    await settle()
    await tick('codex')
    await settle()
    await note('claude-code', '审代码和文案')
    await settle()
    expect(host.noteOf('claude-code')).toBe('审代码和文案')
    expect(document.querySelector('.mates__trouble')).toBeNull()
  })
  it('is kept where it was begun after that, and something else was kept before it was done', async () => {
    const host = hosted()
    const write = vi.mocked(changePartners).getMockImplementation()!
    vi.mocked(changePartners).mockImplementationOnce(async (session, changes) => { await write(session, changes); throw new Error('timeout') })
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    vi.mocked(readPartners).mockRejectedValueOnce(new Error('timeout'))
    await note('claude-code', '审代码')
    await settle()
    let go: () => void = () => {}
    vi.mocked(changePartners).mockImplementationOnce(async (session, changes) => { const kept = await write(session, changes); await new Promise<void>((done) => { go = done }); return kept })
    await tick('codex')
    const field = () => document.querySelector<HTMLInputElement>('.mates li[data-kind="claude-code"] .mates__note input')!
    field().value = '审代码和文案'
    field().dispatchEvent(new Event('input', { bubbles: true }))
    await settle()
    go()
    await settle()
    await settle()
    field().dispatchEvent(new Event('change', { bubbles: true }))
    await settle()
    expect(host.noteOf('claude-code')).toBe('审代码和文案')
    expect(document.querySelector('.mates__trouble')).toBeNull()
  })
  it('is kept where it was being written still as it was heard that the one before it was not', async () => {
    const host = hosted()
    let fail: () => void = () => {}
    vi.mocked(changePartners).mockImplementationOnce(() => new Promise((_done, failing) => { fail = () => failing(new Error('timeout')) }))
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    await note('claude-code', '审代码')
    const field = () => document.querySelector<HTMLInputElement>('.mates li[data-kind="claude-code"] .mates__note input')!
    field().value = '审代码和文案'
    field().dispatchEvent(new Event('input', { bubbles: true }))
    await settle()
    fail()
    await settle()
    await settle()
    expect(field().value).toBe('审代码和文案')
    field().dispatchEvent(new Event('change', { bubbles: true }))
    await settle()
    expect(host.noteOf('claude-code')).toBe('审代码和文案')
    expect(document.querySelector('.mates__trouble')).toBeNull()
  })
  it('is told from another by what is a space to the host, and by nothing else', async () => {
    const host = hosted()
    // It was kept with what is no space to the host; a page takes it for one.
    host.noted('claude-code', '\uFEFF旧的')
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    await note('claude-code', ' 审\u0085代码\u3000\u001f 和文案 ')
    expect(changePartners).toHaveBeenLastCalledWith('s-codex', [{ runtime: 'claude-code', does: 'note', note: '审 代码 和文案', was: ['\uFEFF旧的'] }])
    expect(host.noteOf('claude-code')).toBe('审 代码 和文案')
    expect(document.querySelector('.mates__trouble')).toBeNull()
  })
  it('does not take the place of one from another window either, where nobody could say whether the one before it was kept', async () => {
    // It waits for that already, or is written after it.
    for (const waits of [true, false]) {
      const host = hosted()
      let fail: () => void = () => {}
      vi.mocked(changePartners).mockImplementationOnce(() => new Promise((_done, failing) => { fail = () => failing(new Error('timeout')) }))
      show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
      await settle()
      await note('claude-code', '审代码')
      if (waits) await note('claude-code', '审代码和文案')
      vi.mocked(readPartners).mockRejectedValueOnce(new Error('timeout'))
      host.noted('claude-code', '写测试')
      fail()
      await settle()
      await settle()
      if (!waits) await note('claude-code', '审代码和文案')
      await settle()
      expect(host.noteOf('claude-code')).toBe('写测试')
      expect(document.querySelector('.mates__trouble')!.textContent).toContain('在别的窗口改过了')
      unmount!()
    }
  })
  it('is one change where it was changed twice before it could be sent, in place of what stood there first', async () => {
    const host = hosted()
    let go: () => void = () => {}
    const write = vi.mocked(changePartners).getMockImplementation()!
    vi.mocked(changePartners).mockImplementationOnce(async (session, changes) => { const kept = await write(session, changes); await new Promise<void>((done) => { go = done }); return kept })
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    await tick('codex')
    await note('claude-code', '审代码')
    await note('claude-code', '审代码和文案')
    go()
    await settle()
    await settle()
    expect(changePartners).toHaveBeenLastCalledWith('s-codex', [{ runtime: 'claude-code', does: 'note', note: '审代码和文案', was: ['改前端的活给它'] }])
    expect(host.noteOf('claude-code')).toBe('审代码和文案')
  })
  it('is said not to have been kept, also where something was said of it while it was on its way', async () => {
    hosted()
    let fail: () => void = () => {}
    vi.mocked(changePartners).mockImplementationOnce(() => new Promise((_done, failing) => { fail = () => failing({ response: { status: 502 } }) }))
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    await tick('codex')
    await note('codex', '审代码')
    fail()
    await settle()
    await settle()
    expect(ticks()).toEqual(['builtin', 'claude-code'])
    expect(document.querySelector('.mates__trouble')!.textContent).toBe(i18n.global.t('power.errors.agent_unreachable'))
  })
  it('changes what was ticked here and nothing else: a tick taken away in another window stays away', async () => {
    const host = hosted()
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    host.elsewhere('claude-code')
    await tick('codex')
    expect(host.list()).toEqual(['builtin', 'codex'])
    expect(ticks()).toEqual(['builtin', 'codex'])
  })
  it('is not put back by what was read before it, though it is kept by then', async () => {
    const host = hosted()
    const { live } = show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    live.modelValue = false
    await settle()
    // Opened again: whom it may call in is there at once, the kinds take their time.
    let kindsCome: () => void = () => {}
    vi.mocked(listKinds).mockReturnValueOnce(new Promise((done) => { kindsCome = () => done({ default: 'builtin', runtimes: ROWS }) }))
    live.modelValue = true
    await settle()
    await tick('codex')
    await settle()
    expect(host.list()).toEqual(['claude-code', 'builtin', 'codex'])
    kindsCome()
    await settle()
    expect(ticks()).toEqual(['builtin', 'codex', 'claude-code'])
  })
  it('nor by what is read once an earlier one is kept, where it was made while that was waited for', async () => {
    hosted()
    let go: () => void = () => {}
    const write = vi.mocked(changePartners).getMockImplementation()!
    vi.mocked(changePartners).mockImplementationOnce(async (session, changes) => { await new Promise<void>((done) => { go = done }); return write(session, changes) })
    const { live } = show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    await tick('builtin')
    live.modelValue = false
    await settle()
    let kindsCome: () => void = () => {}
    vi.mocked(listKinds).mockReturnValueOnce(new Promise((done) => { kindsCome = () => done({ default: 'builtin', runtimes: ROWS }) }))
    live.modelValue = true
    await settle()
    await tick('codex')
    go()
    await settle()
    await settle()
    kindsCome()
    await settle()
    expect(ticks()).toEqual(['codex', 'claude-code'])
  })
  it('is through with what one drawer had still to keep before the next one for the same familiar reads', async () => {
    const host = hosted()
    let go: () => void = () => {}
    const write = vi.mocked(changePartners).getMockImplementation()!
    vi.mocked(changePartners).mockImplementationOnce(async (session, changes) => { await new Promise<void>((done) => { go = done }); return write(session, changes) })
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    await tick('codex')
    await tick('builtin')
    unmount!()
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    expect(ticks()).toEqual([])
    go()
    await settle()
    await settle()
    expect(host.list()).toEqual(['claude-code', 'codex'])
    expect(ticks()).toEqual(['codex', 'claude-code'])
  })
  async function tick(kind: string) { document.querySelector<HTMLInputElement>(`.mates li[data-kind="${kind}"] input[type="checkbox"]`)!.click(); await settle() }
  it('is kept at each tick, that one and no other', async () => {
    hosted()
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    expect(ticks()).toEqual(['builtin', 'claude-code'])
    // What is not on this computer is not offered.
    expect(document.querySelector('.mates li[data-kind="opencode"]')).toBeNull()
    await tick('codex')
    expect(changePartners).toHaveBeenLastCalledWith('s-codex', [{ runtime: 'codex', does: 'add', note: '' }])
    await tick('builtin')
    expect(changePartners).toHaveBeenLastCalledWith('s-codex', [{ runtime: 'builtin', does: 'remove', note: '' }])
  })
  it('goes back to how it was when it could not be kept, and says so', async () => {
    vi.mocked(readPartners).mockResolvedValue(mates())
    vi.mocked(changePartners).mockRejectedValue({ response: { status: 502 } })
    show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    await tick('codex')
    await settle()
    expect(ticks()).toEqual(['builtin', 'claude-code'])
    expect(document.querySelector('.mates__trouble')!.textContent).toBe(i18n.global.t('power.errors.agent_unreachable'))
    // Also where not even that can be read again: no tick stands for what the host never had.
    vi.mocked(readPartners).mockRejectedValue({ response: { status: 502 } })
    await tick('codex')
    await settle()
    expect(ticks()).toEqual(['builtin', 'claude-code'])
  })
})

describe('opening it once more', () => {
  it('reads anew, so that what could not be read, or was not there yet, is there', async () => {
    vi.mocked(readPartners).mockRejectedValueOnce({ response: { status: 502 } }).mockResolvedValue({ ...structuredClone(kinds.partners['s-codex']), applies: 'next_commission' as const })
    const { live } = show(PartnerDrawer, { modelValue: true, session: 's-codex', name: '审稿猫' })
    await settle()
    expect(document.querySelector('.mates__trouble')).not.toBeNull()
    live.modelValue = false
    await settle()
    vi.mocked(listKinds).mockResolvedValue({ default: 'builtin', runtimes: ROWS.map((row) => (row.name === 'opencode' ? { ...row, installed: true, problem: null } : row)) })
    live.modelValue = true
    await settle()
    expect(document.querySelector('.mates__trouble')).toBeNull()
    expect(document.querySelector('.mates li[data-kind="opencode"]')).not.toBeNull()
    expect(readPartners).toHaveBeenCalledTimes(2)
  })
})

describe('whom one that was called in itself may call in', () => {
  it('is nobody, and why is said', async () => {
    vi.mocked(readPartners).mockResolvedValue({ partners: [], always: [], may_have: false, why_not: 'partners_child', applies: 'next_commission' })
    show(PartnerDrawer, { modelValue: true, session: 's-child', name: '帮手' })
    await settle()
    expect(document.querySelector('.mates__trouble')!.textContent).toContain('不能再请别人')
    expect([...document.querySelectorAll<HTMLInputElement>('.mates input[type="checkbox"]')].every((box) => box.disabled)).toBe(true)
  })
})

describe('the card of a kind under the input', () => {
  it('is put away by Escape, which means nothing else then', async () => {
    show(UnderBar, { row: sessions.sessions[0], abilities: runtimes.runtimes[1]!.capabilities })
    const heard = vi.fn()
    document.body.addEventListener('keydown', heard)
    const escape = async () => { document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); await settle() }
    await press('under-kind')
    await vi.waitFor(() => expect(at('kind-card')).not.toBeNull())
    await escape()
    expect(heard).not.toHaveBeenCalled()
    await escape()
    expect(heard).toHaveBeenCalledTimes(1)
    document.body.removeEventListener('keydown', heard)
  })
})
