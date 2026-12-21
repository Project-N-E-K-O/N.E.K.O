<template>
  <!-- One row per purpose the plugin declares a model for, each answered with one of the saved model
       slots. Nothing is shown for a plugin that declares none. -->
  <section v-if="hasRequirements || error" class="model-bindings" :aria-label="t('modelBindings.title')">
    <p v-if="hasRequirements" class="model-bindings__summary">
      <span :class="bindings?.ready ? 'is-ready' : 'is-pending'">{{ t(bindings?.ready ? 'modelBindings.ready' : 'modelBindings.notReady') }}</span>
    </p>
    <p v-if="error" class="model-bindings__error" role="alert">
      <span>{{ error }}</span>
      <el-button size="small" :loading="loading" :disabled="saving" @click="load">{{ t('common.refresh') }}</el-button>
    </p>
    <p v-if="hasRequirements && !loading && slots.length === 0" class="model-bindings__hint">{{ t('modelBindings.noSlots') }}</p>

    <div v-for="(requirement, usageId) in bindings?.requirements" :key="usageId" class="model-bindings__row" :data-usage-id="usageId">
      <div class="model-bindings__usage">
        <p class="model-bindings__label">
          <span>{{ requirement.label }}</span>
          <span class="model-bindings__tag">{{ t(requirement.required ? 'modelBindings.required' : 'modelBindings.optional') }}</span>
        </p>
        <p v-if="requirement.description" class="model-bindings__hint">{{ requirement.description }}</p>
        <p v-if="requirement.capabilities.length" class="model-bindings__note">
          <code>{{ usageId }}</code>
          <span v-for="capability in requirement.capabilities" :key="capability">· {{ t(`modelBindings.capabilities.${capability}`) }}</span>
        </p>
        <p v-if="needsNotice(requirement)" class="model-bindings__status">{{ t(`modelBindings.status.${requirement.status}`) }}</p>
      </div>
      <el-select
        v-model="selections[String(usageId)]"
        class="model-bindings__selection"
        :aria-label="requirement.label"
        :disabled="loading || saving"
        :placeholder="t('modelBindings.unbound')"
        @change="(value: string) => changeBinding(String(usageId), value)"
      >
        <el-option :value="''" :label="t('modelBindings.unbound')" />
        <el-option
          v-for="slot in slots"
          :key="slot.id"
          :value="slot.id"
          :disabled="!compatible(slot, requirement)"
          :label="`${slot.name} · ${slot.model}${compatible(slot, requirement) ? '' : ` (${t('modelBindings.incompatible')})`}`"
        />
      </el-select>
    </div>

    <p v-if="hasRequirements" class="model-bindings__foot">
      <router-link class="model-bindings__link" :to="{ path: '/model-api', query: { plugin_id: pluginId } }">{{ t('modelBindings.manage') }}</router-link>
      <span>{{ t('modelBindings.readinessHint') }}</span>
    </p>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { deleteModelBinding, getModelBindings, listModelSlots, setModelBinding } from '@/api/models'
import type { ModelBindings, ModelRequirement, ModelSlot } from '@/types/model-api'
import { bindingErrorKey } from '@/utils/model-binding-error'
import { formatHttpError } from '@/utils/request'

const props = defineProps<{ pluginId: string }>()
/** Whether there is anything to show: the page leaves its "model" part out otherwise. */
const emit = defineEmits<{ shown: [shown: boolean] }>()
const { t } = useI18n()
const bindings = ref<ModelBindings | null>(null)
const slots = ref<ModelSlot[]>([])
const selections = ref<Record<string, string>>({})
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const hasRequirements = computed(() => Object.keys(bindings.value?.requirements ?? {}).length > 0)
watch(() => hasRequirements.value || !!error.value, (shown) => emit('shown', shown), { immediate: true })
let generation = 0

function needsNotice(requirement: ModelRequirement): boolean {
  return requirement.status === 'incompatible' || (requirement.required && requirement.status === 'unbound')
}

function compatible(slot: ModelSlot, requirement: ModelRequirement): boolean {
  return requirement.capabilities.every((capability) => slot.capabilities.includes(capability))
}

