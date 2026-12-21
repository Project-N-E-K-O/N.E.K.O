<template>
  <div class="model-api">
    <!-- ── Frameless briefing header (single lit primary CTA) ── -->
    <header class="model-hero">
      <div class="model-hero__main">
        <h1 class="model-hero__title">
          <span class="nk-capbox">{{ t('modelApi.title') }}</span>
        </h1>
        <div class="model-hero__meta">
          <span class="nk-capbox">{{ t('modelApi.subtitle') }}</span>
        </div>
      </div>

      <div class="model-hero__actions">
        <el-button type="primary" data-testid="add-slot" @click="editSlot()">
          {{ t('modelApi.addSlot') }}
        </el-button>
      </div>
    </header>

    <!-- ── Single-row underline tab bar + context refresh ── -->
    <div class="view-bar">
      <div class="view-tabs" role="tablist" :aria-label="t('modelApi.title')">
        <button
          id="model-api-tab-slots"
          ref="slotsTabRef"
          type="button"
          role="tab"
          class="view-tabs__btn"
          :class="{ 'is-active': activeTab === 'slots' }"
          :aria-selected="activeTab === 'slots'"
          :tabindex="activeTab === 'slots' ? 0 : -1"
          aria-controls="model-api-panel-slots"
          @click="selectTab('slots')"
          @keydown.left.prevent="selectTab('usage', true)"
          @keydown.right.prevent="selectTab('usage', true)"
          @keydown.end.prevent="selectTab('usage', true)"
        >
          <span class="nk-capbox">{{ t('modelApi.slots') }}</span>
          <span v-if="slots.length > 0" class="view-tabs__count nk-capbox">{{ slots.length }}</span>
        </button>
        <button
          id="model-api-tab-usage"
          ref="usageTabRef"
          type="button"
          role="tab"
          class="view-tabs__btn"
          :class="{ 'is-active': activeTab === 'usage' }"
          :aria-selected="activeTab === 'usage'"
          :tabindex="activeTab === 'usage' ? 0 : -1"
          aria-controls="model-api-panel-usage"
          @click="selectTab('usage')"
          @keydown.left.prevent="selectTab('slots', true)"
          @keydown.right.prevent="selectTab('slots', true)"
          @keydown.home.prevent="selectTab('slots', true)"
        >
          <span class="nk-capbox">{{ t('modelApi.usage') }}</span>
          <span
            v-if="usage && usage.summary.logical_request_count > 0"
            class="view-tabs__count nk-capbox"
          >
            {{ usage.summary.logical_request_count }}
          </span>
        </button>
      </div>

      <div v-if="activeTab === 'slots'" class="view-bar__actions">
        <el-button size="small" :loading="loadingSlots" @click="loadSlots">
          {{ t('common.refresh') }}
        </el-button>
      </div>
    </div>

    <!-- ── Panel 1: Model slots ── -->
    <section
      v-show="activeTab === 'slots'"
      id="model-api-panel-slots"
      role="tabpanel"
      aria-labelledby="model-api-tab-slots"
      class="tab-panel"
    >
      <el-alert
        v-if="slotsError"
        class="panel-alert"
        :title="slotsError"
        type="error"
        :closable="false"
        show-icon
      />

      <div v-loading="loadingSlots" class="slot-grid">
        <div v-if="!loadingSlots && !slotsError && !slots.length" class="slot-empty nk-card">
          <p class="slot-empty__title">{{ t('modelApi.noSlots') }}</p>
        </div>

        <article
          v-for="slot in slots"
          :key="slot.id"
          class="slot-card nk-card"
          :data-slot-id="slot.id"
        >
          <header class="slot-card__head">
            <h2 class="slot-card__title">
              <span class="nk-capbox">{{ slot.name }}</span>
            </h2>
            <span class="slot-source">
              <span class="status-dot" :class="slotSourceDotClass(slot)" aria-hidden="true" />
              <span class="nk-capbox">
                {{ slot.source === 'host_follow' ? t(`modelApi.hostApi.${slot.host_api}`) : protocolLabel(slot.protocol) }}
              </span>
            </span>
          </header>

          <div class="slot-identity">
            <template v-if="slot.source === 'host_follow'">
              <div
                v-if="slot.host_status?.configured"
                class="slot-model"
              >
                {{ hostSlotModelLabel(slot) }}
              </div>
              <div v-else class="slot-host-issue" role="status">
                <span class="status-dot status-dot--warn" aria-hidden="true" />
                <span>{{ hostSlotModelLabel(slot) }}</span>
              </div>
              <p class="slot-host-hint">{{ t('modelApi.hostManagedHint') }}</p>
            </template>
            <template v-else>
              <div class="slot-model">{{ slot.model }}</div>
              <p class="endpoint" :title="slot.base_url">{{ slot.base_url }}</p>
            </template>

            <div class="capabilities" :aria-label="t('modelApi.capabilities')">
              <template v-for="(capability, index) in slot.capabilities" :key="capability">
                <span v-if="index > 0" class="meta-sep" aria-hidden="true">·</span>
                <span class="capability-item">{{ t(`modelApi.capability.${capability}`) }}</span>
              </template>
            </div>
          </div>

          <dl class="slot-details">
            <div class="slot-kv">
              <dt><span class="nk-capbox">{{ t('modelApi.key') }}</span></dt>
              <dd class="slot-kv__val">
                <span class="status-dot" :class="slotKeyDotClass(slot)" aria-hidden="true" />
                <span class="nk-capbox">
                  {{ slot.source === 'host_follow' ? t('modelApi.hostManagedKey') : t(slot.api_key ? 'modelApi.keySet' : 'modelApi.keyEmpty') }}
                </span>
              </dd>
            </div>
            <div class="slot-kv">
              <dt><span class="nk-capbox">{{ t('modelApi.timeout') }}</span></dt>
              <dd class="slot-kv__num">
                {{ t('modelApi.seconds', { count: slot.timeout_seconds }) }}
              </dd>
            </div>
            <div class="slot-kv">
              <dt><span class="nk-capbox">{{ t('modelApi.fallback') }}</span></dt>
              <dd :class="{ muted: !slot.fallback_slot_id }">
                {{ slot.fallback_slot_id ? slotName(slot.fallback_slot_id) : t('modelApi.noFallback') }}
              </dd>
            </div>
          </dl>

          <div class="consumers" :class="{ 'consumers--empty': !slot.bound_by.length }">
            <div class="consumers__head">
              <span class="consumers__label nk-capbox">{{ t('modelApi.usedBy') }}</span>
              <span v-if="!slot.bound_by.length" class="muted nk-capbox">{{ t('modelApi.notBound') }}</span>
              <span v-else class="consumers__count nk-capbox">{{ slot.bound_by.length }}</span>
            </div>
            <div v-if="slot.bound_by.length" class="consumers__list">
              <div
                v-for="binding in slot.bound_by"
                :key="`${binding.plugin_id}:${binding.usage_id}`"
                class="consumer-binding"
              >
                <router-link
                  class="consumer-binding__link"
                  :to="{ path: `/plugins/${encodeURIComponent(binding.plugin_id)}`, query: { tab: 'config' } }"
                >
                  {{ binding.plugin_id }} / {{ binding.usage_id }}
                </router-link>
                <el-button
                  size="small"
                  text
                  class="consumer-binding__btn"
                  :loading="unbindingId === `${binding.plugin_id}:${binding.usage_id}`"
                  :disabled="!!unbindingId"
                  @click="unbindSlot(binding)"
                >
                  {{ t('modelApi.unbind') }}
                </el-button>
              </div>
            </div>
          </div>

          <div
            v-if="testResults[slot.id]"
            class="test-result"
            :class="testResults[slot.id]?.ok ? 'test-result--ok' : 'test-result--error'"
            :role="testResults[slot.id]?.ok ? 'status' : 'alert'"
          >
            <span
              class="status-dot"
              :class="testResults[slot.id]?.ok ? 'status-dot--ok' : 'status-dot--danger'"
              aria-hidden="true"
            />
            <span class="test-result__msg">{{ testResults[slot.id]?.message }}</span>
          </div>

          <footer class="slot-actions">
            <el-button
              size="small"
              type="primary"
              plain
              :disabled="!!testingId"
              @click="editSlot(slot)"
            >
              {{ t('common.edit') }}
            </el-button>
            <el-button
              size="small"
              :loading="testingId === slot.id"
              :disabled="!!testingId && testingId !== slot.id"
              @click="testSlot(slot)"
            >
              {{ t('modelApi.test') }}
            </el-button>
            <el-tooltip :content="t('modelApi.deleteBlocked')" :disabled="!slotInUse(slot)">
              <span class="slot-actions__danger">
                <el-button
                  size="small"
                  type="danger"
                  :disabled="slotInUse(slot) || !!testingId"
                  @click="removeSlot(slot)"
                >
                  {{ t('common.delete') }}
                </el-button>
              </span>
            </el-tooltip>
          </footer>
        </article>
      </div>

      <!-- Progressive disclosure for low-frequency binding & test billing notes -->
      <details class="guide-disclosure">
        <summary class="guide-disclosure__summary">
          <NekoIcon :icon="iconChevDown" class="disclosure-caret" />
          <span class="guide-disclosure__preview">{{ t('modelApi.bindingHint') }}</span>
        </summary>
        <div class="guide-disclosure__body">
          <p class="guide-disclosure__text">{{ t('modelApi.testHint') }}</p>
        </div>
      </details>
    </section>

    <!-- ── Panel 2: Recent usage ── -->
    <section
      v-show="activeTab === 'usage'"
      id="model-api-panel-usage"
      role="tabpanel"
      aria-labelledby="model-api-tab-usage"
      class="tab-panel"
    >
      <!-- Unified 4-column KPI strip (single .nk-card, hairline dividers) -->
      <div v-if="usage" class="usage-summary nk-card">
        <div class="kpi-cell" :class="{ 'is-muted': usage.summary.logical_request_count === 0 }">
          <strong>{{ usage.summary.logical_request_count }}</strong>
          <span>{{ t('modelApi.requests') }}</span>
        </div>
        <div class="kpi-cell" :class="{ 'is-muted': usage.summary.upstream_attempt_count === 0 }">
          <strong>{{ usage.summary.upstream_attempt_count }}</strong>
          <span>{{ t('modelApi.attempts') }}</span>
        </div>
        <div class="kpi-cell" :class="{ 'is-muted': knownTokens === '—' }">
          <strong>{{ knownTokens }}</strong>
          <span>{{ t('modelApi.knownTokens') }}</span>
        </div>
        <div
          class="kpi-cell"
          :class="{ 'is-muted': usage.summary.usage_counts.partial === 0 && usage.summary.usage_counts.unknown === 0 }"
        >
          <strong>{{ usage.summary.usage_counts.partial }} / {{ usage.summary.usage_counts.unknown }}</strong>
          <span>{{ t('modelApi.partialUnknown') }}</span>
        </div>
      </div>

      <el-alert
        v-if="usageError"
        class="panel-alert"
        :title="usageError"
        type="error"
        :closable="false"
        show-icon
      />

      <!-- Unified filter bar + table inside a single card -->
      <div class="usage-panel nk-card">
        <div class="usage-filters">
          <el-input
            v-model="pluginFilter"
            class="usage-filters__plugin mono-input"
            clearable
            :placeholder="t('modelApi.pluginFilter')"
            :aria-label="t('modelApi.pluginFilter')"
            @keydown="enterKey.down"
            @keyup.enter="enterKey.up(loadUsage)"
          />
          <el-select
            v-model="slotFilter"
            class="usage-filters__slot"
            clearable
            :placeholder="t('modelApi.allSlots')"
            :aria-label="t('modelApi.allSlots')"
          >
            <el-option v-for="slot in slots" :key="slot.id" :label="slot.name" :value="slot.id" />
          </el-select>
          <el-button class="usage-filters__refresh" :loading="loadingUsage" @click="loadUsage">
            {{ t('common.refresh') }}
          </el-button>
        </div>

        <div class="usage-table-wrap">
          <el-table
            ref="usageTableRef"
            v-loading="loadingUsage"
            class="usage-table"
            :data="usage?.requests ?? []"
            row-key="request_id"
            :empty-text="t('modelApi.noUsage')"
          >
            <el-table-column type="expand" width="32">
              <template #default="{ row }">
                <div class="attempt-details">
                  <div class="request-id">{{ row.request_id }}</div>
                  <div v-if="!row.attempts.length" class="muted">{{ t('modelApi.noAttempt') }}</div>
                  <div v-for="attempt in row.attempts" :key="attempt.attempt_id" class="attempt-row">
                    <span class="attempt-row__slot">{{ slotName(attempt.slot_id) }}</span>
                    <code class="attempt-row__model">{{ attempt.model }}</code>
                    <span class="attempt-row__status">
                      <span class="status-dot" :class="statusDotClass(attempt.status)" aria-hidden="true" />
                      <span>{{ t(`modelApi.status.${attempt.status}`) }} · <span class="cell-num">{{ duration(attempt.duration_ms) }}</span></span>
                    </span>
                    <span class="attempt-row__tokens">
                      {{ t(`modelApi.usageStatus.${attempt.usage_status}`) }} · {{ t('modelApi.tokenCounts', { input: tokenValue(attempt, 'prompt_tokens'), output: tokenValue(attempt, 'completion_tokens'), total: tokenValue(attempt, 'total_tokens') }) }}
                    </span>
                    <code v-if="attempt.error_code" class="error-code">{{ attempt.error_code }}</code>
                  </div>
                </div>
              </template>
            </el-table-column>
            <el-table-column :label="t('modelApi.time')" min-width="82">
              <template #default="{ row }">
                <span class="cell-num">{{ new Date(row.started_at * 1000).toLocaleString() }}</span>
              </template>
            </el-table-column>
            <el-table-column :label="t('modelApi.consumer')" min-width="116">
              <template #default="{ row }">
                <span v-if="row.plugin_id === '@host:model_probe'">{{ t('modelApi.connectionTest') }}</span>
                <span v-else class="cell-mono">{{ row.plugin_id }} / {{ row.usage_id }}</span>
              </template>
            </el-table-column>
            <el-table-column :label="t('modelApi.slot')" min-width="78">
              <template #default="{ row }">
                <span class="cell-slot">{{ slotName(row.slot_id) }}</span>
              </template>
            </el-table-column>
            <el-table-column :label="t('modelApi.result')" min-width="96">
              <template #default="{ row }">
                <div v-if="row?.status" class="result-cell">
                  <span class="status-inline" :class="`status-inline--${row.status}`">
                    <span class="status-dot" :class="statusDotClass(row.status)" aria-hidden="true" />
                    <span class="nk-capbox">{{ t(`modelApi.status.${row.status}`) }}</span>
                  </span>
                  <code v-if="row.error_code" class="error-code">{{ row.error_code }}</code>
                </div>
              </template>
            </el-table-column>
            <el-table-column :label="t('modelApi.duration')" width="76" align="right">
              <template #default="{ row }">
                <span class="cell-num cell-duration">{{ duration(row.duration_ms) }}</span>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </div>

      <!-- Progressive disclosure for retention & usage notes -->
      <details class="guide-disclosure">
        <summary class="guide-disclosure__summary">
          <NekoIcon :icon="iconChevDown" class="disclosure-caret" />
          <span class="guide-disclosure__preview">
            {{ t('modelApi.knownTokens') }} · {{ t('modelApi.partialUnknown') }}
          </span>
        </summary>
        <div class="guide-disclosure__body">
          <p class="guide-disclosure__text">{{ t('modelApi.usageHint') }}</p>
        </div>
      </details>
    </section>

    <!-- ── Add / Edit Slot Dialog ── -->
    <el-dialog
      v-model="editorOpen"
      :title="t(editingSlot ? 'modelApi.editSlot' : 'modelApi.addSlot')"
      width="640px"
      top="5vh"
      class="model-slot-dialog"
      :close-on-click-modal="false"
      :close-on-press-escape="!saving"
      :show-close="!saving"
      @closed="clearEditor"
    >
      <el-form label-position="top" class="slot-form" @submit.prevent="saveSlot">
        <el-alert v-if="formError" class="dialog-alert" :title="formError" type="error" :closable="false" show-icon />

        <div class="form-pair">
          <el-form-item :label="t('modelApi.name')" required>
            <el-input v-model="form.name" data-testid="slot-name" maxlength="128" :disabled="saving" />
          </el-form-item>
          <el-form-item :label="t('modelApi.source')" required>
            <el-select v-model="form.source" data-testid="slot-source" :disabled="saving">
              <el-option :label="t('modelApi.sourceManual')" value="manual" />
              <el-option :label="t('modelApi.sourceHost')" value="host_follow" />
            </el-select>
          </el-form-item>
        </div>
        <p class="form-section-hint">{{ t('modelApi.sourceHint') }}</p>

        <div class="form-section">
          <template v-if="form.source === 'host_follow'">
            <el-form-item :label="t('modelApi.hostApiLabel')" required>
              <el-select v-model="form.host_api" data-testid="slot-host-api" :disabled="saving">
                <el-option :label="t('modelApi.hostApi.agent_advanced')" value="agent_advanced" />
                <el-option :label="t('modelApi.hostApi.agent')" value="agent" />
                <el-option :label="t('modelApi.hostApi.agent_small')" value="agent_small" />
              </el-select>
              <p class="form-context-note">{{ t(`modelApi.hostHint.${form.host_api}`) }}</p>
            </el-form-item>
          </template>
          <template v-else>
            <div class="form-pair">
              <el-form-item :label="t('modelApi.protocol')" required>
                <el-select v-model="form.protocol" :disabled="saving">
                  <el-option label="OpenAI Chat Completions" value="openai_chat" />
                  <el-option label="Anthropic Messages" value="anthropic_messages" />
                  <el-option label="Alibaba Cloud Bailian (DashScope)" value="dashscope" />
                  <el-option label="llama.cpp / vLLM / SGLang (chat_template_kwargs)" value="chat_template" />
                </el-select>
              </el-form-item>
              <el-form-item :label="t('modelApi.model')" required>
                <el-input
                  v-model="form.model"
                  class="mono-input"
                  data-testid="slot-model"
                  maxlength="256"
                  :disabled="saving"
                />
              </el-form-item>
            </div>

            <el-form-item :label="t('modelApi.endpoint')" required>
              <el-input
                v-model="form.base_url"
                class="mono-input"
                data-testid="slot-endpoint"
                :placeholder="endpointPlaceholder"
                :disabled="saving"
              />
              <p class="field-hint">{{ t('modelApi.endpointHint') }}</p>
            </el-form-item>

            <el-form-item :label="t('modelApi.key')" @input.capture="form.key_edited = true">
              <el-input
                v-model="form.api_key"
                class="mono-input"
                data-testid="slot-key"
                :type="form.key_edited ? 'password' : 'text'"
                autocomplete="new-password"
                :placeholder="t('modelApi.keyPlaceholder')"
                :disabled="saving"
                @copy="copyMaskedKey"
                @cut="copyMaskedKey"
                @focus="selectMaskedKey"
              />
              <p class="field-hint">{{ t('modelApi.keyEditHint') }}</p>
              <p v-if="keyUpdateRequired" class="field-error">{{ t('modelApi.keyUpdateRequired') }}</p>
            </el-form-item>
          </template>
        </div>

        <div class="form-section">
          <el-form-item :label="t('modelApi.capabilities')">
            <el-checkbox-group v-model="form.capabilities" class="cap-group" :disabled="saving">
              <el-checkbox
                v-for="capability in capabilities"
                :key="capability"
                :value="capability"
                :disabled="capability === 'text'"
              >
                {{ t(`modelApi.capability.${capability}`) }}
              </el-checkbox>
            </el-checkbox-group>
            <p class="field-hint">{{ t('modelApi.capabilitiesHint') }}</p>
          </el-form-item>
        </div>

        <!-- Progressive disclosure for timeout, output token cap, and fallback slot -->
        <details
          class="dialog-advanced"
          :open="advancedOpen"
          @toggle="onAdvancedToggle"
        >
          <summary class="dialog-advanced__summary">
            <NekoIcon :icon="iconChevDown" class="disclosure-caret" />
            <span class="dialog-advanced__summary-text">
              <span>{{ t('modelApi.timeout') }}</span>
              <span class="dialog-advanced__val">{{ t('modelApi.seconds', { count: form.timeout_seconds }) }}</span>
              <span class="meta-sep" aria-hidden="true">·</span>
              <span>{{ t('modelApi.fallback') }}</span>
              <span class="dialog-advanced__val">
                {{ form.fallback_slot_id ? slotName(form.fallback_slot_id) : t('modelApi.noFallback') }}
              </span>
              <template v-if="form.max_output_tokens != null">
                <span class="meta-sep" aria-hidden="true">·</span>
                <span>{{ t('modelApi.maxTokens') }}</span>
                <span class="dialog-advanced__val">{{ form.max_output_tokens }}</span>
              </template>
            </span>
          </summary>

          <div class="dialog-advanced__body">
            <div class="form-pair">
              <el-form-item :label="t('modelApi.maxTokens')">
                <el-input-number
                  v-model="form.max_output_tokens"
                  class="num-input"
                  :min="1"
                  :max="1000000"
                  :precision="0"
                  :disabled="saving"
                  placeholder="1024"
                />
              </el-form-item>
              <el-form-item :label="t('modelApi.timeout')">
                <el-input-number
                  v-model="form.timeout_seconds"
                  class="num-input"
                  :min="1"
                  :max="300"
                  :disabled="saving"
                />
                <p class="field-hint">{{ t('modelApi.timeoutHint') }}</p>
              </el-form-item>
            </div>
            <el-form-item :label="t('modelApi.fallback')">
              <el-select
                v-model="form.fallback_slot_id"
                clearable
                :placeholder="t('modelApi.noFallback')"
                :disabled="saving"
              >
                <el-option v-for="slot in fallbackSlots" :key="slot.id" :value="slot.id" :label="slot.name" />
              </el-select>
              <p class="field-hint">{{ t('modelApi.fallbackHint') }}</p>
            </el-form-item>
          </div>
        </details>
      </el-form>

      <template #footer>
        <div class="dialog-footer">
          <el-button text :disabled="saving" @click="editorOpen = false">{{ t('common.cancel') }}</el-button>
          <el-button
            type="primary"
            :loading="saving"
            :disabled="keyUpdateRequired"
            data-testid="save-slot"
            @click="saveSlot"
          >
            {{ t('common.save') }}
          </el-button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { iconChevDown } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessageBox } from 'element-plus'
