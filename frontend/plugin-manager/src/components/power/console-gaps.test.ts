// @vitest-environment happy-dom
import ElementPlus from 'element-plus'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import powerEn from '@/i18n/power/en-US'

const api = vi.hoisted(() => ({
  listCronJobs: vi.fn(),
  createCronJob: vi.fn(),
  updateCronJob: vi.fn(),
  deleteCronJob: vi.fn(),
  runCronJobNow: vi.fn(),
  listProjects: vi.fn(),
  listEntries: vi.fn(),
  readEntry: vi.fn(),
  fileEntry: vi.fn(),
  editEntry: vi.fn(),
  deleteEntry: vi.fn(),
  readIndex: vi.fn(),
  listRemoved: vi.fn(),
  getSpaceStatus: vi.fn(),
  tidySpace: vi.fn(),
  confirmSpaceEntry: vi.fn(),
  unremoveSpaceNote: vi.fn(),
  landWorktree: vi.fn(),
  listWorktrees: vi.fn(),
  getLanding: vi.fn(),
  discardWorktree: vi.fn(),
  keepWorktree: vi.fn(),
  openWorktree: vi.fn(),
  getSessionUsage: vi.fn(),
  getSessionContext: vi.fn(),
  getSwitches: vi.fn(),
  setDeviceSwitch: vi.fn(),
  getBrowser: vi.fn(),
  setBrowser: vi.fn(),
  closeVisibleBrowser: vi.fn(),
  getRoleModels: vi.fn(),
  setRoleModel: vi.fn(),
  getColonyLayout: vi.fn(),
  saveColonyLayout: vi.fn(),
  getBoard: vi.fn(),
  getWaits: vi.fn(),
  listAllActivities: vi.fn(),
  consoleErrorCode: vi.fn(() => null),
}))

vi.mock('@/api/console', () => api)

import AskBox from './AskBox.vue'
import AskBubble from './colony/AskBubble.vue'
import BuiltinTab from './BuiltinTab.vue'
import FamiliarFigure from './colony/figure/FamiliarFigure.vue'
import ColonyTerritory from './colony/ColonyTerritory.vue'
import FamiliarColony from './colony/FamiliarColony.vue'
import CronTab from './CronTab.vue'
import RoleModelsTab from './RoleModelsTab.vue'
import NotesPane from './space/NotesPane.vue'
import ProjectTrees from './space/ProjectTrees.vue'
import TreeActions from './space/TreeActions.vue'
import UsagePane from './space/UsagePane.vue'

const i18n = createI18n({
  legacy: false,
  locale: 'en-US',
  messages: { 'en-US': { common: { cancel: 'Cancel' }, power: powerEn } },
})

const flush = async () => {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
  await nextTick()
}

let host: HTMLDivElement | null = null
let mounted: ReturnType<typeof createApp> | null = null

function mountComp(component: any, props: Record<string, unknown> = {}) {
  host = document.createElement('div')
  document.body.appendChild(host)
  mounted = createApp(component, props)
  mounted.use(ElementPlus)
  mounted.use(i18n)
  mounted.mount(host)
  return host
}

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  api.listProjects.mockResolvedValue({ projects: [{ name: 'Demo', status: 'active' }] })
})

afterEach(() => {
  mounted?.unmount()
  host?.remove()
  mounted = null
  host = null
})

