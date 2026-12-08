<template>
  <section v-loading="loading && !loaded" class="panel" data-testid="channels-tab">
    <div class="head">
      <div>
        <h2>{{ t('power.channels.title') }}</h2>
        <p class="muted">{{ t('power.channels.hint') }}</p>
      </div>
      <div class="head-actions">
        <el-button size="small" :loading="loading" :disabled="busy !== ''" data-testid="channels-refresh" @click="load">
          {{ t('power.channels.refresh') }}
        </el-button>
      </div>
    </div>

    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="channels-error" />
    <p v-if="note" class="muted status-note" role="status" data-testid="channels-note">{{ note }}</p>

    <!-- 1. Primary account identity & pairing -->
    <div class="card" data-testid="channels-owner-section">
      <div class="subhead">
        <div>
          <h3>{{ t('power.channels.owner.title') }}</h3>
          <p class="muted small">{{ t('power.channels.owner.hint') }}</p>
        </div>
        <el-button
          size="small"
          type="primary"
          :loading="busy === 'pairing:start'"
          :disabled="busy !== ''"
          data-testid="pairing-start"
          @click="startPairing"
        >
          {{ t('power.channels.owner.startPairing') }}
        </el-button>
      </div>

      <div v-if="overview?.owner.accounts.length" class="chip-list" data-testid="owner-accounts">
        <div v-for="acc in overview.owner.accounts" :key="acc.account_id" class="chip-row">
          <div class="pairing-info">
            <span class="mono">{{ acc.account_id }}</span>
            <el-tag v-if="acc.is_owner_dm && !acc.is_owner" size="small" type="success" effect="plain">
              {{ t('power.channels.owner.dmOwner') }}
            </el-tag>
            <el-tag size="small" :type="acc.is_owner ? 'success' : 'warning'" effect="plain">
              {{ labelFor('actorScope', acc.actor_scope) }}
            </el-tag>
          </div>
          <el-button
            size="small"
            :loading="busy === `unbind-owner:${acc.account_id}`"
            :disabled="busy !== ''"
            :data-testid="`owner-unbind-${acc.account_id}`"
            @click="unbindOwner(acc.account_id)"
          >
            {{ t('power.channels.owner.unbind') }}
          </el-button>
        </div>
      </div>
      <p v-else class="muted small" data-testid="owner-empty">{{ t('power.channels.owner.empty') }}</p>

      <div v-if="overview?.pairing_codes.length" class="pairing-list" data-testid="pairing-codes">
        <div v-for="item in overview.pairing_codes" :key="item.code" class="pairing-row" :data-pairing-code="item.code">
          <div class="pairing-info">
            <el-tag size="small" :type="item.status === 'claimed' ? 'warning' : 'info'" effect="plain">
              {{ item.status === 'claimed' ? t('power.channels.owner.statusClaimed') : t('power.channels.owner.statusOpen') }}
            </el-tag>
            <strong class="mono code-badge">{{ item.code }}</strong>
            <span v-if="item.status === 'claimed'" class="muted small">
              {{ item.platform }}:{{ item.sender_id }}
              <template v-if="item.sender_name"> ({{ item.sender_name }})</template>
            </span>
            <span v-else class="muted small">
              {{ t('power.channels.owner.openHint') }}
            </span>
          </div>
          <div class="act">
            <el-button
              v-if="item.status === 'claimed'"
              size="small"
              type="primary"
              plain
              :loading="busy === `pairing:confirm:${item.code}`"
              :disabled="busy !== ''"
              :data-testid="`pairing-confirm-${item.code}`"
              @click="confirmPairing(item.code)"
            >
              {{ t('power.channels.owner.confirm') }}
            </el-button>
            <el-button
              size="small"
              :loading="busy === `pairing:reject:${item.code}`"
              :disabled="busy !== ''"
              :data-testid="`pairing-reject-${item.code}`"
              @click="rejectPairing(item.code)"
            >
              {{ t('power.channels.owner.reject') }}
            </el-button>
          </div>
        </div>
      </div>
    </div>

    <!-- 2. 1:1 Plugin <-> Platform bindings -->
    <div class="card" data-testid="channels-bindings-section">
      <h3>{{ t('power.channels.bindings.title') }}</h3>
      <p class="muted small">{{ t('power.channels.bindings.hint') }}</p>
      <div class="inline-form">
        <el-input
          v-model="bindingForm.plugin_id"
          size="small"
          :placeholder="t('power.channels.bindings.pluginPlaceholder')"
          data-testid="binding-plugin-input"
        />
        <el-input
          v-model="bindingForm.platform"
          size="small"
          :placeholder="t('power.channels.bindings.platformPlaceholder')"
          data-testid="binding-platform-input"
        />
        <el-button
          size="small"
          type="primary"
          plain
          :loading="busy === 'binding:add'"
          :disabled="busy !== '' || !bindingForm.plugin_id.trim() || !bindingForm.platform.trim()"
          data-testid="binding-add-btn"
          @click="addBinding"
        >
          {{ t('power.channels.bindings.bind') }}
        </el-button>
      </div>
      <table v-if="overview?.plugin_bindings.length" class="rows" data-testid="bindings-table">
        <thead>
          <tr>
            <th>{{ t('power.channels.bindings.plugin') }}</th>
            <th>{{ t('power.channels.bindings.platform') }}</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-for="b in overview.plugin_bindings" :key="b.plugin_id" :data-binding-plugin="b.plugin_id">
            <td class="mono">{{ b.plugin_id }}</td>
            <td class="mono">{{ b.platform }}</td>
            <td class="act">
              <el-button
                size="small"
                :loading="busy === `binding:del:${b.plugin_id}`"
                :disabled="busy !== ''"
                :data-testid="`binding-remove-${b.plugin_id}`"
                @click="removeBinding(b.plugin_id)"
              >
                {{ t('power.channels.bindings.unbind') }}
              </el-button>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-else class="muted small">{{ t('power.channels.bindings.empty') }}</p>
    </div>

    <!-- 3. Authorized channels & quarantined groups -->
    <div class="card" data-testid="channels-policies-section">
      <h3>{{ t('power.channels.policies.title') }}</h3>
      <p class="muted small">{{ t('power.channels.policies.hint') }}</p>
      <div class="inline-form wrap">
        <el-input
          v-model="policyForm.platform"
          size="small"
          :placeholder="t('power.channels.policies.platform')"
          data-testid="policy-platform-input"
        />
        <el-input
          v-model="policyForm.external_chat_id"
          size="small"
          :placeholder="t('power.channels.policies.chatId')"
          data-testid="policy-chat-input"
        />
        <el-select v-model="policyForm.chat_type" size="small" class="narrow" data-testid="policy-type-select">
          <el-option value="group" :label="t('power.channels.policies.types.group')" />
          <el-option value="dm" :label="t('power.channels.policies.types.dm')" />
        </el-select>
        <el-select v-model="policyForm.respond_mode" size="small" class="medium" data-testid="policy-mode-select">
          <el-option value="mention_only" :label="t('power.channels.policies.modes.mention_only')" />
          <el-option value="prefilter" :label="t('power.channels.policies.modes.prefilter')" />
          <el-option value="always" :label="t('power.channels.policies.modes.always')" />
        </el-select>
        <el-input
          v-model="policyForm.lanlan_name"
          size="small"
          :placeholder="t('power.channels.policies.character')"
          data-testid="policy-character-input"
        />
        <el-button
          size="small"
          type="primary"
          plain
          :loading="busy === 'policy:save'"
          :disabled="busy !== '' || !overview || !policyForm.platform.trim() || !policyForm.external_chat_id.trim()"
          data-testid="policy-save-btn"
          @click="savePolicy"
        >
          {{ t('power.channels.policies.save') }}
        </el-button>
      </div>
      <p v-if="matchingDisabledChannel" class="muted small warn-hint" data-testid="policy-disabled-hint">
        {{ t('power.channels.policies.disabledHint') }}
      </p>

      <table v-if="overview?.channels.length" class="rows" data-testid="policies-table">
        <thead>
          <tr>
            <th>{{ t('power.channels.policies.channel') }}</th>
            <th>{{ t('power.channels.policies.character') }}</th>
            <th>{{ t('power.channels.policies.respondMode') }}</th>
            <th>{{ t('power.channels.policies.expandCrossGroup') }}</th>
            <th>{{ t('power.channels.policies.authorized') }}</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-for="ch in overview.channels" :key="`${ch.platform}:${ch.external_chat_id}`">
            <td>
              <span class="mono">{{ ch.platform }}:{{ ch.external_chat_id }}</span>
              <el-tag size="small" effect="plain" class="ml">
                {{ ch.chat_type === 'dm' ? t('power.channels.policies.types.dm') : t('power.channels.policies.types.group') }}
              </el-tag>
            </td>
            <td>{{ ch.lanlan_name }}</td>
            <td>
              <el-select
                :model-value="ch.respond_mode"
                size="small"
                class="medium"
                :disabled="busy !== ''"
                @change="(mode: MessengerRespondMode) => updateChannel(ch, { respond_mode: mode })"
              >
                <el-option value="mention_only" :label="t('power.channels.policies.modes.mention_only')" />
                <el-option value="prefilter" :label="t('power.channels.policies.modes.prefilter')" />
                <el-option value="always" :label="t('power.channels.policies.modes.always')" />
              </el-select>
            </td>
            <td>
              <el-switch
                v-if="ch.chat_type === 'group'"
                :model-value="Boolean(ch.expand_cross_group)"
                :disabled="busy !== ''"
                :data-testid="`channel-expand-${ch.platform}-${ch.external_chat_id}`"
                @change="(val: string | number | boolean) => updateChannel(ch, { expand_cross_group: val === true })"
              />
              <span v-else class="muted small">-</span>
            </td>
            <td>
              <el-switch
                :model-value="ch.authorized"
                :disabled="busy !== ''"
                @change="(val: string | number | boolean) => updateChannel(ch, { authorized: val === true })"
              />
            </td>
            <td class="act">
              <el-button
                size="small"
                type="danger"
                :disabled="busy !== ''"
                @click="removePolicy(ch)"
              >
                {{ t('power.channels.policies.remove') }}
              </el-button>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-else class="muted small">{{ t('power.channels.policies.empty') }}</p>

      <div v-if="overview?.rejections.length" class="sub-block" data-testid="channels-rejections-section">
        <h4>{{ t('power.channels.quarantine.title') }}</h4>
        <p class="muted small">{{ t('power.channels.quarantine.hint') }}</p>
        <table class="rows">
          <thead>
            <tr>
              <th>{{ t('power.channels.policies.channel') }}</th>
              <th>{{ t('power.channels.quarantine.sender') }}</th>
              <th>{{ t('power.channels.quarantine.reason') }}</th>
              <th />
            </tr>
          </thead>
          <tbody>
            <tr v-for="rej in overview.rejections" :key="rej.id" :data-rejection-id="rej.id">
              <td class="mono">{{ rej.platform }}:{{ rej.external_chat_id }}</td>
              <td>{{ rej.sender_name || rej.sender_id }}</td>
              <td class="muted small">{{ labelFor('rejection', rej.reason) }}</td>
              <td class="act">
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="busy === `auth:${rej.platform}:${rej.external_chat_id}`"
                  :disabled="busy !== ''"
                  :data-testid="`authorize-rejection-${rej.id}`"
                  @click="authorizeRejection(rej)"
                >
                  {{ t('power.channels.quarantine.authorize') }}
                </el-button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 4. Cross-group share:no privacy blocklist & outbox summary -->
    <div class="card" data-testid="channels-privacy-section">
      <h3>{{ t('power.channels.privacy.title') }}</h3>
      <p class="muted small">{{ t('power.channels.privacy.hint') }}</p>
      <div class="inline-form">
        <el-input
          v-model="shareNoForm.entity_key"
          size="small"
          :placeholder="t('power.channels.privacy.entityPlaceholder')"
          data-testid="share-no-input"
        />
        <el-input
          v-model="shareNoForm.reason"
          size="small"
          :placeholder="t('power.channels.privacy.reasonPlaceholder')"
          data-testid="share-no-reason-input"
        />
        <el-button
          size="small"
          type="primary"
          plain
          :loading="busy === 'share-no:add'"
          :disabled="busy !== '' || !shareNoForm.entity_key.trim()"
          data-testid="share-no-add-btn"
          @click="addShareNo"
        >
          {{ t('power.channels.privacy.block') }}
        </el-button>
      </div>
      <div v-if="overview?.share_no.length" class="chip-list" data-testid="share-no-list">
        <div v-for="entry in overview.share_no" :key="entry.entity_key" class="chip-row">
          <span class="mono">{{ entry.entity_key }}</span>
          <span v-if="entry.reason" class="muted small">{{ entry.reason }}</span>
          <el-button
            size="small"
            :disabled="busy !== ''"
            :data-testid="`share-no-remove-${entry.entity_key}`"
            @click="removeShareNo(entry.entity_key)"
          >
            {{ t('power.channels.privacy.allow') }}
          </el-button>
        </div>
      </div>
      <p v-else class="muted small">{{ t('power.channels.privacy.empty') }}</p>

      <div v-if="overview?.outbox" class="outbox-bar" data-testid="channels-outbox-stats">
        <span class="muted small">{{ t('power.channels.outbox.label') }}</span>
        <el-tag size="small" effect="plain" type="info">
          {{ t('power.channels.outbox.pending', { n: overview.outbox.pending }) }}
        </el-tag>
        <el-tag size="small" effect="plain" type="success">
          {{ t('power.channels.outbox.delivered', { n: overview.outbox.delivered }) }}
        </el-tag>
        <el-tag size="small" effect="plain" type="warning">
          {{ t('power.channels.outbox.unknown', { n: overview.outbox.unknown_delivery }) }}
        </el-tag>
        <el-tag size="small" effect="plain" type="danger">
          {{ t('power.channels.outbox.failed', { n: overview.outbox.failed }) }}
        </el-tag>
      </div>
    </div>
    <!-- 5. Pending governance & limit-raise approvals (Q<id>) -->
    <div
      v-if="overview?.approvals_unavailable || overview?.pending_approvals?.length"
      class="card"
      data-testid="channels-approvals-section"
    >
      <h3>{{ t('power.channels.approvals.title') }}</h3>
      <p class="muted small">{{ t('power.channels.approvals.hint') }}</p>
      <el-alert
        v-if="overview?.approvals_unavailable"
        :title="t('power.channels.approvals.unavailable')"
        type="warning"
        :closable="false"
        show-icon
        class="block"
        data-testid="approvals-unavailable"
      />
      <table v-else class="rows" data-testid="approvals-table">
        <thead>
          <tr>
            <th>{{ t('power.channels.approvals.id') }}</th>
            <th>{{ t('power.channels.approvals.action') }}</th>
            <th>{{ t('power.channels.approvals.scope') }}</th>
            <th>{{ t('power.channels.approvals.reason') }}</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-for="req in overview.pending_approvals" :key="req.id" :data-approval-id="req.id">
            <td class="mono">{{ req.id }}</td>
            <td>
              <span class="mono">{{ req.action_kind || req.kind }}</span>
              <el-tag v-if="req.ultra_high_risk_category" size="small" type="danger" effect="plain" class="ml">
                {{ req.ultra_high_risk_category }}
              </el-tag>
              <el-tag v-if="req.desktop_only" size="small" type="warning" effect="plain" class="ml">
                {{ t('power.channels.approvals.desktopOnly') }}
              </el-tag>
            </td>
            <td class="mono small">{{ req.target_scope }}</td>
            <td class="small">
              <div v-if="approvalChangeDetail(req)" class="mono" :data-testid="`approval-detail-${req.id}`">
                {{ approvalChangeDetail(req) }}
              </div>
              <div>{{ req.reason }}</div>
            </td>
            <td class="act">
              <el-button
                size="small"
                type="primary"
                plain
                :loading="busy === `approval:${req.id}:once`"
                :disabled="busy !== ''"
                :data-testid="`approval-approve-${req.id}`"
                @click="decideApproval(req.id, 'once')"
              >
                {{ t('power.channels.approvals.approve') }}
              </el-button>
              <el-button
                size="small"
                :loading="busy === `approval:${req.id}:deny`"
                :disabled="busy !== ''"
                :data-testid="`approval-deny-${req.id}`"
                @click="decideApproval(req.id, 'deny')"
              >
                {{ t('power.channels.approvals.deny') }}
              </el-button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  bindMessengerPlugin,
  confirmMessengerPairing,
  deleteMessengerChannelPolicy,
  getMessengerOverview,
  rejectMessengerPairing,
  resolveMessengerApproval,
  setMessengerChannelPolicy,
  setMessengerShareNo,
  startMessengerPairing,
  unbindMessengerOwner,
  unbindMessengerPlugin,
} from '@/api/messenger'
import type {
  MessengerApprovalRequest,
  MessengerChannelPolicy,
  MessengerChatType,
  MessengerOverview,
  MessengerRejectionRow,
  MessengerRespondMode,
} from '@/api/messenger'
import { describeConsoleError } from './powerFormat'

