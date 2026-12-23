<template>
  <!-- The settings of one plugin, laid out in the page (which scrolls): groups with a small title,
       one row per setting. What was changed and not saved is said by a bar at the bottom of the
       window, put where the page wants it (`barTarget`). -->
  <div
    :id="editorId"
    class="plugin-config-editor"
    :aria-busy="loading || saving || applying"
  >
    <div class="config-toolbar">
      <slot name="title" />
      <div class="toolbar-spacer" />
      <template v-if="showTools">
        <el-dropdown trigger="click" :persistent="false" @command="(value: ConfigFilter) => (filter = value)">
          <el-button
            :class="{ 'filter-active': filter !== 'all' }"
            :aria-label="t('plugins.configUi.filterFields')"
          >
            <span class="nk-capbox">{{ filterOptions.find((option) => option.value === filter)?.label }}</span
            ><NekoIcon :icon="iconChevDown" class="trailing-icon" />
          </el-button>
          <template #dropdown
            ><el-dropdown-menu>
              <el-dropdown-item
                v-for="option in filterOptions"
                :key="option.value"
                :command="option.value"
              >
                {{ option.label
                }}<span v-if="option.count" class="filter-count">{{ option.count }}</span>
              </el-dropdown-item>
            </el-dropdown-menu></template
          >
        </el-dropdown>
        <el-input
          v-model="search"
          class="config-search"
          :placeholder="t('plugins.configUi.search')"
          :aria-label="t('plugins.configUi.search')"
          clearable
        >
          <template #prefix><NekoIcon :icon="iconSearch" class="config-search-icon" /></template>
        </el-input>
      </template>
    </div>
    <!-- Which profile these values are: said only when there is something to mix up. -->
    <p v-if="selected && active && selected !== active" class="config-profile-note" data-testid="config-profile-note">
      {{ d('settings.editingProfile', { name: selected, active }) }}
      <button type="button" class="config-link" @click="openProfiles">{{ t('plugins.profiles') }}</button>
    </p>

    <div class="config-content">
      <el-alert
        v-if="visibleError"
        :title="visibleError"
        type="error"
        show-icon
        :closable="false"
        class="config-error"
      />
      <el-alert
        v-if="schemaInvalid && !loading"
        :title="t('plugins.configSchemaInvalid')"
        type="warning"
        show-icon
        :closable="false"
        class="config-error"
      />
      <!-- A refresh that keeps drafts (after a save) leaves the form in place to avoid a
           flicker. A discarding refresh (`ready` is false) and a profile creation or
           deletion hide it: the record it shows may be dropped when they finish, so edits
           typed meanwhile would be silently lost. -->
      <el-skeleton
        v-if="(loading && (!ready || !current?.loaded)) || replacing || current?.loading"
        :rows="6"
        animated
      />
      <template v-else-if="current?.loaded">
        <p v-if="search || filter !== 'all'" class="search-scope">
          {{ hasVisibleFields ? t('plugins.configUi.searchScope') : t('plugins.configUi.emptySearch') }}
          <button type="button" class="config-link" @click="clearFilters">{{ t('plugins.configUi.clearFilters') }}</button>
        </p>
        <PluginConfigForm
          v-show="hasVisibleFields"
          :key="pluginId + ':' + selected"
          :model-value="current.draft"
          :baseline-value="base"
          :schema="schema"
          :search="search"
          :filter="filter"
          :changes="changes"
          @update:model-value="updateDraft"
          @undo="undoField"
        />
      </template>
    </div>

    <!-- The configuration profiles: which one is edited here, which one is in use. -->
    <ConsoleDrawer
      v-model="profilesOpen"
      :title="t('plugins.profiles')"
      :close-label="t('common.close')"
      size="min(440px, calc(100vw - 48px))"
      drawer-class="profile-drawer"
      testid="profile-drawer"
    >
      <template #sub>{{ t('plugins.configUi.inheritHint') }}</template>
      <div class="profile-list" role="radiogroup" :aria-label="t('plugins.configUi.editProfile')">
        <button
          v-for="name in names"
          :key="name"
          type="button"
          role="radio"
          class="profile-row"
          :aria-checked="name === selected"
          :disabled="loading || saving || applying"
          :data-profile="name"
          @click="selectProfile(name)"
        >
          <span class="profile-row__mark" aria-hidden="true" />
          <span class="profile-row__name">{{ name }}</span>
          <span v-if="dirtyCount(name)" class="profile-row__note">{{ t('plugins.configUi.unsavedCount', { count: dirtyCount(name) }) }}</span>
          <StateDot v-if="name === active" kind="on" :text="d('settings.profileInUse')" />
        </button>
      </div>
      <p v-if="visibleError" class="profile-error" role="alert">{{ visibleError }}</p>
      <template #footer>
        <el-button
          v-if="selected && !virtualDefault(selected)"
          class="profile-delete"
          type="danger"
          :disabled="loading || saving || applying"
          data-testid="profile-delete"
          @click="removeProfile"
          >{{ t('plugins.configUi.deleteProfile') }}</el-button
        >
        <el-button
          :disabled="!profiles || loading || saving || applying"
          data-testid="profile-add"
          @click="addProfile"
          >{{ t('plugins.configUi.newProfile') }}</el-button
        >
        <el-button
          v-if="virtualDefault(selected || '')"
          type="primary"
          :disabled="!saveEnabled || applying"
          :loading="saving"
          data-testid="profile-save-as"
          @click="saveOnly"
          >{{ t('plugins.configUi.saveAsProfile') }}</el-button
        >
        <el-button
          v-else-if="selected && selected !== active"
          type="primary"
          :disabled="!canSave || dirty || applying"
          data-testid="profile-activate"
          @click="activate"
          >{{ t('plugins.configUi.activateProfile') }}</el-button
        >
      </template>
    </ConsoleDrawer>

    <!-- What would be saved, setting by setting. -->
    <el-dialog
      v-model="reviewOpen"
      :title="t('plugins.configUi.reviewChanges')"
      width="min(900px, 94vw)"
      append-to-body
    >
      <section class="change-review" :aria-label="t('plugins.configUi.reviewChanges')">
        <p class="data-hint">{{ t('plugins.configUi.reviewHint') }}</p>
        <p v-if="!changes.length" class="no-changes">{{ t('plugins.configUi.noChanges') }}</p>
        <div v-for="change in changes" :key="JSON.stringify(change.path)" class="change-row">
          <div class="change-path">
            <code>{{ change.path.join('.') }}</code>
            <!-- Every change is undoable here, including a deleted field whose row the
                 form no longer shows. -->
            <el-button
              size="small"
              :title="t('plugins.configUi.undoField')"
              :aria-label="t('plugins.configUi.undoField')"
              @click="undoField(change.path)"
              >{{ t('plugins.configUi.undoShort') }}</el-button
            >
          </div>
          <div>
            <small>{{ t('plugins.configUi.beforeSave') }}</small>
            <pre>{{ configValueText(configValueAt(displayOriginalPreview, change.path)) }}</pre>
          </div>
          <div>
            <small>{{ t('plugins.configUi.draftValue') }}</small>
            <pre>{{ configValueText(configValueAt(displayPreview, change.path)) }}</pre>
            <span class="change-intent">{{
              t(
                change.afterPresent
                  ? 'plugins.configUi.explicitValue'
                  : configValueAt(preview, change.path) === undefined
                    ? 'plugins.configUi.removeValue'
                    : 'plugins.configUi.restoreInheritance'
              )
            }}</span>
          </div>
        </div>
        <!-- The whole configuration with the changes in it. -->
        <FoldRow v-if="changes.length" :title="t('plugins.configUi.previewConfig')">
          <pre class="config-json">{{ previewJson }}</pre>
        </FoldRow>
      </section>
      <template #footer>
        <el-button
          v-if="selected === active && running"
          :disabled="!saveEnabled || !dirty || applying"
          :loading="applying"
          @click="saveAndReload"
          >{{ d('settings.saveReload') }}</el-button
        >
        <el-button
          type="primary"
          :loading="saving"
          :disabled="!saveEnabled || !dirty || applying"
          @click="saveFromReview"
          >{{ d('settings.save') }}</el-button
        >
      </template>
    </el-dialog>

    <Teleport :to="barTarget" :disabled="!barTarget">
      <Transition name="config-bar">
        <footer v-if="barState" class="config-footer" role="region" :aria-label="d('settings.barLabel')" :data-state="barState">
          <div class="footer-status" role="status" aria-live="polite">
            <span class="status-dot" :class="{ dirty: barState === 'dirty', pending: barState === 'pending' }" aria-hidden="true" />
            <template v-if="barState === 'dirty'">
              <button type="button" class="config-link" data-testid="config-review" @click="reviewOpen = true">{{ d('settings.changed', { count: changes.length }, changes.length) }}</button>
              <span class="footer-note">{{ d('settings.notSaved') }}</span>
            </template>
            <span v-else-if="barState === 'others'" class="footer-note">{{ t('plugins.configUi.otherDrafts', { count: otherDirtyCount }) }}</span>
            <span v-else class="apply-status" :class="{ pending: barState === 'pending' }">{{ applicationNotice || d('settings.pendingApply') }}</span>
            <!-- What went wrong, said here too: the settings' own place for it may be scrolled out. -->
            <span v-if="visibleError" class="footer-error" data-testid="config-bar-error">{{ visibleError }}</span>
          </div>
          <div class="footer-actions">
            <template v-if="barState === 'dirty'">
              <el-button text :disabled="saving || applying" data-testid="config-undo" @click="undoAll">{{ d('settings.undo') }}</el-button>
              <el-button
                v-if="selected === active && running"
                :disabled="!saveEnabled || applying"
                :loading="applying"
                data-testid="config-save-reload"
                @click="saveAndReload"
                >{{ d('settings.saveReload') }}</el-button
              >
              <el-button
                type="primary"
                :loading="saving"
                :disabled="!saveEnabled || applying"
                data-testid="config-save"
                @click="saveOnly"
                >{{ d('settings.save') }}</el-button
              >
            </template>
            <template v-else-if="barState === 'pending'">
              <el-button
                v-if="pendingForActive"
                text
                :disabled="loading || saving || applying"
                data-testid="config-hot-update"
                @click="hotUpdate"
                >{{ t('plugins.hotUpdate') }}</el-button
              >
              <el-button
                type="primary"
                :loading="applying"
                :disabled="loading || saving"
                data-testid="config-reload"
                @click="reloadSaved"
                >{{ d('settings.reloadNow') }}</el-button
              >
            </template>
            <el-button v-else-if="barState === 'others'" @click="openProfiles">{{ t('plugins.profiles') }}</el-button>
          </div>
        </footer>
      </Transition>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, toRef, useId, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { useConfigEditorI18n } from '@/composables/useConfigEditorI18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import ConsoleDrawer from '@/components/console/ConsoleDrawer.vue'
