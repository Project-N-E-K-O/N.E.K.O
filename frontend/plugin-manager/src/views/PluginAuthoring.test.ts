// @vitest-environment happy-dom
import { pythonPackagesSnapshot, pythonRequirement } from '@/test/fixtures/pythonPackages'
import pythonPackagesEnUs from '@/i18n/python-packages/en-US'
import pythonPackagesZhCn from '@/i18n/python-packages/zh-CN'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, markRaw, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus, { ElMessage } from 'element-plus'
import PluginAuthoring from './PluginAuthoring.vue'
import authoringEnUs from '@/i18n/authoring/en-US'
import authoringZhCn from '@/i18n/authoring/zh-CN'
import authoringZhTw from '@/i18n/authoring/zh-TW'
import authoringJa from '@/i18n/authoring/ja'
import authoringKo from '@/i18n/authoring/ko'
import authoringRu from '@/i18n/authoring/ru'
import authoringEs from '@/i18n/authoring/es'
import authoringPt from '@/i18n/authoring/pt'
import type {
  AuthoringProject,
  CreatedPluginProject,
  PublishStatus,
  PublishTask,
  Toolchain,
} from '@/api/pluginProjects'
import { RELEASE_WORKFLOW_PATH } from '@/api/pluginProjects'

const pythonPackageMessages = { 'en-US': pythonPackagesEnUs, 'zh-CN': pythonPackagesZhCn }
const authoringMessages = { 'en-US': authoringEnUs, 'zh-CN': authoringZhCn, 'zh-TW': authoringZhTw, ja: authoringJa, ko: authoringKo, ru: authoringRu, es: authoringEs, pt: authoringPt }

const api = vi.hoisted(() => ({
  listPluginProjects: vi.fn(),
  previewPluginProject: vi.fn(),
  createPluginProject: vi.fn(),
  createPluginProjectRepo: vi.fn(),
  registerPluginProject: vi.fn(),
  removePluginProject: vi.fn(),
  getProjectPythonPackages: vi.fn(),
  saveProjectPythonRequirements: vi.fn(),
  pickProjectDirectory: vi.fn(),
  openProjectDirectory: vi.fn(),
  updatePluginProjectMetadata: vi.fn(),
  setPluginProjectDevelopment: vi.fn(),
  precheckPluginProject: vi.fn(),
  getPluginProjectPublishStatus: vi.fn(),
  getPluginProjectPublishTask: vi.fn(),
  startPluginProjectPublish: vi.fn(),
  cancelPluginProjectPublishTask: vi.fn(),
  getPluginToolchain: vi.fn(),
  preparePluginToolEnvironment: vi.fn(),
  buildPluginCli: vi.fn(),
  downloadPluginPackage: vi.fn(),
  fetchMarketPluginVersions: vi.fn(),
  getRuntimeAdvisories: vi.fn(),
  push: vi.fn(),
  route: { query: {} as Record<string, string> },
}))
vi.mock('@/api/pluginCli', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/pluginCli')>()),
  buildPluginCli: api.buildPluginCli,
  downloadPluginPackage: api.downloadPluginPackage,
}))
vi.mock('@/api/market', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/market')>()),
  fetchMarketPluginVersions: api.fetchMarketPluginVersions,
}))
vi.mock('@/api/pluginProjects', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/pluginProjects')>()),
  listPluginProjects: api.listPluginProjects,
  previewPluginProject: api.previewPluginProject,
  createPluginProject: api.createPluginProject,
  createPluginProjectRepo: api.createPluginProjectRepo,
  registerPluginProject: api.registerPluginProject,
  removePluginProject: api.removePluginProject,
  pickProjectDirectory: api.pickProjectDirectory,
  openProjectDirectory: api.openProjectDirectory,
  updatePluginProjectMetadata: api.updatePluginProjectMetadata,
  setPluginProjectDevelopment: api.setPluginProjectDevelopment,
  precheckPluginProject: api.precheckPluginProject,
  getPluginProjectPublishStatus: api.getPluginProjectPublishStatus,
  getPluginProjectPublishTask: api.getPluginProjectPublishTask,
  startPluginProjectPublish: api.startPluginProjectPublish,
  cancelPluginProjectPublishTask: api.cancelPluginProjectPublishTask,
  getPluginToolchain: api.getPluginToolchain,
  preparePluginToolEnvironment: api.preparePluginToolEnvironment,
}))
vi.mock('@/api/projectPythonPackages', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/projectPythonPackages')>()),
  getProjectPythonPackages: api.getProjectPythonPackages,
  saveProjectPythonRequirements: api.saveProjectPythonRequirements,
}))
vi.mock('@/api/runtimeScheduler', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/runtimeScheduler')>()),
  getRuntimeAdvisories: api.getRuntimeAdvisories,
}))
vi.mock('vue-router', () => ({
  onBeforeRouteLeave: vi.fn(),
  onBeforeRouteUpdate: vi.fn(),
  useRoute: () => api.route,
  useRouter: () => ({ push: api.push }),
}))
// The real submission panel is mounted, so the state it reports reaches the
// publish steps; only its Market login and network calls are replaced.
const market = vi.hoisted(() => ({
  listMarketSubmissions: vi.fn(),
  listMarketPublicationReceipts: vi.fn().mockResolvedValue([]),
  listMarketZones: vi.fn(),
  authenticated: false,
}))
vi.mock('@/api/marketSubmissions', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/marketSubmissions')>()),
  listMarketSubmissions: market.listMarketSubmissions,
  listMarketPublicationReceipts: market.listMarketPublicationReceipts,
  listMarketZones: market.listMarketZones,
}))
vi.mock('@/composables/useMarketAuth', async () => {
  const { computed, ref } = await import('vue')
  return {
    useMarketAuth: () => {
      const marketAuth = ref<{ authenticated: boolean; market_web_url?: string }>({
        authenticated: false,
      })
      return {
        marketAuth,
        marketAuthBusy: ref(false),
        marketAuthDisplayName: computed(() => 'Author'),
        marketAuthStateMessageKey: computed(() => ''),
        loadMarketAuthStatus: async () => {
          marketAuth.value = {
            authenticated: market.authenticated,
            market_web_url: 'https://market.example',
          }
        },
        startMarketLogin: vi.fn(),
        stopMarketAuthPolling: vi.fn(),
      }
    },
  }
})

const en = authoringMessages['en-US']
const created: CreatedPluginProject = {
  project_id: 'p1',
  plugin_id: 'hello_world',
  name: 'Real project',
  description: 'Created on disk',
  author: 'Developer',
  plugin_type: 'plugin',
  version: '0.1.0',
  entry: 'plugin.plugins.hello_world:HelloWorldPlugin',
  project_dir: 'E:/Projects/hello_world',
  files: ['plugin.toml', '__init__.py', '.git/'],
}
const listed: AuthoringProject = {
  project_id: 'p1',
  source_dir: created.project_dir,
  added_at: '2026-11-03T00:00:00+00:00',
  status: 'ok',
  error: null,
  plugin_id: created.plugin_id,
  name: created.name,
  description: created.description,
  author: created.author,
  plugin_type: 'plugin',
  version: '0.2.0',
  entry: created.entry,
  loaded: true,
  running: false,
  problem: null,
  familiar_project: null,
  familiar_workdir: null,
  binding: null,
  in_development: false,
}
/** A project whose local and remote state passes every publish gate, without a release. */
function publishStatus(overrides: {
  repository?: Partial<PublishStatus['repository']>
  remote?: Partial<NonNullable<PublishStatus['remote']>> | null
  actions?: PublishStatus['actions']
  workspace?: PublishStatus['workspace']
  plugin_dir_argument?: string | null
} = {}): PublishStatus {
  return {
    plugin_id: listed.plugin_id!,
    version: listed.version!,
    repository: {
      git_available: true,
      is_repository: true,
      tag: 'v0.2.0',
      origin_url: 'https://github.com/owner/hello_world.git',
      github_repository: 'owner/hello_world',
      branch: 'main',
      upstream: 'origin/main',
      head: 'abc',
      detached: false,
      head_pushed: true,
      push_command: null,
      branch_argument: 'main',
      upstream_argument: 'origin/main',
      worktree_clean: true,
      dirty_paths: [],
      tag_exists: false,
      tag_at_head: null,
      ...overrides.repository,
    },
    actions: overrides.actions ?? { [RELEASE_WORKFLOW_PATH]: 'CURRENT' },
    remote:
      overrides.remote === null
        ? null
        : {
            rate_limited: false,
            reachable: true,
            visibility: 'public',
            verify: 'success',
            release: { state: 'missing', missing_assets: [], workflow: 'unknown' as const, ready: false },
            tag: 'missing',
            ...overrides.remote,
          },
    plugin_dir_argument: overrides.plugin_dir_argument === undefined ? '/work/hello_world' : overrides.plugin_dir_argument,
    workspace: overrides.workspace ?? null,
  }
}
const publishTask = (overrides: Partial<PublishTask> = {}): PublishTask => ({
  task_id: 't1',
  project_id: 'p1',
  mode: 'github_and_market',
  status: 'queued',
  message: '',
  release_url: '',
  market_status: null,
  market_candidate_id: null,
  market_request_id: null,
  log: [],
  started_at: null,
  updated_at: 1,
  finished_at: null,
  ...overrides,
})
/** Sign in to a Market account whose submission of this repository was approved at `commit`. */
function approvedSubmission(commit = 'abc') {
  market.authenticated = true
  market.listMarketSubmissions.mockResolvedValue({
    items: [
      {
        id: 152,
        status: 'closed',
        decision: 'approved',
        terminal_kind: 'approved',
        plugin_id: 7,
        current_snapshot: {
          id: 31,
          repo_url: 'https://github.com/Owner/hello_world',
          repo_owner: 'Owner',
          repo_name: 'hello_world',
          plugin_name: 'Hello',
          plugin_slug: 'hello_world',
          zone_slug: 'game',
          tags: ['工具'],
          submitted_ref: commit,
          resolved_commit: commit,
        },
      },
    ],
    total: 1,
    page: 1,
    page_size: 100,
    total_pages: 1,
  })
}
const taskNotFound = { response: { data: { detail: { code: 'PUBLISH_TASK_NOT_FOUND' } } } }
const readyToolchain = (overrides: Partial<Toolchain> = {}): Toolchain => ({
  git: { installed: true, version: '2.55.0', user_name: 'Dev', user_email: 'dev@example.com' },
  uv: { installed: true, version: '0.12.18' },
  gh: { installed: true, version: '2.101.0', authenticated: true, login: 'octocat' },
  tool_environment: 'source',
  tool_environment_error: null,
  tool_environment_error_code: null,
  tool_progress: null,
  tools: {
    state: 'source', packaged: false, uv_version: '0.13.6', python: '/usr/bin/python3', uv: '/usr/bin/uv',
    progress: null, error_code: null, error_detail: null,
  },
  ...overrides,
})
const preparing = {
  state: 'preparing' as const,
  error: null,
  error_code: null,
  tool_progress: null,
  tools: readyToolchain().tools,
}
const NativeMutationObserver = globalThis.MutationObserver
let cleanup: (() => void) | undefined

async function flush() {
  for (let i = 0; i < 10; i++) {
    await Promise.resolve()
    await nextTick()
  }
}

let switchLocale: (language: keyof typeof authoringMessages) => void