import { createModelSlot, deleteModelBinding, deleteModelSlot, getModelUsage, listModelSlots, testModelSlot, updateModelSlot } from '@/api/models'
import { useEnterKey } from '@/utils/enterKey'
import { bindingErrorKey } from '@/utils/model-binding-error'
import { formatHttpError } from '@/utils/request'
import type { ModelCapability, ModelRequestStatus, ModelSlot, ModelUsageAttempt, ModelUsageResult } from '@/types/model-api'
import { DEFAULT_MODEL_TIMEOUT_SECONDS, maskedKeyCopy, modelSlotForm, modelSlotPayload, needsModelKeyUpdate } from './model-api-form'

const { t } = useI18n()
const route = useRoute()
const activeTab = ref<'slots' | 'usage'>(route.query.tab === 'usage' ? 'usage' : 'slots')
const slotsTabRef = ref<HTMLButtonElement | null>(null)
const usageTabRef = ref<HTMLButtonElement | null>(null)
const usageTableRef = ref<{ doLayout?: () => void } | null>(null)
const slots = ref<ModelSlot[]>([])
const loadingSlots = ref(false)
const slotsError = ref('')
const usage = ref<ModelUsageResult | null>(null)
const loadingUsage = ref(false)
const usageError = ref('')
const pluginFilter = ref(typeof route.query.plugin_id === 'string' ? route.query.plugin_id : '')
// Enter that picks a word of an input method is not Enter that filters.
const enterKey = useEnterKey()
const slotFilter = ref(typeof route.query.slot_id === 'string' ? route.query.slot_id : '')
const editorOpen = ref(false)
const editingSlot = ref<ModelSlot | null>(null)
const advancedOpen = ref(false)
const form = reactive(modelSlotForm())
const saving = ref(false)
const formError = ref('')
const testingId = ref('')
const unbindingId = ref('')
const testResults = reactive<Record<string, { ok: boolean; message: string }>>({})
const capabilities: ModelCapability[] = ['text', 'image_input', 'tool_calling', 'streaming']
// Worked out here and not in the template: compared there, vue-tsc 3.3 takes `form` for a ref in what follows.
const ENDPOINT_PLACEHOLDERS: Record<string, string> = {
  openai_chat: 'https://api.openai.com/v1',
  anthropic_messages: 'https://api.anthropic.com',
  chat_template: 'http://127.0.0.1:8080/v1',
  dashscope: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
}
const endpointPlaceholder = computed(() => ENDPOINT_PLACEHOLDERS[form.protocol] ?? 'https://api.openai.com/v1')
const keyUpdateRequired = computed(() => needsModelKeyUpdate(form, editingSlot.value))
const fallbackSlots = computed(() => slots.value.filter(slot => slot.id !== editingSlot.value?.id && form.capabilities.every(capability => slot.capabilities.includes(capability))))
const knownTokens = computed(() => {
  const summary = usage.value?.summary
  // A partial snapshot may contain only input tokens; an absent total is not zero.
  return summary && (summary.usage_counts.reported > 0 || summary.tokens.total_tokens > 0) ? summary.tokens.total_tokens.toLocaleString() : '—'
})
const errorMessage = (error: unknown) => formatHttpError(error) || t('messages.requestFailed')
const PROTOCOL_LABELS: Record<string, string> = {
  openai_chat: 'OpenAI Chat',
  anthropic_messages: 'Anthropic',
  chat_template: 'llama.cpp / vLLM / SGLang',
  dashscope: 'DashScope',
}
const protocolLabel = (protocol: string) => PROTOCOL_LABELS[protocol] ?? 'OpenAI Chat'
const hostSlotModelLabel = (slot: ModelSlot) => {
  if (slot.host_status?.configured) return slot.host_status.model
  const code = slot.host_status?.error_code
  // Known states use translated labels; the server message is English and
  // only serves as a fallback for codes this UI does not know yet.
  if (code === 'host_api_unsupported') return t('modelApi.hostUnsupported')
  if (!code || code === 'host_api_not_configured') return t('modelApi.hostNotConfigured')
  return slot.host_status?.message || t('modelApi.hostNotConfigured')
}
const slotName = (id: string) => slots.value.find(slot => slot.id === id)?.name ?? id
const duration = (ms: number) => `${(ms / 1000).toFixed(1)} s`
const tokenValue = (attempt: ModelUsageAttempt, field: 'prompt_tokens' | 'completion_tokens' | 'total_tokens') => attempt.usage_status === 'unknown' ? '—' : (attempt.usage?.[field]?.toLocaleString() ?? '—')
const slotInUse = (slot: ModelSlot) => slot.bound_by.length > 0 || slots.value.some(other => other.fallback_slot_id === slot.id)
const slotSourceDotClass = (slot: ModelSlot) => {
  if (slot.source === 'host_follow') {
    return slot.host_status?.configured ? 'status-dot--ok' : 'status-dot--warn'
  }
  return 'status-dot--primary'
}
const slotKeyDotClass = (slot: ModelSlot) => {
  if (slot.source === 'host_follow') {
    return slot.host_status?.configured ? 'status-dot--ok' : 'status-dot--warn'
  }
  return slot.api_key ? 'status-dot--ok' : 'status-dot--off'
}
const statusDotClass = (status: ModelRequestStatus) => {
  if (status === 'success') return 'status-dot--ok'
  if (status === 'cancelled') return 'status-dot--off'
  return 'status-dot--danger'
}

