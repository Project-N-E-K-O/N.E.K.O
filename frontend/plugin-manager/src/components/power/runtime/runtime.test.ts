// @vitest-environment happy-dom
import ElementPlus from 'element-plus'
import { createApp, defineComponent, h, nextTick } from 'vue'
import type { Component } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import DshRemove from '@/agency/kindpage/DshRemove.vue'
import kinds from '@/agency/fixtures/kinds.json'
import runtimes from '@/agency/fixtures/runtimes.json'
import type { KindRow } from '@/agency/summon/kindRow'
import { getRuntime, setDefaultRuntime, uninstallDsh } from '@/api/console'
import type { RuntimeView } from '@/api/console'
import { i18n } from '@/i18n'
import RuntimeKinds from './RuntimeKinds.vue'
import { readWorkLimit, setWorkLimit } from './workLimit'

const push = vi.hoisted(() => vi.fn())
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))
vi.mock('./workLimit', () => ({ readWorkLimit: vi.fn(), setWorkLimit: vi.fn() }))
vi.mock('@/api/console', async (load) => ({ ...(await load<typeof import('@/api/console')>()), getRuntime: vi.fn(), setDefaultRuntime: vi.fn(), uninstallDsh: vi.fn() }))

const ROWS = [...runtimes.runtimes, ...kinds.runtimes] as unknown as KindRow[]
const LIMIT = { seconds: { value: 14_400, set: null, default: 14_400, min: 1800, max: 144_000 }, messages: { value: 60, set: null, default: 60, min: 10, max: 600 } }
function view(more: { default?: string; rows?: KindRow[]; dsh?: Record<string, unknown> } = {}): RuntimeView {
  const { rows = ROWS, dsh = {} } = more
  const chosen = more.default ?? 'builtin'
  return {
    default: chosen, runtimes: rows.map((row) => ({ ...row, default: row.name === chosen })), plugins: [],
    dsh: { version: '0.0.9', supported: true, installed: true, downloading: false, download_bytes: 98_500_000, downloaded_bytes: null, last_error: null, last_error_code: null, preference: chosen, sessions: 0, ...dsh },
  } as unknown as RuntimeView
}
const changed = (name: string, more: Partial<KindRow>) => ROWS.map((row) => (row.name === name ? { ...row, ...more } : row))