import { iconChevDown, iconSearch } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import FoldRow from '@/components/console/FoldRow.vue'
import StateDot from '@/components/console/StateDot.vue'
import { usePluginDetailWords } from '@/components/plugin/detail/words'
import { hotUpdatePluginConfig } from '@/api/config'
import { usePluginStore } from '@/stores/plugin'
import { usePluginConfigDrafts } from '@/composables/usePluginConfigDrafts'
import {
  applyProfileOverlay,
  configuredFieldCount,
  configNodeMatches,
  configValueAt,
  schemaField,
  schemaFieldKeys,
  configValueText,
  isConfigObject,
  type ConfigFilter,
} from '@/utils/configEditor'
import type { ConfigEditorSchema } from '@/types/configSchema'
import { isRequestTimeout } from '@/utils/request'
import { isAxiosError } from 'axios'
import PluginConfigForm from './PluginConfigForm.vue'
import { redactConfigSecrets, schemaText } from './configEditorSchema'

const props = withDefaults(defineProps<{
  pluginId: string
  /** Where the bar for changed settings goes; in place without one. */
  barTarget?: HTMLElement | null
}>(), { barTarget: null })
interface ConfigSection { name: string; label: string; target: string }
const emit = defineEmits<{
  /** The groups shown now, for the page's own navigation. */
  sections: [sections: ConfigSection[]]
  /** The profile in use. */
  profile: [name: string | null]
  /** Some change is not saved, in this profile or another. */
  dirty: [dirty: boolean]
}>()
const { t, locale } = useConfigEditorI18n()
const { d } = usePluginDetailWords()
const pluginStore = usePluginStore()
const drafts = usePluginConfigDrafts(toRef(props, 'pluginId'))
const {
  base,
  schema,
  schemaInvalid,
  profiles,
  selected,
  active,
  current,
  names,
  loading,
  ready,
  replacing,
  saving,
  error,
  changes,
  dirty,
  anyDirty,
  canSave,
  pendingApplication,
  virtualDefault,
  dirtyCount,
  selectProfile,
  updateDraft,
  undoAll,
  undoField,
} = drafts
const search = ref('')
const filter = ref<ConfigFilter>('all')
const reviewOpen = ref(false)
const profilesOpen = ref(false)
const editorId = 'plugin-config-' + useId().replace(/[^a-zA-Z0-9_-]/g, '-')
const openProfiles = () => { profilesOpen.value = true }
const applying = ref(false)
const operationError = ref<string | null>(null)
const applicationNotice = ref('')
let alive = true
const configuredCount = computed(() =>
  current.value && Object.keys(current.value.draft).length
    ? configuredFieldCount(current.value.draft, true)
    : 0
)
const sectionNames = computed(() => {
  const names = new Set([
    ...Object.keys(base.value),
    ...Object.keys(current.value?.draft || {}),
    ...schemaFieldKeys(schema.value),
  ])
  names.delete('plugin')
  // Match the editor order, including the runtime section pinned at the end.
  if (names.delete('plugin_runtime')) names.add('plugin_runtime')
  return [...names]
})
const visibleSections = computed(() =>
  sectionNames.value.filter((name) =>
    // Own properties only: a base-only literal `constructor` or `__proto__` section must
    // not resolve a prototype member and look configured.
    configNodeMatches(
      configValueAt(current.value?.draft, [name]),
      configValueAt(base.value, [name]),
      [name],
      search.value,
      filter.value,
      changes.value,
      false,
      schemaField(schema.value, name)
    )
  )
)
// A group is a table at the top level: its title in the form is what the page's navigation leads to.
const isGroup = (name: string) => {
  const own = configValueAt(current.value?.draft, [name])
  const value = own !== undefined ? own : configValueAt(base.value, [name])
  return isConfigObject(value) || (value === undefined && isConfigObject(schemaField(schema.value, name)?.properties))
}
const sections = computed<ConfigSection[]>(() => {
  if (!current.value?.loaded) return []
  return visibleSections.value.filter(isGroup).map((name) => ({
    name,
    label: schemaText(schemaField(schema.value, name), 'title', locale.value, name),
    target: `.cve.is-root > .obj > .row[data-config-path="${CSS.escape(name)}"]`,
  }))
})
watch(() => sections.value.map((section) => `${section.name}:${section.label}`).join('\n'), () => emit('sections', sections.value), { immediate: true })
watch(active, (name) => emit('profile', name), { immediate: true })
watch(anyDirty, (dirty) => emit('dirty', dirty), { immediate: true })
/** More settings than this: a search and a filter come with them. */
const MANY_FIELDS = 12
function countFields(overlay: unknown, baseline: unknown, node: ConfigEditorSchema | undefined, root = false): number {
  const value = overlay !== undefined ? overlay : baseline
  if (!isConfigObject(value) && !(value === undefined && isConfigObject(node?.properties))) return 1
  const own = isConfigObject(overlay) ? overlay : {}
  const below = isConfigObject(baseline) ? baseline : {}
  const keys = new Set([...Object.keys(own), ...Object.keys(below), ...schemaFieldKeys(node)])
  if (root) keys.delete('plugin')
  return [...keys].reduce((sum, key) => sum + countFields(configValueAt(own, [key]), configValueAt(below, [key]), schemaField(node, key)), 0)
}
const fieldCount = computed(() => countFields(current.value?.draft ?? {}, base.value, schema.value, true))
const showTools = computed(() => fieldCount.value > MANY_FIELDS || !!search.value || filter.value !== 'all')
const filterOptions = computed(() => [
  { value: 'all' as const, label: t('plugins.configUi.all') },
  { value: 'dirty' as const, label: t('plugins.configUi.unsaved'), count: changes.value.length },
  {
    value: 'configured' as const,
    label: t('plugins.configUi.configured'),
    count: configuredCount.value,
  },
])
const hasVisibleFields = computed(() =>
  configNodeMatches(
    current.value?.draft || {},
    base.value,
    [],
    search.value,
    filter.value,
    changes.value,
    false,
    schema.value
  )
)
const visibleError = computed(() => error.value || current.value?.error || operationError.value)
const saveEnabled = computed(
  () => canSave.value && (dirty.value || virtualDefault(selected.value || ''))
)
const otherDirtyCount = computed(
  () => names.value.filter((n) => n !== selected.value && dirtyCount(n)).length
)
const pendingForActive = computed(
  () => pendingApplication.value && !!selected.value && selected.value === active.value
)
const preview = computed(() => applyProfileOverlay(base.value, current.value?.draft || {}))
const originalPreview = computed(() =>
  applyProfileOverlay(base.value, current.value?.original || {})
)
const displayPreview = computed(() => redactConfigSecrets(preview.value, schema.value))
const displayOriginalPreview = computed(() =>
  redactConfigSecrets(originalPreview.value, schema.value)
)
const previewJson = computed(() => JSON.stringify(displayPreview.value, null, 2))
const running = computed(() => pluginStore.getPluginById(props.pluginId)?.status === 'running')
/**
 * What the bar at the bottom says: settings changed and not saved; saved, but the running plugin
 * does not have them yet; how applying them went; drafts left in another profile. Nothing else
 * shows it.
 */
