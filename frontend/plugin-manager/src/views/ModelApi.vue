<template>
  <div class="model-api">
    <header class="page-heading">
      <div>
        <h1>
          <span class="nk-star nk-star--mark nk-star--idle page-heading__star" aria-hidden="true" />
          <span class="nk-capbox">{{ t('modelApi.title') }}</span>
        </h1>
        <p>{{ t('modelApi.subtitle') }}</p>
      </div>
      <el-button type="primary" data-testid="add-slot" @click="editSlot()">{{ t('modelApi.addSlot') }}</el-button>
    </header>

    <el-tabs v-model="activeTab">
      <el-tab-pane :label="t('modelApi.slots')" name="slots">
        <div class="section-heading"><p>{{ t('modelApi.bindingHint') }}</p><el-button :loading="loadingSlots" @click="loadSlots">{{ t('common.refresh') }}</el-button></div>
        <el-alert v-if="slotsError" :title="slotsError" type="error" :closable="false" show-icon />
        <div v-loading="loadingSlots" class="slot-grid">
          <el-empty v-if="!loadingSlots && !slotsError && !slots.length" :description="t('modelApi.noSlots')" />
          <el-card v-for="slot in slots" :key="slot.id" shadow="never" class="slot-card" :data-slot-id="slot.id">
            <template #header>
              <div class="slot-heading"><h2>{{ slot.name }}</h2><el-tag size="small" effect="plain">{{ slot.source === 'host_follow' ? t(`modelApi.hostApi.${slot.host_api}`) : protocolLabel(slot.protocol) }}</el-tag></div>
            </template>
            <template v-if="slot.source === 'host_follow'">
              <div class="slot-model">{{ hostSlotModelLabel(slot) }}</div>
              <p class="endpoint">{{ t('modelApi.hostManagedHint') }}</p>
            </template>
            <template v-else>
              <div class="slot-model">{{ slot.model }}</div>
              <p class="endpoint">{{ slot.base_url }}</p>
            </template>
            <div class="capabilities"><el-tag v-for="capability in slot.capabilities" :key="capability" size="small" type="info">{{ t(`modelApi.capability.${capability}`) }}</el-tag></div>
            <dl class="slot-details">
              <div><dt>{{ t('modelApi.key') }}</dt><dd>{{ slot.source === 'host_follow' ? t('modelApi.hostManagedKey') : t(slot.api_key ? 'modelApi.keySet' : 'modelApi.keyEmpty') }}</dd></div>
              <div><dt>{{ t('modelApi.timeout') }}</dt><dd>{{ t('modelApi.seconds', { count: slot.timeout_seconds }) }}</dd></div>
              <div><dt>{{ t('modelApi.fallback') }}</dt><dd>{{ slot.fallback_slot_id ? slotName(slot.fallback_slot_id) : t('modelApi.noFallback') }}</dd></div>
            </dl>
            <div class="consumers"><span>{{ t('modelApi.usedBy') }}</span>
              <span v-if="!slot.bound_by.length" class="muted">{{ t('modelApi.notBound') }}</span>
              <div v-for="binding in slot.bound_by" :key="`${binding.plugin_id}:${binding.usage_id}`" class="consumer-binding">
                <router-link :to="{ path: `/plugins/${encodeURIComponent(binding.plugin_id)}`, query: { tab: 'config' } }">{{ binding.plugin_id }} / {{ binding.usage_id }}</router-link>
                <el-button size="small" :loading="unbindingId === `${binding.plugin_id}:${binding.usage_id}`" :disabled="!!unbindingId" @click="unbindSlot(binding)">{{ t('modelApi.unbind') }}</el-button>
              </div>
            </div>
            <div class="slot-actions">
              <el-button size="small" :disabled="!!testingId" @click="editSlot(slot)">{{ t('common.edit') }}</el-button>
              <el-button size="small" :loading="testingId === slot.id" :disabled="!!testingId && testingId !== slot.id" @click="testSlot(slot)">{{ t('modelApi.test') }}</el-button>
              <el-tooltip :content="t('modelApi.deleteBlocked')" :disabled="!slotInUse(slot)"><span><el-button size="small" type="danger" :disabled="slotInUse(slot) || !!testingId" @click="removeSlot(slot)">{{ t('common.delete') }}</el-button></span></el-tooltip>
            </div>
            <el-alert v-if="testResults[slot.id]" class="test-result" :title="testResults[slot.id]?.message" :type="testResults[slot.id]?.ok ? 'success' : 'error'" :closable="false" show-icon />
          </el-card>
        </div>
        <p class="section-note">{{ t('modelApi.testHint') }}</p>
      </el-tab-pane>

      <el-tab-pane :label="t('modelApi.usage')" name="usage">
        <div class="usage-filters">
          <el-input v-model="pluginFilter" clearable :placeholder="t('modelApi.pluginFilter')" :aria-label="t('modelApi.pluginFilter')" @keydown="enterKey.down" @keyup.enter="enterKey.up(loadUsage)" />
          <el-select v-model="slotFilter" clearable :placeholder="t('modelApi.allSlots')" :aria-label="t('modelApi.allSlots')"><el-option v-for="slot in slots" :key="slot.id" :label="slot.name" :value="slot.id" /></el-select>
          <el-button :loading="loadingUsage" @click="loadUsage">{{ t('common.refresh') }}</el-button>
        </div>
        <el-alert v-if="usageError" :title="usageError" type="error" :closable="false" show-icon />
        <div v-if="usage" class="usage-summary">
          <div><strong>{{ usage.summary.logical_request_count }}</strong><span>{{ t('modelApi.requests') }}</span></div>
          <div><strong>{{ usage.summary.upstream_attempt_count }}</strong><span>{{ t('modelApi.attempts') }}</span></div>
          <div><strong>{{ knownTokens }}</strong><span>{{ t('modelApi.knownTokens') }}</span></div>
          <div><strong>{{ usage.summary.usage_counts.partial }} / {{ usage.summary.usage_counts.unknown }}</strong><span>{{ t('modelApi.partialUnknown') }}</span></div>
        </div>
        <p class="section-note">{{ t('modelApi.usageHint') }}</p>
        <el-table v-loading="loadingUsage" :data="usage?.requests ?? []" row-key="request_id" :empty-text="t('modelApi.noUsage')">
          <el-table-column type="expand">
            <template #default="{ row }">
              <div class="attempt-details">
                <div class="request-id">{{ row.request_id }}</div>
                <div v-if="!row.attempts.length" class="muted">{{ t('modelApi.noAttempt') }}</div>
                <div v-for="attempt in row.attempts" :key="attempt.attempt_id" class="attempt-row">
                  <strong>{{ slotName(attempt.slot_id) }}</strong><span>{{ attempt.model }}</span>
                  <span>{{ t(`modelApi.status.${attempt.status}`) }} · {{ duration(attempt.duration_ms) }}</span>
                  <span>{{ t(`modelApi.usageStatus.${attempt.usage_status}`) }} · {{ t('modelApi.tokenCounts', { input: tokenValue(attempt, 'prompt_tokens'), output: tokenValue(attempt, 'completion_tokens'), total: tokenValue(attempt, 'total_tokens') }) }}</span>
                  <code v-if="attempt.error_code">{{ attempt.error_code }}</code>
                </div>
              </div>
            </template>
          </el-table-column>
          <el-table-column :label="t('modelApi.time')" min-width="170"><template #default="{ row }">{{ new Date(row.started_at * 1000).toLocaleString() }}</template></el-table-column>
          <el-table-column :label="t('modelApi.consumer')" min-width="180"><template #default="{ row }"><span v-if="row.plugin_id === '@host:model_probe'">{{ t('modelApi.connectionTest') }}</span><span v-else>{{ row.plugin_id }} / {{ row.usage_id }}</span></template></el-table-column>
          <el-table-column :label="t('modelApi.slot')" min-width="160"><template #default="{ row }">{{ slotName(row.slot_id) }}</template></el-table-column>
          <el-table-column :label="t('modelApi.result')" min-width="140"><template #default="{ row }"><el-tag :type="row.status === 'success' ? 'success' : row.status === 'cancelled' ? 'info' : 'danger'" size="small">{{ t(`modelApi.status.${row.status}`) }}</el-tag><div v-if="row.error_code" class="error-code">{{ row.error_code }}</div></template></el-table-column>
          <el-table-column :label="t('modelApi.duration')" width="105"><template #default="{ row }">{{ duration(row.duration_ms) }}</template></el-table-column>
        </el-table>
      </el-tab-pane>
    </el-tabs>

    <el-dialog v-model="editorOpen" :title="t(editingSlot ? 'modelApi.editSlot' : 'modelApi.addSlot')" width="640px" top="5vh" class="model-slot-dialog" :close-on-click-modal="false" :close-on-press-escape="!saving" :show-close="!saving" @closed="clearEditor">
      <el-form label-position="top" @submit.prevent="saveSlot">
        <el-alert v-if="formError" :title="formError" type="error" :closable="false" show-icon />
        <el-form-item :label="t('modelApi.name')" required><el-input v-model="form.name" data-testid="slot-name" maxlength="128" :disabled="saving" /></el-form-item>
        <el-form-item :label="t('modelApi.source')" required>
          <el-select v-model="form.source" data-testid="slot-source" :disabled="saving">
            <el-option :label="t('modelApi.sourceManual')" value="manual" />
            <el-option :label="t('modelApi.sourceHost')" value="host_follow" />
          </el-select>
          <p class="field-hint">{{ t('modelApi.sourceHint') }}</p>
        </el-form-item>
        <template v-if="form.source === 'host_follow'">
          <el-form-item :label="t('modelApi.hostApiLabel')" required>
            <el-select v-model="form.host_api" data-testid="slot-host-api" :disabled="saving">
              <el-option :label="t('modelApi.hostApi.agent_advanced')" value="agent_advanced" />
              <el-option :label="t('modelApi.hostApi.agent')" value="agent" />
              <el-option :label="t('modelApi.hostApi.agent_small')" value="agent_small" />
            </el-select>
            <p class="field-hint">{{ t(`modelApi.hostHint.${form.host_api}`) }}</p>
          </el-form-item>
        </template>
        <template v-else>
        <div class="form-pair">
          <el-form-item :label="t('modelApi.protocol')" required><el-select v-model="form.protocol" :disabled="saving"><el-option label="OpenAI Chat Completions" value="openai_chat" /><el-option label="Anthropic Messages" value="anthropic_messages" /><el-option label="Alibaba Cloud Bailian (DashScope)" value="dashscope" /><el-option label="llama.cpp / vLLM / SGLang (chat_template_kwargs)" value="chat_template" /></el-select></el-form-item>
          <el-form-item :label="t('modelApi.model')" required><el-input v-model="form.model" data-testid="slot-model" maxlength="256" :disabled="saving" /></el-form-item>
        </div>
        <el-form-item :label="t('modelApi.endpoint')" required><el-input v-model="form.base_url" data-testid="slot-endpoint" :placeholder="endpointPlaceholder" :disabled="saving" /><p class="field-hint">{{ t('modelApi.endpointHint') }}</p></el-form-item>
        <el-form-item :label="t('modelApi.key')" @input.capture="form.key_edited = true">
          <el-input v-model="form.api_key" data-testid="slot-key" :type="form.key_edited ? 'password' : 'text'" autocomplete="new-password" :placeholder="t('modelApi.keyPlaceholder')" :disabled="saving" @copy="copyMaskedKey" @cut="copyMaskedKey" @focus="selectMaskedKey" />
          <p class="field-hint">{{ t('modelApi.keyEditHint') }}</p>
          <p v-if="keyUpdateRequired" class="field-error">{{ t('modelApi.keyUpdateRequired') }}</p>
        </el-form-item>
        </template>
        <el-form-item :label="t('modelApi.capabilities')"><el-checkbox-group v-model="form.capabilities" :disabled="saving"><el-checkbox v-for="capability in capabilities" :key="capability" :value="capability" :disabled="capability === 'text'">{{ t(`modelApi.capability.${capability}`) }}</el-checkbox></el-checkbox-group><p class="field-hint">{{ t('modelApi.capabilitiesHint') }}</p></el-form-item>
        <div class="form-pair">
          <el-form-item :label="t('modelApi.maxTokens')"><el-input-number v-model="form.max_output_tokens" :min="1" :max="1000000" :precision="0" :disabled="saving" placeholder="1024" /></el-form-item>
          <el-form-item :label="t('modelApi.timeout')"><el-input-number v-model="form.timeout_seconds" :min="1" :max="300" :disabled="saving" /><p class="field-hint">{{ t('modelApi.timeoutHint') }}</p></el-form-item>
          <el-form-item :label="t('modelApi.fallback')"><el-select v-model="form.fallback_slot_id" clearable :placeholder="t('modelApi.noFallback')" :disabled="saving"><el-option v-for="slot in fallbackSlots" :key="slot.id" :value="slot.id" :label="slot.name" /></el-select><p class="field-hint">{{ t('modelApi.fallbackHint') }}</p></el-form-item>
        </div>
      </el-form>
      <template #footer><el-button text :disabled="saving" @click="editorOpen = false">{{ t('common.cancel') }}</el-button><el-button type="primary" :loading="saving" :disabled="keyUpdateRequired" data-testid="save-slot" @click="saveSlot">{{ t('common.save') }}</el-button></template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessageBox } from 'element-plus'
