<template>
  <SettingCard :id="cardElementId('models')" v-loading="loading" :title="w('cards.models')" :hint="w('models.hint')" class="roles-tab">
    <template v-if="view && projects.length" #aside>
      <span class="scope">{{ t('power.roles.scope') }}</span>
      <el-select
        v-model="selectedProject"
        :empty-values="[null, undefined]"
        size="small"
        class="scope-pick select-fit"
        :style="selectFit([t('power.roles.scopeGlobal')])"
        :disabled="saving !== ''"
        :aria-label="t('power.roles.scope')"
        data-testid="roles-project-scope"
        @change="load"
      >
        <el-option value="" :label="t('power.roles.scopeGlobal')" />
        <el-option v-for="proj in projects" :key="proj" :value="proj" :label="proj" />
      </el-select>
    </template>

    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="roles-error" />
    <template v-if="view">
      <el-alert
        v-if="view.slots_error"
        :title="t('power.roles.slotsUnreadable', { reason: reason(view.slots_error) })"
        type="warning" :closable="false" show-icon class="block" data-testid="roles-slots-error"
      />
      <SettingRow v-for="row in view.presets" :key="row.preset" :data-preset="row.preset">
        <template #lead>
          <span class="face" aria-hidden="true"><FamiliarAvatar :avatar="row.preset" look="idle" :leader="false" /></span>
        </template>
        <template #name>
          <span>{{ presetName(row, t, te) }}</span>
          <span v-if="row.source === 'project'" class="tag tag--project">{{ t('power.roles.projectTemplate') }}</span>
          <span v-else-if="row.source !== 'builtin'" class="tag">{{ t('power.roles.template') }}</span>
          <span v-if="!row.valid" class="tag tag--warn">{{ t('power.roles.invalid') }}</span>
        </template>
        <template #hint>
          <span v-if="te(`power.roles.advice.${row.preset}`)" class="advice">{{ t(`power.roles.advice.${row.preset}`) }}</span>
          <!-- What one started now would be sent to. -->
          <span class="effect" :data-effect="row.preset">
            {{ w('models.now') }}<template v-if="row.in_effect.follows === 'starter'">{{ t('power.roles.inherit') }}</template>
            <template v-else>
              <code>{{ row.in_effect.model || t('power.roles.noModel') }}</code>
              <template v-if="row.in_effect.agent"> · {{ t('power.roles.agentModel') }}</template>
              <template v-if="row.in_effect.free"> · {{ t('power.roles.free') }}</template>
            </template>
            <span v-if="row.in_effect.fallback" class="fallback" data-testid="role-fallback">
              {{ t('power.roles.fellBackWhy', { reason: reason(row.in_effect.fallback) }) }}
            </span>
          </span>
        </template>
        <!-- The slots are whatever the model panel has now: none of them is named in this page. -->
        <el-select
          class="pick select-fit"
          :style="pickFit"
          :model-value="row.setting ?? ''"
          :empty-values="[null, undefined]"
          :disabled="saving !== '' || loading || loadedProject !== selectedProject"
          :aria-label="presetName(row, t, te)"
          :data-setting="row.preset"
          @change="(value: string) => change(row, value)"
        >
          <el-option value="" :label="selectedProject ? t('power.roles.followGlobal') : t('power.roles.default', { what: defaultName(row) })" />
          <el-option v-if="row.can_inherit" value="inherit" :label="t('power.roles.inherit')" />
          <el-option v-for="slot in view.slots" :key="slot.slot_id" :value="slot.slot_id" :label="slotName(slot)" />
          <!-- A slot that is set and is not among them any more is still named, so that the setting can be read. -->
          <el-option
            v-if="row.setting && row.setting !== 'inherit' && !known(row.setting)"
            :value="row.setting"
            :label="t('power.roles.goneSlot')"
          />
        </el-select>
      </SettingRow>
      <ConsoleFold :title="w('models.notes')">
        <ul class="notes">
          <li>{{ t('power.roles.noteNewOnly') }}</li>
          <li>{{ t('power.roles.noteBuiltinOnly') }}</li>
          <li>{{ t('power.roles.noteFree') }}</li>
          <li>{{ t('power.roles.noteProjectTemplates') }}</li>
        </ul>
      </ConsoleFold>
    </template>
    <template #foot>
      {{ w('models.more') }} <router-link class="link" to="/model-api">{{ t('modelApi.title') }}</router-link>
    </template>
  </SettingCard>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { getRoleModels, listProjects, setRoleModel } from '@/api/console'
