// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, markRaw, nextTick, reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import words from '@/i18n/power/en-US'
import CommissionDetail from './CommissionDetail.vue'

vi.mock('dompurify', () => ({ default: { sanitize: (value: string) => value } }))
vi.mock('marked', () => ({ marked: { parse: (value: string) => `<p>${value}</p>` } }))

const api = vi.hoisted(() => ({
  getCommissionDetail: vi.fn(),
  getCommissionEvents: vi.fn(),
  getCommissionDiff: vi.fn(),
  getCommissionFileDiff: vi.fn(),
  getCommissionPlan: vi.fn(),
  getCommissionArtifacts: vi.fn(),
  getCommissionArtifactContentUrl: vi.fn((cid: string, aid: string) => `/console/commissions/${cid}/artifacts/${aid}/content`),
  tellCommission: vi.fn(),
  redirectCommission: vi.fn(),
  askEphemeralCommission: vi.fn(),
  answerCommission: vi.fn(),
  stopCommission: vi.fn(),
  consoleErrorCode: (error: unknown) => (error as { code?: string })?.code ?? null,
}))
vi.mock('@/api/console', () => api)

const routeState = reactive<{ params: Record<string, string>; query: Record<string, string | undefined> }>({
  params: { id: 'c_101' },
  query: {},
})
const push = vi.fn()
const replace = vi.fn(async (location: { query?: Record<string, string | undefined> }) => {
  routeState.query = { ...(location.query ?? {}) }
})
vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ push, replace }),
}))

const NativeMutationObserver = globalThis.MutationObserver
let cleanup: (() => void) | undefined

async function flush() {
  for (let i = 0; i < 8; i++) {
    await Promise.resolve()
    await nextTick()
  }
}

async function mountDetail() {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp({ render: () => h(CommissionDetail) })
  app.use(ElementPlus)
  app.use(createI18n({
    legacy: false,
    locale: 'en-US',
    messages: { 'en-US': { power: words } },
  }))
  app.mount(container)
  cleanup = () => {
    app.unmount()
    container.remove()
  }
  await flush()
  return container
}

const byTest = (id: string) => document.querySelector(`[data-testid="${id}"]`) as HTMLElement | null

beforeEach(() => {
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) {
      super(callback)
      markRaw(this)
    }
  })
  vi.resetAllMocks()
  routeState.params = { id: 'c_101' }
  routeState.query = {}

  api.getCommissionDetail.mockResolvedValue({
    id: 'c_101',
    status: 'done',
    title: 'Fix login validation',
    dispatch_text: 'Please fix login validation and add tests.',
    full_result: 'Full report body with all details',
    full_result_truncated: true,
    session_id: 'sess_01',
    project: 'my-web-app',
    familiar: { session_id: 'sess_01', preset: 'coder', title: 'Coder', level: 4, leveled: false, reached: null },
    usage: { requests: 3, input: 1000, cache_read: 200, cache_write: 0, output: 300 },
    has_plan: true,
    has_diff: true,
    landed_files: ['src/auth.py'],
    artifact_count: 2,
    created_at: 1700000000,
    started_at: 1700000005,
    ended_at: 1700000065,
  })
  api.getCommissionEvents.mockResolvedValue({
    items: [{ seq: 1, kind: 'tool_call', ts: 1700000010, payload: { tool: 'pytest', summary: 'Ran auth tests' } }],
    next_after: 1,
    has_more: true,
  })
  api.getCommissionDiff.mockResolvedValue({
    available: true,
    files: [
      { path: 'src/auth.py', status: 'M', additions: 4, deletions: 1, binary: false, size_bytes: 256 },
      { path: 'assets/logo.png', status: 'A', binary: true, size_bytes: 4096 },
    ],
    truncated: false,
  })
  api.getCommissionFileDiff.mockResolvedValue({
    path: 'src/auth.py',
    patch: '@@ -1,2 +1,3 @@\n-old\n+new',
    truncated: false,
  })
  api.getCommissionPlan.mockResolvedValue({
    available: true,
    content: '# Plan\n1. Update validator',
    truncated: false,
    approved_at: 1700000008,
  })
  api.getCommissionArtifacts.mockResolvedValue({
    items: [
      { artifact_id: 'a1', name: 'chart.png', mime: 'image/png', size_bytes: 2048, caption: 'Comparison', exists: true },
      { artifact_id: 'a2', name: 'vector.svg', mime: 'image/svg+xml', size_bytes: 512, exists: true },
      { artifact_id: 'a3', name: 'expired.png', mime: 'image/png', size_bytes: 1024, exists: false },
    ],
  })
})

