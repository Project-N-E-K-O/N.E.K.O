import { deferredPanel } from '@/components/common/deferredPanel'
import { ensurePluginConsentMessages } from '@/i18n'

/** The permission dialog, loaded on first use; the start gate preloads it.
 * Its consent words load alongside, but are not waited for: the gate gives the
 * whole preload only a short time, and a slow or failed word load must never
 * let a plugin start without the dialog. Its text follows when they arrive. */
export const PermissionStartDialog = deferredPanel(() => {
  ensurePluginConsentMessages().catch((error) =>
    console.warn('[permissions] consent words failed to load', error)
  )
  return import('./PluginPermissionDialog.vue')
})
