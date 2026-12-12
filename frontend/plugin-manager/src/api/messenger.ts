/**
 * Console API helpers for external messaging channels (Messenger bridge).
 *
 * Kept separate from `console.ts` so lazy-loaded `ChannelsTab.vue` does not
 * add to the cold-start `/ui/` script payload budget.
 */
import request from '@/utils/request'
import type { ErrorDisplayRequestConfig } from '@/utils/request'

const quiet: ErrorDisplayRequestConfig = { suppressErrorMessage: true }

const get = <T>(url: string, params?: Record<string, string | number>) =>
  request.get<T, T>(url, { ...quiet, params }) as Promise<T>

const send = <T>(
  method: 'post' | 'delete',
  url: string,
  data?: unknown,
  params?: Record<string, string>,
) => request.request<T, T>({ ...quiet, method, url, data, params }) as Promise<T>

export type MessengerChatType = 'dm' | 'group'
export type MessengerRespondMode = 'mention_only' | 'prefilter' | 'always'

export interface MessengerOwnerAccount {
  account_id: string
  platform: string
  bound_at: string | null
  bound_by: string | null
  actor_scope: string
  is_owner: boolean
  is_owner_dm?: boolean
}

export interface MessengerOwnerIdentity {
  loaded: boolean
  owner_entity_id: string | null
  accounts: MessengerOwnerAccount[]
}

export interface MessengerPluginBinding {
  plugin_id: string
  platform: string
  enabled: boolean
  updated_at: number
}

export interface MessengerChannelPolicy {
  platform: string
  external_chat_id: string
  chat_type: MessengerChatType | (string & {})
  lanlan_name: string
  authorized: boolean
  respond_mode: MessengerRespondMode | (string & {})
  display_name: string
  expand_cross_group: boolean
  updated_at: number
}

export interface MessengerRejectionRow {
  id: number
  plugin_id: string
  platform: string
  external_chat_id: string
  chat_type: string
  sender_id: string
  sender_name: string
  reason: string
  created_at: number
}

export interface MessengerPairingCode {
  code: string
  status: 'open' | 'claimed' | 'confirmed' | 'rejected' | 'expired' | (string & {})
  platform: string
  sender_id: string
  sender_name: string
  created_at: number
  expires_at: number
  claimed_at: number | null
  confirmed_at: number | null
}

export interface MessengerShareNoEntry {
  entity_key: string
  platform: string
  reason: string
  updated_at: number
}

export interface MessengerOutboxCounts {
  pending: number
  delivered: number
  failed: number
  unknown_delivery: number
  expired: number
}

export interface MessengerRemoteUnlockItem {
  category: string
  unlocked: boolean
  unlocked_at: number | null
  expires_at: number | null
  unlocked_by: string
  reason: string
}

export interface MessengerApprovalRequest {
  id: string
  kind: string
  lanlan_name: string
  requester_channel_slug: string
  requester_session_id: string
  action_kind: string
  target_scope: string
  ultra_high_risk_category: string
  desktop_only: boolean
  payload: Record<string, unknown>
  reason: string
  evidence_ref: string
  evidence_excerpt: string
  status: 'pending' | 'approved' | 'denied' | 'expired' | (string & {})
  decision: string
  decision_note: string
  decided_by: string
  decided_evidence_ref: string
  created_at: number
  expires_at: number
  decided_at: number | null
}

export interface MessengerGovernancePolicy {
  id: string
  scope_kind: string
  scope_value: string
  action_pattern: string
  mode: string
  evidence_ref: string
  evidence_excerpt: string
  created_by: string
  created_at: number
  updated_at: number
  expires_at: number | null
  enabled: boolean
}

export interface MessengerBudgetRule {
  id: string
  scope_kind: string
  scope_value: string
  actor_key: string
  dimension: string
  period: string
  limit_value: number
  evidence_ref: string
  evidence_excerpt: string
  created_by: string
  created_at: number
  updated_at: number
  enabled: boolean
}

export interface MessengerAuditEntry {
  id: number
  ts: number
  actor_channel_slug: string
  actor_trust_tier: string
  action_kind: string
  target_scope: string
  evidence_ref: string
  evidence_excerpt: string
  decision: string
  ok: boolean
  reason: string
  detail: Record<string, unknown>
}

export interface MessengerGovernanceOverview {
  policies: MessengerGovernancePolicy[]
  budgets: MessengerBudgetRule[]
  remote_unlocks: MessengerRemoteUnlockItem[]
  limits: Record<string, unknown>
  approvals: MessengerApprovalRequest[]
  audit: MessengerAuditEntry[]
}