async function mount() {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(PluginAuthoring)
  app.use(ElementPlus)
  const messages = {
    'en-US': {
      pythonPackages: pythonPackageMessages['en-US'],
      plugins: { typePlugin: 'Plugin', typeAdapter: 'Adapter' },
      common: {
        cancel: 'Cancel',
        close: 'Close',
        noData: 'No data',
        loading: 'Loading',
        edit: 'Edit',
        save: 'Save',
        refresh: 'Refresh',
        confirm: 'Confirm',
      },
      status: { running: 'Running', stopped: 'Stopped' },
    },
    'zh-CN': {
      pythonPackages: pythonPackageMessages['zh-CN'],
      plugins: { typePlugin: '插件', typeAdapter: '适配器' },
      common: { cancel: '取消', close: '关闭', edit: '编辑', save: '保存' },
      status: { running: '运行中', stopped: '已停止' },
    },
  }
  const i18n = createI18n({
    legacy: false,
    locale: 'en-US',
    messages: Object.fromEntries(Object.entries(authoringMessages).map(([language, authoring]) => [
      language,
      { ...messages[language === 'zh-CN' ? 'zh-CN' : 'en-US'], authoring },
    ])),
  })
  switchLocale = (language) => { i18n.global.locale.value = language }
  app.use(i18n)
  app.mount(container)
  cleanup = () => {
    app.unmount()
    container.remove()
  }
  await flush()
  return container
}

function buttons(text: string) {
  return [...document.querySelectorAll<HTMLElement>('button, a.el-button')].filter(
    (element) => element.textContent?.trim() === text
  )
}

async function click(text: string, { last = false } = {}) {
  const found = buttons(text)
  const button = last ? found.at(-1) : found[0]
  expect(button, `Missing button: ${text}`).toBeTruthy()
  button!.click()
  await flush()
}

async function fill(id: string, value: string) {
  const input = document.getElementById(id) as HTMLInputElement
  expect(input).toBeTruthy()
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await flush()
}

async function openTab(container: HTMLElement, index: number) {
  const tabs = [...container.querySelectorAll('.authoring-tabs > .el-tabs__header [role="tab"]')]
  ;(tabs[index] as HTMLElement).click()
  await flush()
}

async function openPublish(container: HTMLElement) {
  await openTab(container, 2)
  return container.querySelector('.authoring-publish')!
}

function messageBox() {
  return document.querySelector('.el-message-box')
}

/** The five publish steps, without the step-0 toolchain page. */
function steps() {
  return [...document.querySelectorAll('.authoring-publish-step:not([data-step="toolchain"])')]
}

function page(id: string) {
  return document.querySelector(`.authoring-publish-step[data-step="${id}"]`) as HTMLElement
}

async function settle() {
  // Element Plus message boxes open and close through transitions and timers.
  for (let i = 0; i < 5; i++) {
    await new Promise((resolve) => setTimeout(resolve, 20))
    await flush()
  }
}

beforeEach(() => {
  vi.resetAllMocks()
  market.listMarketPublicationReceipts.mockResolvedValue([])
  api.route.query = {}
  vi.stubGlobal(
    'MutationObserver',
    class extends NativeMutationObserver {
      constructor(callback: MutationCallback) {
        super(callback)
        markRaw(this)
      }
    }
  )
  localStorage.clear()
  api.listPluginProjects.mockResolvedValue([])
  api.previewPluginProject.mockResolvedValue({ ...created, project_id: undefined })
  api.createPluginProject.mockResolvedValue(created)
  api.pickProjectDirectory.mockResolvedValue('E:/Projects')
  // Never having published is the normal state the publish tab expects.
  api.getPluginProjectPublishTask.mockRejectedValue(taskNotFound)
  // The Market's version list is unread unless a test answers it.
  api.fetchMarketPluginVersions.mockResolvedValue(null)
  // A machine with every publishing tool, unless a test says otherwise.
  api.getPluginToolchain.mockResolvedValue(readyToolchain())
  api.getRuntimeAdvisories.mockResolvedValue({
    advisories: [],
    summary: {
      total: 0,
      active: 0,
      dismissed: 0,
      user_active: 0,
      developer_active: 0,
      estimated_savings_mb: 0,
    },
  })
  market.authenticated = false
  market.listMarketSubmissions.mockResolvedValue({ items: [] })
  market.listMarketZones.mockResolvedValue([{ id: 'game', name: 'Game' }])
})

