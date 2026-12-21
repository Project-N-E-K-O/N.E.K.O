/**
 * Estimate mouth movement from streamed reply text while the voice channel is silent.
 * Keep this separate from audio playback state so it doesn't look like audible speech.
 */
import type { AvatarKind } from '@neko/shared-contracts';

type TurnId = string | number | null | undefined;
interface PngTuber { setSpeaking(active: boolean): void }
interface MouthSession {
    type: AvatarKind;
    model: object;
    owner: object;
    turnId: TurnId;
    startedAt: number;
    endAt: number;
    mouthOpen: number;
    epoch: number;
}

declare const window: Window & {
    appState: { incomingAudioEpoch: number; lipSyncActive: boolean; assistantSpeechActiveTurnId?: TurnId };
    appVolume: { voice: { isSilent(): boolean; subscribe(listener: () => void): void } };
    nekoVisitTextMouth?: { isDriving(): boolean };
    LanLan1: {
        live2dModel?: object;
        beginLipSync(owner: object): boolean;
        setMouth(amount: number, owner: object): boolean | void;
        endLipSync(owner: object): void;
    };
    live2dManager?: { hasActiveLipSync(): boolean };
    vrmManager: {
        currentModel?: object;
        animation?: { resetMouthExpressions(): void; updateMouthExpressionMapping(): void };
    };
    mmdManager: { currentModel?: object; expression?: { resetAllLipMorphs(): void } };
    pngtuberManager?: PngTuber;
    appAudioPlayback: { getActiveAvatarModelType(): AvatarKind };
    nekoFramePacing: { requestPacedFrame(tick: () => void): () => void };
    appMutedLipSync: {
        appendText(text: string, turnId?: TurnId, startsSegment?: boolean): void;
        stopForPNGTuber(model: object): void;
        mouthOpenFor(type: AvatarKind, model: object): number | null;
    };
};

export function init(): void {
    'use strict';

    const MS_PER_CHAR = 125;
    const MIN_MOUTH_MS = 220;
    const MAX_PENDING_MS = 12000;
    const MOUTH_PERIOD_MS = 180;
    const FADE_MS = 180;

    let session: MouthSession | null = null;
    let cancelFrame: (() => void) | null = null;

    function realSpeechActive() {
        return window.appState.lipSyncActive || !!window.appState.assistantSpeechActiveTurnId;
    }

    function canDrive() {
        return window.appVolume.voice.isSilent() && !realSpeechActive() &&
            !window.nekoVisitTextMouth?.isDriving();
    }

    function getModel(type: AvatarKind): object | undefined {
        switch (type) {
            case 'live2d': return window.LanLan1?.live2dModel;
            case 'vrm': return window.vrmManager?.currentModel;
            case 'mmd': return window.mmdManager?.currentModel;
            case 'pngtuber': return window.pngtuberManager;
        }
    }

    function isCurrent(current: MouthSession, type: AvatarKind, model: object | undefined) {
        return current.type === type && current.model === model &&
            current.epoch === window.appState.incomingAudioEpoch;
    }

    function stop(audioTookOver = false) {
        if (!session) return;
        const previous = session;
        session = null;
        cancelFrame?.();
        cancelFrame = null;

        const { type, model, owner } = previous;
        if (type === 'live2d') {
            window.LanLan1.endLipSync(owner);
            return;
        }
        if (getModel(type) !== model || audioTookOver) return;
        if (type === 'vrm') window.vrmManager.animation?.resetMouthExpressions();
        if (type === 'mmd') window.mmdManager.expression?.resetAllLipMorphs();
        if (type === 'pngtuber') (model as PngTuber).setSpeaking(false);
    }

    function tick() {
        cancelFrame = null;
        const current = session;
        if (!current) return;
        const now = performance.now();
        const type = window.appAudioPlayback.getActiveAvatarModelType();
        if (!canDrive() || now >= current.endAt || !isCurrent(current, type, getModel(type))) {
            stop(realSpeechActive());
            return;
        }

        const phase = ((now - current.startedAt) % MOUTH_PERIOD_MS) / MOUTH_PERIOD_MS;
        const remaining = current.endAt - now;
        current.mouthOpen = 0.75 * Math.sin(phase * Math.PI) * Math.min(1, remaining / FADE_MS);
        if (current.type === 'live2d' && window.LanLan1.setMouth(current.mouthOpen, current.owner) === false) {
            stop();
            return;
        }

        cancelFrame = window.nekoFramePacing.requestPacedFrame(tick);
    }

    function appendText(text: string, turnId?: TurnId, startsSegment?: boolean) {
        if (session && (startsSegment || session.turnId !== turnId)) stop(realSpeechActive());
        if (!canDrive()) return;

        const count = text.match(/[\p{L}\p{N}]/gu)?.length || 0;
        if (!count) return;
        const type = window.appAudioPlayback.getActiveAvatarModelType();
        const model = getModel(type);
        if (!model) return;

        if (session && !isCurrent(session, type, model)) stop();
        const now = performance.now();
        if (!session) {
            const owner = {};
            if (type === 'live2d') {
                if (window.live2dManager?.hasActiveLipSync() || !window.LanLan1.beginLipSync(owner)) return;
            }
            if (type === 'vrm') window.vrmManager.animation?.updateMouthExpressionMapping();
            if (type === 'pngtuber') (model as PngTuber).setSpeaking(true);

            session = {
                type, model, owner, turnId, startedAt: now, endAt: now, mouthOpen: 0,
                epoch: window.appState.incomingAudioEpoch
            };
        }

        // Accumulate the duration of new characters, with a short minimum for
        // isolated tokens and a cap on how far a burst can extend the animation.
        const endAt = Math.max(now, session.endAt) + count * MS_PER_CHAR;
        session.endAt = Math.min(now + MAX_PENDING_MS, Math.max(now + MIN_MOUTH_MS, endAt));
        if (!cancelFrame) cancelFrame = window.nekoFramePacing.requestPacedFrame(tick);
    }

    window.addEventListener('neko-assistant-speech-start', () => stop(true));
    window.addEventListener('neko-assistant-speech-cancel', (event) => {
        const turnId = (event as CustomEvent<{ turnId?: TurnId }>).detail?.turnId;
        if (!turnId || !session?.turnId || turnId === session.turnId) stop();
    });
    window.addEventListener('neko-assistant-turn-start', (event) => {
        if (session && session.turnId !== (event as CustomEvent<{ turnId?: TurnId }>).detail?.turnId) stop(realSpeechActive());
    });
    window.appVolume.voice.subscribe(() => {
        if (!window.appVolume.voice.isSilent()) stop(realSpeechActive());
    });
    window.addEventListener('pagehide', () => stop());

    window.appMutedLipSync = {
        appendText,
        stopForPNGTuber(model) {
            if (session?.type === 'pngtuber' && session.model === model) stop(realSpeechActive());
        },
        mouthOpenFor(type, model) {
            return session?.type === type && session.model === model ? session.mouthOpen : null;
        }
    };
}
