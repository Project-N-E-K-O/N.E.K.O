// Shared by the classic director, lazy Vue bootstrap and dashboard runtime.
// Importing this module must never query storage, open a channel or touch the DOM.
export const DASHBOARD_EVENT_PREFIX = 'neko:yui-guide:plugin-dashboard:'
export const GUIDE_EVENTS = Object.freeze({
  PLUGIN_DASHBOARD_HANDOFF_EVENT: 'neko:yui-guide:plugin-dashboard:start',
  PLUGIN_DASHBOARD_READY_EVENT: 'neko:yui-guide:plugin-dashboard:ready',
  PLUGIN_DASHBOARD_DONE_EVENT: 'neko:yui-guide:plugin-dashboard:done',
  PLUGIN_DASHBOARD_TERMINATE_EVENT: 'neko:yui-guide:plugin-dashboard:terminate',
  PLUGIN_DASHBOARD_NARRATION_FINISHED_EVENT: 'neko:yui-guide:plugin-dashboard:narration-finished',
  PLUGIN_DASHBOARD_INTERRUPT_REQUEST_EVENT: 'neko:yui-guide:plugin-dashboard:interrupt-request',
  PLUGIN_DASHBOARD_INTERRUPT_ACK_EVENT: 'neko:yui-guide:plugin-dashboard:interrupt-ack',
  PLUGIN_DASHBOARD_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT: 'neko:yui-guide:plugin-dashboard:system-cursor-temporary-reveal',
  DESKTOP_PLUGIN_DASHBOARD_INTERRUPT_ACK_EVENT: 'neko:yui-guide:desktop-interrupt-ack',
  DESKTOP_PLUGIN_DASHBOARD_NARRATION_FINISHED_EVENT: 'neko:yui-guide:desktop-narration-finished',
  DESKTOP_PLUGIN_DASHBOARD_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT: 'neko:yui-guide:desktop-system-cursor-temporary-reveal',
  DESKTOP_PLUGIN_DASHBOARD_SKIP_REQUEST_EVENT: 'neko:yui-guide:desktop-skip-request',
  PLUGIN_DASHBOARD_SKIP_REQUEST_EVENT: 'neko:yui-guide:plugin-dashboard:skip-request',
})

export const HANDOFF_STORAGE_KEY = 'neko_yui_guide_handoff_token'
export const HANDOFF_TOKEN_VERSION = 1

/** Inspect a handoff without consuming it. Only the director may mark it consumed.
 * Reading localStorage itself can throw (e.g. disabled storage in an embedded page).
 */
export function hasPendingDashboardHandoff(): boolean {
  try {
    const raw = window.localStorage.getItem(HANDOFF_STORAGE_KEY)
    if (!raw) return false
    const token = JSON.parse(raw)
    return !!(
      token
      && token.token_version === HANDOFF_TOKEN_VERSION
      && typeof token.flow_id === 'string'
      && token.flow_id.trim() !== ''
      && token.target_page === 'plugin_dashboard'
      && token.consumed !== true
      && Number.isFinite(token.expires_at)
      && token.expires_at > Date.now()
    )
  } catch {
    return false
  }
}