afterEach(async () => {
  vi.useRealTimers()
  cleanup?.()
  cleanup = undefined
  // The workbench reports results through ElMessage toasts, which live outside the
  // app with a 3s auto-close timer. Clearing document.body only detaches them; close
  // them while happy-dom is still up and wait until they are removed (which clears the
  // timer), so the timer cannot run the leave transition after teardown and fail the
  // run with an unhandled `requestAnimationFrame is not defined`.
  ElMessage.closeAll()
  await vi.waitFor(() => expect(document.querySelector('.el-message')).toBeNull())
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('authoring workbench backed by the server project list', () => {
  it('keeps all locale keys consistent and free of encoding damage', () => {
    const keys = Object.keys(en).sort()
    for (const messages of Object.values(authoringMessages)) {
      expect(Object.keys(messages).sort()).toEqual(keys)
      // A lossy pipe once turned every non-ASCII character into "?".
      expect(Object.values(messages).filter((value) => /\?\?|\uFFFD/.test(value))).toEqual([])
    }
  })

  it('renders the server list with live metadata and plugin status', async () => {
    api.listPluginProjects.mockResolvedValue([
      { ...listed, running: true },
      {
        ...listed,
        project_id: 'p2',
        source_dir: 'F:/Gone/old_plugin',
        status: 'missing',
        plugin_id: null,
        name: null,
        version: null,
        loaded: false,
      },
      { ...listed, project_id: 'p3', source_dir: 'G:/Stopped/plugin' },
      { ...listed, project_id: 'p4', source_dir: 'G:/Conflict/plugin', loaded: false },
    ])
    const container = await mount()
    const cards = container.querySelectorAll('.authoring-project-card')
    expect(cards).toHaveLength(4)
    expect(cards[0]!.textContent).toContain('v0.2.0')
    expect(cards[0]!.textContent).toContain('Running')
    expect(cards[1]!.textContent).toContain('old_plugin')
    expect(cards[1]!.textContent).toContain(en.statusMissing)
    expect(cards[2]!.textContent).toContain('Stopped')
    expect(cards[3]!.textContent).toContain(en.notLoaded)
    expect(localStorage.length).toBe(0)
  })

  it('creates through the API, closes the dialog and opens the new project', async () => {
    await mount()
    api.listPluginProjects.mockResolvedValue([listed])
    await click('New plugin')
    await click('Choose folder')
    await fill('authoring-name', created.name)
    await fill('authoring-id', created.plugin_id)
    await click('Preview project')
    expect(api.previewPluginProject).toHaveBeenCalledWith(
      expect.objectContaining({ parent_dir: 'E:/Projects', plugin_id: created.plugin_id })
    )
    await click('Create plugin')
    expect(api.createPluginProject).toHaveBeenCalledOnce()
    expect(api.listPluginProjects).toHaveBeenCalledTimes(2)
    expect(api.push).toHaveBeenCalledWith({
      path: '/workbench',
      query: { project: created.project_id },
    })
    expect(localStorage.length).toBe(0)
  })

  it('opens the folder and the loaded plugin from the project details', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    await mount()
    expect(document.body.textContent).toContain('Stopped')
    await click('Open folder')
    expect(api.openProjectDirectory).toHaveBeenCalledWith(listed.source_dir)
    await click(en.openPluginPage)
    expect(api.push).toHaveBeenCalledWith('/plugins/hello_world')
    await click(en.viewLogs)
    expect(api.push).toHaveBeenCalledWith('/logs/hello_world')
  })

  it.each([
    ['load_failed', "No module named 'x'", en.statusLoadFailed, en.loadFailedHint],
    ['reload_failed', null, en.statusReloadFailed, en.reloadFailedHint],
    ['startup_degraded', 'startup failed', en.statusStartupDegraded, en.startupDegradedHint],
  ] as const)('shows the runtime problem %s instead of a plain status', async (problem, error, tag, hint) => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([
      { ...listed, problem, error, running: problem === 'startup_degraded' },
    ])
    const container = await mount()
    expect(container.querySelector('.authoring-header .el-tag')!.textContent).toContain(tag)
    expect(document.body.textContent).toContain(hint)
    const details = container.querySelector('details.authoring-diagnostic')
    if (error) expect(details!.textContent).toContain(error)
    else expect(details).toBeNull()
    expect(buttons(en.viewLogs)).toHaveLength(1)
  })

  it('shows every project field on one page with the status beside the title', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    const container = await mount()
    const tabs = [...container.querySelectorAll('.authoring-tabs > .el-tabs__header [role="tab"]')]
    expect(tabs.map((tab) => tab.textContent)).toEqual([en.tabOverview, pythonPackageMessages['en-US'].tab, en.publishTab])
    expect(tabs[0]?.getAttribute('aria-selected')).toBe('true')
    const header = container.querySelector('.authoring-header')!
    expect(header.textContent).toContain(listed.name)
    expect(header.textContent).toContain('Stopped')
    expect(header.textContent).toContain(listed.plugin_type)
    const panel = container.querySelector('.authoring-details-panel')!
    expect(panel.textContent).toContain(listed.version)
    expect(panel.textContent).toContain(listed.source_dir)
    expect(panel.textContent).toContain(listed.entry)
    expect(api.listPluginProjects).toHaveBeenCalledOnce()
  })

  it('marks a familiar project on its card and opens it in the familiar space', async () => {
    api.listPluginProjects.mockResolvedValue([
      { ...listed, familiar_project: 'weather', familiar_workdir: 'C:/dev/weather', binding: 'valid', in_development: true },
      { ...listed, project_id: 'p2', source_dir: 'G:/By/hand' },
    ])
    const container = await mount()
    const [familiar, byHand] = [...container.querySelectorAll('.authoring-project-card')]
    expect(familiar!.textContent).toContain(en.familiarAuthored)
    expect(familiar!.textContent).toContain(en.inDevelopment)
    expect(familiar!.textContent).not.toContain(en.bindingInvalid)
    expect(byHand!.textContent).not.toContain(en.familiarAuthored)
    expect(byHand!.textContent).not.toContain(en.inDevelopment)
    ;(familiar!.querySelector('[data-testid="authoring-familiar-tag"]') as HTMLElement).click()
    await flush()
    // The tag opens the familiar project, not the workbench project under it.
    expect(api.push).toHaveBeenCalledTimes(1)
    expect(api.push).toHaveBeenCalledWith({ path: '/familiars/space', query: { project: 'weather' } })
  })

  it('says when the folder no longer matches its familiar project', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([
      { ...listed, familiar_project: 'weather', familiar_workdir: 'C:/dev/weather', binding: 'invalid' },
    ])
    const container = await mount()
    const alert = container.querySelector('[data-testid="authoring-binding-invalid"]')
    expect(alert!.textContent).toContain(en.bindingInvalidHint.replace('{project}', 'weather'))
    const row = container.querySelector('.authoring-details-panel')!
    expect(row.textContent).toContain('weather')
    expect(row.textContent).toContain(en.bindingInvalid)
    ;(row.querySelector('[data-testid="authoring-familiar-tag"]') as HTMLElement).click()
    await flush()
    expect(api.push).toHaveBeenCalledWith({ path: '/familiars/space', query: { project: 'weather' } })
  })

  it('turns the development state on and shows the reloaded project', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([{ ...listed, running: true }])
    api.setPluginProjectDevelopment.mockResolvedValue({
      ...listed,
      running: true,
      in_development: true,
    })
    const container = await mount()
    expect(container.querySelector('[data-testid="authoring-binding-invalid"]')).toBeNull()
    const toggle = container.querySelector(
      '[data-testid="authoring-in-development-switch"]'
    ) as HTMLElement
    expect(toggle.classList.contains('is-checked')).toBe(false)
    toggle.click()
    await settle()
    expect(api.setPluginProjectDevelopment).toHaveBeenCalledWith('p1', true)
    expect(toggle.classList.contains('is-checked')).toBe(true)
    expect(document.body.textContent).toContain(en.inDevelopmentReloaded)
  })

  it('keeps the saved state and warns when the plugin did not come back after switching', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([{ ...listed, running: true, in_development: true }])
    api.setPluginProjectDevelopment.mockResolvedValue({
      ...listed,
      running: false,
      in_development: false,
    })
    const container = await mount()
    const toggle = container.querySelector(
      '[data-testid="authoring-in-development-switch"]'
    ) as HTMLElement
    expect(toggle.classList.contains('is-checked')).toBe(true)
    toggle.click()
    await settle()
    expect(api.setPluginProjectDevelopment).toHaveBeenCalledWith('p1', false)
    expect(toggle.classList.contains('is-checked')).toBe(false)
    expect(document.body.textContent).toContain(en.inDevelopmentReloadFailed)
  })

  it('picks the notice from whether the plugin runs now, not from the listed state', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([{ ...listed, running: false }])
    const container = await mount()
    // Started elsewhere after the list was read.
    api.listPluginProjects.mockResolvedValue([{ ...listed, running: true }])
    api.setPluginProjectDevelopment.mockResolvedValue({
      ...listed,
      running: true,
      in_development: true,
    })
    const toggle = container.querySelector(
      '[data-testid="authoring-in-development-switch"]'
    ) as HTMLElement
    toggle.click()
    await settle()
    expect(api.setPluginProjectDevelopment).toHaveBeenCalledWith('p1', true)
    expect(document.body.textContent).toContain(en.inDevelopmentReloaded)
  })

  it('says saved when the state was already switched elsewhere', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([{ ...listed, running: true }])
    const container = await mount()
    // Switched on elsewhere after the list was read: nothing changes, nothing reloads.
    api.listPluginProjects.mockResolvedValue([{ ...listed, running: true, in_development: true }])
    api.setPluginProjectDevelopment.mockResolvedValue({
      ...listed,
      running: true,
      in_development: true,
    })
    ;(container.querySelector('[data-testid="authoring-in-development-switch"]') as HTMLElement).click()
    await settle()
    expect(api.setPluginProjectDevelopment).toHaveBeenCalledWith('p1', true)
    expect(document.body.textContent).toContain(en.saved)
    expect(document.body.textContent).not.toContain(en.inDevelopmentReloaded)
  })

  it('reports a stopped plugin even when the state read before looked unchanged', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([{ ...listed, running: true }])
    const container = await mount()
    // Read as already on, switched off elsewhere before the PUT, which turns it
    // on again and leaves the plugin stopped.
    api.listPluginProjects.mockResolvedValue([{ ...listed, running: true, in_development: true }])
    api.setPluginProjectDevelopment.mockResolvedValue({
      ...listed,
      running: false,
      in_development: true,
    })
    ;(container.querySelector('[data-testid="authoring-in-development-switch"]') as HTMLElement).click()
    await settle()
    expect(document.body.textContent).toContain(en.inDevelopmentReloadFailed)
  })

  it('reports a failed reload of a plugin started after the list was read', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([{ ...listed, running: false }])
    const container = await mount()
    api.listPluginProjects.mockResolvedValue([{ ...listed, running: true }])
    api.setPluginProjectDevelopment.mockResolvedValue({
      ...listed,
      running: false,
      in_development: true,
    })
    ;(container.querySelector('[data-testid="authoring-in-development-switch"]') as HTMLElement).click()
    await settle()
    expect(api.setPluginProjectDevelopment).toHaveBeenCalledWith('p1', true)
    expect(document.body.textContent).toContain(en.inDevelopmentReloadFailed)
  })

  it('reads the publish status only when its tab opens and lists the steps', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({
        actions: { [RELEASE_WORKFLOW_PATH]: 'CURRENT', '.github/workflows/verify.yml': 'UPGRADE' },
      })
    )
    const container = await mount()
    // The tab is lazy: opening a project must not call GitHub.
    expect(api.getPluginProjectPublishStatus).not.toHaveBeenCalled()
    const pane = await openPublish(container)
    expect(api.getPluginProjectPublishStatus).toHaveBeenCalledExactlyOnceWith('p1', false)
    const [repository, verify, submission, release, marketVersion] = steps()
    expect(repository!.textContent).toContain('owner/hello_world is public and HEAD is pushed.')
    expect(verify!.textContent).toContain(en.publishVerifyPassed)
    // The submission comes before the Release: the Market approves without one.
    expect(submission!.className).toContain('authoring-publish-step--current')
    expect(submission!.textContent).toContain(en.publishStatusTodo)
    expect(submission!.textContent).toContain(en.submissionLogin)
    expect(release!.textContent).toContain(en.publishStatusWaiting)
    expect(release!.textContent).toContain(en.publishReleaseAfterApproval)
    expect(marketVersion!.textContent).toContain(en.marketVersionStepDetailLater)
    // Later steps can be previewed; they point back at the step to finish first.
    expect(release!.textContent).toContain(
      'Step 3 (Market submission) comes first. You can look around here now and come back later.'
    )
    expect(repository!.textContent).not.toContain('comes first')
    // The buttons stay clickable; the page explains what is missing on click.
    expect(buttons(en.publishRunGithubMarket)).toHaveLength(1)
    expect(buttons(en.publishRunGithub)).toHaveLength(1)
    expect(buttons(en.publishRefresh)).toHaveLength(1)
    expect(pane.textContent).toContain('.github/workflows/verify.yml')
    expect(pane.textContent).toContain('n.e.k.o_plugin_hello_world')
    // The local check now lives in the verify step, with its CI note up front.
    expect(verify!.textContent).toContain(en.precheckRun)
    expect(verify!.textContent).toContain(en.precheckCiNote)
  })

  it('carries the real submission panel state into the submission and Market steps', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({ remote: { release: { state: 'published', missing_assets: [], workflow: 'success' as const, ready: true } } })
    )
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    expect(market.listMarketSubmissions).toHaveBeenCalledWith('owner/hello_world')
    const [, , submission, release, marketVersion] = steps()
    expect(submission!.textContent).toContain(en.publishStatusDone)
    expect(submission!.textContent).toContain(en.submissionStateApproved)
    expect(release!.textContent).toContain(en.publishStatusDone)
    expect(marketVersion!.textContent).toContain(en.publishStatusTodo)
    expect(marketVersion!.textContent).toContain('Release v0.2.0 is ready; notify the Market to list it.')
    expect(buttons(en.publishRunMarket)).toHaveLength(1)
  })

  it('warns before a Release from another commit than the approved one', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    approvedSubmission('def0000')
    const container = await mount()
    await openPublish(container)
    const release = steps()[3]!
    expect(release.className).toContain('authoring-publish-step--current')
    expect(release.textContent).toContain('Release v0.2.0 does not exist yet.')
    expect(release.textContent).toContain('HEAD abc is not the approved commit def0000.')
  })

  it.each([
    ['pending_review', 'Sent to Market human review (candidate #12).'],
    ['rejected', 'The Market rejected this release (candidate #12); publish a new version.'],
    ['published', en.marketVersionListed],
  ] as const)('shows the Market answer %s from the last publish task', async (marketStatus, detail) => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({ remote: { release: { state: 'published', missing_assets: [], workflow: 'success' as const, ready: true } } })
    )
    api.getPluginProjectPublishTask.mockResolvedValue(
      publishTask({
        mode: 'market_notify',
        status: marketStatus === 'rejected' ? 'failed' : 'succeeded',
        release_url: 'https://github.com/owner/hello_world/releases/tag/v0.2.0',
        market_status: marketStatus,
        market_candidate_id: 12,
        finished_at: 1_700_000_000,
      })
    )
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    expect(steps()[4]!.textContent).toContain(detail)
    // The Market already answered: notifying again is a soft blocker that asks first.
    await click(en.publishRunMarket)
    await settle()
    expect(messageBox()?.textContent).toContain(en.publishSoftTitle)
    expect(messageBox()?.textContent).toContain(en.publishContinueAnyway)
    expect(api.startPluginProjectPublish).not.toHaveBeenCalled()
  })

  it.each(['0.2.0', 'v0.2.0'])('reads a listed Market version %s after the server forgot the task', async version => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({ remote: { release: { state: 'published', missing_assets: [], workflow: 'success' as const, ready: true } } })
    )
    api.fetchMarketPluginVersions.mockResolvedValue([
      { id: 3, plugin_id: 7, version: '0.1.0' },
      { id: 4, plugin_id: 7, version },
    ])
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    expect(api.fetchMarketPluginVersions).toHaveBeenCalledWith(7)
    const marketVersion = steps()[4]!
    expect(marketVersion.textContent).toContain(en.publishStatusDone)
    expect(marketVersion.textContent).toContain(en.marketVersionListed)
    expect(marketVersion.textContent).not.toContain('comes first')
    let finish!: (versions: { version: string }[]) => void
    api.fetchMarketPluginVersions.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus({ repository: { tag: 'v0.3.0' } }))
    await click(en.publishRefresh)
    expect(steps()[4]!.textContent).not.toContain(en.marketVersionListed)
    finish([{ version: 'v0.2.0' }])
    await settle()
  })

  it('shows the Market receipt of the current Release and ignores the others', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({ remote: { release: { state: 'published', missing_assets: [], workflow: 'success' as const, ready: true } } })
    )
    api.getPluginProjectPublishTask.mockResolvedValue(
      publishTask({
        mode: 'market_notify',
        status: 'succeeded',
        release_url: 'https://github.com/owner/hello_world/releases/tag/v0.2.0',
        market_request_id: 55,
        finished_at: 1_700_000_000,
      })
    )
    market.listMarketPublicationReceipts.mockResolvedValue([
      // Another Release, and a tag that only differs in case: neither is this one.
      { id: 1, release_url: 'https://github.com/owner/hello_world/releases/tag/v0.1.0', status: 'rejected' },
      { id: 2, release_url: 'https://github.com/owner/hello_world/releases/tag/V0.2.0', status: 'rejected' },
      // The owner's case does not matter on GitHub.
      { id: 3, release_url: 'https://github.com/Owner/Hello_World/releases/tag/v0.2.0', status: 'verifying' },
    ])
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    // The task's request id is only passed for the task of this Release.
    expect(market.listMarketPublicationReceipts).toHaveBeenLastCalledWith(7, 55)
    const marketVersion = steps()[4]!
    expect(marketVersion.textContent).toContain(en.marketVersionVerifying)
    expect(marketVersion.textContent).not.toContain(en.marketVersionRejectedReceipt)
  })

  it('picks the task receipt by its request id before matching the Release URL', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({ remote: { release: { state: 'published', missing_assets: [], workflow: 'success' as const, ready: true } } })
    )
    api.getPluginProjectPublishTask.mockResolvedValue(
      publishTask({
        mode: 'market_notify',
        status: 'succeeded',
        release_url: 'https://github.com/owner/hello_world/releases/tag/v0.2.0',
        market_request_id: 55,
        finished_at: 1_700_000_000,
      })
    )
    market.listMarketPublicationReceipts.mockResolvedValue([
      { id: 54, release_url: 'https://github.com/owner/hello_world/releases/tag/v0.2.0', status: 'rejected' },
      // An old receipt names the Release by its numeric ID; its request id still identifies it.
      { id: 55, release_url: 'https://github.com/owner/hello_world/releases/123456', status: 'platform_attention' },
    ])
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    const marketVersion = steps()[4]!
    expect(marketVersion.textContent).toContain(en.publishTaskFailed)
    expect(marketVersion.textContent).toContain(en.marketVersionPlatformAttention)
    expect(marketVersion.textContent).not.toContain(en.marketVersionRejectedReceipt)
  })

  it('shows a superseded Market receipt as a failed publication step', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({ remote: { release: { state: 'published', missing_assets: [], workflow: 'success' as const, ready: true } } })
    )
    market.listMarketPublicationReceipts.mockResolvedValue([
      { id: 59, release_url: 'https://github.com/owner/hello_world/releases/tag/v0.2.0', status: 'superseded' },
    ])
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    expect(page('market').textContent).toContain(en.marketVersionSuperseded)
    expect(page('market').textContent).toContain(en.publishTaskFailed)
  })

  it.each([
    ['verifying', en.marketVersionVerifying],
    ['pending_review', en.marketVersionAwaitingReview],
    ['unavailable', en.marketVersionSuperseded],
    ['no replacement', en.marketVersionSuperseded],
  ])('shows the Release status after a superseded task: %s', async (status, expected) => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({ remote: { release: { state: 'published', missing_assets: [], workflow: 'success', ready: true } } })
    )
    const release = 'https://github.com/owner/hello_world/releases/tag/v0.2.0'
    api.getPluginProjectPublishTask.mockResolvedValue(publishTask({
      mode: 'market_notify', status: 'failed', release_url: release, market_request_id: 55, market_status: 'superseded',
    }))
    const pinned = { id: 55, channel: 'stable', release_url: release, status: 'superseded' }
    const others = [
      { ...pinned, id: 70, release_url: release.replace('owner/', 'other/'), status: 'rejected' },
      { ...pinned, id: 69, release_url: release.replace('v0.2.0', 'v0.3.0'), status: 'rejected' },
      { ...pinned, id: 66, channel: 'beta', status: 'rejected' },
      { ...pinned, id: 52, status: 'rejected' },
    ]
    market.listMarketPublicationReceipts.mockImplementation(async (_pluginId: number, requestId?: number, offset = 0) => {
      if (requestId === pinned.id) return [pinned]
      if (status === 'unavailable') throw new Error('Market unavailable')
      if (status === 'no replacement') return others
      // The replacement is older than a full page of receipts for a different tag.
      if (offset === 0) return Array.from({ length: 20 }, (_, i) => ({ ...others[1], id: 100 - i }))
      const replacement = status === 'verifying'
        ? { ...pinned, id: 61, status }
        : { ...pinned, id: 61, release_url: release.replace('tag/v0.2.0', '123456'), target_version: 'v0.2.0', status }
      return [...others, { ...pinned, id: 58 }, replacement, pinned]
    })
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    const versionStep = page('market')
    expect(versionStep.textContent).toContain(expected)
    expect(versionStep.querySelector('.authoring-publish-task .el-tag')?.textContent).toContain(en.publishTaskFailed)
    expect(market.listMarketPublicationReceipts).toHaveBeenCalledWith(7, undefined, 0)
    if (status === 'verifying' || status === 'pending_review') {
      expect(versionStep.textContent).not.toContain(en.marketVersionSuperseded)
      expect(versionStep.querySelector('header .el-tag')?.textContent).toContain(en.publishStatusWaiting)
      expect(versionStep.classList.contains('authoring-publish-step--current')).toBe(false)
      expect(market.listMarketPublicationReceipts).toHaveBeenCalledWith(7, undefined, 20)
    } else {
      expect(versionStep.querySelector('header .el-tag')?.textContent).toContain(en.publishTaskFailed)
    }
  })

  it('takes the newest receipt when the Release was sent again under the same tag', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({ remote: { release: { state: 'published', missing_assets: [], workflow: 'success' as const, ready: true } } })
    )
    market.listMarketPublicationReceipts.mockResolvedValue([
      { id: 60, release_url: 'https://github.com/owner/hello_world/releases/tag/v0.2.0', status: 'rejected' },
      { id: 61, release_url: 'https://github.com/owner/hello_world/releases/tag/v0.2.0', status: 'verifying' },
      { id: 59, release_url: 'https://github.com/owner/hello_world/releases/tag/v0.2.0', status: 'superseded' },
    ])
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    expect(market.listMarketPublicationReceipts).toHaveBeenLastCalledWith(7, undefined)
    const marketVersion = steps()[4]!
    expect(marketVersion.textContent).toContain(en.marketVersionVerifying)
    expect(marketVersion.textContent).not.toContain(en.marketVersionRejectedReceipt)
  })

  it('reads no request id from a task of another Release, nor a receipt of another tag', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({ remote: { release: { state: 'published', missing_assets: [], workflow: 'success' as const, ready: true } } })
    )
    api.getPluginProjectPublishTask.mockResolvedValue(
      publishTask({
        mode: 'market_notify',
        status: 'succeeded',
        release_url: 'https://github.com/owner/hello_world/releases/tag/v0.1.0',
        market_request_id: 44,
        finished_at: 1_700_000_000,
      })
    )
    market.listMarketPublicationReceipts.mockResolvedValue([
      { id: 1, release_url: 'https://github.com/owner/hello_world/releases/tag/v0.1.0', status: 'rejected' },
    ])
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    expect(market.listMarketPublicationReceipts).toHaveBeenLastCalledWith(7, undefined)
    const marketVersion = steps()[4]!
    expect(marketVersion.textContent).not.toContain(en.marketVersionRejectedReceipt)
    expect(marketVersion.textContent).toContain('Release v0.2.0 is ready; notify the Market to list it.')
  })

  it('starts the full publish after the second confirmation, with its task in the Release step', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    api.startPluginProjectPublish.mockResolvedValue(publishTask())
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    // Each step carries its own actions.
    expect(steps()[3]!.textContent).toContain(en.publishRunGithubMarket)
    expect(steps()[4]!.textContent).toContain(en.publishRunMarket)
    await click(en.publishRunGithubMarket)
    await settle()
    expect(api.startPluginProjectPublish).not.toHaveBeenCalled()
    await click(en.publishConfirmTitle, { last: true })
    await settle()
    expect(api.startPluginProjectPublish).toHaveBeenCalledWith('p1', 'github_and_market')
    expect(steps()[3]!.querySelector('.authoring-publish-task')?.textContent).toContain(
      en.publishTaskQueued
    )
    expect(steps()[4]!.querySelector('.authoring-publish-task')).toBeNull()
  })

  it('explains a hard blocker and runs nothing: Market notify before a Release', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    await click(en.publishRunMarket)
    await settle()
    const box = messageBox()!
    expect(box.textContent).toContain(en.publishBlockedTitle)
    expect(box.textContent).toContain('Release v0.2.0 does not exist yet.')
    // No way to continue: only going to the step or closing.
    expect(box.textContent).not.toContain(en.publishContinueAnyway)
    expect(box.textContent).not.toContain(en.publishConfirmTitle)
    const focus = vi.fn()
    const heading = steps()[3]!.querySelector('h3') as HTMLElement
    heading.focus = focus
    await click('Go to step 4: GitHub Release', { last: true })
    await settle()
    expect(focus).toHaveBeenCalled()
    expect(api.startPluginProjectPublish).not.toHaveBeenCalled()
  })

  it('suggests the earlier step on a soft blocker, and continuing still runs', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    api.startPluginProjectPublish.mockResolvedValue(publishTask({ mode: 'github' }))
    const container = await mount()
    await openPublish(container)
    // Not approved: a Release alone works, so it is soft.
    await click(en.publishRunGithub)
    await settle()
    expect(messageBox()?.textContent).toContain(en.publishSoftNotApproved)
    // Going back runs nothing.
    await click('Go to step 3: Market submission', { last: true })
    await settle()
    expect(api.startPluginProjectPublish).not.toHaveBeenCalled()
    // Continuing reaches the usual publish confirmation.
    await click(en.publishRunGithub)
    await settle()
    await click(en.publishContinueAnyway, { last: true })
    await settle()
    expect(api.startPluginProjectPublish).not.toHaveBeenCalled()
    await click(en.publishConfirmTitle, { last: true })
    await settle()
    expect(api.startPluginProjectPublish).toHaveBeenCalledWith('p1', 'github')
  })

  it('treats the full publish before approval as a hard blocker', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    const container = await mount()
    await openPublish(container)
    await click(en.publishRunGithubMarket)
    await settle()
    expect(messageBox()?.textContent).toContain(en.publishBlockedNotApproved)
    expect(messageBox()?.textContent).not.toContain(en.publishContinueAnyway)
    expect(api.startPluginProjectPublish).not.toHaveBeenCalled()
  })

  it('moves focus to a section when its step node is clicked', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    const container = await mount()
    await openPublish(container)
    const nodes = [...container.querySelectorAll('.authoring-stepper__node')] as HTMLElement[]
    // Step 0 (tools) and the five publish steps.
    expect(nodes.map((node) => node.getAttribute('data-step'))).toEqual([
      'toolchain',
      'repository',
      'verify',
      'submission',
      'release',
      'market',
    ])
    expect(nodes[3]!.getAttribute('aria-current')).toBe('step')
    nodes[5]!.click()
    await flush()
    expect(document.activeElement).toBe(steps()[4]!.querySelector('h3'))
  })

  it('shows one step per page, opening on the step to act on', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    const container = await mount()
    await openPublish(container)
    const visible = () => steps().filter((item) => (item as HTMLElement).style.display !== 'none')
    expect(visible().map((item) => item.getAttribute('data-step'))).toEqual(['submission'])
    expect(container.querySelector('.authoring-publish-pager')!.textContent).toContain('Step 3 of 5')
    await click('Next: GitHub Release')
    expect(visible().map((item) => item.getAttribute('data-step'))).toEqual(['release'])
    const nodes = [...container.querySelectorAll('.authoring-stepper__node')] as HTMLElement[]
    expect(nodes[4]!.getAttribute('aria-current')).toBe('step')
    // The step to act on keeps its own marker while another page is shown.
    expect(nodes[3]!.className).toContain('authoring-stepper__node--current')
    await click('Previous: Market submission')
    await click('Previous: Verification workflow')
    await click('Previous: Public repository')
    await click('Previous: Prepare tools')
    const allPages = [...document.querySelectorAll('.authoring-publish-step')] as HTMLElement[]
    const shown = allPages.filter((item) => item.style.display !== 'none')
    expect(shown.map((item) => item.getAttribute('data-step'))).toEqual(['toolchain'])
    expect(container.querySelector('.authoring-publish-pager')!.textContent).toContain('Step 0 of 5')
    expect(buttons('Previous: Prepare tools')).toHaveLength(0)
    // A page the user picked stays put through a refresh.
    await click(en.publishRefresh)
    expect(page('toolchain').style.display).not.toBe('none')
  })

  it('opens on step 0 while a required tool is missing, with how to install it', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    api.getPluginToolchain.mockResolvedValue(
      readyToolchain({
        uv: { installed: false, version: null },
        gh: { installed: true, version: '2.101.0', authenticated: false, login: null },
        tool_environment: 'ready',
      })
    )
    const container = await mount()
    await openPublish(container)
    const tools = page('toolchain')
    expect(tools.style.display).not.toBe('none')
    expect(tools.querySelector('h3')!.textContent).toContain('0. Prepare tools')
    expect([...tools.querySelectorAll('[data-tool]')].map((item) => item.getAttribute('data-tool'))).toEqual([
      'git', 'gitIdentity', 'uv', 'gh', 'githubAccount',
    ])
    expect(tools.textContent).not.toContain('git clone')
    const uv = tools.querySelector('[data-tool="uv"]')!
    expect(uv.textContent).toContain(en.toolMissing)
    expect(uv.textContent).toContain(en.toolRequired)
    // A missing tool opens with its install commands.
    expect(uv.querySelector('details')!.open).toBe(true)
    expect(uv.textContent).toContain('astral.sh/uv/install.ps1')
    const account = tools.querySelector('[data-tool="githubAccount"]')!
    expect(account.textContent).toContain(en.toolSignedOut)
    expect(account.textContent).toContain('gh auth login')
    const git = tools.querySelector('[data-tool="git"]')!
    expect(git.textContent).toContain('Ready · 2.55.0')
    expect(git.querySelector('details')!.open).toBe(false)
    // Publishing without uv is refused and points back to step 0.
    await click('Next: Public repository')
    await click('Next: Verification workflow')
    await click('Next: Market submission')
    await click('Next: GitHub Release')
    await click(en.publishRunGithub)
    await settle()
    expect(messageBox()?.textContent).toContain('uv is not set up on this computer (step 0).')
    await click('Go to step 0: Prepare tools', { last: true })
    await settle()
    expect(page('toolchain').style.display).not.toBe('none')
    expect(api.startPluginProjectPublish).not.toHaveBeenCalled()
  })

  it('tells the precheck that a package without tool resources cannot be prepared', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    api.getPluginToolchain.mockResolvedValue(
      readyToolchain({ tool_environment: 'unavailable', tool_environment_error_code: 'resources_unavailable' })
    )
    const container = await mount()
    await openPublish(container)
    const verify = page('verify')
    expect(verify.textContent).toContain(en.toolEnvironmentUnavailable)
    expect(verify.textContent).not.toContain(en.toolEnvironmentNotReady)
    expect(buttons(en.toolEnvironmentPrepare)).toHaveLength(0)
  })

  it('offers to prepare the plugin tools, then polls until the environment is ready', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    api.getPluginToolchain
      .mockResolvedValueOnce(readyToolchain({ tool_environment: 'missing' }))
      .mockResolvedValue(readyToolchain({ tool_environment: 'ready' }))
    api.preparePluginToolEnvironment.mockResolvedValue(preparing)
    const container = await mount()
    await openPublish(container)
    const tools = page('toolchain')
    expect(tools.textContent).toContain(en.toolEnvironmentMissing)
    await click(en.toolEnvironmentPrepare)
    expect(api.preparePluginToolEnvironment).toHaveBeenCalled()
    await new Promise((resolve) => setTimeout(resolve, 2_300))
    await settle()
    expect(tools.textContent).toContain(en.toolEnvironmentReady)
    expect(buttons(en.toolEnvironmentPrepare)).toHaveLength(0)
  })

  it('keeps polling after a failed toolchain read instead of trusting the stale state', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    api.getPluginToolchain
      .mockResolvedValueOnce(readyToolchain({ tool_environment: 'missing' }))
      .mockRejectedValueOnce(new Error('temporarily unavailable'))
      .mockResolvedValue(readyToolchain({ tool_environment: 'ready' }))
    api.preparePluginToolEnvironment.mockResolvedValue(preparing)
    const container = await mount()
    await openPublish(container)
    const tools = page('toolchain')
    await click(en.toolEnvironmentPrepare)
    await new Promise((resolve) => setTimeout(resolve, 4_300))
    await settle()
    expect(api.getPluginToolchain.mock.calls.length).toBeGreaterThanOrEqual(3)
    expect(tools.textContent).toContain(en.toolEnvironmentReady)
  }, 10_000)

  it('shows the phase of the shared tool layer while preparing, and a localized failure', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    api.getPluginToolchain
      .mockResolvedValueOnce(readyToolchain({
        tool_environment: 'preparing',
        tool_progress: { phase: 'downloading_uv', downloaded_bytes: 5 * 1024 * 1024, total_bytes: 20 * 1024 * 1024 },
      }))
      .mockResolvedValue(readyToolchain({
        tool_environment: 'failed',
        tool_environment_error: 'GET https://pypi.org/... failed',
        tool_environment_error_code: 'download_failed',
      }))
    const container = await mount()
    await openPublish(container)
    const tools = page('toolchain')
    expect(tools.textContent).toContain(`${en.toolDownloadingUv} (5.0 / 20.0 MB)`)
    await new Promise((resolve) => setTimeout(resolve, 2_300))
    await settle()
    expect(tools.textContent).toContain(en.toolEnvironmentFailed.replace('{error}', en.toolErrorDownloadFailed))
    expect(buttons(en.toolEnvironmentPrepare)).toHaveLength(1)
  })

  it('ignores a toolchain read that answers after a newer one', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    let answerStale: (value: Toolchain) => void = () => {}
    api.getPluginToolchain
      .mockResolvedValueOnce(readyToolchain({ tool_environment: 'missing' }))
      .mockReturnValueOnce(new Promise<Toolchain>((resolve) => { answerStale = resolve }))
      .mockResolvedValue(readyToolchain({ tool_environment: 'ready' }))
    const container = await mount()
    await openPublish(container)
    const tools = page('toolchain')
    await click(en.publishRefresh) // this read stays pending
    await click(en.publishRefresh) // a newer read answers ready
    await settle()
    expect(tools.textContent).toContain(en.toolEnvironmentReady)
    answerStale(readyToolchain({ tool_environment: 'missing' }))
    await settle()
    expect(tools.textContent).toContain(en.toolEnvironmentReady)
    expect(tools.textContent).not.toContain(en.toolEnvironmentMissing)
  })

  it('keeps polling when a poll read is overtaken by a newer read that fails', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    let answerPoll: (value: Toolchain) => void = () => {}
    api.getPluginToolchain
      .mockResolvedValueOnce(readyToolchain({ tool_environment: 'missing' }))
      .mockReturnValueOnce(new Promise<Toolchain>((resolve) => { answerPoll = resolve }))
      .mockRejectedValueOnce(new Error('temporarily unavailable'))
      .mockResolvedValue(readyToolchain({ tool_environment: 'ready' }))
    api.preparePluginToolEnvironment.mockResolvedValue(preparing)
    const container = await mount()
    await openPublish(container)
    const tools = page('toolchain')
    await click(en.toolEnvironmentPrepare)
    await new Promise((resolve) => setTimeout(resolve, 2_300)) // the poll read is pending
    await click(en.publishRefresh) // a newer read, which fails
    await settle()
    answerPoll(readyToolchain({ tool_environment: 'preparing' })) // dropped: overtaken
    await settle()
    expect(tools.textContent).toContain(en.toolEnvironmentMissing)
    await new Promise((resolve) => setTimeout(resolve, 2_300))
    await settle()
    expect(tools.textContent).toContain(en.toolEnvironmentReady)
  }, 10_000)

  it('does not count an overtaken poll failure toward the polling limit', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    let failPoll: (error: Error) => void = () => {}
    const unavailable = new Error('temporarily unavailable')
    api.getPluginToolchain
      .mockResolvedValueOnce(readyToolchain({ tool_environment: 'preparing' }))
      .mockRejectedValueOnce(unavailable)
      .mockRejectedValueOnce(unavailable)
      .mockRejectedValueOnce(unavailable)
      .mockRejectedValueOnce(unavailable)
      .mockReturnValueOnce(new Promise<Toolchain>((_, reject) => { failPoll = reject })) // poll 5
      .mockResolvedValueOnce(readyToolchain({ tool_environment: 'preparing' })) // Refresh
      .mockResolvedValue(readyToolchain({ tool_environment: 'ready' }))
    const container = await mount()
    await openPublish(container)
    const tools = page('toolchain')
    // Four failed polls, and the fifth one is the pending read: 1 load + 5 polls.
    await vi.waitFor(() => expect(api.getPluginToolchain).toHaveBeenCalledTimes(6), { timeout: 14_000, interval: 20 })
    await click(en.publishRefresh)
    expect(api.getPluginToolchain).toHaveBeenCalledTimes(7)
    await settle()
    failPoll(unavailable) // overtaken by Refresh: not a fifth failure
    await settle()
    await new Promise((resolve) => setTimeout(resolve, 2_300))
    await settle()
    expect(tools.textContent).toContain(en.toolEnvironmentReady)
  }, 25_000)

  it('polls the toolchain when it loads while the environment is preparing', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    api.getPluginToolchain
      .mockResolvedValueOnce(readyToolchain({ tool_environment: 'preparing' }))
      .mockResolvedValue(readyToolchain({ tool_environment: 'ready' }))
    const container = await mount()
    await openPublish(container)
    const tools = page('toolchain')
    expect(tools.textContent).toContain(en.toolEnvironmentPreparing)
    await new Promise((resolve) => setTimeout(resolve, 2_300))
    await settle()
    expect(api.getPluginToolchain.mock.calls.length).toBeGreaterThanOrEqual(2)
    expect(tools.textContent).toContain(en.toolEnvironmentReady)
  })

  it('lists uncommitted files and recent commits on the repository page', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({
        repository: { worktree_clean: false, dirty_paths: ['main.py', 'notes.txt'], head: 'abc1234def' },
        workspace: {
          changes: [
            { path: 'main.py', kind: 'modified' },
            { path: 'notes.txt', kind: 'untracked' },
          ],
          changes_total: 2,
          commits: [
            { sha: 'abc1234def', author: 'Dev', timestamp: 1_700_000_000, subject: 'local work', pushed: false },
            { sha: 'fff0000aaa', author: 'Dev', timestamp: 1_699_000_000, subject: 'first', pushed: true },
          ],
          ahead: 1,
          behind: 0,
        },
      })
    )
    const container = await mount()
    await openPublish(container)
    const workspace = page('repository').querySelector('.authoring-workspace')!
    expect(workspace.textContent).toContain(en.workspaceTitle)
    expect(workspace.textContent).toContain('main.py')
    expect(workspace.textContent).toContain(en.workspaceChangeModified)
    expect(workspace.textContent).toContain(en.workspaceChangeUntracked)
    expect(workspace.textContent).toContain('1 commit(s) not pushed')
    const commits = [...workspace.querySelectorAll('.authoring-workspace__commits li')]
    expect(commits.map((item) => item.querySelector('.authoring-workspace__subject')!.textContent)).toEqual([
      'local work',
      'first',
    ])
    expect(commits[0]!.textContent).toContain('abc1234')
    expect(commits[0]!.textContent).toContain('HEAD')
    expect(commits[0]!.textContent).toContain(en.workspaceNotPushed)
    expect(commits[1]!.textContent).not.toContain(en.workspaceNotPushed)
  })

  it('explains every page for beginners, with the project filled into its commands', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    const container = await mount()
    await openPublish(container)
    for (const id of ['toolchain', 'repository', 'verify', 'submission', 'release', 'market']) {
      const guide = page(id).querySelector('.authoring-guide')
      expect(guide, `guide on ${id}`).toBeTruthy()
      expect(guide!.querySelector('.authoring-guide__summary')!.textContent!.length).toBeGreaterThan(40)
      expect(guide!.querySelectorAll('.authoring-guide__section').length).toBeGreaterThan(1)
    }
    const repository = page('repository').querySelector('.authoring-guide')!.textContent
    expect(repository).toContain('git init -b main')
    expect(repository).toContain('git push -u origin HEAD')
    expect(repository).toContain('n.e.k.o_plugin_hello_world')
    expect(page('release').querySelector('.authoring-guide')!.textContent).toContain('v0.2.0')
    expect(page('verify').querySelector('.authoring-guide')!.textContent).toContain(
      'https://github.com/owner/hello_world/actions'
    )
    // Unfilled placeholders never leak into the text.
    expect(container.querySelector('.authoring-publish')!.textContent).not.toMatch(/\{(repo|tag|version|branch|firstPush|pluginId|dirArg)\}/)
  })

  it('fills the guide commands with the branch the server quoted', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({ repository: { branch: 'feat;$(x)', branch_argument: "'feat;$(x)'" } })
    )
    const container = await mount()
    await openPublish(container)
    const commands = [...page('repository').querySelectorAll('.authoring-guide-command code')].map(
      (node) => node.textContent
    )
    expect(commands).toContain("git init -b 'feat;$(x)'")
    // HEAD stands for the branch: its name is never typed.
    expect(commands).toContain('git push -u origin HEAD')
    expect(commands).toContain('uv run neko-plugin setup-repo /work/hello_world --upgrade-github-actions')
    expect(page('repository').querySelector('.authoring-guide')!.textContent).not.toContain('origin feat;$(x)')
    expect(page('repository').querySelector('.authoring-guide-command__note')).toBeNull()
  })

  it.each([
    ['$(calc)', 'PowerShell would run $(calc)'],
    ['a%PATH%&calc&', 'cmd would expand %PATH% and split at &'],
  ])('asks to rename what no quoting keeps literal (%s), without its raw value', async (name) => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    // The server sends no argument for a value it cannot quote.
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({ repository: { branch: name, branch_argument: null }, plugin_dir_argument: null })
    )
    const container = await mount()
    await openPublish(container)
    const figures = [...page('repository').querySelectorAll('.authoring-guide-command')]
    const byCommand = (command: string) => figures.find((node) => node.querySelector('code')!.textContent === command)!
    // A name to rename only exists in a repository, so the note sits on the push.
    expect(byCommand('git push -u origin HEAD').querySelector('.authoring-guide-command__note')!.textContent).toBe(
      en.publishGuideBranchUnsafe
    )
    expect(byCommand('git init -b main').querySelector('.authoring-guide-command__note')).toBeNull()
    expect(
      byCommand('uv run neko-plugin setup-repo "<plugin directory>" --upgrade-github-actions').querySelector(
        '.authoring-guide-command__note'
      )!.textContent
    ).toBe(en.publishGuideDirUnsafe)
    expect(page('repository').querySelector('.authoring-guide')!.textContent).not.toContain('calc')
  })

  it('opens the page a blocker dialog points to', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    await click('Next: Market version')
    await click(en.publishRunMarket)
    await settle()
    await click('Go to step 4: GitHub Release', { last: true })
    await settle()
    const shown = steps().filter((item) => (item as HTMLElement).style.display !== 'none')
    expect(shown.map((item) => item.getAttribute('data-step'))).toEqual(['release'])
  })

  it('shows the server reason after a refused publish', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    api.startPluginProjectPublish.mockRejectedValue({
      response: {
        data: {
          detail: { code: 'PUBLISH_NOT_READY', message: 'release assets are incomplete: a.zip' },
        },
      },
    })
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    await click(en.publishRunGithub)
    await settle()
    await click(en.publishConfirmTitle, { last: true })
    await settle()
    // The refusal shows in the step whose button was pressed.
    const text = steps()[3]!.textContent
    expect(text).toContain(en.publishNotReady)
    expect(text).toContain('release assets are incomplete: a.zip')
  })

  it('offers repository creation only when there is no origin at all', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({
        repository: { origin_url: null, github_repository: null, upstream: null, head_pushed: null },
        remote: null,
      })
    )
    const container = await mount()
    await openPublish(container)
    expect(buttons(en.publishCreateRepo)).toHaveLength(1)
    expect(steps()[0]!.textContent).toContain(en.publishRepoNoGithub)
    await click(en.publishRunGithubMarket)
    await settle()
    expect(messageBox()?.textContent).toContain(en.publishRepoNoGithub)
    expect(api.startPluginProjectPublish).not.toHaveBeenCalled()
  })

  it('names a non-GitHub origin instead of offering to create a repository', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({
        repository: { origin_url: 'https://gitee.com/owner/hello_world.git', github_repository: null },
        remote: null,
      })
    )
    const container = await mount()
    await openPublish(container)
    expect(buttons(en.publishCreateRepo)).toHaveLength(0)
    expect(steps()[0]!.textContent).toContain(
      'origin points to https://gitee.com/owner/hello_world.git, which is not a GitHub repository.'
    )
  })

  it.each([
    [
      'release.yml is outdated',
      publishStatus({ actions: { [RELEASE_WORKFLOW_PATH]: 'UPGRADE' } }),
      en.publishRepoReleaseWorkflow,
    ],
    [
      'the local tag is on another commit',
      publishStatus({ repository: { tag_exists: true, tag_at_head: false } }),
      'Local tag v0.2.0 already points at another commit; bump the version.',
    ],
    [
      'the worktree is dirty',
      publishStatus({ repository: { worktree_clean: false, dirty_paths: ['main.py', 'a.txt'] } }),
      'Uncommitted changes: main.py, a.txt. Commit them first.',
    ],
    [
      'the branch has no upstream',
      // The command comes from the server; HEAD stands for the branch.
      // Names beside the command are the server-quoted ones.
      publishStatus({
        repository: {
          branch: 'feat;$(x)',
          branch_argument: "'feat;$(x)'",
          upstream: null,
          upstream_argument: null,
          head_pushed: null,
          push_command: 'git push -u origin HEAD',
        },
      }),
      "Branch 'feat;$(x)' has no upstream; run git push -u origin HEAD.",
    ],
    [
      'the branch has no upstream and a name no quoting keeps literal',
      publishStatus({
        repository: {
          branch: 'a%PATH%&calc&',
          branch_argument: null,
          upstream: null,
          upstream_argument: null,
          head_pushed: null,
          push_command: 'git push -u origin HEAD',
        },
      }),
      'The current branch has no upstream; run git push -u origin HEAD.',
    ],
    [
      'the upstream is not on origin',
      publishStatus({
        repository: {
          upstream: 'fork/main',
          upstream_argument: 'fork/main',
          head_pushed: false,
          push_command: 'git push -u origin HEAD',
        },
      }),
      'Branch main tracks fork/main, not origin; run git push -u origin HEAD.',
    ],
    [
      'the upstream is not on origin and has a name no quoting keeps literal',
      publishStatus({
        repository: {
          upstream: 'fork/$(calc)',
          upstream_argument: null,
          head_pushed: false,
          push_command: 'git push -u origin HEAD',
        },
      }),
      'The current branch does not track a branch on origin; run git push -u origin HEAD.',
    ],
    [
      'the origin branch name cannot be quoted',
      // No command and no raw name to paste.
      publishStatus({
        repository: { upstream: 'origin/a%PATH%&calc&', head_pushed: false, push_command: null },
      }),
      'HEAD is not pushed to its origin branch, and that branch name cannot be typed safely into a terminal; push to an origin branch with a plain name instead.',
    ],
    [
      'HEAD is detached',
      publishStatus({ repository: { detached: true, branch: null, head_pushed: null } }),
      en.publishRepoDetached,
    ],
    [
      'the repository is private',
      publishStatus({ remote: { visibility: 'private' } }),
      en.publishRepoNotPublic,
    ],
  ])('refuses the GitHub publish with the reason when %s', async (_, status, detail) => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(status)
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    expect(steps()[0]!.textContent).toContain(en.publishStatusTodo)
    expect(steps()[0]!.textContent).toContain(detail)
    await click(en.publishRunGithub)
    await settle()
    expect(messageBox()?.textContent).toContain(en.publishBlockedTitle)
    expect(messageBox()?.textContent).toContain(detail)
    expect(messageBox()?.textContent).not.toContain(en.publishContinueAnyway)
    expect(api.startPluginProjectPublish).not.toHaveBeenCalled()
  })

  it('reports local git problems even when GitHub cannot be read', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(
      publishStatus({
        repository: { worktree_clean: false, dirty_paths: ['main.py'] },
        remote: {
          reachable: false,
          visibility: 'unknown',
          verify: 'unknown',
          release: { state: 'unknown', missing_assets: [], workflow: 'unknown' as const, ready: false },
          tag: 'unknown',
        },
      })
    )
    approvedSubmission()
    const container = await mount()
    const pane = await openPublish(container)
    const [repository, verify, , release] = steps()
    expect(pane.textContent).toContain(en.publishRemoteUnreachable)
    expect(repository!.textContent).toContain('Uncommitted changes: main.py. Commit them first.')
    expect(repository!.className).toContain('authoring-publish-step--current')
    expect(verify!.textContent).toContain(en.publishRemoteUnknown)
    expect(release!.textContent).toContain(en.publishRemoteUnknown)
  })

  it.each([
    ['failure', en.publishVerifyFailed, en.publishStatusTodo],
    ['running', en.publishVerifyRunning, en.publishStatusWaiting],
    ['not_run', en.publishVerifyNotRun, en.publishStatusTodo],
    ['missing', en.publishVerifyMissing, en.publishStatusTodo],
  ] as const)('explains a verify state of %s', async (verify, detail, label) => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus({ remote: { verify } }))
    const container = await mount()
    await openPublish(container)
    expect(steps()[1]!.textContent).toContain(detail)
    expect(steps()[1]!.textContent).toContain(label)
  })

  it('explains a missing release whose tag is already on GitHub', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus({ remote: { tag: 'elsewhere' } }))
    approvedSubmission()
    const container = await mount()
    await openPublish(container)
    expect(steps()[3]!.textContent).toContain(
      'Tag v0.2.0 on GitHub points at another commit; bump the version.'
    )
  })

  it('refresh bypasses the cache, re-reads the task and keeps the last status on error', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    const container = await mount()
    await openPublish(container)
    expect(api.getPluginProjectPublishTask).toHaveBeenCalledOnce()
    await click(en.publishRefresh)
    expect(api.getPluginProjectPublishStatus).toHaveBeenLastCalledWith('p1', true)
    expect(api.getPluginProjectPublishTask).toHaveBeenCalledTimes(2)
    api.getPluginProjectPublishStatus.mockRejectedValue(new Error('server down'))
    await click(en.publishRefresh)
    expect(container.querySelector('.authoring-publish')!.textContent).toContain('server down')
    expect(steps()).toHaveLength(5)
  })

  it('reloads the status when the publish tab is opened again', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    const container = await mount()
    await openPublish(container)
    expect(api.getPluginProjectPublishStatus).toHaveBeenCalledOnce()
    await openTab(container, 0)
    await openPublish(container)
    expect(api.getPluginProjectPublishStatus).toHaveBeenCalledTimes(2)
    expect(api.getPluginProjectPublishStatus).toHaveBeenLastCalledWith('p1', false)
  })

  it('runs a reload requested during a read once that read ends', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    let resolve!: (value: PublishStatus) => void
    api.getPluginProjectPublishStatus
      .mockReturnValueOnce(new Promise((done) => (resolve = done)))
      .mockResolvedValue(publishStatus({ remote: { verify: 'failure' } }))
    const container = await mount()
    await openPublish(container)
    await openTab(container, 0)
    await openPublish(container)
    // The second read waits for the first instead of being dropped.
    expect(api.getPluginProjectPublishStatus).toHaveBeenCalledOnce()
    resolve(publishStatus())
    await flush()
    expect(api.getPluginProjectPublishStatus).toHaveBeenCalledTimes(2)
    expect(steps()[1]!.textContent).toContain(en.publishVerifyFailed)
  })

  it('shows an earlier failed run collapsed, with when it ran', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    api.getPluginProjectPublishTask.mockResolvedValue(
      publishTask({ status: 'failed', message: '[FAIL] old', log: ['[FAIL] old'], finished_at: 1_700_000_000 })
    )
    const container = await mount()
    await openPublish(container)
    const section = container.querySelector('.authoring-publish-task')!
    expect(section.textContent).toContain(en.publishTaskFailed)
    expect(section.textContent).toContain('Last run ·')
    expect(section.querySelector('details')!.open).toBe(false)
  })

  it('keeps polling through a transient error and drops a task the server forgot', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    api.getPluginProjectPublishTask
      .mockResolvedValueOnce(publishTask({ status: 'running' }))
      .mockRejectedValueOnce(new Error('network'))
      .mockRejectedValueOnce(taskNotFound)
    const container = await mount()
    await openPublish(container)
    expect(buttons(en.publishCancelTask)).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(3000)
    await flush()
    // A failed poll is retried, and the running task stays on screen meanwhile.
    expect(api.getPluginProjectPublishTask).toHaveBeenCalledTimes(2)
    expect(container.querySelector('.authoring-publish-task')?.textContent).toContain(
      en.publishTaskRunning
    )
    await vi.advanceTimersByTimeAsync(3000)
    await flush()
    expect(api.getPluginProjectPublishTask).toHaveBeenCalledTimes(3)
    expect(container.querySelector('.authoring-publish-task')).toBeNull()
    expect(buttons(en.publishCancelTask)).toHaveLength(0)
    expect(api.getPluginProjectPublishStatus).toHaveBeenLastCalledWith('p1', true)
  })

  it('runs the pre-release check in the verify step and renders the CI gate report', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus())
    api.precheckPluginProject.mockResolvedValue({
      plugin_id: listed.plugin_id,
      version: listed.version,
      plugin_dir: listed.source_dir,
      passed: false,
      ruff_version: '0.12.4',
      environment_issues: [['warning', 'git working tree has uncommitted changes']],
      stages: [
        { name: 'lint', passed: true, output: '' },
        { name: 'sync', passed: false, output: 'vendor drift' },
      ],
    })
    const container = await mount()
    const publish = await openPublish(container)
    await click(en.precheckRun)
    expect(api.precheckPluginProject).toHaveBeenCalledWith('p1')
    expect(publish.querySelector('[data-step="verify"] .authoring-precheck')).toBeTruthy()
    const precheck = container.querySelector('.authoring-precheck')!
    expect(precheck.textContent).toContain(en.precheckStageFailed)
    expect(precheck.textContent).toContain(en.precheckSeverityWarning)
    const pane = precheck
    expect(pane.textContent).toContain(en.precheckFailed)
    expect(pane.textContent).toContain(en.precheckStageSync)
    expect(pane.textContent).toContain('vendor drift')
    // The gate after the failing one is reported as skipped, not run.
    expect(pane.textContent).toContain(en.precheckSkipped)
    expect(pane.textContent).toContain(en.precheckEnv)
    expect(pane.textContent).toContain('git working tree has uncommitted changes')
  })

  it('saves editable metadata and refreshes the project details', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    const updated = {
      ...listed,
      name: 'Renamed plugin',
      version: '0.3.0',
      author: 'New author',
      description: 'New description',
    }
    api.updatePluginProjectMetadata.mockResolvedValue(updated)
    const container = await mount()
    await click('Edit')
    await fill('project-metadata-name', updated.name)
    await fill('project-metadata-version', updated.version)
    await fill('project-metadata-author', updated.author)
    await fill('project-metadata-description', updated.description)
    await click('Save')
    expect(api.updatePluginProjectMetadata).toHaveBeenCalledExactlyOnceWith('p1', {
      name: updated.name,
      version: updated.version,
      author: updated.author,
      description: updated.description,
    })
    expect(container.querySelector('.authoring-header h2')?.textContent).toBe(updated.name)
    expect(container.querySelector('.authoring-details-panel')?.textContent).toContain(
      updated.description
    )
    expect(container.querySelector('#project-metadata-name')).toBeNull()
  })

  it('discards edits on cancel and retains them after a failed save', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.updatePluginProjectMetadata.mockRejectedValue(new Error('Write failed'))
    const container = await mount()
    await click('Edit')
    await fill('project-metadata-name', 'Discarded name')
    await click('Cancel')
    expect(api.updatePluginProjectMetadata).not.toHaveBeenCalled()
    await click('Edit')
    expect((container.querySelector('#project-metadata-name') as HTMLInputElement).value).toBe(
      listed.name
    )
    await fill('project-metadata-name', 'Retained draft')
    await click('Save')
    expect(container.querySelector('.authoring-details-panel')?.textContent).toContain(
      'Write failed'
    )
    expect((container.querySelector('#project-metadata-name') as HTMLInputElement).value).toBe(
      'Retained draft'
    )
    expect(container.querySelector('.authoring-header h2')?.textContent).toBe(listed.name)
  })

  it('offers no plugin page for a project the runtime did not load', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([{ ...listed, loaded: false }])
    await mount()
    expect(document.body.textContent).toContain(en.notLoaded)
    expect(buttons(en.openPluginPage)).toHaveLength(0)
  })

  it('says why the runtime did not load a readable project', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([
      {
        ...listed,
        loaded: false,
        problem: 'id_taken',
        error: "Plugin ID 'hello_world' is provided by D:/plugins/hello_world/plugin.toml",
      },
    ])
    const container = await mount()
    expect(document.body.textContent).toContain(en.unloadedIdTaken.replace('{id}', 'hello_world'))
    expect(container.querySelector('details.authoring-diagnostic')!.textContent).toContain(
      'D:/plugins/hello_world/plugin.toml'
    )
  })

  it('does not blame a valid project when the plugin system is off', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([
      { ...listed, loaded: false, problem: 'runtime_inactive', error: null },
    ])
    const container = await mount()
    const notice = container.querySelector('.authoring-details .el-alert')!
    expect(notice.textContent).toContain(en.unloadedRuntimeInactive)
    expect(notice.textContent).not.toContain('plugin.toml')
    // Informational, not a warning about the project.
    expect(notice.className).toContain('el-alert--info')
    expect(container.querySelector('.authoring-header')!.textContent).toContain(
      en.statusRuntimeInactive
    )
    expect(container.querySelector('details.authoring-diagnostic')).toBeNull()
  })

  it('builds the project package from its source and downloads it', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([{ ...listed, loaded: false }])
    api.buildPluginCli.mockResolvedValue({
      built: [{ package_path: 'D:/packages/hello_world.neko-plugin' }],
      built_count: 1,
      failed: [],
      failed_count: 0,
      ok: true,
    })
    await mount()
    await click(en.buildPackage)
    expect(api.buildPluginCli).toHaveBeenCalledWith({
      mode: 'single',
      plugin_ref: { root_id: 'project', directory_name: 'hello_world' },
    }, { timeout: 300_000 })
    expect(api.downloadPluginPackage).toHaveBeenCalledWith('D:/packages/hello_world.neko-plugin')
    await settle()
    expect(document.body.textContent).toContain(en.buildPackageDone)
  })

  it.each([
    ['E:/Projects/hello-world'],
    ['E:\\Projects\\hello-world'],
  ])('builds a kebab-case project folder (source_dir=%s)', async (sourceDir) => {
    // A cloned repository keeps its kebab-case folder while the plugin ID stays
    // snake_case; the CLI resolves projects by folder name, not by ID.
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([{ ...listed, source_dir: sourceDir }])
    api.buildPluginCli.mockResolvedValue({
      built: [{ package_path: 'D:/packages/hello-world.neko-plugin' }],
      built_count: 1,
      failed: [],
      failed_count: 0,
      ok: true,
    })

    await mount()
    await click(en.buildPackage)

    expect(api.buildPluginCli).toHaveBeenCalledWith({
      mode: 'single',
      plugin_ref: { root_id: 'project', directory_name: 'hello-world' },
    }, { timeout: 300_000 })
  })

  it('reports a failed build and downloads nothing', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.buildPluginCli.mockResolvedValue({
      built: [],
      built_count: 0,
      failed: [{ plugin: 'hello_world', error: 'entry module is missing' }],
      failed_count: 1,
      ok: false,
    })
    await mount()
    await click(en.buildPackage)
    await settle()
    expect(api.downloadPluginPackage).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain(`${en.buildPackageFailed} entry module is missing`)
  })

  it('localizes plugin ID conflicts when adding a project', async () => {
    api.pickProjectDirectory.mockResolvedValueOnce('D:/Existing/plugin')
    api.registerPluginProject.mockRejectedValue({
      response: { data: { detail: { code: 'PROJECT_PLUGIN_ID_CONFLICT', message: 'raw' } } },
    })
    await mount()
    await click(en.addExisting)
    await settle()
    expect(document.body.textContent).toContain(en.projectPluginIdConflict)
  })

  it.each([
    ['GIT_INIT_FAILED', en.gitInitFailed],
    ['PROJECT_REGISTER_FAILED', en.projectRegisterFailed],
  ])('shows a localized message for %s', async (code, message) => {
    api.createPluginProject.mockRejectedValue({
      response: { data: { detail: { code, message: 'raw diagnostic' } } },
    })
    await mount()
    await click('New plugin')
    await fill('authoring-parent', 'E:/Projects')
    await fill('authoring-name', created.name)
    await fill('authoring-id', created.plugin_id)
    await click('Preview project')
    await click('Create plugin')
    expect(document.body.textContent).toContain(message)
    expect(document.body.textContent).not.toContain('raw diagnostic')
  })

  it('adds an existing folder, and does nothing when the picker is cancelled', async () => {
    await mount()
    api.pickProjectDirectory.mockResolvedValueOnce(null)
    await click(en.addExisting)
    expect(api.registerPluginProject).not.toHaveBeenCalled()
    api.pickProjectDirectory.mockResolvedValueOnce('D:/Existing/plugin')
    api.registerPluginProject.mockResolvedValue(listed)
    api.listPluginProjects.mockResolvedValue([listed])
    await click(en.addExisting)
    expect(api.registerPluginProject).toHaveBeenCalledWith('D:/Existing/plugin')
    expect(document.querySelectorAll('.authoring-project-card')).toHaveLength(1)
  })

  it('reports list loading failures without claiming there are no projects', async () => {
    api.listPluginProjects.mockRejectedValue({
      response: { data: { detail: { code: 'PROJECT_STORE_UNREADABLE' } } },
    })
    await mount()
    expect(document.body.textContent).toContain(en.projectStoreUnreadable)
    expect(document.body.textContent).not.toContain(en.noProjects)
  })

  it('shows a loading state, not an empty list, until the first load finishes', async () => {
    let resolve!: (value: AuthoringProject[]) => void
    api.listPluginProjects.mockReturnValue(new Promise((done) => (resolve = done)))
    const container = await mount()
    expect(container.querySelector('[role="status"]')).toBeTruthy()
    expect(document.body.textContent).not.toContain(en.noProjects)
    resolve([])
    await flush()
    expect(container.querySelector('[role="status"]')).toBeNull()
    expect(document.body.textContent).toContain(en.noProjects)
  })

  it('explains when the requested project is not in the workbench', async () => {
    api.route.query = { project: 'gone' }
    api.listPluginProjects.mockResolvedValue([listed])
    const container = await mount()
    expect(document.body.textContent).toContain(en.projectNotFound)
    expect(container.querySelectorAll('.authoring-project-card')).toHaveLength(0)
    await click(en.back)
    expect(api.push).toHaveBeenCalledWith({ path: '/workbench' })
  })

  it('keeps the raw diagnostic of an invalid project behind technical details', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([
      { ...listed, status: 'invalid', error: 'Invalid TOML at line 3', name: null },
    ])
    const container = await mount()
    const details = container.querySelector('details.authoring-diagnostic')!
    expect(details.querySelector('summary')!.textContent).toBe(en.technicalDetails)
    expect(details.textContent).toContain('Invalid TOML at line 3')
    expect(document.body.textContent).toContain(en.statusInvalidHint)
  })

  it('removes a project only after confirming that it stops and files are kept', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([{ ...listed, running: true }])
    await mount()
    expect(document.body.textContent).toContain('Running')
    await click(en.removeProject)
    await settle()
    const confirmation = document.querySelector('.el-message-box')?.textContent
    expect(confirmation).toContain('A running plugin is stopped')
    expect(confirmation).toContain('are not deleted')
    expect(api.removePluginProject).not.toHaveBeenCalled()
    api.listPluginProjects.mockResolvedValue([])
    await click(en.removeProject, { last: true })
    await settle()
    expect(api.removePluginProject).toHaveBeenCalledWith('p1')
    expect(api.push).toHaveBeenCalledWith({ path: '/workbench' })
  })

  it('keeps unsaved dependency changes when the removal discard prompt is canceled', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    api.getProjectPythonPackages.mockResolvedValue(pythonPackagesSnapshot({
      requirements: [pythonRequirement('demo', {
        requirement: 'demo>=1', specifier: '>=1', installed_version: '1.2.0',
      })],
      installed: [],
      dependency_graph: { roots: [], other_roots: [], nodes: [] },
    }))
    const container = await mount()
    await openTab(container, 1)
    await click(pythonPackageMessages['en-US'].pin)
    await click(en.removeProject)
    await settle()
    expect(messageBox()?.textContent).toContain(pythonPackageMessages['en-US'].discard)
    await click('Cancel', { last: true })
    await settle()
    expect(api.removePluginProject).not.toHaveBeenCalled()
    expect(api.saveProjectPythonRequirements).not.toHaveBeenCalled()
    expect(container.querySelector('.python-package-declaration code')?.textContent).toBe(
      'demo==1.2.0'
    )
    expect(api.push).not.toHaveBeenCalled()
  })

  it('keeps the project when removal is cancelled', async () => {
    api.route.query = { project: 'p1' }
    api.listPluginProjects.mockResolvedValue([listed])
    await mount()
    await click(en.removeProject)
    await settle()
    await click('Cancel', { last: true })
    await settle()
    expect(api.removePluginProject).not.toHaveBeenCalled()
  })
})