const { t, te } = useI18n()
const overview = ref<MessengerOverview | null>(null)
const loaded = ref(false)
const loading = ref(false)
const busy = ref('')
const error = ref('')
const note = ref('')
let overviewRequestSeq = 0

const bindingForm = reactive({
  plugin_id: '',
  platform: '',
})

const policyForm = reactive({
  platform: '',
  external_chat_id: '',
  chat_type: 'group' as MessengerChatType,
  respond_mode: 'mention_only' as MessengerRespondMode,
  lanlan_name: '',
})

const shareNoForm = reactive({
  entity_key: '',
  reason: '',
})

const matchingDisabledChannel = computed(() => {
  if (!overview.value) return null
  const plat = policyForm.platform.trim().toLowerCase()
  const chatId = policyForm.external_chat_id.trim()
  if (!plat || !chatId) return null
  return overview.value.channels.find(
    (c) => c.platform.toLowerCase() === plat && c.external_chat_id === chatId && !c.authorized,
  ) ?? null
})

async function load() {
  const reqSeq = ++overviewRequestSeq
  loading.value = true
  try {
    const data = await getMessengerOverview()
    if (reqSeq !== overviewRequestSeq) return
    overview.value = data
    error.value = ''
    loaded.value = true
  } catch (err) {
    if (reqSeq !== overviewRequestSeq) return
    error.value = describeConsoleError(err, t, te)
  } finally {
    if (reqSeq === overviewRequestSeq) loading.value = false
  }
}