const barState = computed<'dirty' | 'pending' | 'notice' | 'others' | null>(() => {
  if (!current.value?.loaded) return null
  if (dirty.value) return 'dirty'
  if (pendingApplication.value) return 'pending'
  if (applicationNotice.value) return 'notice'
  return otherDirtyCount.value ? 'others' : null
})
const clearFilters = () => {
  search.value = ''
  filter.value = 'all'
}
const errorText = (err: unknown) => (err instanceof Error ? err.message : t('common.error'))

async function confirmDiscard(): Promise<boolean> {
  if (!anyDirty.value) return true
  try {
    await ElMessageBox.confirm(t('plugins.configUi.discardPrompt'), t('common.warning'), {
      type: 'warning',
    })
    return true
  } catch {
    return false
  }
}
/** Reads everything again; changes not saved are asked about first. False: kept as it was. */
async function refresh(): Promise<boolean> {
  if (loading.value || saving.value || applying.value) return true
  if (!(await confirmDiscard())) return false
  operationError.value = null
  applicationNotice.value = ''
  await drafts.loadAll(true)
  return true
}
async function addProfile() {
  const id = props.pluginId
  try {
    const { value } = await ElMessageBox.prompt(
      t('plugin.addProfile.prompt'),
      t('plugin.addProfile.title'),
      {
        inputPattern: /^(?!\s*$).+/u,
        inputErrorMessage: t('plugin.addProfile.inputError'),
      }
    )
    const name = String(value || '').trim()
    if (!alive || id !== props.pluginId || !name) return
    if (names.value.includes(name) && !virtualDefault(name)) {
      ElMessage.error(t('plugin.addProfile.inputError'))
      return
    }
    // A virtual default stops being listed when the first real profile is
    // created. Do not orphan its unsaved draft in an invisible cache entry.
    const discardVirtual =
      name !== 'default' && virtualDefault('default') && dirtyCount('default') > 0
    if (discardVirtual && !(await confirmDiscard())) return
    // A virtual default is materialized by persisting its current draft, which
    // would otherwise be replaced by the empty profile written below.
    if (name === 'default' && virtualDefault('default')) {
      const saved = await drafts.saveProfile()
      if (alive && id === props.pluginId && saved)
        ElMessage.success(t('plugins.configUi.configStored', { name: saved }))
      return
    }
    if (!alive || id !== props.pluginId) return
    await drafts.createProfile(name)
    if (alive && id === props.pluginId && discardVirtual && names.value.includes(name))
      drafts.records.delete('default')
  } catch (err) {
    if (alive && id === props.pluginId && err !== 'cancel' && err !== 'close')
      operationError.value = errorText(err)
  }
}
async function removeProfile() {
  const id = props.pluginId,
    name = selected.value
  if (!name || virtualDefault(name)) return
  try {
    await ElMessageBox.confirm(
      t('plugin.removeProfile.confirm', { name }) +
        (dirtyCount(name) ? '\n' + t('plugins.configUi.discardPrompt') : ''),
      t('plugin.removeProfile.title'),
      { type: 'warning' }
    )
    if (!alive || id !== props.pluginId || name !== selected.value) return
    await drafts.deleteProfile(name)
    // The refreshed list no longer holds `name`, so the selection has moved on by now.
    if (!alive || id !== props.pluginId) return
    ElMessage.success(t('common.success'))
  } catch (err) {
    if (alive && id === props.pluginId && err !== 'cancel' && err !== 'close')
      operationError.value = errorText(err)
  }
}
async function activate() {
  if (!selected.value || dirty.value) return
  const name = selected.value,
    id = props.pluginId
  operationError.value = null
  try {
    await drafts.activateProfile(name)
    if (!alive || id !== props.pluginId) return
    if (active.value !== name)
      ElMessage.warning(t('plugins.configUi.activationUnchanged', { name: active.value || '—' }))
  } catch (err) {
    if (alive && id === props.pluginId) operationError.value = errorText(err)
  }
}
async function saveOnly() {
  operationError.value = null
  applicationNotice.value = ''
  const name = await drafts.saveProfile()
  if (name) ElMessage.success(t('plugins.configUi.configStored', { name }))
  return name
}
async function saveFromReview() {
  if (await saveOnly()) reviewOpen.value = false
}
async function saveAndReload() {
  const id = props.pluginId
  const name = await saveOnly()
  if (!alive || id !== props.pluginId || !name) return
  reviewOpen.value = false
  if (name === active.value && name === selected.value) await reloadSaved()
}
async function reloadSaved() {
  // Reloading applies whatever the server now resolves, including the base config
  // when no profile is active any more.
  const id = props.pluginId
  if (applying.value) return
  applying.value = true
  operationError.value = null
  try {
    await pluginStore.reload(id)
    if (!alive || id !== props.pluginId) return
    // The store clears the flag itself, and only while no newer write claimed it; when the
    // flag survived, the host may still be behind, so do not claim the reload applied.
    applicationNotice.value = pendingApplication.value ? '' : t('plugins.configUi.reloadComplete')
    await drafts.loadAll()
  } catch (err) {
    if (alive && id === props.pluginId)
      operationError.value =
        isAxiosError(err) && isRequestTimeout(err)
          ? t('plugins.configUi.applyUnconfirmed')
          : errorText(err)
  } finally {
    if (alive && id === props.pluginId) applying.value = false
  }
}
async function hotUpdate() {
  const id = props.pluginId,
    name = selected.value
  if (!name || name !== active.value || !current.value?.loaded || dirty.value || applying.value)
    return
  applying.value = true
  operationError.value = null
  try {
    // The profile is already persisted. Sync pushes the server-resolved
    // persisted effective config to the running plugin so deleted keys are
    // removed and application-state can converge to 'matched'.
    const result = await hotUpdatePluginConfig(id, {}, 'sync', name)
    if (!alive || id !== props.pluginId) return
    if (!result.success) {
      operationError.value = result.message || t('plugins.hotUpdateFailed')
      return
    }
    applicationNotice.value = result.hot_reloaded
      ? t('plugins.configUi.hotRequested')
      : t('plugins.hotUpdatePartial')
    // Refresh drafts and server application-state: once the running host
    // acknowledges the synced snapshot, application-state transitions to
    // 'matched' and clears pendingApplication; timeouts or rejected handlers
    // leave it 'pending' so reload stays available.
    await drafts.loadAll()
  } catch (err) {
    if (alive && id === props.pluginId) operationError.value = errorText(err)
  } finally {
    if (alive && id === props.pluginId) applying.value = false
  }
}

