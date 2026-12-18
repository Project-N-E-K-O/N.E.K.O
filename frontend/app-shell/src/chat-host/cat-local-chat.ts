/**
 * Cat appearance local text chat.
 *
 * The processing page (the page that owns nekoCatMind) is authoritative for
 * the current temporary transcript. Standalone Chat pages only display the
 * snapshot delivered by the existing goodbye cross-window state channel.
 */
import { getChatHostContext } from './context';
import type { ChatSurfaceBounds, CompactChatState } from '@neko/shared-contracts/chat-surface-protocol';
import type { ChatMessage, MessageBlock, ReactMessageHost } from '../chat/adapter-contracts';
import type { DetailEvent } from '../media/app-buttons-contracts';
import type { ChatHostCoreParts } from './bootstrap-state-and-geometry';

type CatTier = 'cat1' | 'cat2' | 'cat3';
type VoiceGroup = 'lively' | 'drowsy' | 'sleeping';
interface LocalChatLexicon {
    meows: readonly string[];
    punctuation: Record<VoiceGroup | 'livelyInfix' | 'pause', readonly string[]>;
    kaomoji: Record<VoiceGroup, readonly string[]>;
    tiers: Record<CatTier, {
        meows?: readonly string[];
        meowCounts: readonly number[];
        punctuationGroup: VoiceGroup;
        infixPunctuationGroup?: 'livelyInfix';
        infixPunctuationSlots?: readonly boolean[];
        leadingPauseSlots: readonly boolean[];
        kaomojiSlots: readonly boolean[];
        kaomojiGroup: VoiceGroup;
    }>;
    easterEggs?: { hissStretch?: Record<'voices' | 'punctuation' | 'kaomoji', readonly string[]> };
}

// Older mirrors can send numeric fields as strings. Only cloneItem and
// applySnapshot normalize these values into the canonical in-memory shape.
type WireItem = Partial<{
    [K in keyof LocalChatItem]: LocalChatItem[K] extends number | undefined ? number | string : LocalChatItem[K];
}>;
interface CatMindState {
    active?: boolean;
    tier?: string;
    enteredAt?: number | string;
}
interface WireSnapshot extends CatMindState {
    items?: WireItem[];
    updatedAt?: number | string;
}
interface LocalChatSnapshot {
    active: boolean;
    tier: CatTier | 'none';
    enteredAt: number;
    items: LocalChatItem[];
}
interface LocalTextSubmit {
    text: string;
    requestId: string;
    enteredAt: number;
}
type SubmitInput = Partial<Omit<LocalTextSubmit, 'enteredAt'> & { enteredAt: number | string }>;
type LocalChatBlock = Extract<MessageBlock, { type: 'text' }>
    | (Extract<MessageBlock, { type: 'image' }> & { width?: number; height?: number });

interface LocalChatHost extends Pick<ChatHostCoreParts,
    'getCurrentChatSurfaceMode' | 'getEffectiveComposerAttachmentsVisible' |
    'getEffectiveGalgameEnabled' | 'applyGalgameBodyClass'> {
    idleDockTriggeredMinimize: boolean;
    idleDockActive: boolean;
    idleDockParkedRestore: { position: { left: number; top: number } | null } | null;
    electronIdleDockTriggeredCollapse: boolean;
    electronIdleDockActive: boolean;
    electronIdleDockDesired: boolean;
    electronIdleDockParkedRestoreBounds: ChatSurfaceBounds | null;
    _sortKeySeq: number;
    renderWindow?(): void;
    exitIdleDock?(options: { preserveCurrentPosition?: boolean; parkRestoreForReturn?: boolean }): void;
    exitElectronIdleDock?(options: { parkRestoreForReturn?: boolean }): Promise<void>;
    setCompactChatState?(state: CompactChatState): CompactChatState;
    syncComposerAttachmentsVisibility?(previousVisible?: boolean): boolean;
    dispatchHostEvent?(event: 'galgame-mode-change', detail: { enabled: boolean }): void;
    normalizeMessage(message: Pick<ChatMessage, 'id' | 'role' | 'createdAt' | 'blocks' | 'status'>,
        fallbackSortKey: number): ChatMessage | null;
    isCatLocalChatActive(): boolean;
    getCatLocalChatDisplayMessages(): ChatMessage[];
    submitCatLocalChatText(payload?: SubmitInput): boolean;
}