function selectTab(tab: 'slots' | 'usage', focusTab = false) {
  activeTab.value = tab
  if (focusTab) {
    ;(tab === 'slots' ? slotsTabRef.value : usageTabRef.value)?.focus()
  }
  if (tab === 'usage') {
    void nextTick(() => usageTableRef.value?.doLayout?.())
  }
}

function onAdvancedToggle(event: Event) {
  const details = event.target as HTMLDetailsElement | null
  if (details) advancedOpen.value = details.open
}

function hasCustomAdvanced(slot?: ModelSlot): boolean {
  if (!slot) return false
  return Boolean(
    slot.defaults.max_output_tokens != null
    || slot.timeout_seconds !== DEFAULT_MODEL_TIMEOUT_SECONDS
    || slot.fallback_slot_id,
  )
}

let slotsGeneration = 0
async function loadSlots() {
  const revision = ++slotsGeneration
  loadingSlots.value = true
  slotsError.value = ''
  try { const result = await listModelSlots(); if (revision === slotsGeneration) slots.value = result.slots }
  catch (error) { if (revision !== slotsGeneration) return; slots.value = []; slotsError.value = bindingErrorKey(error) === 'bindingErrors.unknown' ? t('modelApi.bindingErrors.unknown') : errorMessage(error) }
  finally { if (revision === slotsGeneration) loadingSlots.value = false }
}
async function loadUsage() {
  if (loadingUsage.value) return
  loadingUsage.value = true
  usageError.value = ''
  try { usage.value = await getModelUsage({ plugin_id: pluginFilter.value.trim() || undefined, slot_id: slotFilter.value || undefined, limit: 100 }) }
  catch (error) { usage.value = null; usageError.value = errorMessage(error) }
  finally { loadingUsage.value = false }
}
function editSlot(slot?: ModelSlot) {
  editingSlot.value = slot ?? null
  Object.assign(form, modelSlotForm(slot))
  advancedOpen.value = hasCustomAdvanced(slot)
  formError.value = ''
  editorOpen.value = true
}
function clearEditor() {
  // Drop the replacement key from component state as soon as the editor closes.
  Object.assign(form, modelSlotForm())
  editingSlot.value = null
  advancedOpen.value = false
  formError.value = ''
}
function selectMaskedKey(event: FocusEvent) {
  if (form.api_key && !form.key_edited) (event.target as HTMLInputElement).select()
}
function copyMaskedKey(event: ClipboardEvent) {
  event.preventDefault()
  event.clipboardData?.setData('text/plain', form.key_edited ? maskedKeyCopy(form.api_key) : form.initial_api_key)
}
async function saveSlot() {
  if (saving.value || keyUpdateRequired.value) return
  if (!form.name.trim() || (form.source === 'manual' && (!form.model.trim() || !form.base_url.trim()))) { formError.value = t('modelApi.requiredFields'); return }
  saving.value = true
  formError.value = ''
  try {
    const payload = modelSlotPayload(form)
    const saved = editingSlot.value ? await updateModelSlot(editingSlot.value.id, payload) : await createModelSlot(payload)
    delete testResults[saved.id]
    editorOpen.value = false
    form.api_key = ''
    await loadSlots()
  } catch (error) { formError.value = errorMessage(error) }
  finally { saving.value = false }
}
async function removeSlot(slot: ModelSlot) {
  try { await ElMessageBox.confirm(t('modelApi.deleteConfirm', { name: slot.name }), t('common.delete'), { type: 'warning', confirmButtonText: t('common.delete'), cancelButtonText: t('common.cancel') }) }
  catch { return }
  try { await deleteModelSlot(slot.id); delete testResults[slot.id]; await loadSlots() }
  catch (error) { slotsError.value = errorMessage(error) }
}
async function unbindSlot(binding: ModelSlot['bound_by'][number]) {
  if (unbindingId.value) return
  unbindingId.value = `${binding.plugin_id}:${binding.usage_id}`
  try {
    try { await ElMessageBox.confirm(t('modelApi.unbindConfirm', { plugin: binding.plugin_id, usage: binding.usage_id }), t('modelApi.unbind'), { type: 'warning', confirmButtonText: t('modelApi.unbind'), cancelButtonText: t('common.cancel') }) }
    catch { return }
    await deleteModelBinding(binding.plugin_id, binding.usage_id, binding.version)
    await loadSlots()
  } catch (error) {
    await loadSlots()
    if (!slotsError.value) {
      const key = bindingErrorKey(error)
      if (key !== 'bindingErrors.unknown') slotsError.value = t(`modelApi.${key}`)
      else if (slots.value.some(slot => slot.bound_by.some(item => item.plugin_id === binding.plugin_id && item.usage_id === binding.usage_id))) slotsError.value = t('modelApi.bindingErrors.failed')
    }
  }
  finally { unbindingId.value = '' }
}
async function testSlot(slot: ModelSlot) {
  if (testingId.value) return
  testingId.value = slot.id
  delete testResults[slot.id]
  try {
    const result = await testModelSlot(slot.id)
    testResults[slot.id] = { ok: true, message: t('modelApi.testSuccess', { duration: duration(result.duration_ms) }) }
  } catch (error) { testResults[slot.id] = { ok: false, message: errorMessage(error) } }
  finally { testingId.value = ''; void loadUsage() }
}
onMounted(() => { void loadSlots(); void loadUsage() })
</script>

