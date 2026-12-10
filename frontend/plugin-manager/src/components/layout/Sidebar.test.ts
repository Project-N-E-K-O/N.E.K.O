// @vitest-environment happy-dom

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick } from 'vue'
import { getByRole, queryByRole } from '@testing-library/dom'
import { createPinia, setActivePinia } from 'pinia'
import Sidebar from './Sidebar.vue'
import { usePluginStore } from '@/stores/plugin'
import { nkFlash } from '@/motion/nkFlash'
import { acquireSidebarGuideReveal } from '@/composables/useSidebarRuntimeState'

vi.mock('@/motion/nkFlash', () => ({ nkFlash: vi.fn() }))

/** Platform navigation stays bounded; individual adapters live on the catalog page. */

vi.mock('@/i18n', () => ({
  getLocale: () => 'en-US',
  i18n: { global: { t: (key: string) => key, locale: { value: 'en-US' } } },
}))
const routeState = vi.hoisted(() => ({ path: '/', name: '', params: {} as Record<string, string> }))
vi.mock('vue-router', () => ({ useRoute: () => routeState }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))

/** 取某个标签对应那项路由链接的 `to`。 */
function linkTo(container: HTMLElement, label: string): string | null {
  const wrapper = Array.from(container.querySelectorAll<HTMLElement>('[data-to]')).find((element) =>
    element.textContent?.includes(label),
  )
  return wrapper?.getAttribute('data-to') ?? null
}

async function mountSidebar(): Promise<{ container: HTMLDivElement; unmount: () => void }> {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = usePluginStore()
  store.pluginSummaries = [
    { id: 'adapter#demo', name: '哈希适配器', type: 'adapter', status: 'running', version: '1.0.0' },
    { id: 'adapter?demo/next', name: '特殊适配器', type: 'adapter', status: 'running', version: '1.0.0' },
    { id: 'mcp_adapter', name: 'MCP 适配器', type: 'adapter', status: 'running', version: '1.0.0' },
    { id: 'adapter_demo', name: '普通适配器', type: 'adapter', status: 'running', version: '1.0.0' },
    { id: 'study_companion', name: '普通插件', type: 'plugin', status: 'running', version: '1.0.0' },
  ] as never

  const app = createApp(Sidebar)
  app.use(pinia)
  app.config.globalProperties.$t = (key: string) => key
  // router-link 的 `to` 不进 DOM（组件用了 custom + v-slot），所以换成把 to 暴露出来的桩。
  app.component(
    'router-link',
    defineComponent({
      props: { to: { type: [String, Object], required: true }, custom: Boolean },
      setup(props, { slots }) {
        return () =>
          h(
            'div',
            { 'data-to': String(props.to) },
            slots.default?.({ isActive: routeState.path.replace(/\/$/, '') === String(props.to), isExactActive: routeState.path.replace(/\/$/, '') === String(props.to), navigate: async () => { routeState.path = String(props.to) } }),
          )
      },
    }),
  )
  app.component('el-icon', defineComponent({ setup(_props, { slots }) { return () => h('span', slots.default?.()) } }))
  app.mount(container)
  for (let index = 0; index < 3; index += 1) {
    await Promise.resolve()
    await nextTick()
  }
  return { container, unmount: () => { app.unmount(); container.remove() } }
}

