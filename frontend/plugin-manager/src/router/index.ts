/**
 * 路由配置
 */
import { createRouter, createWebHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'
import { ensurePluginConsentPageMessages, i18n, setPluginConsentPageShown } from '@/i18n'
import { watch } from 'vue'

// The permission tab and privacy page words are not part of the language pack.
// The route loads them alongside its view so the page doesn't render raw keys.
// A failed load doesn't block the view (only the permission tab of the detail
// page needs them); the guard below retries on the next navigation.
const CONSENT_PAGE_ROUTES = new Set(['PluginDetail', 'PrivacyOverview'])
const loadConsentPageMessages = () => ensurePluginConsentPageMessages().catch(() => undefined)
// The attempt started by a route component loader, reused (even when it
// failed) by the guard of the same navigation instead of waiting again.
let componentAttempt: Promise<void> | null = null
function withConsentPageMessages<T>(view: Promise<T>): Promise<T> {
  const attempt = loadConsentPageMessages()
  componentAttempt = attempt
  return Promise.all([view, attempt]).then(([loaded]) => loaded)
}

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    component: () => import('@/components/layout/AppLayout.vue'),
    children: [
      {
        path: '',
        name: 'Home',
        component: () => import('@/views/PowerHome.vue'),
        meta: {
          titleKey: 'power.nav.home'
        }
      },
      // What the plugins have of their own, below "Plugins" in the sidebar.
      // The underscore keeps them apart from a plugin's id (`plugins/:id`).
      {
        path: 'plugins/_overview',
        name: 'Dashboard',
        component: () => import('@/views/Dashboard.vue'),
        meta: {
          titleKey: 'power.nav.overview'
        }
      },
      {
        path: 'plugins/_privacy',
        name: 'PrivacyOverview',
        component: () => withConsentPageMessages(import('@/views/PrivacyOverview.vue')),
        meta: { titleKey: 'pluginConsent.privacy.title' },
      },
      {
        path: 'plugins/_forge',
        name: 'PluginAuthoring',
        component: () => import('@/views/PluginAuthoring.vue'),
        meta: { titleKey: 'authoring.title' },
      },
      {
        path: 'plugins',
        name: 'PluginList',
        component: () => import('@/views/PluginList.vue'),
        meta: {
          titleKey: 'nav.plugins'
        }
      },
      {
        path: 'plugins/:id',
        name: 'PluginDetail',
        // Hosts the permission tab.
        component: () => withConsentPageMessages(import('@/views/PluginDetail.vue')),
        meta: {
          titleKey: 'plugins.pluginDetail'
        }
      },
      {
        path: 'familiars/space',
        name: 'FamiliarSpace',
        component: () => import('@/views/FamiliarSpace.vue'),
        meta: {
          titleKey: 'power.space.title'
        }
      },
      {
        path: 'familiars/commissions',
        name: 'Commissions',
        component: () => import('@/views/CommissionList.vue'),
        meta: {
          titleKey: 'power.commissions.title'
        }
      },
      {
        path: 'familiars/mcp',
        name: 'McpTools',
        component: () => import('@/views/McpTools.vue'),
        meta: {
          titleKey: 'power.mcp.title'
        }
      },
      {
        path: 'familiars/runtime',
        name: 'FamiliarRuntime',
        component: () => import('@/views/FamiliarRuntime.vue'),
        meta: {
          titleKey: 'power.runtime.title'
        }
      },
      {
        path: 'model-api',
        name: 'ModelApi',
        component: () => import('@/views/ModelApi.vue'),
        meta: {
          titleKey: 'modelApi.title'
        }
      },
      {
        path: 'market',
        name: 'MarketBrowse',
        component: () => import('@/views/MarketBrowse.vue'),
        meta: {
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
          titleKey: 'nav.runs'
        }
      },
      {
        path: 'packages',
        name: 'PackageManager',
        component: () => import('@/views/PackageManager.vue'),
        meta: {
          titleKey: 'nav.packageManager'
        }
      },
      {
        path: 'knowledge',
        name: 'KnowledgeManager',
        component: () => import('@/views/KnowledgeManager.vue'),
        meta: {
          titleKey: 'nav.knowledge'
        }
      },
      {
        path: 'logs/:id',
        name: 'Logs',
        component: () => import('@/views/Logs.vue'),
        meta: {
          titleKey: 'nav.serverLogs'
        }
      },
      {
        path: 'adapter/:id/ui',
        name: 'AdapterUI',
        component: () => import('@/views/AdapterUI.vue'),
        meta: {
          titleKey: 'nav.adapterUI'
        }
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
        meta: { titleKey: 'marketFeedback.title' },
      },
      {
        path: ':pathMatch(.*)*',
        redirect: '/'
      }
    ]
  }
]

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes
})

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

// Already loaded: resolves at once. After a failed load: retries, except in
// the navigation whose component loader just tried.
router.beforeResolve(async (to) => {
  const attempt = componentAttempt
  componentAttempt = null
  if (CONSENT_PAGE_ROUTES.has(to.name as string)) await (attempt ?? loadConsentPageMessages())
})
// From the committed route: a cancelled or failed navigation still runs
// afterEach with its target, which is not what is shown.
router.afterEach(() => {
  componentAttempt = null
  setPluginConsentPageShown(CONSENT_PAGE_ROUTES.has(router.currentRoute.value.name as string))
})

watch(i18n.global.locale, () => {
  const key = router.currentRoute.value.meta.titleKey
  if (key) document.title = `${i18n.global.t(key as string)} - ${i18n.global.t('app.titleSuffix')}`
})

export default router
