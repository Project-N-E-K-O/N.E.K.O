/**
 * frontend/app-shell/src/interpage/composer-voice-sync.ts
 * Voice chat composer visibility sync, goodbye composer state sync, cat local
 * text submission relay, and voice-config switching coordination.
 *
 * Strictly zero top-level side effects.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import type { InterpageRuntime } from './bootstrap-resources-and-model-reload';

const VOICE_CONFIG_SWITCH_STALE_MS = 45000;
const VOICE_CHAT_COMPOSER_PENDING_STALE_MS = 30000;
const GOODBYE_CHAT_COMPOSER_PENDING_STALE_MS = 30000;

interface VoiceConfigSwitchOp {
    lanlanName: string;
    startedAt: number;
    updatedAt: number;
}

export function initComposerVoiceSync(rt: InterpageRuntime): void {
    const _voiceConfigSwitchOps: Record<string, VoiceConfigSwitchOp> = {};
    let _voiceConfigSwitchWaiters: Array<() => void> = [];
    const _pendingVoiceChatComposerHiddenByCharacter: Record<string, Record<string, any>> = {};
    const _pendingGoodbyeChatComposerHiddenByCharacter: Record<string, Record<string, any>> = {};
    let _lastGoodbyeChatComposerHiddenStateTimestamp = 0;

    function getCurrentCharacterName(): string {
        try {
            if (window.appState && typeof window.appState.lanlan_name === 'string' && window.appState.lanlan_name) {
                return window.appState.lanlan_name;
            }
        } catch (_) {}
        return (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
    }

    // Several browser tabs are separate terminals (app-terminal-control.js):
    // one tab's voice / goodbye composer state must not hide another's.
    function stampTerminalPage<T extends Record<string, any>>(payload: T): T {
        const control = window.nekoTerminalControl;
        if (control && typeof control.stampPage === 'function') control.stampPage(payload);
        return payload;
    }

    function isFromOtherTerminal(data: Record<string, any>): boolean {
        const control = window.nekoTerminalControl;
        return !!(
            control
            && typeof control.fromOtherTerminal === 'function'
            && control.fromOtherTerminal(data)
        );
    }

    function isVoiceChatDesktopLayout(): boolean {
        return !(window.appUtils && typeof window.appUtils.isMobile === 'function' && window.appUtils.isMobile());
    }

    function shouldKeepVoiceComposerHidden(): boolean {
        return isVoiceChatDesktopLayout() && !!(
            (rt.S && (rt.S.isRecording || rt.S.voiceChatActive || rt.S.voiceStartPending))
            || window.isMicStarting
        );
    }

    function applyVoiceChatComposerHidden(hidden: unknown): void {
        const isHidden = !!hidden;
        if (window.reactChatWindowHost && typeof window.reactChatWindowHost.setComposerHidden === 'function') {
            window.reactChatWindowHost.setComposerHidden(isHidden);
        }
        const textInputArea = document.getElementById('text-input-area');
        if (textInputArea) {
            if (isHidden) {
                textInputArea.classList.add('hidden');
            } else {
                textInputArea.classList.remove('hidden');
            }
        }
    }

    function getVoiceChatComposerHiddenElectronBridge(): { send: (payload: Record<string, any>) => void } | null {
        const bridge = window.nekoElectronVoiceChatComposerHidden;
        return bridge && typeof bridge.send === 'function'
            ? (bridge as { send: (payload: Record<string, any>) => void })
            : null;
    }

    function postVoiceChatComposerHiddenElectron(payload?: Record<string, any>): boolean {
        const bridge = getVoiceChatComposerHiddenElectronBridge();
        if (!bridge) return false;
        try {
            bridge.send(payload || {});
            return true;
        } catch (err) {
            console.warn('[VoiceChat] Electron composer hidden bridge failed:', err);
            return false;
        }
    }

    function postVoiceChatComposerHiddenPayload(payload: Record<string, any>): boolean {
        stampTerminalPage(payload);
        const posted = rt.postInterpageMessage(payload);
        const electronPosted = postVoiceChatComposerHiddenElectron(payload);
        return posted || electronPosted;
    }

    function requestVoiceChatComposerHiddenState(): boolean {
        const characterName = getCurrentCharacterName();
        if (!characterName) return false;
        return postVoiceChatComposerHiddenPayload({
            action: 'request_voice_chat_active',
            lanlan_name: characterName,
            timestamp: Date.now()
        });
    }

    function getVoiceChatComposerHiddenMessageTimestamp(data: Record<string, any> | null | undefined): number {
        const timestamp = Number(data && data.timestamp);
        return Number.isFinite(timestamp) ? timestamp : Date.now();
    }

    function prunePendingVoiceChatComposerHiddenMessages(now?: number): void {
        const effectiveNow = now || Date.now();
        Object.keys(_pendingVoiceChatComposerHiddenByCharacter).forEach(function (characterName) {
            const data = _pendingVoiceChatComposerHiddenByCharacter[characterName];
            if (!data || effectiveNow - getVoiceChatComposerHiddenMessageTimestamp(data) > VOICE_CHAT_COMPOSER_PENDING_STALE_MS) {
                delete _pendingVoiceChatComposerHiddenByCharacter[characterName];
            }
        });
    }

    function rememberPendingVoiceChatComposerHiddenMessage(data: Record<string, any> | null | undefined): boolean {
        if (!data || !data.lanlan_name) return false;
        const characterName = String(data.lanlan_name);
        const timestamp = getVoiceChatComposerHiddenMessageTimestamp(data);
        prunePendingVoiceChatComposerHiddenMessages(timestamp);
        const previous = _pendingVoiceChatComposerHiddenByCharacter[characterName];
        if (!previous || timestamp >= getVoiceChatComposerHiddenMessageTimestamp(previous)) {
            _pendingVoiceChatComposerHiddenByCharacter[characterName] = Object.assign({}, data, {
                timestamp: timestamp
            });
        }
        return true;
    }

    function applyVoiceComposerHiddenFromActive(active: unknown): boolean {
        const requestedHidden = !!active;
        if (rt.S) {
            rt.S.voiceChatActive = requestedHidden;
        }
        const effectiveHidden = requestedHidden || (!requestedHidden && shouldKeepVoiceComposerHidden());
        if (rt.S) {
            rt.S.voiceChatActive = effectiveHidden;
        }
        applyVoiceChatComposerHidden(effectiveHidden);
        return effectiveHidden;
    }

    function isVoiceChatComposerHiddenMessageForCurrentCharacter(data: Record<string, any> | null | undefined): boolean {
        if (!data || !data.lanlan_name) return true;
        const currentName = getCurrentCharacterName();
        return !!currentName && data.lanlan_name === currentName;
    }

    function handleVoiceChatComposerHiddenMessage(data: Record<string, any> | null | undefined): boolean {
        if (
            data
            && (data.action === 'request_voice_chat_active' || data.action === 'voice_chat_active')
            && isFromOtherTerminal(data)
        ) {
            return true;
        }
        if (data && data.action === 'request_voice_chat_active') {
            // Only the main page owns the current voice state. Chat mirrors can
            // be newly created or hidden with an outdated local snapshot.
            if (
                !rt.isStandaloneChatPage()
                && data.lanlan_name
                && isVoiceChatComposerHiddenMessageForCurrentCharacter(data)
            ) {
                syncVoiceChatComposerHidden(shouldKeepVoiceComposerHidden());
            }
            return true;
        }
        if (!data || data.action !== 'voice_chat_active') return false;
        if (data.lanlan_name && !getCurrentCharacterName()) {
            rememberPendingVoiceChatComposerHiddenMessage(data);
            return true;
        }
        if (!isVoiceChatComposerHiddenMessageForCurrentCharacter(data)) return true;
        applyVoiceComposerHiddenFromActive(data.active);
        return true;
    }

    function consumePendingVoiceChatComposerHiddenMessage(characterName?: string): boolean {
        const currentName = characterName || getCurrentCharacterName();
        if (!currentName) return false;
        prunePendingVoiceChatComposerHiddenMessages(Date.now());
        const data = _pendingVoiceChatComposerHiddenByCharacter[currentName];
        if (!data) return false;
        delete _pendingVoiceChatComposerHiddenByCharacter[currentName];
        applyVoiceComposerHiddenFromActive(data.active);
        return true;
    }

    function readGoodbyeChatComposerHidden(): boolean {
        try {
            if (
                typeof window.isNekoGoodbyeModeActive === 'function'
                && window.isNekoGoodbyeModeActive()
            ) {
                return true;
            }
        } catch (_) {}
        if (
            window.__nekoGoodbyeChatComposerHidden
            && typeof window.__nekoGoodbyeChatComposerHidden === 'object'
            && window.__nekoGoodbyeChatComposerHidden.hidden === true
        ) {
            return true;
        }
        return !!(
            (window.live2dManager && window.live2dManager._goodbyeClicked)
            || (window.vrmManager && window.vrmManager._goodbyeClicked)
            || (window.mmdManager && window.mmdManager._goodbyeClicked)
            || (window.__nekoGoodbyeSilentState && window.__nekoGoodbyeSilentState.active === true)
        );
    }

    function normalizeCatLocalChatSnapshot(data?: Record<string, any>) {
        const source = data && typeof data === 'object' ? data : {};
        return {
            active: source.cat_active === true,
            tier: typeof source.cat_tier === 'string' ? source.cat_tier : 'none',
            enteredAt: Number.isFinite(Number(source.cat_entered_at)) ? Number(source.cat_entered_at) : 0,
            items: Array.isArray(source.cat_items) ? source.cat_items : [],
            updatedAt: Number.isFinite(Number(source.timestamp)) ? Number(source.timestamp) : 0
        };
    }

    function readCatLocalChatSnapshot() {
        const manager = window.nekoCatLocalChatManager;
        if (manager && typeof manager.getSnapshot === 'function') {
            try {
                return manager.getSnapshot();
            } catch (_) {}
        }
        return { active: false, tier: 'none', enteredAt: 0, items: [] };
    }

    function applyGoodbyeChatComposerHidden(
        hidden: unknown,
        reason?: string,
        payload?: Record<string, any>,
    ): void {
        const isHidden = !!hidden;
        const detail = {
            hidden: isHidden,
            reason: reason || (isHidden ? 'goodbye' : 'return'),
            timestamp: Date.now()
        };
        window.__nekoGoodbyeChatComposerHidden = detail;
        if (window.reactChatWindowHost && typeof window.reactChatWindowHost.setGoodbyeComposerHidden === 'function') {
            window.reactChatWindowHost.setGoodbyeComposerHidden(isHidden, detail.reason);
        } else {
            try {
                window.dispatchEvent(new CustomEvent('react-chat-window:set-goodbye-composer-hidden', {
                    detail: detail
                }));
            } catch (_) {}
        }
        const catSnapshot = normalizeCatLocalChatSnapshot(payload);
        window.__nekoCatLocalChatState = catSnapshot;
        try {
            window.dispatchEvent(new CustomEvent('neko:cat-local-chat-state', {
                detail: catSnapshot
            }));
        } catch (_) {}
    }

    function getGoodbyeChatComposerHiddenElectronBridge(): { send: (payload: Record<string, any>) => void } | null {
        const bridge = window.nekoElectronGoodbyeChatComposerHidden;
        return bridge && typeof bridge.send === 'function'
            ? (bridge as { send: (payload: Record<string, any>) => void })
            : null;
    }

    function postGoodbyeChatComposerHiddenElectron(payload?: Record<string, any>): boolean {
        const bridge = getGoodbyeChatComposerHiddenElectronBridge();
        if (!bridge) return false;
        try {
            bridge.send(payload || {});
            return true;
        } catch (err) {
            console.warn('[Goodbye] Electron composer hidden bridge failed:', err);
            return false;
        }
    }

    function postGoodbyeChatComposerHiddenPayload(payload: Record<string, any>): void {
        stampTerminalPage(payload);
        if (rt.nekoBroadcastChannel) {
            rt.nekoBroadcastChannel.postMessage(payload);
        }
        postGoodbyeChatComposerHiddenElectron(payload);
    }

    function requestGoodbyeChatComposerHiddenState(reason?: string): boolean {
        const characterName = getCurrentCharacterName();
        if (!characterName) return false;
        postGoodbyeChatComposerHiddenPayload({
            action: 'request_goodbye_chat_composer_hidden',
            reason: reason || 'request-goodbye-chat-composer-hidden',
            lanlan_name: characterName,
            timestamp: Date.now()
        });
        return true;
    }

    function isGoodbyeChatComposerHiddenMessageForCurrentCharacter(data: Record<string, any> | null | undefined): boolean {
        if (!data || !data.lanlan_name) return false;
        const currentName = getCurrentCharacterName();
        return !!currentName && data.lanlan_name === currentName;
    }

    function rememberPendingGoodbyeChatComposerHiddenMessage(data: Record<string, any> | null | undefined): boolean {
        if (!data || !data.lanlan_name) return false;
        const characterName = String(data.lanlan_name);
        let timestamp = Number(data.timestamp);
        if (!Number.isFinite(timestamp)) timestamp = Date.now();
        Object.keys(_pendingGoodbyeChatComposerHiddenByCharacter).forEach(function (name) {
            const pending = _pendingGoodbyeChatComposerHiddenByCharacter[name];
            const pendingTimestamp = Number(pending && pending.timestamp);
            if (
                !Number.isFinite(pendingTimestamp)
                || timestamp - pendingTimestamp > GOODBYE_CHAT_COMPOSER_PENDING_STALE_MS
            ) {
                delete _pendingGoodbyeChatComposerHiddenByCharacter[name];
            }
        });
        const previous = _pendingGoodbyeChatComposerHiddenByCharacter[characterName];
        if (!previous || timestamp >= Number(previous.timestamp || 0)) {
            _pendingGoodbyeChatComposerHiddenByCharacter[characterName] = Object.assign({}, data, {
                timestamp: timestamp
            });
        }
        return true;
    }

    function consumePendingGoodbyeChatComposerHiddenMessage(characterName?: string): boolean {
        const currentName = characterName || getCurrentCharacterName();
        if (!currentName) return false;
        const data = _pendingGoodbyeChatComposerHiddenByCharacter[currentName];
        if (!data) return false;
        delete _pendingGoodbyeChatComposerHiddenByCharacter[currentName];
        const timestamp = Number(data.timestamp);
        if (
            Number.isFinite(timestamp)
            && Date.now() - timestamp > GOODBYE_CHAT_COMPOSER_PENDING_STALE_MS
        ) {
            return false;
        }
        applyGoodbyeChatComposerHidden(!!data.hidden, data.reason || 'config-injected', data);
        return true;
    }

    function handleGoodbyeChatComposerHiddenMessage(
        data: Record<string, any> | null | undefined,
        via?: string,
    ): boolean {
        if (!data || !data.action) return false;
        if (
            (
                data.action === 'goodbye_chat_composer_hidden'
                || data.action === 'request_goodbye_chat_composer_hidden'
                || data.action === 'cat_local_text_submit'
            )
            && isFromOtherTerminal(data)
        ) {
            return true;
        }
        if (data.action === 'goodbye_chat_composer_hidden') {
            if (data.lanlan_name && !getCurrentCharacterName()) {
                rememberPendingGoodbyeChatComposerHiddenMessage(data);
                return true;
            }
            if (!isGoodbyeChatComposerHiddenMessageForCurrentCharacter(data)) return true;
            applyGoodbyeChatComposerHidden(!!data.hidden, data.reason || via || 'broadcast', data);
            return true;
        }
        if (data.action === 'request_goodbye_chat_composer_hidden') {
            if (rt.isStandaloneChatPage()) return true;
            if (!isGoodbyeChatComposerHiddenMessageForCurrentCharacter(data)) return true;
            postGoodbyeChatComposerHiddenState(undefined, 'request-goodbye-chat-composer-hidden');
            return true;
        }
        if (data.action === 'cat_local_text_submit') {
            if (rt.isStandaloneChatPage()) return true;
            if (!isGoodbyeChatComposerHiddenMessageForCurrentCharacter(data)) return true;
            try {
                window.dispatchEvent(new CustomEvent('neko:cat-local-chat-submit-request', {
                    detail: {
                        text: typeof data.text === 'string' ? data.text : '',
                        requestId: typeof data.request_id === 'string' ? data.request_id : '',
                        enteredAt: Number(data.cat_entered_at)
                    }
                }));
            } catch (_) {}
            return true;
        }
        return false;
    }

    function postCatLocalTextSubmit(payload?: Record<string, any>): boolean {
        const detail = payload && typeof payload === 'object' ? payload : {};
        const text = typeof detail.text === 'string' ? detail.text.trim() : '';
        const requestId = typeof detail.requestId === 'string' ? detail.requestId.trim() : '';
        const characterName = getCurrentCharacterName();
        if (!text || !requestId || !characterName) return false;
        const message = {
            action: 'cat_local_text_submit',
            text: text,
            request_id: requestId,
            cat_entered_at: Number(detail.enteredAt) || 0,
            lanlan_name: characterName,
            timestamp: Date.now()
        };
        if (!rt.isStandaloneChatPage()) {
            try {
                window.dispatchEvent(new CustomEvent('neko:cat-local-chat-submit-request', {
                    detail: {
                        text: text,
                        requestId: requestId,
                        enteredAt: message.cat_entered_at
                    }
                }));
                return true;
            } catch (_) {
                return false;
            }
        }
        postGoodbyeChatComposerHiddenPayload(message);
        return true;
    }

    function postGoodbyeChatComposerHiddenState(hidden?: boolean, reason?: string): void {
        const characterName = getCurrentCharacterName();
        const nextHidden = hidden === undefined ? readGoodbyeChatComposerHidden() : !!hidden;
        const nextReason = reason || (nextHidden ? 'goodbye' : 'return');
        const catSnapshot = readCatLocalChatSnapshot();
        const stateTimestamp = Math.max(
            Date.now(),
            _lastGoodbyeChatComposerHiddenStateTimestamp + 1
        );
        _lastGoodbyeChatComposerHiddenStateTimestamp = stateTimestamp;
        const statePayload = {
            action: 'goodbye_chat_composer_hidden',
            hidden: nextHidden,
            reason: nextReason,
            lanlan_name: characterName,
            cat_active: catSnapshot.active === true,
            cat_tier: catSnapshot.active === true ? (catSnapshot.tier || 'none') : 'none',
            cat_entered_at: catSnapshot.active === true ? Number(catSnapshot.enteredAt) || 0 : 0,
            cat_items: catSnapshot.active === true && Array.isArray(catSnapshot.items) ? catSnapshot.items : [],
            timestamp: stateTimestamp
        };
        applyGoodbyeChatComposerHidden(nextHidden, nextReason, statePayload);
        if (!characterName) return;
        postGoodbyeChatComposerHiddenPayload(statePayload);
    }

    function pruneVoiceConfigSwitchOps(now?: number): void {
        const effectiveNow = now || Date.now();
        Object.keys(_voiceConfigSwitchOps).forEach(function (opId) {
            const op = _voiceConfigSwitchOps[opId];
            if (!op || effectiveNow - (op.updatedAt || op.startedAt || 0) > VOICE_CONFIG_SWITCH_STALE_MS) {
                delete _voiceConfigSwitchOps[opId];
            }
        });
    }

    function isVoiceConfigSwitching(): boolean {
        pruneVoiceConfigSwitchOps(Date.now());
        return Object.keys(_voiceConfigSwitchOps).length > 0;
    }

    function notifyVoiceConfigSwitchWaiters(): void {
        _voiceConfigSwitchWaiters.slice().forEach(function (waiter) {
            try { waiter(); } catch (_) { /* 等待器异常不影响状态同步 */ }
        });
    }

    function isVoiceConfigMessageForCurrentCharacter(data: Record<string, any>): boolean {
        const currentName = getCurrentCharacterName();
        // 没带 lanlan_name 的广播视为通用通知，所有窗口都接受。
        // 带了 lanlan_name 但本窗口 config 还没注入（currentName 空）时拒绝：
        // 否则别的角色的 op 会被存入 _voiceConfigSwitchOps，配好后又收不到对应的
        // active=false（被 lanlan_name mismatch 滤掉），导致 waitForVoiceConfigSwitchReady
        // 在最长 30s 超时前一直阻塞，触发误报的"音色切换超时"。
        if (!data.lanlan_name) return true;
        return !!currentName && data.lanlan_name === currentName;
    }

    function handleVoiceConfigSwitchingMessage(data: Record<string, any> | null | undefined): void {
        if (!data || !isVoiceConfigMessageForCurrentCharacter(data)) return;
        const now = Date.now();
        const opId = String(data.op_id || data.operation_id || data.lanlan_name || 'voice_config_switch');
        const active = !!data.active;

        if (active) {
            pruneVoiceConfigSwitchOps(now);
            _voiceConfigSwitchOps[opId] = {
                lanlanName: data.lanlan_name || '',
                startedAt: _voiceConfigSwitchOps[opId]?.startedAt || now,
                updatedAt: now
            };
        } else if (data.op_id || data.operation_id) {
            delete _voiceConfigSwitchOps[opId];
        } else {
            Object.keys(_voiceConfigSwitchOps).forEach(function (knownOpId) {
                const op = _voiceConfigSwitchOps[knownOpId];
                if (!data.lanlan_name || !op || !op.lanlanName || op.lanlanName === data.lanlan_name) {
                    delete _voiceConfigSwitchOps[knownOpId];
                }
            });
        }

        notifyVoiceConfigSwitchWaiters();
        window.dispatchEvent(new CustomEvent('neko:voice-config-switching-changed', {
            detail: { active: isVoiceConfigSwitching(), lanlan_name: data.lanlan_name || '' }
        }));
    }

    function waitForVoiceConfigSwitchReady(options?: {
        timeoutMs?: number;
        stableMs?: number;
        onWaiting?: () => void;
    }): Promise<{ timedOut: boolean }> {
        const opts = options || {};
        const timeoutMs = Number.isFinite(opts.timeoutMs) ? Math.max(0, opts.timeoutMs as number) : 30000;
        const stableMs = Number.isFinite(opts.stableMs) ? Math.max(0, opts.stableMs as number) : 0;
        const onWaiting = typeof opts.onWaiting === 'function' ? opts.onWaiting : null;
        let waitingNotified = false;

        return new Promise(function (resolve) {
            let done = false;
            let stableTimer: ReturnType<typeof setTimeout> | null = null;
            let timeoutTimer: ReturnType<typeof setTimeout> | null = null;

            function cleanup() {
                done = true;
                if (stableTimer) clearTimeout(stableTimer);
                if (timeoutTimer) clearTimeout(timeoutTimer);
                stableTimer = null;
                timeoutTimer = null;
                _voiceConfigSwitchWaiters = _voiceConfigSwitchWaiters.filter(function (waiter) {
                    return waiter !== evaluate;
                });
            }

            function resolveReady(timedOut: boolean) {
                cleanup();
                resolve({ timedOut: !!timedOut });
            }

            function notifyWaitingOnce() {
                if (!waitingNotified && onWaiting) {
                    waitingNotified = true;
                    try { onWaiting(); } catch (_) { /* 提示失败不影响启动等待 */ }
                }
            }

            function evaluate() {
                if (done) return;
                if (stableTimer) {
                    clearTimeout(stableTimer);
                    stableTimer = null;
                }
                if (isVoiceConfigSwitching()) {
                    notifyWaitingOnce();
                    return;
                }
                if (stableMs <= 0) {
                    resolveReady(false);
                    return;
                }
                stableTimer = setTimeout(function () {
                    stableTimer = null;
                    if (isVoiceConfigSwitching()) {
                        notifyWaitingOnce();
                        return;
                    }
                    resolveReady(false);
                }, stableMs);
            }

            _voiceConfigSwitchWaiters.push(evaluate);
            if (timeoutMs > 0) {
                timeoutTimer = setTimeout(function () {
                    resolveReady(true);
                }, timeoutMs);
            }
            evaluate();
        });
    }

    /**
     * 同步本地聊天输入栏状态，并广播给其它窗口。
     * app-buttons.js / app-audio-capture.js 会在语音开始和结束时调用。
     */
    function syncVoiceChatComposerHidden(hidden: boolean): void {
        const effectiveHidden = applyVoiceComposerHiddenFromActive(hidden);
        // 同步给其它页面（chat.html ↔ index.html）
        postVoiceChatComposerHiddenPayload({
            action: 'voice_chat_active',
            active: effectiveHidden,
            lanlan_name: getCurrentCharacterName(),
            timestamp: Date.now()
        });
    }

    rt.getCurrentCharacterName = getCurrentCharacterName;
    rt.shouldKeepVoiceComposerHidden = shouldKeepVoiceComposerHidden;
    rt.getVoiceChatComposerHiddenElectronBridge = getVoiceChatComposerHiddenElectronBridge;
    rt.postVoiceChatComposerHiddenElectron = postVoiceChatComposerHiddenElectron;
    rt.requestVoiceChatComposerHiddenState = requestVoiceChatComposerHiddenState;
    rt.applyVoiceComposerHiddenFromActive = applyVoiceComposerHiddenFromActive;
    rt.handleVoiceChatComposerHiddenMessage = handleVoiceChatComposerHiddenMessage;
    rt.consumePendingVoiceChatComposerHiddenMessage = consumePendingVoiceChatComposerHiddenMessage;
    rt.applyGoodbyeChatComposerHidden = applyGoodbyeChatComposerHidden;
    rt.getGoodbyeChatComposerHiddenElectronBridge = getGoodbyeChatComposerHiddenElectronBridge;
    rt.postGoodbyeChatComposerHiddenElectron = postGoodbyeChatComposerHiddenElectron;
    rt.requestGoodbyeChatComposerHiddenState = requestGoodbyeChatComposerHiddenState;
    rt.consumePendingGoodbyeChatComposerHiddenMessage = consumePendingGoodbyeChatComposerHiddenMessage;
    rt.handleGoodbyeChatComposerHiddenMessage = handleGoodbyeChatComposerHiddenMessage;
    rt.postCatLocalTextSubmit = postCatLocalTextSubmit;
    rt.postGoodbyeChatComposerHiddenState = postGoodbyeChatComposerHiddenState;
    rt.isVoiceConfigSwitching = isVoiceConfigSwitching;
    rt.handleVoiceConfigSwitchingMessage = handleVoiceConfigSwitchingMessage;
    rt.waitForVoiceConfigSwitchReady = waitForVoiceConfigSwitchReady;
    rt.syncVoiceChatComposerHidden = syncVoiceChatComposerHidden;
}