async function runAction(key: string, fn: () => Promise<void>, successNote?: string) {
  busy.value = key
  error.value = ''
  note.value = ''
  try {
    await fn()
    if (successNote) note.value = successNote
    await load()
  } catch (err) {
    error.value = describeConsoleError(err, t, te)
  } finally {
    busy.value = ''
  }
}

function startPairing() {
  void runAction('pairing:start', async () => {
    await startMessengerPairing()
  }, t('power.channels.owner.codeIssued'))
}

function confirmPairing(code: string) {
  void runAction(`pairing:confirm:${code}`, async () => {
    await confirmMessengerPairing(code)
  }, t('power.channels.owner.confirmed'))
}

function rejectPairing(code: string) {
  void runAction(`pairing:reject:${code}`, async () => {
    await rejectMessengerPairing(code)
  })
}

function unbindOwner(accountId: string) {
  void runAction(`unbind-owner:${accountId}`, async () => {
    await unbindMessengerOwner(accountId)
  }, t('power.channels.owner.unbound'))
}

function addBinding() {
  const rawPlugin = bindingForm.plugin_id
  const rawPlatform = bindingForm.platform
  const plugin_id = rawPlugin.trim()
  const platform = rawPlatform.trim()
  if (!plugin_id || !platform) return
  void runAction('binding:add', async () => {
    await bindMessengerPlugin({ plugin_id, platform, enabled: true })
    if (bindingForm.plugin_id === rawPlugin) bindingForm.plugin_id = ''
    if (bindingForm.platform === rawPlatform) bindingForm.platform = ''
  })
}