import type { RoleModelPreset, RoleModelSlot, RoleModelsView } from '@/api/console'
import ConsoleFold from '@/components/console/ConsoleFold.vue'
import SettingCard from '@/components/console/SettingCard.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import { cardElementId } from '@/components/settings/cards'
import { useSettingsWords } from '@/components/settings/words'
import { selectFit } from '@/utils/selectFit'
import { describeConsoleError, presetName } from './powerFormat'
import FamiliarAvatar from './colony/FamiliarAvatar.vue'

/** Which model the familiars of each kind are sent to: its default, the model of whoever starts it, or a slot of the model panel. */
const { t, te } = useI18n()
const { w } = useSettingsWords()
const view = ref<RoleModelsView | null>(null)
const projects = ref<string[]>([])
const selectedProject = ref('')
const loadedProject = ref<string | null>(null)
const loading = ref(true)
const saving = ref('')
const error = ref('')
let loadSeq = 0

const known = (slotId: string) => Boolean(view.value?.slots.some(slot => slot.slot_id === slotId))
function slotName(slot: RoleModelSlot): string {
  return slot.model ? `${slot.name} (${slot.model})` : `${slot.name} · ${t('power.roles.slotEmpty')}`
}
function defaultName(row: RoleModelPreset): string {
  if (row.default === 'inherit') return t('power.roles.inherit')
  return t(row.default === 'advanced' ? 'power.roles.advancedModel' : 'power.roles.agentModel')
}
/** The page's own choices of every row: all the selects keep room for the longest of them, one width down the list. */
const pickFit = computed(() => {
  const rows = view.value?.presets ?? []
  const words = rows.map(row => (selectedProject.value ? t('power.roles.followGlobal') : t('power.roles.default', { what: defaultName(row) })))
  if (rows.some(row => row.can_inherit)) words.push(t('power.roles.inherit'))
  if (rows.some(row => row.setting && row.setting !== 'inherit' && !known(row.setting))) words.push(t('power.roles.goneSlot'))
  return selectFit([...new Set(words)])
})
/** Why a setting or the slots could not be used, in words; the code itself where the page has none for it. */
function reason(code: string): string {
  const key = `power.roles.fallbacks.${code}`
  return te(key) ? t(key) : code
}

async function loadProjects() {
  try {
    if (typeof listProjects !== 'function') return
    const res = await listProjects()
    projects.value = (res?.projects ?? []).filter(p => p.status !== 'archived').map(p => p.name)
  } catch {
    // Keep global view usable when projects fail to load.
  }
}

async function load() {
  const seq = ++loadSeq
  const scope = selectedProject.value
  loading.value = true
  try {
    const next = scope ? await getRoleModels(scope) : await getRoleModels()
    if (seq !== loadSeq || scope !== selectedProject.value) return
    view.value = next
    loadedProject.value = scope
    error.value = ''
  } catch (failure) {
    if (seq !== loadSeq || scope !== selectedProject.value) return
    loadedProject.value = null
    error.value = describeConsoleError(failure, t, te)
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

async function change(row: RoleModelPreset, value: string) {
  const scope = selectedProject.value
  if (loading.value || loadedProject.value !== scope) return
  saving.value = row.preset
  try {
    const next = scope
      ? await setRoleModel(row.preset, value || null, scope)
      : await setRoleModel(row.preset, value || null)
    if (scope === selectedProject.value) {
      view.value = next
      loadedProject.value = scope
      error.value = ''
    }
  } catch (failure) {
    const why = describeConsoleError(failure, t, te)
    // What is shown goes back to what is set; why it was not taken stays said.
    if (scope === selectedProject.value) {
      await load()
      error.value = why
    }
  } finally {
    saving.value = ''
  }
}

onMounted(() => {
  void load()
  void loadProjects()
})
</script>

<style scoped>
.block { margin: 8px 0; }
.scope { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.scope-pick { min-width: 148px; }
.face { display: inline-flex; width: 42px; height: 42px; }
.advice, .effect, .fallback { display: block; }
.effect { margin-top: 2px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.effect code { font-family: var(--nk-font-mono); letter-spacing: 0; overflow-wrap: anywhere; }
.fallback { color: var(--nk-warn); }
.pick { min-width: 232px; }
.tag { padding: 0 7px; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); border-radius: var(--nk-r-pill); color: var(--nk-ink-2); background: var(--nk-surface-sunken); }
.tag--project { color: var(--nk-primary-ink); background: var(--nk-primary-soft); }
.tag--warn { color: var(--nk-warn); background: var(--nk-warn-soft); }
.notes { margin: 0; padding-inline-start: 18px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.link { color: var(--nk-primary-ink); text-underline-offset: 3px; }
</style>
