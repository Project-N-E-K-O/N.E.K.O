/** Which tools a plugin's push may make her use (`plugin/server/routes/push_tool_scope.py`). */
import { get, put } from './index'
import type { ErrorDisplayRequestConfig } from '@/utils/request'

export interface PushToolScope {
  /** A push only has the pushing plugin's own tools. */
  own_tools_only: boolean
  /** Ids of the plugins that is not held to. */
  exempt: string[]
}

// The card says itself what went wrong.
const quiet: ErrorDisplayRequestConfig = { suppressErrorMessage: true }

export const getPushToolScope = () => get<PushToolScope>('/plugin-push/tool-scope', quiet)
export const setPushToolScope = (scope: PushToolScope) => put<PushToolScope>('/plugin-push/tool-scope', scope, quiet)
