/**
 * 路由配置
 */
import { createRouter, createWebHistory } from 'vue-router'
import type { RouteLocationNormalized, RouteRecordRaw } from 'vue-router'
import { ensurePluginConsentMessages, i18n, withinConsentGate } from '@/i18n'
import { watch } from 'vue'
import { cardLocation, settingsRedirect } from '@/components/settings/cards'
import { diagnoseRedirect } from '@/components/plugin/detail/pluginRoutes'

const familiarPages = () => import('./familiarPages')
const agency = () => familiarPages().then((pages) => pages.agency())

const routes: RouteRecordRaw[] = [
  // The agency: a window of its own (`neko_agency`), with its own shell instead of the console's layout.
  // Its words come with its pages, so it writes the window's title itself.
  {
    path: '/agency',
    component: () => agency().then((pages) => pages.AgencyShell),
    children: [
      { path: '', name: 'Agency', component: () => agency().then((pages) => pages.AgencyHome) },
      { path: 's/:session', name: 'AgencySession', component: () => agency().then((pages) => pages.AgencySession) },
      { path: 'summon', name: 'AgencySummon', component: () => agency().then((pages) => pages.SummonScreen) },
      { path: 'kinds/:kind', name: 'AgencyKind', component: () => agency().then((pages) => pages.AgencyKind) },
      { path: ':pathMatch(.*)*', redirect: '/agency' },
    ],
  },
  {
    path: '/',
    component: () => import('@/components/layout/AppLayout.vue'),
    children: [
      {
        path: '',
        name: 'Home',
        component: () => import('@/views/PowerHome.vue'),
        meta: {
          section: 'familiars',
          titleKey: 'power.nav.home'
        }
      },
      // `meta.section` is the sidebar entry a page belongs to (components/layout/consoleNav.ts);
      // `meta.fill` marks the pages bound to the window's height. The paths are kept as they were:
      // links from the main program and from other pages point at them.
      // The underscore keeps the plugins' own pages apart from a plugin's id (`plugins/:id`).
      {
        path: 'plugins/_overview',
        name: 'Dashboard',
        component: () => import('@/views/Dashboard.vue'),
        meta: {
          section: 'developer',
          titleKey: 'power.nav.overview'
        }
      },
      {
        path: 'plugins/_privacy',
        name: 'PrivacyOverview',
        component: () => import('@/views/PrivacyOverview.vue'),
        meta: { section: 'plugins', titleKey: 'console.privacyTab', pluginConsent: true },
      },
      {
        path: 'plugins/_runtime',
        name: 'RuntimeScheduler',
        component: () => import('@/views/RuntimeScheduler.vue'),
        meta: { section: 'plugins', titleKey: 'console.runtimeTab' },
      },
      {
        path: 'plugins/_forge',
        name: 'PluginAuthoring',
        component: () => import('@/views/PluginAuthoring.vue'),
        meta: { section: 'developer', titleKey: 'authoring.title' },
      },
      {
        path: 'plugins',
        name: 'PluginList',
        component: () => import('@/views/PluginList.vue'),
        meta: {
          section: 'plugins',
          titleKey: 'nav.plugins',
          pluginConsent: true
        }
      },
      {
        path: 'plugins/:id',
        name: 'PluginDetail',
        component: () => import('@/views/PluginDetail.vue'),
        meta: {
          section: 'plugins',
          titleKey: 'plugins.pluginDetail',
          pluginConsent: true
        }
      },
      {
        path: 'familiars/space',
        name: 'FamiliarSpace',
        component: () => import('@/views/FamiliarSpace.vue'),
        meta: {
          section: 'familiars',
          titleKey: 'power.space.title'
        }
      },
      {
        path: 'familiars/commissions',
        name: 'Commissions',
        component: () => import('@/views/CommissionList.vue'),
        meta: {
          section: 'familiars',
          titleKey: 'power.commissions.title'
        }
      },
      {
        path: 'familiars/commissions/:id',
        name: 'CommissionDetail',
        component: () => import('@/views/CommissionDetail.vue'),
        meta: {
          section: 'familiars',
          titleKey: 'power.commissions.detail.title'
        }
      },
      {
        path: 'settings',
        name: 'SettingsCommon',
        component: () => import('@/views/SettingsCommon.vue'),
        meta: { section: 'settings', titleKey: 'nav.settings' },
      },
      {
        path: 'settings/advanced',
        name: 'SettingsAdvanced',
        component: () => import('@/views/SettingsAdvanced.vue'),
        meta: { section: 'settings', titleKey: 'nav.settings' },
      },
      // Where the MCP tools used to be: a card of the settings now.
      {
        path: 'familiars/mcp',
        redirect: (to) => ({ ...cardLocation('tools'), query: to.query }),
      },
      // What is left of the runtime page: the schedule, the runtime itself and its plugins. Links to
      // the tabs that were settings lead to their card (`settingsRedirect` below).
      {
        path: 'familiars/runtime',
        name: 'FamiliarRuntime',
        component: () => familiarPages().then((pages) => pages.runtime()),
        meta: {
          section: 'developer',
          titleKey: 'power.runtime.title'
        }
      },
      {
        path: 'familiars/runtime/:kind',
        name: 'FamiliarKind',
        component: () => familiarPages().then((pages) => pages.kind()),
        meta: {
          section: 'developer',
          titleKey: 'power.runtime.title'
        }
      },
      {
        path: 'model-api',
        name: 'ModelApi',
        component: () => import('@/views/ModelApi.vue'),
        meta: {
          section: 'developer',
          titleKey: 'modelApi.title'
        }
      },
      {
        path: 'market',
        name: 'MarketBrowse',
        component: () => import('@/views/MarketBrowse.vue'),
        meta: {
          section: 'plugins',
          titleKey: 'nav.market'
        }
      },
      {
        path: 'logs',
        redirect: '/logs/_server'
      },
      {
        path: 'runs',
        name: 'Runs',
        component: () => import('@/views/Runs.vue'),
        meta: {
          section: 'developer',
          fill: true,
          titleKey: 'nav.runs'
        }
      },
      {
        path: 'packages',
        name: 'PackageManager',
        component: () => import('@/views/PackageManager.vue'),
        meta: {
          section: 'developer',
          titleKey: 'nav.packageManager',
          pluginConsent: true
        }
      },
      {
        path: 'knowledge',
        name: 'KnowledgeManager',
        component: () => import('@/views/KnowledgeManager.vue'),
        meta: {
          section: 'knowledge',
          titleKey: 'nav.knowledge'
        }
      },
      // Until the developer center takes it: the knowledge base's recent lookups and indexing.
      {
        path: 'knowledge/diagnostics',
        name: 'KnowledgeDiagnostics',
        component: () => import('@/views/KnowledgeDiagnosticsPage.vue'),
        meta: { section: 'knowledge', titleKey: 'knowledge.tabDiagnostics' }
      },
      {
        path: 'logs/:id',
        name: 'Logs',
        component: () => import('@/views/Logs.vue'),
        meta: {
          section: 'developer',
          fill: true,
          titleKey: 'nav.serverLogs'
        }
      },
      {
        path: 'adapter/:id/ui',
        name: 'AdapterUI',
        component: () => import('@/views/AdapterUI.vue'),
        meta: {
          section: 'developer',
          fill: true,
          titleKey: 'nav.adapterUI'
        }
      },
      // The developer center: where the pages for writing plugins and looking into problems are found.
      {
        path: 'dev',
        name: 'DevCenter',
        component: () => import('@/views/DevCenter.vue'),
        meta: { section: 'developer', titleKey: 'nav.developer' },
      },
      // One plugin looked into: its own log, entry points, use of the machine, manifest.
      {
        path: 'dev/plugin/:id?',
        name: 'PluginDiagnose',
        component: () => import('@/views/PluginDiagnose.vue'),
        meta: { section: 'developer', titleKey: 'console.diagnoseTitle', pluginConsent: true },
      },
      // Where the forge used to be: links and the page's own navigation
      // still point here, with the project they name.
      {
        path: 'workbench',
        redirect: (to) => ({ path: '/plugins/_forge', query: to.query }),
      },
      {
        path: 'workbench/feedback',
        name: 'MarketFeedback',
        component: () => import('@/views/MarketFeedback.vue'),
        meta: { section: 'developer', titleKey: 'marketFeedback.title' },
      },
      {
        path: ':pathMatch(.*)*',
        redirect: '/'
      }
    ]
  }
]

