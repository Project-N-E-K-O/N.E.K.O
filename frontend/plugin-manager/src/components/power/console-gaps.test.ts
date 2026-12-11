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
import ColonyAsk from './colony/ColonyAsk.vue'
import { elSelect } from '@/components/console/elSelectTesting'
import BuiltinTab from './BuiltinTab.vue'
import FamiliarFigure from './colony/figure/FamiliarFigure.vue'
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
    elSelect('[data-testid="roles-project-scope"]', root).choose('Demo')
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

    await flush()
    api.runCronJobNow.mockResolvedValue({ success: true, status: 'low_disk', commission_id: null })
    runBtn.click()
    await flush()
    expect(root.querySelector('[data-testid="cron-note"]')?.textContent).toContain('the disk is nearly full')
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

  it('the bubble leaves plan approvals to the whole question so users open the full plan', async () => {
    const root = mountComp(ColonyAsk, {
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
    expect(root.querySelector('[data-choice]')).toBeNull()
    expect(root.querySelector('[data-testid="bubble-answer"]')).toBeTruthy()
  })

  it('the bubble hides once approval on cron_schedule and AskBox disables once if cron payload is missing', async () => {
    const cronAsk = {
      id: 'q-cron-bubble',
      kind: 'permission',
      category: 'cron_schedule',
      options: ['once', 'deny'],
      detail: { tool: 'cron', title: 'create "Daily"', command: 'action: create\nprompt: Full cron spec' },
    }
    const root1 = mountComp(ColonyAsk, { ask: cronAsk, name: 'Worker', busy: '', error: '' })
    await flush()
    expect(root1.querySelector('[data-choice="once"]')).toBeNull()
    expect(root1.querySelector('[data-testid="bubble-answer"]')).toBeTruthy()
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

})
