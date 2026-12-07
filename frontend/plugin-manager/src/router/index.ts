/**
 * 路由配置
 */
import { createRouter, createWebHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'
import { ensurePluginConsentMessages, i18n, withinConsentGate } from '@/i18n'
import { watch } from 'vue'
import { platformAdapterRoutes } from '@/views/platformAdapterCatalog'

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
        component: () => import('@/views/PrivacyOverview.vue'),
        meta: { titleKey: 'nav.privacy', pluginConsent: true },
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
          titleKey: 'nav.plugins',
          pluginConsent: true
        }
      },
      {
        path: 'plugins/:id',
        name: 'PluginDetail',
        component: () => import('@/views/PluginDetail.vue'),
        meta: {
          titleKey: 'plugins.pluginDetail',
          pluginConsent: true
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
        path: 'familiars/commissions/:id',
        name: 'CommissionDetail',
        component: () => import('@/views/CommissionDetail.vue'),
        meta: {
          titleKey: 'power.commissions.detail.title'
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
          titleKey: 'nav.packageManager',
          pluginConsent: true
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
        path: 'adapters',
        name: 'PlatformAdapters',
        component: () => import('@/views/PlatformAdapters.vue'),
        meta: { titleKey: 'nav.platformAdapters' },
      },
      ...platformAdapterRoutes,
      {
        path: 'adapters/:platformId',
        name: 'PlatformAdapter',
        component: () => import('@/views/PlatformAdapter.vue'),
        meta: { titleKey: 'nav.platformAdapters' },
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