declare const window: Pick<Window, 'location' | 'addEventListener' | 'setTimeout' | 'clearTimeout'> & {
    reactChatWindowHost?: Partial<ReactMessageHost>;
    nekoCatLocalChatLexicon?: LocalChatLexicon;
    nekoCatMind?: {
        getState(): CatMindState | null;
        observe?(event: {
            type: 'cat_local_text_received';
            source: 'cat-local-chat';
            tier: CatTier;
            timestamp: number;
            detail: Pick<LocalTextSubmit, 'requestId' | 'enteredAt'>;
        }): boolean;
    };
    NekoCatIdlePresentation?: { requestCat1HissStretch?(): boolean };
    postGoodbyeChatComposerHiddenState?(hidden: boolean | undefined, reason: string): void;
    postCatLocalTextSubmit?(payload: LocalTextSubmit): boolean;
    __nekoCatLocalChatState?: WireSnapshot;
    nekoCatLocalChatManager?: Readonly<{
        getSnapshot(): LocalChatSnapshot;
        syncFromCatMind(): LocalChatSnapshot;
        applySnapshot(snapshot?: WireSnapshot): boolean;
        submit(payload?: SubmitInput): boolean;
        composeReply(tier: string, random?: () => number): string;
        composeHissStretchReply(random?: () => number): string;
    }>;
};

interface LocalChatItem {
    id: string;
    role: 'user' | 'assistant';
    text: string;
    imageUrl?: string;
    imageAlt?: string;
    imageWidth?: number;
    imageHeight?: number;
    createdAt: number;
    sequence: number;
    requestId: string;
}