watch([() => props.pluginId, selected], () => {
  clearFilters()
  reviewOpen.value = false
  operationError.value = null
  applicationNotice.value = ''
})
// A new unapplied write (such as activating the selected profile) outdates any earlier
// completion notice, which would otherwise mask the pending-apply message.
watch(pendingApplication, (pending, wasPending) => {
  if (pending && !wasPending) applicationNotice.value = ''
})
// How it went is said for a while; a change still waiting to be applied stays.
let noticeTimer: ReturnType<typeof setTimeout> | null = null
watch(applicationNotice, (notice) => {
  if (noticeTimer) clearTimeout(noticeTimer)
  noticeTimer = notice ? setTimeout(() => { applicationNotice.value = '' }, 8000) : null
})
watch(
  () => props.pluginId,
  () => {
    applying.value = false
  }
)
// The plugin was removed: there is nothing left to save the changes to.
let released = false
const release = () => { released = true }
onBeforeRouteLeave(() => released || confirmDiscard())
onBeforeRouteUpdate((to, from) => released || (to.params.id === from.params.id ? true : confirmDiscard()))
function beforeUnload(event: BeforeUnloadEvent) {
  if (anyDirty.value && !released) {
    event.preventDefault()
    event.returnValue = ''
  }
}
window.addEventListener('beforeunload', beforeUnload)
onBeforeUnmount(() => {
  alive = false
  if (noticeTimer) clearTimeout(noticeTimer)
  window.removeEventListener('beforeunload', beforeUnload)
})

