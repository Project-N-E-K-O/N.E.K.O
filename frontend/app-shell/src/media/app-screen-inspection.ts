import type { CaptureMask, MaskContext, MaskHint, MaskSession } from './capture-mask-contract';
import type { CaptureProvider, CaptureSource } from './desktop-capture-provider';
import type { NekoPowerAsk, QuestionFrame } from '../features/nekopower-ask-types';
import type { DecisionPromptOptions } from '../features/prompt-types';

interface InspectionRequest {
    request_id: string;
    operation: string;
    scope?: string;
    window_id?: string;
    overview_request_id?: string;
}
interface InspectionState {
    socket?: WebSocket | null;
    proactiveVisionChatEnabled?: boolean;
    proactiveVisionEnabled?: boolean;
    selectedScreenSourceId?: string | null;
    screenCaptureStream?: MediaStream | null;
    screenCaptureStreamLastUsed?: number;
    videoSenderInterval?: number | null;
    proactiveVisionFrameTimer?: number | null;
}
interface RememberedWindow {
    required: boolean;
    allowed: boolean;
    isCurrent?(): boolean;
    allowsSources?(sources: CaptureSource[]): boolean;
}
declare const window: Window & {
    getDesktopCaptureProvider?(): CaptureProvider | null;
    NekoPowerAsk?: NekoPowerAsk;
    lanlan_config?: {lanlan_name?: string};
    nekoTerminalControl?: {actionScope?(): string; isReadonly?(): boolean};
    nekoSessionControl?: {
        isScreenSharing?(): boolean;
        subscribeScreenSharing?(listener: (sharing: boolean) => void): () => void;
    };
    showDecisionPrompt?(options: DecisionPromptOptions): Promise<string | null>;
    t?(key: string): string;
    tauriDesktopCapturer?: CaptureProvider;
    electronDesktopCapturer?: CaptureProvider;
    desktopSourceEnumerationMayPrompt?(provider: CaptureProvider): boolean;
    NekoSettingsStore?: { get(name: string): unknown };
    appSettings?: { sharedSwitchRevokedElsewhere?(name: string): boolean };
    appCaptureMask?: Partial<CaptureMask>;
    appProactive?: { isVisionConsentHeldNow?(): boolean; isProactiveVisionEnabledNow?(): boolean };
    isNekoHomeTutorialProactiveSuppressed?(): boolean;
    getScreenSourceSelectionGeneration?(): number;
    getScreenCaptureStreamSourceId?(stream: MediaStream): string | null;
    prepareRememberedWindowCapture?(options: { readOnly: true }): Promise<RememberedWindow | null>;
    appScreen?: {
        scheduleScreenCaptureIdleCheck?(): void;
        isScreenSharingStartPending?(): boolean;
        fetchBackendScreenshot?(): Promise<{ dataUrl?: string } | null>;
    };
    detectScreenshotCaptureType?(stream: MediaStream, sourceId: null): string | null;
    getAvatarScreenPosition?(type: 'screen'): unknown;
};

const streamIds = new WeakMap<MediaStream, number>();
let nextStreamId = 0;
// "Share this tab instead" keeps the same stream and track but captures
// another tab; the track reports it with capturehandlechange. Each such
// switch (or a new deviceId in its settings) gives the stream a new key, so snapshots of the former tab fail
// validation (scope_changed) instead of being cropped and sent.
const sourceSwitches = new WeakMap<MediaStreamTrack, number>();
function streamKey(stream: MediaStream, state: InspectionState) {
    if (!streamIds.has(stream)) streamIds.set(stream, ++nextStreamId);
    const track = stream.getVideoTracks()[0];
    if (track && !sourceSwitches.has(track)) {
        sourceSwitches.set(track, 0);
        if (typeof track.addEventListener === 'function') {
            track.addEventListener('capturehandlechange', () => {
                sourceSwitches.set(track, (sourceSwitches.get(track) ?? 0) + 1);
                // The backend holds this reply's evidence of the former tab
                // (frames, snapshot ids) and may send it on before it asks
                // here again: the same message that ends in-flight screen
                // use when a switch goes off moves its revocation epoch, so
                // that evidence is released and the snapshot cache emptied.
                const socket = state && state.socket;
                if (socket && socket.readyState === WebSocket.OPEN) {
                    try { socket.send(JSON.stringify({action: 'proactive_vision_invalidate'})); } catch (_) {}
                }
            });
        }
    }
    const switches = track ? sourceSwitches.get(track) : 0;
    // Where the browser names the captured surface, a new name is a new key too.
    let device = '';
    try { device = (track && track.getSettings().deviceId) || ''; } catch (_) {}
    return `stream:${streamIds.get(stream)}` + (switches ? `.${switches}` : '') + (device ? `@${device}` : '');
}

