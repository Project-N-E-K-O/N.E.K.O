/**
 * Error codes of the plugin permission / host state store (host_state_store.py,
 * plugin_permissions.py, permission_service.py) that can reach the plugin
 * manager: on install and upgrade (Market tasks report them lower-cased),
 * uninstall, source switch and consent decisions. Keys are lower-case; look
 * codes up through `permissionErrorKey`, which accepts either case.
 */
export const PERMISSION_ERROR_KEYS: Record<string, string> = {
  plugin_permission_source_unknown: 'pluginConsent.errors.sourceUnknown',
  plugin_permissions_read_failed: 'pluginConsent.errors.readFailed',
  plugin_permissions_corrupt: 'pluginConsent.errors.corrupt',
  plugin_permissions_unsupported_version: 'pluginConsent.errors.unsupportedVersion',
  plugin_permissions_write_failed: 'pluginConsent.errors.writeFailed',
  plugin_host_state_read_failed: 'pluginConsent.errors.readFailed',
  plugin_host_state_corrupt: 'pluginConsent.errors.corrupt',
  plugin_host_state_unsupported_version: 'pluginConsent.errors.unsupportedVersion',
  plugin_host_state_write_failed: 'pluginConsent.errors.writeFailed',
}

export function permissionErrorKey(code: unknown): string | null {
  const normalized = String(code || '').trim().toLowerCase()
  return Object.hasOwn(PERMISSION_ERROR_KEYS, normalized) ? PERMISSION_ERROR_KEYS[normalized] : null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function sanitizePermissionErrorFile(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  if (!trimmed || trimmed === '.' || trimmed === '..') return null
  if (/[/\\:\x00-\x1f\x7f]/.test(trimmed)) return null
  return trimmed
}

/**
 * Extract a single-segment filename from an Axios permission/host-state error
 * payload (`details.source_file`, falling back to `details.file` across
 * `data.details`, `data.detail.details`, and `data.error.details`).
 */
export function readPermissionErrorFile(error: unknown): string | null {
  const data = (error as { response?: { data?: unknown } } | null | undefined)?.response?.data
  if (!isRecord(data)) return null
  const detail = isRecord(data.detail) ? data.detail : null
  const nestedError = isRecord(data.error) ? data.error : null
  const detailBags = [data.details, detail?.details, nestedError?.details].filter(isRecord)
  for (const bag of detailBags) {
    if (typeof bag.source_file === 'string' && bag.source_file.trim()) {
      return sanitizePermissionErrorFile(bag.source_file)
    }
  }
  for (const bag of detailBags) {
    const fallback = sanitizePermissionErrorFile(bag.file)
    if (fallback) return fallback
  }
  return null
}
