<template>
  <!-- When another maker's program is to stop and ask: one line until it is opened. -->
  <section v-if="limit" class="limits" data-testid="work-limits">
    <button type="button" class="limits__head" :aria-expanded="open" data-testid="work-limits-open" @click="open = !open">
      <h2>{{ t('kinds.runtime.limits.title') }}</h2>
      <span class="limits__sum">{{ hours === null ? t('kinds.runtime.limits.hoursNone') : n('kinds.runtime.limits.hours', hours) }} · {{ limit.messages.value === null ? t('kinds.runtime.limits.messagesNone') : n('kinds.runtime.limits.messages', limit.messages.value) }}</span>
      <NekoIcon :icon="open ? iconChevUp : iconChevDown" :size="16" />
    </button>
    <FoldBox :open="open" class="limits__fold">
      <div class="nk-card limits__card">
        <SettingRow :name="t('kinds.runtime.limits.hoursName')" :hint="t('kinds.runtime.limits.hoursHint')">
          <span class="limits__n"><el-input-number :model-value="hours ?? undefined" :placeholder="t('kinds.runtime.limits.none')" :min="inHours(limit.seconds.min)" :max="inHours(limit.seconds.max)" :step="1" :disabled="saving" controls-position="right" data-testid="work-limit-hours" @change="(to?: number) => save({ seconds: to && Math.round(to * HOUR) })" /><small>{{ t('kinds.runtime.limits.hoursUnit') }}</small></span>
        </SettingRow>
        <SettingRow :name="t('kinds.runtime.limits.messagesName')" :hint="t('kinds.runtime.limits.messagesHint')">
          <span class="limits__n"><el-input-number :model-value="limit.messages.value ?? undefined" :placeholder="t('kinds.runtime.limits.none')" :min="limit.messages.min" :max="limit.messages.max" :step="10" :disabled="saving" controls-position="right" data-testid="work-limit-messages" @change="(to?: number) => save({ messages: to })" /><small>{{ t('kinds.runtime.limits.messagesUnit') }}</small></span>
        </SettingRow>
      </div>
      <p class="limits__from" :class="{ 'is-warn': trouble }" role="status">{{ trouble || t('kinds.runtime.limits.from') }}</p>
    </FoldBox>
  </section>
  <section v-else-if="lost" class="limits limits--lost" data-testid="work-limits-lost">
    <h2>{{ t('kinds.runtime.limits.title') }}</h2>
    <p role="status">{{ lost }}<button type="button" data-testid="work-limits-again" @click="read">{{ t('turn.readAgain') }}</button></p>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconChevDown, iconChevUp } from 'virtual:neko-icons'
import FoldBox from '@/agency/components/FoldBox.vue'
import { useWords } from '@/agency/words'
import NekoIcon from '@/components/common/NekoIcon.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import { describeConsoleError } from '../powerFormat'
import { readWorkLimit, setWorkLimit } from './workLimit'
import type { WorkLimit } from './workLimit'

const HOUR = 3600
const inHours = (seconds: number) => Math.round((seconds / HOUR) * 10) / 10
const { t, n } = useWords()
const { t: tt, te } = useI18n()
/** Null until it is read, and for good with a host that knows of no such limit: then there is nothing to set. */
const limit = ref<WorkLimit | null>(null)
const open = ref(false)
const saving = ref(false)
const trouble = ref('')
/** Null: none is set. */
const hours = computed(() => { const { value } = limit.value!.seconds; return value === null ? null : inHours(value) })
/** Why it could not be read, where the host may well have it. */
const lost = ref('')
async function read() {
  try {
    limit.value = await readWorkLimit()
  } catch (error) {
    lost.value = (error as { response?: { status?: number } }).response?.status === 404 ? '' : describeConsoleError(error, tt, te)
  }
}
void read()

async function save(changes: { seconds?: number; messages?: number }) {
  // Emptied, a field goes back to what it was.
  if (!Object.values(changes).some(Boolean)) { limit.value = { ...limit.value! }; return }
  saving.value = true
  trouble.value = ''
  try {
    limit.value = await setWorkLimit(changes)
  } catch (error) {
    trouble.value = describeConsoleError(error, tt, te)
    limit.value = { ...limit.value! }
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.limits { margin-top: 26px; }
.limits__head { display: flex; align-items: center; gap: 16px; width: 100%; min-height: 44px; padding: 0 12px 0 6px; border: 0; border-radius: var(--nk-r-row); background: none; color: var(--nk-ink-2); cursor: pointer; text-align: start; }
.limits__head:hover { background: var(--nk-primary-soft); }
.limits__head:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: -2px; }
.limits--lost { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 16px; padding: 0 6px; }
.limits--lost p { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.limits--lost button { margin-inline-start: 14px; padding: 0; border: 0; background: none; color: var(--nk-primary-ink); font: inherit; letter-spacing: inherit; cursor: pointer; }
.limits--lost button:hover { text-decoration: underline; text-underline-offset: 3px; }
.limits h2 { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.limits__sum { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.limits__head .nk-icon { flex: none; margin-inline-start: auto; }
/* What folds cuts off at its edge: room there for the shadow, and the card stays in line with those above. */
.limits__fold { margin-inline: -14px; }
.limits__card { margin: 8px 14px 0; padding: 4px var(--nk-s-6); }
.limits__n { display: inline-flex; align-items: center; gap: 10px; }
.limits__n small { min-width: 28px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.limits__n :deep(.el-input-number) { width: 112px; }
.limits__from { margin: 14px 20px 6px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.limits__from.is-warn { color: var(--nk-warn); }
</style>
