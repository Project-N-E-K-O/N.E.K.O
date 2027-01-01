import { afterEach, describe, expect, it, vi } from 'vitest';
import { initAppState } from '../foundation/app-state';
import { init as initPlayback } from '../media/app-audio-playback';
import { createAssistantTurn } from './assistant-turn';
import { createSystemTurnHandlers } from './handlers/system-turn';
import { createVoiceAndAudioHandlers } from './handlers/voice-and-audio';
import type { WebSocketServices } from './services';
import type { WebSocketHost } from './types';

const requestId = 'icebreaker-tts-test';
const speechId = 'tts-fixture';
const sid = 'icebreaker-yui15-14-default-' + 'a'.repeat(32);

function setup() {
    vi.useFakeTimers();
    vi.stubGlobal('localStorage', { getItem: () => null, setItem: vi.fn() });
    vi.stubGlobal('BroadcastChannel', undefined);
    vi.stubGlobal('document', { getElementById: () => null, querySelector: () => null });
    vi.stubGlobal('resetOggOpusDecoder', async () => {});
    const win = Object.assign(new EventTarget(), {
        t: (key: string) => key, location: { pathname: '/' },
        setTimeout, clearTimeout, setInterval, clearInterval,
    }) as unknown as WebSocketHost;
    vi.stubGlobal('window', win);
    initAppState();
    const S = win.appState;
    const player = S.audioPlayerContext = {
        currentTime: 1, state: 'running', destination: {}, sampleRate: 48000,
        createBuffer: (_channels: number, length: number, rate: number) => ({
            copyToChannel: vi.fn(), duration: length / rate,
        }),
        createAnalyser: () => ({ connect: vi.fn(), disconnect: vi.fn(), getByteTimeDomainData: vi.fn() }),
        createStereoPanner: () => ({ pan: { value: 0 }, connect: vi.fn() }),
        createGain: () => ({ gain: { value: 1 }, connect: vi.fn(), disconnect: vi.fn() }),
        createBufferSource: () => ({ connect: vi.fn(), disconnect: vi.fn(), stop: vi.fn(), start: vi.fn() }),
    };
    const env = { window: win, S, C: win.appConst, mod: {} };
    const services = { ...env, assistant: createAssistantTurn(env), voice: {}, controls: {} } as unknown as WebSocketServices;
    const voice = createVoiceAndAudioHandlers(services);
    const system = createSystemTurnHandlers(services);
    initPlayback();
    const playback = win.appAudioPlayback;
    const receipts: { speechId: string; active: boolean; ended: boolean; reason: string }[] = [];
    const turnEvents = vi.fn();
    win.addEventListener('neko-speech-playback-state', (event: CustomEvent) => receipts.push(event.detail));
    win.addEventListener('neko-assistant-turn-start', turnEvents);
    win.addEventListener('neko-assistant-turn-end', turnEvents);
    function begin() {
        voice.user_activity({ type: 'user_activity', interrupted_speech_id: 'old', icebreaker_request_id: requestId });
        const kind = 'new_user_icebreaker';
        system.system({
            type: 'system', data: 'turn end', request_id: requestId,
            meta: { kind, source: kind, session_id: sid, mirror: { kind, session_id: sid,
                event: { kind: 'icebreaker-line', source: kind } } },
        });
    }
    function chunk(id = speechId) {
        voice.audio_chunk({ type: 'audio_chunk', speech_id: id });
        playback.enqueueIncomingAudioBlob(new Blob([new Int16Array(2400)]));
    }
    function done(id = speechId) {
        voice.audio_done({ type: 'audio_done', speech_id: id });
    }
    async function drain() {
        // The player checks for decoded tails every 25 ms.
        await vi.advanceTimersByTimeAsync(30);
        expect(S.scheduledSources).toHaveLength(1);
        const src = S.scheduledSources[0];
        expect(src.start).toHaveBeenCalledOnce();
        player.currentTime = src._nekoScheduledEndAudioTime;
        src.onended();
        expect(S.scheduledSources).toHaveLength(0);
    }
    const ended = () => receipts.filter(r => r.speechId === speechId && r.ended && !r.active);
    return { win, S, playback, begin, chunk, done, drain, ended, turnEvents, receipts };
}