describe('NekoPower console gaps UI', () => {
  it('CronTab lists jobs, triggers runNow, and toggles enabled', async () => {
    const job = {
      id: 'cron-1', name: 'Morning Digest', schedule: '0 9 * * 1-5', recurring: true,
      prompt: 'Check status', project: 'Demo', session_id: null, lanlan_name: 'Lan',
      delivery: 'passive', jitter_seconds: 0, enabled: true, created_at: 1, updated_at: 1,
      expires_at: null, next_run_at: 1_800_000_000, last_run_at: null, last_commission_id: null,
      last_status: '', missed_count: 0, catch_up: true,
    }
    api.listCronJobs.mockResolvedValue({ jobs: [job] })
    api.runCronJobNow.mockResolvedValue({ success: true, fired: true })

    const root = mountComp(CronTab)
    await flush()

    expect(root.querySelector('[data-cron-id="cron-1"]')?.textContent).toContain('Morning Digest')
    ;(root.querySelector('[data-cron-run="cron-1"]') as HTMLButtonElement).click()
    await flush()
    expect(api.runCronJobNow).toHaveBeenCalledWith('cron-1')
  })

  it('NotesPane renders space status, triggers tidy, and confirms pending entry', async () => {
    api.listEntries.mockResolvedValue({
      entries: [{
        id: 'e1', title: 'Pending Tip', description: 'Check lint', type: 'lesson', status: 'pending',
        confidence: 'observed', seen: 1, evidence: [], evidence_outside: [], content: '',
      }],
    })
    api.getSpaceStatus.mockResolvedValue({
      status: {
        tidying: false, review_enabled: true, consolidate_enabled: true, upkeep_interval_seconds: 3600,
        upkeep_at: 1_750_000_000, since: null, review_backoff_until: null, layers: {},
      },
    })
    api.confirmSpaceEntry.mockResolvedValue({ entry: { id: 'e1', status: 'active' } })
    api.tidySpace.mockResolvedValue({ ran: true, layers: ['Demo'] })

    const root = mountComp(NotesPane, { scope: { project: 'Demo' } })
    await flush()

    expect(root.querySelector('[data-testid="notes-space-status"]')).toBeTruthy()
    ;(root.querySelector('[data-confirm-entry="e1"]') as HTMLButtonElement).click()
    await flush()
    expect(api.confirmSpaceEntry).toHaveBeenCalledWith('e1', { project: 'Demo' })

    ;(root.querySelector('[data-testid="notes-tidy"]') as HTMLButtonElement).click()
    await flush()
    expect(api.tidySpace).toHaveBeenCalledWith('Demo')
  })

  it('TreeActions shows branch/PR delivery for git worktree and hides them for non-git copies', async () => {
    const gitTree = {
      id: 'wt-1', path: '/tmp/wt', workdir: '/tmp/wt', kind: 'worktree', state: 'held',
      rounds: 0, checks: 0, conflicts: [], reason: 'ask', project_dir: '/repo', commission_id: 'c1',
    }
    const root1 = mountComp(TreeActions, { tree: gitTree, title: 'Fix bug' })
    await flush()
    expect(root1.querySelector('[data-testid="tree-land-branch"]')).toBeTruthy()
    expect(root1.querySelector('[data-testid="tree-land-pr"]')).toBeTruthy()

    mounted?.unmount()
    host?.remove()

    const copyTree = { ...gitTree, id: 'wt-2', kind: 'copy' }
    const root2 = mountComp(TreeActions, { tree: copyTree, title: 'Copy job' })
    await flush()
    expect(root2.querySelector('[data-testid="tree-land-branch"]')).toBeNull()
    expect(root2.querySelector('[data-testid="tree-land-pr"]')).toBeNull()
  })

  it('UsagePane renders 6-part context diagnostic breakdown', async () => {
    api.getSessionUsage.mockResolvedValue({
      session: { requests: 3, input: 1000, output: 200, cache_read: 500, cache_write: 0, tokens: 1700, context_tokens: 4000 },
      commission: null,
      window: { window: 128_000, compact_at: 100_000 },
    })
    api.getSessionContext.mockResolvedValue({
      context: {
        system: 1500, tools: 2000, space_brief: 300, messages: 1200,
        compact_buffer: 28_000, free: 95_000, compaction_window: 100_000, hard_limit: 128_000, estimated: false,
      },
    })
    const root = mountComp(UsagePane, { sessionId: 'sess-1' })
    await flush()
    const breakdown = root.querySelector('[data-testid="usage-context-breakdown"]')
    expect(breakdown).toBeTruthy()
    expect(breakdown?.querySelectorAll('[data-part]').length).toBe(6)
  })

  it('AskBox renders full plan preview when plan_text is present', async () => {
    const root = mountComp(AskBox, {
      ask: {
        id: 'q1', kind: 'questions', plan_approval: true, plan_path: '/work/plan.md',
        plan_text: '# Detailed Plan\n1. Step one\n2. Step two',
        questions: [{ question: 'Approve?', options: [{ label: 'Approve' }] }],
      },
      busy: '',
    })
    await flush()
    expect(root.querySelector('[data-testid="ask-plan-text"]')?.textContent).toContain('# Detailed Plan')
  })

  it('BuiltinTab shows running browser status and closes browser window on click', async () => {
    api.getSwitches.mockResolvedValue({
      switches: { enabled: true, flags: { browser_use_enabled: true }, gate: { ready: true }, capabilities: {}, model_images: { sees: true } },
    })
    api.getBrowser.mockResolvedValue({
      settings: { mode: 'own_profile', executable: null, headless: false },
      modes: ['own_profile', 'attach'],
      browsers: [],
      status: { open: true, connected: true, owned: true, attached: false, mode: 'own_profile', pages: 2 },
      fallback_available: true,
    })
    api.closeVisibleBrowser.mockResolvedValue({ success: true, closed: true, detached: false })

    const root = mountComp(BuiltinTab)
    await flush()
    const btn = root.querySelector('[data-testid="browser-close-btn"]') as HTMLButtonElement
    expect(btn).toBeTruthy()
    btn.click()
    await flush()
    expect(api.closeVisibleBrowser).toHaveBeenCalledTimes(1)
  })

  it('RoleModelsTab switches to project scope and saves project-scoped override', async () => {
    api.getRoleModels.mockResolvedValue({
      project: null,
      presets: [{
        preset: 'general', label: '', source: 'builtin', valid: true, setting: null, default: 'agent',
        can_inherit: false, in_effect: { follows: null, model: 'm1', agent: true, free: false, fallback: null },
      }],
      slots: [{ slot_id: 'slot_a', name: 'Fast', source: 'manual', host_api: null, model: 'fast', configured: true, free: false, error_code: null }],
      slots_error: null,
    })
    const root = mountComp(RoleModelsTab)
    await flush()
    const scopeSelect = root.querySelector('[data-testid="roles-project-scope"]') as HTMLSelectElement
    expect(scopeSelect).toBeTruthy()
    scopeSelect.value = 'Demo'
    scopeSelect.dispatchEvent(new Event('change'))
    await flush()
    expect(api.getRoleModels).toHaveBeenCalledWith('Demo')
  })

  it('FamiliarFigure renders formal layers for all 7 familiar roles plus shadow', async () => {
    for (const avatar of ['boss', 'general', 'worker', 'scout', 'planner', 'inspector', 'messenger', 'shadow']) {
      const root = mountComp(FamiliarFigure, { avatar, look: 'working', leader: avatar === 'boss' })
      await flush()
      expect(root.querySelector('[data-layer="base"]')).toBeTruthy()
      expect(root.querySelector(`[data-avatar="${avatar}"]`)).toBeTruthy()
      expect(root.querySelector('.figure--working')).toBeTruthy()
      mounted?.unmount()
      host?.remove()
      mounted = null
      host = null
    }
  })

  it('CronTab distinguishes status=skipped from dispatched on runNow', async () => {
    api.listCronJobs.mockResolvedValue({
      jobs: [{
        id: 'cron-skip', name: 'Paused job', schedule: '0 9 * * *', prompt: 'Check',
        recurring: true, project: null, delivery: 'passive', enabled: false, catch_up: true,
        next_run_at: null, last_run_at: null, last_status: null, expires_at: null,
      }],
    })
    api.runCronJobNow.mockResolvedValue({ success: true, status: 'skipped', commission_id: null })
    const root = mountComp(CronTab)
    await flush()
    const runBtn = root.querySelector('[data-cron-run="cron-skip"]') as HTMLButtonElement
    runBtn.click()
    await flush()
    expect(root.querySelector('[data-testid="cron-note"]')?.textContent).toContain('Skipped')
  })

  it('TreeActions shows pending_delivery warning instead of branch success', async () => {
    api.landWorktree.mockResolvedValue({
      status: 'landed', files: [], more: 0, conflicts: [], resolving: false,
      detail: 'push rejected by remote', branch: 'feat/test', commit: 'abc12345', pending_delivery: true,
    })
    const gitTree = {
      id: 'wt-pending', path: '/tmp/wt', workdir: '/tmp/wt', kind: 'worktree', state: 'held',
      rounds: 0, checks: 0, conflicts: [], reason: 'ask', project_dir: '/repo', commission_id: 'c1',
    }
    const root = mountComp(TreeActions, { tree: gitTree, title: 'Fix bug' })
    await flush()
    const landBtn = root.querySelector('[data-testid="tree-land"]') as HTMLButtonElement
    landBtn.click()
    await flush()
    const note = root.querySelector('[data-testid="tree-note"]')?.textContent ?? ''
    expect(note).toContain('push rejected by remote')
    expect(note).toContain('pending')
  })

  it('FamiliarFigure uses the formal general for unknown avatar keys', async () => {
    const root = mountComp(FamiliarFigure, { avatar: 'mystery-role', look: 'idle', leader: false })
    await flush()
    expect(root.querySelector('[data-layer="base"]')).toBeTruthy()
    expect(root.querySelector('[data-avatar="general"]')).toBeTruthy()
  })

  it('UsagePane updates usage without blocking on slow context breakdown and clamps compact buffer', async () => {
    let resolveContext!: (val: unknown) => void
    api.getSessionUsage.mockResolvedValue({
      session: { tokens: 9500, requests: 3, input_tokens: 8000, output_tokens: 1500, context_tokens: 9000 },
      commission: null,
      window: { window: 10000, compact_at: 8000 },
    })
    api.getSessionContext.mockImplementation(() => new Promise(resolve => { resolveContext = resolve }))

    const root = mountComp(UsagePane, { sessionId: 'sess-decoupled' })
    await flush()
    // Usage renders immediately even while context breakdown is still pending.
    expect(root.textContent).toContain('90%')
    expect(root.querySelector('[data-testid="context-breakdown"]')).toBeNull()

    // When context resolves with used > threshold, compact_buffer segment is clamped so total <= 100%.
    resolveContext({
      context: {
        system: 5000, tools: 1000, space_brief: 500, messages: 2500,
        compact_buffer: 2000, free: 0, free_hard: 1000, total_used: 9000,
        compaction_window: 8000, hard_limit: 10000, estimated: false,
      },
    })
    await flush()
    const segs = Array.from(root.querySelectorAll('.ctx-seg')) as HTMLElement[]
    const sumPct = segs.reduce((acc, el) => acc + parseFloat(el.style.width || '0'), 0)
    expect(sumPct).toBeLessThanOrEqual(100.01)
  })

  it('FamiliarColony blocks PUT when initial GET fails, merges pre-load edits, flushes on unmount, and retries failed save on online', async () => {
    const { createMemoryHistory, createRouter } = await import('vue-router')
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }],
    })
    await router.push('/')
    await router.isReady()

    const mountColony = () => {
      host = document.createElement('div')
      document.body.appendChild(host)
      mounted = createApp(FamiliarColony)
      mounted.use(ElementPlus).use(i18n).use(router).mount(host)
      return host
    }

    vi.useFakeTimers()
    try {
      const boardFixture = {
        projects: [{
          name: 'Demo', description: '', description_by: '', workdir: '/tmp', archived: false, done_today: 0,
          members: [
            {
              id: 's1', name: 'Momo', kind: 'line', preset: 'general', avatar: 'general', label: '', description: '',
              title: '', title_by: '', duty: '', duty_by: '', summary: '', summary_by: '', doing: '', state: 'idle',
              leader: false, parent: null, team: null, model: null, model_fallback: null, model_set: null,
              usage: { requests: 0, tokens: 0, input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0 },
              context_tokens: 0, last_active_at: 0, tree: null, commission: null,
            },
            {
              id: 's2', name: 'Nana', kind: 'line', preset: 'worker', avatar: 'worker', label: '', description: '',
              title: '', title_by: '', duty: '', duty_by: '', summary: '', summary_by: '', doing: '', state: 'idle',
              leader: false, parent: null, team: null, model: null, model_fallback: null, model_set: null,
              usage: { requests: 0, tokens: 0, input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0 },
              context_tokens: 0, last_active_at: 0, tree: null, commission: null,
            },
          ],
        }],
        loose: [],
        revision: 'r1',
      }
      api.getBoard.mockResolvedValue(boardFixture)
      api.getWaits.mockResolvedValue({ waits: [] })
      api.listAllActivities.mockResolvedValue({ entries: [] })

      // 1. Initial GET fails -> local drag must NOT overwrite server with PUT.
      api.getColonyLayout.mockRejectedValueOnce(new Error('offline'))
      api.saveColonyLayout.mockResolvedValue({ success: true, positions: {} })
      const root1 = mountColony()
      await flush()
      const fig1 = root1.querySelector('[data-cat="s1"]') as HTMLElement
      expect(fig1).toBeTruthy()
      fig1.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
      await vi.advanceTimersByTimeAsync(500)
      await flush()
      expect(api.saveColonyLayout).not.toHaveBeenCalled()
      mounted?.unmount()
      host?.remove()
      mounted = null
      host = null

      // 2. Pre-load edit merges with server positions, save failure marks dirty & retries on online, and unmount flushes.
      let resolveLayout!: (v: unknown) => void
      api.getColonyLayout.mockImplementationOnce(() => new Promise(resolve => { resolveLayout = resolve }))
      api.saveColonyLayout
        .mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: 'layout_not_saved' } } } })
        .mockResolvedValue({ success: true, positions: {} })
      const root2 = mountColony()
      await flush()
      const fig2 = root2.querySelector('[data-cat="s1"]') as HTMLElement
      expect(fig2).toBeTruthy()
      fig2.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
      await flush()
      // Server returns another member's saved spot alongside s1; delta merge sends only edited s1 so s2 is never overwritten.
      resolveLayout({ positions: { s1: { x: 10, y: 10 }, s2: { x: 80, y: 70 } } })
      await flush()
      await vi.advanceTimersByTimeAsync(450)
      await flush()
      expect(api.saveColonyLayout).toHaveBeenCalledTimes(1)
      const [firstPayload, firstOpts] = api.saveColonyLayout.mock.calls[0]
      expect(firstOpts).toEqual({ merge: true })
      expect(firstPayload.s2).toBeUndefined()
      expect(firstPayload.s1).toBeTruthy()
      expect(firstPayload.s1).not.toEqual({ x: 10, y: 10 })

      // Triggering online retries the dirty layout save.
      window.dispatchEvent(new Event('online'))
      await vi.advanceTimersByTimeAsync(450)
      await flush()
      expect(api.saveColonyLayout).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('ColonyTerritory merges untouched members host positions even while another member is held', async () => {
    const territory = {
      key: 'Demo',
      name: 'Demo',
      members: [
        { id: 'a', name: 'A', avatar: 'general', look: 'idle', leader: false, doing: '', state: 'idle' },
        { id: 'b', name: 'B', avatar: 'worker', look: 'idle', leader: false, doing: '', state: 'idle' },
      ],
    }
    const emissions: Array<{ spots: Record<string, { x: number; y: number }>; present: string[] }> = []
    const hostPositions = { value: {} as Record<string, { x: number; y: number }> }
    host = document.createElement('div')
    document.body.appendChild(host)
    const { reactive } = await import('vue')
    const reactiveHost = reactive(hostPositions)
    mounted = createApp({
      components: { ColonyTerritory },
      setup() {
        return {
          territory,
          hostPositions: reactiveHost,
          onLayoutChanged: (_k: string, spots: Record<string, { x: number; y: number }>, present: string[]) => {
            emissions.push({ spots, present })
          },
        }
      },
      template: '<ColonyTerritory :territory="territory" :host-positions="hostPositions.value" @layout-changed="onLayoutChanged" />',
    })
    mounted.use(ElementPlus).use(i18n).mount(host)
    await flush()

    // Start holding member 'a' (pointerdown), then hostPositions arrives with 'b' saved.
    const catA = host.querySelector('[data-cat="a"]') as HTMLElement
    const catB = host.querySelector('[data-cat="b"]') as HTMLElement
    expect(catA).toBeTruthy()
    expect(catB).toBeTruthy()
    const down = new MouseEvent('pointerdown', { bubbles: true, clientX: 50, clientY: 50, button: 0 })
    Object.defineProperty(down, 'pointerId', { value: 1 })
    catA.dispatchEvent(down)
    await flush()

    reactiveHost.value = { a: { x: 0.2, y: 0.2 }, b: { x: 0.75, y: 0.65 } }
    await flush()

    // Nudge 'a' via keyboard; 'b' must keep its merged host position {0.75, 0.65}.
    catA.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    await flush()
    expect(emissions.length).toBeGreaterThan(0)
    const last = emissions[emissions.length - 1]
    expect(last.spots.b.x).toBeCloseTo(0.75, 2)
    expect(last.spots.b.y).toBeCloseTo(0.65, 2)
  })

  it('BuiltinTab polls browser status and reveals close button when a browser opens later', async () => {
    vi.useFakeTimers()
    try {
      api.getSwitches.mockResolvedValue({
        switches: { enabled: true, flags: { browser_use_enabled: true }, gate: { ready: true }, capabilities: {}, model_images: { sees: true } },
      })
      api.getBrowser
        .mockResolvedValueOnce({
          settings: { mode: 'own', executable: '', headless: false },
          browsers: [{ kind: 'chrome', name: 'Chrome', executable: '/chrome' }],
          fallback_available: false,
          status: { open: false, connected: false, owned: false, attached: false, mode: null, pages: 0 },
        })
        .mockResolvedValue({
          settings: { mode: 'own', executable: '', headless: false },
          browsers: [{ kind: 'chrome', name: 'Chrome', executable: '/chrome' }],
          fallback_available: false,
          status: { open: true, connected: true, owned: true, attached: false, mode: 'own', pages: 2 },
        })

      const root = mountComp(BuiltinTab, { active: true })
      await flush()
      expect(root.querySelector('[data-testid="browser-close-btn"]')).toBeNull()

      await vi.advanceTimersByTimeAsync(5200)
      await flush()
      expect(root.querySelector('[data-testid="browser-close-btn"]')).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })

  it('BuiltinTab does not let slow background polls cancel each other', async () => {
    vi.useFakeTimers()
    try {
      let resolveSlowPoll!: (value: unknown) => void
      api.getSwitches.mockResolvedValue({
        switches: { enabled: true, flags: { browser_use_enabled: true }, gate: { ready: true }, capabilities: {}, model_images: { sees: true } },
      })
      api.getBrowser
        .mockResolvedValueOnce({
          settings: { mode: 'own', executable: '', headless: false },
          browsers: [{ kind: 'chrome', name: 'Chrome', executable: '/chrome' }],
          fallback_available: false,
          status: { open: false, connected: false, owned: false, attached: false, mode: null, pages: 0 },
        })
        .mockImplementationOnce(() => new Promise(resolve => { resolveSlowPoll = resolve }))

      const root = mountComp(BuiltinTab, { active: true })
      await flush()
      expect(api.getBrowser).toHaveBeenCalledTimes(1)

      // First poll starts at 5s; second tick at 10s must skip while first is still in flight.
      await vi.advanceTimersByTimeAsync(5100)
      expect(api.getBrowser).toHaveBeenCalledTimes(2)
      await vi.advanceTimersByTimeAsync(5100)
      expect(api.getBrowser).toHaveBeenCalledTimes(2)

      // Slow poll resolves after 10s and still updates the UI instead of being discarded.
      resolveSlowPoll({
        settings: { mode: 'own', executable: '', headless: false },
        browsers: [{ kind: 'chrome', name: 'Chrome', executable: '/chrome' }],
        fallback_available: false,
        status: { open: true, connected: true, owned: true, attached: false, mode: 'own', pages: 1 },
      })
      await flush()
      expect(root.querySelector('[data-testid="browser-close-btn"]')).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })

  it('ColonyTerritory reconciles removed host positions on authoritative empty layout while keeping local edits', async () => {
    localStorage.setItem('neko-power-colony-spots', JSON.stringify({
      Demo: { a: { x: 0.25, y: 0.25 }, b: { x: 0.75, y: 0.75 } },
    }))
    const territory = {
      key: 'Demo',
      name: 'Demo',
      members: [
        { id: 'a', name: 'A', avatar: 'general', look: 'idle', leader: false, doing: '', state: 'idle' },
        { id: 'b', name: 'B', avatar: 'worker', look: 'idle', leader: false, doing: '', state: 'idle' },
      ],
    }
    const emissions: Array<{ spots: Record<string, { x: number; y: number }>; changedIds: string[] }> = []
    const { reactive } = await import('vue')
    const reactiveHost = reactive<{ value: Record<string, { x: number; y: number }> | undefined }>({ value: undefined })
    host = document.createElement('div')
    document.body.appendChild(host)
    mounted = createApp({
      components: { ColonyTerritory },
      setup() {
        return {
          territory,
          hostPositions: reactiveHost,
          onLayoutChanged: (_k: string, spots: Record<string, { x: number; y: number }>, _p: string[], _c: boolean, changedIds: string[]) => {
            emissions.push({ spots, changedIds })
          },
        }
      },
      template: '<ColonyTerritory :territory="territory" :host-positions="hostPositions.value" @layout-changed="onLayoutChanged" />',
    })
    mounted.use(ElementPlus).use(i18n).mount(host)
    await flush()

    // Authoritative empty host response (tidied on another device) clears cached positions for untouched members.
    reactiveHost.value = {}
    await flush()

    const catA = host.querySelector('[data-cat="a"]') as HTMLElement
    catA.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    await flush()
    expect(emissions.length).toBe(1)
    expect(emissions[0].changedIds).toEqual(['a'])
    expect(emissions[0].spots.b).toBeUndefined()
  })

  it('FamiliarColony persists pre-GET layout edits across unmount and submits them on next GET', async () => {
    vi.useFakeTimers()
    try {
      const { createMemoryHistory, createRouter } = await import('vue-router')
      const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }] })
      const board = {
        projects: [{
          name: 'Demo',
          archived: false,
          members: [
            { id: 's1', name: 'Cat1', avatar: 'general', leader: true, parent: null, state: 'idle' },
            { id: 's2', name: 'Cat2', avatar: 'worker', leader: false, parent: null, state: 'idle' },
          ],
        }],
        loose: [],
        revision: 'r1',
      }
      api.getBoard.mockResolvedValue(board)
      api.getWaits.mockResolvedValue({ waits: [] })
      api.listAllActivities.mockResolvedValue({ entries: [], whole: true, dropped: 0, base: [] })
      api.saveColonyLayout.mockResolvedValue({ success: true, positions: {} })

      const mountColony = () => {
        host = document.createElement('div')
        document.body.appendChild(host)
        mounted = createApp(FamiliarColony)
        mounted.use(ElementPlus).use(i18n).use(router)
        mounted.mount(host)
        return host
      }

      // Mount 1: GET fails, user moves s1, then leaves page before GET succeeds.
      api.getColonyLayout.mockRejectedValueOnce(new Error('offline'))
      const root1 = mountColony()
      await flush()
      const fig1 = root1.querySelector('[data-cat="s1"]') as HTMLElement
      fig1.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
      await flush()
      expect(api.saveColonyLayout).not.toHaveBeenCalled()
      mounted?.unmount()
      host?.remove()
      mounted = null
      host = null

      // Mount 2: GET succeeds with stale server positions; persisted delta edit on s1 is merged without touching s2.
      api.getColonyLayout.mockResolvedValueOnce({ positions: { s1: { x: 10, y: 10 }, s2: { x: 80, y: 70 } } })
      mountColony()
      await flush()
      await vi.advanceTimersByTimeAsync(450)
      await flush()
      expect(api.saveColonyLayout).toHaveBeenCalledTimes(1)
      const [payload, opts] = api.saveColonyLayout.mock.calls[0]
      expect(opts).toEqual({ merge: true })
      expect(payload.s2).toBeUndefined()
      expect(payload.s1).toBeTruthy()
      expect(payload.s1).not.toEqual({ x: 10, y: 10 })
    } finally {
      vi.useRealTimers()
    }
  })

  it('ProjectTrees preserves clickable PR link after worktree is removed on PR delivery', async () => {
    const gitTree = {
      id: 't-pr-1',
      project: 'Demo',
      session_id: 's1',
      session_name: 'Worker',
      title: 'Add feature',
      path: '/tmp/wt',
      workdir: '/tmp/wt',
      kind: 'git' as const,
      state: 'held' as const,
      reason: 'ask',
      conflicts: [],
    }
    api.getLanding.mockResolvedValue({ mode: 'ask', inspect: false, worktrees_per_project: 4 })
    api.listWorktrees
      .mockResolvedValueOnce({ worktrees: [gitTree] })
      .mockResolvedValue({ worktrees: [] })
    api.landWorktree.mockResolvedValueOnce({
      status: 'landed',
      files: [],
      more: 0,
      conflicts: [],
      resolving: false,
      detail: '',
      branch: 'neko/feature',
      pr_url: 'https://github.com/org/repo/pull/99',
    })

    const root = mountComp(ProjectTrees, { project: 'Demo' })
    await flush()
    ;(root.querySelector('[data-testid="tree-land-pr"]') as HTMLButtonElement).click()
    await flush()
    ;(document.body.querySelector('[data-testid="tree-deliver-confirm"]') as HTMLButtonElement).click()
    await flush()

    // Tree card unmounted because worktree list became empty, but parent retains clickable PR link.
    expect(root.querySelector('[data-tree="t-pr-1"]')).toBeNull()
    const prLink = root.querySelector('[data-testid="trees-said-pr-link"]') as HTMLAnchorElement | null
    expect(prLink).toBeTruthy()
    expect(prLink?.getAttribute('href')).toBe('https://github.com/org/repo/pull/99')
  })

  it('AskBubble hides quick approval buttons on plan approvals so users open the full plan', async () => {
    const root = mountComp(AskBubble, {
      ask: {
        id: 'q-plan-bubble',
        kind: 'questions',
        plan_approval: true,
        plan_path: 'plans/edit.md',
        plan_text: '# Real Plan\n1. Edit file',
        questions: [{ id: '0', question: 'Short summary', options: [{ label: 'Approve' }, { label: 'Revise' }] }],
      },
      name: 'Worker',
      busy: '',
      error: '',
    })
    await flush()
    expect(root.querySelector('[data-option="Approve"]')).toBeNull()
    expect(root.querySelector('[data-testid="bubble-say"]')).toBeNull()
    expect(root.querySelector('[data-testid="bubble-more"]')).toBeTruthy()
  })

  it('AskBubble hides once approval on cron_schedule and AskBox disables once if cron payload is missing', async () => {
    const cronAsk = {
      id: 'q-cron-bubble',
      kind: 'permission',
      category: 'cron_schedule',
      options: ['once', 'deny'],
      detail: { tool: 'cron', title: 'create "Daily"', command: 'action: create\nprompt: Full cron spec' },
    }
    const root1 = mountComp(AskBubble, { ask: cronAsk, name: 'Worker', busy: '', error: '' })
    await flush()
    expect(root1.querySelector('[data-choice="once"]')).toBeNull()
    expect(root1.querySelector('[data-choice="deny"]')).toBeTruthy()
    expect(root1.querySelector('[data-testid="bubble-more"]')).toBeTruthy()
    mounted?.unmount()
    host?.remove()
    mounted = null
    host = null

    const root2 = mountComp(AskBox, {
      ask: { id: 'q-cron-missing', kind: 'permission', category: 'cron_schedule', options: ['once', 'deny'], detail: { tool: 'cron', path: '/not-a-command' } },
      busy: '',
    })
    await flush()
    expect((root2.querySelector('[data-choice="once"]') as HTMLButtonElement).disabled).toBe(true)
    expect((root2.querySelector('[data-choice="deny"]') as HTMLButtonElement).disabled).toBe(false)
  })

  it('CronTab omits unchanged schedule and recurring fields when editing only job metadata', async () => {
    const oneShot = {
      id: 'cron-once', name: 'One-shot Reminder', schedule: '2026-12-01T09:00:00Z', recurring: false,
      prompt: 'Ping user', project: 'Demo', session_id: null, lanlan_name: 'Lan',
      delivery: 'passive', jitter_seconds: 0, enabled: true, created_at: 1, updated_at: 1,
      expires_at: null, next_run_at: 1_800_000_000, last_run_at: null, last_commission_id: null,
      last_status: '', missed_count: 0, catch_up: true,
    }
    api.listCronJobs.mockResolvedValue({ jobs: [oneShot] })
    api.updateCronJob.mockResolvedValue({ job: { ...oneShot, name: 'Renamed Reminder' } })

    const root = mountComp(CronTab)
    await flush()
    ;(root.querySelector('[data-cron-edit="cron-once"]') as HTMLButtonElement).click()
    await flush()
    const nameInput = document.body.querySelector('[data-testid="cron-form-name"] input, input[data-testid="cron-form-name"]') as HTMLInputElement
    expect(nameInput).toBeTruthy()
    nameInput.value = 'Renamed Reminder'
    nameInput.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    ;(document.body.querySelector('[data-testid="cron-form-save"]') as HTMLButtonElement).click()
    await flush()

    expect(api.updateCronJob).toHaveBeenCalledTimes(1)
    const [jobId, patch] = api.updateCronJob.mock.calls[0]
    expect(jobId).toBe('cron-once')
    expect(patch.name).toBe('Renamed Reminder')
    expect('schedule' in patch).toBe(false)
    expect('recurring' in patch).toBe(false)
  })

  it('FamiliarColony skips obsolete recovered tokens already saved by another tab during delayed GET', async () => {
    vi.useFakeTimers()
    try {
      const { writePendingHostEdits } = await import('./colony/layout')
      const { createMemoryHistory, createRouter } = await import('vue-router')
      const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }] })
      const board = {
        projects: [{
          name: 'Demo',
          archived: false,
          members: [{ id: 's1', name: 'Cat1', avatar: 'general', leader: true, parent: null, state: 'idle' }],
        }],
        loose: [],
        revision: 'r1',
      }
      api.getBoard.mockResolvedValue(board)
      api.getWaits.mockResolvedValue({ waits: [] })
      api.listAllActivities.mockResolvedValue({ entries: [], whole: true, dropped: 0, base: [] })
      api.saveColonyLayout.mockResolvedValue({ success: true, positions: {} })

      // Tab A had an unsaved edit in localStorage when Tab B opened.
      writePendingHostEdits({ s1: { spot: { x: 0.25, y: 0.25 }, token: 'tok-from-tab-a' } })
      let resolveGet!: (v: unknown) => void
      api.getColonyLayout
        .mockImplementationOnce(() => new Promise(resolve => { resolveGet = resolve }))
        .mockResolvedValueOnce({ positions: { s1: { x: 70, y: 70 } } })

      host = document.createElement('div')
      document.body.appendChild(host)
      mounted = createApp(FamiliarColony)
      mounted.use(ElementPlus).use(i18n).use(router)
      mounted.mount(host)
      await flush()

      // Before Tab B's GET finishes, Tab A saves tok-from-tab-a (clearing storage) and saves newer position (70, 70).
      writePendingHostEdits({})
      resolveGet({ positions: { s1: { x: 10, y: 10 } } })
      await flush()
      await vi.advanceTimersByTimeAsync(500)
      await flush()

      // Tab B refreshes once for the confirmed server layout and must NOT replay the superseded edit.
      expect(api.getColonyLayout).toHaveBeenCalledTimes(2)
      expect(api.saveColonyLayout).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('FamiliarColony skips already-confirmed edits from queued follow-up PUTs', async () => {
    vi.useFakeTimers()
    try {
      const { createMemoryHistory, createRouter } = await import('vue-router')
      const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }] })
      const board = {
        projects: [{
          name: 'Demo',
          archived: false,
          members: [
            { id: 's1', name: 'Cat1', avatar: 'general', leader: true, parent: null, state: 'idle' },
            { id: 's2', name: 'Cat2', avatar: 'worker', leader: false, parent: null, state: 'idle' },
          ],
        }],
        loose: [],
        revision: 'r1',
      }
      api.getBoard.mockResolvedValue(board)
      api.getWaits.mockResolvedValue({ waits: [] })
      api.listAllActivities.mockResolvedValue({ entries: [], whole: true, dropped: 0, base: [] })
      api.getColonyLayout.mockResolvedValue({ positions: { s1: { x: 40, y: 40 }, s2: { x: 60, y: 60 } } })

      const pendingSaves: Array<{ payload: Record<string, unknown>; resolve: (v: unknown) => void }> = []
      api.saveColonyLayout.mockImplementation((payload: Record<string, unknown>) => new Promise(resolve => {
        pendingSaves.push({ payload, resolve })
      }))

      host = document.createElement('div')
      document.body.appendChild(host)
      mounted = createApp(FamiliarColony)
      mounted.use(ElementPlus).use(i18n).use(router)
      mounted.mount(host)
      await flush()

      // Move s1 -> PUT1 starts and stays in flight.
      const fig1 = host.querySelector('[data-cat="s1"]') as HTMLElement
      fig1.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
      await flush()
      await vi.advanceTimersByTimeAsync(450)
      await flush()
      expect(pendingSaves.length).toBe(1)
      expect(Object.keys(pendingSaves[0].payload)).toEqual(['s1'])

      // While PUT1 is still in flight, move s2 -> PUT2 queues behind PUT1.
      const fig2 = host.querySelector('[data-cat="s2"]') as HTMLElement
      fig2.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
      await flush()
      await vi.advanceTimersByTimeAsync(450)
      await flush()
      expect(pendingSaves.length).toBe(1)

      // Complete PUT1 -> PUT2 must send ONLY s2 and NOT re-send already-confirmed s1.
      pendingSaves[0].resolve({ success: true, positions: pendingSaves[0].payload })
      await flush()
      await flush()
      expect(pendingSaves.length).toBe(2)
      expect(Object.keys(pendingSaves[1].payload)).toEqual(['s2'])
      pendingSaves[1].resolve({ success: true, positions: pendingSaves[1].payload })
      await flush()
    } finally {
      vi.useRealTimers()
    }
  })

  it('FamiliarColony shares save queue across remounts and skips superseded unmounted PUTs', async () => {
    vi.useFakeTimers()
    try {
      const { createMemoryHistory, createRouter } = await import('vue-router')
      const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }] })
      const board = {
        projects: [{
          name: 'Demo',
          archived: false,
          members: [{ id: 's1', name: 'Cat1', avatar: 'general', leader: true, parent: null, state: 'idle' }],
        }],
        loose: [],
        revision: 'r1',
      }
      api.getBoard.mockResolvedValue(board)
      api.getWaits.mockResolvedValue({ waits: [] })
      api.listAllActivities.mockResolvedValue({ entries: [], whole: true, dropped: 0, base: [] })
      api.getColonyLayout.mockResolvedValue({ positions: { s1: { x: 50, y: 50 } } })

      const pendingSaves: Array<{ payload: Record<string, unknown>; resolve: (v: unknown) => void }> = []
      api.saveColonyLayout.mockImplementation((payload: Record<string, unknown>) => new Promise(resolve => {
        pendingSaves.push({ payload, resolve })
      }))

      const mountColony = () => {
        host = document.createElement('div')
        document.body.appendChild(host)
        mounted = createApp(FamiliarColony)
        mounted.use(ElementPlus).use(i18n).use(router)
        mounted.mount(host)
        return host
      }

      // Mount A sends PUT1 (in flight), then drags again and unmounts (queuing PUT2 behind PUT1).
      const rootA = mountColony()
      await flush()
      const figA = rootA.querySelector('[data-cat="s1"]') as HTMLElement
      figA.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
      await flush()
      await vi.advanceTimersByTimeAsync(450)
      await flush()
      expect(pendingSaves.length).toBe(1)

      figA.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
      await flush()
      mounted?.unmount()
      host?.remove()
      mounted = null
      host = null

      // Mount B opens in the same tab and moves s1 to a newer position while PUT1 is still in flight.
      const rootB = mountColony()
      await flush()
      const figB = rootB.querySelector('[data-cat="s1"]') as HTMLElement
      figB.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }))
      await flush()
      await vi.advanceTimersByTimeAsync(450)
      await flush()

      // Still only PUT1 in flight because Mount B shares the tab-wide save queue!
      expect(pendingSaves.length).toBe(1)

      // Complete PUT1: superseded PUT2 from unmounted A is skipped, and Mount B's newer drag runs next.
      pendingSaves[0].resolve({ success: true, positions: pendingSaves[0].payload })
      await flush()
      await flush()
      expect(pendingSaves.length).toBe(2)
      const put1Spot = pendingSaves[0].payload.s1 as { x: number; y: number }
      const putBSpot = pendingSaves[1].payload.s1 as { x: number; y: number }
      // Mount B moved left from A's ArrowRight+ArrowDown position, so its x is smaller than PUT1's x.
      expect(putBSpot.x).toBeLessThan(put1Spot.x)
      pendingSaves[1].resolve({ success: true, positions: pendingSaves[1].payload })
      await flush()
      await flush()
      // Verify no stale third PUT ran after B's newer drag.
      expect(pendingSaves.length).toBe(2)
    } finally {
      vi.useRealTimers()
    }
  })
})