// The Screen Share switch (proactiveVisionChatEnabled). Proactive chat looks at
// the screen only with it on; the main chat passes the same gate. Off on either
// side (this window's value, NekoSettingsStore, or an unseen cross-window revocation) wins.
function screenShareSwitchOff(state: InspectionState) {
    if (state && state.proactiveVisionChatEnabled === false) return true;
    const store = typeof window !== 'undefined' ? window.NekoSettingsStore : null;
    if (store && typeof store.get === 'function') {
        try {
            if (store.get('proactiveVisionChatEnabled') === false) return true;
        } catch (_) {}
    }
    const settingsApi = typeof window !== 'undefined' ? window.appSettings : null;
    if (settingsApi && typeof settingsApi.sharedSwitchRevokedElsewhere === 'function') {
        try {
            if (settingsApi.sharedSwitchRevokedElsewhere('proactiveVisionChatEnabled')) return true;
            return false;
        } catch (_) {}
    }
    try {
        const raw = typeof localStorage !== 'undefined' ? localStorage.getItem('project_neko_settings') : null;
        const saved = raw ? JSON.parse(raw) : null;
        return !!saved && saved.proactiveVisionChatEnabled === false;
    } catch (_) {
        return false;
    }
}

// Same self-UI mask as proactive screenshots (#3474): N.E.K.O's own chat
// history and option areas are painted over before the frame reaches the model.
// A missing mask module counts as "regions unknown" and keeps the frame as is.
function beginMask(hint: MaskHint) {
    const mask = window.appCaptureMask;
    if (!mask || typeof mask.beginMaskSession !== 'function') return null;
    try { return mask.beginMaskSession(hint); } catch (_) { return null; }
}
async function applyMask(dataUrl: string, ctx: MaskContext, session: MaskSession | null) {
    const mask = window.appCaptureMask;
    if (!mask || typeof mask.maskFrameForModel !== 'function') return dataUrl;
    return mask.maskFrameForModel(dataUrl, ctx, session);
}

// Stay below the WebSocket transport ceiling, including the JSON envelope.
const MAX_DATA_URL_LENGTH = 12 * 1024 * 1024;
// The backend decodes at most this many pixels per image (MAX_IMAGE_PIXELS).
const MAX_IMAGE_PIXELS = 25_000_000;

// Pixel count from a PNG (IHDR) or JPEG (SOF segment) data URL's header,
// without decoding the image; null when it cannot be read there (another
// format, or a JPEG whose SOF lies past the bytes read).
const JPEG_HEADER_BASE64 = 88_000; // ~64 KiB: EXIF/ICC segments come before SOF
function framePixels(dataUrl: string) {
    const comma = dataUrl.indexOf(',');
    const meta = dataUrl.slice(0, comma);
    try {
        if (meta === 'data:image/png;base64') {
            const head = atob(dataUrl.slice(comma + 1, comma + 33));
            if (head.slice(12, 16) !== 'IHDR') return null;
            const u32 = (at: number) => head.charCodeAt(at) * 0x1000000 + (head.charCodeAt(at + 1) << 16)
                + (head.charCodeAt(at + 2) << 8) + head.charCodeAt(at + 3);
            return u32(16) * u32(20);
        }
        if (meta !== 'data:image/jpeg;base64' && meta !== 'data:image/jpg;base64') return null;
        let end = Math.min(dataUrl.length, comma + 1 + JPEG_HEADER_BASE64);
        end -= (end - comma - 1) % 4;
        const head = atob(dataUrl.slice(comma + 1, end));
        const byte = (at: number) => head.charCodeAt(at);
        if (byte(0) !== 0xff || byte(1) !== 0xd8) return null;
        for (let at = 2; at + 9 <= head.length;) {
            if (byte(at) !== 0xff) return null;
            const marker = byte(at + 1);
            if (marker === 0xff) { at += 1; continue; }
            // SOF0-SOF15, except DHT (C4), JPG (C8) and DAC (CC).
            if (marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc) {
                return ((byte(at + 5) << 8) | byte(at + 6)) * ((byte(at + 7) << 8) | byte(at + 8));
            }
            if (marker === 0xd9 || marker === 0xda) return null;
            at += 2 + ((byte(at + 2) << 8) | byte(at + 3));
        }
        return null;
    } catch (_) {
        return null;
    }
}

