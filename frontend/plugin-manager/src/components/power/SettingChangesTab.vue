<template>
  <section v-loading="loading && !loaded" class="panel" data-testid="settings-tab">
    <div class="head">
      <div>
        <h2>{{ t('power.settings.history.title') }}</h2>
        <p class="muted">{{ t('power.settings.history.hint') }}</p>
      </div>
      <div class="head-actions">
        <el-select
          v-model="statusFilter"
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
      </div>
    </div>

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
    <p v-if="note" class="muted status-note" role="status" data-testid="settings-note">{{ note }}</p>

    <section v-if="pendingQuestions.length || questionsError" class="pending-asks" data-testid="settings-pending-asks">
      <div class="pending-head">
        <h3>{{ t('power.settings.pending.title', { count: pendingQuestions.length }) }}</h3>
        <p class="muted">{{ t('power.settings.pending.hint') }}</p>
      </div>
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
        class="pending-card"
        :data-pending-task="item.task_id"
      >
        <p v-if="failedOf({ id: item.task_id })" class="pending-error" role="alert" data-testid="settings-pending-error">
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
    </section>

    <el-empty v-if="loaded && !changes.length" :description="t('power.settings.history.empty')" data-testid="settings-empty" />

    <table v-else-if="changes.length" class="rows" data-testid="settings-table">
      <thead>
        <tr>
          <th>{{ t('power.settings.history.columns.time') }}</th>
          <th>{{ t('power.settings.history.columns.character') }}</th>
          <th>{{ t('power.settings.history.columns.setting') }}</th>
          <th>{{ t('power.settings.history.columns.change') }}</th>
          <th>{{ t('power.settings.history.columns.status') }}</th>
          <th />
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in changes" :key="item.change_id" :data-change-id="item.change_id">
          <td class="muted small time-col">{{ formatTime(item.created_at) }}</td>
          <td class="char-col">
            <div class="char-name">{{ characterLabel(item) }}</div>
            <div v-if="scopeHint(item)" class="muted small">{{ scopeHint(item) }}</div>
          </td>
          <td>
            <div class="title">{{ settingKeyLabel(item.setting_key, t, te) }}</div>
            <div class="tags">
              <el-tag size="small" effect="plain" :type="riskTagType(item.risk)" data-testid="setting-risk-badge">
                {{ riskLabel(item.risk) }}
              </el-tag>
              <el-tag size="small" effect="plain" type="info" data-testid="setting-via-badge">
                {{ viaLabel(item.via) }}
              </el-tag>
              <el-tag v-if="item.restarts_session" size="small" effect="plain" type="warning">
                {{ t('power.settings.badges.restartsSession') }}
              </el-tag>
              <el-tag v-if="item.clears_recent_history" size="small" effect="plain" type="danger">
                {{ t('power.settings.badges.clearsRecentHistory') }}
              </el-tag>
            </div>
          </td>
          <td class="diff-col">
            <div class="diff-preview" data-testid="setting-diff-preview">
              <span class="val-old">{{ formatValuePreview(item.old_value, item.setting_key) }}</span>
              <span class="arrow" aria-hidden="true">→</span>
              <span class="val-new">{{ formatValuePreview(item.new_value, item.setting_key) }}</span>
            </div>
          </td>
          <td>
            <el-tag
              size="small"
              effect="plain"
              :type="item.status === 'applied' ? 'success' : 'info'"
              data-testid="setting-status-badge"
            >
              {{ statusLabel(item.status) }}
            </el-tag>
          </td>
          <td class="act">
            <el-button
              v-if="item.status === 'applied'"
              size="small"
              type="primary"
              plain
              :loading="busy === item.change_id"
              :disabled="busy !== ''"
              :data-setting-restore="item.change_id"
              @click="onClickRestore(item)"
            >
              {{ t('power.settings.history.restore') }}
            </el-button>
            <span v-else class="muted small">{{ t('power.settings.status.reverted') }}</span>
          </td>
        </tr>
      </tbody>
    </table>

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
  </section>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  extractSettingDrift, isSelfSettingsTaskId, listConsoleQuestions, listSettingChanges, rollbackSettingChange,
  selfSettingsErrorCode,
} from '@/api/selfSettings'
import type { ConsoleQuestionRow, SettingChange } from '@/api/selfSettings'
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

