<template>
  <SettingCard
    :id="cardElementId('context')"
    v-loading="loading && !loaded"
    :title="w('cards.context')"
    :hint="window ? t('power.runtime.window.perModel', { model: window.model }) : ''"
    class="window-tab"
  >
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" />
    <p v-if="loaded && !window && !error" class="say" data-testid="window-no-model">{{ t('power.runtime.noModel') }}</p>
    <template v-if="window">
      <el-alert
        v-if="window.reminded"
        :title="t('power.runtime.window.reminded', { window: window.reminded.toLocaleString() })"
        type="info"
        :closable="false"
        show-icon
        class="block"
      />

      <SettingRow
        :name="t('power.runtime.window.context')"
        :hint="t('power.runtime.window.default', { value: window.default.toLocaleString() })"
        :more="t('power.runtime.window.contextHint')"
        :more-label="w('more')"
      >
        <el-button v-if="form.context !== null" size="small" text :disabled="saving" @click="form.context = null">{{ t('power.runtime.window.useDefault') }}</el-button>
        <el-input-number v-model="form.context" class="number" :min="1" :step="1000" :controls="false" :disabled="saving" :placeholder="String(window.default)" :aria-label="t('power.runtime.window.context')" data-testid="window-context" />
        <span class="unit">{{ w('context.unit') }}</span>
      </SettingRow>

      <SettingRow :name="t('power.runtime.window.compactAt')" :hint="w('context.compactHint')">
        <el-button v-if="form.compactAt !== null" size="small" text :disabled="saving" @click="form.compactAt = null">{{ t('power.runtime.window.useDefault') }}</el-button>
        <el-input-number v-model="form.compactAt" class="number" :min="1" :step="1000" :controls="false" :disabled="saving" :placeholder="String(window.compact_at)" :aria-label="t('power.runtime.window.compactAt')" data-testid="window-compact-at" />
        <span class="unit">{{ w('context.unit') }}</span>
      </SettingRow>

      <SettingRow :name="t('power.runtime.window.idle')" :hint="w('context.idleHint')" :more="t('power.runtime.window.idleHint')" :more-label="w('more')">
        <el-switch v-model="form.idleOn" :aria-label="t('power.runtime.window.idle')" data-testid="window-idle-on" />
      </SettingRow>

      <div class="sub" :class="{ 'sub--off': !form.idleOn }">
        <SettingRow compact :name="t('power.runtime.window.idleAfter')" :hint="w('context.idleAfterHint')">
          <el-button v-if="form.idleAmount !== null && form.idleOn" size="small" text :disabled="saving" @click="form.idleAmount = null">{{ t('power.runtime.window.useDefault') }}</el-button>
          <el-input-number v-model="form.idleAmount" class="number number--short" :min="0" :controls="false" :disabled="!form.idleOn || saving" :placeholder="String(idleDefault.amount)" :aria-label="t('power.runtime.window.idleAfter')" data-testid="window-idle" />
          <el-select v-model="form.idleUnit" class="unit-pick" :disabled="!form.idleOn" :aria-label="t('power.runtime.window.idleAfter')">
            <el-option v-for="unit in units" :key="unit" :value="unit" :label="t(`power.runtime.window.units.${unit}`)" />
          </el-select>
        </SettingRow>
      </div>

      <div v-if="dirty || saving || saved" class="end">
        <el-button type="primary" size="small" :loading="saving" :disabled="!dirty" data-testid="window-save" @click="save">{{ t('power.runtime.window.save') }}</el-button>
        <span v-if="saved && !dirty" class="say" role="status">{{ t('power.runtime.window.saved') }}</span>
      </div>
    </template>
  </SettingCard>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { consoleErrorCode, getWindow, setWindow } from '@/api/console'
import type { ModelWindow, WindowChanges } from '@/api/console'
import SettingCard from '@/components/console/SettingCard.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import { cardElementId } from '@/components/settings/cards'
import { useSettingsWords } from '@/components/settings/words'
import { describeConsoleError, joinIdle, splitIdle } from './powerFormat'
import type { IdleUnit } from './powerFormat'

