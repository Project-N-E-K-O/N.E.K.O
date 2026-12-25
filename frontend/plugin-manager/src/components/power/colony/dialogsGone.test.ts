// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from 'vitest'
import { createApp, markRaw, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import words from '@/i18n/power/en-US'
import type { ColonyEngine } from './canvas/engine'
import FamiliarColony from './FamiliarColony.vue'

/** The dialogs are read when the first is needed; here they never can be (the service restarts, a page older than what it serves). */
const gone = vi.hoisted(() => ({ tried: 0 }))
vi.mock('./ColonyDialogs.vue', () => { gone.tried += 1; throw new Error('gone') })
const api = vi.hoisted(() => ({
  getBoard: vi.fn(), getTimeline: vi.fn(async () => ({ entries: [], next: 'e0.m0', more: false, latest: 'e0.m0' })), getTimelineStart: vi.fn(async () => ({ after: '', latest: 'e0.m0' })),
  getWaits: vi.fn(async () => ({ waits: [] })), answerCommission: vi.fn(), archiveProject: vi.fn(), getColonyLayout: vi.fn(async () => ({ positions: {} })), saveColonyLayout: vi.fn(async () => ({ positions: {} })),
  getCommissions: vi.fn(async () => ({ commissions: [], more: false })), consoleErrorCode: () => null,
}))
vi.mock('@/api/console', () => api)
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

let cleanup: (() => void) | undefined
afterEach(() => { cleanup?.(); cleanup = undefined; vi.restoreAllMocks(); vi.unstubAllGlobals() })
const gate = () => document.querySelector('[data-testid="colony-gate"]')!
const engine = () => (document.querySelector('[data-testid="colony-field"]') as (HTMLElement & { __colony?: ColonyEngine }) | null)?.__colony

it('lets whoever went into the gate out again each time the question cannot be shown, and tries to show it anew', async () => {
  const Native = globalThis.MutationObserver
  vi.stubGlobal('MutationObserver', class extends Native { constructor(callback: MutationCallback) { super(callback); markRaw(this) } })
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(function (this: HTMLElement) { return this.classList.contains('cc') ? 800 : 0 })
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    return (this.hasAttribute('data-gate-mouth') ? { left: 700, top: 460, width: 100, height: 40, bottom: 500 } : { left: 0, top: 0, width: 800, height: 500, bottom: 500 }) as DOMRect
  })
  const card = (id: string) => ({ id, name: id, kind: 'project', lanlan_name: 'Lan', runtime: 'builtin', workdir: 'D:/x', preset: 'boss', avatar: 'boss', label: '', description: '', title: '', duty: '', duty_by: '', doing: '', state: 'idle', leader: true, parent: null, model: 'm', commission: null })
  api.getBoard.mockResolvedValue({ revision: 'r1', projects: [{ name: 'Blog', description: '', workdir: 'D:/x', archived: false, done_today: 0, members: [card('lead')] }], loose: [] })
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(FamiliarColony)
  app.config.warnHandler = () => {}
  app.config.errorHandler = () => {}
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power: words, common: { cancel: 'Cancel' } } } }))
  app.component('ElButton', { template: '<button><slot /></button>' })
  app.mount(container)
  cleanup = () => { app.unmount(); container.remove() }
  await vi.waitFor(() => expect(engine()?.debug().cats).toHaveLength(1), { timeout: 3000 })
  const move = (type: string, x: number, y: number, on: EventTarget = window) => on.dispatchEvent(Object.assign(new MouseEvent(type, { bubbles: true, clientX: x, clientY: y, button: 0 }), { pointerId: 1 }))
  for (const time of [1, 2]) {
    await vi.waitFor(() => expect(engine()!.debug().cats[0]).toMatchObject({ body: false, attached: true }), { timeout: 4000 })
    const hand = 480 - engine()!.debug().cats[0]!.size * 0.35
    move('pointerdown', 300, 300, document.querySelector('[data-cat="lead"]')!)
    move('pointermove', 320, 310)
    move('pointermove', 750, hand)
    await nextTick()
    expect(gate().classList.contains('is-over')).toBe(true)
    move('pointerup', 750, hand)
    await vi.waitFor(() => expect(gone.tried).toBe(time), { timeout: 3000 })
    await vi.waitFor(() => expect(gate().classList.contains('on')).toBe(false), { timeout: 3000 })
    expect(document.querySelector('[data-cat="lead"]')!.classList.contains('is-inside')).toBe(false)
  }
})