/**
 * Packaging was a drawer of the old plugin list (`/plugins?tab=packages`); it is a page of its own
 * now. Checked on every navigation, so a link that only changes the query while the list is open
 * leads there too.
 */
export function packagesRedirect(to: { name?: RouteLocationNormalized['name'] | null; query: RouteLocationNormalized['query'] }) {
  if (to.name !== 'PluginList' || to.query.tab !== 'packages') return true
  const query = { ...to.query }
  delete query.tab
  return { path: '/packages', query }
}

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes
})

router.beforeEach(packagesRedirect)
router.beforeEach(settingsRedirect)
router.beforeEach((to) => diagnoseRedirect(to))

// 路由守卫
router.beforeEach((to, from, next) => {
  // 设置页面标题
  if (to.meta.titleKey) {
    const title = i18n.global.t(to.meta.titleKey as string)
    const suffix = i18n.global.t('app.titleSuffix')
    document.title = `${title} - ${suffix}`
  }

  next()
})

// Pages that show the plugins' consent words (`meta.pluginConsent`) open once
// those words have loaded; they are not part of the first screen.
// The wait is bounded: a slow or failing load never holds a page for long; the
// words still merge when they arrive, and the reactive text follows.
router.beforeResolve(async (to) => {
  if (!to.matched.some((record) => record.meta.pluginConsent)) return
  try {
    await withinConsentGate(ensurePluginConsentMessages(), undefined)
  } catch (error) {
    // The page still opens; the i18n missing handler retries the words.
    console.warn('[router] plugin consent words failed to load', error)
  }
})

watch(i18n.global.locale, () => {
  const key = router.currentRoute.value.meta.titleKey
  if (key) document.title = `${i18n.global.t(key as string)} - ${i18n.global.t('app.titleSuffix')}`
})

export default router