function removeBinding(pluginId: string) {
  void runAction(`binding:del:${pluginId}`, async () => {
    await unbindMessengerPlugin(pluginId)
  })
}

function labelFor(kind: 'actorScope' | 'rejection', code: string): string {
  const key = `power.channels.labels.${kind}.${code}`
  return te(key) ? t(key) : code
}

function syncChannelLocally(updated: MessengerChannelPolicy | undefined) {
  if (!updated || !overview.value) return
  const idx = overview.value.channels.findIndex(
    (c) => c.platform === updated.platform && c.external_chat_id === updated.external_chat_id,
  )
  if (idx >= 0) {
    overview.value.channels.splice(idx, 1, updated)
  } else {
    overview.value.channels.unshift(updated)
  }
}

function savePolicy() {
  const rawChat = policyForm.external_chat_id
  const platform = policyForm.platform.trim().toLowerCase()
  const external_chat_id = rawChat.trim()
  if (!overview.value || !platform || !external_chat_id) return
  const existing = overview.value.channels.find(
    (c) => c.platform.toLowerCase() === platform && c.external_chat_id === external_chat_id,
  )
  const keptDisabled = Boolean(existing && !existing.authorized)
  void runAction('policy:save', async () => {
    const res = await setMessengerChannelPolicy({
      platform,
      external_chat_id,
      chat_type: policyForm.chat_type,
      respond_mode: policyForm.respond_mode,
      lanlan_name: policyForm.lanlan_name.trim() || existing?.lanlan_name || undefined,
      authorized: existing ? existing.authorized : true,
      display_name: existing?.display_name ?? '',
      expand_cross_group: policyForm.chat_type === 'group' ? Boolean(existing?.expand_cross_group) : false,
    })
    syncChannelLocally(res.channel)
    if (policyForm.external_chat_id === rawChat) policyForm.external_chat_id = ''
  }, keptDisabled ? t('power.channels.policies.savedDisabledNote') : undefined)
}

