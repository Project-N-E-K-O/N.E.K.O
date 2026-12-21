<template>
  <SettingCard
    :id="cardElementId('changes')"
    v-loading="loading && !loaded"
    :title="w('cards.changes')"
    :hint="w('changes.hint')"
    data-testid="settings-tab"
  >
    <template #aside>
      <el-select
        v-model="statusFilter"
        :empty-values="[null, undefined]"
        size="small"
        class="status-filter"
        :aria-label="t('power.settings.history.columns.status')"
        data-testid="settings-status-filter"
        @change="load"
      >
        <el-option value="" :label="t('power.settings.history.filters.all')" />
        <el-option value="applied" :label="t('power.settings.status.applied')" />
        <el-option value="reverted" :label="t('power.settings.status.reverted')" />
      </el-select>
      <el-button size="small" :loading="loading" data-testid="settings-refresh" @click="load">
        {{ t('power.settings.history.refresh') }}
      </el-button>
    </template>

    <el-alert v-if="loadError" :title="loadError" type="error" :closable="false" show-icon class="block" data-testid="settings-error" />
    <el-alert
      v-if="rollbackError"
      :title="rollbackError"
      type="error"
      closable
      show-icon
      class="block"
      data-testid="settings-rollback-error"
      @close="rollbackError = ''"
    />
    <p v-if="note" class="status-note" role="status" data-testid="settings-note">{{ note }}</p>

    <!-- What waits for an answer: a line beside it, not a box. -->
    <div v-if="pendingQuestions.length || questionsError" class="pending" data-testid="settings-pending-asks">
      <p class="pending__head"><StateDot kind="wait" :text="w('changes.pending', { count: pendingQuestions.length })" /></p>
      <el-alert
        v-if="questionsError"
        :title="questionsError"
        type="warning"
        :closable="false"
        show-icon
        class="block"
        data-testid="settings-pending-load-error"
      />
      <div
        v-for="item in pendingQuestions"
        :key="`${item.task_id}:${item.question?.id ?? ''}`"
        class="pending__item"
        :data-pending-task="item.task_id"
      >
        <p v-if="failedOf({ id: item.task_id })" class="pending__error" role="alert" data-testid="settings-pending-error">
          {{ failedOf({ id: item.task_id }) }}
        </p>
        <AskBox
          v-if="item.question"
          :ask="item.question"
          :busy="busyOf({ id: item.task_id })"
          :place="item.task_id"
          @answer="answerPending({ id: item.task_id, ask: item.question }, $event)"
        />
      </div>
    </div>

    <p v-if="loaded && !changes.length && !loadError" class="empty" data-testid="settings-empty">{{ t('power.settings.history.empty') }}</p>

    <div v-else-if="changes.length" class="history" data-testid="settings-table">
      <div v-for="item in shown" :key="item.change_id" class="change" :data-change-id="item.change_id">
        <div class="change__main">
          <p class="change__name">{{ settingKeyLabel(item.setting_key, t, te) }}</p>
          <p class="change__diff" :class="{ 'change__diff--cut': isLong(item) && !whole.has(item.change_id) }" data-testid="setting-diff-preview">
            <span class="val-old">{{ formatValuePreview(item.old_value, item.setting_key) }}</span>
            <NekoIcon :icon="iconArrowRight" class="arrow" />
            <span class="val-new">{{ formatValuePreview(item.new_value, item.setting_key) }}</span>
          </p>
          <button v-if="isLong(item)" type="button" class="older" :aria-expanded="whole.has(item.change_id)" :data-setting-whole="item.change_id" @click="showWhole(item)">
            {{ whole.has(item.change_id) ? w('changes.fewer') : w('changes.whole') }}
          </button>
          <p class="change__meta">
            <span>{{ characterLabel(item) }}</span>
            <span v-if="scopeHint(item)">{{ scopeHint(item) }}</span>
            <span>{{ formatTime(item.created_at) }}</span>
            <span data-testid="setting-via-badge">{{ viaLabel(item.via) }}</span>
            <span :class="{ warn: item.risk === 'persona' || item.risk === 'medium' }" data-testid="setting-risk-badge">{{ riskLabel(item.risk) }}</span>
            <span v-if="item.restarts_session" class="warn">{{ t('power.settings.badges.restartsSession') }}</span>
            <span v-if="item.clears_recent_history" class="warn">{{ t('power.settings.badges.clearsRecentHistory') }}</span>
          </p>
        </div>
        <div class="change__end">
          <el-button
            v-if="item.recovery_backup_cleanup_pending"
            size="small"
            type="danger"
            :title="w('changes.cleanupHint')"
            :loading="busy === 'cleanup:' + item.change_id"
            :disabled="busy !== ''"
            :data-setting-cleanup="item.change_id"
            @click="retryCleanup(item)"
          >
            {{ w('changes.retryCleanup') }}
          </el-button>
          <StateDot
            v-if="item.status !== 'applied'"
            kind="off"
            :text="statusLabel(item.status)"
            data-testid="setting-status-badge"
          />
          <el-button
            v-if="item.status === 'applied'"
            size="small"
            :loading="busy === item.change_id"
            :disabled="busy !== ''"
            :data-setting-restore="item.change_id"
            @click="onClickRestore(item)"
          >
            {{ t('power.settings.history.restore') }}
          </el-button>
        </div>
      </div>
      <button v-if="changes.length > FIRST_SHOWN" type="button" class="older" :aria-expanded="allShown" data-testid="settings-older" @click="allShown = !allShown">
        {{ allShown ? w('changes.fewer') : w('changes.older', { count: changes.length - FIRST_SHOWN }) }}
      </button>
    </div>

    <!-- Pre-rollback confirmation when restoring restarts the session or clears recent conversation history. -->
    <el-dialog
      v-model="confirmOpen"
      :title="t('power.settings.confirmRollback.title')"
      width="500px"
      :close-on-click-modal="busy === ''"
      :close-on-press-escape="busy === ''"
      :show-close="busy === ''"
      data-testid="settings-rollback-confirm-dialog"
    >
      <template v-if="confirmTarget">
        <p class="dialog-lead">
          {{ t('power.settings.confirmRollback.lead', { setting: settingKeyLabel(confirmTarget.setting_key, t, te) }) }}
        </p>
        <el-alert
          v-if="confirmTarget.restarts_session"
          :title="t('power.settings.confirmRollback.restartsSession')"
          type="warning"
          :closable="false"
          show-icon
          class="block"
          data-testid="confirm-rollback-restarts"
        />
        <el-alert
          v-if="confirmTarget.clears_recent_history"
          :title="t('power.settings.confirmRollback.clearsRecentHistory')"
          type="warning"
          :closable="false"
          show-icon
          class="block"
          data-testid="confirm-rollback-clears"
        />
        <dl class="compare-list">
          <div>
            <dt>{{ t('power.settings.confirmRollback.currentRecorded') }}</dt>
            <dd>{{ formatValuePreview(confirmTarget.new_value, confirmTarget.setting_key) }}</dd>
          </div>
          <div>
            <dt>{{ t('power.settings.confirmRollback.restoreTo') }}</dt>
            <dd>{{ formatValuePreview(confirmTarget.old_value, confirmTarget.setting_key) }}</dd>
          </div>
        </dl>
      </template>
      <template #footer>
        <el-button text :disabled="busy !== ''" data-testid="settings-confirm-cancel" @click="confirmOpen = false">
          {{ t('common.cancel') }}
        </el-button>
        <el-button
          type="primary"
          :loading="Boolean(confirmTarget && busy === confirmTarget.change_id)"
          :disabled="busy !== ''"
          data-testid="settings-confirm-rollback"
          @click="confirmDisruptiveRollback"
        >
          {{ t('power.settings.confirmRollback.confirm') }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 409 setting_drifted confirmation dialog allowing the user to force-override or cancel. -->
    <el-dialog
      v-model="driftOpen"
      :title="t('power.settings.drift.title')"
      width="520px"
      :close-on-click-modal="busy === ''"
      :close-on-press-escape="busy === ''"
      :show-close="busy === ''"
      data-testid="settings-drift-dialog"
    >
      <template v-if="driftState">
        <p class="dialog-lead">
          {{ t('power.settings.drift.hint', { setting: settingKeyLabel(driftState.item.setting_key, t, te) }) }}
        </p>
        <el-alert
          v-if="driftState.item.restarts_session"
          :title="t('power.settings.confirmRollback.restartsSession')"
          type="warning"
          :closable="false"
          show-icon
          class="block"
        />
        <el-alert
          v-if="driftState.item.clears_recent_history"
          :title="t('power.settings.confirmRollback.clearsRecentHistory')"
          type="warning"
          :closable="false"
          show-icon
          class="block"
        />
        <dl class="compare-list">
          <div>
            <dt>{{ t('power.settings.drift.expectedValue') }}</dt>
            <dd data-testid="drift-expected-value">{{ formatValuePreview(driftState.expectedValue, driftState.item.setting_key) }}</dd>
          </div>
          <div>
            <dt>{{ t('power.settings.drift.currentValue') }}</dt>
            <dd data-testid="drift-current-value">{{ formatValuePreview(driftState.currentValue, driftState.item.setting_key) }}</dd>
          </div>
          <div>
            <dt>{{ t('power.settings.drift.restoreValue') }}</dt>
            <dd data-testid="drift-restore-value">{{ formatValuePreview(driftState.item.old_value, driftState.item.setting_key) }}</dd>
          </div>
        </dl>
      </template>
      <template #footer>
        <el-button text :disabled="busy !== ''" data-testid="settings-drift-cancel" @click="closeDriftDialog">
          {{ t('common.cancel') }}
        </el-button>
        <el-button
          type="danger"
          :loading="Boolean(driftState && busy === driftState.item.change_id)"
          :disabled="busy !== ''"
          data-testid="settings-drift-force"
          @click="confirmForceRollback"
        >
          {{ t('power.settings.drift.forceConfirm') }}
        </el-button>
      </template>
    </el-dialog>
  </SettingCard>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconArrowRight } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import {
  extractSettingDrift, isSelfSettingsTaskId, listConsoleQuestions, listSettingChanges, rollbackSettingChange,
  retryBackupCleanup, selfSettingsErrorCode,
} from '@/api/selfSettings'
import type { ConsoleQuestionRow, SettingChange } from '@/api/selfSettings'
import SettingCard from '@/components/console/SettingCard.vue'
import StateDot from '@/components/console/StateDot.vue'
import { cardElementId } from '@/components/settings/cards'
import { useSettingsWords } from '@/components/settings/words'
import AskBox from './AskBox.vue'
import { formatSettingValue, rememberAsks, settingKeyLabel } from './ask'
import { describeConsoleError } from './powerFormat'
import { useAskAnswers } from './useAskAnswers'

