<template>
  <SettingCard
    :id="cardElementId('channels')"
    v-loading="loading && !loaded"
    :title="w('cards.channels')"
    :hint="w('channels.hint')"
    data-testid="channels-tab"
  >
    <template #aside>
      <el-button size="small" :loading="loading" :disabled="busy !== ''" data-testid="channels-refresh" @click="load">
        {{ t('power.channels.refresh') }}
      </el-button>
    </template>

    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="channels-error" />
    <p v-if="note" class="status-note" role="status" data-testid="channels-note">{{ note }}</p>

    <!-- What waits for an answer comes first: requests (Q<id>) to go ahead or to go over a limit. -->
    <div
      v-if="overview?.approvals_unavailable || overview?.pending_approvals?.length"
      class="pending"
      data-testid="channels-approvals-section"
    >
      <p class="pending__head"><StateDot kind="wait" :text="t('power.channels.approvals.title')" /></p>
      <el-alert
        v-if="overview?.approvals_unavailable"
        :title="t('power.channels.approvals.unavailable')"
        type="warning"
        :closable="false"
        show-icon
        class="block"
        data-testid="approvals-unavailable"
      />
      <div v-else data-testid="approvals-table">
        <div v-for="req in overview.pending_approvals" :key="req.id" class="entry" :data-approval-id="req.id">
          <div class="entry__main">
            <p class="entry__name">
              <span class="mono">{{ req.action_kind || req.kind }}</span>
              <el-tag v-if="req.ultra_high_risk_category" size="small" type="danger" effect="plain">{{ req.ultra_high_risk_category }}</el-tag>
              <el-tag v-if="req.desktop_only" size="small" type="warning" effect="plain">{{ t('power.channels.approvals.desktopOnly') }}</el-tag>
            </p>
            <p v-if="approvalChangeDetail(req)" class="entry__sub mono" :data-testid="`approval-detail-${req.id}`">{{ approvalChangeDetail(req) }}</p>
            <p v-if="req.reason" class="entry__sub">{{ req.reason }}</p>
            <p class="entry__sub mono">{{ req.id }} · {{ req.target_scope }}</p>
          </div>
          <div class="entry__end">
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
          </div>
        </div>
      </div>
    </div>

    <!-- The channels that are connected, one row each; the rest is folded below. -->
    <div v-if="overview?.plugin_bindings.length" class="connected" data-testid="bindings-table">
      <div v-for="b in overview.plugin_bindings" :key="b.plugin_id" class="entry entry--channel" :data-binding-plugin="b.plugin_id">
        <div class="entry__main">
          <p class="entry__name">{{ b.platform }}</p>
          <p class="entry__sub">{{ w('channels.through', { plugin: b.plugin_id }) }}</p>
        </div>
        <div class="entry__end">
          <StateDot :kind="b.enabled === false ? 'off' : 'on'" :text="w(b.enabled === false ? 'channels.off' : 'channels.on')" />
          <el-button
            size="small"
            :loading="busy === `binding:del:${b.plugin_id}`"
            :disabled="busy !== ''"
            :data-testid="`binding-remove-${b.plugin_id}`"
            @click="removeBinding(b.plugin_id)"
          >
            {{ t('power.channels.bindings.unbind') }}
          </el-button>
        </div>
      </div>
    </div>
    <p v-else-if="overview" class="none" data-testid="channels-none">
      {{ w('channels.none') }}
      <router-link class="link" to="/market">{{ w('channels.find') }}</router-link>
    </p>

    <!-- 1. Primary account identity & pairing -->
    <ConsoleFold
      :title="t('power.channels.owner.title')"
      :hint="ownerHint"
      :start-open="pairingWaits"
      data-testid="channels-owner-section"
    >
      <p class="say">{{ t('power.channels.owner.hint') }}</p>
      <div v-if="overview?.owner.accounts.length" data-testid="owner-accounts">
        <div v-for="acc in overview.owner.accounts" :key="acc.account_id" class="entry">
          <div class="entry__main">
            <p class="entry__name">
              <span class="mono">{{ acc.account_id }}</span>
              <StateDot v-if="acc.is_owner_dm && !acc.is_owner" kind="on" :text="t('power.channels.owner.dmOwner')" />
            </p>
            <p class="entry__sub">{{ labelFor('actorScope', acc.actor_scope) }}</p>
          </div>
          <div class="entry__end">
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
      </div>
      <p v-else class="say" data-testid="owner-empty">{{ t('power.channels.owner.empty') }}</p>

      <div v-if="overview?.pairing_codes.length" data-testid="pairing-codes">
        <div v-for="item in overview.pairing_codes" :key="item.code" class="entry" :data-pairing-code="item.code">
          <div class="entry__main">
            <p class="entry__name">
              <strong class="mono code">{{ item.code }}</strong>
              <StateDot
                :kind="item.status === 'claimed' ? 'wait' : 'off'"
                :text="item.status === 'claimed' ? t('power.channels.owner.statusClaimed') : t('power.channels.owner.statusOpen')"
              />
            </p>
            <p class="entry__sub">
              <template v-if="item.status === 'claimed'">
                {{ item.platform }}:{{ item.sender_id }}
                <template v-if="item.sender_name"> ({{ item.sender_name }})</template>
              </template>
              <template v-else>{{ t('power.channels.owner.openHint') }}</template>
            </p>
          </div>
          <div class="entry__end">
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
      <el-button
        size="small"
        class="after"
        :loading="busy === 'pairing:start'"
        :disabled="busy !== ''"
        data-testid="pairing-start"
        @click="startPairing"
      >
        {{ t('power.channels.owner.startPairing') }}
      </el-button>
    </ConsoleFold>

    <!-- 2. 1:1 Plugin <-> Platform bindings (the bound ones are the rows above) -->
    <ConsoleFold :title="t('power.channels.bindings.title')" :hint="w('channels.bindingsHint')" data-testid="channels-bindings-section">
      <div class="form">
        <el-input
          v-model="bindingForm.plugin_id"
          size="small"
          :placeholder="t('power.channels.bindings.pluginPlaceholder')"
          :aria-label="t('power.channels.bindings.plugin')"
          data-testid="binding-plugin-input"
        />
        <el-input
          v-model="bindingForm.platform"
          size="small"
          :placeholder="t('power.channels.bindings.platformPlaceholder')"
          :aria-label="t('power.channels.bindings.platform')"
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
    </ConsoleFold>

    <!-- 3. Authorized channels -->
    <ConsoleFold
      :title="t('power.channels.policies.title')"
      :hint="countHint(overview?.channels)"
      data-testid="channels-policies-section"
    >
      <p class="say">{{ t('power.channels.policies.hint') }}</p>
      <div v-if="overview?.channels.length" data-testid="policies-table">
        <div v-for="ch in overview.channels" :key="`${ch.platform}:${ch.external_chat_id}`" class="entry">
          <div class="entry__main">
            <p class="entry__name">
              <span class="mono">{{ ch.platform }}:{{ ch.external_chat_id }}</span>
            </p>
            <p class="entry__sub">
              {{ ch.chat_type === 'dm' ? t('power.channels.policies.types.dm') : t('power.channels.policies.types.group') }}
              <template v-if="ch.lanlan_name"> · {{ ch.lanlan_name }}</template>
            </p>
          </div>
          <div class="entry__end">
            <label v-if="ch.chat_type === 'group'" class="switch">
              <span>{{ t('power.channels.policies.expandCrossGroup') }}</span>
              <el-switch
                size="small"
                :model-value="Boolean(ch.expand_cross_group)"
                :disabled="busy !== ''"
                :aria-label="t('power.channels.policies.expandCrossGroup')"
                :data-testid="`channel-expand-${ch.platform}-${ch.external_chat_id}`"
                @change="(val: string | number | boolean) => updateChannel(ch, { expand_cross_group: val === true })"
              />
            </label>
            <label class="switch">
              <span>{{ t('power.channels.policies.authorized') }}</span>
              <el-switch
                size="small"
                :model-value="ch.authorized"
                :disabled="busy !== ''"
                :aria-label="t('power.channels.policies.authorized')"
                @change="(val: string | number | boolean) => updateChannel(ch, { authorized: val === true })"
              />
            </label>
            <el-select
              :model-value="ch.respond_mode"
              size="small"
              class="medium"
              :disabled="busy !== ''"
              :aria-label="t('power.channels.policies.respondMode')"
              @change="(mode: MessengerRespondMode) => updateChannel(ch, { respond_mode: mode })"
            >
              <el-option value="mention_only" :label="t('power.channels.policies.modes.mention_only')" />
              <el-option value="prefilter" :label="t('power.channels.policies.modes.prefilter')" />
              <el-option value="always" :label="t('power.channels.policies.modes.always')" />
            </el-select>
            <el-button size="small" type="danger" :disabled="busy !== ''" @click="removePolicy(ch)">
              {{ t('power.channels.policies.remove') }}
            </el-button>
          </div>
        </div>
      </div>
      <div class="form">
        <el-input
          v-model="policyForm.platform"
          size="small"
          :placeholder="t('power.channels.policies.platform')"
          :aria-label="t('power.channels.policies.platform')"
          data-testid="policy-platform-input"
        />
        <el-input
          v-model="policyForm.external_chat_id"
          size="small"
          :placeholder="t('power.channels.policies.chatId')"
          :aria-label="t('power.channels.policies.chatId')"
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
          :aria-label="t('power.channels.policies.character')"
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
      <p v-if="matchingDisabledChannel" class="say say--warn" data-testid="policy-disabled-hint">
        {{ t('power.channels.policies.disabledHint') }}
      </p>
    </ConsoleFold>

    <!-- 4. Groups that were kept out -->
    <ConsoleFold
      :title="t('power.channels.quarantine.title')"
      :hint="countHint(overview?.rejections)"
      data-testid="channels-quarantine-section"
    >
      <template v-if="overview?.rejections.length">
        <p class="say">{{ t('power.channels.quarantine.hint') }}</p>
        <div data-testid="channels-rejections-section">
          <div v-for="rej in overview.rejections" :key="rej.id" class="entry" :data-rejection-id="rej.id">
            <div class="entry__main">
              <p class="entry__name"><span class="mono">{{ rej.platform }}:{{ rej.external_chat_id }}</span></p>
              <p class="entry__sub">{{ rej.sender_name || rej.sender_id }} · {{ labelFor('rejection', rej.reason) }}</p>
            </div>
            <div class="entry__end">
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
            </div>
          </div>
        </div>
      </template>
      <p v-else class="say">{{ t('power.channels.policies.hint') }}</p>
    </ConsoleFold>

    <!-- 5. Cross-group share:no privacy blocklist -->
    <ConsoleFold
      :title="t('power.channels.privacy.title')"
      :hint="countHint(overview?.share_no)"
      data-testid="channels-privacy-section"
    >
      <p class="say">{{ t('power.channels.privacy.hint') }}</p>
      <div v-if="overview?.share_no.length" data-testid="share-no-list">
        <div v-for="entry in overview.share_no" :key="entry.entity_key" class="entry">
          <div class="entry__main">
            <p class="entry__name"><span class="mono">{{ entry.entity_key }}</span></p>
            <p v-if="entry.reason" class="entry__sub">{{ entry.reason }}</p>
          </div>
          <div class="entry__end">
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
      </div>
      <div class="form">
        <el-input
          v-model="shareNoForm.entity_key"
          size="small"
          :placeholder="t('power.channels.privacy.entityPlaceholder')"
          :aria-label="t('power.channels.privacy.entityPlaceholder')"
          data-testid="share-no-input"
        />
        <el-input
          v-model="shareNoForm.reason"
          size="small"
          :placeholder="t('power.channels.privacy.reasonPlaceholder')"
          :aria-label="t('power.channels.privacy.reasonPlaceholder')"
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
    </ConsoleFold>

    <p v-if="overview?.outbox" class="outbox" data-testid="channels-outbox-stats">
      <span>{{ t('power.channels.outbox.label') }}</span>
      <span>{{ t('power.channels.outbox.pending', { n: overview.outbox.pending }) }}</span>
      <span>{{ t('power.channels.outbox.delivered', { n: overview.outbox.delivered }) }}</span>
      <span>{{ t('power.channels.outbox.unknown', { n: overview.outbox.unknown_delivery }) }}</span>
      <span :class="{ bad: overview.outbox.failed > 0 }">{{ t('power.channels.outbox.failed', { n: overview.outbox.failed }) }}</span>
    </p>
  </SettingCard>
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
import ConsoleFold from '@/components/console/ConsoleFold.vue'
import SettingCard from '@/components/console/SettingCard.vue'
import StateDot from '@/components/console/StateDot.vue'
import { cardElementId } from '@/components/settings/cards'
import { useSettingsWords } from '@/components/settings/words'
import { describeConsoleError } from './powerFormat'

