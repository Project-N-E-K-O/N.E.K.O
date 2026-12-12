/**
 * Runtime scheduler, shared extension host pools, assignments, and bidirectional
 * user/developer advisories API client.
 */
import { del, get, post, put } from './index'

export type WatchdogSensitivity = 'standard' | 'strict' | 'relaxed'
export type TargetIsolationMode = 'auto' | 'shared' | 'dedicated'
export type TargetActivationMode = 'auto' | 'always' | 'on_demand'
export type AdvisoryAudience = 'user' | 'developer'
export type AdvisorySeverity = 'info' | 'warn' | 'action'
export type AdvisoryActionKind = 'apply' | 'copy' | 'navigate'

export interface ProcessMetricsGroup {
  pid: number
  pool_id: string | null
  isolation_mode: string
  plugin_ids: string[]
  plugin_count: number
  cpu_percent: number
  memory_mb: number
  memory_uss_mb: number | null
  memory_percent: number
  num_threads: number
  pending_requests: number
}

export interface RuntimePoolView {
  pool_id: string
  builtin: boolean
  max_plugins: number
  watchdog_sensitivity: WatchdogSensitivity
  auto_demote: boolean
  description: string
  alive: boolean
  pid: number | null
  plugin_ids: string[]
  plugin_count: number
  event_loop_lag_ms_p95: number
  metrics: ProcessMetricsGroup | null
}

export interface EligibilityFinding {
  code?: string
  kind?: string
  file?: string
  line?: number
  symbol?: string
  detail?: string
}

export interface PluginEligibility {
  plugin_id: string
  plugin_version: string
  install_channel: string
  manifest_isolation: string
  technically_eligible: boolean
  auto_shared_eligible: boolean
  hard_blocked_reasons: string[]
  trust_blocked_reasons: string[]
  findings: EligibilityFinding[]
  default_pool_id: string | null
  market_reputation?: Record<string, unknown> | null
}

export interface PluginPlacement {
  plugin_id: string
  isolation_mode: 'shared' | 'dedicated'
  pool_id: string | null
  reason_code: string
  locked: boolean
  eligibility: PluginEligibility
  active_demotion?: Record<string, unknown> | null
}

export interface PluginAssignmentOverride {
  plugin_id: string
  target_mode: TargetIsolationMode
  pool_id: string | null
  lock_assignment: boolean
  activation_mode: TargetActivationMode
  idle_freeze_seconds: number | null
  updated_at?: string
}

export interface PluginLazyTelemetry {
  activation_mode: 'always' | 'on_demand'
  idle_freeze_seconds: number | null
  standby: boolean
  standby_blocked_reasons: string[]
  manually_stopped: boolean
  idle_seconds: number | null
  next_wake_at?: string | null
  idle_freeze_count?: number
  wake_count?: number
  last_freeze_veto?: Record<string, unknown> | null
}

export interface RuntimePluginRow {
  plugin_id: string
  name: string
  version: string
  placement: PluginPlacement | null
  eligibility: PluginEligibility | null
  running: boolean
  running_isolation_mode: string | null
  running_pool_id: string | null
  startup_ms: number | null
  user_override: PluginAssignmentOverride | null
  watchdog_profile: Record<string, unknown> | null
  lazy_activation: PluginLazyTelemetry | null
}

export interface WatchdogDemotionRecord {
  plugin_id: string
  plugin_version: string
  reason_code: string
  demoted_at?: string
  metrics_summary?: Record<string, unknown>
}

export interface StandbyPoolSnapshot {
  enabled?: boolean
  max_size?: number
  ready_count?: number
  ready_pids?: number[]
  warming_count?: number
  spawned_total?: number
  claimed_total?: number
  fallback_total?: number
  closed?: boolean
  [key: string]: unknown
}

export interface RuntimeOverviewResponse {
  shared_host_enabled: boolean
  policy_shared_host_enabled: boolean
  min_market_reputation_score: number
  marketplace_fault_reporting_enabled: boolean
  global: {
    process_count?: number
    shared_process_count?: number
    total_memory_mb?: number
    total_memory_uss_mb?: number | null
    total_threads?: number
    total_cpu_percent?: number
    running_plugins?: number
    [key: string]: unknown
  }
  processes: ProcessMetricsGroup[]
  pools: RuntimePoolView[]
  standby_pool: StandbyPoolSnapshot
  plugins: RuntimePluginRow[]
  watchdog_demotions: Record<string, WatchdogDemotionRecord>
  fault_events_count: number
}

export interface AdvisoryAction {
  action_id: string
  kind: AdvisoryActionKind
  payload: Record<string, unknown>
}

export interface RuntimeAdvisory {
  id: string
  audience: AdvisoryAudience
  code: string
  severity: AdvisorySeverity
  plugin_id: string | null
  pool_id: string | null
  params: Record<string, unknown>
  estimated_savings_mb: number | null
  evidence: Record<string, unknown>
  actions: AdvisoryAction[]
  dismissible: boolean
  dismissed: boolean
  dismissed_at: string | null
}