<style scoped>
.model-api {
  width: 100%;
  max-width: 1240px;
  margin: 0 auto;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  padding: var(--content-padding);
  color: var(--nk-ink);
}

/* ── Frameless briefing header (Dashboard cadence) ── */
.model-hero {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-3) var(--nk-s-4);
  padding: var(--nk-s-1) var(--nk-s-1) 0;
}

.model-hero__main {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  min-width: 0;
  flex: 1 1 240px;
}

.model-hero__title {
  margin: 0;
  display: inline-flex;
  align-items: center;
  font: var(--nk-type-page-title);
  letter-spacing: calc(var(--nk-ls, 1) * 0.02em);
  color: var(--nk-ink);
}

.model-hero__meta {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-1) var(--nk-s-2);
  min-height: 20px;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.model-hero__actions {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-shrink: 0;
}

.meta-sep {
  color: var(--nk-ink-3);
  user-select: none;
}

/* ── Static 8px status dot (zero idle animation per §3.5) ── */
.status-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--nk-ink-3);
}

.status-dot--ok { background: var(--nk-ok); }
.status-dot--warn { background: var(--nk-warn); }
.status-dot--danger { background: var(--nk-danger); }
.status-dot--primary { background: var(--nk-primary); }
.status-dot--off { background: var(--nk-ink-3); }