defineExpose({ refresh, openProfiles, confirmDiscard, release })
</script>

<style scoped>
.plugin-config-editor { width: 100%; min-width: 0; color: var(--nk-ink); }
.config-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-2) var(--nk-s-3); min-height: 34px; }
.toolbar-spacer { flex: 1; }
.config-search { width: 220px; }
.trailing-icon { width: 14px; height: 14px; margin-inline-start: var(--nk-s-2); }
.config-search-icon { width: 16px; height: 16px; }
.filter-active { color: var(--nk-tonal-ink, var(--nk-primary-ink-base)); background: var(--nk-primary-soft); }
.filter-count { margin-inline-start: var(--nk-s-3); color: var(--nk-ink-2); font-family: var(--nk-font-num); font-variant-numeric: tabular-nums; }
.config-profile-note, .search-scope { margin: var(--nk-s-3) 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.config-link {
  padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: inherit; font-weight: 500; letter-spacing: inherit;
  text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px;
}
.config-link:hover { text-decoration-color: currentColor; }
.config-link:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 3px; border-radius: 4px; }
.config-content { margin-top: var(--nk-s-3); min-width: 0; container-type: inline-size; container-name: config-fields; }
.config-error { margin-bottom: var(--nk-s-5); }
/* A field brought into view (moving on with Tab) stops clear of what sticks to the top of the page
   and of the bar at its bottom. */