let unmount: (() => void) | null = null
function show(component: Component, props: Record<string, unknown> = {}) {
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp(defineComponent({ setup: () => () => h(component, props) }))
  app.use(i18n).use(ElementPlus).mount(host)
  unmount = () => { app.unmount(); document.body.replaceChildren() }
}
const settle = async () => { for (let round = 0; round < 12; round += 1) await Promise.resolve(); await nextTick(); await nextTick() }
const at = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`)
const rowOf = (name: string) => document.querySelector<HTMLElement>(`.kinds__rows [data-kind="${name}"]`)
const listed = (group: string) => [...document.querySelectorAll<HTMLElement>(`[data-group="${group}"] .list-row`)].map((row) => row.dataset.kind ?? '…')
const text = (from: Element | null) => from!.textContent!.replace(/\s+/g, ' ').trim()

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(getRuntime).mockResolvedValue(view())
  vi.mocked(readWorkLimit).mockResolvedValue(LIMIT)
})
afterEach(() => { unmount?.(); unmount = null; vi.useRealTimers() })

describe('the kinds in the console', () => {
  it('stand in two groups, ours first, and each leads to its own page', async () => {
    show(RuntimeKinds)
    await settle()
    expect(listed('ours')).toEqual(['builtin', 'dsh'])
    expect(listed('outside')).toEqual(['codex', 'claude-code', 'codebuddy', 'qwen-code', 'opencode'])
    rowOf('codex')!.click()
    expect(push).toHaveBeenCalledWith({ name: 'FamiliarKind', params: { kind: 'codex' } })
  })
  it('say how they stand in the words of the page they are chosen on, and why', async () => {
    show(RuntimeKinds)
    await settle()
    const stands = Object.fromEntries(['builtin', 'dsh', 'codex', 'codebuddy', 'qwen-code', 'opencode'].map((name) => [name, text(rowOf(name)!.querySelector('.ksw'))]))
    expect(stands).toEqual({ builtin: '随时能来', dsh: '已经请来', codex: '已经请来', codebuddy: '要先登录', 'qwen-code': '起不来版本太旧，要 1.2.0 以上', opencode: '还没请来' })
    expect(text(rowOf('codex')!.querySelector('.list-row__sub'))).toBe('codex-acp 2.17.0 · 2 只使魔在用')
    expect(text(rowOf('dsh')!.querySelector('.list-row__sub'))).toContain('版本 0.0.9')
  })
  it('say once, over the programs of others, that these read files without asking', async () => {
    show(RuntimeKinds)
    await settle()
    expect([...document.querySelectorAll('.is-heed')].map(text)).toEqual(['改文件夹外面的东西、跑会改东西的命令前先问你，读文件不一定问'])
    expect(document.querySelector('[data-group="outside"] .is-heed')).not.toBeNull()
    unmount!()
    // One that asks about nothing is not covered by that: it says so itself.
    const codex = ROWS.find((row) => row.name === 'codex')!
    vi.mocked(getRuntime).mockResolvedValue(view({ rows: changed('codex', { capabilities: { ...codex.capabilities, asks_before: 'none' } }) }))
    show(RuntimeKinds)
    await settle()
    expect(text(rowOf('codex')!.querySelector('.is-heed'))).toBe('做什么都不会先问你')
  })
  it('say of one that was not tried yet that it was not, once it is here', async () => {
    const codex = ROWS.find((row) => row.name === 'codex')!
    const untried = { capabilities: { ...codex.capabilities, tried: false } }
    vi.mocked(getRuntime).mockResolvedValue(view({ rows: changed('codex', untried) }))
    show(RuntimeKinds)
    await settle()
    expect(text(rowOf('codex')!.querySelector('.is-heed'))).toBe('我们还没试过这一种，它动手前可能不会先问你')
    unmount!()
    vi.mocked(getRuntime).mockResolvedValue(view({ rows: changed('opencode', untried) }))
    show(RuntimeKinds)
    await settle()
    expect(rowOf('opencode')!.querySelector('.is-heed')).toBeNull()
  })
  it('keep those that are not here behind one line, where there are several', async () => {
    vi.mocked(getRuntime).mockResolvedValue(view({ rows: changed('codebuddy', { installed: false, accounts: null }) }))
    show(RuntimeKinds)
    await settle()
    expect(listed('outside')).toEqual(['codex', 'claude-code', 'qwen-code', '…'])
    expect(text(at('runtime-away'))).toContain('还没请来的 2 种')
    at('runtime-away')!.click()
    await settle()
    expect(listed('outside')).toEqual(['codex', 'claude-code', 'qwen-code', '…', 'codebuddy', 'opencode'])
  })
  it('are not looked at any more once the page is left, whichever look was the last to be answered', async () => {
    vi.useFakeTimers()
    const fetching = view({ dsh: { downloading: true, installed: false } })
    vi.mocked(getRuntime).mockResolvedValueOnce(fetching)
    vi.mocked(setDefaultRuntime).mockResolvedValue({ default: 'codex', runtimes: fetching.runtimes })
    show(RuntimeKinds)
    await settle()
    let answer: (read: RuntimeView) => void = () => {}
    vi.mocked(getRuntime).mockReturnValueOnce(new Promise((resolve) => { answer = resolve }))
    await vi.advanceTimersByTimeAsync(1000)
    at('runtime-swap')!.click()
    await vi.waitFor(() => expect(document.querySelector('.kinds-pop [role="radio"]')).not.toBeNull())
    document.querySelector<HTMLElement>('.kinds-pop [data-kind="codex"]')!.click()
    await settle()
    answer(fetching)
    await settle()
    expect(getRuntime).toHaveBeenCalledTimes(2)
    unmount!()
    unmount = null
    await vi.advanceTimersByTimeAsync(5000)
    expect(getRuntime).toHaveBeenCalledTimes(2)
  })
  it('have new work go to another first, of those that can come', async () => {
    vi.mocked(setDefaultRuntime).mockResolvedValue({ default: 'codex', runtimes: view({ default: 'codex' }).runtimes })
    show(RuntimeKinds)
    await settle()
    at('runtime-swap')!.click()
    await vi.waitFor(() => expect(document.querySelector('.kinds-pop [role="radio"]')).not.toBeNull())
    expect([...document.querySelectorAll<HTMLElement>('.kinds-pop [role="radio"]')].map((one) => one.dataset.kind)).toEqual(['builtin', 'dsh', 'codex', 'claude-code'])
    document.querySelector<HTMLElement>('.kinds-pop [data-kind="codex"]')!.click()
    await settle()
    expect(setDefaultRuntime).toHaveBeenCalledWith('codex')
    expect(text(document.querySelector('.kinds__who strong'))).toBe('Codex')
  })
  it('begin at the one that is chosen as another is looked for: an Enter changes nothing', async () => {
    vi.mocked(getRuntime).mockResolvedValue(view({ default: 'codex' }))
    show(RuntimeKinds)
    await settle()
    at('runtime-swap')!.click()
    await vi.waitFor(() => expect((document.activeElement as HTMLElement).dataset.kind).toBe('codex'))
  })
  it('say who does it meanwhile, where the one it goes to cannot come', async () => {
    // Not here, or here and not signed in to: the host has the built-in one stand in for both.
    for (const [kind, state] of [['opencode', '还没请来'], ['codebuddy', '要先登录']] as const) {
      vi.mocked(getRuntime).mockResolvedValue(view({ default: kind }))
      show(RuntimeKinds)
      await settle()
      expect(text(document.querySelector('.kinds__who'))).toContain(state)
      expect(text(document.querySelector('.kinds__her'))).toContain('新活先给家里的')
      unmount!()
    }
  })
  it('ask on while one is being fetched, and do not go back behind a change', async () => {
    vi.useFakeTimers()
    const coming = { rows: changed('dsh', { installed: false, installing: true }), dsh: { installed: false, downloading: true, downloaded_bytes: 9_850_000 } }
    vi.mocked(getRuntime).mockResolvedValue(view(coming))
    show(RuntimeKinds)
    await settle()
    expect(text(rowOf('dsh'))).toContain('9.4 MB')
    // Asked for before the change, answered after it.
    let late: (read: RuntimeView) => void = () => {}
    vi.mocked(getRuntime).mockReturnValueOnce(new Promise((resolve) => { late = resolve }))
    await vi.advanceTimersByTimeAsync(1000)
    vi.mocked(setDefaultRuntime).mockResolvedValue({ default: 'codex', runtimes: view({ ...coming, default: 'codex' }).runtimes })
    at('runtime-swap')!.click()
    await vi.advanceTimersByTimeAsync(300)
    await settle()
    document.querySelector<HTMLElement>('.kinds-pop [data-kind="codex"]')!.click()
    await settle()
    late(view(coming))
    await settle()
    expect(text(document.querySelector('.kinds__who strong'))).toBe('Codex')
    vi.mocked(getRuntime).mockResolvedValue(view({ default: 'codex' }))
    await vi.advanceTimersByTimeAsync(1000)
    await settle()
    expect(text(rowOf('dsh')!.querySelector('.ksw'))).toBe('已经请来')
    const asked = vi.mocked(getRuntime).mock.calls.length
    await vi.advanceTimersByTimeAsync(5000)
    expect(getRuntime).toHaveBeenCalledTimes(asked)
  })
})

describe('when the programs of others stop and ask', () => {
  const field = (id: string) => at(id)!.querySelector('input') as HTMLInputElement
  async function put(id: string, to: string) { const input = field(id); input.value = to; input.dispatchEvent(new Event('change')); await settle() }
  it('is one line until it is opened, and kept as it is set', async () => {
    vi.mocked(setWorkLimit).mockResolvedValue({ ...LIMIT, seconds: { ...LIMIT.seconds, value: 28_800, set: 28_800 } })
    show(RuntimeKinds)
    await settle()
    expect(text(at('work-limits-open'))).toBe('什么时候停下来问你4 小时 · 60 条')
    expect(at('work-limit-hours')).toBeNull()
    at('work-limits-open')!.click()
    await vi.waitFor(() => expect(at('work-limit-hours')).not.toBeNull())
    await put('work-limit-hours', '8')
    expect(setWorkLimit).toHaveBeenCalledWith({ seconds: 28_800 })
    expect(text(at('work-limits-open'))).toContain('8 小时')
  })
  it('says so where there is none, and not that it is nothing', async () => {
    vi.mocked(readWorkLimit).mockResolvedValue({ seconds: { ...LIMIT.seconds, value: null, default: null }, messages: { ...LIMIT.messages, value: null, default: null } })
    show(RuntimeKinds)
    await settle()
    expect(text(at('work-limits-open'))).toBe('什么时候停下来问你不限时长 · 不限条数')
    at('work-limits-open')!.click()
    await vi.waitFor(() => expect(at('work-limit-hours')).not.toBeNull())
    expect([field('work-limit-hours').value, field('work-limit-hours').placeholder]).toEqual(['', '不限'])
  })
  it('says why it was not kept, and stays as it was', async () => {
    vi.mocked(setWorkLimit).mockRejectedValue({ response: { status: 409, data: { detail: { code: 'limit_not_saved' } } } })
    show(RuntimeKinds)
    await settle()
    at('work-limits-open')!.click()
    await vi.waitFor(() => expect(at('work-limit-messages')).not.toBeNull())
    await put('work-limit-messages', '100')
    expect(text(document.querySelector('.limits__from'))).toBe(i18n.global.t('power.errors.limit_not_saved'))
    expect(text(at('work-limits-open'))).toContain('60 条')
    expect(field('work-limit-messages').value).toBe('60')
  })
  it('is said not to have been read where it may well be there, and can be read again', async () => {
    vi.mocked(readWorkLimit).mockRejectedValueOnce({ response: { status: 502 } })
    show(RuntimeKinds)
    await settle()
    expect(text(at('work-limits-lost'))).toContain('什么时候停下来问你')
    at('work-limits-again')!.click()
    await settle()
    expect(at('work-limits-lost')).toBeNull()
    expect(text(at('work-limits-open'))).toContain('60 条')
  })
  it('is not there with a host that has no such limit', async () => {
    vi.mocked(readWorkLimit).mockRejectedValue({ response: { status: 404 } })
    show(RuntimeKinds)
    await settle()
    expect(at('work-limits')).toBeNull()
    expect(at('work-limits-lost')).toBeNull()
    expect(listed('ours')).toEqual(['builtin', 'dsh'])
  })
})

describe('removing DeepSeek Harness', () => {
  it('asks first, keeps its records unless told otherwise, and is not offered while somebody works in it', async () => {
    const gone = vi.fn()
    vi.mocked(uninstallDsh).mockResolvedValue(view())
    const dsh = ROWS.find((row) => row.name === 'dsh')!
    show(DshRemove, { row: { ...dsh, sessions: 1 } })
    expect((at('dsh-uninstall') as HTMLButtonElement).disabled).toBe(true)
    unmount!()
    show(DshRemove, { row: { ...dsh, sessions: 0 }, onGone: gone })
    at('dsh-uninstall')!.click()
    await vi.waitFor(() => expect(at('dsh-uninstall-confirm')).not.toBeNull())
    expect(uninstallDsh).not.toHaveBeenCalled()
    at('dsh-uninstall-confirm')!.click()
    await settle()
    expect(uninstallDsh).toHaveBeenCalledWith(false)
    expect(gone).toHaveBeenCalledTimes(1)
  })
})
