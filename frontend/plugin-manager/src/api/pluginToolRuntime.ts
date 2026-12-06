/** Types of the shared plugin tool layer (plugin/server/infrastructure/plugin_tool_runtime.py). */

/**
 * Mirrors plugin_tool_runtime.ProgressPhase. A phase a page has no own label
 * for (such as a future one) shows its generic "preparing" text.
 */
export type ToolProgressPhase =
  'downloading_uv' | 'checking_uv' | 'installing_python' | 'checking_python' | (string & {})
/** Mirrors plugin_tool_runtime.ErrorCode. */
export type ToolErrorCode =
  | 'unsupported_platform'
  | 'download_failed'
  | 'checksum_mismatch'
  | 'python_install_failed'
  | 'python_mismatch'
  | 'canceled'
  | 'timeout'
  | 'internal_error'
  // Anything else shows the generic failure text.
  | (string & {})
export interface ToolProgress {
  phase: ToolProgressPhase
  downloaded_bytes: number | null
  total_bytes: number | null
}
/** Mirrors plugin_tool_runtime.RuntimeStatus. */
export interface ToolRuntimeStatus {
  state: 'source' | 'ready' | 'missing' | 'preparing' | 'failed' | 'unsupported'
  packaged: boolean
  uv_version: string
  python: string | null
  uv: string | null
  progress: ToolProgress | null
  error_code: ToolErrorCode | null
  error_detail: string | null
}