interface DriftDialogState {
  item: SettingChange
  currentValue: unknown
  expectedValue: unknown
}

const DEFAULT_LIMIT = 50
/** How many changes the card shows before the rest is asked for. */
const FIRST_SHOWN = 5

const { t, te, locale } = useI18n()
const { w } = useSettingsWords()
const changes = ref<SettingChange[]>([])
const pendingQuestions = ref<ConsoleQuestionRow[]>([])
const allShown = ref(false)
const shown = computed(() => (allShown.value ? changes.value : changes.value.slice(0, FIRST_SHOWN)))
const statusFilter = ref('')
const loaded = ref(false)
const loading = ref(false)
const busy = ref('')
const loadError = ref('')
const rollbackError = ref('')
const questionsError = ref('')
const note = ref('')
const confirmOpen = ref(false)
const confirmTarget = ref<SettingChange | null>(null)
const driftOpen = ref(false)
const driftState = ref<DriftDialogState | null>(null)

rememberAsks()
const { busyOf, failedOf, answer: answerPending } = useAskAnswers(async () => {
  await load()
})

function riskLabel(risk: string): string {
  const key = `power.settings.risk.${risk}`
  return te(key) ? t(key) : risk
}

function viaLabel(via: string): string {
  const key = `power.settings.via.${via}`
  return te(key) ? t(key) : via
}