// A lossless frame of a large, busy screen (4K/5K) can exceed the size
// ceiling, and an 8K one (PNG, or the desktop shell's JPEG) the backend's
// pixel limit. Re-encode it as JPEG 0.85,
// first halved until under the pixel limit, then at half size per step while
// still too large, so small text stays as sharp as the limits allow.
// Transparent areas become white, as the backend's decode does. Still too
// large: unchanged, and the caller or the backend reports invalid_image.
async function fitDataUrl(dataUrl: string) {
    if (typeof dataUrl !== 'string' || !dataUrl.startsWith('data:image/')
        || typeof Image === 'undefined') return dataUrl;
    const headerPixels = framePixels(dataUrl);
    if (dataUrl.length <= MAX_DATA_URL_LENGTH && headerPixels !== null
        && headerPixels <= MAX_IMAGE_PIXELS) return dataUrl;
    const image = new Image();
    await new Promise<void>((resolve, reject) => {
        image.onload = () => resolve();
        image.onerror = () => reject(new Error('invalid_image'));
        image.src = dataUrl;
    });
    let width = image.naturalWidth || image.width, height = image.naturalHeight || image.height;
    // Size unknown from the header: measured by decoding, and a frame within
    // both limits goes out unchanged.
    if (dataUrl.length <= MAX_DATA_URL_LENGTH && width * height <= MAX_IMAGE_PIXELS) return dataUrl;
    while (width * height > MAX_IMAGE_PIXELS) {
        width = Math.round(width / 2); height = Math.round(height / 2);
    }
    for (let step = 0; step < 3 && width > 0 && height > 0; step++) {
        const canvas = document.createElement('canvas');
        canvas.width = width; canvas.height = height;
        const ctx = canvas.getContext('2d');
        if (!ctx) throw new Error('invalid_image');
        ctx.fillStyle = '#fff';
        ctx.fillRect(0, 0, width, height);
        ctx.drawImage(image, 0, 0, width, height);
        const out = canvas.toDataURL('image/jpeg', 0.85);
        if (typeof out === 'string' && out.length <= MAX_DATA_URL_LENGTH) return out;
        width = Math.round(width / 2); height = Math.round(height / 2);
    }
    return dataUrl;
}

// One approved overview on this page. Never copy a title into a card, an
// event or a queued dialog: the live controller adds plain text only on show.
let overview: {
    dispose(): void;
    take(request: InspectionRequest, socket: WebSocket, windows: CaptureSource[]): boolean;
} | undefined;