function updateChannel(
  ch: MessengerChannelPolicy,
  patch: { authorized?: boolean; respond_mode?: MessengerRespondMode; expand_cross_group?: boolean },
) {
  void runAction(`policy:upd:${ch.platform}:${ch.external_chat_id}`, async () => {
    const res = await setMessengerChannelPolicy({
      platform: ch.platform,
      external_chat_id: ch.external_chat_id,
      chat_type: (ch.chat_type === 'dm' ? 'dm' : 'group') as MessengerChatType,
      lanlan_name: ch.lanlan_name,
      authorized: patch.authorized ?? ch.authorized,
      respond_mode: patch.respond_mode ?? (ch.respond_mode as MessengerRespondMode),
      display_name: ch.display_name,
      expand_cross_group: patch.expand_cross_group ?? Boolean(ch.expand_cross_group),
    })
    syncChannelLocally(res.channel)
  })
}

function removePolicy(ch: MessengerChannelPolicy) {
  void runAction(`policy:del:${ch.platform}:${ch.external_chat_id}`, async () => {
    await deleteMessengerChannelPolicy(ch.platform, ch.external_chat_id)
  })
}

function authorizeRejection(rej: MessengerRejectionRow) {
  const chatType: MessengerChatType = rej.chat_type === 'dm' ? 'dm' : 'group'
  void runAction(`auth:${rej.platform}:${rej.external_chat_id}`, async () => {
    await setMessengerChannelPolicy({
      platform: rej.platform,
      external_chat_id: rej.external_chat_id,
      chat_type: chatType,
      authorized: true,
      respond_mode: chatType === 'dm' ? 'always' : 'mention_only',
    })
  }, t('power.channels.quarantine.authorizedDone'))
}