function statusLabel(status: string): string {
  const key = `power.settings.status.${status}`
  return te(key) ? t(key) : status
}

function characterLabel(item: SettingChange): string {
  if (item.lanlan_name && item.lanlan_name.trim()) return item.lanlan_name
  if (item.target_scope === 'global') return t('power.settings.scopes.global')
  if (item.target_scope === 'user') return t('power.settings.scopes.user')
  if (item.target_scope.startsWith('character:')) return item.target_scope.slice('character:'.length)
  return item.target_scope || t('power.settings.scopes.global')
}

function scopeHint(item: SettingChange): string {
  if (!item.lanlan_name || !item.lanlan_name.trim()) return ''
  if (item.target_scope === 'global') return t('power.settings.scopes.global')
  if (item.target_scope === 'user') return t('power.settings.scopes.user')
  return ''
}

function formatTime(raw: string | number | null | undefined): string {
  if (raw === null || raw === undefined || raw === '') return '—'
  let date: Date | null = null
  if (typeof raw === 'number' && Number.isFinite(raw)) {
    date = new Date(raw < 1e12 ? raw * 1000 : raw)
  } else if (typeof raw === 'string') {
    const trimmed = raw.trim()
    if (/^\d+(?:\.\d+)?$/.test(trimmed)) {
      const numeric = Number(trimmed)
      date = new Date(numeric < 1e12 ? numeric * 1000 : numeric)
    } else {
      date = new Date(trimmed)
    }
  }
  if (!date || Number.isNaN(date.getTime())) return String(raw)
  try {
    return date.toLocaleString(locale.value)
  } catch {
    return date.toISOString()
  }
}