const { t, te } = useI18n()
const { w } = useSettingsWords()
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

/** A code somebody sent from a chat waits to be confirmed here: the fold opens for it. */
const pairingWaits = computed(() => !!overview.value?.pairing_codes.some((item) => item.status === 'claimed'))
const ownerHint = computed(() => {
  if (pairingWaits.value) return t('power.channels.owner.statusClaimed')
  return countHint(overview.value?.owner.accounts)
})
/** How many a fold holds, once that is known. */
function countHint(list: readonly unknown[] | undefined): string {
  if (!list) return ''
  return list.length ? w('channels.count', { count: list.length }) : w('channels.nothing')
}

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
.block { margin: 8px 0; }
.status-note { margin: 4px 0; color: var(--nk-primary-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.mono { font-family: var(--nk-font-mono); letter-spacing: 0; overflow-wrap: anywhere; }
.code { font-size: var(--nk-fs-lg); letter-spacing: .16em; }
.say { margin: 0 0 var(--nk-s-2); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.say--warn { margin-top: var(--nk-s-2); color: var(--nk-warn); }
.none { margin: 0; padding: var(--nk-s-2) 0 var(--nk-s-4); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.link { color: var(--nk-primary-ink); text-underline-offset: 3px; }
.pending { margin: var(--nk-s-2) 0 var(--nk-s-4); padding: 4px 0 4px var(--nk-s-4); box-shadow: inset 2px 0 0 var(--nk-primary); }
.pending__head { margin: 0 0 4px; }
/* One entry of a list inside a fold: what it is, a line under it, its buttons. */
.entry { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-2) var(--nk-s-5); padding: 10px 0; }
.entry + .entry { border-top: 1px solid var(--nk-line); }
.entry--channel { padding: 14px 0; }
.entry__main { flex: 1 1 200px; min-width: 0; }
.entry__name { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 12px; margin: 0; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.entry:not(.entry--channel) .entry__name { font-weight: 400; }
.entry__sub { margin: 3px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.entry__end { flex: 0 1 auto; display: flex; align-items: center; flex-wrap: wrap; justify-content: flex-end; gap: var(--nk-s-2) var(--nk-s-3); margin-inline-start: auto; }
.entry__end .el-button + .el-button { margin: 0; }
.switch { display: inline-flex; align-items: center; gap: var(--nk-s-2); color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.form { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-2); padding-top: var(--nk-s-2); }
.form .el-input { flex: 1 1 150px; width: auto; }
.narrow { width: 96px; }
.medium { width: 132px; }
.after { margin-top: var(--nk-s-2); }
.outbox { display: flex; flex-wrap: wrap; gap: 4px var(--nk-s-4); margin: 0; padding: var(--nk-s-4) 0 4px; border-top: 1px solid var(--nk-line); color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); font-variant-numeric: tabular-nums; }
.bad { color: var(--nk-danger); }
</style>