it('retranslates a persistent creation error and type labels, and limits the author length', async () => {
  await mount()
  await click(en.newProject)
  expect((document.getElementById('authoring-author') as HTMLInputElement).maxLength).toBe(80)
  await click(en.chooseFolder)
  await fill('authoring-name', created.name)
  await fill('authoring-id', created.plugin_id)
  api.previewPluginProject.mockRejectedValue({ response: { data: { code: 'GIT_NOT_FOUND' } } })
  await click(en.next)
  expect(document.body.textContent).toContain(en.gitMissing)
  switchLocale('zh-CN')
  await flush()
  expect(document.body.textContent).toContain(authoringMessages['zh-CN'].gitMissing)
  expect(document.body.textContent).not.toContain(en.gitMissing)
  expect([...document.querySelectorAll('.el-radio__label')].map((el) => el.textContent)).toEqual(['插件', '适配器'])
})

it('translates the current project type using the shared plugin labels', async () => {
  api.route.query = { project: 'p1' }
  api.listPluginProjects.mockResolvedValue([{ ...listed, plugin_type: 'adapter' }])
  const container = await mount()
  switchLocale('zh-CN')
  await flush()
  expect(container.querySelector('.authoring-header__title')!.textContent).toContain('适配器')
})

it('explains an unavailable existing-project picker without offering a manual path', async () => {
  await mount()
  api.pickProjectDirectory.mockRejectedValue({ response: { data: { code: 'DIRECTORY_PICKER_UNAVAILABLE' } } })
  await click(en.addExisting)
  expect(document.body.textContent).toContain(en.projectPickerUnavailable)
  expect(document.body.textContent).not.toContain(en.pickerUnavailable)
  expect(api.registerPluginProject).not.toHaveBeenCalled()
  expect(document.querySelectorAll('.el-message-box__input').length).toBe(0)
})

