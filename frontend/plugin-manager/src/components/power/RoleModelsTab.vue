<template>
  <div v-loading="loading" class="roles-tab">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="roles-error" />
    <section v-if="view" class="panel">
      <div class="head">
        <div>
          <h2>{{ t('power.roles.title') }}</h2>
          <p class="muted">{{ t('power.roles.hint') }}</p>
        </div>
        <label v-if="projects.length" class="scope">
          <span class="muted">{{ t('power.roles.scope') }}</span>
          <select v-model="selectedProject" class="choice" :disabled="saving !== ''" data-testid="roles-project-scope" @change="load">
            <option value="">{{ t('power.roles.scopeGlobal') }}</option>
            <option v-for="proj in projects" :key="proj" :value="proj">{{ proj }}</option>
          </select>
        </label>
      </div>
      <el-alert
        v-if="view.slots_error"
        :title="t('power.roles.slotsUnreadable', { reason: reason(view.slots_error) })"
        type="warning" :closable="false" show-icon class="block" data-testid="roles-slots-error"
      />
      <table class="rows">
        <thead>
          <tr>
            <th>{{ t('power.roles.preset') }}</th>
            <th>{{ t('power.roles.setting') }}</th>
            <th>{{ t('power.roles.inEffect') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in view.presets" :key="row.preset" :data-preset="row.preset">
            <td>
              <span class="face" aria-hidden="true"><FamiliarAvatar :avatar="row.preset" look="idle" :leader="false" /></span>
              {{ presetName(row, t, te) }}
              <span v-if="row.source === 'project'" class="tag tag--project">{{ t('power.roles.projectTemplate') }}</span>
              <span v-else-if="row.source !== 'builtin'" class="tag">{{ t('power.roles.template') }}</span>
              <span v-if="!row.valid" class="tag tag--warn">{{ t('power.roles.invalid') }}</span>
              <small v-if="te(`power.roles.advice.${row.preset}`)" class="muted advice">{{ t(`power.roles.advice.${row.preset}`) }}</small>
            </td>
            <td>
              <!-- The slots are whatever the model panel has now: none of them is named in this page. -->
              <select
                class="choice"
                :value="row.setting ?? ''"
                :disabled="saving !== '' || loading || loadedProject !== selectedProject"
                :aria-label="presetName(row, t, te)"
                :data-setting="row.preset"
                @change="change(row, ($event.target as HTMLSelectElement).value)"
              >
                <option value="">{{ selectedProject ? t('power.roles.followGlobal') : t('power.roles.default', { what: defaultName(row) }) }}</option>
                <option v-if="row.can_inherit" value="inherit">{{ t('power.roles.inherit') }}</option>
                <option v-for="slot in view.slots" :key="slot.slot_id" :value="slot.slot_id">{{ slotName(slot) }}</option>
                <!-- A slot that is set and is not among them any more is still named, so that the setting can be read. -->
                <option v-if="row.setting && row.setting !== 'inherit' && !known(row.setting)" :value="row.setting">
                  {{ t('power.roles.goneSlot') }}
                </option>
              </select>
            </td>
            <td :data-effect="row.preset">
              <template v-if="row.in_effect.follows === 'starter'">{{ t('power.roles.inherit') }}</template>
              <template v-else>
                <code>{{ row.in_effect.model || t('power.roles.noModel') }}</code>
                <span v-if="row.in_effect.agent" class="muted"> · {{ t('power.roles.agentModel') }}</span>
                <span v-if="row.in_effect.free" class="tag">{{ t('power.roles.free') }}</span>
              </template>
              <small v-if="row.in_effect.fallback" class="fallback" data-testid="role-fallback">
                {{ t('power.roles.fellBackWhy', { reason: reason(row.in_effect.fallback) }) }}
              </small>
            </td>
          </tr>
        </tbody>
      </table>
      <ul class="notes muted">
        <li>{{ t('power.roles.noteNewOnly') }}</li>
        <li>{{ t('power.roles.noteBuiltinOnly') }}</li>
        <li>{{ t('power.roles.noteFree') }}</li>
        <li>{{ t('power.roles.noteProjectTemplates') }}</li>
      </ul>
    </section>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { getRoleModels, listProjects, setRoleModel } from '@/api/console'
import type { RoleModelPreset, RoleModelSlot, RoleModelsView } from '@/api/console'
import { describeConsoleError, presetName } from './powerFormat'
import FamiliarAvatar from './colony/FamiliarAvatar.vue'

/** Which model the familiars of each kind are sent to: its default, the model of whoever starts it, or a slot of the model panel. */
const { t, te } = useI18n()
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
.panel { background: var(--nk-card); border: 1px solid var(--nk-card-edge); box-shadow: var(--nk-card-shadow); border-radius: var(--nk-r-card); padding: 18px 20px; }
.head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.scope { display: flex; align-items: center; gap: 8px; }
h2 { margin: 0 0 6px; font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.muted { color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; }
.block { margin-bottom: 12px; }
.rows { width: 100%; border-collapse: collapse; margin-top: 8px; }
.rows th, .rows td { text-align: left; padding: 10px 8px; border-top: 1px solid var(--nk-card-edge); vertical-align: top; }
.rows th { font-weight: 500; font-size: var(--nk-fs-sm); color: var(--nk-ink-2); border-top: 0; }
.face { display: inline-flex; vertical-align: middle; width: 42px; height: 42px; margin-right: 4px; }
.advice, .fallback { display: block; margin-top: 2px; }
.fallback { color: var(--nk-warn); }
.choice { appearance: none; font: 400 var(--nk-fs-sm) / 1.3 var(--nk-font); height: 32px; max-width: 280px; padding: 0 28px 0 12px; color: var(--nk-ink); background-color: var(--nk-surface-solid); background-image: linear-gradient(45deg, transparent 50%, var(--nk-ink-2) 50%), linear-gradient(135deg, var(--nk-ink-2) 50%, transparent 50%); background-position: right 13px center, right 8px center; background-size: 5px 5px, 5px 5px; background-repeat: no-repeat; border: var(--nk-stroke) solid var(--nk-edge); border-radius: var(--nk-r-ctl); cursor: pointer; transition: border-color var(--nk-t-base), box-shadow var(--nk-t-base); }
.choice:hover:not(:disabled), .choice:focus-visible { border-color: var(--nk-primary); box-shadow: 0 0 0 4px var(--nk-primary-soft); outline: none; }
.choice:disabled { opacity: 0.55; cursor: not-allowed; }
.choice option { background: var(--nk-surface-solid); color: var(--nk-ink); }
.tag { margin-left: 6px; padding: 0 6px; font-size: var(--nk-fs-xs); border-radius: var(--nk-r-pill); color: var(--nk-ink-2); background: var(--nk-surface-sunken); }
.tag--project { color: var(--nk-primary-ink); background: var(--nk-primary-soft); }
.tag--warn { color: var(--nk-warn); background: var(--nk-warn-soft); }
.notes { margin: 12px 0 0; padding-left: 18px; }
</style>