function formatValuePreview(value: unknown, settingKey?: string): string {
  return formatSettingValue(value, t, te, settingKey ? { field: settingKey } : undefined)
}

/** Values too long for the few lines a change takes in the list: cut there, and shown whole when asked for. */
const whole = reactive(new Set<string>())
function isLong(item: SettingChange): boolean {
  return [item.old_value, item.new_value].some((value) => {
    const text = formatValuePreview(value, item.setting_key)
    return text.length > 90 || text.split('\n').length > 3
  })
}
function showWhole(item: SettingChange) {
  if (!whole.delete(item.change_id)) whole.add(item.change_id)
}

function describeError(failure: unknown): string {
  const code = selfSettingsErrorCode(failure)
  if (code) {
    if (code === 'not_found' && te('power.settings.errors.setting_not_found')) {
      return t('power.settings.errors.setting_not_found')
    }
    if (code === 'remote_backend_unsupported' && te('power.settings.errors.remote_backend')) {
      return t('power.settings.errors.remote_backend')
    }
    if (te(`power.settings.errors.${code}`)) return t(`power.settings.errors.${code}`)
    if (te(`power.errors.${code}`)) return t(`power.errors.${code}`)
  }
  const status = (failure as { response?: { status?: number } })?.response?.status
  if (status === 502 || status === undefined) return t('power.settings.errors.service_unavailable')
  return describeConsoleError(failure, t, te)
}

let loadGeneration = 0

async function load() {
  const gen = ++loadGeneration
  loading.value = true
  try {
    const [changesOutcome, questionsOutcome] = await Promise.allSettled([
      listSettingChanges({
        limit: DEFAULT_LIMIT,
        status: statusFilter.value || undefined,
      }),
      listConsoleQuestions(),
    ])
    if (gen !== loadGeneration) return
    if (questionsOutcome.status === 'fulfilled') {
      const rows = Array.isArray(questionsOutcome.value?.questions) ? questionsOutcome.value.questions : []
      pendingQuestions.value = rows.filter(
        row => Boolean(row && isSelfSettingsTaskId(row.task_id) && row.question),
      )
      questionsError.value = ''
    } else {
      questionsError.value = describeError(questionsOutcome.reason)
    }
    if (changesOutcome.status === 'fulfilled') {
      changes.value = Array.isArray(changesOutcome.value?.changes) ? changesOutcome.value.changes : []
      loadError.value = ''
    } else {
      loadError.value = describeError(changesOutcome.reason)
    }
  } finally {
    if (gen === loadGeneration) {
      loaded.value = true
      loading.value = false
    }
  }
}

async function retryCleanup(item: SettingChange) {
  if (busy.value || !item.recovery_backup_cleanup_pending) return
  busy.value = 'cleanup:' + item.change_id
  rollbackError.value = ''
  note.value = ''
  try {
    const result = await retryBackupCleanup(item.change_id)
    if (!result.success) {
      rollbackError.value = w('changes.cleanupFailed')
      return
    }
    note.value = w('changes.cleanupDone')
  } catch (failure) {
    const code = selfSettingsErrorCode(failure)
    if (code !== 'backup_cleanup_unavailable') {
      rollbackError.value = code === 'backup_cleanup_failed' ? w('changes.cleanupFailed') : describeError(failure)
      return
    }
    rollbackError.value = w('changes.cleanupExpired')
  } finally {
    busy.value = ''
  }
  // Retire this action even if refreshing the ledger fails.
  const current = changes.value.find(row => row.change_id === item.change_id)
  if (current) current.recovery_backup_cleanup_pending = false
  await load()
}

function onClickRestore(item: SettingChange) {
  rollbackError.value = ''
  note.value = ''
  if (item.restarts_session || item.clears_recent_history) {
    confirmTarget.value = item
    confirmOpen.value = true
    return
  }
  void executeRollback(item, false)
}