.config-content :deep(:is(input, textarea, button, .el-select__wrapper)) { scroll-margin-block: 120px 150px; }

/* ── The bar at the bottom ── */
.config-footer {
  display: flex; align-items: center; flex-wrap: wrap; gap: 8px var(--nk-s-3); margin-top: var(--nk-s-5); padding: 10px 12px 10px 22px; box-sizing: border-box;
  border-radius: 26px; background: var(--nk-surface-solid); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-shadow-2);
  color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track);
}
.footer-status { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; min-width: 0; flex: 1 1 200px; }
.status-dot { flex: none; width: 8px; height: 8px; margin-inline-end: 4px; border-radius: 50%; background: var(--nk-dot-ok); }
.status-dot.dirty { background: var(--nk-primary); }
.status-dot.pending { background: var(--nk-dot-warn); }
.footer-note { color: var(--nk-ink-2); }
.footer-error { flex-basis: 100%; color: var(--nk-danger); overflow-wrap: anywhere; }
.footer-actions { display: flex; align-items: center; flex-wrap: wrap; justify-content: flex-end; gap: var(--nk-s-2); margin-inline-start: auto; }
.footer-actions .el-button { margin-left: 0; }
/* It comes up from the bottom edge and goes back there. */
.config-bar-enter-active, .config-bar-leave-active { transition: opacity var(--nk-t-base) var(--nk-ease), translate var(--nk-t-base) var(--nk-ease); }
.config-bar-enter-from, .config-bar-leave-to { opacity: 0; translate: 0 var(--nk-rise-shift, 8px); }

