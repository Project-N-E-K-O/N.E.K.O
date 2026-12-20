import type { ProactiveWindow } from '../features/proactive-types';

export interface ActionTicket {
    current(): boolean;
    allowed(): boolean;
}

export interface ActionControl {
    capture(kind: 'music' | 'ambient'): ActionTicket;
    input(): void;
    invalidate(): void;
    receive(role: unknown, quiet: unknown): void;
}

declare global {
    interface Window {
        nekoActions?: ActionControl;
    }
}

// Pet and Chat share the same role-scoped input relay and scheduler. No extra
// channel, polling, storage or transcript. An explicit click needs no ticket.
export function initActionControl(): void {
    if (document.documentElement?.getAttribute?.('data-neko-role-runtime') !== '1') return;
    const host = window as unknown as ProactiveWindow;
    const state = host.appState;
    let generation = 0;
    let inputUntil = 0;
    let quietRole: string | undefined;

    function invalidate() {
        generation++;
        host.dispatchEvent(new CustomEvent('neko:action-invalidated'));
    }

    function role() {
        return host.lanlan_config?.lanlan_name;
    }

    function capture(kind: 'music' | 'ambient'): ActionTicket {
        const at = generation;
        const name = role();
        const uid = host.appChatAvatarState?.getIdentity?.()?.uid;
        const socket = state.socket;
        const attempt = state._switchAttemptCounter;
        const current = () => at === generation && !!name && name === role()
            && !state.isSwitchingCatgirl && attempt === state._switchAttemptCounter
            && socket === state.socket && (!uid || uid === host.appChatAvatarState?.getIdentity?.()?.uid)
            && (!host.nekoWindowRole?.pinnedName || host.nekoWindowRole.pinnedName === name);
        return {
            current,
            allowed() {
                if (!current() || name === quietRole || Date.now() < inputUntil
                    || host.nekoTerminalControl?.blocksProactive?.() || !state.proactiveChatEnabled
                    || host.isProactiveChatSuppressed?.() || state.gameRouteActive
                    || host.appProactive?._isUserRecentlySpeaking?.()
                    || host.appProactive?._isAssistantSpeaking?.()) return false;
                // A visible card can run in Chat while Pet owns proactive planning.
                // Its own pending playback must not cancel that dispatch.
                if (kind === 'music') return !!state.proactiveMusicEnabled;
                return !!host.isProactiveLeader?.() && !state.isProactiveChatRunning
                    && !host.isMusicOccupied?.() && !host.isMusicPlaying?.()
                    && !host.isMusicPending?.() && !host.isRemoteMusicActive?.()
                    && !host.nekoMusicRecommendations?.hasPending?.();
            }
        };
    }

    host.nekoActions = {
        capture,
        invalidate,
        input() {
            inputUntil = Date.now() + 2000;
            invalidate();
        },
        receive(name, quiet) {
            if (typeof name !== 'string' || !name || name !== role() || typeof quiet !== 'boolean') return;
            if ((quietRole === name) === quiet) return;
            quietRole = quiet ? name : undefined;
            invalidate();
        }
    };

    host.addEventListener('chat-avatar-display-updated', event => {
        if ((event as CustomEvent).detail?.reason === 'switch-start') invalidate();
    });
    host.addEventListener('neko-character-switch-settled', invalidate);
    host.addEventListener('neko:websocket-disconnected', invalidate);
    host.addEventListener('pagehide', invalidate);
    host.NekoSettingsStore?.subscribe?.(({ key, value }) => {
        if (value === false && (key === 'proactiveChatEnabled' || key === 'proactiveMusicEnabled')) invalidate();
    });
}
