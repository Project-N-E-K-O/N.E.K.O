import type { WebSocketServices } from './services';
import type { ChatSocket, WsFrame, WsEventHandler } from './types';
import { createVisitAndSettingsHandlers } from './handlers/visit-and-settings';
import { createChatStreamHandlers } from './handlers/chat-stream';
import { createVoiceAndAudioHandlers } from './handlers/voice-and-audio';
import { createProactiveAndSystemHandlers } from './handlers/proactive-and-system';
import { createStatusHandlers } from './handlers/status';
import { createAgentTasksHandlers } from './handlers/agent-tasks';
import { createCaptureHandlers } from './handlers/capture';
import { createSystemTurnHandlers } from './handlers/system-turn';
import { createSessionHandlers } from './handlers/session';
import { createMediaAndGameHandlers } from './handlers/media-and-game';

function createMessageHandlers(services: WebSocketServices, ensureWebSocketOpen: (timeoutMs?: number) => Promise<void>) {
    return {
        ...createVisitAndSettingsHandlers(services),
        ...createChatStreamHandlers(services),
        ...createVoiceAndAudioHandlers(services),
        ...createProactiveAndSystemHandlers(services),
        ...createStatusHandlers(services, ensureWebSocketOpen),
        ...createAgentTasksHandlers(services),
        ...createCaptureHandlers(services),
        ...createSystemTurnHandlers(services),
        ...createSessionHandlers(services),
        ...createMediaAndGameHandlers(services),
    };
}

export type HandledEvent = keyof ReturnType<typeof createMessageHandlers>;

// Wire names a frame may arrive under before the server registry adopts them.
// Each one is routed into the existing handler of its registered name, so both
// names share one processing path. Step 1 of retiring `gemini_response`: the
// server still sends `gemini_response`; once the next desktop release reads
// `assistant_response` too, the server switches to sending it (step 2) and the
// registry and handler take the new name.
export const WS_EVENT_ALIASES: Readonly<Record<string, HandledEvent>> = Object.freeze({
    assistant_response: 'gemini_response',
});

export function resolveHandledEventType(type: string): string {
    return Object.prototype.hasOwnProperty.call(WS_EVENT_ALIASES, type) ? WS_EVENT_ALIASES[type] : type;
}

export function createMessageDispatcher(
    services: WebSocketServices,
    ensureWebSocketOpen: (timeoutMs?: number) => Promise<void>,
) {
    const { window, S } = services;
    const handlers = createMessageHandlers(services, ensureWebSocketOpen);

    // Keep delivery synchronous. The Electron relay observes the same frame
    // before this listener and relies on the turn being updated in this tick.
    return function dispatchMessage(event: MessageEvent, _thisSocket: ChatSocket): void {
        // A retired socket must not keep delivering ordinary chat/audio, but a
        // stamped character-switch frame is control-plane ordering evidence.
        // Parse text frames just enough to preserve that evidence before the
        // socket ownership filter; unversioned legacy frames remain tied to
        // the live socket and are ignored here.
        var preParsedResponse = null;
        if (!(event.data instanceof Blob)) {
            try {
                preParsedResponse = JSON.parse(event.data);
            } catch (_) { /* parsed normally below for the live socket */ }
        }
        if (S.socket !== _thisSocket) {
            if (preParsedResponse
                    && preParsedResponse.type === 'catgirl_switched'
                    && Number.isSafeInteger(preParsedResponse.switch_revision)
                    && preParsedResponse.switch_revision > 0
                    && typeof window.handleCatgirlSwitch === 'function') {
                window.handleCatgirlSwitch(
                    preParsedResponse.new_catgirl,
                    preParsedResponse.old_catgirl,
                    { switchRevision: preParsedResponse.switch_revision }
                );
            } else {
                // Record dropped turn-termination frames on a temporarily retired socket
                // so character-switch rollback never resurrects an active turn whose
                // server completion/cancellation arrived while S.socket was null.
                if (preParsedResponse && _thisSocket) {
                    var droppedType = preParsedResponse.type;
                    if ((droppedType === 'system'
                            && (preParsedResponse.data === 'turn end'
                                || preParsedResponse.data === 'turn end agent_callback'))
                            || (droppedType === 'response_discarded' && !preParsedResponse.will_retry)
                            || droppedType === 'session_ended_by_server'
                            || droppedType === 'user_activity') {
                        _thisSocket._nekoDroppedTurnTerminal = true;
                    } else if (droppedType === 'game_window_state_change'
                            && preParsedResponse.session_id
                            && preParsedResponse.game_type) {
                        var droppedGameSid = String(preParsedResponse.session_id).trim();
                        if (droppedGameSid) {
                            if (preParsedResponse.action === 'closed') {
                                if (!_thisSocket._nekoDroppedClosedGameSessionIds
                                        || typeof _thisSocket._nekoDroppedClosedGameSessionIds !== 'object') {
                                    _thisSocket._nekoDroppedClosedGameSessionIds = Object.create(null) as Record<string, boolean>;
                                }
                                _thisSocket._nekoDroppedClosedGameSessionIds[droppedGameSid] = true;
                            } else if (preParsedResponse.action === 'opened'
                                    && _thisSocket._nekoDroppedClosedGameSessionIds) {
                                delete _thisSocket._nekoDroppedClosedGameSessionIds[droppedGameSid];
                            }
                        }
                    }
                }
                console.log('[WS] stale onmessage skipped (socket already replaced)');
            }
            return;
        }

        // Binary audio data
        if (event.data instanceof Blob) {
            if (window.DEBUG_AUDIO) {
                console.log(window.t('console.audioBinaryReceived'), event.data.size, window.t('console.audioBinaryBytes'));
            }
            if (typeof window.enqueueIncomingAudioBlob === 'function') {
                window.enqueueIncomingAudioBlob(event.data);
            }
            return;
        }

        try {
            const response: WsFrame = preParsedResponse || JSON.parse(event.data);
            if (!response || typeof response.type !== 'string') return;
            // 串门帧（visit_*）统一再派发一份给 static/visit/ 下的脚本（口型 / pacer）；
            // 只派发、不 return，各类型的处理分支照常往下走
            if (response.type.indexOf('visit_') === 0) {
                try {
                    window.dispatchEvent(new CustomEvent('neko-visit-frame', { detail: response }));
                } catch (_) { /* noop */ }
            }
            const handledType = resolveHandledEventType(response.type);
            if (Object.prototype.hasOwnProperty.call(handlers, handledType)) {
                // The discriminator and payload come from the same frame. Keep the
                // dynamic lookup here, after checking the concrete handler table.
                (handlers[handledType as HandledEvent] as WsEventHandler)(response, _thisSocket);
            }
        } catch (parseError) {
            console.error(window.t('console.messageProcessingFailed'), parseError);
        }
    };
}
