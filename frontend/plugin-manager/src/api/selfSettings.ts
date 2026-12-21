/**
 * Client for the self-settings change ledger and rollback endpoints.
 *
 * Served through the plugin server's `/console/self-settings/*` proxy routes,
 * which relay directly to the main server's `/api/self-settings/*` endpoints
 * (bypassing the agent process so history & rollback remain available even
 * when NekoPower is switched off).
 */
import request from '@/utils/request'
import type { ErrorDisplayRequestConfig } from '@/utils/request'
import type { BoardAsk } from '@/api/console'

const quiet: ErrorDisplayRequestConfig = { suppressErrorMessage: true }

export const SELF_SETTINGS_TASK_ID_PREFIX = 'self-settings:'

export type SettingChangeRisk = 'low' | 'medium' | 'persona' | (string & {})
export type SettingChangeVia = 'tool' | 'sidecar' | 'rollback' | (string & {})
export type SettingChangeStatus = 'applied' | 'reverted' | (string & {})

export interface ConsoleQuestionRow {
  task_id: string
  title?: string
  title_key?: string
  lanlan_name?: string
  route?: string | null
  question?: BoardAsk | null
}

export interface ListConsoleQuestionsResponse {
  questions: ConsoleQuestionRow[]
  agent_unreadable?: boolean
}

export function isSelfSettingsTaskId(taskId: unknown): taskId is string {
  return typeof taskId === 'string' && taskId.startsWith(SELF_SETTINGS_TASK_ID_PREFIX)
}

export interface SettingChange {
  change_id: string
  lanlan_name: string
  /** Gender kind of that character; sent with a preset change only. */
  target_gender?: string
  setting_key: string
  target_scope: string
  risk: SettingChangeRisk
  via: SettingChangeVia
  old_value: unknown
  new_value: unknown
  restarts_session: boolean
  clears_recent_history: boolean
  recovery_backup_cleanup_pending?: boolean
  status: SettingChangeStatus
  reverted_by_change_id: string | null
  created_at: string | number
}

export interface ListSettingChangesParams {
  limit?: number
  lanlan_name?: string
  status?: string
}

export interface ListSettingChangesResponse {
  success: boolean
  changes: SettingChange[]
}

export interface RollbackSettingChangeOptions {
  force?: boolean
}

export interface RollbackSettingChangeResponse {
  success: boolean
  recovery_backup_cleanup_failed?: boolean
  change?: SettingChange
  reverted_change?: SettingChange
}

export interface SettingDriftDetail {
  code: 'setting_drifted'
  current_value: unknown
  expected_value: unknown
}

export function listSettingChanges(params: ListSettingChangesParams = {}): Promise<ListSettingChangesResponse> {
  const query: Record<string, string | number> = {}
  if (typeof params.limit === 'number' && Number.isFinite(params.limit) && params.limit > 0) {
    query.limit = Math.floor(params.limit)
  }
  if (typeof params.lanlan_name === 'string' && params.lanlan_name.trim()) {
    query.lanlan_name = params.lanlan_name.trim()
  }
  if (typeof params.status === 'string' && params.status.trim()) {
    query.status = params.status.trim()
  }
  return request.get<ListSettingChangesResponse, ListSettingChangesResponse>('/console/self-settings/changes', {
    ...quiet,
    params: query,
  }) as Promise<ListSettingChangesResponse>
}

export function listConsoleQuestions(): Promise<ListConsoleQuestionsResponse> {
  return request.get<ListConsoleQuestionsResponse, ListConsoleQuestionsResponse>('/console/questions', {
    ...quiet,
  }) as Promise<ListConsoleQuestionsResponse>
}

export function retryBackupCleanup(changeId: string): Promise<{ success: boolean }> {
  return request.post<{ success: boolean }, { success: boolean }>(
    `/console/self-settings/changes/${encodeURIComponent(changeId)}/retry-backup-cleanup`, {}, quiet,
  )
}

export function rollbackSettingChange(
  changeId: string,
  options: RollbackSettingChangeOptions = {},
): Promise<RollbackSettingChangeResponse> {
  return request.post<RollbackSettingChangeResponse, RollbackSettingChangeResponse>(
    `/console/self-settings/changes/${encodeURIComponent(changeId)}/rollback`,
    { force: Boolean(options.force) },
    quiet,
  ) as Promise<RollbackSettingChangeResponse>
}

function errorPayload(error: unknown): Record<string, unknown> | null {
  const data = (error as { response?: { data?: unknown } })?.response?.data
  if (!data || typeof data !== 'object') return null
  const record = data as Record<string, unknown>
  if (record.detail && typeof record.detail === 'object' && !Array.isArray(record.detail)) {
    return record.detail as Record<string, unknown>
  }
  return record
}

/**
 * Extract structured 409 drift details (`setting_drifted`) when a rollback
 * target's live value no longer matches the ledger's recorded `new_value`.
 */
export function extractSettingDrift(error: unknown): SettingDriftDetail | null {
  const status = (error as { response?: { status?: number } })?.response?.status
  if (status !== 409) return null
  const payload = errorPayload(error)
  if (!payload || payload.code !== 'setting_drifted') return null
  return {
    code: 'setting_drifted',
    current_value: payload.current_value,
    expected_value: payload.expected_value,
  }
}

/** Extract a stable backend error code from either `{ detail: { code } }` or `{ code }`. */
export function selfSettingsErrorCode(error: unknown): string | null {
  const payload = errorPayload(error)
  if (payload) {
    if (typeof payload.code === 'string' && payload.code.trim()) return payload.code.trim()
    if (typeof payload.error_code === 'string' && payload.error_code.trim()) return payload.error_code.trim()
  }
  const direct = (error as { code?: unknown })?.code
  if (typeof direct === 'string' && direct.trim() && !direct.startsWith('ERR_') && direct !== 'ECONNABORTED') {
    return direct.trim()
  }
  return null
}
