<template>
  <el-config-provider
    :locale="elementLocale"
    :z-index="ELEMENT_Z_INDEX"
    :message="ELEMENT_MESSAGE_CONFIG"
  >
    <div v-if="localeBootstrapping" class="locale-bootstrap-shell" role="status">
      {{ $t('common.languageLoading') }}
    </div>
    <router-view v-else />
    <div v-if="!localeBootstrapping && handoff" class="consent-loader-host">
      <MarketHandoffDialog
        :handoff="handoff"
        :auto-close-on-success="$route.path === '/plugins'"
        @finished="finishHandoff"
        @close="closeHandoffLoader"
      />
    </div>
    <LocaleLoadNotice />
    <div v-if="startDialog.active" class="consent-loader-host">
      <PermissionStartDialog
        :key="startDialog.active.key"
        :panel="startDialog.active.panel"
        :pending="startDialog.active.pending"
        :request="startDialog.active.request"
        :plugin-name="startDialog.active.pluginName"
        :panel-locale="startDialog.active.panelLocale"
        start
        :onResult="resultFor(startDialog.active.key, startDialog.active.panel.plugin_id)"
        :onClose="closeFor(startDialog.active.key)"
      />
    </div>
    <div v-if="dependencyInstall.active" class="consent-loader-host">
      <PluginDependencyDialog
        :key="dependencyInstall.active.pluginId"
        :request="dependencyInstall.active"
        @close="dependencyInstall.finish(false)"
      />
    </div>
  </el-config-provider>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { MarketHandoffDialog, useMarketHandoff } from './composables/useMarketHandoff'
import { isValidMarketPluginId, isValidMarketVersion } from './utils/marketHandoff'
import { elementLocale, localeLoadState } from './i18n'
import LocaleLoadNotice from './components/common/LocaleLoadNotice.vue'
import { PermissionStartDialog } from './components/plugin/permissionStartDialog'
import { usePermissionStartDialog } from './stores/permissionStartDialog'
import { deferredPanel } from './components/common/deferredPanel'
import { usePluginDependencyInstall } from './stores/pluginDependencyInstall'

// The dialog before a manual start. Its module is loaded before it is asked
// for; if the loader still shows its own box, closing that box starts the
// plugin, as a failed read does: the dialog never keeps a plugin from starting.
const startDialog = usePermissionStartDialog()
// Installing a plugin's uv.lock dependencies before its first start (loaded when asked for).
const dependencyInstall = usePluginDependencyInstall()
const PluginDependencyDialog = deferredPanel(() => import('./components/plugin/PluginDependencyDialog.vue'))
// Each handler is bound to its own dialog: a late answer from a replaced one is dropped.
function resultFor(key: number, pluginId: string) {
  return (result: { start: boolean; changed: boolean }) =>
    startDialog.answer(result.start, key, result.changed ? pluginId : undefined)
}
function closeFor(key: number) {
  return () => startDialog.answer(true, key)
}

interface MarketHandoffWindow extends Window {
  __nekoMarketHandoffReady?: boolean
}

const props = defineProps<{ initialNavigation: Promise<void> }>()
const { handoff, finishHandoff, navigateToHandoff } = useMarketHandoff(props.initialNavigation)
function closeHandoffLoader() {
  if (handoff.value) finishHandoff(handoff.value.nonce)
}
const ELEMENT_Z_INDEX = 12000
const ELEMENT_MESSAGE_CONFIG = { offset: 54 }
const localeBootstrapping = ref(localeLoadState.pending !== null)
watch(
  () => localeLoadState.pending,
  (pending) => {
    if (pending === null) localeBootstrapping.value = false
  },
  { immediate: true },
)

function handleMarketHandoffEvent(event: Event) {
  const handoff = event as CustomEvent<{ pluginId?: unknown; version?: unknown }> & {
    navigationAccepted?: Promise<boolean>
  }
  const { detail } = handoff
  const pluginId = typeof detail?.pluginId === 'string' || typeof detail?.pluginId === 'number'
    ? String(detail.pluginId)
    : ''
  const version = detail?.version
  if (!isValidMarketPluginId(pluginId) || (version !== undefined && !isValidMarketVersion(version))) {
    handoff.navigationAccepted = Promise.resolve(false)
    return
  }
  const query: Record<string, string> = { marketPluginId: pluginId }
  if (version) query.marketVersion = version
  handoff.navigationAccepted = navigateToHandoff(query)
}

// The isolated desktop preload cannot read a Promise attached in the page world.
function handleDesktopHandoff(event: Event) {
  const raw = (event as CustomEvent).detail
  if (typeof raw !== 'string' || raw.length > 512) return
  let detail
  try { detail = JSON.parse(raw) } catch { return }
  const reply = detail?.reply
  if (typeof reply !== 'string' || !/^neko:market-handoff-result:[a-f0-9-]{36}$/.test(reply)) return
  event.preventDefault()
  const handoff = new CustomEvent('neko:market-handoff', { detail }) as CustomEvent & {
    navigationAccepted?: Promise<boolean>
  }
  handleMarketHandoffEvent(handoff)
  const finish = (accepted: boolean) => window.dispatchEvent(new CustomEvent(reply, { detail: accepted }))
  void handoff.navigationAccepted?.then(finish, () => finish(false))
}

onMounted(() => {
  const win = window as MarketHandoffWindow
  win.__nekoMarketHandoffReady = true
  window.addEventListener('neko:market-handoff-request', handleDesktopHandoff)
  window.addEventListener('neko:market-handoff', handleMarketHandoffEvent)
})

onBeforeUnmount(() => {
  const win = window as MarketHandoffWindow
  delete win.__nekoMarketHandoffReady
  window.removeEventListener('neko:market-handoff-request', handleDesktopHandoff)
  window.removeEventListener('neko:market-handoff', handleMarketHandoffEvent)
})
</script>

<style scoped>
.locale-bootstrap-shell {
  min-height: 100vh;
  display: grid;
  place-items: center;
  color: var(--nk-ink-2);
  background: var(--nk-glass-ice);
}
/* The real dialog owns its modal. Only the loading/error fallback needs a
   viewport host, otherwise the full-height route can place it off-screen. */
.consent-loader-host > :deep(.deferred-panel) {
  position: fixed;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  z-index: 12000;
  width: min(560px, calc(100vw - 32px));
  box-sizing: border-box;
  color: var(--nk-ink);
  background-color: var(--nk-surface-solid);
  background-image: var(--nk-glass-ice);
  border: var(--nk-stroke) solid var(--nk-line-strong);
  border-radius: var(--nk-r-card);
  box-shadow: var(--nk-shadow-2);
}
</style>