it.each([
  ['zh-CN', 'https://project-neko.online/zh-CN/plugins/'],
  ['zh-TW', 'https://project-neko.online/zh-CN/plugins/'],
  ['en-US', 'https://project-neko.online/plugins/'],
  ['ja', 'https://project-neko.online/ja/plugins/'],
  ['ko', 'https://project-neko.online/plugins/'],
  ['ru', 'https://project-neko.online/plugins/'],
  ['es', 'https://project-neko.online/plugins/'],
  ['pt', 'https://project-neko.online/plugins/'],
] as const)('keeps native tutorial navigation for the active %s locale', async (language, url) => {
  const open = vi.spyOn(window, 'open').mockReturnValue(null)
  await mount()
  switchLocale(language)
  await flush()
  const link = buttons(authoringMessages[language].help)[0] as HTMLAnchorElement
  expect(link.tagName).toBe('A')
  expect(link.href).toBe(url)
  expect(link.target).toBe('_blank')
  expect(link.rel).toBe('noopener noreferrer')
  const event = new MouseEvent('click', { bubbles: true, cancelable: true })
  expect(link.dispatchEvent(event)).toBe(true)
  expect(event.defaultPrevented).toBe(false)
  expect(open).not.toHaveBeenCalled()
  expect(document.querySelector('.el-drawer')).toBeNull()
})

