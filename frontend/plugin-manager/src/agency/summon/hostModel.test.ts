// @vitest-environment happy-dom
import ElementPlus from 'element-plus'
import { createApp, defineComponent, h, nextTick } from 'vue'
import type { Component } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { i18n } from '@/i18n'
import kinds from '../fixtures/kinds.json'
import AccountList from '../kindpage/AccountList.vue'
import { provideWords } from '../words'
import AccountPick from './AccountPick.vue'
import { bestOf, signInName, usable } from './accounts'
import type { KindAccount } from './accounts'
import BringIn from './BringIn.vue'
import './catalog'
import { readInstall } from './client'
import { stateOf } from './kindRow'
import type { KindRow } from './kindRow'

vi.mock('./client', () => ({ cancelInstall: vi.fn(), readInstall: vi.fn(async () => ({ installing: false, install: { can: true, doing: null }, install_error: null, install_problem: null })), startInstall: vi.fn(), uninstallKind: vi.fn() }))

const own = (kinds.accounts as unknown as Record<string, KindAccount[]>)['claude-code']![0]!
const NOTHING = { rename: false, sign_in: false, delete: false, check: false }
const host = (code: string | null = null): KindAccount => ({ ...own, id: 'host', login: 'host', state: 'ok', code, model: 'deepseek-v4.1', used_by: [], can: NOTHING })
const row = (more: Partial<KindRow>) => ({ ...(kinds.runtimes as unknown as KindRow[]).find((each) => each.name === 'opencode')!, installation: null, ...more })

let unmount: (() => void) | null = null
function show(component: Component, props: Record<string, unknown>) {
  const at = document.createElement('div')
  document.body.append(at)
  const app = createApp(defineComponent({ setup: () => { provideWords(); return () => h(component, props) } }))
  app.use(i18n).use(ElementPlus).mount(at)
  unmount = () => { app.unmount(); document.body.replaceChildren() }
}
const line = (id: string) => document.querySelector<HTMLElement>(`[data-account="${id}"]`)!
beforeEach(() => { i18n.global.locale.value = 'zh-CN' })
afterEach(() => { unmount?.(); unmount = null })

const WHY: [string, string][] = [
  ['host_model_free', '免费模型暂时给不了它'], ['host_model_interface', '只能用 Anthropic 接口'], ['host_model_gemini', 'Gemini 自己的接口'], ['host_model_chatgpt', 'ChatGPT'], ['host_model_none', '还没配模型'], ['host_model_unsupported', '用不了'],
]

describe('the model the user set up with us, as one of the ways a kind can work', () => {
  it('is a line of its own beside the sign-ins, with what that model is called and nothing to change', () => {
    show(AccountList, { accounts: [own, host()], ways: row({}).accounts, asking: new Set(), waiting: new Set() })
    expect(line('host').textContent).toContain('AI 服务里的模型')
    expect(line('host').textContent).toContain('deepseek-v4.1')
    expect(line('host').textContent).toContain('不用登录')
    expect(line('host').querySelector('button')).toBeNull()
    // It is no account: they are counted without it.
    expect(document.querySelector('.alist__head b')!.textContent).toBe('1')
  })
  it.each(WHY)('says why it cannot be used just now: %s', (code, words) => {
    show(AccountList, { accounts: [own, host(code)], ways: row({}).accounts, asking: new Set(), waiting: new Set() })
    expect(line('host').querySelector('.alist__state')!.textContent).toContain(words)
    unmount!()
    show(AccountPick, { accounts: [own, host(code)], modelValue: 'own' })
    expect((line('host') as HTMLButtonElement).disabled).toBe(true)
    expect(line('host').textContent).toContain(words)
    // It may be cut short on its line: all of it is there to be read.
    expect(line('host').querySelector<HTMLElement>('.accounts__out')!.title).toContain(words)
  })
  it('is picked like any other where it can be used', async () => {
    const onPick = vi.fn()
    show(AccountPick, { accounts: [own, host()], modelValue: 'own', 'onUpdate:modelValue': onPick })
    ;(line('host') as HTMLButtonElement).click()
    await nextTick()
    expect(onPick).toHaveBeenCalledWith('host')
  })
  it('is not taken by itself while a sign-in can be used: it costs the user something else', () => {
    const busy = { ...own, used_by: [{ session_id: 's', name: '搬家', state: 'working' }] }
    expect(bestOf([busy, host()], 'own')!.id).toBe('own')
    expect(bestOf([busy, host()], 'host')!.id).toBe('host')
    expect(bestOf([{ ...own, state: 'needs_login' }, host()], 'own')!.id).toBe('host')
    expect(bestOf([{ ...own, state: 'needs_login' }, host('host_model_free')], 'host')).toBeNull()
    expect([usable(host()), usable(host('host_model_free'))]).toEqual([true, false])
  })
  it('is called the same on a session that works with it', () => {
    expect(signInName({ id: 'host', name: '' }, { t: (key) => key })).toBe('kinds.page.hostModel')
  })
  it('is told of where one is fetched, and only where it can be used', async () => {
    const accounts = row({}).accounts!
    for (const [code, told] of [[null, true], ['host_model_free', false]] as const) {
      show(BringIn, { row: row({ installable: true, accounts: { ...accounts, host: { model: 'deepseek-v4.1', code } } }) })
      await vi.waitFor(() => expect(readInstall).toHaveBeenCalled())
      expect(document.querySelector('[data-step="signin"]')!.textContent!.includes('AI 服务')).toBe(told)
      unmount!()
    }
  })
  it('leaves nothing to be signed in to: the host says so of the kind', () => {
    const accounts = { ...row({}).accounts!, signed_in: 'yes' as const, host: { model: 'x', code: null } }
    expect(stateOf(row({ installed: true, last_error: null, accounts }))).toBe('ready')
  })
})