async function load(): Promise<void> {
  const revision = ++generation
  const pluginId = props.pluginId
  loading.value = true
  saving.value = false
  error.value = ''
  bindings.value = null
  slots.value = []
  selections.value = {}
  try {
    const result = await getModelBindings(pluginId)
    if (revision !== generation) return
    bindings.value = result
    selections.value = Object.fromEntries(Object.entries(result.requirements).map(([usageId, requirement]) => [usageId, requirement.slot_id ?? '']))
    if (Object.keys(result.requirements).length > 0) {
      const available = await listModelSlots()
      if (revision !== generation) return
      slots.value = available.slots
    }
  } catch (cause) {
    if (revision === generation) error.value = bindingErrorKey(cause) === 'bindingErrors.unknown' ? t('modelBindings.bindingErrors.unknown') : formatHttpError(cause) || t('modelBindings.loadFailed')
  } finally {
    if (revision === generation) loading.value = false
  }
}

async function changeBinding(usageId: string, slotId: string): Promise<void> {
  const current = bindings.value
  const requirement = current?.requirements[usageId]
  if (!current || !requirement || loading.value || saving.value || (requirement.slot_id ?? '') === slotId) return
  const target = slots.value.find((slot) => slot.id === slotId)
  if (slotId && (!target || !compatible(target, requirement))) return
  const revision = generation
  const pluginId = props.pluginId
  saving.value = true
  error.value = ''
  try {
    const result = slotId
      ? await setModelBinding(pluginId, usageId, slotId, requirement.version)
      : await deleteModelBinding(pluginId, usageId, requirement.version)
    if (revision !== generation) return
    requirement.version = result.version
    requirement.slot_id = slotId || null
    requirement.status = slotId ? 'bound' : 'unbound'
    if (slotId) current.bindings[usageId] = slotId
    else delete current.bindings[usageId]
    current.ready = Object.values(current.requirements).every((item) => !item.required || item.status === 'bound')
  } catch (cause) {
    if (revision === generation) {
      const message = t(`modelBindings.${bindingErrorKey(cause)}`)
      await load()
      if (props.pluginId === pluginId && revision + 1 === generation && !error.value) {
        if (bindingErrorKey(cause) !== 'bindingErrors.unknown') error.value = message
        else if ((bindings.value?.requirements[usageId]?.slot_id ?? '') !== slotId) error.value = t('modelBindings.bindingErrors.failed')
      }
    }
  } finally {
    if (revision === generation) saving.value = false
  }
}

watch(() => props.pluginId, load, { immediate: true })
onBeforeUnmount(() => { generation += 1 })

defineExpose({ load })
</script>

<style scoped>
.model-bindings p { margin: 0; }
.model-bindings .model-bindings__summary { margin-top: 6px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.model-bindings__summary .is-pending { color: var(--nk-warn); }
.model-bindings .model-bindings__error { display: flex; align-items: center; flex-wrap: wrap; gap: 8px var(--nk-s-3); margin-top: var(--nk-s-3); color: var(--nk-danger); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.model-bindings__hint { color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.model-bindings > .model-bindings__hint { margin-top: var(--nk-s-3); }
.model-bindings__row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(220px, 40%); align-items: center; gap: var(--nk-s-2) var(--nk-s-5); padding: 16px 0; }
.model-bindings__row + .model-bindings__row { border-top: 1px solid var(--nk-line); }
.model-bindings__usage { display: grid; gap: 4px; min-width: 0; }
.model-bindings__label { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.model-bindings__tag { padding: 0 6px; border-radius: var(--nk-r-mark); background: var(--nk-surface-sunken); color: var(--nk-ink-2); font: 400 var(--nk-fs-xs) / 20px var(--nk-font); letter-spacing: var(--nk-type-note-track); }
.model-bindings__note { display: flex; flex-wrap: wrap; gap: 2px 6px; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.model-bindings__note code { font-family: var(--nk-font-mono); letter-spacing: 0; overflow-wrap: anywhere; }
.model-bindings__status { color: var(--nk-warn); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.model-bindings__selection { width: 100%; }
.model-bindings__foot { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px var(--nk-s-4); padding-top: var(--nk-s-2); color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.model-bindings__link { color: var(--nk-primary-ink); font: var(--nk-type-hint); font-weight: 500; text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px; }
.model-bindings__link:hover { text-decoration-color: currentColor; }
@media (max-width: 700px) {
  .model-bindings__row { grid-template-columns: minmax(0, 1fr); }
}
</style>
