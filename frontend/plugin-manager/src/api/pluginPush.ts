/** Which tools a plugin's push may make her use (`plugin/server/routes/push_tool_scope.py`). */
import { get, post } from './index'
import type { ErrorDisplayRequestConfig } from '@/utils/request'

export interface PushToolScope {
  /** A push only has the pushing plugin's own tools. */
  own_tools_only: boolean
  /** Ids of the plugins that is not held to; null when the host cannot read them just now. */
  exempt: string[] | null
}

// The card says itself what went wrong.
const quiet: ErrorDisplayRequestConfig = { suppressErrorMessage: true }

export const getPushToolScope = () => get<PushToolScope>('/plugin-push/tool-scope', quiet)
/** Only what is named changes: another page may have changed the rest since this one read it. */
export const changePushToolScope = (change: { own_tools_only?: boolean; add?: string[]; remove?: string[] }) =>
  post<PushToolScope>('/plugin-push/tool-scope', change, quiet)
