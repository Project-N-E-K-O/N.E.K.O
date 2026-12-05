import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  listPluginProjects,
  projectErrorCode,
  registerPluginProject,
  removePluginProject,
  type AuthoringProject,
} from '@/api/pluginProjects'
import type { AuthoringMessageKey } from '@/i18n/authoring'
import { formatHttpError } from '@/utils/request'

/**
 * Every ProjectErrorCode in plugin/server/domain/plugin_project_errors.py mapped to an
 * `authoring.*` message key; a test keeps both sides identical.
 */
export const PROJECT_ERROR_MESSAGES = {
  PYTHON_PACKAGES_RUNNING: 'dependenciesRunning',
  PYTHON_PACKAGES_TASK_NOT_FOUND: 'dependenciesTaskMissing',
  INVALID_PARENT: 'invalidParent',
  INVALID_PLUGIN_ID: 'invalidId',
  PROJECT_EXISTS: 'directoryExists',
  PROJECT_IO_FAILED: 'projectIoFailed',
  GIT_NOT_FOUND: 'gitMissing',
  GIT_INIT_FAILED: 'gitInitFailed',
  DIRECTORY_PICKER_UNAVAILABLE: 'pickerUnavailable',
  DIRECTORY_PICKER_FAILED: 'pickerUnavailable',
  DIRECTORY_UNAVAILABLE: 'directoryUnavailable',
  OPEN_DIRECTORY_UNAVAILABLE: 'openFolderFailed',
  OPEN_DIRECTORY_FAILED: 'openFolderFailed',
  INVALID_PROJECT_DIRECTORY: 'invalidProjectDirectory',
  INVALID_FAMILIAR_PROJECT: 'invalidFamiliarProject',
  PROJECT_ALREADY_REGISTERED: 'projectAlreadyRegistered',
  PROJECT_PLUGIN_ID_CONFLICT: 'projectPluginIdConflict',
  PROJECT_STOP_FAILED: 'projectStopFailed',
  PROJECT_NOT_FOUND: 'projectNotFound',
  PROJECT_REGISTER_FAILED: 'projectRegisterFailed',
  PROJECT_STORE_INVALID: 'projectStoreInvalid',
  PROJECT_STORE_UNREADABLE: 'projectStoreUnreadable',
  PROJECT_STORE_WRITE_FAILED: 'projectStoreWriteFailed',
  PLUGIN_OPERATION_BUSY: 'operationBusy',
  PRECHECK_UNAVAILABLE: 'precheckUnavailable',
  PRECHECK_FAILED_TO_RUN: 'precheckFailedToRun',
  PUBLISH_UNAVAILABLE: 'publishUnavailable',
  PUBLISH_NOT_READY: 'publishNotReady',
  PUBLISH_RATE_LIMITED: 'publishActionRateLimited',
  PUBLISH_TASK_ACTIVE: 'publishTaskActive',
  PUBLISH_TASK_NOT_FOUND: 'publishTaskNotFound',
  REPO_CREATE_UNAVAILABLE: 'repoCreateUnavailable',
  REPO_CREATE_FAILED: 'repoCreateFailed',
} as const satisfies Record<string, AuthoringMessageKey>

const ownKey = (messages: Record<string, AuthoringMessageKey>, code: string) =>
  Object.prototype.hasOwnProperty.call(messages, code) ? messages[code] : undefined

/** Message key for a server error code; only declared codes match. */
export function errorMessageKey(code: string | undefined): AuthoringMessageKey | undefined {
  if (!code) return undefined
  return ownKey(PROJECT_ERROR_MESSAGES, code)
}

/**
 * Codes whose localized text names only the kind of failure; the server's
 * message carries the actual cause (the failed check, the CLI's stderr tail,
 * a timeout) and is shown after it.
 */
const CODES_WITH_SERVER_DETAIL: ReadonlySet<string> = new Set([
  'PUBLISH_NOT_READY',
  'PRECHECK_FAILED_TO_RUN',
  'REPO_CREATE_FAILED',
])

/**
 * Physical folder name of a project's source directory.
 *
 * The CLI resolves workbench projects by their folder name, not by plugin ID:
 * a cloned repository keeps a kebab-case folder (`hello-world`) while the plugin
 * ID and package stay snake_case (`hello_world`), so callers must not substitute
 * one for the other. Handles both Windows (`\`) and POSIX (`/`) separators.
 */
export function projectDirectoryName(project: AuthoringProject): string {
  return project.source_dir.split(/[\\/]/).filter(Boolean).pop() || project.source_dir
}

/** Display name; unreadable projects fall back to their folder name. */
export function projectTitle(project: AuthoringProject): string {
  return project.name || project.plugin_id || projectDirectoryName(project)
}

/**
 * Localized message for a workbench API failure; codes in CODES_WITH_SERVER_DETAIL
 * also carry the server's message, and unknown codes fall back to the server
 * diagnostic, then to `authoring.<fallbackKey>`.
 */
export function useProjectErrorMessage() {
  const { t } = useI18n()
  return (error: unknown, fallbackKey: AuthoringMessageKey) => {
    const code = projectErrorCode(error)
    const key = errorMessageKey(code)
    const detail = formatHttpError(error) || (error instanceof Error ? error.message : '')
    if (key) {
      const message = t(`authoring.${key}`)
      return code && CODES_WITH_SERVER_DETAIL.has(code) && detail ? `${message} ${detail}` : message
    }
    return detail || t(`authoring.${fallbackKey}`)
  }
}

/** The server-owned project list. Mutations reload it so the server stays authoritative. */
export function useAuthoringProjects() {
  const projects = ref<AuthoringProject[]>([])
  const loading = ref(false)
  /** True once the list has loaded successfully at least once. */
  const loaded = ref(false)
  const loadError = ref<unknown>(null)
  let refreshGeneration = 0

  async function refresh() {
    const generation = ++refreshGeneration
    loading.value = true
    try {
      const next = await listPluginProjects()
      if (generation !== refreshGeneration) return
      projects.value = next
      loaded.value = true
      loadError.value = null
    } catch (error) {
      if (generation === refreshGeneration) loadError.value = error
    } finally {
      if (generation === refreshGeneration) loading.value = false
    }
  }

  async function register(sourceDir: string) {
    const project = await registerPluginProject(sourceDir)
    await refresh()
    return project
  }

  async function remove(projectId: string) {
    await removePluginProject(projectId)
    await refresh()
  }

  return { projects, loading, loaded, loadError, refresh, register, remove }
}