/* ── Profiles ── */
.profile-list { display: flex; flex-direction: column; margin-inline: calc(var(--nk-s-3) * -1); }
.profile-row {
  display: flex; align-items: center; gap: var(--nk-s-3); width: 100%; min-height: 56px; padding: 8px var(--nk-s-3); box-sizing: border-box;
  border: 0; border-radius: var(--nk-r-row); background: none; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); text-align: left; cursor: pointer;
  transition: background-color var(--nk-t-base) ease;
}
.profile-row + .profile-row { box-shadow: 0 -1px 0 var(--nk-line); }
.profile-row:hover:not(:disabled) { background: var(--nk-primary-soft); }
.profile-row:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: -2px; }
.profile-row:disabled { cursor: default; opacity: .6; }
.profile-row__mark { flex: none; width: 16px; height: 16px; border-radius: 50%; box-sizing: border-box; border: 1.5px solid var(--nk-line-strong); }
.profile-row[aria-checked='true'] .profile-row__mark { border: 5px solid var(--nk-primary); }
.profile-row__name { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.profile-row__note { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.profile-error { margin: var(--nk-s-4) 0 0; color: var(--nk-danger); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.profile-delete { margin-inline-end: auto; }

/* ── What would be saved ── */
.change-review { max-height: 55vh; overflow: auto; }
.no-changes, .data-hint { font-size: var(--nk-fs-xs); color: var(--nk-ink-2); margin: 6px 0; }
.change-row { display: grid; grid-template-columns: minmax(130px, 1fr) minmax(160px, 1fr) minmax(160px, 1fr); gap: var(--nk-s-3); padding: var(--nk-s-3) 0; border-bottom: 1px solid var(--nk-line); }
.change-path { display: flex; flex-direction: column; align-items: flex-start; gap: var(--nk-s-1); min-width: 0; }
.change-row code { font-family: var(--nk-font-mono); font-size: var(--nk-fs-xs); letter-spacing: 0; overflow-wrap: anywhere; }
.change-row small { font-size: var(--nk-fs-xs); color: var(--nk-ink-2); }
.change-row pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 180px; overflow: auto; font-family: var(--nk-font-mono); font-size: var(--nk-fs-xs); line-height: 1.6; letter-spacing: 0; margin: 5px 0; }
.change-intent { font-size: var(--nk-fs-xs); color: var(--nk-primary-ink); }
.config-json {
  margin: 0; padding: var(--nk-s-4); border-radius: var(--nk-r-ctl); background: var(--nk-surface-sunken); overflow: auto;
  font-family: var(--nk-font-mono); font-size: var(--nk-fs-xs); line-height: 1.6; letter-spacing: 0; color: var(--nk-ink); white-space: pre;
}
@media (max-width: 680px) {
  .change-row { grid-template-columns: 1fr 1fr; }
  .change-path { grid-column: 1 / -1; }
  .config-search { flex: 1 1 180px; width: auto; }
}
@media (prefers-reduced-motion: reduce) {
  .config-bar-enter-active, .config-bar-leave-active, .profile-row { transition: none; }
}
</style>
