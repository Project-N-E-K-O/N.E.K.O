// @vitest-environment happy-dom
import ElementPlus from 'element-plus'
import { createApp, defineComponent, h, nextTick } from 'vue'
import type { Component } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { i18n } from '@/i18n'
import { openExternalUrl } from '@/utils/openExternal'
import kinds from '../fixtures/kinds.json'
import ManagedKind from '../kindpage/ManagedKind.vue'
import { provideWords } from '../words'
import BringIn from './BringIn.vue'
import './catalog'
import { cancelInstall, readInstall, startInstall, uninstallKind } from './client'
import type { InstallAnswer, InstallState } from './client'
import type { KindRow } from './kindRow'

vi.mock('@/utils/openExternal', () => ({ openExternalUrl: vi.fn() }))
vi.mock('./client', () => ({ cancelInstall: vi.fn(), readInstall: vi.fn(), startInstall: vi.fn(async () => ({})), uninstallKind: vi.fn() }))

const ROWS = kinds.runtimes as unknown as KindRow[]
const INSTALLATION = kinds.installation as unknown as Record<string, NonNullable<KindRow['installation']>>
const rowOf = (name: string, more: Partial<KindRow> = {}): KindRow => ({ ...ROWS.find((row) => row.name === name)!, installation: INSTALLATION[name] ?? null, ...more })
const MB = 1024 * 1024
function told(install: Partial<InstallState> = {}, more: Partial<InstallAnswer> = {}): InstallAnswer {
  const all = { can: true, version: '2.6.7', download_bytes: 125 * MB, unpacked_bytes: 261 * MB, installed: null, update: false, doing: null, ...install }
  return { installing: !!all.doing, install: all, install_error: null, install_problem: null, ...more }
}
const doing = (done: number, unpacking = false) => ({ doing: { done_bytes: done * MB, total_bytes: 125 * MB, unpacking } })