afterEach(() => {
  cleanup?.()
  cleanup = undefined
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
})

describe('CommissionDetail', () => {
  it('renders overview, trace, diff, plan, and artifacts tabs cleanly', async () => {
    await mountDetail()

    expect(api.getCommissionDetail).toHaveBeenCalledWith('c_101')
    expect(byTest('commission-detail-title')?.textContent).toBe('Fix login validation')
    expect(byTest('overview-truncated')).toBeTruthy()
    expect(byTest('overview-result-markdown')?.textContent).toContain('Full report body')

    // Trace tab
    byTest('commission-tab-trace')!.click()
    await flush()
    expect(api.getCommissionEvents).toHaveBeenCalledWith('c_101', {})
    expect(byTest('trace-list')?.textContent).toContain('Ran auth tests')
    expect(byTest('trace-load-more')).toBeTruthy()

    // Diff tab
    byTest('commission-tab-diff')!.click()
    await flush()
    expect(api.getCommissionDiff).toHaveBeenCalledWith('c_101')
    expect(api.getCommissionFileDiff).toHaveBeenCalledWith('c_101', 'src/auth.py')
    expect(byTest('diff-patch-lines')?.textContent).toContain('+new')

    // Binary file shows notice instead of fetching patch
    const binBtn = document.querySelector('[data-diff-file="assets/logo.png"]') as HTMLButtonElement
    binBtn.click()
    await flush()
    expect(byTest('diff-binary-note')).toBeTruthy()

    // Plan tab
    byTest('commission-tab-plan')!.click()
    await flush()
    expect(api.getCommissionPlan).toHaveBeenCalledWith('c_101')
    expect(byTest('plan-markdown')?.textContent).toContain('Update validator')

    // Artifacts tab: png renders inline, svg does not render as <img>, missing shows gentle message
    byTest('commission-tab-artifacts')!.click()
    await flush()
    expect(api.getCommissionArtifacts).toHaveBeenCalledWith('c_101')
    const pngImg = document.querySelector('[data-artifact-id="a1"] img')
    expect(pngImg?.getAttribute('src')).toBe('/console/commissions/c_101/artifacts/a1/content')
    expect(document.querySelector('[data-artifact-id="a2"] img')).toBeNull()
    expect(document.querySelector('[data-artifact-id="a3"] [data-testid="artifact-missing"]')).toBeTruthy()
  })

  it('reloads cleanly when deep link updates route params and tab query', async () => {
    await mountDetail()
    routeState.params = { id: 'c_202' }
    routeState.query = { tab: 'plan' }
    await flush()

    expect(api.getCommissionDetail).toHaveBeenCalledWith('c_202')
    expect(api.getCommissionPlan).toHaveBeenCalledWith('c_202')
  })

  it('handles PR1 object landed_files, tokens_* usage breakdown, and PR1 diff unavailable reason enums', async () => {
    api.getCommissionDetail.mockResolvedValue({
      id: 'c_pr1',
      status: 'done',
      title: 'PR1 payload alignment',
      full_result: 'Synced backend fields.',
      full_result_truncated: false,
      session_id: 'sess_pr1',
      project: 'demo',
      familiar: { session_id: 'sess_pr1', preset: 'coder', title: 'Coder', level: 2, leveled: false, reached: null },
      usage: {
        requests: 4,
        tokens: 2400,
        tokens_in: 1200,
        tokens_out: 400,
        tokens_cache_read: 600,
        tokens_cache_write: 200,
        allowed: 10000,
      },
      has_plan: false,
      has_diff: true,
      landed_files: [
        { path: 'src/a.py', status: 'M', added: 10, deleted: 2 },
        { path: 'src/b.py', status: 'A', added: 5, deleted: null },
      ],
      artifact_count: 0,
      created_at: 1700000000,
      started_at: 1700000005,
      ended_at: 1700000025,
    })
    api.getCommissionDiff.mockResolvedValueOnce({
      available: false,
      reason: 'expired_or_removed',
      files: [],
      truncated: false,
    })

    routeState.params = { id: 'c_pr1' }
    routeState.query = {}
    await mountDetail()

    // 1. Object landed_files renders path strings, never "[object Object]"
    const overviewFiles = byTest('overview-landed-files')?.textContent || ''
    expect(overviewFiles).toContain('src/a.py')
    expect(overviewFiles).toContain('src/b.py')
    expect(overviewFiles).not.toContain('[object Object]')

    // 2. tokens_in / tokens_out / tokens_cache_read / tokens_cache_write renders full usage breakdown
    const usageText = byTest('commission-detail-usage')?.textContent || ''
    expect(usageText).toContain('4')
    expect(usageText).toContain('input 2k')
    expect(usageText).toContain('600')
    expect(usageText).toContain('output 400')

    // 3a. diff reason 'expired_or_removed' maps to reasonExpired and lists object landed_files cleanly
    byTest('commission-tab-diff')!.click()
    await flush()
    const expiredBox = byTest('diff-unavailable')?.textContent || ''
    expect(expiredBox).toContain(words.commissions.detail.diff.reasonExpired)
    const fallbackFiles = byTest('diff-unavailable-landed-files')?.textContent || ''
    expect(fallbackFiles).toContain('src/a.py')
    expect(fallbackFiles).toContain('src/b.py')
    expect(fallbackFiles).not.toContain('[object Object]')

    // 3b. diff reason 'no_worktree_baseline' maps to reasonNoWorktree
    api.getCommissionDiff.mockResolvedValueOnce({
      available: false,
      reason: 'no_worktree_baseline',
      files: [],
      truncated: false,
    })
    byTest('commission-detail-refresh')!.click()
    await flush()
    expect(byTest('diff-unavailable')?.textContent).toContain(words.commissions.detail.diff.reasonNoWorktree)
  })

  it('supports ARIA tab keyboard navigation, hunk-aware diff lines, clipboard guard, diff/artifact refresh, and act refresh errors', async () => {
    api.getCommissionDetail.mockResolvedValue({
      id: 'c_ux',
      status: 'working',
      route: 'task_agent',
      title: 'UX checks',
      full_result: 'Result text',
      full_result_truncated: false,
      session_id: 'sess_ux',
      project: 'demo',
      familiar: { session_id: 'sess_ux', preset: 'coder', title: 'Coder', level: 1, leveled: false, reached: null },
      usage: { requests: 1, tokens: 100, tokens_in: 60, tokens_out: 40 },
      has_plan: false,
      has_diff: true,
      landed_files: [{ path: 'src/counter.ts' }],
      artifact_count: 1,
      created_at: 1700000000,
      started_at: 1700000005,
    })
    api.getCommissionDiff
      .mockResolvedValueOnce({
        available: true,
        files: [{ path: 'src/counter.ts', status: 'M', additions: 1, deletions: 1, binary: false, size_bytes: 120 }],
        truncated: false,
      })
      .mockResolvedValueOnce({
        available: true,
        files: [{ path: 'src/counter.ts', status: 'M', additions: 2, deletions: 0, binary: false, size_bytes: 140 }],
        truncated: false,
      })
    api.getCommissionFileDiff
      .mockResolvedValueOnce({
        path: 'src/counter.ts',
        patch: '--- a/src/counter.ts\n+++ b/src/counter.ts\n@@ -1,2 +1,2 @@\n---i;\n+++i;',
        truncated: false,
      })
      .mockResolvedValueOnce({
        path: 'src/counter.ts',
        patch: '@@ -1,1 +1,2 @@\n+updated line',
        truncated: false,
      })
    api.getCommissionArtifacts.mockResolvedValue({
      items: [{ artifact_id: 'a1', name: 'shot.png', mime: 'image/png', size_bytes: 100, exists: true }],
    })
    api.stopCommission.mockResolvedValue({ ok: true })

    routeState.params = { id: 'c_ux' }
    routeState.query = {}
    await mountDetail()

    // 1. ARIA linkage for all 5 tabs (all aria-controls targets exist in DOM) + roving tabindex + ArrowRight navigation
    const allTabs = Array.from(document.querySelectorAll('[role="tab"]')) as HTMLButtonElement[]
    expect(allTabs).toHaveLength(5)
    for (const tabEl of allTabs) {
      const controlsId = tabEl.getAttribute('aria-controls') || ''
      const controlledPanel = document.getElementById(controlsId)
      expect(controlledPanel).toBeTruthy()
      expect(controlledPanel?.getAttribute('role')).toBe('tabpanel')
      expect(controlledPanel?.getAttribute('aria-labelledby')).toBe(tabEl.id)
      const isSelected = tabEl.getAttribute('aria-selected') === 'true'
      expect(controlledPanel?.hidden).toBe(!isSelected)
    }
    const overviewTab = byTest('commission-tab-overview') as HTMLButtonElement
    const traceTab = byTest('commission-tab-trace') as HTMLButtonElement
    expect(overviewTab.getAttribute('tabindex')).toBe('0')
    expect(traceTab.getAttribute('tabindex')).toBe('-1')

    overviewTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    await flush()
    expect(routeState.query.tab).toBe('trace')
    expect(document.getElementById('commission-panel-trace')?.hidden).toBe(false)
    expect(document.getElementById('commission-panel-overview')?.hidden).toBe(true)

    // 2. Clipboard unavailable does NOT show "Copied"
    byTest('commission-tab-overview')!.click()
    await flush()
    const origClipboard = navigator.clipboard
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined })
    const copyBtn = byTest('overview-copy-result') as HTMLButtonElement
    copyBtn.click()
    await flush()
    expect(copyBtn.textContent?.trim()).toBe(words.commissions.detail.overview.copy)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: origClipboard })

    // 3. Hunk-aware diff parsing + refresh re-fetches selected file patch
    byTest('commission-tab-diff')!.click()
    await flush()
    const diffLines = Array.from(document.querySelectorAll('.diff-line'))
    const metaLines = diffLines.filter((el) => el.classList.contains('is-meta')).map((el) => el.textContent)
    const addLines = diffLines.filter((el) => el.classList.contains('is-add')).map((el) => el.textContent)
    const delLines = diffLines.filter((el) => el.classList.contains('is-del')).map((el) => el.textContent)
    expect(metaLines).toEqual(['--- a/src/counter.ts', '+++ b/src/counter.ts'])
    expect(delLines).toEqual(['---i;'])
    expect(addLines).toEqual(['+++i;'])

    byTest('commission-detail-refresh')!.click()
    await flush()
    expect(api.getCommissionFileDiff).toHaveBeenCalledTimes(2)
    expect(byTest('diff-patch-lines')?.textContent).toContain('+updated line')

    // 4. Refreshing artifacts clears brokenArtifacts to allow retrying image preview
    byTest('commission-tab-artifacts')!.click()
    await flush()
    const imgBefore = document.querySelector('[data-artifact-id="a1"] img') as HTMLImageElement
    expect(imgBefore).toBeTruthy()
    imgBefore.dispatchEvent(new Event('error'))
    await flush()
    expect(document.querySelector('[data-artifact-id="a1"] img')).toBeNull()
    byTest('commission-detail-refresh')!.click()
    await flush()
    expect(document.querySelector('[data-artifact-id="a1"] img')).toBeTruthy()

    // 5. Stop succeeds while subsequent loadDetail fails: preserves refresh error and offers retry-refresh button
    api.getCommissionDetail.mockRejectedValueOnce(new Error('network timeout'))
    byTest('commission-detail-stop')!.click()
    await flush()
    expect(api.stopCommission).toHaveBeenCalledTimes(1)
    expect(byTest('commission-detail-error')).toBeTruthy()
    expect(byTest('commission-detail-retry-refresh')).toBeTruthy()
    byTest('commission-detail-retry-refresh')!.click()
    await flush()
    expect(api.stopCommission).toHaveBeenCalledTimes(1)
  })

  it('ignores stale in-flight tab responses and async actions after switching commissions', async () => {
    let resolvePlanA!: (value: unknown) => void
    let resolveSideAskA!: (value: unknown) => void
    const planAPromise = new Promise((resolve) => { resolvePlanA = resolve })
    const sideAskAPromise = new Promise((resolve) => { resolveSideAskA = resolve })

    api.getCommissionDetail.mockImplementation(async (id: string) => ({
      id,
      status: 'working',
      route: 'task_agent',
      title: `Commission ${id}`,
      full_result: `Result ${id}`,
      full_result_truncated: false,
      session_id: `sess_${id}`,
      project: 'demo',
      familiar: { session_id: `sess_${id}`, preset: 'coder', title: 'Coder', level: 1, leveled: false, reached: null },
      usage: { requests: 1, tokens: 50, tokens_in: 30, tokens_out: 20 },
      has_plan: true,
      has_diff: false,
      landed_files: [],
      artifact_count: 0,
      created_at: 1700000000,
      started_at: 1700000005,
    }))
    api.getCommissionPlan.mockImplementation((id: string) => (
      id === 'c_A'
        ? planAPromise
        : Promise.resolve({ available: true, content: 'Plan for B', truncated: false, approved_at: null })
    ))
    api.askEphemeralCommission.mockImplementation(() => sideAskAPromise)

    routeState.params = { id: 'c_A' }
    routeState.query = { tab: 'plan' }
    await mountDetail()

    // Trigger side-ask on commission A while plan A is still pending
    const inputEl = (
      document.querySelector('input[data-testid="commission-detail-say"]')
      ?? document.querySelector('[data-testid="commission-detail-say"] input')
    ) as HTMLInputElement
    expect(inputEl).toBeTruthy()
    inputEl.value = 'Quick question for A'
    inputEl.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    byTest('commission-detail-side-ask')!.click()
    await flush()

    // Switch to commission B before A's plan or side-ask resolves
    routeState.params = { id: 'c_B' }
    routeState.query = { tab: 'overview' }
    await flush()
    expect(byTest('commission-detail-title')?.textContent).toBe('Commission c_B')
    const detailCallsBeforeStaleResolve = api.getCommissionDetail.mock.calls.length

    // Now resolve A's stale plan and stale side-ask
    resolvePlanA({ available: true, content: 'STALE PLAN A', truncated: false, approved_at: null })
    resolveSideAskA({ answer: 'STALE ANSWER FROM A' })
    await flush()

    // B must NOT show A's sideAnswer, must NOT trigger extra loadDetail for A, and switching to B's plan tab loads B's plan (not A's)
    expect(byTest('commission-detail-side-answer')).toBeNull()
    expect(api.getCommissionDetail.mock.calls.length).toBe(detailCallsBeforeStaleResolve)

    byTest('commission-tab-plan')!.click()
    await flush()
    expect(byTest('plan-markdown')?.textContent).toContain('Plan for B')
    expect(byTest('plan-markdown')?.textContent).not.toContain('STALE PLAN A')
  })
})
