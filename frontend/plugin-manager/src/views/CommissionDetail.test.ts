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
})