const { t, te, locale } = useI18n()
const changes = ref<SettingChange[]>([])
const pendingQuestions = ref<ConsoleQuestionRow[]>([])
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

function riskTagType(risk: string): 'danger' | 'warning' | 'info' {
  if (risk === 'persona') return 'danger'
  if (risk === 'medium') return 'warning'
  return 'info'
}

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
    await rollbackSettingChange(item.change_id, { force })
    confirmOpen.value = false
    confirmTarget.value = null
    closeDriftDialog()
    note.value = t('power.settings.history.restored', {
      setting: settingKeyLabel(item.setting_key, t, te),
    })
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
.panel { background: var(--nk-card); border: 1px solid var(--nk-card-edge); box-shadow: var(--nk-card-shadow); border-radius: var(--nk-r-card); padding: 18px 20px; }
.head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 12px; }
.head h2 { margin: 0 0 4px; font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.head-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
.status-filter { width: 140px; }
.muted { color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; margin: 0; }
.small { font-size: var(--nk-fs-xs); }
.block { margin-bottom: 12px; }
.status-note { margin-bottom: 10px; color: var(--nk-primary-ink); }
.pending-asks { display: flex; flex-direction: column; gap: 10px; margin-bottom: 16px; padding: 12px 14px; border-radius: var(--nk-r-ctl); border: 1px solid var(--nk-card-edge); border-left: 3px solid var(--nk-warn); background: var(--nk-card); }
.pending-head h3 { margin: 0 0 2px; font-size: var(--nk-fs-sm); font-weight: 500; }
.pending-card { display: flex; flex-direction: column; gap: 6px; }
.pending-error { margin: 0; color: var(--nk-danger); font-size: var(--nk-fs-sm); }
.rows { width: 100%; border-collapse: collapse; margin-top: 8px; }
.rows th, .rows td { text-align: left; padding: 10px 8px; border-top: 1px solid var(--nk-card-edge); vertical-align: top; }
.rows th { border-top: 0; font-weight: 500; font-size: var(--nk-fs-sm); color: var(--nk-ink-2); }
.time-col { white-space: nowrap; }
.char-col { white-space: nowrap; }
.char-name { font-weight: 500; }
.title { font-weight: 500; overflow-wrap: anywhere; }
.tags { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }
.diff-col { max-width: 300px; }
.diff-preview { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px; font-size: var(--nk-fs-xs); line-height: 1.5; overflow-wrap: anywhere; }
.val-old { color: var(--nk-ink-2); text-decoration: line-through; background: var(--nk-surface-sunken); padding: 1px 6px; border-radius: var(--nk-r-mark); white-space: pre-wrap; }
.arrow { color: var(--nk-ink-2); }
.val-new { color: var(--nk-primary-ink); font-weight: 500; background: var(--nk-primary-soft); padding: 1px 6px; border-radius: var(--nk-r-mark); white-space: pre-wrap; }
.act { text-align: right; white-space: nowrap; }
.dialog-lead { margin: 0 0 12px; line-height: 1.6; }
.compare-list { margin: 0; padding: 10px 12px; border-radius: var(--nk-r-row); background: var(--nk-surface-sunken); display: flex; flex-direction: column; gap: 8px; font-size: var(--nk-fs-sm); }
.compare-list div { display: flex; gap: 10px; align-items: baseline; }
.compare-list dt { flex: 0 0 130px; color: var(--nk-ink-2); font-weight: 500; }
.compare-list dd { margin: 0; overflow-wrap: anywhere; font-weight: 500; white-space: pre-wrap; }
</style>