describe('Sidebar navigation', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    routeState.path = '/'
    routeState.name = ''
    routeState.params = {}
    vi.mocked(nkFlash).mockClear()
    const saved = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => saved.get(key) ?? null,
      setItem: (key: string, value: string) => saved.set(key, value),
      removeItem: (key: string) => saved.delete(key),
    })
  })

  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

  it('桌面侧栏可收起并恢复偏好，图标入口仍有名称', async () => {
    let mounted = await mountSidebar()
    const toggle = getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' })
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    toggle.click()
    await nextTick()
    expect(getByRole(mounted.container, 'button', { name: 'nav.expandSidebar' }).getAttribute('aria-expanded')).toBe('false')
    expect(getByRole(mounted.container, 'button', { name: 'nav.plugins' }).getAttribute('title')).toBe('nav.plugins')
    mounted.unmount()

    mounted = await mountSidebar()
    expect(getByRole(mounted.container, 'button', { name: 'nav.expandSidebar' }).getAttribute('aria-expanded')).toBe('false')
    mounted.unmount()
  })

  it('适配器分组可独立收起，隐藏的入口不在可访问树中', async () => {
    const mounted = await mountSidebar()
    const toggle = getByRole(mounted.container, 'button', { name: 'nav.adapters' })
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    getByRole(mounted.container, 'button', { name: 'nav.platformAdapters' }).focus()
    toggle.click()
    await nextTick()
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    expect(queryByRole(mounted.container, 'button', { name: 'nav.platformAdapters' })).toBeNull()
    expect(document.activeElement).toBe(toggle)
    toggle.click()
    await nextTick()
    expect(getByRole(mounted.container, 'button', { name: 'nav.platformAdapters' })).toBeTruthy()
    mounted.unmount()
  })

  it('窄屏自动使用图标导航，返回桌面保留原展开偏好并安置焦点', async () => {
    const media = new EventTarget() as MediaQueryList
    Object.defineProperty(media, 'matches', { value: false, writable: true })
    vi.spyOn(window, 'matchMedia').mockReturnValue(media)
    const mounted = await mountSidebar()
    getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' }).focus()
    Object.assign(media, { matches: true })
    media.dispatchEvent(Object.assign(new Event('change'), { matches: true }))
    await nextTick()
    expect(queryByRole(mounted.container, 'button', { name: 'nav.expandSidebar' })).toBeNull()
    expect(queryByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' })).toBeNull()
    expect(getByRole(mounted.container, 'button', { name: 'power.nav.home' }).getAttribute('title')).toBe('power.nav.home')
    expect(document.activeElement).toBe(getByRole(mounted.container, 'button', { name: 'power.nav.home' }))
    Object.assign(media, { matches: false })
    media.dispatchEvent(Object.assign(new Event('change'), { matches: false }))
    await nextTick()
    expect(getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' }).getAttribute('aria-expanded')).toBe('true')
    mounted.unmount()
  })

  it('存储被拒绝时仍可展开收起和访问原导航', async () => {
    vi.stubGlobal('localStorage', {
      getItem: () => { throw new DOMException('Access denied', 'SecurityError') },
      setItem: () => { throw new DOMException('Access denied', 'SecurityError') },
    })
    const mounted = await mountSidebar()
    getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' }).click()
    await nextTick()
    expect(getByRole(mounted.container, 'button', { name: 'nav.expandSidebar' }).getAttribute('aria-expanded')).toBe('false')
    getByRole(mounted.container, 'button', { name: 'nav.expandSidebar' }).click()
    await nextTick()
    expect(getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' })).toBeTruthy()
    mounted.unmount()
  })

  it('保留主入口顺序与路径，展开子分组后完整呈现子路由，折叠后详情页仍标记插件管理为当前页', async () => {
    routeState.path = '/plugins/demo'
    const mounted = await mountSidebar()
    // 默认仅展开当前所在分组（插件管理），其余分组保持收起态
    expect(Array.from(mounted.container.querySelectorAll('[data-to]')).slice(0, 11).map((element) => element.getAttribute('data-to'))).toEqual([
      '/', '/familiars/space', '/familiars/runtime',
      '/plugins', '/plugins/_overview', '/plugins/_privacy', '/plugins/_forge',
      '/knowledge', '/model-api', '/runs', '/logs/_server',
    ])
    // 点击展开其余两组子菜单，验证全部 13 个静态入口保持规范顺序
    mounted.container.querySelector<HTMLButtonElement>('[data-submenu-toggle="/familiars/space"]')!.click()
    mounted.container.querySelector<HTMLButtonElement>('[data-submenu-toggle="/familiars/runtime"]')!.click()
    await nextTick()
    expect(Array.from(mounted.container.querySelectorAll('[data-to]')).slice(0, 13).map((element) => element.getAttribute('data-to'))).toEqual([
      '/', '/familiars/space', '/familiars/commissions', '/familiars/runtime', '/familiars/mcp',
      '/plugins', '/plugins/_overview', '/plugins/_privacy', '/plugins/_forge', '/knowledge', '/model-api', '/runs', '/logs/_server',
    ])
    expect(getByRole(mounted.container, 'button', { name: 'nav.plugins' }).getAttribute('aria-current')).toBe('page')
    getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' }).click()
    await nextTick()
    expect(getByRole(mounted.container, 'button', { name: 'nav.plugins' }).getAttribute('aria-current')).toBe('page')
    expect(getByRole(mounted.container, 'button', { name: 'nav.plugins' }).getAttribute('data-yui-guide-id')).toBe('sidebar-plugins')
    mounted.unmount()
  })

  it('插件下面的子项是当前页时，「插件管理」本身不标成当前页', async () => {
    routeState.path = '/plugins/_overview'
    const mounted = await mountSidebar()
    expect(getByRole(mounted.container, 'button', { name: 'power.nav.overview' }).getAttribute('aria-current')).toBe('page')
    expect(getByRole(mounted.container, 'button', { name: 'nav.plugins' }).getAttribute('aria-current')).toBeNull()
    expect(getByRole(mounted.container, 'button', { name: 'authoring.title' }).getAttribute('aria-current')).toBeNull()
    expect(getByRole(mounted.container, 'button', { name: 'power.nav.overview' }).getAttribute('data-yui-guide-id')).toBe('sidebar-dashboard')
    // 处于子页面时点击父分组折叠箭头也能正常收起并标记父级高亮
    const overviewParentToggle = mounted.container.querySelector<HTMLButtonElement>('[data-submenu-toggle="/plugins"]')!
    overviewParentToggle.click()
    await nextTick()
    expect(overviewParentToggle.getAttribute('aria-expanded')).toBe('false')
    expect(getByRole(mounted.container, 'button', { name: 'nav.plugins' }).classList.contains('nav-item--child-active')).toBe(true)
    mounted.unmount()

    routeState.path = '/plugins/_privacy'
    const privacy = await mountSidebar()
    expect(getByRole(privacy.container, 'button', { name: 'nav.privacy' }).getAttribute('aria-current')).toBe('page')
    expect(getByRole(privacy.container, 'button', { name: 'nav.plugins' }).getAttribute('aria-current')).toBeNull()
    privacy.unmount()

    // 插件自己的 id 可以以下划线开头：它的详情页仍算在「插件管理」下面。
    routeState.path = '/plugins/_demo'
    const detail = await mountSidebar()
    expect(getByRole(detail.container, 'button', { name: 'nav.plugins' }).getAttribute('aria-current')).toBe('page')
    expect(getByRole(detail.container, 'button', { name: 'power.nav.overview' }).getAttribute('aria-current')).toBeNull()
    detail.unmount()

    // 首页只在根路径上是当前页；使魔空间不因为别的 /familiars 路径被标上。
    routeState.path = '/familiars/runtime'
    const other = await mountSidebar()
    expect(getByRole(other.container, 'button', { name: 'power.nav.runtime' }).getAttribute('aria-current')).toBe('page')
    expect(getByRole(other.container, 'button', { name: 'power.nav.space' }).getAttribute('aria-current')).toBeNull()
    expect(getByRole(other.container, 'button', { name: 'power.nav.home' }).getAttribute('aria-current')).toBeNull()
    other.unmount()

    // 「委托」「MCP 工具」各是自己的页面：不把上面那一项也标成当前页，且子页自动展开所属父分组。
    routeState.path = '/familiars/mcp'
    const mcp = await mountSidebar()
    expect(getByRole(mcp.container, 'button', { name: 'power.nav.mcp' }).getAttribute('aria-current')).toBe('page')
    expect(getByRole(mcp.container, 'button', { name: 'power.nav.runtime' }).getAttribute('aria-current')).toBeNull()
    expect(queryByRole(mcp.container, 'button', { name: 'power.nav.commissions' })).toBeNull()
    mcp.unmount()
  })

  it('平台总览与 MCP 平级，平台条目不无限追加到侧栏', async () => {
    const mounted = await mountSidebar()
    expect(linkTo(mounted.container, 'nav.platformAdapters')).toBe('/adapters')
    expect(linkTo(mounted.container, 'MCP 适配器')).toBe('/adapter/mcp_adapter/ui')
    expect(linkTo(mounted.container, '普通适配器')).toBeNull()
    expect(linkTo(mounted.container, '特殊适配器')).toBeNull()
    expect(linkTo(mounted.container, 'nav.qqOfficial')).toBeNull()
    mounted.unmount()
  })

  it.each(['/adapters', '/adapters/qq-official', '/adapter/adapter%23demo/ui'])('平台子页 %s 高亮总览入口', async (path) => {
    routeState.path = path
    routeState.name = path.startsWith('/adapter/') ? 'AdapterUI' : ''
    routeState.params = { id: 'adapter#demo' }
    const mounted = await mountSidebar()
    expect(getByRole(mounted.container, 'button', { name: 'nav.platformAdapters' }).getAttribute('aria-current')).toBe('page')
    mounted.unmount()
  })

  it.each(['/adapter/mcp_adapter/ui', '/adapter/mcp_adapter/ui/'])('MCP route %s only marks its own entry', async (path) => {
    routeState.path = path
    routeState.name = 'AdapterUI'
    routeState.params = { id: 'mcp_adapter' }
    const mounted = await mountSidebar()
    expect(getByRole(mounted.container, 'button', { name: 'nav.platformAdapters' }).getAttribute('aria-current')).not.toBe('page')
    expect(getByRole(mounted.container, 'button', { name: 'MCP 适配器' }).getAttribute('aria-current')).toBe('page')
    mounted.unmount()
  })

  it.each([
    ['nav.platformAdapters', '/adapters'],
    ['MCP 适配器', '/adapter/mcp_adapter/ui'],
  ])('adapter click %s uses its actual target for navigation feedback', async (label, path) => {
    routeState.path = '/plugins'
    const mounted = await mountSidebar()
    const button = getByRole(mounted.container, 'button', { name: label })
    button.click()
    await nextTick()
    expect(routeState.path).toBe(path)
    expect(nkFlash).toHaveBeenCalledWith(button)
    mounted.unmount()
  })

  it('非 adapter 类型的插件不进适配器分组' , async () => {
    const mounted = await mountSidebar()

    expect(linkTo(mounted.container, '普通插件')).toBeNull()
    mounted.unmount()
  })

  it('选项B：二级菜单支持点击展开/收起且绝不隐藏；顶层可排序并收纳进侧栏「更多」，教程与窄屏均直达可用', async () => {
    const waitForEditor = async (container: HTMLElement) => {
      await vi.waitFor(() => {
        expect(container.querySelector('.nav-editor')).toBeTruthy()
      })
    }

    routeState.path = '/plugins'
    let mounted = await mountSidebar()

    // 二级菜单：当前在插件管理，子菜单默认展开；点小箭头可原地收起/再展开
    const pluginsToggle = mounted.container.querySelector<HTMLButtonElement>('[data-submenu-toggle="/plugins"]')!
    expect(pluginsToggle.getAttribute('aria-expanded')).toBe('true')
    expect(mounted.container.querySelector('[data-submenu-for="/plugins"]')).toBeTruthy()
    pluginsToggle.click()
    await nextTick()
    expect(pluginsToggle.getAttribute('aria-expanded')).toBe('false')
    expect(mounted.container.querySelector('[data-submenu-for="/plugins"]')).toBeNull()
    pluginsToggle.click()
    await nextTick()
    expect(mounted.container.querySelector('[data-submenu-for="/plugins"]')).toBeTruthy()

    // 进入自定义编辑态：仅 8 个顶层模块可改序或收纳至「更多」，不包含任何子菜单隐藏按钮
    mounted.container.querySelector<HTMLButtonElement>('[data-testid="sidebar-customize-toggle"]')!.click()
    await waitForEditor(mounted.container)

    const editGroups = () => Array.from(mounted.container.querySelectorAll<HTMLElement>('.nav-edit-group'))
    expect(editGroups().length).toBe(8)
    expect(mounted.container.querySelectorAll('[data-child-path]').length).toBe(0)

    // 键盘下移首组（首页与使魔空间互换），再在「运行记录」上连续两次 ↑ 验证焦点保留且连移两格
    editGroups()[0]!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
    await nextTick()
    expect(editGroups()[1]!.getAttribute('data-group-id')).toBe('/')

    const runsCard = () => mounted.container.querySelector<HTMLElement>('[data-group-id="/runs"]')!
    runsCard().focus()
    runsCard().dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true }))
    await nextTick()
    expect(document.activeElement).toBe(runsCard())
    runsCard().dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true }))
    await nextTick()
    expect(document.activeElement).toBe(runsCard())
    expect(editGroups()[4]!.getAttribute('data-group-id')).toBe('/runs')

    // 将顶层模块「服务器日志」收纳进「更多」并验证焦点交接至相邻模块卡片
    mounted.container.querySelector<HTMLButtonElement>('[data-group-id="/logs/_server"] .nav-edit-btn--tuck')!.click()
    await nextTick()
    expect(editGroups().length).toBe(7)
    expect(mounted.container.querySelector('[data-more-group-id="/logs/_server"]')).toBeTruthy()
    expect(document.activeElement?.getAttribute('data-group-id')).toBe('/model-api')

    // 完成编辑后：侧栏直接出现可点开的「更多」分组，无需再进编辑态即可访问「服务器日志」
    mounted.container.querySelector<HTMLButtonElement>('[data-testid="sidebar-customize-done"]')!.click()
    await nextTick()
    const moreToggle = mounted.container.querySelector<HTMLButtonElement>('[data-testid="sidebar-more-toggle"]')!
    expect(moreToggle.getAttribute('aria-expanded')).toBe('false')
    moreToggle.click()
    await nextTick()
    expect(moreToggle.getAttribute('aria-expanded')).toBe('true')
    expect(getByRole(mounted.container, 'button', { name: 'nav.serverLogs' })).toBeTruthy()
    moreToggle.click()
    await nextTick()

    // 教程引用计数：重叠两次 acquire（含幂等重复 release）与挂载前预触发均保证稳定展开与精确恢复
    const releaseFirst = acquireSidebarGuideReveal()
    const releaseSecond = acquireSidebarGuideReveal()
    await nextTick()
    expect(moreToggle.getAttribute('aria-expanded')).toBe('true')
    releaseFirst()
    releaseFirst()
    await nextTick()
    expect(moreToggle.getAttribute('aria-expanded')).toBe('true')
    releaseSecond()
    await nextTick()
    expect(moreToggle.getAttribute('aria-expanded')).toBe('false')

    // 模拟挂载前已存在进行中的教程接管：重挂载后侧栏立即可见展开状态，release 后归位
    const releasePreMount = acquireSidebarGuideReveal()
    mounted.unmount()
    mounted = await mountSidebar()
    const remountedMoreToggle = mounted.container.querySelector<HTMLButtonElement>('[data-testid="sidebar-more-toggle"]')!
    expect(remountedMoreToggle.getAttribute('aria-expanded')).toBe('true')
    releasePreMount()
    await nextTick()
    expect(remountedMoreToggle.getAttribute('aria-expanded')).toBe('false')

    mounted.container.querySelector<HTMLButtonElement>('[data-testid="sidebar-customize-toggle"]')!.click()
    await waitForEditor(mounted.container)
    mounted.container.querySelector<HTMLButtonElement>('[data-testid="sidebar-customize-reset"]')!.click()
    await nextTick()
    expect(mounted.container.querySelectorAll('.nav-edit-group')[0]!.getAttribute('data-group-id')).toBe('/')
    expect(mounted.container.querySelector('[data-more-group-id="/logs/_server"]')).toBeNull()
    mounted.container.querySelector<HTMLButtonElement>('[data-testid="sidebar-customize-done"]')!.click()
    await nextTick()

    // 收起态进入编辑仅临时展宽，点完成后自动恢复用户的收起偏好且不覆写 localStorage
    getByRole(mounted.container, 'button', { name: 'nav.collapseSidebar' }).click()
    await nextTick()
    expect(localStorage.getItem('neko-sidebar-collapsed')).toBe('true')
    expect(mounted.container.querySelector('.sidebar')!.classList.contains('sidebar--collapsed')).toBe(true)
    mounted.container.querySelector<HTMLButtonElement>('[data-testid="sidebar-customize-toggle"]')!.click()
    await waitForEditor(mounted.container)
    expect(mounted.container.querySelector('.sidebar')!.classList.contains('sidebar--collapsed')).toBe(false)
    expect(localStorage.getItem('neko-sidebar-collapsed')).toBe('true')
    mounted.container.querySelector<HTMLButtonElement>('[data-testid="sidebar-customize-done"]')!.click()
    await nextTick()
    expect(mounted.container.querySelector('.sidebar')!.classList.contains('sidebar--collapsed')).toBe(true)
    expect(localStorage.getItem('neko-sidebar-collapsed')).toBe('true')
    mounted.unmount()
  })
})