async function confirmDisruptiveRollback() {
  const target = confirmTarget.value
  if (!target) return
  await executeRollback(target, false)
}

function closeDriftDialog() {
  driftOpen.value = false
  driftState.value = null
}

async function confirmForceRollback() {
  const state = driftState.value
  if (!state) return
  await executeRollback(state.item, true)
}

async function executeRollback(item: SettingChange, force: boolean) {
  busy.value = item.change_id
  rollbackError.value = ''
  note.value = ''
  try {
    const result = await rollbackSettingChange(item.change_id, { force })
    confirmOpen.value = false
    confirmTarget.value = null
    closeDriftDialog()
    note.value = t('power.settings.history.restored', {
      setting: settingKeyLabel(item.setting_key, t, te),
    })
    if (result.recovery_backup_cleanup_failed) note.value += ' ' + w('changes.cleanupIncomplete')
    await load()
  } catch (failure) {
    const drift = !force ? extractSettingDrift(failure) : null
    if (drift) {
      confirmOpen.value = false
      confirmTarget.value = null
      driftState.value = {
        item,
        currentValue: drift.current_value,
        expectedValue: drift.expected_value,
      }
      driftOpen.value = true
    } else {
      confirmOpen.value = false
      confirmTarget.value = null
      closeDriftDialog()
      rollbackError.value = describeError(failure)
    }
  } finally {
    busy.value = ''
  }
}

function onVisibilityChange() {
  if (!document.hidden) void load()
}

onMounted(() => {
  void load()
  document.addEventListener('visibilitychange', onVisibilityChange)
})
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
</script>

<style scoped>
.status-filter { width: 128px; }
.block { margin: 8px 0; }
.status-note { margin: 4px 0; color: var(--nk-primary-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.empty { margin: 0; padding: var(--nk-s-3) 0 4px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.pending { margin: var(--nk-s-2) 0 var(--nk-s-4); padding: 4px 0 4px var(--nk-s-4); box-shadow: inset 2px 0 0 var(--nk-primary); }
.pending__head { margin: 0 0 var(--nk-s-2); }
.pending__item { display: flex; flex-direction: column; gap: 6px; }
.pending__item + .pending__item { margin-top: var(--nk-s-3); }
/* The question sits in the card as it is: the line beside it marks it off, no box in a box. */
.pending__item :deep(.ask) { margin: 0; padding: 0; border: 0; background: none; }
.pending__item :deep(.setting-change) { padding: 0; border: 0; background: none; }
.pending__error { margin: 0; color: var(--nk-danger); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.change { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-2) var(--nk-s-5); padding: 14px 0; border-top: 1px solid var(--nk-line); }
.change__main { flex: 1 1 260px; min-width: 0; }
.change__name { margin: 0; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); overflow-wrap: anywhere; }
.change__diff { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 8px; margin: 3px 0 0; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.val-old, .val-new { white-space: pre-wrap; }
.change__diff--cut > :is(.val-old, .val-new) { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 3; overflow: hidden; }
.val-old, .arrow { color: var(--nk-ink-2); }
.arrow { align-self: center; width: 14px; height: 14px; }
.val-new { color: var(--nk-ink); font-weight: 500; }
.change__meta { display: flex; flex-wrap: wrap; margin: 4px 0 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.change__meta > span:not(:last-child)::after { content: "·"; margin: 0 8px; color: var(--nk-ink-3); }
.warn { color: var(--nk-warn); }
.change__end { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: var(--nk-s-4); margin-inline-start: auto; }
.older { margin: var(--nk-s-2) 0 0; padding: 4px 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); border-radius: var(--nk-r-mark); }
.older:hover { text-decoration: underline; text-underline-offset: 3px; }
.older:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 2px; }
.dialog-lead { margin: 0 0 12px; line-height: 1.6; }
.compare-list { margin: 0; padding: 10px 12px; border-radius: var(--nk-r-row); background: var(--nk-surface-sunken); display: flex; flex-direction: column; gap: 8px; font-size: var(--nk-fs-sm); }
.compare-list div { display: flex; gap: 10px; align-items: baseline; }
.compare-list dt { flex: 0 0 130px; color: var(--nk-ink-2); font-weight: 500; }
.compare-list dd { margin: 0; overflow-wrap: anywhere; font-weight: 500; white-space: pre-wrap; }
</style>