function addShareNo() {
  const rawKey = shareNoForm.entity_key
  const rawReason = shareNoForm.reason
  const entity_key = rawKey.trim()
  if (!entity_key) return
  void runAction('share-no:add', async () => {
    await setMessengerShareNo({
      entity_key,
      blocked: true,
      reason: rawReason.trim(),
    })
    if (shareNoForm.entity_key === rawKey) shareNoForm.entity_key = ''
    if (shareNoForm.reason === rawReason) shareNoForm.reason = ''
  })
}

function removeShareNo(entityKey: string) {
  void runAction(`share-no:del:${entityKey}`, async () => {
    await setMessengerShareNo({ entity_key: entityKey, blocked: false })
  })
}

function approvalChangeDetail(req: MessengerApprovalRequest): string {
  const payload = req.payload && typeof req.payload === 'object' ? req.payload : {}
  if (req.kind === 'limit_raise') {
    const key = typeof payload.limit_key === 'string' ? payload.limit_key : ''
    const delta = typeof payload.delta === 'number' ? `${payload.delta > 0 ? '+' : ''}${payload.delta}` : ''
    const unit = typeof payload.unit === 'string' ? payload.unit : ''
    const dur =
      typeof payload.duration_hours === 'number'
        ? ` (${payload.duration_hours}h)`
        : ` (${t('power.channels.approvals.untilUtcDayEnd')})`
    return [key, delta, unit].filter(Boolean).join(' ') + dur
  }
  if (req.kind === 'policy_upsert') {
    const scopeKind = typeof payload.scope_kind === 'string' ? payload.scope_kind : ''
    const scopeValue = typeof payload.scope_value === 'string' ? payload.scope_value : ''
    const pattern = typeof payload.action_pattern === 'string' ? payload.action_pattern : ''
    const mode = typeof payload.mode === 'string' ? payload.mode : ''
    const scopePart = scopeValue ? `${scopeKind}:${scopeValue}` : scopeKind
    return [scopePart, pattern, mode ? `-> ${mode}` : ''].filter(Boolean).join(' ')
  }
  if (req.kind === 'budget_upsert') {
    const dim = typeof payload.dimension === 'string' ? payload.dimension : ''
    const period = typeof payload.period === 'string' ? payload.period : ''
    const lim = typeof payload.limit_value === 'number' ? `<= ${payload.limit_value}` : ''
    return [dim, period, lim].filter(Boolean).join(' ')
  }
  if (typeof payload.tool === 'string' && payload.tool) {
    const summary = typeof payload.args_summary === 'string' ? payload.args_summary.trim() : ''
    return summary ? `${payload.tool}: ${summary}` : payload.tool
  }
  return ''
}

