import { i18n } from '../../i18n';

const PLUGIN_NOT_RUNNING_FALLBACK = 'The plugin is not running. Start it first before performing this action.';

function extractPlainMessage(payload: unknown): string {
  if (typeof payload === 'string') return payload;
  if (payload && typeof payload === 'object') {
    const value = payload as Record<string, unknown>;
    return extractPlainMessage(value.message ?? value.detail ?? value.error);
  }
  return '';
}

export function getCardErrorMessage(payload: unknown, errorCode?: string | null): string {
  if (errorCode === 'PLUGIN_NOT_RUNNING') {
    return i18n('chat.cardPluginNotRunning', extractPlainMessage(payload) || PLUGIN_NOT_RUNNING_FALLBACK);
  }
  if (typeof payload === 'string') return payload;
  if (payload && typeof payload === 'object') {
    const value = payload as Record<string, unknown>;
    const details = value.details && typeof value.details === 'object'
      ? (value.details as Record<string, unknown>)
      : null;
    if (
      value.code === 'PLUGIN_NOT_RUNNING'
      || value.message_key === 'plugins.hostedUi.pluginNotRunning'
      || details?.message_key === 'plugins.hostedUi.pluginNotRunning'
    ) {
      return i18n('chat.cardPluginNotRunning', extractPlainMessage(value) || PLUGIN_NOT_RUNNING_FALLBACK);
    }
    if (value.code === 'plugin_card_action_timeout') {
      return i18n('chat.cardActionTimeout', 'Request timed out; the action may have completed.');
    }
    if (value.code === 'plugin_card_server_unavailable') {
      return i18n('chat.cardServerUnavailable', 'Plugin service is unavailable.');
    }
    return getCardErrorMessage(value.message ?? value.detail ?? value.error);
  }
  return i18n('chat.cardActionFailed', 'Plugin action failed');
}
