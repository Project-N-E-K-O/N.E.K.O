<template>
  <ActionMenu :items="items" :label="d('menu.label')" testid="plugin-detail-more" @select="onSelect" />
  <PluginDangerConfirmDialog
    :visible="confirming"
    :loading="deleting"
    :title="t('plugins.dangerDialog.title')"
    :message="t('plugins.dangerDialog.deleteMessage', { pluginName: name })"
    :hint="t('plugins.dangerDialog.hint')"
    :action-label="t('plugins.delete')"
    :warning-title="t('plugins.dangerDialog.warningTitle')"
    :cancel-label="t('common.cancel')"
    :loading-label="t('plugins.dangerDialog.loading')"
    :hold-idle-label="t('plugins.dangerDialog.holdIdle')"
    :hold-active-label="t('plugins.dangerDialog.holdActive')"
    @close="!deleting && (confirming = false)"
    @confirm="confirmDelete"
  />
</template>

<script setup lang="ts">
/**
 * "More" on a plugin's own page: what the plugin itself offers (its "open" action and others it
 * declares), restarting it, reading the page again, its configuration profiles, whether it starts
 * with N.E.K.O, and packing or removing it.
 *
 * "Start with N.E.K.O" follows the page's switch by default (on with it, off with it); here it can
 * be turned off alone (in use now, not started next time) or on alone.
 */
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import ActionMenu, { type ActionMenuItem } from '@/components/console/ActionMenu.vue'
import PluginDangerConfirmDialog from '@/components/plugin/PluginDangerConfirmDialog.vue'
import { buildPluginCli, downloadPluginPackage } from '@/api/pluginCli'
import { usePluginStore } from '@/stores/plugin'
import { usePluginListContextActions, type ResolvedPluginListAction } from '@/composables/usePluginListContextActions'
import { showActionError } from '@/composables/usePluginStopAction'
import { startsWithNeko } from '@/components/plugin/console/usePluginUseSwitch'
import { openExternalUrl } from '@/utils/openExternal'
import { isOpenUiNavigationAction } from '@/utils/pluginListActions'
import { resolveLocalizedText } from '@/utils/i18nLabel'
import type { PluginMeta } from '@/types/api'
import { usePluginConsoleWords } from '@/components/plugin/console/words'
import { usePluginDetailWords } from './words'

const props = defineProps<{
  plugin: PluginMeta & { status?: string; autoStart?: boolean }
  name: string
  /** The configuration profile in use, when it is known. */
  profile?: string | null
  refreshing?: boolean
  /** Asked before removing is confirmed (settings changed and not saved): false leaves it be. */
  beforeRemove?: () => Promise<boolean>
  /** There is no room for enlarging the panel on the bar: it is here. */
  enlarge?: boolean
  /** Nor for the switch: it is here, and this is whether it is on. */
  use?: { on: boolean; disabled: boolean } | null
}>()
/**
 * `runtime-changed`: the plugin's process was restarted; what it shows here is out of date.
 * `removing`: it is being removed (true), or could not be (false). `removed`: it is gone, and the page
 * goes back to the plugins.
 */
const emit = defineEmits<{ refresh: []; profiles: []; 'open-panel': []; 'runtime-changed': []; removing: [on: boolean]; removed: []; enlarge: []; use: [on: boolean] }>()

const { t, locale } = useI18n()
const { w } = usePluginConsoleWords()
const { d } = usePluginDetailWords()
const router = useRouter()
const pluginStore = usePluginStore()
const { buildActions, executeAction } = usePluginListContextActions()

const reloading = ref(false)
const exporting = ref(false)
const settingAutoStart = ref(false)
const confirming = ref(false)
const deleting = ref(false)

const OWN = 'own:'
/** An address of this very page: not one of a plugin whose id only begins like this one's. */
function isOwnPage(target: string): boolean {
  const base = `/plugins/${encodeURIComponent(props.plugin.id)}`
  return target.startsWith(base) && (target.length === base.length || '/?#'.includes(target[base.length]!))
}
/** What the plugin declares for itself (the same actions its card's menu has). */
const own = computed(() => buildActions(props.plugin).filter((action) => action.source === 'plugin'
  // The page has its panel and its guide already: no entries that only lead here.
  && !(action.kind === 'route' && isOwnPage(action.target ?? ''))))
// The host never auto-starts workbench projects and refuses the preference for them.
const autoStartable = computed(() => props.plugin.source !== 'project')
const autoStarts = computed(() => startsWithNeko(props.plugin))
/** Set to start, but its approval is awaited. Choosing it gives that. */
const autoStartHeld = computed(() => autoStartable.value && props.plugin.autoStart === true && props.plugin.autostart_pending === true)