function rememberOverview(id: string, state: InspectionState, socket: WebSocket, sources: CaptureSource[], check: () => void) {
    const ask = window.NekoPowerAsk;
    const scope = window.nekoTerminalControl?.actionScope?.();
    const role = window.lanlan_config?.lanlan_name;
    if (!ask || ask.onWindowQuestion === undefined || !scope || !role || typeof window.showDecisionPrompt !== 'function'
        || !sources.length || !/^[a-f0-9]{32}$/.test(id)) return;

    // Keep the exact order returned to the approved overview. Do not shorten
    // labels for comparison or silently renumber unattributable entries.
    const numbers: number[] = [];
    const rows = sources.slice(0, 80).map((row, i) => {
        if (!/^window:[0-9]{1,20}(:[0-9]{1,20})?$/.test(row.id) || !usableWindow(sources, row)) return;
        numbers.push(i + 1);
        return {id: row.id, name: row.name};
    });
    if (!numbers.length) return;
    let deadline = performance.now() + 60_000;
    let timer = setTimeout(dispose, 60_000);
    let pending: {taskId: string; questionId: string; number: number} | undefined;
    let approved = false;
    let label: HTMLElement | undefined;
    let dismiss: (() => void) | undefined;
    let unsubscribe: (() => void) | undefined;
    const events = ['neko:action-scope-changed', 'neko:websocket-disconnected', 'neko:screen-source-changed',
        'react-chat-window:messages-cleared', 'pagehide'];

    function dispose() {
        clearTimeout(timer);
        rows.length = 0;
        unsubscribe?.();
        if (overview === entry) overview = undefined;
        if (ask?.onWindowQuestion === receive) ask.onWindowQuestion = null;
        for (const event of events) window.removeEventListener(event, dispose);
        label?.remove();
        dismiss?.();
    }
    function current(): boolean {
        try {
            check();
            return overview === entry && performance.now() < deadline && state.socket === socket
                && socket.readyState === WebSocket.OPEN && window.lanlan_config?.lanlan_name === role
                && window.nekoTerminalControl?.actionScope?.() === scope && !window.nekoTerminalControl?.isReadonly?.()
                && !state.videoSenderInterval && !state.proactiveVisionFrameTimer
                && !window.nekoSessionControl?.isScreenSharing?.() && !window.appScreen?.isScreenSharingStartPending?.();
        } catch { return false; }
    }
    function receive(frame: QuestionFrame) {
        const target = frame.window_confirmation;
        if (!target) {
            // The server sends the close before releasing an affirmative answer.
            if (!approved && pending?.taskId === frame.task_id && pending.questionId === frame.question_id) dispose();
            return;
        }
        if (pending || target.overview_request_id !== id || frame.action_scope !== scope || frame.lanlan_name !== role) return;
        const {window_number: number, window_id: windowId, expires_in_ms: ttl} = target;
        const row = rows[number - 1];
        if (frame.question !== null || !frame.question_id || typeof target.question !== 'string' || !target.question.trim()
            || !Number.isInteger(ttl) || ttl <= 0 || !Number.isInteger(number)
            || !row || row.id !== windowId || !current()) {
            dispose();
            return;
        }
        pending = {taskId: frame.task_id, questionId: frame.question_id, number};
        deadline = Math.min(deadline, performance.now() + ttl);
        clearTimeout(timer);
        timer = setTimeout(dispose, Math.max(0, deadline - performance.now()));
        void prompt(frame.task_id, frame.question_id, number, windowId, target.question).catch(dispose);
    }
    async function prompt(taskId: string, questionId: string, number: number, windowId: string, question: string) {
        if (!scope || !ask || !window.showDecisionPrompt) return dispose();
        let shown = false, settled = false;
        const choice = await window.showDecisionPrompt({
            title: window.t?.('common.confirm') || ask.word('title'), message: question,
            closeOnClickOutside: true, closeOnEscape: true, dismissValue: 'no',
            // The common dialog focuses the primary button or else the first one.
            buttons: ['no', 'yes'].map(value => ({value, text: ask.word(value), variant: 'secondary'})),
            onShown(modal) {
                const body = modal.overlay.querySelector('.modal-body');
                dismiss = () => modal.close?.(null);
                if (settled || !body || !current()) return dispose();
                label = document.createElement('bdi');
                label.setAttribute('data-neko-capture-mask', '');
                label.style.cssText = 'display:block;overflow-wrap:anywhere;white-space:pre-wrap;font-weight:var(--nk-fw-title-strong,500)';
                label.textContent = rows[number - 1]?.name ?? '';
                body.appendChild(label);
                shown = true;
            },
            onResolve() {
                settled = true;
                label?.remove();
                label = dismiss = undefined;
            },
        });
        if (!shown || !current() || (choice !== 'yes' && choice !== 'no')) return dispose();
        approved = choice === 'yes';
        const result = await ask.answer(taskId, questionId, {choice}, {windowId, scope});
        if (!approved || !result.ok) dispose();
    }
    const entry = {
        dispose,
        take(request: InspectionRequest, owner: WebSocket, windows: CaptureSource[]) {
            const row = pending && rows[pending.number - 1];
            const ok = !!row && approved && owner === socket && current() && request.overview_request_id === id
                && request.window_id === row.id && usableWindow(windows, row);
            dispose();
            return ok;
        },
    };
    overview = entry;
    if (!current()) return dispose();
    ask.onWindowQuestion = receive;
    unsubscribe = window.nekoSessionControl?.subscribeScreenSharing?.(sharing => { if (sharing) dispose(); });
    for (const event of events) window.addEventListener(event, dispose);
    return numbers;
}