/* ── Unified hairline view bar (underline tabs + contextual refresh) ── */
.view-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-2) var(--nk-s-4);
  border-bottom: 1px solid var(--nk-line);
}

.view-tabs {
  display: inline-flex;
  align-items: stretch;
  gap: var(--nk-s-1);
  min-width: 0;
}

.view-tabs__btn {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: var(--nk-s-2) var(--nk-s-3) 10px;
  border: 0;
  border-radius: var(--nk-r-row) var(--nk-r-row) 0 0;
  background: transparent;
  color: var(--nk-ink-2);
  font: 500 var(--nk-fs-sm) / 1.3 var(--nk-font);
  letter-spacing: calc(var(--nk-ls, 1) * .08em);
  white-space: nowrap;
  cursor: pointer;
  transition:
    color var(--nk-t-base) var(--nk-ease),
    background-color var(--nk-t-base) var(--nk-ease);
}

.view-tabs__btn::after {
  content: "";
  position: absolute;
  left: 8px;
  right: 8px;
  bottom: -1px;
  height: 2.5px;
  border-radius: 2px 2px 0 0;
  background: var(--nk-primary);
  opacity: 0;
  transform: scaleX(.5);
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-base) var(--nk-ease);
}

.view-tabs__btn:hover {
  color: var(--nk-ink);
  background: var(--nk-primary-soft);
}

