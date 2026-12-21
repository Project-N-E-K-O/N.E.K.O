<template>
  <SettingCard :id="cardElementId('usage')" :title="w('cards.usage')" data-testid="usage-limit">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="limit-error" />
    <SettingRow :name="w('usage.limit')" :hint="w('usage.limitHint')" :more="`${t('power.limit.hint')} ${t('power.limit.notes')}`" :more-label="w('more')">
      <template v-if="view" #below>
        <p class="range">{{ t('power.limit.range', { min: shown(view.min), max: shown(view.max), default: view.default ? shown(view.default) : '—' }) }}</p>
        <div v-if="changed || saving || view.set !== null || note" class="line">
          <el-button v-if="changed || saving" type="primary" plain size="small" :loading="saving" :disabled="!changed" data-testid="limit-save" @click="save(false)">{{ t('power.limit.save') }}</el-button>
          <el-button v-if="view.set !== null" size="small" :disabled="saving" data-testid="limit-default" @click="save(true)">{{ t('power.limit.useDefault') }}</el-button>
          <span v-if="note" class="range" role="status" data-testid="limit-note">{{ note }}</span>
        </div>
      </template>
      <template v-if="view" #default>
        <input
          v-model="amount" type="number" class="amount" :min="view.min / unit" :max="view.max / unit" step="any"
          :aria-label="w('usage.limit')" data-testid="limit-amount" @keydown="enterKey.down" @keyup.enter="enterKey.up(() => save(false))"
        >
        <span class="unit">{{ t('power.limit.unit') }}</span>
      </template>
    </SettingRow>
  </SettingCard>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import SettingCard from '@/components/console/SettingCard.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import { cardElementId } from '@/components/settings/cards'
import { useSettingsWords } from '@/components/settings/words'
import { getUsageLimit, setUsageLimit } from '@/api/console'
import type { UsageLimit } from '@/api/console'
import { useEnterKey } from '@/utils/enterKey'
import { describeConsoleError } from './powerFormat'

/** How many tokens the work on one commission may use before it stops to ask the user. */
const { t, te } = useI18n()
const { w } = useSettingsWords()
const view = ref<UsageLimit | null>(null)
const amount = ref('')
// Enter that picks a word of an input method is not Enter that saves.
const enterKey = useEnterKey()
const saving = ref(false)
const error = ref('')
const note = ref('')
// The number is typed in the unit people of the language count large numbers by; how many tokens that is.
const unit = computed(() => Number(t('power.limit.unitTokens')) || 1000)

// To the token: a number that is rounded for the eye reads back as another one, and would be
// saved as that.
function shown(tokens: number): string {
  return String(tokens / unit.value)
}
const typed = computed(() => {
  const value = Number(amount.value)
  return amount.value !== '' && Number.isFinite(value) ? Math.round(value * unit.value) : null
})
const changed = computed(() => typed.value !== null && typed.value !== view.value?.tokens)

// Another language counts in another unit: the number shown is turned into it, so that what is
// saved is the tokens that were meant and not ten times as many.
watch(unit, (now, before) => {
  const value = Number(amount.value)
  if (amount.value === '' || !Number.isFinite(value) || !before || !now) return
  amount.value = String(Math.round(value * before) / now)
})

function show(now: UsageLimit) {
  view.value = now
  amount.value = now.tokens === null ? '' : shown(now.tokens)
}

async function save(toDefault: boolean) {
  if (saving.value || (!toDefault && typed.value === null)) return
  saving.value = true
  note.value = ''
  try {
    show(await setUsageLimit(toDefault ? null : typed.value))
    error.value = ''
    note.value = t('power.limit.saved')
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    saving.value = false
  }
}

onMounted(async () => {
  try {
    show(await getUsageLimit())
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  }
})
</script>

<style scoped>
.block { margin: 8px 0; }
.range { margin: 4px 0 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.line { display: flex; flex-wrap: wrap; align-items: center; gap: var(--nk-s-2); margin-top: 10px; }
.line .range { margin: 0; }
.line .el-button + .el-button { margin: 0; }
.unit { color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); white-space: nowrap; }
.amount { width: 96px; height: 34px; box-sizing: border-box; padding: 0 12px; color: var(--nk-ink); background: var(--nk-surface-solid); border: var(--nk-stroke) solid var(--nk-edge); border-radius: var(--nk-r-ctl); font: var(--nk-type-value); font-variant-numeric: tabular-nums; transition: border-color var(--nk-t-base), box-shadow var(--nk-t-base); }
.amount:hover, .amount:focus-visible { border-color: var(--nk-primary); box-shadow: 0 0 0 4px var(--nk-primary-soft); outline: none; }
</style>