const items = computed<ActionMenuItem[]>(() => {
  const list: ActionMenuItem[] = []
  if (props.use) {
    list.push({
      id: 'use', label: w('installed.switchLabel', { name: props.name }), icon: 'power', disabled: props.use.disabled,
      checked: props.use.on, checkedLabel: d('menu.on'), uncheckedLabel: d('menu.off'),
    })
  }
  if (props.enlarge) list.push({ id: 'enlarge', label: d('panel.enlarge'), icon: 'expand' })
  list.push(...own.value.map((action, index): ActionMenuItem => ({
    id: action.id, command: `${OWN}${action.id}`, label: action.label, icon: 'external', disabled: action.disabled, danger: action.danger,
    divided: index === 0 && list.length > 0,
  })))
  list.push(
    { id: 'reload', label: t('plugins.reload'), icon: 'reloadAll', disabled: reloading.value, divided: list.length > 0 },
    { id: 'refresh', label: t('common.refresh'), icon: 'refresh', disabled: props.refreshing },
    { id: 'profiles', label: t('plugins.profiles'), icon: 'sliders', note: props.profile ? d('menu.profileNow', { name: props.profile }) : undefined },
    {
      id: 'autoStart', label: d('menu.autoStart'), icon: 'power', disabled: !autoStartable.value || settingAutoStart.value,
      note: !autoStartable.value ? d('menu.autoStartProject')
        : props.plugin.runtime_enabled === false ? d('menu.autoStartDisabled')
          : autoStartHeld.value ? d('menu.autoStartHeld') : undefined,
      checked: autoStarts.value, checkedLabel: d('menu.on'), uncheckedLabel: d('menu.off'), divided: true,
    },
    { id: 'export', label: t('plugins.export'), icon: 'export', disabled: exporting.value, divided: true },
    { id: 'delete', label: d('menu.uninstall'), icon: 'trash', danger: true },
  )
  return list
})

function onSelect(id: string) {
  if (id.startsWith(OWN)) {
    const action = own.value.find((candidate) => candidate.id === id.slice(OWN.length))
    if (action && !action.disabled) void runOwn(action)
    return
  }
  switch (id) {
    case 'use': emit('use', !props.use?.on); return
    case 'enlarge': emit('enlarge'); return
    case 'reload': void reload(); return
    case 'refresh': emit('refresh'); return
    case 'profiles': emit('profiles'); return
    case 'autoStart': void flipAutoStart(); return
    case 'export': void exportPackage(); return
    case 'delete': void askRemove(); return
  }
}
async function askRemove() {
  if (props.beforeRemove && !(await props.beforeRemove())) return
  confirming.value = true
}

async function runOwn(action: ResolvedPluginListAction) {
  try {
    if (isOpenUiNavigationAction(action) && !action.target?.trim()) {
      // "Open" without an address of its own: the panel on this page, or a window of its own.
      const message = resolveLocalizedText(action.confirm_message, locale.value, '')
      if (message) {
        try {
          await ElMessageBox.confirm(message, t('common.confirm'), { type: action.danger ? 'warning' : 'info' })
        } catch {
          return
        }
      }
      if (action.open_in === 'same_tab') emit('open-panel')
      else openExternalUrl(router.resolve({ path: `/plugins/${encodeURIComponent(props.plugin.id)}`, query: { tab: 'panel' } }).href)
      return
    }
    await executeAction(action, props.plugin)
  } catch (error) {
    showActionError(error, t('messages.requestFailed'))
  }
}

async function reload() {
  try {
    await ElMessageBox.confirm(t('messages.confirmReload'), t('common.confirm'), { type: 'warning' })
  } catch {
    return
  }
  reloading.value = true
  try {
    await pluginStore.reload(props.plugin.id)
    emit('runtime-changed')
    ElMessage.success(t('messages.pluginReloaded'))
  } catch (error) {
    showActionError(error, t('messages.reloadFailed'))
  } finally {
    reloading.value = false
  }
}

async function flipAutoStart() {
  const next = !autoStarts.value
  settingAutoStart.value = true
  try {
    await pluginStore.setAutoStart(props.plugin.id, next)
    ElMessage.success(d(next ? 'menu.autoStartOn' : 'menu.autoStartOff', { name: props.name }))
  } catch (error) {
    showActionError(error, t('messages.autoStartUpdateFailed'))
  } finally {
    settingAutoStart.value = false
  }
}

async function exportPackage() {
  exporting.value = true
  try {
    const result = await buildPluginCli({ mode: 'single', plugin: props.plugin.id })
    const built = result.built.find((item) => item.plugin_id === props.plugin.id) ?? result.built[0]
    if (!built) throw new Error(result.failed[0]?.error || t('messages.buildFailed'))
    downloadPluginPackage(built.package_path)
    ElMessage.success(d('menu.exported', { name: built.package_path.split(/[\\/]/).pop() || built.package_path }))
  } catch (error) {
    showActionError(error, t('messages.buildFailed'))
  } finally {
    exporting.value = false
  }
}

async function confirmDelete() {
  const remove = buildActions(props.plugin).find((action) => action.id === 'delete' && action.source === 'builtin')
  if (!remove) return
  deleting.value = true
  emit('removing', true)
  try {
    await executeAction(remove, props.plugin)
    confirming.value = false
    emit('removed')
    await router.push('/plugins')
  } catch (error) {
    emit('removing', false)
    showActionError(error, t('messages.requestFailed'))
  } finally {
    deleting.value = false
  }
}
</script>