it('uses the newly applied locale when the tutorial is opened again', async () => {
  const open = vi.spyOn(window, 'open').mockReturnValue(null)
  await mount()
  expect((buttons(en.help)[0] as HTMLAnchorElement).href).toBe('https://project-neko.online/plugins/')
  await click(en.help)
  switchLocale('ja')
  await flush()
  expect((buttons(authoringMessages.ja.help)[0] as HTMLAnchorElement).href).toBe(
    'https://project-neko.online/ja/plugins/'
  )
  await click(authoringMessages.ja.help)
  expect(open).not.toHaveBeenCalled()
})

it('preserves native middle-click navigation for the tutorial in browsers', async () => {
  const open = vi.spyOn(window, 'open').mockReturnValue(null)
  await mount()
  const link = buttons(en.help)[0] as HTMLAnchorElement
  const event = new MouseEvent('auxclick', { button: 1, bubbles: true, cancelable: true })
  expect(link.dispatchEvent(event)).toBe(true)
  expect(event.defaultPrevented).toBe(false)
  expect(link.href).toBe('https://project-neko.online/plugins/')
  expect(open).not.toHaveBeenCalled()
})

it.each([
  ['click', 0],
  ['auxclick', 1],
] as const)('routes tutorial %s to the system browser in Electron', async (type, button) => {
  const openExternal = vi.fn()
  Object.defineProperty(window, 'electronShell', { value: { openExternal }, configurable: true })
  const open = vi.spyOn(window, 'open')
  try {
    await mount()
    switchLocale('zh-CN')
    await flush()
    const link = buttons(authoringMessages['zh-CN'].help)[0]!
    const event = new MouseEvent(type, { button, bubbles: true, cancelable: true })
    expect(link.dispatchEvent(event)).toBe(false)
    expect(event.defaultPrevented).toBe(true)
    expect(openExternal).toHaveBeenCalledExactlyOnceWith('https://project-neko.online/zh-CN/plugins/')
    expect(open).not.toHaveBeenCalled()
    expect(document.querySelector('.el-drawer')).toBeNull()
  } finally {
    Reflect.deleteProperty(window, 'electronShell')
  }
})