export interface MessengerOverview {
  owner: MessengerOwnerIdentity
  plugin_bindings: MessengerPluginBinding[]
  channels: MessengerChannelPolicy[]
  rejections: MessengerRejectionRow[]
  pairing_codes: MessengerPairingCode[]
  share_no: MessengerShareNoEntry[]
  outbox: MessengerOutboxCounts
  pending_approvals?: MessengerApprovalRequest[]
  approvals_unavailable?: boolean
}

export const getMessengerOverview = () =>
  get<MessengerOverview>('/console/messenger/overview')

export const bindMessengerPlugin = (payload: { plugin_id: string; platform: string; enabled?: boolean }) =>
  send<{ binding: MessengerPluginBinding }>('post', '/console/messenger/plugin-bindings', payload)

export const unbindMessengerPlugin = (pluginId: string) =>
  send<{ removed: boolean }>('delete', `/console/messenger/plugin-bindings/${encodeURIComponent(pluginId)}`)

export const setMessengerChannelPolicy = (payload: {
  platform: string
  external_chat_id: string
  chat_type: MessengerChatType
  lanlan_name?: string
  authorized?: boolean
  respond_mode?: MessengerRespondMode
  display_name?: string
  expand_cross_group?: boolean
}) => send<{ channel: MessengerChannelPolicy }>('post', '/console/messenger/channels/policy', payload)

export const deleteMessengerChannelPolicy = (platform: string, externalChatId: string) =>
  send<{ removed: boolean }>('delete', '/console/messenger/channels/policy', undefined, {
    platform,
    external_chat_id: externalChatId,
  })

export interface MessengerPairingStartResult {
  code: string
  status: string
  created_at: number
  expires_at: number
}

export const startMessengerPairing = () =>
  send<{ pairing: MessengerPairingStartResult }>('post', '/console/messenger/pairing/start', {})

export const confirmMessengerPairing = (code: string) =>
  send<{ confirmed: Record<string, unknown> }>('post', `/console/messenger/pairing/${encodeURIComponent(code)}/confirm`, {})

export const rejectMessengerPairing = (code: string) =>
  send<{ rejected: boolean }>('post', `/console/messenger/pairing/${encodeURIComponent(code)}/reject`, {})

export const unbindMessengerOwner = (accountId: string) =>
  send<{ result: Record<string, unknown> }>('post', '/console/messenger/owner/unbind', { account_id: accountId })

export const setMessengerShareNo = (payload: { entity_key: string; blocked: boolean; platform?: string; reason?: string }) =>
  send<{ entry: MessengerShareNoEntry }>('post', '/console/messenger/share-no', payload)

export const getMessengerGovernance = () =>
  get<MessengerGovernanceOverview>('/console/messenger/governance')

export const getMessengerRemoteUnlocks = () =>
  get<{ unlocks: MessengerRemoteUnlockItem[] }>('/console/messenger/remote-unlocks')

export const setMessengerRemoteUnlock = (payload: {
  category: string
  enabled: boolean
  duration_hours?: number
  reason?: string
}) =>
  send<{ entry: MessengerRemoteUnlockItem; unlocks: MessengerRemoteUnlockItem[] }>(
    'post',
    '/console/messenger/remote-unlocks',
    payload,
  )

export const revokeMessengerRemoteUnlock = (category: string) =>
  send<{ entry: MessengerRemoteUnlockItem; unlocks: MessengerRemoteUnlockItem[] }>(
    'delete',
    `/console/messenger/remote-unlocks/${encodeURIComponent(category)}`,
  )

export const revokeAllMessengerRemoteUnlocks = () =>
  send<{ revoked: number; unlocks: MessengerRemoteUnlockItem[] }>(
    'post',
    '/console/messenger/remote-unlocks/revoke-all',
    {},
  )

export const listMessengerApprovals = (status?: string) =>
  get<{ approvals: MessengerApprovalRequest[] }>(
    '/console/messenger/approvals',
    status ? { status } : undefined,
  )

export const resolveMessengerApproval = (approvalId: string, choice: 'once' | 'deny', note?: string) =>
  send<{ approval: MessengerApprovalRequest }>(
    'post',
    `/console/messenger/approvals/${encodeURIComponent(approvalId)}/resolve`,
    { choice, ...(note ? { note } : {}) },
  )
