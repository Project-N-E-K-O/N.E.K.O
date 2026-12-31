import type { CrossWindowBus } from '../foundation/messaging-types';
import type { ChatHostContext } from './context';

type SeatWindow = Pick<Window, 'location' | 'setTimeout' | 'clearTimeout' | 'addEventListener' | 'removeEventListener'> & {
    __NEKO_MULTI_WINDOW__?: boolean;
    nekoCrossWindowBus?: CrossWindowBus;
    newUserIcebreaker?: { getActiveSession(): { sessionId?: string } | null };
    NekoYui15?: { getLine(id: number): { text: string; cues: [number, string][] } | null };
};
type Owner = { sessionId: string; messageId: string; clip: number };
type RangeCue = Owner & { index: number; start: number; end: number; waiting?: boolean };

const action = 'yui15_seat_cue';
const candy = (value: unknown): value is string => typeof value === 'string' &&
    value.startsWith('icebreaker-day1-candy-') && value.length < 192;
const recording = (value: unknown): value is number =>
    typeof value === 'number' && Number.isInteger(value) && value >= 1601 && value <= 1606;

// The pet owns playback. Chat owns the complete message. Only character
// offsets into that recording travel across the bus, never chat text.
export function bindSeatCaptions(host: ChatHostContext, win: SeatWindow = window as SeatWindow) {
    const standalone = /^\/chat(?:_full)?\/?$/.test(win.location.pathname);
    // Match shouldRenderIcebreakerOnLocalChatHost, including single-window Electron.
    const remote = !standalone && win.__NEKO_MULTI_WINDOW__ === true;
    let line: (Owner & { text: string; index: number; previous?: string }) | null = null;
    let timer: number | undefined;

    function end() {
        win.clearTimeout(timer);
        if (!line) return;
        const current = host.getCompactCaption?.();
        const id = line.messageId;
        line = null;
        if (current?.turnId === id && current.segmentId === id + ':yui15-seat') {
            host.setCompactCaption?.(null);
        }
    }
    function arm(event: Event) {
        const message = (event as CustomEvent).detail?.message;
        const meta = message?.icebreaker;
        const clip = meta?.seatClip;
        const text = message?.blocks?.[0]?.text;
        if (remote || !recording(clip) || !candy(meta?.seatSessionId) ||
            meta.source !== 'new_user_icebreaker' || meta.day !== '1' ||
            meta.nodeId !== 'seat-' + clip || meta.voiceKey !== '0-' + clip ||
            message.role !== 'assistant' || typeof message.id !== 'string' ||
            !message.id.startsWith('icebreaker-assistant-') || typeof text !== 'string' || !text ||
            text.length > 2048) return;
        // A rebuilt pet retries the same hiding line with a new route ID.
        // Rebind only before playback. Late repeats must not reset a live cue.
        if (line && message.id === line.messageId &&
            (clip !== 1604 || line.clip !== clip || line.sessionId === meta.seatSessionId || line.index >= 0)) return;
        end();
        line = { sessionId: meta.seatSessionId, messageId: message.id, clip, text, index: -1,
            previous: host.getCompactCaption?.()?.turnId };
        // Playback can wait for the 45 s character-switch watchdog. Expire
        // the pending message separately from an unfinished recording.
        timer = win.setTimeout(end, 60000);
    }
    // A character switch can clear and then restore the old caption while
    // the pet is waiting to start. Rebase only an unplayed recording.
    function refreshPrevious() {
        if (line?.index === -1) line.previous = host.getCompactCaption?.()?.turnId;
    }
    function display(cue: RangeCue) {
        if (!line || cue.sessionId !== line.sessionId || cue.messageId !== line.messageId ||
            cue.clip !== line.clip) return;
        const { index, start, end: limit } = cue;
        if (index === -1) return end();
        if (!Number.isInteger(index) || index < 0 || index < line.index || !Number.isInteger(start) ||
            !Number.isInteger(limit) || start < 0 || limit <= start || limit > line.text.length) return;
        const turnId = line.messageId;
        const segmentId = turnId + ':yui15-seat';
        const current = host.getCompactCaption?.();
        if (line.index < 0 ? current?.turnId !== line.previous :
            current?.turnId !== turnId || current.segmentId !== segmentId) return end();
        if (line.index < 0) {
            win.clearTimeout(timer);
            timer = win.setTimeout(end, 30000);
        }
        // The question stays in the original composer while the player
        // thinks. Reusing its last segment must not restart the reveal.
        if (cue.waiting === true && (line.clip === 1601 || line.clip === 1604)) win.clearTimeout(timer);
        if (index === line.index) return;
        line.index = index;
        host.setCompactCaption?.({
            turnId, segmentId, text: line.text.slice(start, limit), isEnded: false, isTurnEnded: false,
        });
    }
    function onCue(event: Event) {
        const detail = (event as CustomEvent).detail;
        if (standalone || !candy(detail?.sessionId) || !recording(detail.clip) ||
            typeof detail.messageId !== 'string' || !detail.messageId.startsWith('icebreaker-assistant-')) return;
        const { sessionId, messageId, clip, index } = detail;
        let start = 0, end = 0;
        if (index !== -1) {
            if (win.newUserIcebreaker?.getActiveSession()?.sessionId !== sessionId) return;
            const source = win.NekoYui15?.getLine(clip);
            const text = source?.cues[index]?.[1];
            if (!source || !text || detail.text !== text || !Number.isInteger(index)) return;
            start = source.text.trim().indexOf(text);
            if (start < 0) return;
            end = start + text.length;
        }
        const cue = { sessionId, messageId, clip, index, start, end,
            ...(detail.waiting === true && (clip === 1601 || clip === 1604) ? { waiting: true } : {}) };
        if (!remote) return display(cue);
        win.nekoCrossWindowBus?.publish('interpage', { action, ...cue }, { targetScope: 'chat' });
    }
    const unsubscribe = standalone && win.nekoCrossWindowBus?.subscribe('interpage', envelope => {
        const payload = envelope.payload as (RangeCue & { action: string }) | undefined;
        if (envelope.senderRole === 'pet' && payload?.action === action) display(payload);
    });
    function answer(event: Event) {
        if (line && (event as CustomEvent).detail?.sessionId === line.sessionId) end();
    }
    const answers = ['neko:icebreaker-choice-selected', 'neko:icebreaker-free-text-submitted'];
    for (const type of answers) win.addEventListener(type, answer);
    win.addEventListener('neko:yui15-seat-caption', arm);
    win.addEventListener('neko:yui15-seat-cue', onCue);
    const resets = ['react-chat-window:messages-cleared', 'neko-character-switch-settled'];
    for (const type of resets) win.addEventListener(type, refreshPrevious);
    const stops = ['neko:yui15-seat-end', 'neko-assistant-turn-start', 'neko:new-user-icebreaker-reset', 'pagehide'];
    for (const type of stops) win.addEventListener(type, end);
    return () => {
        end();
        if (unsubscribe) unsubscribe();
        for (const type of answers) win.removeEventListener(type, answer);
        win.removeEventListener('neko:yui15-seat-caption', arm);
        win.removeEventListener('neko:yui15-seat-cue', onCue);
        for (const type of resets) win.removeEventListener(type, refreshPrevious);
        for (const type of stops) win.removeEventListener(type, end);
    };
}
