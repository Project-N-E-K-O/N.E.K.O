<template>
  <div v-loading="loading && !loaded" class="window-tab">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" />
    <el-empty v-if="loaded && !window" :description="t('power.runtime.noModel')" data-testid="window-no-model" />
    <section v-if="window" class="panel">
      <h2>{{ t('power.runtime.window.title') }}</h2>
      <p class="muted">{{ t('power.runtime.window.perModel', { model: window.model }) }}</p>
      <el-alert
        v-if="window.reminded"
        :title="t('power.runtime.window.reminded', { window: window.reminded.toLocaleString() })"
        type="info"
        :closable="false"
        show-icon
        class="block"
      />

      <div class="row">
        <div class="label">
          {{ t('power.runtime.window.context') }}
          <small>{{ t('power.runtime.window.contextHint') }} {{ t('power.runtime.window.default', { value: window.default.toLocaleString() }) }}</small>
        </div>
        <el-input-number v-model="form.context" :min="1" :step="1000" :controls="false" :disabled="saving" :placeholder="String(window.default)" data-testid="window-context" />
        <el-button size="small" :disabled="form.context === null" @click="form.context = null">{{ t('power.runtime.window.useDefault') }}</el-button>
      </div>

      <div class="row">
        <div class="label">
          {{ t('power.runtime.window.compactAt') }}
          <small>{{ t('power.runtime.window.compactAtHint') }}</small>
        </div>
        <el-input-number v-model="form.compactAt" :min="1" :step="1000" :controls="false" :disabled="saving" :placeholder="String(window.compact_at)" data-testid="window-compact-at" />
        <el-button size="small" :disabled="form.compactAt === null" @click="form.compactAt = null">{{ t('power.runtime.window.useDefault') }}</el-button>
      </div>

      <div class="row">
        <div class="label">
          {{ t('power.runtime.window.idle') }}
          <small>{{ t('power.runtime.window.idleHint') }}</small>
        </div>
        <el-switch v-model="form.idleOn" :aria-label="t('power.runtime.window.idle')" data-testid="window-idle-on" />
      </div>

      <div class="row" :class="{ off: !form.idleOn }">
        <div class="label">
          {{ t('power.runtime.window.idleAfter') }}
          <small>{{ t('power.runtime.window.idleAfterHint') }}</small>
        </div>
        <el-input-number v-model="form.idleAmount" :min="0" :controls="false" :disabled="!form.idleOn || saving" :placeholder="String(idleDefault.amount)" data-testid="window-idle" />
        <el-select v-model="form.idleUnit" class="unit" :disabled="!form.idleOn" :aria-label="t('power.runtime.window.idleAfter')">
          <el-option v-for="unit in units" :key="unit" :value="unit" :label="t(`power.runtime.window.units.${unit}`)" />
        </el-select>
        <el-button size="small" :disabled="form.idleAmount === null || !form.idleOn" @click="form.idleAmount = null">{{ t('power.runtime.window.useDefault') }}</el-button>
      </div>

      <div class="actions">
        <el-button type="primary" :loading="saving" :disabled="!dirty" data-testid="window-save" @click="save">{{ t('power.runtime.window.save') }}</el-button>
        <span v-if="saved" class="muted" role="status">{{ t('power.runtime.window.saved') }}</span>
      </div>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { consoleErrorCode, getWindow, setWindow } from '@/api/console'
import type { ModelWindow, WindowChanges } from '@/api/console'
import { describeConsoleError, joinIdle, splitIdle } from './powerFormat'
import type { IdleUnit } from './powerFormat'

const { t, te } = useI18n()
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
.panel { background: var(--nk-card); border: 1px solid var(--nk-card-edge); box-shadow: var(--nk-card-shadow); border-radius: var(--nk-r-card); padding: 18px 20px; }
.panel h2 { margin: 0 0 6px; font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.muted { color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; }
.row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; padding: 14px 0; border-top: 1px solid var(--nk-card-edge); }
.label { flex: 1 1 320px; min-width: 0; line-height: 1.5; }
.label small { display: block; color: var(--nk-ink-2); line-height: 1.6; margin-top: 2px; }
.unit { width: 110px; }
.row.off .label { opacity: 0.6; }
.actions { display: flex; align-items: center; gap: 12px; padding-top: 14px; border-top: 1px solid var(--nk-card-edge); }
.block { margin: 12px 0; }
</style>