.view-tabs__btn.is-active {
  color: var(--nk-primary-ink);
}

.view-tabs__btn.is-active::after {
  opacity: 1;
  transform: scaleX(1);
}

.view-tabs__btn:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: -2px;
}

.view-tabs__count {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink-3);
}

.view-tabs__btn.is-active .view-tabs__count {
  color: var(--nk-primary-ink);
}

.view-bar__actions {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding-bottom: 6px;
}

/* ── Tab panel container ── */
.tab-panel {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  min-width: 0;
  animation: nk-rise var(--nk-t-base) var(--nk-ease) backwards;
}

.panel-alert {
  width: 100%;
}

/* ── Slots grid & flat-surface cards ── */
.slot-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 380px), 1fr));
  gap: var(--nk-s-4);
  align-items: stretch;
  min-height: 140px;
}

.slot-empty {
  grid-column: 1 / -1;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--nk-s-2);
  padding: var(--nk-s-6);
}

.slot-empty__title {
  margin: 0;
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
}

.slot-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  padding: var(--nk-s-5);
  transition:
    border-color var(--nk-t-base) var(--nk-ease),
    box-shadow var(--nk-t-base) var(--nk-ease);
}

.slot-card:hover {
  box-shadow: var(--nk-hover-ring), 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
}

.slot-card__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--nk-s-1) var(--nk-s-3);
}

.slot-card__title {
  margin: 0;
  min-width: 0;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-page-title-track);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.slot-source {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
  max-width: 100%;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  overflow-wrap: anywhere;
}

.slot-identity {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-1);
  padding: var(--nk-s-2) 0 var(--nk-s-3);
  min-width: 0;
}

.slot-model {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: 0;
  line-height: 1.45;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
  -webkit-user-select: text;
  user-select: text;
}

.slot-host-issue {
  display: inline-flex;
  align-items: baseline;
  gap: var(--nk-s-2);
  font: var(--nk-type-hint);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-warn);
  overflow-wrap: anywhere;
}

.slot-host-issue .status-dot {
  align-self: center;
}

.slot-host-hint {
  margin: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  line-height: 1.5;
}

.endpoint {
  margin: 0;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  line-height: 1.45;
  color: var(--nk-ink-2);
  overflow-wrap: anywhere;
  -webkit-user-select: text;
  user-select: text;
}

