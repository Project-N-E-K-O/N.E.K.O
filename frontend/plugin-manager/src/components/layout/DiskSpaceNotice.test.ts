// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, markRaw, nextTick, type App } from 'vue'
import { createI18n } from 'vue-i18n'
import type { DiskSpace, LowDisk } from '@/api/console'
import { announceDiskSpaceChanged } from '@/composables/diskSpaceSignal'
import { powerEnabled } from '@/composables/usePowerState'
import DiskSpaceNotice from './DiskSpaceNotice.vue'

/** The notice that a disk is nearly full: how bad it is, for whom, and where to clean up. */

const api = vi.hoisted(() => ({ getDiskSpace: vi.fn() }))
vi.mock('@/api/console', () => api)
const push = vi.hoisted(() => vi.fn())
const replace = vi.hoisted(() => vi.fn())
const at = vi.hoisted(() => ({ value: { path: '/familiars', hash: '' } }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push, replace, currentRoute: at }) }))

const GIB = 1024 ** 3
const NativeMutationObserver = globalThis.MutationObserver
let app: App | undefined
async function flush() { for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick() } }

async function mount(locale = 'zh-CN') {
  const container = document.createElement('div')
  document.body.append(container)
  app = createApp({ render: () => h(DiskSpaceNotice) })
  app.use(createI18n({ legacy: false, locale, messages: {} }))
  app.component('ElButton', { template: '<button type="button"><slot /></button>' })
  app.mount(container)
  await flush()
}
const notice = () => document.querySelector('[data-testid="disk-notice"]') as HTMLElement | null
const cleanButton = () => document.querySelector('[data-testid="disk-notice-clean"]') as HTMLElement | null
const disk = (over: Partial<LowDisk>): LowDisk => ({ disk: 'C:', free: 4.2 * GIB, level: 'low', data: true, projects: [], ...over })
const space = (...disks: LowDisk[]): DiskSpace => ({
  level: disks[0]?.level ?? 'ok', low_bytes: 5 * GIB, block_bytes: 3 * GIB, disks,
})

beforeEach(() => {
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) { super(callback); markRaw(this) }
  })
  vi.clearAllMocks()
  vi.useFakeTimers()
  powerEnabled.value = true
  at.value = { path: '/familiars', hash: '' }
})
afterEach(() => {
  app?.unmount()
  app = undefined
  document.body.innerHTML = ''
  powerEnabled.value = null
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('the notice that a disk is nearly full', () => {
  it('leads to the storage settings from that very address too, scrolled away from them', async () => {
    api.getDiskSpace.mockResolvedValue(space(disk({})))
    at.value = { path: '/settings', hash: '#storage' }
    await mount()
    cleanButton()?.click()
    await flush()
    expect(push).not.toHaveBeenCalled()
    expect(replace.mock.calls).toEqual([[{ path: '/settings' }], [{ path: '/settings', hash: '#storage' }]])
  })

  it('shows nothing while there is room', async () => {
    api.getDiskSpace.mockResolvedValue(space())
    await mount()
    expect(api.getDiskSpace).toHaveBeenCalledTimes(1)
    expect(notice()).toBeNull()
  })

  it('warns while there is little room, and leads to the storage settings', async () => {
    api.getDiskSpace.mockResolvedValue(space(disk({})))
    await mount()
    expect(notice()?.dataset.level).toBe('low')
    expect(notice()?.getAttribute('role')).toBe('status')
    expect(notice()?.querySelector('.nk-accent-card--warn')).not.toBeNull()
    expect(notice()?.textContent).toContain('磁盘 C: 只剩 4.2 GB')
    expect(notice()?.textContent).toContain('少于 3 GB 时，喵能力就不接新任务了')
    cleanButton()!.click()
    expect(push).toHaveBeenCalledWith({ path: '/settings', hash: '#storage' })
  })

  it('says that new tasks are turned down once there is too little', async () => {
    api.getDiskSpace.mockResolvedValue(space(disk({ level: 'blocked', free: 2.99 * GIB })))
    await mount()
    expect(notice()?.dataset.level).toBe('blocked')
    expect(notice()?.getAttribute('role')).toBe('alert')
    expect(notice()?.querySelector('.nk-accent-card--danger')).not.toBeNull()
    // Rounded down: "3.0 GB left" would read as enough.
    expect(notice()?.textContent).toContain('只剩 2.9 GB')
    expect(notice()?.textContent).toContain('喵能力先不接新任务')
  })

  it('says it of the projects on a disk of their own, where cleaning up here does not help', async () => {
    api.getDiskSpace.mockResolvedValue(space(disk({ disk: 'D:', level: 'blocked', free: GIB, data: false, projects: ['shop'] })))
    await mount()
    expect(notice()?.textContent).toContain('磁盘 D: 只剩 1.0 GB')
    expect(notice()?.textContent).toContain('这个盘上的项目先不接新任务')
    expect(cleanButton()).toBeNull()
  })

  it('shows the disk that matters most', async () => {
    const project = disk({ disk: 'D:', level: 'blocked', free: GIB, data: false })
    api.getDiskSpace.mockResolvedValue(space(project, disk({ level: 'blocked', free: 2 * GIB })))
    await mount()
    expect(notice()?.textContent).toContain('C:')
    api.getDiskSpace.mockResolvedValue(space(project, disk({ level: 'low' })))
    announceDiskSpaceChanged()
    await flush()
    expect(notice()?.textContent).toContain('D:')
  })

  it('asks for nothing and shows nothing while NekoPower is off', async () => {
    powerEnabled.value = false
    api.getDiskSpace.mockResolvedValue(space(disk({})))
    await mount()
    await vi.advanceTimersByTimeAsync(180_000)
    expect(api.getDiskSpace).not.toHaveBeenCalled()
    powerEnabled.value = true
    await flush()
    expect(notice()).not.toBeNull()
  })

  it('reads the disks again by itself, and keeps what it showed when that fails', async () => {
    api.getDiskSpace.mockResolvedValue(space(disk({})))
    await mount()
    api.getDiskSpace.mockRejectedValue(new Error('gone'))
    await vi.advanceTimersByTimeAsync(60_000)
    await flush()
    expect(api.getDiskSpace).toHaveBeenCalledTimes(2)
    expect(notice()).not.toBeNull()
  })

  it.each(['en-US', 'zh-TW', 'ja', 'ko', 'ru', 'es', 'pt'])('has its words in %s', async (locale) => {
    api.getDiskSpace.mockResolvedValue(space(disk({ level: 'blocked', free: 2 * GIB })))
    await mount(locale)
    const text = notice()!.textContent!
    expect(text).toContain('C:')
    expect(text).toContain('2.0 GB')
    expect(text).toContain('3 GB')
    expect(text).not.toContain('disk.')
    expect(text).not.toContain('磁盘')
  })
})