afterEach(() => {
    vi.clearAllTimers();
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe('icebreaker mirror speech without a text turn', () => {
    it.each(['before', 'header', 'closed', 'drained'])('completes once with HTTP at %s', async order => {
        const c = setup();
        const confirm = c.playback.expectIcebreakerSpeech(new AbortController().signal, requestId);
        if (order === 'before') confirm(speechId);
        c.begin();
        c.chunk();
        if (order === 'header') confirm(speechId);
        c.done();
        await vi.advanceTimersByTimeAsync(10);
        if (order === 'closed') confirm(speechId);
        expect(c.ended()).toHaveLength(0);
        await c.drain();
        if (order === 'drained') {
            expect(c.ended()).toHaveLength(0);
            confirm(speechId);
        }
        expect(c.ended()).toMatchObject([{ reason: 'speech_end' }]);
        expect(c.S.isPlaying).toBe(false);
        expect(c.S.assistantAudioTurnBySpeechId[speechId]).toBeUndefined();
        expect(c.S.assistantAudioStreamClosedTurnId).toBeNull();
        // A duplicate /speak receipt or audio_done cannot emit a second end.
        confirm(speechId);
        c.done();
        await vi.advanceTimersByTimeAsync(12000);
        expect(c.turnEvents).not.toHaveBeenCalled();
        expect(c.ended()).toHaveLength(1);
    });

    it('does not mistake a long gap for the end of a multi-packet speech', async () => {
        const c = setup();
        c.playback.expectIcebreakerSpeech(new AbortController().signal, requestId)(speechId);
        c.begin();
        c.chunk();
        await c.drain();
        await vi.advanceTimersByTimeAsync(1100);
        expect(c.ended()).toHaveLength(0);
        c.chunk();
        c.done();
        await c.drain();
        expect(c.ended()).toMatchObject([{ reason: 'speech_end' }]);
    });

    it('waits for a real stream closure and the decoder tail after the first PCM finishes', async () => {
        const c = setup();
        let resolveTail!: (result: object) => void;
        vi.stubGlobal('flushOggOpusDecoder', () => new Promise<object>(resolve => { resolveTail = resolve; }));
        c.playback.expectIcebreakerSpeech(new AbortController().signal, requestId)(speechId);
        c.begin();
        c.chunk();
        c.done();
        await c.drain();
        expect(c.ended()).toHaveLength(0);
        resolveTail({ float32Data: new Float32Array(600), sampleRate: 24000 });
        await c.drain();
        expect(c.ended()).toMatchObject([{ reason: 'speech_end' }]);
    });

    it('does not open an audio stream on the HTTP acknowledgement alone', async () => {
        const c = setup();
        c.begin();
        c.playback.expectIcebreakerSpeech(new AbortController().signal, requestId)(speechId);
        c.done();
        await vi.advanceTimersByTimeAsync(12000);
        expect(c.S.assistantTurnCompletedId).toBeNull();
        expect(c.S.assistantAudioTurnBySpeechId[speechId]).toBeUndefined();
        expect(c.ended()).toHaveLength(0);
    });

    it.each(['no-expectation', 'stale', 'muted', 'wrong-id', 'socket', 'character', 'turn', 'superseded', 'aborted'])(
        'does not give an unrelated or invalid stream a synthetic text end (%s)', async reason => {
            const c = setup();
            const controller = new AbortController();
            const confirm = reason === 'no-expectation' ? undefined
                : c.playback.expectIcebreakerSpeech(controller.signal, requestId);
            c.begin();
            if (reason === 'turn') c.S.assistantTurnId = 'ordinary';
            if (reason === 'superseded') c.playback.expectIcebreakerSpeech(new AbortController().signal, 'next');
            if (reason === 'stale') controller.abort();
            c.chunk();
            c.done();
            if (reason === 'socket') c.S.socket = {};
            if (reason === 'character') c.S.lanlan_name = 'new';
            confirm?.(reason === 'muted' ? null : reason === 'wrong-id' ? 'other' : speechId);
            if (reason === 'aborted') controller.abort();
            await c.drain();
            await vi.advanceTimersByTimeAsync(12000);
            expect(c.ended()).toHaveLength(0);
            expect(c.S.assistantTurnCompletedId).toBeNull();
            if (reason === 'turn') expect(c.S.assistantAudioTurnBySpeechId[speechId]).toBe('ordinary');
        });

    it.each(['abort', 'wrong-id', 'muted', 'superseded'])('retires only the provisional mapping on %s', async reason => {
        const c = setup();
        const controller = new AbortController();
        const confirm = c.playback.expectIcebreakerSpeech(controller.signal, requestId);
        c.begin();
        c.S.assistantAudioTurnBySpeechId.other = 'unrelated';
        c.chunk();
        c.done();
        await c.drain();
        expect(c.S.assistantAudioTurnBySpeechId[speechId]).toBe(speechId);
        if (reason === 'abort') controller.abort();
        if (reason === 'wrong-id') confirm('wrong');
        if (reason === 'muted') confirm(null);
        if (reason === 'superseded') c.playback.expectIcebreakerSpeech(new AbortController().signal, 'next');
        confirm(speechId);
        expect(c.S.assistantAudioTurnBySpeechId).toEqual({ other: 'unrelated' });
        expect(c.S.assistantAudioStreamClosedTurnId).toBeNull();
        expect(c.S.assistantTurnCompletedId).toBeNull();
        expect(c.ended()).toHaveLength(0);
    });

    it('can authenticate while a previous turn still awaits the matching WS handoff', async () => {
        const c = setup();
        c.S.assistantTurnId = 'prior';
        c.S.assistantSpeechActiveTurnId = 'prior';
        c.playback.expectIcebreakerSpeech(new AbortController().signal, requestId)(speechId);
        c.begin();
        c.chunk();
        c.done();
        await c.drain();
        expect(c.ended()).toMatchObject([{ reason: 'speech_end' }]);
    });

    it.each(['turn', 'cancel', 'socket', 'character', 'epoch', 'aborted'])(
        'cannot publish a normal end after %s changes with audio scheduled', async reason => {
            const c = setup();
            const controller = new AbortController();
            c.playback.expectIcebreakerSpeech(controller.signal, requestId)(speechId);
            c.begin();
            c.chunk();
            c.done();
            await vi.advanceTimersByTimeAsync(10);
            if (reason === 'socket') c.S.socket = {};
            if (reason === 'character') c.S.lanlan_name = 'changed';
            if (reason === 'turn') c.win.dispatchEvent(new CustomEvent('neko-assistant-turn-start'));
            if (reason === 'cancel') c.win.dispatchEvent(new CustomEvent('neko-assistant-speech-cancel'));
            if (reason === 'epoch') c.S.incomingAudioEpoch++;
            if (reason === 'aborted') controller.abort();
            await c.drain();
            expect(c.ended().filter(r => r.reason === 'speech_end')).toHaveLength(0);
        });

    it('keeps real turn handling when speech is unrelated', async () => {
        const c = setup();
        c.begin();
        c.S.assistantTurnId = 'existing';
        c.chunk();
        c.done();
        c.win.dispatchEvent(new CustomEvent('neko-assistant-turn-end', { detail: { turnId: 'existing' } }));
        await c.drain();
        expect(c.ended()).toMatchObject([{ reason: 'speech_end', turnId: 'existing' }]);
    });
});