/* Pure typography capability strip (de-pilled) */
.capabilities {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px 6px;
  margin-top: var(--nk-s-1);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.capability-item {
  color: var(--nk-ink-2);
}

/* Compact key-value spec list (borderless rows inside hairline section) */
.slot-details {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  margin: 0;
  padding: var(--nk-s-3) 0;
  border-top: 1px solid var(--nk-line);
}

.slot-kv {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-4);
  font-size: var(--nk-fs-sm);
}

.slot-kv dt {
  flex-shrink: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.slot-kv dd {
  margin: 0;
  min-width: 0;
  text-align: right;
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.slot-kv__val {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
}

.slot-kv__num {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink);
}

/* Consumers section */
.consumers {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  padding: 9px 0 var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.consumers--empty {
  padding-bottom: 9px;
}

.consumers__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.consumers__label {
  color: var(--nk-ink-2);
}

.consumers__count {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink);
}

.consumers__list {
  display: flex;
  flex-direction: column;
}

.consumer-binding {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  padding: 6px 0;
}

.consumer-binding + .consumer-binding {
  border-top: 1px dashed var(--nk-line);
}

.consumer-binding__link {
  min-width: 0;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  line-height: 1.45;
  color: var(--nk-primary-ink);
  text-decoration: none;
  overflow-wrap: anywhere;
}

.consumer-binding__link:hover {
  text-decoration: underline;
}

.consumer-binding__link:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
  border-radius: var(--nk-r-mark);
}

.consumer-binding__btn {
  flex-shrink: 0;
  height: 24px;
  padding: 0 var(--nk-s-2);
  font-size: var(--nk-fs-xs);
}

/* Flat inline connection test feedback (neutral sunken fill + 3px semantic bar) */
.test-result {
  position: relative;
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  margin-bottom: var(--nk-s-3);
  padding: var(--nk-s-2) var(--nk-s-3) var(--nk-s-2) calc(var(--nk-s-3) + 3px);
  border-radius: 0 var(--nk-r-row) var(--nk-r-row) 0;
  background: var(--nk-surface-sunken);
  color: var(--nk-ink);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.test-result::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  border-radius: 2px;
  background: var(--test-accent, var(--nk-primary));
  pointer-events: none;
}

.test-result--ok {
  --test-accent: var(--nk-ok);
  color: var(--nk-ok);
}

.test-result--error {
  --test-accent: var(--nk-danger);
  color: var(--nk-danger);
}

.test-result__msg {
  min-width: 0;
}

/* Card footer actions: tonal Edit, secondary Test, trailing danger Delete */
.slot-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
  margin-top: auto;
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.slot-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.slot-actions__danger {
  display: inline-flex;
  margin-inline-start: auto;
}

/* Override Element Plus white-on-pink disabled danger text so bound-slot Delete stays legible in both themes */
.slot-actions__danger :deep(.el-button--danger.is-disabled),
.slot-actions__danger :deep(.el-button--danger.is-disabled:hover),
.slot-actions__danger :deep(.el-button--danger.is-disabled:focus-visible) {
  background: var(--nk-danger-soft);
  border-color: transparent;
  color: var(--nk-danger);
  opacity: 0.64;
}

.muted {
  color: var(--nk-ink-3);
}

/* ── Native <details> progressive disclosure ── */
/* The fold arrow: the registry's chev-down, pointing right while closed and down when open. */
.disclosure-caret {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
  transform: rotate(-90deg);
  transition: transform var(--nk-t-base) var(--nk-ease);
}

.guide-disclosure {
  border-top: 1px solid var(--nk-line);
  padding-top: var(--nk-s-2);
}

.guide-disclosure__summary {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-1) var(--nk-s-2);
  margin: 0 calc(var(--nk-s-2) * -1);
  border-radius: var(--nk-r-row);
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  cursor: pointer;
  list-style: none;
  user-select: none;
  transition:
    color var(--nk-t-base) var(--nk-ease),
    background-color var(--nk-t-base) var(--nk-ease);
}

.guide-disclosure__summary::-webkit-details-marker {
  display: none;
}

.guide-disclosure__summary:hover {
  color: var(--nk-ink);
  background: var(--nk-primary-soft);
}

.guide-disclosure__summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: -2px;
}

.guide-disclosure[open] .disclosure-caret {
  transform: none;
}

.guide-disclosure__preview {
  min-width: 0;
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 1;
  overflow: hidden;
  line-height: 1.5;
}

.guide-disclosure[open] .guide-disclosure__preview {
  -webkit-line-clamp: unset;
  overflow: visible;
  color: var(--nk-ink);
}

.guide-disclosure::details-content,
.dialog-advanced::details-content {
  opacity: 0;
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    content-visibility var(--nk-t-base) allow-discrete;
}

.guide-disclosure[open]::details-content,
.dialog-advanced[open]::details-content {
  opacity: 1;
}

.guide-disclosure__body {
  padding: var(--nk-s-2) 0 var(--nk-s-1) calc(var(--nk-s-4) + 2px);
}

.guide-disclosure__text {
  margin: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  line-height: 1.6;
}

/* ── Usage tab: unified 4-column KPI strip (.stats-strip cadence) ── */
.usage-summary {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  padding: var(--nk-s-1) 0;
}

.kpi-cell {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  min-width: 0;
  padding: var(--nk-s-4) var(--nk-s-5);
}

.kpi-cell + .kpi-cell::before {
  content: "";
  position: absolute;
  inset: var(--nk-s-4) auto var(--nk-s-4) 0;
  width: 1px;
  background: var(--nk-line);
  pointer-events: none;
}

.kpi-cell strong {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-2xl);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  line-height: 1.08;
  color: var(--nk-ink);
}

.kpi-cell.is-muted strong {
  color: var(--nk-ink-3);
}

.kpi-cell span {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  line-height: 1.4;
}

/* ── Usage tab: unified filter toolbar + framed table card ── */
.usage-panel {
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow: hidden;
}

.usage-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-2) var(--nk-s-3);
  padding: var(--nk-s-4) var(--nk-s-5);
  border-bottom: 1px solid var(--nk-line);
}

.usage-filters__plugin,
.usage-filters__slot {
  flex: 1 1 200px;
  max-width: 260px;
  min-width: 0;
}

.usage-filters__refresh {
  flex-shrink: 0;
  margin-inline-start: auto;
}

.usage-table-wrap {
  min-width: 0;
  overflow-x: auto;
}

