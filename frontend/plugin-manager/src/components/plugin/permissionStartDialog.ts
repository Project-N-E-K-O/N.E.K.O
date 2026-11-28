import { deferredPanel } from '@/components/common/deferredPanel'
import { ensurePluginConsentMessages } from '@/i18n'

/** The permission dialog, loaded on first use; the start gate preloads it.
 * It opens with its words: the consent words are not part of the first screen. */
export const PermissionStartDialog = deferredPanel(() =>
  Promise.all([import('./PluginPermissionDialog.vue'), ensurePluginConsentMessages()]).then(
    ([module]) => module
  )
)