let unmount: (() => void) | null = null
function show(component: Component, props: Record<string, unknown>) {
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp(defineComponent({ setup: () => { provideWords(); return () => h(component, props) } }))
  app.use(i18n).use(ElementPlus).mount(host)
  unmount = () => { app.unmount(); host.remove(); document.body.replaceChildren() }
}
const at = (id: string) => document.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`)
const settle = async () => { for (let round = 0; round < 12; round += 1) await Promise.resolve(); await nextTick(); await nextTick() }
async function press(id: string) { at(id)!.click(); await settle() }
const step = () => document.querySelector('[data-step="fetch"]')!.textContent!
/** What the next look, a moment later, is told. */
async function later(answer: InstallAnswer) {
  vi.mocked(readInstall).mockResolvedValueOnce(answer)
  await vi.advanceTimersByTimeAsync(1500)
  await settle()
}

beforeEach(() => {
  i18n.global.locale.value = 'zh-CN'
  vi.useFakeTimers()
  vi.clearAllMocks()
  vi.mocked(readInstall).mockResolvedValue(told())
})
afterEach(() => { unmount?.(); unmount = null; vi.useRealTimers() })

describe('having the program of another maker fetched', () => {
  it('says how large it is first, then how far it is, and that it is signed in to after that', async () => {
    const onLook = vi.fn()
    show(BringIn, { row: rowOf('opencode'), onLook })
    await settle()
    expect([...document.querySelectorAll<HTMLElement>('[data-step]')].map((each) => each.dataset.step)).toEqual(['fetch', 'signin'])
    expect(step()).toContain('要下载 125 MB，装好占 261 MB')
    expect(startInstall).not.toHaveBeenCalled()
    vi.mocked(readInstall).mockResolvedValueOnce(told(doing(0)))
    await press('bring-fetch')
    expect(startInstall).toHaveBeenCalledWith('opencode')
    expect(at('bring-fetch')).toBeNull()
    expect(step()).toContain('正在连下载的地方')
    await later(told(doing(50)))
    expect(step()).toContain('下了 50.0 MB，共 125 MB')
    expect(document.querySelector<HTMLElement>('[data-step="fetch"] .left i')!.style.width).toBe('40%')
    // Small ones are put in their place on the way: only the end of it is worth a word.
    await later(told(doing(50, true)))
    expect(step()).toContain('下了 50.0 MB')
    await later(told(doing(125, true)))
    expect(step()).toContain('下好了，正在装')
    expect(onLook).not.toHaveBeenCalled()
    await later(told({ installed: '2.6.7' }))
    expect(onLook).toHaveBeenCalledTimes(1)
  })
  it('says it in the language of now, also where nothing more is asked', async () => {
    show(BringIn, { row: rowOf('opencode') })
    await settle()
    expect(step()).toContain('要下载 125 MB')
    i18n.global.locale.value = 'en-US'
    await settle()
    expect(step()).toContain('Downloads 125 MB')
    // Why it did not come as well.
    vi.mocked(readInstall).mockResolvedValueOnce(told({}, { install_error: 'x', install_problem: { code: 'runtime_install_network' } }))
    await press('bring-fetch')
    const said = step()
    i18n.global.locale.value = 'zh-CN'
    await settle()
    expect(step()).not.toBe(said)
    expect(step()).toMatch(/[\u4e00-\u9fff]/)
    expect(readInstall).toHaveBeenCalledTimes(2)
  })
  it('is given up, and can be begun again', async () => {
    vi.mocked(readInstall).mockResolvedValueOnce(told(doing(50)))
    show(BringIn, { row: rowOf('opencode') })
    await settle()
    let done: () => void = () => {}
    vi.mocked(cancelInstall).mockReturnValueOnce(new Promise((settled) => { done = () => settled(told()) }))
    await press('bring-cancel')
    expect(cancelInstall).toHaveBeenCalledWith('opencode')
    expect(at('bring-cancel')!.disabled).toBe(true)
    done()
    await settle()
    expect(at('bring-cancel')).toBeNull()
    expect(at('bring-fetch')!.textContent).toBe('下载并安装')
  })
  it('is followed also where it cannot be asked for right after it was begun', async () => {
    const onLook = vi.fn()
    show(BringIn, { row: rowOf('opencode'), onLook })
    await settle()
    vi.mocked(readInstall).mockRejectedValueOnce(new Error('Network Error'))
    await press('bring-fetch')
    expect(startInstall).toHaveBeenCalledTimes(1)
    expect(step()).toContain('正在连下载的地方')
    expect(at('bring-cancel')).not.toBeNull()
    await later(told(doing(50)))
    expect(step()).toContain('下了 50.0 MB')
    await later(told({ installed: '2.6.7' }))
    expect(onLook).toHaveBeenCalledTimes(1)
  })
  it('goes by what the user did last where the answer to an earlier press comes late', async () => {
    show(BringIn, { row: rowOf('opencode') })
    await settle()
    let late: () => void = () => {}
    vi.mocked(startInstall).mockReturnValueOnce(new Promise((settled) => { late = () => settled({} as never) }))
    await press('bring-fetch')
    vi.mocked(readInstall).mockResolvedValueOnce(told(doing(10)))
    await press('bring-fetch')
    vi.mocked(cancelInstall).mockResolvedValueOnce(told())
    await press('bring-cancel')
    expect(at('bring-cancel')).toBeNull()
    late()
    await settle()
    expect(at('bring-cancel')).toBeNull()
    expect(at('bring-fetch')).not.toBeNull()
  })
  it('has the page read anew once it is not coming any more, though it is not there', async () => {
    const onLook = vi.fn()
    vi.mocked(readInstall).mockResolvedValueOnce(told(doing(50)))
    show(BringIn, { row: rowOf('opencode', { installing: true }), onLook })
    await settle()
    vi.mocked(cancelInstall).mockResolvedValueOnce(told())
    await press('bring-cancel')
    expect(onLook).toHaveBeenCalledTimes(1)
    // As well where it failed by itself.
    vi.mocked(readInstall).mockResolvedValueOnce(told(doing(10)))
    await press('bring-fetch')
    await later(told({}, { install_error: 'x', install_problem: { code: 'runtime_install_network' } }))
    expect(onLook).toHaveBeenCalledTimes(2)
    expect(step()).toContain('连不上下载的地方')
  })
  it.each([
    ['runtime_install_network', '连不上下载的地方'], ['runtime_install_mismatch', '和官方的对不上'], ['runtime_install_busy', '被别的程序占着'], ['something_new', '没装成'],
  ])('says in plain words why it did not come: %s', async (code, words) => {
    vi.mocked(readInstall).mockResolvedValueOnce(told({}, { install_error: 'in English', install_problem: { code } }))
    show(BringIn, { row: rowOf('opencode') })
    await settle()
    expect(step()).toContain(words)
    expect(step()).not.toContain('in English')
    expect(at('bring-fetch')!.textContent).toBe('再试一次')
  })
  it('says by how much the disk is too full', async () => {
    vi.mocked(readInstall).mockResolvedValueOnce(told({}, { install_error: 'x', install_problem: { code: 'runtime_install_disk', short: 300 * MB } }))
    show(BringIn, { row: rowOf('opencode') })
    await settle()
    expect(step()).toContain('还差 300 MB')
  })
  it('offers it as well where the user has one that is too old, beside updating their own', async () => {
    show(BringIn, { row: rowOf('codex', { installed: false, version: null, problem: { code: 'runtime_too_old', program: 'codex-acp', have: '2.1.0', need: '2.17.0' } }) })
    await settle()
    expect(at('bring-fetch')).not.toBeNull()
    await press('bring-own')
    expect(openExternalUrl).toHaveBeenCalledWith(INSTALLATION.codex!.install_help)
  })
  it('offers none on a computer it is not made for, and none of a kind the host does not fetch', async () => {
    vi.mocked(readInstall).mockResolvedValueOnce({ installing: false, install: { can: false, doing: null }, install_error: null, install_problem: null })
    show(BringIn, { row: rowOf('opencode') })
    await settle()
    expect(at('bring-fetch')).toBeNull()
    unmount!()
    vi.mocked(readInstall).mockClear()
    show(BringIn, { row: rowOf('qwen-code') })
    await settle()
    expect(document.querySelector('[data-step="install"]')).not.toBeNull()
    expect(readInstall).not.toHaveBeenCalled()
  })
  it('asks for the sign-in alone once it is here', async () => {
    show(BringIn, { row: rowOf('codex', { managed: true }), signin: true })
    await settle()
    expect(at('bring-signin')).not.toBeNull()
    expect(document.querySelector('[data-step="fetch"]')).toBeNull()
  })
})

describe('one the host installed', () => {
  const ours = (install: Partial<InstallState> = {}, more: Partial<KindRow> = {}) => rowOf('codex', {
    managed: true, sessions: 0, installation: { ...INSTALLATION.codex!, install: told({ installed: '0.179.0', version: '0.179.0', ...install }).install }, ...more,
  })
  it('asks for nothing where there is no other version, and is removed after it was asked for', async () => {
    const onChanged = vi.fn()
    show(ManagedKind, { row: ours(), name: 'Codex', onChanged })
    await settle()
    expect(readInstall).not.toHaveBeenCalled()
    expect(at('kind-update')).toBeNull()
    await press('kind-uninstall')
    expect(uninstallKind).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain('它的账号和说过的话都留着')
    vi.mocked(uninstallKind).mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: 'runtime_install_busy' } } } })
    await press('kind-uninstall-confirm')
    expect(document.body.textContent).toContain('它的程序还开着')
    expect(onChanged).not.toHaveBeenCalled()
    await press('kind-uninstall-confirm')
    expect(uninstallKind).toHaveBeenLastCalledWith('codex')
    expect(onChanged).toHaveBeenCalledTimes(1)
  })
  it('is not to be removed while a familiar uses it', async () => {
    show(ManagedKind, { row: ours({}, { sessions: 2 }), name: 'Codex' })
    await settle()
    expect(at('kind-uninstall')!.disabled).toBe(true)
  })
  it('is updated where there is another version, and used till then', async () => {
    const newer = { installed: '0.179.0', version: '0.180.0', update: true }
    vi.mocked(readInstall).mockResolvedValueOnce(told(newer))
    const onChanged = vi.fn()
    show(ManagedKind, { row: ours(newer, { sessions: 2 }), name: 'Codex', onChanged })
    await settle()
    expect(at('kind-update')!.textContent).toBe('更新到 0.180.0')
    vi.mocked(readInstall).mockResolvedValueOnce(told({ ...newer, ...doing(25) }))
    await press('kind-update')
    expect(at('kind-update-far')!.textContent).toContain('下了 25.0 MB')
    expect(at('kind-uninstall')!.disabled).toBe(true)
    await later(told({ installed: '0.180.0', version: '0.180.0' }))
    expect(onChanged).toHaveBeenCalledTimes(1)
  })
})