.usage-table {
  width: 100%;
  --el-table-header-bg-color: transparent;
  --el-table-header-text-color: var(--nk-ink-2);
}

.usage-table :deep(th.el-table__cell) {
  font-size: var(--nk-fs-xs);
  letter-spacing: var(--nk-type-note-track);
}

.cell-num {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink);
}

.cell-duration {
  white-space: nowrap;
}

.cell-mono {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
  -webkit-user-select: text;
  user-select: text;
}

.cell-slot {
  color: var(--nk-ink);
  font-weight: 500;
}

.result-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--nk-s-1);
}

.status-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink-2);
}

.status-inline--success { color: var(--nk-ok); }
.status-inline--error,
.status-inline--timeout { color: var(--nk-danger); }
.status-inline--cancelled { color: var(--nk-ink-3); }

.error-code {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-danger);
  overflow-wrap: anywhere;
}

/* Expanded upstream attempts detail */
.attempt-details {
  padding: var(--nk-s-3) var(--nk-s-6);
  background: var(--nk-surface-sunken);
}

.request-id {
  margin-bottom: var(--nk-s-2);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
  overflow-wrap: anywhere;
  -webkit-user-select: text;
  user-select: text;
}

.attempt-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2) var(--nk-s-4);
  padding: var(--nk-s-2) 0;
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink-2);
}

.attempt-row + .attempt-row {
  border-top: 1px solid var(--nk-line);
}

.attempt-row__slot {
  font-weight: 500;
  color: var(--nk-ink);
}

.attempt-row__model {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink);
}

.attempt-row__status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.attempt-row__tokens {
  font-variant-numeric: tabular-nums;
}

/* ── Monospace & numeric form inputs (localized placeholders keep UI sans) ── */
.mono-input :deep(.el-input__inner) {
  font-family: var(--nk-font-mono);
  letter-spacing: 0;
}

.mono-input :deep(.el-input__inner::placeholder) {
  font-family: var(--nk-font);
  letter-spacing: var(--nk-type-hint-track);
}

.num-input :deep(.el-input__inner) {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
}

/* ── Slot editor dialog layout ── */
.dialog-alert {
  margin-bottom: var(--nk-s-4);
}

.slot-form :deep(.el-form-item) {
  margin-bottom: var(--nk-s-4);
}

.slot-form :deep(.el-form-item__label) {
  color: var(--nk-ink-2);
  font-weight: 500;
  font-size: var(--nk-fs-sm);
  letter-spacing: var(--nk-type-hint-track);
}

.slot-form :deep(.el-select),
.slot-form :deep(.el-input-number) {
  width: 100%;
}

.form-pair {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 var(--nk-s-4);
}

.form-section-hint {
  margin: calc(var(--nk-s-2) * -1) 0 var(--nk-s-4);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  line-height: 1.5;
}

.form-section {
  padding-top: var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
}

.form-context-note {
  margin: var(--nk-s-2) 0 0;
  padding: 2px 0 2px var(--nk-s-3);
  border-left: 2px solid var(--nk-primary);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  line-height: 1.55;
  width: 100%;
}

.field-hint,
.field-error {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  margin: 6px 0 0;
  line-height: 1.5;
  width: 100%;
}

.field-hint {
  color: var(--nk-ink-2);
}

.field-error {
  color: var(--nk-danger);
  font-weight: 500;
}

.cap-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2) var(--nk-s-5);
}

.cap-group :deep(.el-checkbox) {
  margin-right: 0;
  height: auto;
  display: inline-flex;
  align-items: center;
}

/* Dialog advanced <details> */
.dialog-advanced {
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.dialog-advanced__summary {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-2) var(--nk-s-2);
  margin: 0 calc(var(--nk-s-2) * -1);
  border-radius: var(--nk-r-row);
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  cursor: pointer;
  list-style: none;
  user-select: none;
  transition:
    color var(--nk-t-base) var(--nk-ease),
    background-color var(--nk-t-base) var(--nk-ease);
}

.dialog-advanced__summary::-webkit-details-marker {
  display: none;
}

.dialog-advanced__summary:hover {
  color: var(--nk-ink);
  background: var(--nk-primary-soft);
}

.dialog-advanced__summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: -2px;
}

.dialog-advanced[open] .disclosure-caret {
  transform: none;
}

.dialog-advanced__summary-text {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 6px;
  min-width: 0;
}

.dialog-advanced__val {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink);
}

.dialog-advanced__body {
  padding-top: var(--nk-s-4);
}

.dialog-advanced__body :deep(.el-form-item:last-child) {
  margin-bottom: 0;
}

.dialog-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
}

/* ── Responsive (includes 720px narrow window with 212px sidebar -> ~508px main) ── */
@media (max-width: 880px) {
  .usage-summary {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    padding: 0;
  }

  .kpi-cell {
    padding: var(--nk-s-4);
  }

  .kpi-cell strong {
    font-size: var(--nk-fs-xl);
  }

  .kpi-cell:nth-child(odd)::before {
    display: none;
  }

  .kpi-cell:nth-child(n + 3) {
    border-top: 1px solid var(--nk-line);
  }

  .usage-filters__plugin,
  .usage-filters__slot {
    max-width: none;
    flex: 1 1 160px;
  }

  .usage-filters__refresh {
    margin-inline-start: 0;
  }

  .usage-table :deep(.cell) {
    padding: 0 6px;
  }

  .attempt-details {
    padding: var(--nk-s-3) var(--nk-s-4);
  }
}

@media (max-width: 768px) {
  .model-api {
    padding: var(--content-padding-compact);
  }

  .slot-card {
    padding: var(--nk-s-4);
  }

  .usage-filters {
    padding: var(--nk-s-3) var(--nk-s-4);
  }
}

@media (max-width: 640px) {
  .model-hero {
    align-items: flex-start;
  }

  .form-pair {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (prefers-reduced-motion: reduce) {
  .tab-panel {
    animation: none;
  }

  .view-tabs__btn,
  .view-tabs__btn::after,
  .slot-card,
  .disclosure-caret,
  .guide-disclosure__summary,
  .guide-disclosure::details-content,
  .dialog-advanced__summary,
  .dialog-advanced::details-content {
    transition: none;
  }
}
</style>

<style>
.model-slot-dialog { max-width: calc(100vw - 32px); }
.model-slot-dialog .el-dialog__body { max-height: 70vh; overflow-y: auto; padding-right: 8px; }
</style>