export function initCatLocalChat(): void {
    window.reactChatWindowHost = window.reactChatWindowHost || {};
    const I = getChatHostContext(window) as LocalChatHost;
    var MAX_ITEMS = 40;
    var MAX_SEEN_REQUESTS = 128;
    var REPLY_DELAY_MIN_MS = 320;
    var REPLY_DELAY_SPAN_MS = 480;
    var CAT1_HISS_STRETCH_EASTER_EGG_RATE = 0.05;
    var CAT1_HISS_STICKER_URL = buildVersionedAssetUrl(
        '/static/assets/neko-idle/thought-items/cat1-chat-angry.gif'
    );
    var state: LocalChatSnapshot = {
        active: false,
        tier: 'none',
        enteredAt: 0,
        items: []
    };
    var replyQueue: Array<{ requestId: string; enteredAt: number }> = [];
    var replyTimer = 0;
    var itemSequence = 0;
    var seenRequestIds: Record<string, boolean> = Object.create(null);
    var seenRequestOrder: string[] = [];
    var lastReplyText = '';
    var lastAppliedSnapshotAt = 0;

    function buildVersionedAssetUrl(path: string) {
        try {
            if (typeof document !== 'undefined' && document.currentScript && 'src' in document.currentScript && document.currentScript.src) {
                var version = new URL(document.currentScript.src, window.location.href).searchParams.get('v');
                if (version) return path + '?v=' + encodeURIComponent(version);
            }
        } catch (_) {}
        return path;
    }

    function normalizeTier(value: unknown): CatTier {
        return value === 'cat1' || value === 'cat2' || value === 'cat3' ? value : 'cat1';
    }

    function isCanonicalPage() {
        var pathname = (window.location && window.location.pathname) || '';
        if (pathname === '/chat' || pathname === '/chat/'
            || pathname === '/chat_full' || pathname === '/chat_full/') {
            return false;
        }
        return !!(
            window.nekoCatMind
            && typeof window.nekoCatMind.getState === 'function'
        );
    }

    function readCatMindState() {
        if (!isCanonicalPage()) return null;
        try {
            var current = window.nekoCatMind!.getState();
            return current && typeof current === 'object' ? current : null;
        } catch (_) {
            return null;
        }
    }

    function cloneItem(item: WireItem | null): LocalChatItem | null {
        if (!item || typeof item !== 'object') return null;
        var role: LocalChatItem['role'] | '' = item.role === 'user' ? 'user' : (item.role === 'assistant' ? 'assistant' : '');
        var text = typeof item.text === 'string' ? item.text : '';
        var imageUrl = typeof item.imageUrl === 'string' ? item.imageUrl : '';
        var id = typeof item.id === 'string' ? item.id : '';
        if (!role || (!text && !imageUrl) || !id) return null;
        return {
            id: id,
            role: role,
            text: text,
            imageUrl: imageUrl,
            imageAlt: typeof item.imageAlt === 'string' ? item.imageAlt : '',
            imageWidth: Number.isFinite(Number(item.imageWidth)) ? Number(item.imageWidth) : 0,
            imageHeight: Number.isFinite(Number(item.imageHeight)) ? Number(item.imageHeight) : 0,
            createdAt: Number.isFinite(Number(item.createdAt)) ? Number(item.createdAt) : Date.now(),
            sequence: Number.isFinite(Number(item.sequence)) ? Number(item.sequence) : 0,
            requestId: typeof item.requestId === 'string' ? item.requestId : ''
        };
    }

    function cloneItems(items?: WireItem[]): LocalChatItem[] {
        return (Array.isArray(items) ? items : []).map(cloneItem).filter((item): item is LocalChatItem => item !== null).slice(-MAX_ITEMS);
    }

    function clearReplyWork() {
        if (replyTimer) {
            window.clearTimeout(replyTimer);
            replyTimer = 0;
        }
        replyQueue = [];
        seenRequestIds = Object.create(null);
        seenRequestOrder = [];
        lastReplyText = '';
    }

    function clearCycle() {
        clearReplyWork();
        state.items = [];
        itemSequence = 0;
    }

    function renderHost() {
        if (typeof I.renderWindow === 'function') {
            I.renderWindow();
        }
    }

    function leaveAutomaticDock() {
        if (I.idleDockTriggeredMinimize || I.idleDockActive || I.idleDockParkedRestore) {
            if (typeof I.exitIdleDock === 'function') {
                I.exitIdleDock({});
            }
        }
        if (I.electronIdleDockTriggeredCollapse || I.electronIdleDockActive || I.electronIdleDockDesired ||
            I.electronIdleDockParkedRestoreBounds) {
            if (typeof I.exitElectronIdleDock === 'function') {
                I.exitElectronIdleDock({});
            }
        }
    }

    function keepCompactInputAvailable() {
        if (!state.active) return;
        leaveAutomaticDock();
        if (typeof I.getCurrentChatSurfaceMode === 'function'
            && I.getCurrentChatSurfaceMode() === 'compact'
            && typeof I.setCompactChatState === 'function') {
            I.setCompactChatState('input');
        }
    }

    function restoreCompactSubtitleState(previousActive: boolean) {
        if (!previousActive || state.active) return;
        if (typeof I.setCompactChatState === 'function') {
            I.setCompactChatState('default');
        }
    }

    function syncHostPresentation(previousActive: boolean, previousAttachmentsVisible: boolean | undefined) {
        if (previousActive === state.active) return;
        if (typeof I.applyGalgameBodyClass === 'function') {
            I.applyGalgameBodyClass();
        }
        if (typeof I.syncComposerAttachmentsVisibility === 'function') {
            I.syncComposerAttachmentsVisibility(previousAttachmentsVisible);
        }
        if (typeof I.dispatchHostEvent === 'function') {
            I.dispatchHostEvent('galgame-mode-change', {
                enabled: typeof I.getEffectiveGalgameEnabled === 'function'
                    ? I.getEffectiveGalgameEnabled()
                    : false
            });
        }
    }

    function applySnapshot(snapshot?: WireSnapshot) {
        var next = snapshot && typeof snapshot === 'object' ? snapshot : {};
        var nextUpdatedAt = Number(next.updatedAt);
        if (Number.isFinite(nextUpdatedAt) && nextUpdatedAt > 0) {
            if (nextUpdatedAt < lastAppliedSnapshotAt) return false;
            lastAppliedSnapshotAt = nextUpdatedAt;
        }
        var nextActive = next.active === true;
        var nextEnteredAt = nextActive && Number.isFinite(Number(next.enteredAt))
            ? Number(next.enteredAt)
            : 0;
        var previousActive = state.active;
        var previousAttachmentsVisible = typeof I.getEffectiveComposerAttachmentsVisible === 'function'
            ? I.getEffectiveComposerAttachmentsVisible()
            : undefined;
        var cycleChanged = state.enteredAt !== nextEnteredAt || state.active !== nextActive;
        if (cycleChanged) {
            clearReplyWork();
            itemSequence = 0;
        }
        state.active = nextActive;
        state.tier = nextActive ? normalizeTier(next.tier) : 'none';
        state.enteredAt = nextEnteredAt;
        state.items = nextActive ? cloneItems(next.items) : [];
        if (!nextActive) {
            clearCycle();
        } else {
            state.items.forEach(function (item) {
                itemSequence = Math.max(itemSequence, Number(item.sequence) || 0);
            });
            keepCompactInputAvailable();
        }
        restoreCompactSubtitleState(previousActive);
        syncHostPresentation(previousActive, previousAttachmentsVisible);
        renderHost();
        return true;
    }

    function getSnapshot() {
        return {
            active: state.active,
            tier: state.tier,
            enteredAt: state.enteredAt,
            items: cloneItems(state.items)
        };
    }

    function syncFromCatMind() {
        var current = readCatMindState();
        if (!current) return getSnapshot();
        var nextActive = current.active === true;
        var nextEnteredAt = nextActive && Number.isFinite(Number(current.enteredAt))
            ? Number(current.enteredAt)
            : 0;
        var previousActive = state.active;
        var previousAttachmentsVisible = typeof I.getEffectiveComposerAttachmentsVisible === 'function'
            ? I.getEffectiveComposerAttachmentsVisible()
            : undefined;
        if (!nextActive || state.enteredAt !== nextEnteredAt) {
            clearCycle();
        }
        state.active = nextActive;
        state.tier = nextActive ? normalizeTier(current.tier) : 'none';
        state.enteredAt = nextEnteredAt;
        if (!nextActive) state.items = [];
        keepCompactInputAvailable();
        restoreCompactSubtitleState(previousActive);
        syncHostPresentation(previousActive, previousAttachmentsVisible);
        renderHost();
        return getSnapshot();
    }

    function publishSnapshot(reason: string) {
        if (!isCanonicalPage()) return false;
        syncFromCatMind();
        if (typeof window.postGoodbyeChatComposerHiddenState !== 'function') return false;
        window.postGoodbyeChatComposerHiddenState(undefined, reason || 'cat-local-chat');
        return true;
    }

    function pick<T>(values: readonly T[] | undefined, random: () => number): T | undefined {
        if (!Array.isArray(values) || !values.length) return undefined;
        var index = Math.floor(random() * values.length);
        return values[Math.max(0, Math.min(values.length - 1, index))];
    }

    function composeReply(tier: string, randomFn?: () => number) {
        var lexicon = window.nekoCatLocalChatLexicon;
        if (!lexicon) return '';
        var random = typeof randomFn === 'function' ? randomFn : Math.random;
        var normalizedTier = normalizeTier(tier);
        var shape = lexicon.tiers[normalizedTier] || lexicon.tiers.cat1;
        var meowPool: readonly string[] = Array.isArray(shape.meows) ? shape.meows : lexicon.meows;
        var meowCount = Number(pick(shape.meowCounts, random)) || 1;
        var voiceParts = [];
        for (var index = 0; index < meowCount; index += 1) {
            var meow = pick(meowPool, random) || '';
            if (!meow) return '';
            voiceParts.push(meow);
            if (index < meowCount - 1 &&
                pick(shape.infixPunctuationSlots, random) === true) {
                var infixGroup = lexicon.punctuation[shape.infixPunctuationGroup!];
                var infix = pick(infixGroup, random) || '';
                if (infix) voiceParts.push(infix);
            }
        }
        var punctuation = pick(lexicon.punctuation[shape.punctuationGroup], random) || '';
        var leadingPause = pick(shape.leadingPauseSlots, random) === true
            ? (pick(lexicon.punctuation.pause, random) || '')
            : '';
        var face = pick(shape.kaomojiSlots, random) === true
            ? (pick(lexicon.kaomoji[shape.kaomojiGroup], random) || '')
            : '';
        return leadingPause + voiceParts.join('') + punctuation + face;
    }

    function chooseReply(tier: string) {
        var candidate = composeReply(tier);
        for (var attempt = 0; attempt < 3 && candidate === lastReplyText; attempt += 1) {
            candidate = composeReply(tier);
        }
        lastReplyText = candidate;
        return candidate;
    }

    function composeHissStretchReply(randomFn?: () => number) {
        var lexicon = window.nekoCatLocalChatLexicon;
        var hiss = lexicon && lexicon.easterEggs && lexicon.easterEggs.hissStretch;
        if (!hiss) return '';
        var random = typeof randomFn === 'function' ? randomFn : Math.random;
        var voice = pick(hiss.voices, random) || '';
        var punctuation = pick(hiss.punctuation, random) || '';
        var face = pick(hiss.kaomoji, random) || '';
        return voice && punctuation && face ? voice + punctuation + face : '';
    }

    function requestCat1HissStretchPresentation() {
        var presentation = window.NekoCatIdlePresentation;
        if (!presentation || typeof presentation.requestCat1HissStretch !== 'function') return false;
        try {
            return presentation.requestCat1HissStretch() === true;
        } catch (_) {
            return false;
        }
    }

    function chooseHissStretchReply(tier: string) {
        if (normalizeTier(tier) !== 'cat1' || Math.random() >= CAT1_HISS_STRETCH_EASTER_EGG_RATE) {
            return null;
        }
        var candidate = composeHissStretchReply();
        if (!candidate || !requestCat1HissStretchPresentation()) return null;
        lastReplyText = candidate;
        return {
            text: candidate,
            stickerUrl: CAT1_HISS_STICKER_URL
        };
    }

    function appendItem(role: LocalChatItem['role'], text: string, requestId: string) {
        itemSequence += 1;
        var now = Date.now();
        state.items.push({
            id: 'cat-local-' + state.enteredAt + '-' + itemSequence,
            role: role,
            text: text,
            createdAt: now,
            sequence: itemSequence,
            requestId: requestId
        });
        if (state.items.length > MAX_ITEMS) {
            state.items = state.items.slice(-MAX_ITEMS);
        }
    }

    function appendStickerItem(imageUrl: string, imageAlt: string, requestId: string) {
        if (!imageUrl) return;
        itemSequence += 1;
        var now = Date.now();
        state.items.push({
            id: 'cat-local-' + state.enteredAt + '-' + itemSequence,
            role: 'assistant',
            text: '',
            imageUrl: imageUrl,
            imageAlt: imageAlt || '',
            imageWidth: 512,
            imageHeight: 512,
            createdAt: now,
            sequence: itemSequence,
            requestId: requestId
        });
        if (state.items.length > MAX_ITEMS) {
            state.items = state.items.slice(-MAX_ITEMS);
        }
    }

    function rememberRequestId(requestId: string) {
        if (seenRequestIds[requestId]) return false;
        seenRequestIds[requestId] = true;
        seenRequestOrder.push(requestId);
        if (seenRequestOrder.length > MAX_SEEN_REQUESTS) {
            delete seenRequestIds[seenRequestOrder.shift()!];
        }
        return true;
    }

    function observeAcceptedLocalText(requestId: string) {
        var catMind = window.nekoCatMind;
        if (!catMind || typeof catMind.observe !== 'function') return false;
        var current = readCatMindState();
        if (!current || current.active !== true || Number(current.enteredAt) !== state.enteredAt) {
            return false;
        }
        try {
            return !!catMind.observe({
                type: 'cat_local_text_received',
                source: 'cat-local-chat',
                tier: normalizeTier(current.tier),
                timestamp: Date.now(),
                detail: {
                    requestId: requestId,
                    enteredAt: state.enteredAt
                }
            });
        } catch (_) {
            return false;
        }
    }

    function scheduleNextReply() {
        if (replyTimer || !replyQueue.length) return;
        var delay = REPLY_DELAY_MIN_MS + Math.floor(Math.random() * REPLY_DELAY_SPAN_MS);
        replyTimer = window.setTimeout(function () {
            replyTimer = 0;
            var pending = replyQueue.shift();
            var current = readCatMindState();
            if (!pending || !current || current.active !== true
                || Number(current.enteredAt) !== pending.enteredAt) {
                syncFromCatMind();
                publishSnapshot('cat-local-chat-reply-invalidated');
                scheduleNextReply();
                return;
            }
            state.tier = normalizeTier(current.tier);
            var hissReply = chooseHissStretchReply(state.tier);
            var reply = hissReply ? hissReply.text : chooseReply(state.tier);
            if (!reply) {
                publishSnapshot('cat-local-chat-reply-invalidated');
                scheduleNextReply();
                return;
            }
            appendItem('assistant', reply, pending.requestId);
            if (hissReply && hissReply.stickerUrl) {
                appendStickerItem(hissReply.stickerUrl, reply, pending.requestId);
            }
            publishSnapshot('cat-local-chat-reply');
            scheduleNextReply();
        }, delay);
    }

    function submit(payload?: SubmitInput) {
        if (!isCanonicalPage()) return false;
        syncFromCatMind();
        var text = payload && typeof payload.text === 'string' ? payload.text.trim() : '';
        var requestId = payload && typeof payload.requestId === 'string' ? payload.requestId.trim() : '';
        var requestedEnteredAt = Number(payload && payload.enteredAt);
        if (!text || !requestId || !state.active) return false;
        if (Number.isFinite(requestedEnteredAt) && requestedEnteredAt > 0
            && requestedEnteredAt !== state.enteredAt) return false;
        if (!rememberRequestId(requestId)) return true;
        appendItem('user', text, requestId);
        observeAcceptedLocalText(requestId);
        replyQueue.push({ requestId: requestId, enteredAt: state.enteredAt });
        publishSnapshot('cat-local-chat-user');
        scheduleNextReply();
        return true;
    }

    I.isCatLocalChatActive = function isCatLocalChatActive() {
        if (state.active) return true;
        var current = readCatMindState();
        return !!(current && current.active === true);
    };

    I.getCatLocalChatDisplayMessages = function getCatLocalChatDisplayMessages() {
        if (!state.active || typeof I.normalizeMessage !== 'function') return [];
        return state.items.map(function (item, index) {
            var blocks: LocalChatBlock[] = [];
            if (item.text) {
                blocks.push({ type: 'text', text: item.text });
            }
            if (item.imageUrl) {
                blocks.push({
                    type: 'image',
                    url: item.imageUrl,
                    alt: item.imageAlt || '',
                    width: item.imageWidth || undefined,
                    height: item.imageHeight || undefined
                });
            }
            return I.normalizeMessage({
                id: item.id,
                role: item.role,
                createdAt: item.createdAt,
                blocks: blocks,
                status: 'sent'
            }, I._sortKeySeq + index + 1);
        }).filter(Boolean) as ChatMessage[];
    };

    I.submitCatLocalChatText = function submitCatLocalChatText(payload?: SubmitInput) {
        var text = payload && typeof payload.text === 'string' ? payload.text.trim() : '';
        if (!I.isCatLocalChatActive() || !text) return false;
        var requestId = payload && typeof payload.requestId === 'string' && payload.requestId
            ? payload.requestId
            : ('cat-local-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8));
        if (typeof window.postCatLocalTextSubmit !== 'function') return false;
        return window.postCatLocalTextSubmit({
            text: text,
            requestId: requestId,
            enteredAt: state.enteredAt
        });
    };

    window.nekoCatLocalChatManager = Object.freeze({
        getSnapshot: getSnapshot,
        syncFromCatMind: syncFromCatMind,
        applySnapshot: applySnapshot,
        submit: submit,
        composeReply: composeReply,
        composeHissStretchReply: composeHissStretchReply
    });

    window.addEventListener('neko:cat-local-chat-state', function (event: DetailEvent<WireSnapshot>) {
        applySnapshot(event && event.detail);
    });
    window.addEventListener('neko:cat-local-chat-submit-request', function (event: DetailEvent<SubmitInput>) {
        submit(event && event.detail);
    });
    window.addEventListener('neko:cat-local-active-change', function () {
        publishSnapshot('cat-local-active-change');
    });
    window.addEventListener('neko:goodbye-state-cleared', function () {
        publishSnapshot('goodbye-state-cleared');
    });
    window.addEventListener('neko:auto-goodbye:state-change', function (event: DetailEvent<{ type?: string }>) {
        var detail = event && event.detail;
        if (detail && detail.type === 'visual-tier') {
            publishSnapshot('cat-local-tier-change');
        }
    });
    window.addEventListener('neko:config-injected', function () {
        if (isCanonicalPage()) publishSnapshot('cat-local-config-injected');
    });

    var initialSnapshot = window.__nekoCatLocalChatState;
    if (initialSnapshot && typeof initialSnapshot === 'object') {
        applySnapshot(initialSnapshot);
    } else if (isCanonicalPage()) {
        syncFromCatMind();
    }
}