// No ambiguous, empty, truncated or visually reordered title can identify a
// window. The fresh native enumeration may reorder entries, never retarget one.
function usableWindow(windows: CaptureSource[], row: CaptureSource) {
    const name = row.name;
    return typeof name === 'string' && name.length <= 200 && /[^\p{White_Space}\p{Default_Ignorable_Code_Point}]/u.test(name)
        && !/[\p{Cc}\p{Bidi_Control}\u2028\u2029]/u.test(name)
        && windows.filter(w => w.id === row.id).length === 1
        && windows.filter(w => typeof w.name === 'string' && w.name.trim() === name.trim()).length === 1
        && windows.some(w => w.id === row.id && w.name === name);
}

// On-demand visual inspection. Native-resolution pixels go only to the owning turn.
// Source selection is read-only: inspecting a window never changes screen sharing.
export async function handleScreenInspection(request: InspectionRequest, state: InspectionState, socket: WebSocket): Promise<void> {
    const reply = {action: 'screen_inspection_response', request_id: request.request_id};
    // The reply could only go out on this connection (checked again before
    // sending): a request from a replaced or closing one is not captured.
    const replyable = () => !!socket && socket === state.socket && socket.readyState === WebSocket.OPEN;
    if (!replyable()) return;
    if (request.operation === 'overview') overview?.dispose();
    const provider = typeof window.getDesktopCaptureProvider === 'function'
        ? window.getDesktopCaptureProvider() : window.tauriDesktopCapturer || window.electronDesktopCapturer;
    const mayPrompt = provider && (typeof window.desktopSourceEnumerationMayPrompt === 'function'
        ? window.desktopSourceEnumerationMayPrompt(provider) : provider.sourceEnumerationMayPrompt !== false);
    const deadline = Date.now() + 7000;
    const bounded = async <T>(work: () => Promise<T>) => {
        let timer: ReturnType<typeof setTimeout> | undefined;
        try {
            return await Promise.race([Promise.resolve().then(work), new Promise<never>((_, reject) => {
                timer = setTimeout(() => reject(new Error('timeout')), Math.max(0, deadline - Date.now()));
            })]);
        } finally { clearTimeout(timer); }
    };
    // The two gates proactive screenshots pass: privacy mode (consent held on
    // both sides, isVisionConsentHeldNow) and the Screen Share switch.
    const consentHeld = () => {
        const proactive = window.appProactive;
        if (proactive && typeof proactive.isVisionConsentHeldNow === 'function') {
            return proactive.isVisionConsentHeldNow();
        }
        return proactive && typeof proactive.isProactiveVisionEnabledNow === 'function'
            ? proactive.isProactiveVisionEnabledNow() : state.proactiveVisionEnabled !== false;
    };
    const blocked = () => (
        (typeof window.isNekoHomeTutorialProactiveSuppressed === 'function'
            && window.isNekoHomeTutorialProactiveSuppressed())
        || !consentHeld()
        || screenShareSwitchOff(state)
    );
    const scopeNow = () => {
        const id = state.selectedScreenSourceId || '';
        const generation = typeof window.getScreenSourceSelectionGeneration === 'function'
            ? window.getScreenSourceSelectionGeneration() : 0;
        // Portal selections can reuse an ID for a different window between requests.
        const selectedKey = id ? `${id}#${generation}` : '';
        const candidate = state.screenCaptureStream;
        const track = candidate?.active ? candidate.getVideoTracks()[0] : null;
        const stream = track && track.readyState !== 'ended' ? candidate : null;
        const displaySurface = stream && track?.getSettings().displaySurface;
        const bound = stream && typeof window.getScreenCaptureStreamSourceId === 'function'
            && window.getScreenCaptureStreamSourceId(stream) === id;
        if (stream && !bound && displaySurface === 'monitor') {
            // A getDisplayMedia picker stream is the user's actual current choice.
            // Do not reuse a stale native monitor ID when the picker chose another monitor.
            return {key: streamKey(stream, state), restricted: false, id: '', stream};
        }
        if (id.startsWith('window:')) {
            // A picker fallback can leave the former native ID selected.
            if (stream && !bound) throw new Error('scope_changed');
            return {key: selectedKey, restricted: true, id, stream: bound ? stream : null};
        }
        if (stream && (displaySurface === 'window' || displaySurface === 'browser')) {
            return {key: streamKey(stream, state), restricted: true, id: '', stream};
        }
        return {key: selectedKey || (stream ? streamKey(stream, state) : 'desktop'), restricted: false, id, stream};
    };
    try {
        if (blocked()) throw new Error('disabled');
        let remembered: RememberedWindow | null = null;
        if (typeof window.prepareRememberedWindowCapture === 'function') {
            remembered = await bounded(() => window.prepareRememberedWindowCapture!({readOnly: true}));
            if (remembered && remembered.required && !remembered.allowed) {
                throw new Error('scope_changed');
            }
        }
        const scope = scopeNow();
        // A remembered window must never silently fall through to the desktop.
        if (remembered && remembered.required && !scope.restricted) {
            throw new Error('scope_changed');
        }
        const check = () => {
            if (blocked() || scopeNow().key !== scope.key || scopeNow().stream !== scope.stream
                || (remembered && remembered.required && typeof remembered.isCurrent === 'function' && !remembered.isCurrent())) {
                throw new Error('scope_changed');
            }
        };
        check();
        if (request.scope !== undefined && request.scope !== scope.key) throw new Error('scope_changed');
        if (scope.stream && scope.stream === state.screenCaptureStream) {
            // Reading the cached stream (overview, or a crop's validate) is a
            // use of it, as for the screenshot and proactive paths: renew its
            // idle deadline so it is not torn down between a reply's reads.
            state.screenCaptureStreamLastUsed = Date.now();
            const appScreen = window.appScreen;
            if (appScreen && typeof appScreen.scheduleScreenCaptureIdleCheck === 'function') {
                appScreen.scheduleScreenCaptureIdleCheck();
            }
        }
        if (request.operation === 'validate') {
            Object.assign(reply, {success: true, scope: scope.key});
        } else {
            if (!['overview', 'window'].includes(request.operation)) throw new Error('invalid_request');
            if (request.operation === 'window' && (!request.overview_request_id || !overview || request.scope !== scope.key)) {
                throw new Error('window_unavailable');
            }
            let sources: CaptureSource[] = [];
            if (provider && typeof provider.getSources === 'function' && !mayPrompt) {
                sources = await bounded(() => provider.getSources!({types: scope.restricted ? ['window'] : ['window', 'screen'],
                    thumbnailSize: {width: 0, height: 0}}));
                check();
                // The pre-check enumerated once already; a reused window ID in
                // this list must pass the same title rule before it is captured.
                if (remembered && remembered.required && typeof remembered.allowsSources === 'function'
                    && !remembered.allowsSources(sources)) {
                    throw new Error('scope_changed');
                }
            }
            if (!Array.isArray(sources)) sources = [];
            if (scope.restricted) sources = sources.filter(s => s.id === scope.id);
            const candidates = sources.filter(s => typeof s.id === 'string' && s.id.startsWith('window:'));
            const windows = candidates.slice(0, 80).map(s => ({id: s.id, name: String(s.name || '').slice(0, 200)}));
            let sourceId: string | undefined = scope.id;
            if (request.operation === 'window') {
                if (!overview?.take(request, socket, candidates) || !windows.some(w => w.id === request.window_id)) {
                    throw new Error('window_unavailable');
                }
                sourceId = request.window_id;
            } else if (!sourceId && !scope.stream && !scope.restricted) {
                sourceId = sources.find(s => s.id.startsWith('screen:'))?.id;
            }
            let dataUrl: string, captureType: MaskContext['captureType'], title = '';
            let maskSession: MaskSession | null = null, maskCtx: MaskContext | null = null;
            const screenModule = window.appScreen;
            if (sourceId && provider && !mayPrompt
                && typeof provider.captureSourceAsDataUrl === 'function') {
                maskSession = beginMask({sourceId, via: 'stream', stream: null});
                const result = await bounded(() => provider.captureSourceAsDataUrl!(sourceId!));
                check();
                if (!result || !result.success || !result.dataUrl) throw new Error('capture_failed');
                dataUrl = result.dataUrl;
                captureType = sourceId.startsWith('screen:') ? 'screen' : null;
                title = sources.find(s => s.id === sourceId)?.name || sourceId;
                maskCtx = {captureType, sourceId, via: 'native', stream: null, jpegQuality: 0.85};
            } else if (request.operation === 'overview' && scope.stream) {
                const streamSourceId = (typeof window.getScreenCaptureStreamSourceId === 'function'
                    && window.getScreenCaptureStreamSourceId(scope.stream)) || null;
                maskSession = beginMask({sourceId: streamSourceId, via: 'stream', stream: scope.stream});
                const video = document.createElement('video');
                video.muted = true;
                video.srcObject = scope.stream;
                try {
                    await bounded(() => video.play());
                    check();
                    if (!video.videoWidth || !video.videoHeight) throw new Error('capture_failed');
                    const canvas = document.createElement('canvas');
                    canvas.width = video.videoWidth; canvas.height = video.videoHeight;
                    const ctx = canvas.getContext('2d');
                    if (!ctx) throw new Error('capture_failed');
                    ctx.drawImage(video, 0, 0);
                    dataUrl = canvas.toDataURL('image/png');
                    // A shared browser tab is a 'viewport' capture, detected as
                    // proactive chat does: only with that type can the self-UI
                    // mask place N.E.K.O's own regions (e.g. its own tab shared).
                    const detected = typeof window.detectScreenshotCaptureType === 'function'
                        ? window.detectScreenshotCaptureType(scope.stream, null) : null;
                    captureType = detected === 'viewport' ? 'viewport' : (scope.restricted ? null : 'screen');
                    sourceId = scope.id || scope.key;
                    title = scope.restricted ? 'Shared window' : 'Shared screen';
                    maskCtx = {captureType, sourceId: streamSourceId, via: 'stream', stream: scope.stream,
                        jpegQuality: 0.85};
                } finally { video.pause(); video.srcObject = null; }
            } else if (request.operation === 'overview' && !scope.restricted && !scope.stream && !scope.id
                && !(remembered && remembered.required)
                && screenModule && typeof screenModule.fetchBackendScreenshot === 'function') {
                // Nothing shared and no desktop-shell source: the whole-desktop
                // backend screenshot, the same last resort proactive chat uses.
                // Never for a restricted (window/tab) scope or a remembered window.
                maskSession = beginMask({sourceId: null, via: 'backend'});
                const backend = await bounded(() => screenModule.fetchBackendScreenshot!());
                check();
                if (!backend || !backend.dataUrl) throw new Error('unsupported_capture');
                dataUrl = backend.dataUrl;
                captureType = 'screen';
                sourceId = '';
                title = 'Screen';
                maskCtx = {captureType, sourceId: null, via: 'backend', stream: null, jpegQuality: 0.8};
            } else throw new Error('unsupported_capture');
            // Only a whole-screen frame places the avatar. A 'viewport' type
            // is for the mask; the shared tab may be any page, where this
            // page's avatar position would point at the wrong pixels. Read
            // as the frame is taken, as proactive chat does: the avatar may
            // move while the mask and resizing below are awaited.
            const avatar = captureType === 'screen' && typeof window.getAvatarScreenPosition === 'function'
                ? window.getAvatarScreenPosition('screen') : null;
            check();
            if (maskCtx) {
                const masked = await bounded(() => applyMask(dataUrl, maskCtx!, maskSession));
                check();
                if (!masked) throw new Error('capture_failed');
                dataUrl = masked;
            }
            dataUrl = await bounded(() => fitDataUrl(dataUrl));
            check();
            if (typeof dataUrl !== 'string' || dataUrl.length > MAX_DATA_URL_LENGTH) {
                throw new Error('invalid_image');
            }
            if (request.operation === 'overview' && replyable()) {
                const numbers = rememberOverview(request.request_id, state, socket, candidates, check);
                if (numbers) Object.assign(reply, { window_confirmation_numbers: numbers });
            }
            Object.assign(reply, {success: true, data_url: dataUrl, scope: scope.key,
                source_id: sourceId || null, title, windows, avatar_position: avatar});
        }
    } catch (error) {
        Object.assign(reply, {success: false, error: String((error as {message?: unknown} | null)?.message || 'capture_failed').slice(0, 160)});
    }
    // Never deliver an old request through a replacement connection.
    if (replyable()) socket.send(JSON.stringify(reply));
}