const { t, te } = useI18n()
const { w } = useSettingsWords()
const units: IdleUnit[] = ['minutes', 'hours', 'days']
const window = ref<ModelWindow | null>(null)
const loaded = ref(false)
const loading = ref(false)
const saving = ref(false)
const saved = ref(false)
const error = ref('')
// What the user set, or null for "the default": the fields show the default as a placeholder then.
const form = reactive<{ context: number | null; compactAt: number | null; idleAmount: number | null; idleUnit: IdleUnit; idleOn: boolean }>({
  context: null, compactAt: null, idleAmount: null, idleUnit: 'minutes', idleOn: true,
})

const idleDefault = computed(() => splitIdle(window.value?.idle_compact_after ?? 0))
// What the idle time was shown as, and the seconds it stands for: shown rounded, it is not saved rounded.
const shownIdle = ref<{ amount: number; unit: IdleUnit; seconds: number } | null>(null)
const idleSeconds = computed(() => {
  if (form.idleAmount === null) return null
  const shown = shownIdle.value
  if (shown && form.idleAmount === shown.amount && form.idleUnit === shown.unit) return shown.seconds
  return joinIdle(form.idleAmount, form.idleUnit)
})
const dirty = computed(() => {
  const now = window.value
  if (!now) return false
  return form.context !== now.set || form.compactAt !== now.compact_at_set
    || idleSeconds.value !== now.idle_compact_after_set || form.idleOn !== now.idle_compact_on
})

function show(next: ModelWindow | null) {
  window.value = next
  if (!next) return
  form.context = next.set
  form.compactAt = next.compact_at_set
  form.idleOn = next.idle_compact_on
  if (next.idle_compact_after_set === null) {
    form.idleAmount = null
    form.idleUnit = splitIdle(next.idle_compact_after).unit
    shownIdle.value = null
  } else {
    const split = splitIdle(next.idle_compact_after_set)
    form.idleAmount = split.amount
    form.idleUnit = split.unit
    shownIdle.value = { ...split, seconds: next.idle_compact_after_set }
  }
}

async function load() {
  loading.value = true
  try {
    show((await getWindow()).window)
    error.value = ''
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    loaded.value = true
    loading.value = false
  }
}

async function save() {
  const now = window.value
  if (!now) return
  // Only what changed is sent: the rest stays as it is on the other side.
  const changes: WindowChanges = { model_id: now.id }
  if (form.context !== now.set) changes.context_window = form.context
  if (form.compactAt !== now.compact_at_set) changes.compact_at = form.compactAt
  if (idleSeconds.value !== now.idle_compact_after_set) changes.idle_compact_after = idleSeconds.value
  if (form.idleOn !== now.idle_compact_on) changes.idle_compact_on = form.idleOn
  saving.value = true
  saved.value = false
  try {
    show((await setWindow(changes)).window)
    error.value = ''
    saved.value = true
  } catch (failure) {
    // Another model is configured now: its settings are shown in place of what was typed for the other.
    if (consoleErrorCode(failure) === 'stale') await load()
    error.value = describeConsoleError(failure, t, te)
  } finally {
    saving.value = false
  }
}

onMounted(() => void load())
defineExpose({ load })
</script>

<style scoped>
.block { margin: 8px 0; }
.say { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.number { width: 132px; }
.number--short { width: 84px; }
.unit { color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.unit-pick { width: 116px; }
.sub { margin: 0 0 var(--nk-s-3) var(--nk-s-6); padding-inline-start: var(--nk-s-5); box-shadow: inset 1.5px 0 0 var(--nk-line); }
.sub--off { opacity: .6; }
.end { display: flex; align-items: center; gap: var(--nk-s-3); padding: var(--nk-s-3) 0 4px; border-top: 1px solid var(--nk-line); }
</style>