it('leaves the tutorial context menu available in Electron', async () => {
  const openExternal = vi.fn()
  Object.defineProperty(window, 'electronShell', { value: { openExternal }, configurable: true })
  const open = vi.spyOn(window, 'open')
  try {
    await mount()
    const link = buttons(en.help)[0] as HTMLAnchorElement
    const event = new MouseEvent('auxclick', { button: 2, bubbles: true, cancelable: true })
    expect(link.dispatchEvent(event)).toBe(true)
    expect(event.defaultPrevented).toBe(false)
    expect(link.href).toBe('https://project-neko.online/plugins/')
    expect(openExternal).not.toHaveBeenCalled()
    expect(open).not.toHaveBeenCalled()
  } finally {
    Reflect.deleteProperty(window, 'electronShell')
  }
})


it('shows and retranslates the repository failure fallback when the CLI returns no log', async () => {
  api.route.query = { project: 'p1' }
  api.listPluginProjects.mockResolvedValue([listed])
  api.getPluginProjectPublishStatus.mockResolvedValue(publishStatus({
    repository: { origin_url: null, github_repository: null }, remote: null,
  }))
  api.createPluginProjectRepo.mockResolvedValue({ status: 'failed', repository_url: '', log: [], finished_at: 1 })
  const container = await mount()
  await openPublish(container)
  await settle()
  await click(en.publishCreateRepo)
  expect(document.body.textContent).toContain(en.repoCreateFailed)
  switchLocale('zh-CN')
  await flush()
  expect(document.body.textContent).toContain(authoringMessages['zh-CN'].repoCreateFailed)
  expect(document.body.textContent).not.toContain(en.repoCreateFailed)
})