function decideApproval(approvalId: string, choice: 'once' | 'deny') {
  void runAction(`approval:${approvalId}:${choice}`, async () => {
    await resolveMessengerApproval(approvalId, choice)
  }, choice === 'once' ? t('power.channels.approvals.approvedNote') : t('power.channels.approvals.deniedNote'))
}

onMounted(() => {
  void load()
})
</script>

<style scoped>
.panel { display: flex; flex-direction: column; gap: 16px; }
.head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
.head h2 { margin: 0 0 4px; font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.head-actions { display: flex; gap: 8px; }
.card { background: var(--nk-card); border: 1px solid var(--nk-card-edge); box-shadow: var(--nk-card-shadow); border-radius: var(--nk-r-card); padding: 14px 16px; display: flex; flex-direction: column; gap: 10px; }
.card h3 { margin: 0; font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.card h4 { margin: 8px 0 2px; font-size: var(--nk-fs-sm); font-weight: 500; }
.subhead { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.muted { color: var(--nk-ink-2); margin: 0; }
.small { font-size: var(--nk-fs-xs); }
.mono { font-family: var(--nk-font-mono); letter-spacing: 0; }
.block { margin: 4px 0; }
.status-note { font-size: var(--nk-fs-sm); }
.inline-form { display: flex; align-items: center; gap: 8px; }
.inline-form.wrap { flex-wrap: wrap; }
.inline-form .el-input { flex: 1; min-width: 140px; }
.narrow { width: 110px; }
.medium { width: 150px; }
.chip-list, .pairing-list { display: flex; flex-direction: column; gap: 8px; }
.chip-row, .pairing-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 6px 10px; background: var(--nk-surface-2); border-radius: var(--nk-r-row); }
.pairing-info { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.code-badge { font-size: var(--nk-fs-md); letter-spacing: calc(var(--nk-ls, 1) * .16em); }
.rows { width: 100%; border-collapse: collapse; font-size: var(--nk-fs-sm); }
.rows th, .rows td { text-align: left; padding: 8px 6px; border-bottom: 1px solid var(--nk-card-edge); }
.rows th { color: var(--nk-ink-2); font-weight: 500; }
.act { text-align: right; white-space: nowrap; display: flex; gap: 6px; justify-content: flex-end; }
.ml { margin-left: 6px; }
.sub-block { margin-top: 8px; padding-top: 8px; border-top: 1px dashed var(--nk-line); }
.warn-hint { color: var(--nk-warn); }
.outbox-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding-top: 6px; border-top: 1px solid var(--nk-card-edge); }
</style>