import { createModelSlot, deleteModelBinding, deleteModelSlot, getModelUsage, listModelSlots, testModelSlot, updateModelSlot } from '@/api/models'
import { useEnterKey } from '@/utils/enterKey'
import { bindingErrorKey } from '@/utils/model-binding-error'
import { formatHttpError } from '@/utils/request'
import type { ModelCapability, ModelSlot, ModelUsageAttempt, ModelUsageResult } from '@/types/model-api'
import { maskedKeyCopy, modelSlotForm, modelSlotPayload, needsModelKeyUpdate } from './model-api-form'

const { t } = useI18n()
const route = useRoute()
const activeTab = ref(route.query.tab === 'usage' ? 'usage' : 'slots')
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
  formError.value = ''
  editorOpen.value = true
}
function clearEditor() {
  // Drop the replacement key from component state as soon as the editor closes.
  Object.assign(form, modelSlotForm())
  editingSlot.value = null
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
.model-api { max-width: 1400px; margin: 0 auto; padding: var(--nk-s-6); }
.page-heading, .section-heading, .slot-heading { display: flex; align-items: center; justify-content: space-between; gap: var(--nk-s-4); }
.page-heading { margin-bottom: var(--nk-s-6); }
h1 { margin: 0 0 var(--nk-s-2); display: inline-flex; align-items: center; gap: var(--nk-s-2); font: var(--nk-type-title); letter-spacing: var(--nk-type-title-track); color: var(--nk-ink); }
.page-heading__star { width: 14px; height: 14px; }
h2 { margin: 0; font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); color: var(--nk-ink); overflow-wrap: anywhere; }
p { line-height: 1.6; }
.page-heading p, .section-heading p { margin: 0; color: var(--nk-ink-2); }
.section-heading { margin: 6px 0 var(--nk-s-5); }
.slot-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 360px), 1fr)); gap: var(--nk-s-4); min-height: 140px; }
.slot-grid > .el-empty { grid-column: 1 / -1; }
.slot-card { border-radius: var(--nk-r-card); }
.slot-heading { align-items: flex-start; }
.slot-model { font-family: var(--nk-font-mono); font-weight: 500; letter-spacing: 0; overflow-wrap: anywhere; }
.endpoint { font-family: var(--nk-font-mono); font-size: var(--nk-fs-xs); letter-spacing: 0; color: var(--nk-ink-2); overflow-wrap: anywhere; margin: var(--nk-s-2) 0 var(--nk-s-3); }
.capabilities, .consumers, .slot-actions { display: flex; flex-wrap: wrap; gap: var(--nk-s-2); align-items: center; }
.slot-details { margin: var(--nk-s-5) 0; font-size: var(--nk-fs-sm); }
.slot-details > div { display: flex; justify-content: space-between; gap: var(--nk-s-4); margin: 10px 0; }
dt, .muted, .section-note, .field-hint { color: var(--nk-ink-2); }
dd { margin: 0; text-align: right; overflow-wrap: anywhere; }
.consumers { align-items: flex-start; font-size: var(--nk-fs-xs); border-top: 1px solid var(--nk-line); padding-top: var(--nk-s-3); }
.consumers a { color: var(--nk-primary-ink); overflow-wrap: anywhere; }
.consumer-binding { display: flex; align-items: center; gap: var(--nk-s-2); max-width: 100%; }
.consumer-binding .el-button { flex-shrink: 0; }
.slot-actions { margin-top: var(--nk-s-4); }
.slot-actions .el-button + .el-button { margin-left: 0; }
.test-result { margin-top: var(--nk-s-3); }
.section-note { font-size: var(--nk-fs-xs); margin: var(--nk-s-4) 0; }
.usage-filters { display: flex; gap: var(--nk-s-3); margin: 6px 0 var(--nk-s-5); }
.usage-filters .el-input, .usage-filters .el-select { max-width: 260px; }
.usage-summary { display: grid; grid-template-columns: repeat(4, 1fr); gap: var(--nk-s-4); margin-top: var(--nk-s-5); }
.usage-summary > div { display: flex; flex-direction: column; padding: var(--nk-s-5); border-radius: var(--nk-r-card); background: var(--nk-card); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow); }
.usage-summary strong { font-family: var(--nk-font-num); font-size: var(--nk-fs-xl); font-weight: 500; font-variant-numeric: tabular-nums; margin-bottom: var(--nk-s-2); color: var(--nk-ink); }
.usage-summary span { font-size: var(--nk-fs-xs); color: var(--nk-ink-2); }
.attempt-details { padding: var(--nk-s-3) var(--nk-s-6); }
.request-id { margin-bottom: var(--nk-s-3); font-family: var(--nk-font-mono); letter-spacing: 0; color: var(--nk-ink-2); font-size: var(--nk-fs-xs); }
.attempt-row { display: flex; flex-wrap: wrap; gap: 10px 18px; padding: 10px 0; font-size: var(--nk-fs-sm); }
.error-code { font-family: var(--nk-font-mono); letter-spacing: 0; overflow-wrap: anywhere; font-size: var(--nk-fs-xs); margin-top: var(--nk-s-1); }
.form-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 0 var(--nk-s-5); }
.form-pair .el-input-number, .form-pair .el-select { width: 100%; }
.field-hint, .field-error { font-size: var(--nk-fs-xs); margin: 6px 0 0; line-height: 1.5; width: 100%; }
.field-error { color: var(--nk-danger); }
@media (max-width: 700px) {
  .model-api { padding: var(--nk-s-4); }
  .page-heading, .section-heading { align-items: flex-start; flex-wrap: wrap; }
  .usage-summary { grid-template-columns: 1fr 1fr; }
  .usage-filters { flex-wrap: wrap; }
  .usage-filters .el-input, .usage-filters .el-select { max-width: none; flex: 1 1 180px; }
  .form-pair { grid-template-columns: 1fr; }
}
</style>

<style>
.model-slot-dialog { max-width: calc(100vw - 32px); }
.model-slot-dialog .el-dialog__body { max-height: 70vh; overflow-y: auto; padding-right: 8px; }
</style>