export interface RuntimeAdvisoriesSummary {
  total: number
  active: number
  dismissed: number
  user_active: number
  developer_active: number
  estimated_savings_mb: number
}

export interface RuntimeAdvisoriesResponse {
  advisories: RuntimeAdvisory[]
  summary: RuntimeAdvisoriesSummary
}

export interface CreatePoolPayload {
  pool_id: string
  max_plugins?: number
  watchdog_sensitivity?: WatchdogSensitivity
  auto_demote?: boolean
  description?: string
}

export interface UpdatePoolPayload {
  max_plugins?: number
  watchdog_sensitivity?: WatchdogSensitivity
  auto_demote?: boolean
  description?: string
}

export interface AssignmentPayload {
  target_mode: TargetIsolationMode
  pool_id?: string | null
  lock_assignment?: boolean
  activation_mode?: TargetActivationMode
  idle_freeze_seconds?: number | null
  apply_now?: boolean
}

export function getRuntimeOverview(refreshTelemetry = true): Promise<RuntimeOverviewResponse> {
  return get('/plugin/runtime/overview', {
    params: { refresh_telemetry: refreshTelemetry },
    suppressErrorMessage: true,
  })
}

export function getRuntimeAdvisories(params?: {
  audience?: AdvisoryAudience
  plugin_id?: string
  include_dismissed?: boolean
  refresh_telemetry?: boolean
}): Promise<RuntimeAdvisoriesResponse> {
  return get('/plugin/runtime/advisories', {
    params,
    suppressErrorMessage: true,
  })
}

export function applyRuntimeAdvisory(
  advisoryId: string,
  actionId?: string,
): Promise<{ success: boolean; advisory_id: string; action_id: string; result: unknown }> {
  return post(
    `/plugin/runtime/advisories/${encodeURIComponent(advisoryId)}/apply`,
    actionId ? { action_id: actionId } : {},
  )
}

export function dismissRuntimeAdvisory(
  advisoryId: string,
): Promise<{ success: boolean; advisory_id: string; dismissed: boolean; dismissed_at: string }> {
  return post(`/plugin/runtime/advisories/${encodeURIComponent(advisoryId)}/dismiss`, {})
}

export function undismissRuntimeAdvisory(
  advisoryId: string,
): Promise<{ success: boolean; advisory_id: string; dismissed: boolean; restored: boolean }> {
  return del(`/plugin/runtime/advisories/${encodeURIComponent(advisoryId)}/dismiss`)
}

export function createRuntimePool(payload: CreatePoolPayload): Promise<{ success: boolean; pool: RuntimePoolView }> {
  return post('/plugin/runtime/pools', payload)
}

export function updateRuntimePool(
  poolId: string,
  payload: UpdatePoolPayload,
): Promise<{ success: boolean; pool: RuntimePoolView }> {
  return put(`/plugin/runtime/pools/${encodeURIComponent(poolId)}`, payload)
}

export interface FailedMigration {
  plugin_id: string
  error: string
}

export interface DeletePoolResponse {
  success: boolean
  pool_id: string
  already_deleted?: boolean
  affected_plugins?: string[]
  migrated_plugins?: string[]
  failed_migrations?: FailedMigration[]
  remaining_plugins?: string[]
  pool_shutdown?: boolean
  pending_drain?: boolean
}

export function deleteRuntimePool(
  poolId: string,
  applyNow = false,
): Promise<DeletePoolResponse> {
  return del(`/plugin/runtime/pools/${encodeURIComponent(poolId)}`, {
    params: { apply_now: applyNow },
  })
}

export function setPluginRuntimeAssignment(
  pluginId: string,
  payload: AssignmentPayload,
): Promise<{ success: boolean; plugin_id: string }> {
  return put(`/plugin/runtime/assignments/${encodeURIComponent(pluginId)}`, payload)
}

export function clearPluginDemotion(
  pluginId: string,
  applyNow = true,
): Promise<{ success: boolean; plugin_id: string }> {
  return post(`/plugin/runtime/demotions/${encodeURIComponent(pluginId)}/clear`, {
    apply_now: applyNow,
  })
}

export function updateRuntimeSettings(
  sharedHostEnabled: boolean,
  applyNow = false,
): Promise<{ success: boolean; shared_host_enabled: boolean }> {
  return put('/plugin/runtime/settings', {
    shared_host_enabled: sharedHostEnabled,
    apply_now: applyNow,
  })
}

export function updateFaultReporting(
  enabled: boolean,
): Promise<{ success: boolean; marketplace_fault_reporting_enabled: boolean }> {
  return put('/plugin/runtime/fault-reporting', { enabled })
}
