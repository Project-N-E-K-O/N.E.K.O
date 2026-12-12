import type { RouteRecordRaw } from 'vue-router'

// Optional platform-specific setup pages, not the discovery source of truth.
// Backend-registered platforms without a custom UI still get a generic child page.
const platformSetupPages = [
  {
    id: 'qq-official',
    nameKey: 'qq',
    descriptionKey: 'qqDescription',
    name: 'QQOfficialAdapter',
    component: () => import('./QQOfficialAdapter.vue'),
    titleKey: 'nav.qqOfficial',
  },
]
export const platformAdapterRoutes: RouteRecordRaw[] = platformSetupPages.map((entry) => ({
  path: `adapters/${entry.id}`,
  name: entry.name,
  component: entry.component,
  meta: { section: 'developer', titleKey: entry.titleKey },
}))

export const platformPresentation = (id: string) =>
  platformSetupPages.find((entry) => entry.id === id)
