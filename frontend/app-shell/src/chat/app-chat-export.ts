/**
 * app-chat-export.ts — Chat export for the React-first N.E.K.O chat window.
 *
 * Reads chat messages from window.reactChatWindowHost.getState() (the typed
 * React state managed by app-react-chat-window), renders a preview modal
 * with per-message checkbox selection, and produces Canvas-based image
 * downloads. Pure client-side — no backend endpoints are required.
 *
 * Triggered by the #exportConversationButton element in templates/index.html.
 *
 * Originally ported from wislap-N.E.K.O/static/app-chat-export.js, with all
 * DOM-scraping and in-place marquee selection removed and replaced by a
 * modal-driven selection UX that consumes the React ChatMessage schema.
 */
import { getShellInitScript } from '../runtime-registry';
import type {
    ChatExport, ExportBlock, ExportChoice, ExportFormat, ExportMessage, ExportReaction, ExportRole,
    FileFormat, ImageFormat, ImageStyle, InlineExportOptions, InlinePreview, LinkBlock,
} from './export-contracts';

type DownloadResult = 'completed' | 'cancelled' | 'interrupted' | 'unknown';

interface PreviewWindow extends Window {
    URL?: typeof URL;
    webkitURL?: typeof URL;
    nekoHost?: { waitForBlobDownload?(url: string): Promise<DownloadResult> };
    electronShell?: unknown;
    showSaveFilePicker?(options: { suggestedName: string }): Promise<FileSystemFileHandle>;
    nekoWindowControls?: { init?(): void; refresh?(): void };
    nekoWindowControl?: { minimize?(): void; maximize?(): void };
    __nekoChatExportPreviewWindow?: boolean;
    _chatExportBeforeUnloadHandler?: (() => void) | null;
    _localeHandler?: (() => void) | null;
}

interface MessageHost {
    getState(): { messages?: ExportMessage[] };
    ensureBundleLoaded?(): Promise<unknown>;
}
type TranslationValues = Record<string, string | number>;

declare const window: PreviewWindow & {
    appChatExport?: ChatExport;
    reactChatWindowHost?: MessageHost;
    t?(key: string, params?: TranslationValues): string | number;
    showStatusToast?(message: string, duration: number): void;
    waitForStorageLocationStartupBarrier?(): Promise<unknown>;
    __nekoStorageLocationStartupBarrier?: Promise<unknown>;
};

interface ImageDescriptor {
    type: 'image';
    source: string;
    fallbackSource?: string;
    alt: string;
    isSticker?: boolean;
}

interface ExportEntry {
    id: string;
    role: string;
    rawRole: ExportRole;
    author: string;
    time: string;
    header: string;
    reaction: ExportReaction | null;
    avatarUrl: string;
    avatarLabel: string;
    textContent: string;
    markdownContent: string;
    mediaDescriptors: ImageDescriptor[];
    blocks: ExportBlock[];
}

type LoadedMedia =
    | { type: 'image'; image: HTMLImageElement; alt: string; isSticker: boolean }
    | { type: 'note'; text: string };

type ImageEntry = Pick<ExportEntry,
    'id' | 'role' | 'rawRole' | 'author' | 'time' | 'reaction' | 'avatarLabel' | 'textContent'
> & { avatarImage: HTMLImageElement | null; media: LoadedMedia[] };

type SpeakerGroup = { side: 'user' | 'assistant'; entries: ImageEntry[] };
type SizedImage = { image: HTMLImageElement; width: number; height: number };
type DrawSegment = ({ kind: 'image' } & SizedImage)
    | { kind: 'text' | 'note'; lines: string[]; lineHeight: number };

interface AvatarStyle {
    image?: HTMLImageElement | null;
    label?: string;
    background?: string;
    textColor?: string;
    borderColor?: string;
}

type MarkdownDocument = { fileName: string; contentType: string; content: string };
type ImageDocument = {
    fileName: string;
    contentType: string;
    content: Blob;
    previewBlob: Blob;
    width: number;
    height: number;
};
type ExportDocument = MarkdownDocument | ImageDocument;
type PreviewPayload =
    | { exportData: ImageDocument; previewKind: 'image'; previewUrl: string }
    | { exportData: MarkdownDocument; previewKind: 'document'; previewDocument: string };
type PreviewResult = PreviewPayload & { cacheKey: string; fromCache: boolean };
type PreviewCacheEntry = { payload?: PreviewPayload; promise?: Promise<PreviewResult> };

interface ExportSelection {
    exportFormat: ExportFormat;
    imageExportFormat: ImageFormat;
    imageExportStyle: ImageStyle;
    selectedIds: Set<string>;
    allMessages: ExportMessage[];
}

type DrawingContext = CanvasRenderingContext2D;

export function init(): void {
    'use strict';

    var MAX_EXPORT_SELECTION = 100;
    var DEFAULT_USER_EXPORT_AVATAR = '/static/icons/avatar/master-avatar.png';
    var MUSIC_EXPORT_PLACEHOLDER_COVER = '/static/assets/music/music-cover-placeholder.png';
    var EXPORT_PREVIEW_SHELL_URL = '/static/chat-export-preview-shell.html';
    var exportPreviewWindowSequence = 0;
    var exportPreviewAssetVersion = getCurrentExportAssetVersion();

    function getExportPreviewWindowName(kind: 'main' | 'child') {
        exportPreviewWindowSequence += 1;
        var prefix = kind === 'child'
            ? 'neko_chat_export_preview_child_'
            : 'neko_chat_export_preview_main_';
        return prefix
            + Date.now().toString(36) + '_' + exportPreviewWindowSequence.toString(36);
    }

    // ======================== State ========================

    type PreviewModal = ReturnType<typeof createPreviewModal>;
    interface ExportState extends ExportSelection {
        isPreparingPreview: boolean;
        isExporting: boolean;
        isCopying: boolean;
        previewModal: PreviewModal | null;
        previewWindow: PreviewWindow | null;
        childWindows: Array<{ win: Window; imageUrl: string }>;
        previewEscHandler: ((event: KeyboardEvent) => void) | null;
        previewCache: Map<string, PreviewCacheEntry>;
        previewCurrentCacheKey: string;
        isPreviewRendering: boolean;
        previewRenderToken: number;
        previewRenderPending: boolean;
    }

    const state: ExportState = {
        isPreparingPreview: false,
        isExporting: false,
        isCopying: false,
        exportFormat: 'image',
        imageExportFormat: 'png',
        imageExportStyle: 'neko',
        selectedIds: new Set(),     // ChatMessage.id
        allMessages: [],            // latest snapshot of messages from host
        previewModal: null,         // { backdrop, panel, frame, img, ... }
        previewWindow: null,        // independent export window
        childWindows: [],           // 「在新窗口打开」开出来的成品窗口，换主题时标题栏要跟着换
        previewEscHandler: null,
        previewCache: new Map(),    // cacheKey -> { payload }
        previewCurrentCacheKey: '',
        isPreviewRendering: false,
        previewRenderToken: 0,
        previewRenderPending: false
    };

    // ======================== Utilities ========================

    function translateText(key: string, fallback: string, params?: TranslationValues) {
        if (typeof window.t === 'function') {
            try {
                var translated = params ? window.t(key, params) : window.t(key);
                if (
                    translated != null
                    && (typeof translated === 'string' || typeof translated === 'number')
                    && String(translated) !== key
                ) {
                    return String(translated);
                }
            } catch (_) {}
        }
        if (params && fallback) {
            return String(fallback).replace(/\{\{(\w+)\}\}/g, function (_, name) {
                return Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : '';
            });
        }
        return fallback;
    }

    function translateLabel(key: string, fallback: string) {
        return translateText(key, fallback);
    }

    function getCurrentExportAssetVersion() {
        try {
            let script: HTMLScriptElement | null | undefined = getShellInitScript();
            if (!script || !script.src) {
                script = Array.from(document.querySelectorAll<HTMLScriptElement>('script[data-init-domain]')).find(function (node) {
                    return (node.getAttribute('data-init-domain') || '').split(',').some(function (name) {
                        return name.trim() === 'app-chat-export';
                    });
                });
            }
            if (!script || !script.src) return '';
            return new URL(script.src, window.location.href).searchParams.get('v') || '';
        } catch (_) {
            return '';
        }
    }

    function getVersionedExportAssetUrl(path: string) {
        if (!exportPreviewAssetVersion) return path;
        return path + (path.indexOf('?') === -1 ? '?' : '&')
            + 'v=' + encodeURIComponent(exportPreviewAssetVersion);
    }

    function buildStylesheetHtml(path: string) {
        return '<link rel="stylesheet" href="' + getVersionedExportAssetUrl(path) + '">';
    }

    function buildWindowControlCssHtml() {
        return buildStylesheetHtml('/static/css/window_controls.css');
    }

    function buildWindowControlScriptHtml() {
        return '<script src="' + getVersionedExportAssetUrl('/static/js/window_controls.js')
            + '" defer data-neko-window-controls="1"></script>';
    }

    function buildWindowControlAssetsHtml() {
        return buildWindowControlCssHtml() + buildWindowControlScriptHtml();
    }

    function setWindowControlButtonLabel(button: HTMLButtonElement | null, key: string, fallback: string) {
        if (!button) return;
        var label = translateLabel(key, fallback);
        button.setAttribute('data-i18n-title', key);
        button.setAttribute('data-i18n-aria', key);
        button.setAttribute('title', label);
        button.setAttribute('aria-label', label);
    }

    function syncPinButtonLocale(button: HTMLButtonElement | null) {
        if (!button) return;
        var pinLabel = translateLabel('common.pinWindow', 'Pin Window');
        var unpinLabel = translateLabel('common.unpinWindow', 'Unpin Window');
        button.setAttribute('data-neko-pin-label', pinLabel);
        button.setAttribute('data-neko-unpin-label', unpinLabel);
        var isPinned = button.getAttribute('aria-pressed') === 'true';
        setWindowControlButtonLabel(
            button,
            isPinned ? 'common.unpinWindow' : 'common.pinWindow',
            isPinned ? unpinLabel : pinLabel
        );
    }

    function createWindowControlButton(doc: Document, control: string, key: string, fallback: string, iconClass: string) {
        var button = doc.createElement('button');
        button.type = 'button';
        button.className = 'neko-window-control-btn';
        button.setAttribute('data-neko-window-control', control);
        setWindowControlButtonLabel(button, key, fallback);
        // 和各模板的 .neko-window-controls 同一种写法：登记表占位，插进页面后由 hydrateWindowControlIcons 填
        button.innerHTML = windowControlIconHtml(control, iconClass);
        return button;
    }

    function windowControlIconSvg(name: string, extraClass: string): string {
        return '<svg class="nk-icon nk-icon--sm ' + extraClass + '" data-nk-icon="' + name + '" aria-hidden="true"></svg>';
    }

    function windowControlIconHtml(control: string, iconClass: string): string {
        if (control === 'maximize') {
            return '<span class="' + iconClass + '" aria-hidden="true">'
                + windowControlIconSvg('win-max', 'neko-window-max-shape')
                + windowControlIconSvg('win-restore', 'neko-window-restore-shape') + '</span>';
        }
        const name = control === 'pin' ? 'pin' : (control === 'minimize' ? 'win-min' : 'x');
        return windowControlIconSvg(name, iconClass);
    }

    // 子窗口的标题栏是整段字符串写进去的，那边没有登记表：直接把路径填进去
    function filledWindowControlIconSvg(name: string, extraClass: string): string {
        const icons = window.NekoIcons;
        const inner = icons && typeof icons.path === 'function' ? icons.path(name) : '';
        return '<svg class="nk-icon nk-icon--sm ' + extraClass + '" viewBox="0 0 24 24" data-nk-icon="' + name
            + '" aria-hidden="true" focusable="false">' + inner + '</svg>';
    }

    // 预览窗是另一个窗口：优先用它自己的图标登记表，没有就借本页的（填图只改 svg 的属性和内容，跨文档没问题）
    function hydrateWindowControlIcons(doc: Document | null, root: ParentNode | null): void {
        const view: PreviewWindow | null = doc ? doc.defaultView : null;
        const icons = (view && view.NekoIcons) || window.NekoIcons;
        if (icons && typeof icons.hydrate === 'function' && root) icons.hydrate(root);
    }

    function ensureWindowControlsForDocument(doc: Document) {
        if (!doc || !doc.head) return;
        const view: PreviewWindow | null = doc.defaultView;
        if (view && view.nekoWindowControls && typeof view.nekoWindowControls.init === 'function') {
            view.nekoWindowControls.init();
            return;
        }
        if (doc.querySelector('script[data-neko-window-controls="1"]')) return;
        var script = doc.createElement('script');
        script.src = getVersionedExportAssetUrl('/static/js/window_controls.js');
        script.defer = true;
        script.setAttribute('data-neko-window-controls', '1');
        script.addEventListener('load', function () {
            const loadedView: PreviewWindow | null = doc.defaultView;
            if (loadedView && loadedView.nekoWindowControls && typeof loadedView.nekoWindowControls.init === 'function') {
                loadedView.nekoWindowControls.init();
            }
        });
        doc.head.appendChild(script);
    }

    function getExportPreviewShellUrl() {
        try {
            return new URL(EXPORT_PREVIEW_SHELL_URL, window.location.href).href;
        } catch (_) {
            return EXPORT_PREVIEW_SHELL_URL;
        }
    }

    function getWindowHref(win: PreviewWindow | null) {
        if (!win || win.closed) return '';
        try {
            return String(win.location && win.location.href || '');
        } catch (_) {
            return '';
        }
    }

    function isCurrentChatWindowHandle(win: PreviewWindow | null) {
        if (win === window) return true;
        try {
            return !!(win && win.document === document);
        } catch (_) {
            return false;
        }
    }

    function isExportPreviewShellUrl(href: string) {
        if (!href) return false;
        try {
            var current = new URL(href, window.location.href);
            var target = new URL(getExportPreviewShellUrl(), window.location.href);
            return current.origin === target.origin && current.pathname === target.pathname;
        } catch (_) {
            return false;
        }
    }

    function isExportPreviewDocumentWindow(win: PreviewWindow | null) {
        if (!win || win.closed || isCurrentChatWindowHandle(win)) return false;
        try {
            if (win.__nekoChatExportPreviewWindow === true) return true;
            return !!(win.document && win.document.body && win.document.body.classList.contains('chat-export-window'));
        } catch (_) {
            return false;
        }
    }

    function isReusableExportPreviewWindow(win: PreviewWindow | null) {
        return !!(win
            && !win.closed
            && !isCurrentChatWindowHandle(win)
            && (isExportPreviewShellUrl(getWindowHref(win)) || isExportPreviewDocumentWindow(win)));
    }

    function isExportPreviewShellReady(previewWindow: PreviewWindow, targetUrl: string) {
        if (!previewWindow || previewWindow.closed) return false;
        try {
            var href = previewWindow.location && previewWindow.location.href;
            if (!href || href === 'about:blank') return false;
            var current = new URL(href, window.location.href);
            var target = new URL(targetUrl, window.location.href);
            if (current.origin !== target.origin || current.pathname !== target.pathname) {
                return false;
            }
            var doc = previewWindow.document;
            return !!(doc && (doc.readyState === 'interactive' || doc.readyState === 'complete'));
        } catch (_) {
            return false;
        }
    }

    function hasExportPreviewWindowControlApi(previewWindow: PreviewWindow) {
        if (!previewWindow || previewWindow.closed) return false;
        try {
            var api = previewWindow.nekoWindowControl;
            return !!(api && typeof api.minimize === 'function' && typeof api.maximize === 'function');
        } catch (_) {
            return false;
        }
    }

    function waitForExportPreviewShell(previewWindow: PreviewWindow, targetUrl: string, timeoutMs: number): Promise<boolean> {
        return new Promise(function (resolve) {
            if (!previewWindow || previewWindow.closed) {
                resolve(false);
                return;
            }

            var waitMs = Number(timeoutMs);
            if (!Number.isFinite(waitMs) || waitMs <= 0) waitMs = 1500;
            var settled = false;
            let pollTimer: number | null = null;
            let timeoutTimer: number | null = null;

            function cleanup() {
                if (pollTimer) {
                    window.clearInterval(pollTimer);
                    pollTimer = null;
                }
                if (timeoutTimer) {
                    window.clearTimeout(timeoutTimer);
                    timeoutTimer = null;
                }
                try {
                    previewWindow.removeEventListener('load', checkReady);
                } catch (_) {}
            }

            function finish(ok: boolean) {
                if (settled) return;
                settled = true;
                cleanup();
                resolve(!!ok);
            }

            function checkReady() {
                if (!previewWindow || previewWindow.closed) {
                    finish(false);
                    return;
                }
                if (isExportPreviewShellReady(previewWindow, targetUrl)) {
                    finish(true);
                }
            }

            try {
                previewWindow.addEventListener('load', checkReady);
            } catch (_) {}
            pollTimer = window.setInterval(checkReady, 40);
            timeoutTimer = window.setTimeout(function () { finish(false); }, waitMs);
            checkReady();
        });
    }

    async function waitForExportPreviewRewriteGate(previewWindow: PreviewWindow, targetUrl: string) {
        var shellReady = await waitForExportPreviewShell(previewWindow, targetUrl, 1500);
        if (shellReady || hasExportPreviewWindowControlApi(previewWindow)) return true;
        shellReady = await waitForExportPreviewShell(previewWindow, targetUrl, 6500);
        return !!(shellReady || hasExportPreviewWindowControlApi(previewWindow));
    }

    function showToast(key: string, fallback: string, duration?: number) {
        if (typeof window.showStatusToast !== 'function') return;
        window.showStatusToast(translateLabel(key, fallback), duration || 3000);
    }

    function showToastMessage(message: string, duration?: number) {
        if (typeof window.showStatusToast !== 'function') return;
        window.showStatusToast(String(message || ''), duration || 3000);
    }

    function logExportError(scope: string, error: unknown) {
        console.error('[app-chat-export] ' + scope + ':', error);
    }

    function getErrorMessage(error: unknown) {
        if (!error) return 'Unknown error';
        if (typeof error === 'string') return error;
        if (typeof error === 'object' && 'message' in error && typeof error.message === 'string' && error.message) return error.message;
        try { return JSON.stringify(error); } catch (_) { return String(error); }
    }

    function escapeHtml(text: unknown) {
        return String(text == null ? '' : text).replace(/[&<>"']/g, function (char) {
            switch (char) {
                case '&': return '&amp;';
                case '<': return '&lt;';
                case '>': return '&gt;';
                case '"': return '&quot;';
                case '\'': return '&#39;';
                default: return char;
            }
        });
    }

    /** Return true when the given URL string uses a safe protocol. */
    function isSafeUrl(url: string) {
        if (!url) return false;
        try {
            // Handle protocol-relative or schemeless URLs gracefully
            var parsed = new URL(url, window.location.href);
            var protocol = parsed.protocol;
            return protocol === 'http:' || protocol === 'https:' || protocol === 'data:' || protocol === 'blob:';
        } catch (_) {
            return false;
        }
    }

    /**
     * Strip unsafe protocol URLs from anchor href and img/iframe src attributes
     * inside an HTML string. Attributes that fail isSafeUrl are replaced with
     * a safe empty value so the surrounding markup is preserved.
     */
    function sanitizeHtmlUrls(html: string) {
        return String(html || '').replace(
            /(<(?:a|img|iframe)\b[^>]*?\s)(href|src)(=["'])([^"']*)(["'])/gi,
            function (match, before, attr, eq, value, quote) {
                if (isSafeUrl(value)) return match;
                // Replace dangerous URL with a harmless empty string
                return before + attr + eq + quote;
            }
        );
    }

    function escapeMarkdown(text: string) {
        return String(text == null ? '' : text).replace(/([\\`*_\{\}\[\]\(\)#+\-\.!>|])/g, '\\$1');
    }

    function padZero(value: number) {
        return String(value).padStart(2, '0');
    }

    function buildFileTimestamp(date: Date) {
        return String(date.getFullYear())
            + padZero(date.getMonth() + 1)
            + padZero(date.getDate())
            + '-'
            + padZero(date.getHours())
            + padZero(date.getMinutes())
            + padZero(date.getSeconds());
    }

    function buildDisplayTimestamp(date: Date) {
        try {
            return date.toLocaleString(document.documentElement.lang || undefined);
        } catch (_) {
            return date.toISOString();
        }
    }

    function getExportBaseFileName(date: Date) {
        return 'neko-conversation-export-' + buildFileTimestamp(date);
    }

    function waitForNextPaint(): Promise<void> {
        return new Promise(function (resolve) {
            if (typeof window.requestAnimationFrame === 'function') {
                window.requestAnimationFrame(function () { resolve(); });
                return;
            }
            setTimeout(resolve, 0);
        });
    }

    // ======================== React State Adapter ========================

    function getReactChatHost(): MessageHost | null {
        return window.reactChatWindowHost || null;
    }

    // Mirror isDirectScreenObservation in react-neko-chat/message-schema.ts: the
    // block repeats its turn's spoken line, which is exported from that bubble.
    function isDirectScreenObservationBlock(block: ExportBlock) {
        const content = block && block.type === 'proactive_recommendation' ? block.content || {} : {};
        return !!block && block.type === 'proactive_recommendation' && !!block.directDelivery
            && block.category === 'vision' && !content.url && !!String(content.title || '').trim();
    }

    function getReactMessages(): ExportMessage[] {
        var host = getReactChatHost();
        if (!host || typeof host.getState !== 'function') return [];
        try {
            var snapshot = host.getState();
            var list = (snapshot && Array.isArray(snapshot.messages)) ? snapshot.messages : [];
            return list.filter(function (message) {
                if (!message || !message.id || !Array.isArray(message.blocks)) return false;
                // Drop frontend-only topic-hint teasers: they carry no exportable
                // text and would otherwise become blank entries in the export.
                // Mirror isTopicHintMessage (role==='system' + all topic-hint blocks).
                if (message.role === 'system' && message.blocks.length > 0 && message.blocks.every(function (b) {
                    return b && b.type === 'topic-hint';
                })) return false;
                if (message.blocks.length > 0 && message.blocks.every(isDirectScreenObservationBlock)) return false;
                return true;
            });
        } catch (error) {
            logExportError('getReactMessages', error);
            return [];
        }
    }

    function getRoleLabel(role: ExportRole) {
        if (role === 'user') return translateLabel('chat.exportUser', 'User');
        if (role === 'assistant' || role === 'tool') {
            return translateLabel('chat.exportAssistant', 'N.E.K.O.');
        }
        return '';
    }

    function isMemeExportMessage(message: ExportMessage) {
        if (!message) return false;
        if (String(message.id || '').startsWith('meme-')) return true;
        return Array.isArray(message.blocks) && message.blocks.some(function (block) {
            return block && block.type === 'image'
                && String(block.url || '').startsWith('/api/meme/proxy-image');
        });
    }

    function isMusicExportBlock(message: ExportMessage, block: ExportBlock) {
        if (!block || block.type !== 'link') return false;
        if (String((message && message.id) || '').startsWith('music-')) return true;
        return /^\/api\/music\/play\//.test(String(block.url || ''));
    }

    function isMusicExportMessage(message: ExportMessage) {
        return !!(message && Array.isArray(message.blocks) && message.blocks.some(function (block) {
            return isMusicExportBlock(message, block);
        }));
    }

    function getMusicExportCover(block: LinkBlock) {
        return String((block && block.thumbnailUrl) || MUSIC_EXPORT_PLACEHOLDER_COVER);
    }

    // Project the visible recommendation into the existing export renderers.
    // Never mutate chat state or play audio; only project currently displayed meme previews.
    function getExportBlocks(message: ExportMessage): ExportBlock[] {
        var blocks = message && message.blocks;
        if (!Array.isArray(blocks)) return [];
        return blocks.flatMap(function (block): ExportBlock[] {
            if (!block || typeof block !== 'object') return [];
            if (block.type === 'music_recommendation') {
                var track = block.track || {};
                var cover = MUSIC_EXPORT_PLACEHOLDER_COVER;
                try {
                    var coverUrl = new URL(track.cover || '', window.location.href);
                    if (track.cover && (coverUrl.protocol === 'https:' || coverUrl.protocol === 'http:') && !coverUrl.username && !coverUrl.password) cover = coverUrl.href;
                } catch (_) { /* Invalid covers use the same placeholder as the music card. */ }
                return [{ type: 'link', url: String(track.url || ''),
                    title: String(track.name || translateLabel('music.unknownTrack', 'Unknown Track')),
                    description: String(track.artist || translateLabel('music.unknownArtist', 'Unknown Artist')),
                    thumbnailUrl: cover,
                    exportLiteral: true }];
            }
            if (block.type !== 'proactive_recommendation') return [block];
            var content = block.content || {};
            if (block.category === 'chat' || isDirectScreenObservationBlock(block)) return [];
            var url = '';
            try {
                var parsed = new URL(content.url || '');
                if ((parsed.protocol === 'https:' || parsed.protocol === 'http:') && !parsed.username && !parsed.password) url = parsed.href;
            } catch (_) { /* A source-free screen observation can still be exported. */ }
            if (!url) {
                return block.category === 'vision' && !content.url && String(content.title || '').trim()
                    ? [{ type: 'text', text: String(content.title), exportLiteral: true }] : [];
            }
            var title = String(content.title || translateLabel('proactiveCard.hints.' + block.category, 'Would you like to take a look?'));
            if (block.category === 'meme' && /^(?:表情(?:包)?|meme|gif|image)[_\s-]*\d+(?:\.(?:gif|png|jpe?g|webp))?$/i.test(title.trim())) {
                title = translateLabel('proactiveCard.memeTitle', 'A meme I wanted to share with you');
            }
            const projected: ExportBlock[] = [{ type: 'link', url: url, title: title,
                description: String(content.source || ''), exportLiteral: true }];
            if (block.category === 'meme' && (block.state === 'accepted' || (block.directDelivery && block.state === 'pending')) && !block.dismissed) {
                projected.push({ type: 'image', url: '/api/meme/proxy-image?url=' + encodeURIComponent(url), alt: title, exportLiteral: true });
            }
            return projected;
        });
    }

    function escapeMarkdownDestination(value: string) {
        // Escape Markdown's entity syntax without encoding URL query separators.
        return String(value || '').replace(/[()[\]\\]/g, function (char) { return '%' + char.charCodeAt(0).toString(16).toUpperCase(); })
            .replace(/&/g, function (char) { return '\\' + char; });
    }

    function escapeRecommendationMarkdown(value: string) {
        return escapeMarkdown(value).replace(/[~&<]/g, function (char) { return '\\' + char; });
    }

    function extractBlocksPlainText(message: ExportMessage) {
        var blocks = getExportBlocks(message);
        if (!Array.isArray(blocks)) return '';
        var memeOnly = isMemeExportMessage(message);
        var musicOnly = isMusicExportMessage(message);
        const parts: string[] = [];
        blocks.forEach(function (block) {
            if (!block || typeof block !== 'object') return;
            if (memeOnly && block.type !== 'image') return;
            if (block.type === 'video') {
                parts.push('[' + translateLabel('chat.exportVideoLabel', 'Video') + ']');
                return;
            }
            if (musicOnly && !isMusicExportBlock(message, block)) return;
            if (block.type === 'html_card') {
                if (block.summary) parts.push(String(block.summary));
                return;
            }
            if (block.type === 'text') {
                if (block.text) parts.push(String(block.text));
                return;
            }
            if (block.type === 'image') {
                if (memeOnly) return;
                var alt = block.alt ? String(block.alt) : '';
                parts.push('[' + translateLabel('chat.exportImageLabel', 'Image')
                    + (alt ? ': ' + alt : '') + ']');
                return;
            }
            if (block.type === 'sticker') {
                var stickerLabel = block.label ? String(block.label).trim() : '';
                parts.push('[' + translateLabel('chat.exportStickerLabel', 'Sticker')
                    + (stickerLabel ? ': ' + stickerLabel : '') + ']');
                return;
            }
            if (block.type === 'link') {
                if (isMusicExportBlock(message, block)) {
                    if (block.title) parts.push(String(block.title));
                    if (block.description) parts.push(String(block.description));
                    return;
                }
                var title = block.title ? String(block.title) : String(block.url || '');
                var url = String(block.url || '');
                if (title && url) parts.push(title + ' (' + url + ')');
                else if (title) parts.push(title);
                if (block.exportLiteral && block.description) parts.push(String(block.description));
                return;
            }
            if (block.type === 'status') {
                if (block.text) parts.push(String(block.text));
                return;
            }
            if (block.type === 'buttons' && Array.isArray(block.buttons)) {
                var labels = block.buttons.map(function (button) {
                    return button && button.label ? String(button.label) : '';
                }).filter(Boolean);
                if (labels.length > 0) parts.push('[' + labels.join(' | ') + ']');
            }
        });
        return parts.join('\n').trim();
    }

    function blocksToMarkdown(message: ExportMessage) {
        var blocks = getExportBlocks(message);
        if (!Array.isArray(blocks)) return '';
        var memeOnly = isMemeExportMessage(message);
        var musicOnly = isMusicExportMessage(message);
        const lines: string[] = [];
        blocks.forEach(function (block) {
            if (!block || typeof block !== 'object') return;
            if (memeOnly && block.type !== 'image') return;
            if (block.type === 'video') {
                lines.push(escapeMarkdown('[' + translateLabel('chat.exportVideoLabel', 'Video') + ']'));
                return;
            }
            if (musicOnly && !isMusicExportBlock(message, block)) return;
            if (block.type === 'html_card') {
                if (block.summary) lines.push(escapeMarkdown(block.summary));
                return;
            }
            if (block.type === 'text') {
                if (block.text) lines.push(block.exportLiteral ? escapeRecommendationMarkdown(block.text) : String(block.text));
                return;
            }
            if (block.type === 'image') {
                var alt = block.alt ? String(block.alt) : '';
                var url = String(block.url || '');
                if (block.exportLiteral) { alt = escapeRecommendationMarkdown(alt); url = escapeMarkdownDestination(url); }
                else alt = alt.replace(/\]/g, ' ');
                lines.push('![' + alt + '](' + url + ')');
                return;
            }
            if (block.type === 'sticker') {
                var stickerTitle = block.label ? String(block.label).trim() : '';
                var stickerPrefix = translateLabel('chat.exportStickerLabel', 'Sticker');
                var stickerAlt = escapeMarkdown(stickerTitle ? (stickerPrefix + ': ' + stickerTitle) : stickerPrefix);
                var stickerUrl = String(block.url || '');
                if (stickerUrl.indexOf('/') === 0 && stickerUrl.indexOf('//') !== 0
                        && window.location && typeof window.location.origin === 'string'
                        && /^https?:\/\//i.test(window.location.origin)) {
                    stickerUrl = window.location.origin + stickerUrl;
                }
                lines.push('![' + stickerAlt + '](' + escapeMarkdownDestination(stickerUrl) + ')');
                return;
            }
            if (block.type === 'link') {
                if (isMusicExportBlock(message, block)) {
                    var musicTitle = block.title ? String(block.title) : '';
                    var musicArtist = block.description ? String(block.description) : '';
                    if (block.exportLiteral) { musicTitle = escapeRecommendationMarkdown(musicTitle); musicArtist = escapeRecommendationMarkdown(musicArtist); }
                    else musicTitle = musicTitle.replace(/\]/g, ' ');
                    var cover = getMusicExportCover(block);
                    lines.push('![' + musicTitle + '](' + (block.exportLiteral ? escapeMarkdownDestination(cover) : cover) + ')');
                    if (musicTitle) lines.push(musicTitle);
                    if (musicArtist) lines.push(musicArtist);
                    return;
                }
                var title = block.title ? String(block.title) : String(block.url || '');
                var destination = String(block.url || '');
                if (block.exportLiteral) {
                    title = escapeRecommendationMarkdown(title);
                    destination = escapeMarkdownDestination(destination);
                } else title = title.replace(/\]/g, ' ');
                lines.push('[' + title + '](' + destination + ')');
                if (block.description) lines.push('> ' + (block.exportLiteral ? escapeRecommendationMarkdown(block.description) : String(block.description)));
                return;
            }
            if (block.type === 'status') {
                if (block.text) lines.push('> ' + String(block.text));
                return;
            }
            if (block.type === 'buttons' && Array.isArray(block.buttons)) {
                var labels = block.buttons.map(function (button) {
                    return button && button.label ? '`' + String(button.label) + '`' : '';
                }).filter(Boolean);
                if (labels.length > 0) lines.push(labels.join(' · '));
            }
        });
        return lines.join('\n\n').trim();
    }

    function collectImageDescriptors(message: ExportMessage): ImageDescriptor[] {
        var blocks = getExportBlocks(message);
        if (!Array.isArray(blocks)) return [];
        const result: ImageDescriptor[] = [];
        blocks.forEach(function (block) {
            if (block && block.type === 'image' && block.url) {
                result.push({
                    type: 'image',
                    source: String(block.url),
                    alt: block.alt ? String(block.alt) : ''
                });
            } else if (block && block.type === 'sticker' && block.url) {
                result.push({
                    type: 'image',
                    source: String(block.url),
                    alt: block.label ? String(block.label).trim() : '',
                    isSticker: true
                });
            }
        });
        if (result.length === 0) {
            blocks.some(function (block) {
                if (block.type !== 'link' || !isMusicExportBlock(message, block)) return false;
                var title = block.title ? String(block.title) : '';
                var artist = block.description ? String(block.description) : '';
                result.push({
                    type: 'image',
                    source: getMusicExportCover(block),
                    fallbackSource: MUSIC_EXPORT_PLACEHOLDER_COVER,
                    alt: title + (artist ? ' — ' + artist : '')
                });
                return true;
            });
        }
        return result;
    }

    function getExportReaction(message: ExportMessage): ExportReaction | null {
        var reaction = message && message.reaction;
        if (!message || message.role !== 'user' || message.status === 'sending' || message.status === 'failed'
                || !reaction || typeof reaction.emoji !== 'string' || !reaction.emoji
                || typeof reaction.author !== 'string' || !reaction.author.trim()) return null;
        return { emoji: reaction.emoji, author: reaction.author.trim() };
    }

    function getExportReactionLabel(entry: Pick<ExportEntry, 'reaction'>) {
        return entry.reaction ? translateText(
            'chat.messageReaction', '{{author}} reacted with {{emoji}}', entry.reaction
        ) : '';
    }

    function buildExportEntry(message: ExportMessage): ExportEntry {
        var role = getRoleLabel(message.role);
        var author = message.author ? String(message.author) : '';
        var time = message.time ? String(message.time) : '';
        var header = [author, time].filter(Boolean).join(' · ');
        var avatarUrl = message.avatarUrl ? String(message.avatarUrl) : '';
        if (!avatarUrl && message.role === 'user') {
            avatarUrl = DEFAULT_USER_EXPORT_AVATAR;
        }
        var avatarLabel = message.avatarLabel ? String(message.avatarLabel) : '';
        if (!avatarLabel) {
            avatarLabel = (author || role || '?').trim().slice(0, 2).toUpperCase();
        }
        return {
            id: String(message.id),
            role: role,
            author: author,
            time: time,
            header: header,
            rawRole: message.role,
            reaction: getExportReaction(message),
            avatarUrl: avatarUrl,
            avatarLabel: avatarLabel,
            textContent: extractBlocksPlainText(message),
            markdownContent: blocksToMarkdown(message),
            mediaDescriptors: collectImageDescriptors(message),
            blocks: message.blocks
        };
    }

    // ======================== Format definitions ========================

    function getExportFormats(): FileFormat<ExportFormat>[] {
        return [
            {
                id: 'image',
                extension: 'png',
                mimeType: 'image/png',
                label: translateLabel('chat.exportFormatImage', 'Image')
            },
            {
                id: 'markdown',
                extension: 'md',
                mimeType: 'text/markdown;charset=utf-8',
                label: translateLabel('chat.exportFormatMarkdown', 'Markdown')
            }
        ];
    }

    function getImageExportFormats(): FileFormat<ImageFormat>[] {
        return [
            { id: 'png', extension: 'png', mimeType: 'image/png', quality: undefined,
              label: translateLabel('chat.exportImageFormatPng', 'PNG') },
            { id: 'jpeg', extension: 'jpg', mimeType: 'image/jpeg', quality: 0.92,
              label: translateLabel('chat.exportImageFormatJpeg', 'JPEG') },
            { id: 'webp', extension: 'webp', mimeType: 'image/webp', quality: 0.92,
              label: translateLabel('chat.exportImageFormatWebp', 'WebP') }
        ];
    }

    function getImageExportStyles(): ExportChoice<ImageStyle>[] {
        return [
            { id: 'neko',     label: translateLabel('chat.exportImageStyleNeko',     'N.E.K.O') },
            { id: 'original', label: translateLabel('chat.exportImageStyleOriginal', 'Original') },
            { id: 'poster',   label: translateLabel('chat.exportImageStylePoster',   'Fresh') },
            { id: 'lyrics',   label: translateLabel('chat.exportImageStyleLyrics',   'Lyrics') }
        ];
    }

    function getCurrentExportFormat() {
        var formats = getExportFormats();
        return formats.find(function (f) { return f.id === state.exportFormat; }) || formats[0];
    }

    function getCurrentImageExportFormat() {
        var formats = getImageExportFormats();
        return formats.find(function (f) { return f.id === state.imageExportFormat; }) || formats[0];
    }

    function getCurrentImageExportStyle() {
        var styles = getImageExportStyles();
        return styles.find(function (s) { return s.id === state.imageExportStyle; }) || styles[0];
    }

    function normalizeExportFormatId(formatId?: string) {
        var formats = getExportFormats();
        return (formats.find(function (format) { return format.id === formatId; }) || formats[0]).id;
    }

    function normalizeImageExportStyleId(styleId?: string) {
        var styles = getImageExportStyles();
        return (styles.find(function (style) { return style.id === styleId; }) || styles[0]).id;
    }

    function normalizeImageExportFormatId(formatId?: string) {
        var formats = getImageExportFormats();
        return (formats.find(function (format) { return format.id === formatId; }) || formats[0]).id;
    }

    // ======================== Markdown export ========================

    function buildMarkdownExportDocument(entries: ExportEntry[], now: Date): MarkdownDocument {
        var title = translateLabel('chat.exportFileTitle', 'Project N.E.K.O Conversation Export');
        var generatedAtLabel = translateLabel('chat.exportGeneratedAt', 'Exported At');
        var lines = [
            '# ' + title,
            '',
            generatedAtLabel + ': ' + buildDisplayTimestamp(now),
            ''
        ];
        entries.forEach(function (entry) {
            var headerParts = [];
            if (entry.role) headerParts.push(entry.role);
            if (entry.author && entry.author !== entry.role) headerParts.push(entry.author);
            if (entry.time) headerParts.push(entry.time);
            if (headerParts.length > 0) {
                lines.push('## ' + headerParts.join(' · '));
            }
            if (entry.markdownContent) {
                // A truncated reply must not absorb the next message or reaction.
                lines.push(closeUnfinishedMarkdownFence(entry.markdownContent));
            }
            var reactionLabel = getExportReactionLabel(entry);
            if (reactionLabel) {
                // Keep character names literal in Markdown instead of creating markup.
                reactionLabel = reactionLabel.replace(/\\/g, '\\\\')
                    .replace(/([`*_\[\]<>])/g, '\\$1').replace(/[\r\n]+/g, ' ');
                lines.push('', '> ' + reactionLabel);
            }
            lines.push('');
        });
        var content = lines.join('\n').replace(/\n{3,}/g, '\n\n').trim() + '\n';
        return {
            fileName: getExportBaseFileName(now) + '.md',
            contentType: 'text/markdown;charset=utf-8',
            content: content
        };
    }

    // ======================== Markdown → HTML (preview) ========================

    function getOpeningCodeFence(line: string) {
        var match = line.match(/^\s{0,3}(`{3,}|~{3,})(.*)$/);
        return match && (match[1][0] !== '`' || match[2].indexOf('`') < 0) ? match[1] : null;
    }

    function isClosingCodeFence(line: string, fence: string) {
        var match = line.match(/^\s{0,3}(`{3,}|~{3,})\s*$/);
        return match && match[1][0] === fence[0] && match[1].length >= fence.length;
    }

    function closeUnfinishedMarkdownFence(content: string) {
        let fence: string | null = null;
        String(content).split(/\r?\n/).forEach(function (line) {
            if (fence) {
                if (isClosingCodeFence(line, fence)) fence = null;
            } else fence = getOpeningCodeFence(line);
        });
        return fence ? content + '\n' + fence : content;
    }

    function renderInlineMarkdown(text: string) {
        var source = String(text || '');
        // Protect escaped punctuation until markup parsing is finished, then
        // restore it as HTML-escaped text. Choose a marker absent from the input.
        var marker = '\u0000';
        while (source.indexOf(marker) >= 0) marker += '\u0000';
        const escaped: Array<string | { html: string; literal: string }> = [];
        // Code spans contain literal backslashes and Markdown punctuation.
        // Match an equally sized closing delimiter before processing escapes.
        source = source.replace(/(`+)([\s\S]*?)(\1)(?!`)/g, function (match, _ticks, content: string, _closing, offset: number) {
            if ((offset > 0 && source.charAt(offset - 1) === '`') || content.charAt(0) === '`') return match;
            var backslashes = 0;
            for (var cursor = offset - 1; cursor >= 0 && source.charAt(cursor) === '\\'; cursor -= 1) backslashes += 1;
            if (backslashes % 2) return match;
            escaped.push({ html: '<code>' + escapeHtml(content) + '</code>', literal: escapeHtml(match) });
            return marker + (escaped.length - 1) + ';';
        });
        source = source.replace(/\\([\x21-\x2f\x3a-\x40\x5b-\x60\x7b-\x7e])/g, function (_, literal) {
            escaped.push(escapeHtml(literal));
            return marker + (escaped.length - 1) + ';';
        });
        function restoreEscapes(value: string, literalCode?: boolean) {
            return value.replace(new RegExp(marker + '(\\d+);', 'g'), function (_, index) {
                var item = escaped[Number(index)];
                return typeof item === 'string' ? item : (literalCode ? item.literal : item.html);
            });
        }
        source = escapeHtml(source);
        // Validate the final destination; placeholders must not hide its protocol.
        // images first (they look like links) – only emit src/href for safe URLs
        source = source.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, function (_, alt, url) {
            var destination = restoreEscapes(url, true);
            var safeUrl = isSafeUrl(destination) ? destination : '';
            return '<img src="' + safeUrl + '" alt="' + alt + '">';
        });
        source = source.replace(/\[([^\]]+)\]\(([^)]+)\)/g, function (_, label, url) {
            var destination = restoreEscapes(url, true);
            if (!isSafeUrl(destination)) return label;
            return '<a href="' + destination + '" target="_blank" rel="noopener noreferrer">' + label + '</a>';
        });
        source = source.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
        source = source.replace(/(^|[^\*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
        return restoreEscapes(source);
    }

    function renderMarkdownAsHtml(markdownContent: string) {
        var lines = String(markdownContent || '').split(/\r?\n/);
        const html: string[] = [];
        let paragraphBuffer: string[] = [];
        var inList = false;
        let codeFence: string | null = null;
        let codeLines: string[] = [];

        function flushCode() {
            html.push('<pre><code>' + escapeHtml(codeLines.join('\n')) + '</code></pre>');
            codeLines = [];
            codeFence = null;
        }

        function flushParagraph() {
            if (paragraphBuffer.length === 0) return;
            html.push('<p>' + renderInlineMarkdown(paragraphBuffer.join(' ')) + '</p>');
            paragraphBuffer = [];
        }
        function closeList() {
            if (inList) { html.push('</ul>'); inList = false; }
        }

        for (var i = 0; i < lines.length; i += 1) {
            var line = lines[i];
            if (codeFence) {
                if (isClosingCodeFence(line, codeFence)) flushCode();
                else codeLines.push(line);
                continue;
            }
            var openingFence = getOpeningCodeFence(line);
            if (openingFence) {
                flushParagraph(); closeList();
                codeFence = openingFence;
                continue;
            }
            if (line.trim() === '') { flushParagraph(); closeList(); continue; }
            var headingMatch = line.match(/^(#{1,6})\s+(.+)$/);
            if (headingMatch) {
                flushParagraph(); closeList();
                var level = headingMatch[1].length;
                html.push('<h' + level + '>' + renderInlineMarkdown(headingMatch[2]) + '</h' + level + '>');
                continue;
            }
            var quoteMatch = line.match(/^>\s?(.*)$/);
            if (quoteMatch) {
                flushParagraph(); closeList();
                html.push('<blockquote>' + renderInlineMarkdown(quoteMatch[1]) + '</blockquote>');
                continue;
            }
            var listMatch = line.match(/^[-*+]\s+(.+)$/);
            if (listMatch) {
                flushParagraph();
                if (!inList) { html.push('<ul>'); inList = true; }
                html.push('<li>' + renderInlineMarkdown(listMatch[1]) + '</li>');
                continue;
            }
            paragraphBuffer.push(line);
        }
        flushParagraph();
        closeList();
        if (codeFence) flushCode();

        return html.join('\n');
    }

    function buildMarkdownPreviewDocument(markdownContent: string) {
        var bodyHtml = renderMarkdownAsHtml(markdownContent);
        var css = [
            'html,body{margin:0;padding:0;background:#fafbfc;color:#1f2933;',
            'font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;',
            'font-size:14px;line-height:1.7;}',
            'html{color-scheme:light;scrollbar-width:none;}',
            'html::-webkit-scrollbar,body::-webkit-scrollbar{width:0;height:0;background:transparent;}',
            'html::-webkit-scrollbar-track,body::-webkit-scrollbar-track,html::-webkit-scrollbar-corner,body::-webkit-scrollbar-corner{background:transparent;}',
            '.neko-md-scrollbar-thumb{position:fixed;right:5px;top:0;width:4px;min-height:24px;border-radius:999px;background:rgba(89,101,120,0.5);opacity:0;pointer-events:none;z-index:10;transition:opacity 0.16s ease;}',
            'html.neko-md-scrollbar-visible .neko-md-scrollbar-thumb{opacity:1;}',
            '.preview-wrap{max-width:780px;margin:0 auto;padding:28px 32px;}',
            '.preview-wrap h1{font-size:1.72rem;padding-bottom:0.32em;border-bottom:1px solid #e2e8f0;margin-top:0;}',
            '.preview-wrap h2{font-size:1.3rem;margin-top:1.4em;color:#334155;}',
            '.preview-wrap h3{font-size:1.1rem;}',
            '.preview-wrap p{margin:0.75em 0;}',
            '.preview-wrap blockquote{border-left:3px solid #94a3b8;margin:0.75em 0;padding:0.2em 0.8em;color:#475569;background:#f1f5f9;}',
            '.preview-wrap code{background:#f1f5f9;padding:0.1em 0.35em;border-radius:4px;font-family:"SFMono-Regular",Consolas,"Liberation Mono",monospace;font-size:0.92em;}',
            '.preview-wrap ul{padding-left:1.4em;}',
            '.preview-wrap img{max-width:100%;height:auto;border-radius:6px;margin:0.5em 0;}',
            '.preview-wrap a{color:#2563eb;text-decoration:none;}',
            '.preview-wrap a:hover{text-decoration:underline;}',
            '[data-theme="dark"],[data-theme="dark"] body{color-scheme:dark;background:#111827;color:#e5e7eb;}',
            '[data-theme="dark"] .neko-md-scrollbar-thumb{background:rgba(210,222,240,0.38);}',
            '[data-theme="dark"] .preview-wrap h1{border-color:#374151;}',
            '[data-theme="dark"] .preview-wrap h2{color:#cbd5e1;}',
            '[data-theme="dark"] .preview-wrap blockquote{background:#1f2937;color:#9ca3af;border-color:#4b5563;}',
            '[data-theme="dark"] .preview-wrap code{background:#1f2937;}',
            '[data-theme="dark"] .preview-wrap a{color:#93c5fd;}',
            '@media (prefers-color-scheme:dark){html:not([data-theme]),html:not([data-theme]) body{color-scheme:dark;background:#111827;color:#e5e7eb;}html:not([data-theme]) .neko-md-scrollbar-thumb{background:rgba(210,222,240,0.38);}html:not([data-theme]) .preview-wrap h1{border-color:#374151;}html:not([data-theme]) .preview-wrap h2{color:#cbd5e1;}html:not([data-theme]) .preview-wrap blockquote{background:#1f2937;color:#9ca3af;border-color:#4b5563;}html:not([data-theme]) .preview-wrap code{background:#1f2937;}}'
        ].join('');
        var script = [
            '<script>',
            '(function(){',
            'var root=document.documentElement;',
            'var thumb=document.createElement("div");',
            'thumb.className="neko-md-scrollbar-thumb";',
            'document.body.appendChild(thumb);',
            'var timer=null;',
            'function update(){',
            'var scroller=document.scrollingElement||root;',
            'var scrollable=scroller.scrollHeight-window.innerHeight;',
            'if(scrollable<=1){thumb.style.display="none";return false;}',
            'thumb.style.display="block";',
            'var viewport=window.innerHeight;',
            'var height=Math.max(24,Math.round((viewport/scroller.scrollHeight)*viewport));',
            'var top=Math.round((scroller.scrollTop/scrollable)*(viewport-height));',
            'thumb.style.height=height+"px";',
            'thumb.style.transform="translateY("+top+"px)";',
            'return true;',
            '}',
            'function show(){',
            'if(!update())return;',
            'root.classList.add("neko-md-scrollbar-visible");',
            'if(timer)window.clearTimeout(timer);',
            'timer=window.setTimeout(function(){root.classList.remove("neko-md-scrollbar-visible");},760);',
            '}',
            'window.addEventListener("resize",update,{passive:true});',
            'window.addEventListener("scroll",show,{passive:true});',
            'window.addEventListener("wheel",show,{passive:true});',
            'window.addEventListener("touchmove",show,{passive:true});',
            'window.addEventListener("keydown",function(event){',
            'if(["ArrowDown","ArrowUp","PageDown","PageUp","Home","End"," "].indexOf(event.key)!==-1)show();',
            '});',
            '}());',
            '</script>'
        ].join('');
        return '<!DOCTYPE html><html lang="' + escapeHtml(document.documentElement.lang || 'en')
            + '"' + getPreviewThemeAttributesHtml() + '><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'
            + escapeHtml(translateLabel('chat.exportFileTitle', 'Project N.E.K.O Conversation Export'))
            + '</title><style>' + css + '</style></head><body><div class="preview-wrap">'
            + bodyHtml + '</div>' + script + '</body></html>';
    }

    // ======================== Image export — shared utilities ========================

    function blobToDataUrl(blob: Blob): Promise<string> {
        return new Promise(function (resolve, reject) {
            var reader = new FileReader();
            reader.onload = function () { resolve(String(reader.result || '')); };
            reader.onerror = function () { reject(reader.error || new Error('Failed to read blob.')); };
            reader.readAsDataURL(blob);
        });
    }

    function canvasToBlob(canvas: HTMLCanvasElement, mimeType: string, quality?: number): Promise<Blob> {
        return new Promise(function (resolve, reject) {
            canvas.toBlob(function (value) {
                if (value) resolve(value);
                else reject(new Error('Failed to encode image.'));
            }, mimeType, quality);
        });
    }

    function loadImageElement(source: string, timeoutMs?: number): Promise<HTMLImageElement> {
        if (timeoutMs === undefined) timeoutMs = 10000;
        return new Promise(function (resolve, reject) {
            var image = new Image();
            let timer: ReturnType<typeof setTimeout> | null = null;
            function cleanup() {
                if (timer) { clearTimeout(timer); timer = null; }
                image.onload = null;
                image.onerror = null;
            }
            image.crossOrigin = 'anonymous';
            image.decoding = 'async';
            image.onload = function () { cleanup(); resolve(image); };
            image.onerror = function () { cleanup(); reject(new Error('Failed to load image asset.')); };
            if (timeoutMs > 0) {
                timer = setTimeout(function () {
                    cleanup();
                    image.src = '';
                    reject(new Error('Image load timed out after ' + timeoutMs + 'ms.'));
                }, timeoutMs);
            }
            image.src = source;
        });
    }

    async function inlineImageSourceToDataUrl(source: string) {
        if (!source) throw new Error('Image source missing.');
        if (/^data:/i.test(source)) return source;
        var controller = new AbortController();
        var timeout = setTimeout(function () { controller.abort(); }, 5000);
        try {
            var response = await fetch(source, { mode: 'cors', signal: controller.signal });
            clearTimeout(timeout);
            if (!response.ok) throw new Error('Image fetch failed: HTTP ' + response.status);
            return await blobToDataUrl(await response.blob());
        } catch (error) {
            clearTimeout(timeout);
            // Fall back to direct URL (may still work cross-origin if CORS-allowed)
            return source;
        }
    }

    function loadExportImageDescriptor(descriptor: ImageDescriptor) {
        return inlineImageSourceToDataUrl(descriptor.source)
            .then(loadImageElement)
            .catch(function (error) {
                var fallbackSource = descriptor.fallbackSource;
                if (!fallbackSource || fallbackSource === descriptor.source) throw error;
                return inlineImageSourceToDataUrl(fallbackSource).then(loadImageElement);
            });
    }

    async function resolveImageEntryMedia(entries: ExportEntry[]): Promise<ImageEntry[]> {
        const cache = new Map<string, Promise<HTMLImageElement | null>>();
        const resolved: ImageEntry[] = [];
        for (var i = 0; i < entries.length; i += 1) {
            var entry = entries[i];
            var mediaList = entry.mediaDescriptors || [];
            const imageDescriptors: ImageDescriptor[] = [];
            const promises: Array<Promise<HTMLImageElement | null>> = [];
            var avatarPromise = null;
            if (entry.avatarUrl) {
                avatarPromise = cache.get('avatar:' + entry.avatarUrl);
                if (!avatarPromise) {
                    avatarPromise = inlineImageSourceToDataUrl(entry.avatarUrl)
                        .then(loadImageElement)
                        .catch(function (error) {
                            logExportError('resolveImageEntryAvatar', error);
                            return null;
                        });
                    cache.set('avatar:' + entry.avatarUrl, avatarPromise);
                }
            }
            for (var j = 0; j < mediaList.length; j += 1) {
                var descriptor = mediaList[j];
                if (!descriptor || descriptor.type !== 'image') continue;
                var key = descriptor.source || descriptor.alt || ('image-' + i + '-' + j);
                var promise = cache.get(key);
                if (!promise) {
                    promise = loadExportImageDescriptor(descriptor)
                        .catch(function (error) {
                            logExportError('resolveImageEntryMedia', error);
                            return null;
                        });
                    cache.set(key, promise);
                }
                imageDescriptors.push(descriptor);
                promises.push(promise);
            }
            var images = await Promise.all(promises);
            const loaded: LoadedMedia[] = [];
            for (var k = 0; k < images.length; k += 1) {
                const image = images[k];
                if (image) {
                    loaded.push({
                        type: 'image',
                        image,
                        alt: imageDescriptors[k].alt,
                        isSticker: !!imageDescriptors[k].isSticker
                    });
                } else if (imageDescriptors[k].isSticker) {
                    var stickerFallback = imageDescriptors[k].alt ? String(imageDescriptors[k].alt) : '';
                    loaded.push({
                        type: 'note',
                        text: '[' + translateLabel('chat.exportStickerLabel', 'Sticker')
                            + (stickerFallback ? ': ' + stickerFallback : '') + ']'
                    });
                } else {
                    loaded.push({
                        type: 'note',
                        text: (imageDescriptors[k].alt ? imageDescriptors[k].alt + ' — ' : '')
                            + translateLabel('chat.exportImageLabel', 'Image')
                    });
                }
            }
            var stickerOnlyEntry = Array.isArray(entry.blocks) && entry.blocks.length > 0
                && entry.blocks.every(function (b) { return b && b.type === 'sticker'; });
            // 每张贴纸在 loaded 中均已由图片或失败 note 表示时清空原文本，避免成功/失败双份标签
            var allStickersRepresented = stickerOnlyEntry
                && entry.blocks.every(function (b) { return !!(b && b.type === 'sticker' && b.url); })
                && loaded.length >= entry.blocks.length;
            var avatarImage = avatarPromise ? await avatarPromise : null;
            resolved.push({
                id: entry.id,
                role: entry.role,
                author: entry.author,
                time: entry.time,
                rawRole: entry.rawRole,
                avatarLabel: entry.avatarLabel,
                avatarImage: avatarImage,
                textContent: allStickersRepresented ? '' : entry.textContent,
                reaction: entry.reaction,
                media: loaded
            });
            if ((i + 1) % 2 === 0) await waitForNextPaint();
        }
        return resolved;
    }

    function isDarkTheme() {
        return document.documentElement
            && document.documentElement.getAttribute('data-theme') === 'dark';
    }

    // 同一种底上的哪套配色（样式库的 data-nk-palette）；默认配色没有这个属性
    function getPreviewPalette(): string {
        return document.documentElement && document.documentElement.getAttribute('data-nk-palette') || '';
    }

    function getPreviewThemeAttributesHtml() {
        var palette = getPreviewPalette();
        return (isDarkTheme() ? ' data-theme="dark" class="dark"' : ' data-theme="light"')
            + (palette ? ' data-nk-palette="' + escapeHtml(palette) + '"' : '');
    }

    function applyPreviewThemeToDocument(doc: Document) {
        if (!doc || !doc.documentElement) return;
        if (isDarkTheme()) {
            doc.documentElement.setAttribute('data-theme', 'dark');
            doc.documentElement.classList.add('dark');
        } else {
            doc.documentElement.setAttribute('data-theme', 'light');
            doc.documentElement.classList.remove('dark');
        }
        var palette = getPreviewPalette();
        if (palette) doc.documentElement.setAttribute('data-nk-palette', palette);
        else doc.documentElement.removeAttribute('data-nk-palette');
    }

    // Canvas helpers: wrap text to a max width and return array of lines.
    function drawingContext(canvas: HTMLCanvasElement): DrawingContext {
        const context = canvas.getContext('2d');
        if (!context) throw new Error('Canvas 2D context is unavailable.');
        return context;
    }

    function wrapTextLines(ctx: DrawingContext, text: string, maxWidth: number) {
        const result: string[] = [];
        var paragraphs = String(text || '').split(/\n/);
        paragraphs.forEach(function (paragraph) {
            if (paragraph.length === 0) { result.push(''); return; }
            var current = '';
            for (var i = 0; i < paragraph.length; i += 1) {
                var ch = paragraph[i];
                var candidate = current + ch;
                if (ctx.measureText(candidate).width > maxWidth && current.length > 0) {
                    result.push(current);
                    current = ch;
                } else {
                    current = candidate;
                }
            }
            if (current.length > 0) result.push(current);
        });
        return result.length > 0 ? result : [''];
    }

    function drawWrappedText(ctx: DrawingContext, lines: string[], x: number, y: number, lineHeight: number) {
        lines.forEach(function (line, index) {
            ctx.fillText(line, x, y + index * lineHeight);
        });
        return y + lines.length * lineHeight;
    }

    function drawWrappedTextAligned(ctx: DrawingContext, lines: string[], x: number, y: number, lineHeight: number, align: 'left' | 'right', maxWidth: number) {
        var resolvedAlign = align === 'right' ? 'right' : 'left';
        var width = Number.isFinite(maxWidth) ? maxWidth : 0;
        lines.forEach(function (line, index) {
            var drawX = x;
            if (resolvedAlign === 'right' && width > 0) {
                drawX = x + width - ctx.measureText(line).width;
            }
            ctx.fillText(line, drawX, y + index * lineHeight);
        });
        return y + lines.length * lineHeight;
    }

    function drawRoundedRect(ctx: DrawingContext, x: number, y: number, width: number, height: number, radius: number) {
        var r = Math.max(0, Math.min(radius, Math.min(width, height) / 2));
        ctx.beginPath();
        ctx.moveTo(x + r, y);
        ctx.lineTo(x + width - r, y);
        ctx.quadraticCurveTo(x + width, y, x + width, y + r);
        ctx.lineTo(x + width, y + height - r);
        ctx.quadraticCurveTo(x + width, y + height, x + width - r, y + height);
        ctx.lineTo(x + r, y + height);
        ctx.quadraticCurveTo(x, y + height, x, y + height - r);
        ctx.lineTo(x, y + r);
        ctx.quadraticCurveTo(x, y, x + r, y);
        ctx.closePath();
    }

    function fitImageToWidth(image: HTMLImageElement, maxWidth: number, maxHeight: number) {
        if (!image || !image.width || !image.height) return { width: 0, height: 0 };
        var ratio = Math.min(maxWidth / image.width, 1);
        var w = image.width * ratio;
        var h = image.height * ratio;
        if (h > maxHeight) {
            var ratio2 = maxHeight / h;
            w = w * ratio2;
            h = h * ratio2;
        }
        return { width: Math.max(1, Math.round(w)), height: Math.max(1, Math.round(h)) };
    }

    function drawAvatarCircle(ctx: DrawingContext, x: number, y: number, size: number, options: AvatarStyle = {}) {
        options = options || {};
        var radius = size / 2;
        var image = options.image || null;
        var label = String(options.label || '?').trim().slice(0, 2) || '?';
        var background = options.background || '#e5e7eb';
        var textColor = options.textColor || '#111827';
        var borderColor = options.borderColor || 'rgba(255,255,255,0.4)';

        ctx.save();
        ctx.beginPath();
        ctx.arc(x + radius, y + radius, radius, 0, Math.PI * 2);
        ctx.closePath();
        ctx.clip();
        if (image) {
            try {
                ctx.drawImage(image, x, y, size, size);
            } catch (_) {
                ctx.fillStyle = background;
                ctx.fillRect(x, y, size, size);
            }
        } else {
            ctx.fillStyle = background;
            ctx.fillRect(x, y, size, size);
        }
        ctx.restore();

        ctx.save();
        ctx.strokeStyle = borderColor;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.arc(x + radius, y + radius, Math.max(0, radius - 0.75), 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();

        if (!image) {
            ctx.save();
            ctx.font = '700 ' + Math.max(12, Math.floor(size * 0.38)) + 'px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
            ctx.fillStyle = textColor;
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(label, x + radius, y + radius + 1);
            ctx.restore();
        }
    }

    // ======================== Image export — 4 styles ========================
    //
    // Each renderer takes `resolvedEntries` (the output of resolveImageEntryMedia)
    // and returns a Promise<HTMLCanvasElement>. A shared prerender pass computes
    // layout, and a final draw pass paints the pixels.

    function getNekoTheme() {
        var dark = isDarkTheme();
        return {
            pageTop: dark ? '#111c27' : '#e9f8ff',
            pageMid: dark ? '#14283a' : '#f7fcff',
            pageBot: dark ? '#0d1722' : '#d9f0ff',
            panel: dark ? 'rgba(19,31,44,0.94)' : 'rgba(255,255,255,0.94)',
            panelBorder: dark ? 'rgba(119,197,255,0.20)' : 'rgba(92,184,242,0.24)',
            panelShadow: dark ? 'rgba(0,0,0,0.45)' : 'rgba(35,122,177,0.16)',
            headerBandTop: dark ? 'rgba(51,132,191,0.22)' : 'rgba(213,244,255,0.96)',
            headerBandBot: dark ? 'rgba(41,103,154,0.06)' : 'rgba(255,255,255,0.82)',
            title: dark ? '#f3fbff' : '#0f3d57',
            textPrimary: dark ? '#eaf7ff' : '#153243',
            textSecondary: dark ? '#a9c6d8' : '#5f7f91',
            accentStrong: dark ? '#9ee5ff' : '#1586c8',
            accentSoft: dark ? 'rgba(83,183,238,0.18)' : 'rgba(87,190,243,0.15)',
            assistantCard: dark ? 'rgba(25,45,62,0.94)' : '#f8fdff',
            userCard: dark ? 'rgba(28,52,70,0.94)' : '#ffffff',
            cardBorder: dark ? 'rgba(121,200,255,0.16)' : 'rgba(66,159,214,0.16)',
            innerBubble: dark ? 'rgba(10,22,32,0.30)' : 'rgba(239,249,255,0.88)',
            assistantAccent: dark ? '#76d4ff' : '#2498d5',
            userAccent: dark ? '#a5d8ff' : '#4f8fd8',
            assistantAvatar: dark ? '#193f5b' : '#dff5ff',
            userAvatar: dark ? '#1e365a' : '#e7f1ff',
            assistantAvatarText: dark ? '#dff7ff' : '#0f6388',
            userAvatarText: dark ? '#eaf4ff' : '#295f9b'
        };
    }

    function getPosterTheme() {
        var dark = isDarkTheme();
        return {
            gradientTop: dark ? '#1e1b4b' : '#fff3bf',
            gradientMid: dark ? '#312e81' : '#ffd6e7',
            gradientBot: dark ? '#4c1d95' : '#ffb4d4',
            textPrimary: dark ? '#fff8e7' : '#1f2937',
            textSecondary: dark ? '#e5e7eb' : '#5b6472',
            headerAccent: dark ? '#f9a8d4' : '#db2777',
            assistantCard: dark ? 'rgba(50,22,45,0.82)' : 'rgba(255,247,251,0.95)',
            assistantBorder: dark ? 'rgba(244,114,182,0.34)' : 'rgba(236,72,153,0.30)',
            assistantText: dark ? '#ffb3d1' : '#be185d',
            assistantMeta: dark ? 'rgba(255,205,226,0.84)' : '#be5b8f',
            userCard: dark ? 'rgba(64,50,18,0.82)' : 'rgba(255,251,235,0.95)',
            userBorder: dark ? 'rgba(250,204,21,0.30)' : 'rgba(245,158,11,0.32)',
            userText: dark ? '#ffe082' : '#9a6700',
            userMeta: dark ? 'rgba(255,234,158,0.82)' : '#a67c12'
        };
    }

    function getLyricsTheme() {
        return {
            backgroundTop: '#0a1018',
            backgroundBot: '#182636',
            glowA: 'rgba(104,198,255,0.18)',
            glowB: 'rgba(77,236,188,0.12)',
            card: 'rgba(9,16,24,0.68)',
            cardBorder: 'rgba(255,255,255,0.08)',
            badgeBg: 'rgba(104,198,255,0.14)',
            badgeText: '#8fdcff',
            title: '#f4fbff',
            lyricAssistant: '#f8fdff',
            lyricUser: 'rgba(218,229,239,0.72)',
            meta: 'rgba(219,236,248,0.72)',
            roleAssistant: 'rgba(255,255,255,0.92)',
            roleUser: 'rgba(196,214,226,0.8)'
        };
    }

    function getOriginalTheme() {
        var dark = isDarkTheme();
        return {
            pageTop: dark ? '#10161d' : '#edf3f7',
            pageBot: dark ? '#171f29' : '#dfe9ef',
            headerBg: dark ? '#2a2a2a' : '#f7f8fa',
            headerText: dark ? 'rgba(255,255,255,0.9)' : 'rgba(0,0,0,0.9)',
            contentBg: dark ? 'rgba(25,25,25,0.8)' : 'rgba(249,249,249,0.9)',
            assistantBubble: dark ? 'rgba(42,123,196,0.25)' : 'rgba(68,183,254,0.18)',
            assistantText: dark ? '#e0e0e0' : '#333333',
            userBubble: dark ? '#2a7bc4' : '#44b7fe',
            userText: '#ffffff',
            metaText: dark ? '#8b95a1' : '#64748b',
            border: dark ? 'rgba(255,255,255,0.06)' : 'rgba(0,0,0,0.06)'
        };
    }

    // ----- Shared body layout measurement -----

    function measureEntryBody(
        ctx: DrawingContext, entry: ImageEntry, bodyFont: string, bodyLineHeight: number,
        maxWidth: number, includeImages: boolean, maxImageHeight?: number,
    ) {
        ctx.font = bodyFont;
        const segments: DrawSegment[] = [];
        var height = 0;
        var widthUsed = 0;

        if (entry.textContent) {
            var lines = wrapTextLines(ctx, entry.textContent, maxWidth);
            segments.push({ kind: 'text', lines: lines, lineHeight: bodyLineHeight });
            height += lines.length * bodyLineHeight;
            lines.forEach(function (line) {
                widthUsed = Math.max(widthUsed, ctx.measureText(line).width);
            });
        }

        if (includeImages && entry.media && entry.media.length > 0) {
            entry.media.forEach(function (item) {
                if (item.type === 'image') {
                    var size = item.isSticker
                        ? fitImageToWidth(item.image, Math.min(maxWidth, 96), 96)
                        : fitImageToWidth(item.image, maxWidth, maxImageHeight || 240);
                    segments.push({ kind: 'image', width: size.width, height: size.height, image: item.image });
                    height += size.height + 8;
                    widthUsed = Math.max(widthUsed, size.width);
                } else if (item.type === 'note' && item.text) {
                    var noteLines = wrapTextLines(ctx, item.text, maxWidth);
                    segments.push({ kind: 'note', lines: noteLines, lineHeight: bodyLineHeight });
                    height += noteLines.length * bodyLineHeight + 4;
                    noteLines.forEach(function (line) {
                        widthUsed = Math.max(widthUsed, ctx.measureText(line).width);
                    });
                }
            });
        }

        var reactionLabel = getExportReactionLabel(entry);
        if (reactionLabel) {
            var reactionLines = wrapTextLines(ctx, reactionLabel, maxWidth);
            segments.push({ kind: 'note', lines: reactionLines, lineHeight: bodyLineHeight });
            height += reactionLines.length * bodyLineHeight + 4;
            reactionLines.forEach(function (line) {
                widthUsed = Math.max(widthUsed, ctx.measureText(line).width);
            });
        }

        return { segments: segments, height: height, width: Math.ceil(widthUsed) };
    }

    function drawSegments(
        ctx: DrawingContext, segments: DrawSegment[], x: number, y: number,
        options: { noteColor?: string; align?: 'left' | 'right'; maxWidth?: number } = {},
    ) {
        options = options || {};
        var noteColor = options.noteColor;
        const textAlign = options.align === 'right' ? 'right' : 'left';
        const maxWidth = typeof options.maxWidth === 'number' && Number.isFinite(options.maxWidth) ? options.maxWidth : 0;
        segments.forEach(function (segment) {
            if (segment.kind === 'text') {
                y = drawWrappedTextAligned(ctx, segment.lines, x, y, segment.lineHeight, textAlign, maxWidth);
            } else if (segment.kind === 'image') {
                var imageX = x;
                if (textAlign === 'right' && maxWidth > 0) {
                    imageX = x + Math.max(0, maxWidth - segment.width);
                }
                try { ctx.drawImage(segment.image, imageX, y, segment.width, segment.height); }
                catch (_) { /* draw failed, skip */ }
                y += segment.height + 8;
            } else if (segment.kind === 'note') {
                if (noteColor) {
                    var prev = ctx.fillStyle;
                    ctx.fillStyle = noteColor;
                    y = drawWrappedTextAligned(ctx, segment.lines, x, y, segment.lineHeight, textAlign, maxWidth) + 4;
                    ctx.fillStyle = prev;
                } else {
                    y = drawWrappedTextAligned(ctx, segment.lines, x, y, segment.lineHeight, textAlign, maxWidth) + 4;
                }
            }
        });
        return y;
    }

    // ----- Style: neko (mobile chat share card) -----

    async function renderNekoStyleCanvas(resolvedEntries: ImageEntry[], now: Date) {
        var theme = getNekoTheme();
        var dark = isDarkTheme();
        var scale = 2;
        var width = 430;
        var panelRadius = 24;
        var headerHeight = 82;
        var footerHeight = 46;
        var contentPaddingX = 22;
        var contentTopGap = 18;
        var contentBottomGap = 16;
        var groupGap = 18;
        var avatarSize = 36;
        var avatarGap = 9;
        var bubblePaddingX = 15;
        var bubblePaddingY = 12;
        var bubbleRadius = 18;
        var entryGap = 10;
        var metaHeight = 18;
        var maxBubbleWidth = width - contentPaddingX * 2 - avatarSize - avatarGap - 30;
        var maxBodyWidth = maxBubbleWidth - bubblePaddingX * 2;
        var minBubbleWidth = 76;
        var maxImageHeight = 190;
        var brandFont = '800 22px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var metaFont = '700 11px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var bodyFont = '400 15px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var footerFont = '600 11px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var emptyFont = '600 14px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var bodyLineHeight = 23;
        var appIcon = await loadImageElement('/static/neko_192.png', 2500).catch(function () { return null; });
        var yuiAvatar = await loadImageElement('/static/default/card_faces/YUI.png', 2500).catch(function () { return null; });

        function getSide(entry: ImageEntry): SpeakerGroup['side'] {
            return entry && entry.rawRole === 'user' ? 'user' : 'assistant';
        }

        function getSpeakerName(group: SpeakerGroup) {
            var first = group.entries[0] || {};
            if (group.side === 'assistant') {
                return first.author || 'YUI';
            }
            return first.author || first.role || 'Human';
        }

        function getGroupTime(group: SpeakerGroup) {
            var times = group.entries.map(function (entry) {
                return entry && entry.time ? entry.time : '';
            }).filter(Boolean);
            if (times.length === 0) return '';
            return times[0];
        }

        function fitMetaText(ctx: DrawingContext, text: string, maxWidth: number) {
            text = String(text || '');
            if (!text || ctx.measureText(text).width <= maxWidth) return text;
            var suffix = '...';
            var limit = Math.max(0, maxWidth - ctx.measureText(suffix).width);
            var value = text;
            while (value.length > 0 && ctx.measureText(value).width > limit) {
                value = value.slice(0, -1);
            }
            return value ? value + suffix : suffix;
        }

        function drawCoverImage(ctx: DrawingContext, image: HTMLImageElement, x: number, y: number, width: number, height: number) {
            var imageWidth = image.naturalWidth || image.width || 0;
            var imageHeight = image.naturalHeight || image.height || 0;
            if (!imageWidth || !imageHeight) return false;
            var ratio = Math.max(width / imageWidth, height / imageHeight);
            var sourceWidth = width / ratio;
            var sourceHeight = height / ratio;
            var sourceX = Math.max(0, (imageWidth - sourceWidth) / 2);
            var sourceY = Math.max(0, (imageHeight - sourceHeight) / 2);
            ctx.drawImage(image, sourceX, sourceY, sourceWidth, sourceHeight, x, y, width, height);
            return true;
        }

        function drawFitImage(ctx: DrawingContext, image: HTMLImageElement, x: number, y: number, width: number, height: number) {
            var imageWidth = image.naturalWidth || image.width || 0;
            var imageHeight = image.naturalHeight || image.height || 0;
            if (!imageWidth || !imageHeight) return false;
            var ratio = Math.min(width / imageWidth, height / imageHeight);
            var drawWidth = imageWidth * ratio;
            var drawHeight = imageHeight * ratio;
            ctx.drawImage(image, x + (width - drawWidth) / 2, y + (height - drawHeight) / 2, drawWidth, drawHeight);
            return true;
        }

        function drawAvatarTile(ctx: DrawingContext, x: number, y: number, size: number, options: AvatarStyle = {}) {
            options = options || {};
            var image = options.image || null;
            var label = String(options.label || '?').trim().slice(0, 2) || '?';
            var background = options.background || '#e5f4ff';
            var textColor = options.textColor || '#1f5f86';
            var radius = 11;

            ctx.save();
            drawRoundedRect(ctx, x, y, size, size, radius);
            ctx.clip();
            ctx.fillStyle = background;
            ctx.fillRect(x, y, size, size);
            if (image) {
                try { drawCoverImage(ctx, image, x, y, size, size); }
                catch (_) {}
            }
            ctx.restore();

            if (!image) {
                ctx.save();
                ctx.font = '800 ' + Math.max(12, Math.floor(size * 0.34)) + 'px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
                ctx.fillStyle = textColor;
                ctx.textAlign = 'center';
                ctx.textBaseline = 'middle';
                ctx.fillText(label, x + size / 2, y + size / 2 + 0.5);
                ctx.restore();
            }

            ctx.strokeStyle = options.borderColor || 'rgba(255,255,255,0.92)';
            ctx.lineWidth = 1;
            drawRoundedRect(ctx, x + 0.5, y + 0.5, size - 1, size - 1, radius);
            ctx.stroke();
        }

        function buildGroups(entries: ImageEntry[]) {
            const groups: SpeakerGroup[] = [];
            entries.forEach(function (entry) {
                var side = getSide(entry);
                var current = groups.length > 0 ? groups[groups.length - 1] : null;
                if (current && current.side === side) {
                    current.entries.push(entry);
                } else {
                    groups.push({ side: side, entries: [entry] });
                }
            });
            return groups;
        }

        var groups = buildGroups(resolvedEntries);

        // Measurement pass
        var measureCanvas = document.createElement('canvas');
        var measureCtx = drawingContext(measureCanvas);
        measureCtx.font = bodyFont;
        var measuredGroups = groups.map(function (group) {
            var contentWidth = 0;
            var contentHeight = 0;
            var items = group.entries.map(function (entry, index) {
                var body = measureEntryBody(
                    measureCtx,
                    entry,
                    bodyFont,
                    bodyLineHeight,
                    maxBodyWidth,
                    true,
                    maxImageHeight
                );
                var itemHeight = Math.max(body.height, bodyLineHeight);
                contentWidth = Math.max(contentWidth, body.width);
                contentHeight += itemHeight;
                if (index > 0) contentHeight += entryGap;
                return { entry: entry, body: body, itemHeight: itemHeight };
            });
            var bubbleWidth = Math.max(
                minBubbleWidth,
                Math.min(maxBubbleWidth, Math.ceil(contentWidth + bubblePaddingX * 2))
            );
            var bubbleHeight = bubblePaddingY * 2 + contentHeight;
            var height = metaHeight + 8 + Math.max(avatarSize, bubbleHeight);
            return {
                group: group,
                items: items,
                bubbleWidth: bubbleWidth,
                bubbleHeight: bubbleHeight,
                height: height
            };
        });

        var timelineHeight = measuredGroups.reduce(function (sum, group, index) {
            return sum + group.height + (index > 0 ? groupGap : 0);
        }, 0);
        if (timelineHeight === 0) timelineHeight = 86;
        var totalHeight = Math.max(
            620,
            headerHeight + contentTopGap + timelineHeight + contentBottomGap + footerHeight
        );
        var footerTop = totalHeight - footerHeight;

        var canvas = document.createElement('canvas');
        canvas.width = width * scale;
        canvas.height = totalHeight * scale;
        var ctx = drawingContext(canvas);
        ctx.scale(scale, scale);
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = 'high';
        ctx.textBaseline = 'top';

        ctx.save();
        drawRoundedRect(ctx, 0, 0, width, totalHeight, panelRadius);
        ctx.clip();
        var background = ctx.createLinearGradient(0, 0, 0, totalHeight);
        background.addColorStop(0, dark ? '#112233' : '#fbfdff');
        background.addColorStop(0.55, dark ? '#142a3d' : '#f4fbff');
        background.addColorStop(1, dark ? '#102031' : '#f8fdff');
        ctx.fillStyle = background;
        ctx.fillRect(0, 0, width, totalHeight);

        var headerBand = ctx.createLinearGradient(0, 0, 0, headerHeight);
        headerBand.addColorStop(0, theme.headerBandTop);
        headerBand.addColorStop(1, theme.headerBandBot);
        ctx.fillStyle = headerBand;
        ctx.fillRect(0, 0, width, headerHeight);
        ctx.strokeStyle = dark ? 'rgba(126,204,255,0.12)' : 'rgba(48,151,210,0.12)';
        ctx.beginPath();
        ctx.moveTo(contentPaddingX, headerHeight - 0.5);
        ctx.lineTo(width - contentPaddingX, headerHeight - 0.5);
        ctx.stroke();
        ctx.restore();

        ctx.strokeStyle = theme.panelBorder;
        ctx.lineWidth = 1;
        drawRoundedRect(ctx, 0.5, 0.5, width - 1, totalHeight - 1, panelRadius);
        ctx.stroke();

        var headerX = contentPaddingX;
        var iconSize = 38;
        var headerY = 22;
        if (appIcon) {
            try { drawFitImage(ctx, appIcon, headerX, headerY - 1, iconSize, iconSize); }
            catch (_) {}
        } else {
            ctx.fillStyle = theme.accentSoft;
            drawRoundedRect(ctx, headerX, headerY - 1, iconSize, iconSize, 11);
            ctx.fill();
            ctx.font = '800 18px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif';
            ctx.fillStyle = theme.accentStrong;
            ctx.textAlign = 'center';
            ctx.fillText('N', headerX + iconSize / 2, headerY + 8);
            ctx.textAlign = 'left';
        }

        ctx.font = brandFont;
        ctx.fillStyle = theme.title;
        ctx.fillText('NEKO', headerX + iconSize + 11, headerY + 6);

        var messageY = headerHeight + contentTopGap;
        if (measuredGroups.length === 0) {
            ctx.font = emptyFont;
            ctx.fillStyle = theme.textSecondary;
            ctx.textAlign = 'center';
            ctx.fillText(translateLabel('chat.exportNoMessages', 'No messages selected'), width / 2, messageY + 28);
            ctx.textAlign = 'left';
        }

        measuredGroups.forEach(function (measuredGroup, index) {
            if (index > 0) messageY += groupGap;
            var group = measuredGroup.group;
            var isUser = group.side === 'user';
            var firstEntry = group.entries[0] || {};
            var avatarImage = firstEntry.avatarImage || (!isUser ? yuiAvatar : null);
            var avatarX = isUser
                ? width - contentPaddingX - avatarSize
                : contentPaddingX;
            var bubbleX = isUser
                ? avatarX - avatarGap - measuredGroup.bubbleWidth
                : avatarX + avatarSize + avatarGap;
            var bubbleY = messageY + metaHeight + 8;
            var bubbleTextX = bubbleX + bubblePaddingX;
            var bubbleInnerWidth = measuredGroup.bubbleWidth - bubblePaddingX * 2;
            var speaker = getSpeakerName(group);
            var timeText = getGroupTime(group);
            var metaText = [speaker, timeText].filter(Boolean).join(' ');

            ctx.font = metaFont;
            ctx.fillStyle = theme.textSecondary;
            ctx.textAlign = isUser ? 'right' : 'left';
            ctx.fillText(
                fitMetaText(ctx, metaText, measuredGroup.bubbleWidth),
                isUser ? bubbleX + measuredGroup.bubbleWidth : bubbleX,
                messageY
            );
            ctx.textAlign = 'left';

            drawAvatarTile(ctx, avatarX, bubbleY, avatarSize, {
                image: avatarImage,
                label: firstEntry.avatarLabel || speaker,
                background: isUser ? theme.userAvatar : theme.assistantAvatar,
                textColor: isUser ? theme.userAvatarText : theme.assistantAvatarText,
                borderColor: isUser ? 'rgba(101,155,210,0.20)' : 'rgba(67,166,218,0.22)'
            });

            ctx.save();
            ctx.shadowColor = dark ? 'rgba(0,0,0,0.20)' : 'rgba(42,128,181,0.08)';
            ctx.shadowBlur = 10;
            ctx.shadowOffsetY = 3;
            ctx.fillStyle = isUser
                ? (dark ? 'rgba(64,126,185,0.92)' : '#dff1ff')
                : (dark ? 'rgba(26,48,66,0.96)' : '#ffffff');
            drawRoundedRect(ctx, bubbleX, bubbleY, measuredGroup.bubbleWidth, measuredGroup.bubbleHeight, bubbleRadius);
            ctx.fill();
            ctx.restore();

            ctx.strokeStyle = isUser
                ? (dark ? 'rgba(166,215,255,0.18)' : 'rgba(64,150,214,0.18)')
                : (dark ? 'rgba(125,203,255,0.14)' : 'rgba(55,154,210,0.14)');
            ctx.lineWidth = 1;
            drawRoundedRect(ctx, bubbleX + 0.5, bubbleY + 0.5, measuredGroup.bubbleWidth - 1, measuredGroup.bubbleHeight - 1, bubbleRadius);
            ctx.stroke();

            var bodyY = bubbleY + bubblePaddingY;
            measuredGroup.items.forEach(function (item, itemIndex) {
                if (itemIndex > 0) bodyY += entryGap;
                ctx.font = bodyFont;
                ctx.fillStyle = isUser
                    ? (dark ? '#f5fbff' : '#153243')
                    : theme.textPrimary;
                drawSegments(
                    ctx,
                    item.body.segments,
                    bubbleTextX,
                    bodyY,
                    {
                        noteColor: isUser
                            ? (dark ? 'rgba(230,245,255,0.78)' : '#557a92')
                            : theme.textSecondary,
                        align: isUser ? 'right' : 'left',
                        maxWidth: bubbleInnerWidth
                    }
                );
                bodyY += item.itemHeight;
            });

            messageY += measuredGroup.height;
        });

        ctx.strokeStyle = dark ? 'rgba(126,204,255,0.10)' : 'rgba(48,151,210,0.10)';
        ctx.beginPath();
        ctx.moveTo(contentPaddingX, footerTop + 0.5);
        ctx.lineTo(width - contentPaddingX, footerTop + 0.5);
        ctx.stroke();

        ctx.font = footerFont;
        ctx.fillStyle = theme.textSecondary;
        ctx.textAlign = 'center';
        ctx.fillText('N.E.K.O / ' + buildDisplayTimestamp(now), width / 2, footerTop + 16);
        ctx.textAlign = 'left';

        return canvas;
    }

    // ----- Style: original (chat-app mockup) -----

    async function renderOriginalStyleCanvas(resolvedEntries: ImageEntry[], _now: Date) {
        var theme = getOriginalTheme();
        var scale = 2;
        var width = 520;
        var outerPadding = 30;
        var panelRadius = 12;
        var headerHeight = 52;
        var contentPaddingX = 16;
        var messageGap = 12;
        var bubblePaddingX = 14;
        var bubblePaddingY = 10;
        var bubbleRadius = 14;
        var bodyLineHeight = 22;
        var bodyFont = '400 15px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var headerFont = '600 15px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var metaFont = '400 11px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var panelWidth = width - outerPadding * 2;
        var contentWidth = panelWidth - contentPaddingX * 2;
        var bubbleMaxWidth = Math.floor(contentWidth * 0.78);

        // measurement
        var measureCanvas = document.createElement('canvas');
        var measureCtx = drawingContext(measureCanvas);
        measureCtx.font = bodyFont;
        var measured = resolvedEntries.map(function (entry) {
            var body = measureEntryBody(
                measureCtx, entry, bodyFont, bodyLineHeight,
                bubbleMaxWidth - bubblePaddingX * 2, true, 200
            );
            var bubbleHeight = bubblePaddingY * 2 + body.height + 16;  // extra for meta row
            return { entry: entry, body: body, bubbleHeight: bubbleHeight };
        });
        var messagesHeight = measured.reduce(function (sum, m) {
            return sum + m.bubbleHeight + messageGap;
        }, 0);
        var contentHeight = messagesHeight + 24;
        var totalPanelHeight = headerHeight + contentHeight + 16;
        var totalHeight = outerPadding * 2 + totalPanelHeight;

        var canvas = document.createElement('canvas');
        canvas.width = width * scale;
        canvas.height = totalHeight * scale;
        var ctx = drawingContext(canvas);
        ctx.scale(scale, scale);
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = 'high';

        // backdrop gradient
        var bgGradient = ctx.createLinearGradient(0, 0, 0, totalHeight);
        bgGradient.addColorStop(0, theme.pageTop);
        bgGradient.addColorStop(1, theme.pageBot);
        ctx.fillStyle = bgGradient;
        ctx.fillRect(0, 0, width, totalHeight);

        // panel
        var panelX = outerPadding;
        var panelY = outerPadding;
        ctx.save();
        ctx.shadowColor = 'rgba(0,0,0,0.12)';
        ctx.shadowBlur = 18;
        ctx.shadowOffsetY = 6;
        ctx.fillStyle = theme.contentBg;
        drawRoundedRect(ctx, panelX, panelY, panelWidth, totalPanelHeight, panelRadius);
        ctx.fill();
        ctx.restore();
        ctx.strokeStyle = theme.border;
        ctx.lineWidth = 1;
        drawRoundedRect(ctx, panelX + 0.5, panelY + 0.5, panelWidth - 1, totalPanelHeight - 1, panelRadius);
        ctx.stroke();

        // header
        ctx.save();
        ctx.beginPath();
        drawRoundedRect(ctx, panelX, panelY, panelWidth, headerHeight, panelRadius);
        ctx.clip();
        ctx.fillStyle = theme.headerBg;
        ctx.fillRect(panelX, panelY, panelWidth, headerHeight);
        ctx.restore();
        ctx.strokeStyle = theme.border;
        ctx.beginPath();
        ctx.moveTo(panelX, panelY + headerHeight + 0.5);
        ctx.lineTo(panelX + panelWidth, panelY + headerHeight + 0.5);
        ctx.stroke();
        ctx.font = headerFont;
        ctx.fillStyle = theme.headerText;
        ctx.textBaseline = 'middle';
        ctx.fillText(translateLabel('chat.title', 'Chat'), panelX + contentPaddingX, panelY + headerHeight / 2);
        ctx.textBaseline = 'top';

        // messages
        var messageY = panelY + headerHeight + 16;
        measured.forEach(function (m) {
            var entry = m.entry;
            var isUser = entry.rawRole === 'user';
            var bubbleWidth = bubbleMaxWidth;
            var bubbleX = isUser
                ? (panelX + panelWidth - contentPaddingX - bubbleWidth)
                : (panelX + contentPaddingX);

            // bubble
            ctx.fillStyle = isUser ? theme.userBubble : theme.assistantBubble;
            drawRoundedRect(ctx, bubbleX, messageY, bubbleWidth, m.bubbleHeight, bubbleRadius);
            ctx.fill();

            // meta (author + time)
            ctx.font = metaFont;
            ctx.fillStyle = isUser
                ? 'rgba(255,255,255,0.85)'
                : theme.metaText;
            var metaText = [entry.author, entry.time].filter(Boolean).join(' · ');
            ctx.fillText(metaText, bubbleX + bubblePaddingX, messageY + bubblePaddingY);

            // body
            ctx.font = bodyFont;
            ctx.fillStyle = isUser ? theme.userText : theme.assistantText;
            drawSegments(
                ctx,
                m.body.segments,
                bubbleX + bubblePaddingX,
                messageY + bubblePaddingY + 14,
                { noteColor: isUser ? 'rgba(255,255,255,0.8)' : theme.metaText }
            );

            messageY += m.bubbleHeight + messageGap;
        });

        return canvas;
    }

    // ----- Style: poster (hero gradient) -----

    async function renderPosterStyleCanvas(resolvedEntries: ImageEntry[], now: Date) {
        var theme = getPosterTheme();
        var scale = 2;
        var width = 760;
        var padding = 42;
        var heroHeight = 200;
        var cardPadding = 22;
        var cardGap = 18;
        var titleFont = '800 42px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var kickerFont = '700 14px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var authorFont = '700 16px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var bodyFont = '500 17px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var metaFont = '500 12px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
        var bodyLineHeight = 28;
        var avatarSize = 34;
        var avatarGap = 12;
        var maxTrackWidth = width - padding * 2;
        var cardMaxWidth = Math.floor(maxTrackWidth * 0.82);
        var cardMinWidth = 200;
        var cardInnerMaxWidth = cardMaxWidth - cardPadding * 2;
        var contentMaxWidth = Math.floor(cardInnerMaxWidth * 0.88);
        var overlapDepth = 28;

        var measureCanvas = document.createElement('canvas');
        var measureCtx = drawingContext(measureCanvas);
        var measured = resolvedEntries.map(function (entry) {
            measureCtx.font = bodyFont;
            var body = measureEntryBody(measureCtx, entry, bodyFont, bodyLineHeight, contentMaxWidth, true, 240);
            measureCtx.font = authorFont;
            var authorWidth = measureCtx.measureText(entry.author || entry.role || '').width;
            measureCtx.font = metaFont;
            var metaWidth = measureCtx.measureText([entry.role, entry.time].filter(Boolean).join(' · ')).width;
            var headerTextWidth = Math.max(authorWidth, metaWidth);
            var bodyWidth = Math.max(0, body.width || 0);
            var headerWidth = avatarSize + avatarGap + headerTextWidth;
            var innerWidth = Math.max(bodyWidth, headerWidth);
            var cardWidth = Math.max(cardMinWidth, Math.min(cardMaxWidth, Math.ceil(innerWidth + cardPadding * 2)));
            var cardHeight = cardPadding * 2 + 30 + 6 + body.height;
            return { entry: entry, body: body, cardHeight: cardHeight, cardWidth: cardWidth };
        });
        const layouts: Array<{
            entry: ImageEntry; body: ReturnType<typeof measureEntryBody>; isUser: boolean;
            cardX: number; cardY: number; cardW: number; cardH: number;
        }> = [];
        var cursorY = heroHeight;
        var maxBottom = heroHeight;
        measured.forEach(function (m, index) {
            var isUser = m.entry.rawRole === 'user';
            var cardX = isUser
                ? (padding + maxTrackWidth - m.cardWidth)
                : padding;
            var cardY = cursorY;
            if (index > 0) {
                var prev = layouts[index - 1];
                if (prev && prev.isUser !== isUser) {
                    var overlap = Math.min(overlapDepth, Math.floor(Math.min(prev.cardH, m.cardHeight) * 0.24));
                    cardY = Math.max(heroHeight, cardY - overlap);
                }
            }
            var layout = {
                entry: m.entry,
                body: m.body,
                isUser: isUser,
                cardX: cardX,
                cardY: cardY,
                cardW: m.cardWidth,
                cardH: m.cardHeight
            };
            layouts.push(layout);
            cursorY = cardY + m.cardHeight + cardGap;
            maxBottom = Math.max(maxBottom, cardY + m.cardHeight);
        });
        var decorIcons = await Promise.all([
            loadImageElement('/static/icons/paw_ui.png', 4000).catch(function () { return null; }),
            loadImageElement('/static/icons/chat_bubble.png', 4000).catch(function () { return null; }),
            loadImageElement('/static/icons/star.png', 4000).catch(function () { return null; }),
            loadImageElement('/static/icons/cat_icon.png', 4000).catch(function () { return null; })
        ]);
        var pawIcon = decorIcons[0];
        var bubbleIcon = decorIcons[1];
        var starIcon = decorIcons[2];
        var catIcon = decorIcons[3];
        var footerBlock = 50;
        var totalHeight = maxBottom + padding + footerBlock;

        var canvas = document.createElement('canvas');
        canvas.width = width * scale;
        canvas.height = totalHeight * scale;
        var ctx = drawingContext(canvas);
        ctx.scale(scale, scale);
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = 'high';

        // gradient background
        var bg = ctx.createLinearGradient(0, 0, width, totalHeight);
        bg.addColorStop(0, theme.gradientTop);
        bg.addColorStop(0.5, theme.gradientMid);
        bg.addColorStop(1, theme.gradientBot);
        ctx.fillStyle = bg;
        ctx.fillRect(0, 0, width, totalHeight);

        // hero area
        ctx.font = kickerFont;
        ctx.fillStyle = theme.headerAccent;
        ctx.textBaseline = 'top';
        ctx.fillText(
            translateLabel('chat.exportPosterSubtitle', 'Shared from N.E.K.O').toUpperCase(),
            padding, padding
        );
        ctx.font = titleFont;
        ctx.fillStyle = theme.textPrimary;
        var title = translateLabel('chat.exportPosterTitle', 'Conversation Highlights');
        var titleLines = wrapTextLines(ctx, title, width - padding * 2);
        drawWrappedText(ctx, titleLines, padding, padding + 30, 48);

        if (pawIcon) {
            ctx.save();
            ctx.globalAlpha = 0.95;
            ctx.drawImage(pawIcon, padding + 250, padding - 6, 28, 28);
            ctx.restore();
        }
        if (starIcon) {
            ctx.save();
            ctx.globalAlpha = 0.82;
            ctx.drawImage(starIcon, padding + 292, padding + 18, 18, 18);
            ctx.restore();
        }
        if (bubbleIcon) {
            ctx.save();
            ctx.globalAlpha = 0.18;
            ctx.drawImage(bubbleIcon, width - padding - 88, padding + 6, 52, 52);
            ctx.restore();
        }
        if (catIcon) {
            ctx.save();
            ctx.globalAlpha = 0.16;
            ctx.drawImage(catIcon, width - padding - 132, padding + 56, 78, 78);
            ctx.restore();
        }

        ctx.font = '500 14px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif';
        ctx.fillStyle = theme.textSecondary;
        ctx.fillText(buildDisplayTimestamp(now), padding, padding + 30 + titleLines.length * 48 + 4);

        // cards
        layouts.forEach(function (layout) {
            var entry = layout.entry;
            var isUser = layout.isUser;
            var cardX = layout.cardX;
            var cardY = layout.cardY;
            var cardW = layout.cardW;
            var cardH = layout.cardH;
            var maxInnerWidth = Math.max(0, cardW - cardPadding * 2);
            var textMaxWidth = Math.max(64, Math.min(Math.max(0, layout.body.width || 0), maxInnerWidth));
            if (!layout.body.width) {
                textMaxWidth = maxInnerWidth;
            }
            var textX = isUser
                ? (cardX + cardW - cardPadding - textMaxWidth)
                : (cardX + cardPadding);
            var avatarX = isUser
                ? (cardX + cardW - cardPadding - avatarSize)
                : textX;
            var avatarY = cardY + cardPadding - 2;
            var authorAnchorX = isUser
                ? (avatarX - avatarGap)
                : (avatarX + avatarSize + avatarGap);

            ctx.save();
            ctx.shadowColor = 'rgba(0,0,0,0.15)';
            ctx.shadowBlur = 18;
            ctx.shadowOffsetY = 6;
            ctx.fillStyle = isUser ? theme.userCard : theme.assistantCard;
            drawRoundedRect(ctx, cardX, cardY, cardW, cardH, 16);
            ctx.fill();
            ctx.restore();
            ctx.strokeStyle = isUser ? theme.userBorder : theme.assistantBorder;
            ctx.lineWidth = 1;
            drawRoundedRect(ctx, cardX + 0.5, cardY + 0.5, cardW - 1, cardH - 1, 16);
            ctx.stroke();

            drawAvatarCircle(ctx, avatarX, avatarY, avatarSize, {
                image: layout.entry.avatarImage,
                label: layout.entry.avatarLabel || layout.entry.author || layout.entry.role,
                background: isUser ? 'rgba(255,232,163,0.95)' : 'rgba(255,210,228,0.95)',
                textColor: isUser ? '#8a5a00' : '#9f1853',
                borderColor: isUser ? theme.userBorder : theme.assistantBorder
            });

            // author
            ctx.font = authorFont;
            ctx.fillStyle = isUser ? theme.userText : theme.assistantText;
            ctx.textAlign = isUser ? 'right' : 'left';
            ctx.fillText(
                entry.author || entry.role || '',
                authorAnchorX,
                cardY + cardPadding
            );

            // meta
            ctx.font = metaFont;
            ctx.fillStyle = isUser ? theme.userMeta : theme.assistantMeta;
            ctx.textAlign = isUser ? 'right' : 'left';
            ctx.fillText(
                [entry.role, entry.time].filter(Boolean).join(' · '),
                authorAnchorX,
                cardY + cardPadding + 20
            );

            // body
            ctx.font = bodyFont;
            ctx.fillStyle = isUser ? theme.userText : theme.assistantText;
            ctx.textAlign = 'left';
            drawSegments(
                ctx,
                layout.body.segments,
                textX,
                cardY + cardPadding + 40,
                {
                    noteColor: isUser ? theme.userMeta : theme.assistantMeta,
                    align: isUser ? 'right' : 'left',
                    maxWidth: textMaxWidth
                }
            );
        });

        // footer
        ctx.font = '700 12px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif';
        ctx.fillStyle = theme.headerAccent;
        ctx.textAlign = 'center';
        ctx.fillText('N.E.K.O.', width / 2, totalHeight - 34);
        ctx.textAlign = 'start';

        return canvas;
    }

    // ----- Style: lyrics (dark poetic layout) -----

    async function renderLyricsStyleCanvas(resolvedEntries: ImageEntry[], now: Date) {
        var theme = getLyricsTheme();
        var scale = 2;
        var width = 1024;
        var outerPadding = 42;
        var frameRadius = 28;
        var headerPaddingX = 52;
        var headerPaddingTop = 42;
        var headerPaddingBottom = 30;
        var listPadding = 42;
        var cardGap = 26;
        var lyricLineHeight = 44;
        var noteLineHeight = 22;
        var frameWidth = width - outerPadding * 2;

        var titleFont = '700 32px "Segoe UI",Arial,sans-serif';
        var metaFont = '600 14px "Segoe UI",Arial,sans-serif';
        var kickerFont = '700 11px "Segoe UI",Arial,sans-serif';
        var roleFont = '700 12px "Segoe UI",Arial,sans-serif';
        var lyricAssistantFont = '700 32px "Segoe UI",Arial,sans-serif';
        var lyricUserFont = '600 26px "Segoe UI",Arial,sans-serif';
        var noteFont = '500 15px "Segoe UI",Arial,sans-serif';

        var textMaxWidth = frameWidth - listPadding * 2;

        var measureCanvas = document.createElement('canvas');
        var measureCtx = drawingContext(measureCanvas);

        var measured = resolvedEntries.map(function (entry) {
            var isAssistant = entry.rawRole !== 'user';
            measureCtx.font = isAssistant ? lyricAssistantFont : lyricUserFont;
            var lyricLines = entry.textContent ? wrapTextLines(measureCtx, entry.textContent, textMaxWidth) : [];
            let noteLines: string[] = [];
            const images: SizedImage[] = [];
            if (entry.media && entry.media.length > 0) {
                measureCtx.font = noteFont;
                entry.media.forEach(function (m) {
                    if (m.type === 'note' && m.text) {
                        noteLines = noteLines.concat(wrapTextLines(measureCtx, m.text, textMaxWidth));
                    } else if (m.type === 'image') {
                        var size = m.isSticker
                            ? fitImageToWidth(m.image, Math.min(textMaxWidth, 96), 96)
                            : fitImageToWidth(m.image, textMaxWidth, 300);
                        images.push({ image: m.image, width: size.width, height: size.height });
                    }
                });
            }
            var reactionLabel = getExportReactionLabel(entry);
            if (reactionLabel) {
                measureCtx.font = noteFont;
                noteLines = noteLines.concat(wrapTextLines(measureCtx, reactionLabel, textMaxWidth));
            }
            var imagesHeight = images.reduce(function (sum, image) {
                return sum + image.height + 12;
            }, 0);
            var blockHeight = 24  // role
                + lyricLines.length * lyricLineHeight
                + imagesHeight
                + noteLines.length * noteLineHeight + (noteLines.length > 0 ? 8 : 0)
                + 12;  // bottom gap
            return {
                entry: entry,
                isAssistant: isAssistant,
                lyricLines: lyricLines,
                images: images,
                noteLines: noteLines,
                blockHeight: blockHeight
            };
        });

        measureCtx.font = titleFont;
        var title = translateLabel('chat.exportFileTitle', 'Project N.E.K.O Conversation Export');
        var titleLines = wrapTextLines(measureCtx, title, frameWidth - headerPaddingX * 2);
        var headerHeight = headerPaddingTop + titleLines.length * 40 + 12 + 20 + headerPaddingBottom;

        var listHeight = measured.reduce(function (sum, m) { return sum + m.blockHeight + cardGap; }, 0);
        var frameHeight = headerHeight + listHeight + listPadding;
        var totalHeight = outerPadding * 2 + frameHeight;

        var canvas = document.createElement('canvas');
        canvas.width = width * scale;
        canvas.height = totalHeight * scale;
        var ctx = drawingContext(canvas);
        ctx.scale(scale, scale);
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = 'high';

        // background
        var bg = ctx.createLinearGradient(0, 0, 0, totalHeight);
        bg.addColorStop(0, theme.backgroundTop);
        bg.addColorStop(1, theme.backgroundBot);
        ctx.fillStyle = bg;
        ctx.fillRect(0, 0, width, totalHeight);

        // ambient glows
        var glow1 = ctx.createRadialGradient(width * 0.2, totalHeight * 0.25, 0, width * 0.2, totalHeight * 0.25, 520);
        glow1.addColorStop(0, theme.glowA);
        glow1.addColorStop(1, 'rgba(0,0,0,0)');
        ctx.fillStyle = glow1;
        ctx.fillRect(0, 0, width, totalHeight);
        var glow2 = ctx.createRadialGradient(width * 0.85, totalHeight * 0.8, 0, width * 0.85, totalHeight * 0.8, 520);
        glow2.addColorStop(0, theme.glowB);
        glow2.addColorStop(1, 'rgba(0,0,0,0)');
        ctx.fillStyle = glow2;
        ctx.fillRect(0, 0, width, totalHeight);

        // frame
        ctx.fillStyle = theme.card;
        drawRoundedRect(ctx, outerPadding, outerPadding, frameWidth, frameHeight, frameRadius);
        ctx.fill();
        ctx.strokeStyle = theme.cardBorder;
        drawRoundedRect(ctx, outerPadding + 0.5, outerPadding + 0.5, frameWidth - 1, frameHeight - 1, frameRadius);
        ctx.stroke();

        // header content
        ctx.textBaseline = 'top';
        ctx.font = kickerFont;
        ctx.fillStyle = theme.badgeText;
        var kicker = translateLabel('chat.exportPosterSubtitle', 'Shared from N.E.K.O').toUpperCase();
        var kickerX = outerPadding + headerPaddingX;
        var kickerY = outerPadding + headerPaddingTop;
        // badge background
        var kickerW = ctx.measureText(kicker).width + 20;
        ctx.fillStyle = theme.badgeBg;
        drawRoundedRect(ctx, kickerX - 10, kickerY - 6, kickerW, 22, 11);
        ctx.fill();
        ctx.fillStyle = theme.badgeText;
        ctx.fillText(kicker, kickerX, kickerY);

        ctx.font = titleFont;
        ctx.fillStyle = theme.title;
        drawWrappedText(ctx, titleLines, kickerX, kickerY + 28, 40);

        ctx.font = metaFont;
        ctx.fillStyle = theme.meta;
        ctx.fillText(buildDisplayTimestamp(now),
            kickerX, kickerY + 28 + titleLines.length * 40 + 8);

        // divider
        var dividerY = outerPadding + headerHeight;
        ctx.strokeStyle = theme.cardBorder;
        ctx.beginPath();
        ctx.moveTo(outerPadding + listPadding, dividerY);
        ctx.lineTo(outerPadding + frameWidth - listPadding, dividerY);
        ctx.stroke();

        // entries
        var y = dividerY + 24;
        measured.forEach(function (m) {
            var entry = m.entry;
            var isAssistant = m.isAssistant;
            var textX = outerPadding + listPadding;

            ctx.font = roleFont;
            ctx.fillStyle = isAssistant ? theme.roleAssistant : theme.roleUser;
            ctx.fillText(((entry.role || '') + (entry.time ? ' · ' + entry.time : '')).toUpperCase(),
                textX, y);
            y += 20;

            ctx.font = isAssistant ? lyricAssistantFont : lyricUserFont;
            ctx.fillStyle = isAssistant ? theme.lyricAssistant : theme.lyricUser;
            drawWrappedText(ctx, m.lyricLines, textX, y, lyricLineHeight);
            y += m.lyricLines.length * lyricLineHeight;

            m.images.forEach(function (image) {
                ctx.drawImage(image.image, textX, y, image.width, image.height);
                y += image.height + 12;
            });

            if (m.noteLines.length > 0) {
                ctx.font = noteFont;
                ctx.fillStyle = theme.meta;
                y += 6;
                drawWrappedText(ctx, m.noteLines, textX, y, noteLineHeight);
                y += m.noteLines.length * noteLineHeight;
            }

            y += cardGap - 12;
        });

        return canvas;
    }

    async function renderImageCanvas(resolvedEntries: ImageEntry[], styleId: ImageStyle, now: Date) {
        if (styleId === 'original') return renderOriginalStyleCanvas(resolvedEntries, now);
        if (styleId === 'poster') return renderPosterStyleCanvas(resolvedEntries, now);
        if (styleId === 'lyrics') return renderLyricsStyleCanvas(resolvedEntries, now);
        return renderNekoStyleCanvas(resolvedEntries, now);
    }

    async function buildImageExportDocument(entries: ExportEntry[], now: Date): Promise<ImageDocument> {
        var style = getCurrentImageExportStyle();
        var format = getCurrentImageExportFormat();
        var resolved = await resolveImageEntryMedia(entries);
        var canvas = await renderImageCanvas(resolved, style.id, now);

        var blob;
        try {
            blob = await canvasToBlob(canvas, format.mimeType, format.quality);
        } catch (error) {
            throw new Error(translateText(
                'chat.exportImageFormatUnsupported',
                format.label + ' export is not supported in the current environment.',
                { format: format.label }
            ));
        }
        var previewBlob;
        try {
            previewBlob = await canvasToBlob(canvas, 'image/png');
        } catch (error) {
            previewBlob = blob;
        }

        return {
            fileName: getExportBaseFileName(now) + '-' + style.id + '.' + format.extension,
            contentType: format.mimeType,
            content: blob,
            previewBlob: previewBlob,
            width: canvas.width,
            height: canvas.height
        };
    }

    // ======================== Dispatcher ========================

    function buildExportDocument(entries: ExportEntry[], formatId: 'markdown'): Promise<MarkdownDocument>;
    function buildExportDocument(entries: ExportEntry[], formatId: 'image'): Promise<ImageDocument>;
    function buildExportDocument(entries: ExportEntry[], formatId: ExportFormat): Promise<ExportDocument>;
    async function buildExportDocument(entries: ExportEntry[], formatId: ExportFormat): Promise<ExportDocument> {
        var now = new Date();
        if (formatId === 'markdown') {
            return buildMarkdownExportDocument(entries, now);
        }
        return buildImageExportDocument(entries, now);
    }

    // ======================== Download + copy ========================

    async function downloadExportFile(fileName: string, content: string | Blob, contentType: string, preferredHostWindow?: PreviewWindow) {
        var blob = content instanceof Blob
            ? content
            : new Blob([content], { type: contentType });
        // The preview popup is the active tab when the user clicks Download.
        // Anchoring the <a download> in the opener's document means the
        // synthetic click fires from a backgrounded tab, which mobile browsers
        // silently drop for image-sized blobs (markdown sometimes slips
        // through). Place the anchor in the popup's realm so the download
        // inherits the same user-activation context as the tap.
        var hostWindow = preferredHostWindow || window;
        if (!preferredHostWindow) {
            try {
                if (state.previewWindow && !state.previewWindow.closed && state.previewWindow.document) {
                    hostWindow = state.previewWindow;
                }
            } catch (_) {
                hostWindow = window;
            }
        }
        const saving = saveExportBlob(hostWindow, fileName, blob);
        const result = hostWindow === window ? await saving : await waitForPreviewSave(hostWindow, saving);
        if (result === 'completed') {
            showToast('chat.exportSuccess', 'Conversation exported successfully');
        } else if (result === 'interrupted') {
            showToast('chat.exportActionFailed', 'Export failed. Please try again.', 4000);
        }
    }

    async function waitForPreviewSave(preview: PreviewWindow, saving: Promise<DownloadResult>): Promise<DownloadResult> {
        // A destroyed popup can leave its promises pending forever. Run the
        // close check in the opener, which owns the shared export lock.
        let timer: number | undefined;
        const closed = new Promise<DownloadResult>((resolve) => {
            timer = window.setInterval(() => {
                if (preview.closed || state.previewWindow !== preview) resolve('unknown');
            }, 250);
        });
        try {
            return await Promise.race([saving, closed]);
        } finally {
            window.clearInterval(timer);
        }
    }

    async function saveExportBlob(hostWindow: PreviewWindow, fileName: string, blob: Blob): Promise<DownloadResult> {
        // Electron exposes the picker even in windows where createWritable is denied.
        // Keep its native download dialog and the existing browser fallback.
        const desktop = hostWindow.nekoHost || window.electronShell || /Electron\//i.test(navigator.userAgent);
        if (!desktop && hostWindow.showSaveFilePicker && hostWindow.navigator?.userActivation?.isActive !== false) {
            let handle: FileSystemFileHandle;
            try {
                handle = await hostWindow.showSaveFilePicker({ suggestedName: fileName });
            } catch (error) {
                // The picker can belong to a different window, with its own DOMException.
                const name = error && typeof error === 'object' && 'name' in error ? error.name : '';
                if (name === 'AbortError') return 'cancelled';
                if (name === 'SecurityError' || name === 'NotAllowedError') {
                    return downloadExportBlob(hostWindow, fileName, blob);
                }
                throw error;
            }
            let stream: FileSystemWritableFileStream | undefined;
            try {
                stream = await handle.createWritable();
                await stream.write(blob);
                await stream.close();
                return 'completed';
            } catch (_) {
                try { await stream?.abort(); } catch (_) {}
                return 'interrupted';
            }
        }

        return downloadExportBlob(hostWindow, fileName, blob);
    }

    async function downloadExportBlob(hostWindow: PreviewWindow, fileName: string, blob: Blob): Promise<DownloadResult> {
        var hostDoc = hostWindow.document;
        var hostURL = hostWindow.URL || hostWindow.webkitURL || URL;
        var url = hostURL.createObjectURL(blob);
        var link = hostDoc.createElement('a');
        link.href = url;
        link.download = fileName;
        link.rel = 'noopener';
        link.style.position = 'fixed';
        link.style.left = '-9999px';
        (hostDoc.body || hostDoc.documentElement).appendChild(link);
        try {
            // A click alone cannot confirm a save. Each click gets a fresh URL,
            // including repeated downloads of the same cached preview.
            const result = hostWindow.nekoHost?.waitForBlobDownload?.(url);
            link.click();
            return result ?? 'unknown';
        } finally {
            link.remove();
            setTimeout(function () {
                try { hostURL.revokeObjectURL(url); } catch (_) {}
            }, 1000);
        }
    }

    async function copyTextToClipboard(text: string) {
        var value = String(text || '');
        if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
            try {
                await navigator.clipboard.writeText(value);
                return true;
            } catch (_) { /* fall through */ }
        }
        try {
            var textarea = document.createElement('textarea');
            textarea.value = value;
            textarea.setAttribute('readonly', 'readonly');
            textarea.style.position = 'fixed';
            textarea.style.opacity = '0';
            textarea.style.pointerEvents = 'none';
            textarea.style.left = '-9999px';
            document.body.appendChild(textarea);
            textarea.select();
            var ok = document.execCommand && document.execCommand('copy');
            document.body.removeChild(textarea);
            return !!ok;
        } catch (_) {
            return false;
        }
    }

    async function copyImageToClipboard(blob: Blob) {
        if (!navigator.clipboard || typeof navigator.clipboard.write !== 'function') {
            return false;
        }
        try {
            var pngBlob = blob;
            if (blob.type !== 'image/png') {
                // Clipboard API requires image/png — convert via canvas round-trip
                var img = new Image();
                const loaded = new Promise<Event>(function (resolve, reject) {
                    img.onload = resolve;
                    img.onerror = reject;
                });
                var blobUrl = URL.createObjectURL(blob);
                try {
                    img.src = blobUrl;
                    await loaded;
                    var cvs = document.createElement('canvas');
                    cvs.width = img.naturalWidth;
                    cvs.height = img.naturalHeight;
                    drawingContext(cvs).drawImage(img, 0, 0);
                    pngBlob = await new Promise<Blob>(function (resolve, reject) {
                        cvs.toBlob(function (b) { b ? resolve(b) : reject(new Error('toBlob failed')); }, 'image/png');
                    });
                } finally {
                    URL.revokeObjectURL(blobUrl);
                }
            }
            await navigator.clipboard.write([
                new ClipboardItem({ 'image/png': pngBlob })
            ]);
            return true;
        } catch (_) {
            return false;
        }
    }

    // ======================== Preview cache ========================

    function buildPreviewCacheKey(entries: ExportEntry[], formatId: ExportFormat) {
        var currentFormatId = formatId || getCurrentExportFormat().id;
        var locale = document.documentElement.lang || '';
        var theme = isDarkTheme() ? 'dark' : 'light';
        var signature = (entries || []).map(function (entry) {
            return entry.id + ':' + (entry.textContent || '').length + ':' + (entry.mediaDescriptors ? entry.mediaDescriptors.length : 0)
                + ':' + JSON.stringify(entry.reaction || null);
        }).join('|');
        var imageStyleId = currentFormatId === 'image' ? getCurrentImageExportStyle().id : '';
        var imageFormatId = currentFormatId === 'image' ? getCurrentImageExportFormat().id : '';
        // Markdown 成品里写着配色；图片只分日夜
        var palette = currentFormatId === 'markdown' ? getPreviewPalette() : '';
        return [currentFormatId, imageStyleId, imageFormatId, locale, theme, palette, signature].join('::');
    }

    function revokePreviewPayload(payload: PreviewPayload) {
        if (payload && payload.previewKind === 'image' && payload.previewUrl) {
            URL.revokeObjectURL(payload.previewUrl);
        }
    }

    function clearPreviewCache() {
        state.previewCache.forEach(function (entry) {
            if (entry && entry.payload) revokePreviewPayload(entry.payload);
        });
        state.previewCache.clear();
        state.previewCurrentCacheKey = '';
    }

    function getOrBuildPreviewPayload(entries: ExportEntry[], formatId: 'markdown'): Promise<PreviewResult & { previewKind: 'document' }>;
    function getOrBuildPreviewPayload(entries: ExportEntry[], formatId: 'image'): Promise<PreviewResult & { previewKind: 'image' }>;
    function getOrBuildPreviewPayload(entries: ExportEntry[], formatId?: ExportFormat): Promise<PreviewResult>;
    async function getOrBuildPreviewPayload(entries: ExportEntry[], formatId?: ExportFormat): Promise<PreviewResult> {
        var targetFormatId = formatId || getCurrentExportFormat().id;
        var cacheKey = buildPreviewCacheKey(entries, targetFormatId);
        var cached = state.previewCache.get(cacheKey);
        if (cached && cached.payload) {
            return { cacheKey, ...cached.payload, fromCache: true };
        }
        if (cached && cached.promise) return cached.promise;

        const building: PreviewCacheEntry = {};
        const buildPromise = (async function (): Promise<PreviewResult> {
            var exportData = await buildExportDocument(entries, targetFormatId);
            let payload: PreviewPayload;
            if ('previewBlob' in exportData) {
                payload = {
                    exportData: exportData,
                    previewKind: 'image',
                    previewUrl: URL.createObjectURL(exportData.previewBlob)
                };
            } else {
                payload = {
                    exportData: exportData,
                    previewKind: 'document',
                    previewDocument: buildMarkdownPreviewDocument(exportData.content)
                };
            }
            // 等图片的时候缓存可能已经清过（换了日夜）：那这份就不是这个键该有的内容，不写回去。
            // 清缓存的地方都会同时让旧的渲染作废，这份的图片地址没人再用，当场释放
            if (state.previewCache.get(cacheKey) === building) state.previewCache.set(cacheKey, { payload: payload });
            else revokePreviewPayload(payload);
            return { cacheKey, ...payload, fromCache: false };
        })();

        building.promise = buildPromise;
        state.previewCache.set(cacheKey, building);
        try {
            return await buildPromise;
        } catch (error) {
            if (state.previewCache.get(cacheKey) === building) state.previewCache.delete(cacheKey);
            throw error;
        }
    }

    // ======================== Preview modal ========================

    function createPreviewFrame(doc: Document) {
        var frame = doc.createElement('iframe');
        frame.className = 'chat-export-preview-frame';
        frame.setAttribute('sandbox', 'allow-scripts');
        frame.setAttribute('title', translateLabel('chat.exportPreviewTitle', 'Export Preview'));
        return frame;
    }

    function mountMarkdownPreviewFrame(modal: PreviewModal, previewDocument: string, renderToken: number) {
        var currentFrame = modal.frame;
        var doc = currentFrame.ownerDocument || document;
        var nextFrame = createPreviewFrame(doc);

        nextFrame.addEventListener('load', function () {
            if (
                renderToken !== state.previewRenderToken
                || state.previewModal !== modal
                || modal.frame !== nextFrame
            ) return;
            modal.placeholder.hidden = true;
        }, { once: true });

        // Reusing an iframe after it has been display:none can leave Chromium's
        // srcdoc browsing context blank. Replace it with a visible frame for
        // every Markdown navigation and keep the loading cover until the new
        // document has actually loaded.
        nextFrame.srcdoc = String(previewDocument || '');
        modal.frame = nextFrame;
        modal.previewBody.replaceChild(nextFrame, currentFrame);
    }

    function createPreviewModal(targetDocument: Document) {
        var doc = targetDocument || document;
        var backdrop = doc.createElement('div');
        backdrop.className = 'chat-export-preview-backdrop';
        backdrop.hidden = true;

        var panel = doc.createElement('div');
        panel.className = 'chat-export-preview-panel';
        panel.hidden = true;
        panel.setAttribute('role', 'dialog');
        panel.setAttribute('aria-modal', 'true');

        var header = doc.createElement('div');
        header.className = 'chat-export-preview-header nk-page-header';

        var title = doc.createElement('h2');
        title.className = 'chat-export-preview-title nk-page-header__title';
        title.textContent = translateLabel('chat.exportPreviewTitle', 'Export Preview');

        var summary = doc.createElement('div');
        summary.className = 'chat-export-preview-summary';

        var isStandaloneWindow = !!(doc.body && doc.body.classList.contains('chat-export-window'));
        var windowControls = null;
        let pinButton: HTMLButtonElement | null = null;
        let minimizeButton: HTMLButtonElement | null = null;
        let maximizeButton: HTMLButtonElement | null = null;
        if (isStandaloneWindow) {
            windowControls = doc.createElement('div');
            windowControls.className = 'neko-window-controls chat-export-preview-window-controls';
            pinButton = createWindowControlButton(
                doc,
                'pin',
                'common.pinWindow',
                'Pin Window',
                'neko-window-pin-icon'
            );
            pinButton.hidden = true;
            pinButton.setAttribute('aria-pressed', 'false');
            syncPinButtonLocale(pinButton);
            minimizeButton = createWindowControlButton(
                doc,
                'minimize',
                'common.minimize',
                'Minimize',
                'neko-window-minimize-icon'
            );
            maximizeButton = createWindowControlButton(
                doc,
                'maximize',
                'common.maximize',
                'Maximize',
                'neko-window-maximize-icon'
            );
            windowControls.appendChild(pinButton);
            windowControls.appendChild(minimizeButton);
            windowControls.appendChild(maximizeButton);
        }

        var closeButton = doc.createElement('button');
        closeButton.type = 'button';
        closeButton.className = 'chat-export-preview-close close-btn';
        closeButton.setAttribute('aria-label', translateLabel('common.close', 'Close'));
        closeButton.innerHTML = windowControlIconSvg('x', 'neko-window-close-icon');

        header.appendChild(title);
        header.appendChild(summary);
        if (windowControls) {
            windowControls.appendChild(closeButton);
            header.appendChild(windowControls);
            hydrateWindowControlIcons(doc, windowControls);
        } else {
            header.appendChild(closeButton);
            hydrateWindowControlIcons(doc, closeButton);
        }

        var selectionSection = doc.createElement('div');
        selectionSection.className = 'chat-export-selection-section nk-card';

        var selectionToolbar = doc.createElement('div');
        selectionToolbar.className = 'chat-export-selection-toolbar';

        var selectAllButton = doc.createElement('button');
        selectAllButton.type = 'button';
        selectAllButton.className = 'chat-export-selection-tool nk-btn nk-btn--secondary nk-btn--sm';
        selectAllButton.textContent = translateLabel('chat.exportSelectAll', 'Select All');

        var selectNoneButton = doc.createElement('button');
        selectNoneButton.type = 'button';
        selectNoneButton.className = 'chat-export-selection-tool nk-btn nk-btn--secondary nk-btn--sm';
        selectNoneButton.textContent = translateLabel('chat.exportSelectNone', 'Clear');

        var selectInvertButton = doc.createElement('button');
        selectInvertButton.type = 'button';
        selectInvertButton.className = 'chat-export-selection-tool nk-btn nk-btn--secondary nk-btn--sm';
        selectInvertButton.textContent = translateLabel('chat.exportSelectInvert', 'Invert');

        selectionToolbar.appendChild(selectAllButton);
        selectionToolbar.appendChild(selectNoneButton);
        selectionToolbar.appendChild(selectInvertButton);

        var selectionList = doc.createElement('div');
        selectionList.className = 'chat-export-selection-list';

        selectionSection.appendChild(selectionToolbar);
        selectionSection.appendChild(selectionList);

        var controls = doc.createElement('div');
        controls.className = 'chat-export-preview-controls';

        var formatGroup = doc.createElement('div');
        formatGroup.className = 'chat-export-format-group nk-seg';
        controls.appendChild(formatGroup);

        var imageOptions = doc.createElement('div');
        imageOptions.className = 'chat-export-image-options';
        controls.appendChild(imageOptions);

        var previewBody = doc.createElement('div');
        previewBody.className = 'chat-export-preview-body';

        var frame = createPreviewFrame(doc);
        frame.hidden = true;

        var previewImageWrap = doc.createElement('div');
        previewImageWrap.className = 'chat-export-preview-image-wrap';
        previewImageWrap.hidden = true;
        var previewImage = doc.createElement('img');
        previewImage.className = 'chat-export-preview-image';
        previewImage.alt = translateLabel('chat.exportPreviewTitle', 'Export Preview');
        previewImageWrap.appendChild(previewImage);

        var placeholder = doc.createElement('div');
        placeholder.className = 'chat-export-preview-placeholder';
        placeholder.textContent = translateLabel('chat.exportPreviewLoading', 'Generating preview...');

        previewBody.appendChild(frame);
        previewBody.appendChild(previewImageWrap);
        previewBody.appendChild(placeholder);

        var footer = doc.createElement('div');
        footer.className = 'chat-export-preview-footer';

        var copyButton = doc.createElement('button');
        copyButton.type = 'button';
        copyButton.className = 'chat-export-preview-action chat-export-preview-action-copy nk-btn nk-btn--secondary';
        copyButton.textContent = translateLabel('chat.copyToClipboard', 'Copy to Clipboard');

        var openWindowButton = doc.createElement('button');
        openWindowButton.type = 'button';
        openWindowButton.className = 'chat-export-preview-action chat-export-preview-action-open nk-btn nk-btn--secondary';
        openWindowButton.textContent = translateLabel('chat.previewOpenWindow', 'Open In Window');

        var downloadButton = doc.createElement('button');
        downloadButton.type = 'button';
        downloadButton.className = 'chat-export-preview-action chat-export-preview-action-download chat-export-preview-action-primary nk-btn nk-btn--primary';
        downloadButton.textContent = translateText('chat.confirmExportAs', 'Export {{format}}', {
            format: translateLabel('chat.exportFormatImage', 'Image')
        });

        footer.appendChild(copyButton);
        footer.appendChild(openWindowButton);
        footer.appendChild(downloadButton);

        panel.appendChild(header);
        panel.appendChild(selectionSection);
        panel.appendChild(controls);
        panel.appendChild(previewBody);
        panel.appendChild(footer);

        doc.body.appendChild(backdrop);
        doc.body.appendChild(panel);

        const modal = {
            _localeHandler: null as (() => void) | null,
            backdrop: backdrop,
            panel: panel,
            title: title,
            summary: summary,
            pinButton: pinButton,
            minimizeButton: minimizeButton,
            maximizeButton: maximizeButton,
            closeButton: closeButton,
            selectionToolbar: selectionToolbar,
            selectAllButton: selectAllButton,
            selectNoneButton: selectNoneButton,
            selectInvertButton: selectInvertButton,
            selectionList: selectionList,
            formatGroup: formatGroup,
            imageOptions: imageOptions,
            previewBody: previewBody,
            frame: frame,
            previewImageWrap: previewImageWrap,
            previewImage: previewImage,
            placeholder: placeholder,
            copyButton: copyButton,
            openWindowButton: openWindowButton,
            downloadButton: downloadButton
        };

        closeButton.addEventListener('click', closePreviewModal);
        backdrop.addEventListener('click', closePreviewModal);
        panel.addEventListener('click', function (e) { e.stopPropagation(); });

        selectAllButton.addEventListener('click', function () {
            state.selectedIds.clear();
            var limit = Math.min(state.allMessages.length, MAX_EXPORT_SELECTION);
            for (var i = 0; i < limit; i++) {
                state.selectedIds.add(state.allMessages[i].id);
            }
            if (state.allMessages.length > MAX_EXPORT_SELECTION) {
                showToastMessage(translateText('chat.exportSelectionLimit',
                    'Selection is limited to {{max}} messages.',
                    { max: MAX_EXPORT_SELECTION }), 3000);
            }
            renderSelectionList();
            schedulePreviewRender();
        });
        selectNoneButton.addEventListener('click', function () {
            state.selectedIds.clear();
            renderSelectionList();
            schedulePreviewRender();
        });
        selectInvertButton.addEventListener('click', function () {
            let inverted = new Set<string>();
            state.allMessages.forEach(function (message) {
                if (!state.selectedIds.has(message.id)) {
                    inverted.add(message.id);
                }
            });
            if (inverted.size > MAX_EXPORT_SELECTION) {
                const trimmed = new Set<string>();
                var iter = inverted.values();
                for (var i = 0; i < MAX_EXPORT_SELECTION; i++) {
                    const next = iter.next();
                    if (next.done) break;
                    trimmed.add(next.value);
                }
                inverted = trimmed;
                showToastMessage(translateText('chat.exportSelectionLimit',
                    'Selection is limited to {{max}} messages.',
                    { max: MAX_EXPORT_SELECTION }), 3000);
            }
            state.selectedIds = inverted;
            renderSelectionList();
            schedulePreviewRender();
        });

        copyButton.addEventListener('click', handleCopyClick);
        openWindowButton.addEventListener('click', handleOpenWindowClick);
        downloadButton.addEventListener('click', handleDownloadClick);

        // 应用语言变化时同步预览窗口文案
        var localeHandler = function () {
            closeButton.setAttribute('aria-label', translateLabel('common.close', 'Close'));
            syncPinButtonLocale(pinButton);
            setWindowControlButtonLabel(minimizeButton, 'common.minimize', 'Minimize');
            title.textContent = translateLabel('chat.exportPreviewTitle', 'Export Preview');
            modal.frame.setAttribute('title', translateLabel('chat.exportPreviewTitle', 'Export Preview'));
            previewImage.alt = translateLabel('chat.exportPreviewTitle', 'Export Preview');
            selectAllButton.textContent = translateLabel('chat.exportSelectAll', 'Select All');
            selectNoneButton.textContent = translateLabel('chat.exportSelectNone', 'Clear');
            selectInvertButton.textContent = translateLabel('chat.exportSelectInvert', 'Invert');
            copyButton.textContent = translateLabel('chat.copyToClipboard', 'Copy to Clipboard');
            openWindowButton.textContent = translateLabel('chat.previewOpenWindow', 'Open In Window');
            setWindowControlButtonLabel(maximizeButton, 'common.maximize', 'Maximize');
            const view: PreviewWindow | null = doc.defaultView;
            if (view && view.nekoWindowControls && typeof view.nekoWindowControls.refresh === 'function') {
                view.nekoWindowControls.refresh();
            }
        };
        window.addEventListener('localechange', localeHandler);
        modal._localeHandler = localeHandler;

        if (isStandaloneWindow) {
            ensureWindowControlsForDocument(doc);
        }

        return modal;
    }

    function getPreviewModalDocument(modal: PreviewModal | null) {
        if (modal && modal.panel && modal.panel.ownerDocument) return modal.panel.ownerDocument;
        if (state.previewWindow && !state.previewWindow.closed && state.previewWindow.document) return state.previewWindow.document;
        return document;
    }

    function syncPreviewWindowTheme() {
        try {
            if (state.previewWindow && !state.previewWindow.closed && state.previewWindow.document) {
                applyPreviewThemeToDocument(state.previewWindow.document);
            } else if (state.previewModal) {
                applyPreviewThemeToDocument(getPreviewModalDocument(state.previewModal));
            }
        } catch (_) {}
        dropChildWindows(function (child) { return child.win.closed; });
        state.childWindows.forEach(function (child) {
            try { applyPreviewThemeToDocument(child.win.document); } catch (_) {}
        });
    }

    function dropChildWindows(gone: (child: { win: Window; imageUrl: string }) => boolean) {
        state.childWindows = state.childWindows.filter(function (child) {
            if (!gone(child)) return true;
            if (child.imageUrl) URL.revokeObjectURL(child.imageUrl);
            return false;
        });
    }

    // imageUrl 是这个窗口自己的图片地址（缓存清掉也不失效），窗口关了或者换了内容才释放
    function rememberChildWindow(win: Window, imageUrl: string) {
        dropChildWindows(function (child) { return child.win.closed || child.win === win; });
        state.childWindows.push({ win: win, imageUrl: imageUrl });
        win.addEventListener('pagehide', function () {
            dropChildWindows(function (child) { return child.win === win; });
        }, { once: true });
    }

    function detachPreviewHandlers(modal: PreviewModal | null) {
        var modalDocument = getPreviewModalDocument(modal);
        if (state.previewEscHandler) {
            try {
                modalDocument.removeEventListener('keydown', state.previewEscHandler);
            } catch (_) {}
            if (state.previewWindow && !state.previewWindow.closed && state.previewWindow.document !== modalDocument) {
                try {
                    state.previewWindow.document.removeEventListener('keydown', state.previewEscHandler);
                } catch (_) {}
            }
            state.previewEscHandler = null;
        }
        if (modal && modal._localeHandler) {
            window.removeEventListener('localechange', modal._localeHandler);
            modal._localeHandler = null;
        }
        if (state.previewWindow && state.previewWindow._localeHandler) {
            window.removeEventListener('localechange', state.previewWindow._localeHandler);
            state.previewWindow._localeHandler = null;
        }
    }

    function disposePreviewModal(closeWindow: boolean, destroyWindow?: boolean) {
        const modal = state.previewModal;
        var previewWindow = state.previewWindow;
        var shouldDestroyWindow = !!(destroyWindow || closeWindow || (previewWindow && previewWindow.closed));
        state.previewRenderToken += 1;
        state.previewRenderPending = false;
        if (modal) {
            var modalDocument = getPreviewModalDocument(modal);
            try {
                modal.backdrop.hidden = true;
                modal.panel.hidden = true;
                modal.panel.classList.remove('is-open');
                modal.backdrop.classList.remove('is-open');
                if (modalDocument.body) modalDocument.body.classList.remove('chat-export-modal-open');
            } catch (_) {}
        }
        detachPreviewHandlers(modal);
        state.previewModal = null;
        if (shouldDestroyWindow && previewWindow && previewWindow._chatExportBeforeUnloadHandler) {
            try {
                previewWindow.removeEventListener('beforeunload', previewWindow._chatExportBeforeUnloadHandler);
            } catch (_) {}
            previewWindow._chatExportBeforeUnloadHandler = null;
        }
        if (closeWindow && previewWindow && !previewWindow.closed) {
            previewWindow.close();
        }
        if (shouldDestroyWindow && state.previewWindow === previewWindow) {
            state.previewWindow = null;
        }
    }

    function isPreviewModalUsable(modal: PreviewModal | null, doc: Document): modal is PreviewModal {
        return !!(modal
            && modal.panel
            && modal.backdrop
            && modal.panel.ownerDocument === doc
            && modal.backdrop.ownerDocument === doc
            && modal.panel.isConnected
            && modal.backdrop.isConnected);
    }

    function ensurePreviewModal(targetDocument?: Document) {
        var doc = targetDocument || document;
        if (!isPreviewModalUsable(state.previewModal, doc)) {
            disposePreviewModal(false);
            state.previewModal = createPreviewModal(doc);
        }
        return state.previewModal;
    }

    function refreshMessageReaction(messageId: string) {
        const latest = getReactMessages().find(function (message) { return message.id === messageId; });
        if (!latest) return;
        var reaction = getExportReaction(latest);
        state.allMessages = state.allMessages.map(function (message) {
            return message.id === messageId
                ? Object.assign({}, message, { reaction: reaction, status: latest.status }) : message;
        });
        if (state.selectedIds && state.selectedIds.has(messageId)
                && state.previewModal && !state.previewModal.panel.hidden) {
            schedulePreviewRender();
        }
    }

    function getSelectedEntries() {
        if (!state.allMessages || state.allMessages.length === 0) return [];
        return state.allMessages
            .filter(function (message) { return state.selectedIds.has(message.id); })
            .map(buildExportEntry);
    }

    function updateSummary() {
        const modal = state.previewModal;
        if (!modal) return;
        var selectedCount = state.selectedIds.size;
        var totalCount = state.allMessages.length;
        modal.summary.textContent = translateText(
            'chat.exportSelectionCount',
            'Selected {{selected}} / {{total}}',
            { selected: selectedCount, total: totalCount }
        );
    }

    function renderSelectionList() {
        const modal = state.previewModal;
        if (!modal) return;
        modal.selectionList.innerHTML = '';

        var doc = modal.selectionList.ownerDocument || document;
        state.allMessages.forEach(function (message) {
            var row = doc.createElement('label');
            row.className = 'chat-export-selection-row';

            var checkbox = doc.createElement('input');
            checkbox.type = 'checkbox';
            checkbox.className = 'chat-export-selection-checkbox';
            checkbox.checked = state.selectedIds.has(message.id);
            checkbox.addEventListener('change', function () {
                if (checkbox.checked) {
                    if (state.selectedIds.size >= MAX_EXPORT_SELECTION) {
                        checkbox.checked = false;
                        showToastMessage(translateText('chat.exportSelectionLimit',
                            'Selection is limited to {{max}} messages.',
                            { max: MAX_EXPORT_SELECTION }), 3000);
                        return;
                    }
                    state.selectedIds.add(message.id);
                } else {
                    state.selectedIds.delete(message.id);
                }
                updateSummary();
                schedulePreviewRender();
            });

            var meta = doc.createElement('div');
            meta.className = 'chat-export-selection-meta';
            var author = doc.createElement('span');
            author.className = 'chat-export-selection-author';
            author.textContent = message.author || getRoleLabel(message.role);
            var time = doc.createElement('span');
            time.className = 'chat-export-selection-time';
            time.textContent = message.time || '';
            meta.appendChild(author);
            if (message.time) meta.appendChild(time);

            var preview = doc.createElement('div');
            preview.className = 'chat-export-selection-preview';
            var previewText = extractBlocksPlainText(message);
            preview.textContent = previewText.length > 160
                ? previewText.slice(0, 160) + '…'
                : previewText;

            var body = doc.createElement('div');
            body.className = 'chat-export-selection-body';
            body.appendChild(meta);
            body.appendChild(preview);

            // 勾选框的样子（盖爪印）由样式库画，跟在真的 checkbox 后面
            var mark = doc.createElement('i');
            mark.className = 'nk-pawmark';
            mark.setAttribute('aria-hidden', 'true');

            row.appendChild(checkbox);
            row.appendChild(mark);
            row.appendChild(body);
            modal.selectionList.appendChild(row);
        });

        updateSummary();
    }

    // 分段条里选中的那一段：is-active 留给旧选择器，样式库按 aria-pressed 点亮
    function markChip(chip: HTMLButtonElement, active: boolean) {
        chip.classList.toggle('is-active', active);
        chip.setAttribute('aria-pressed', active ? 'true' : 'false');
    }

    function renderControls() {
        const modal = state.previewModal;
        if (!modal) return;
        var doc = modal.formatGroup.ownerDocument || document;
        state.exportFormat = normalizeExportFormatId(state.exportFormat);

        // format chips
        var exportFormats = getExportFormats();
        modal.formatGroup.innerHTML = '';
        modal.formatGroup.hidden = exportFormats.length <= 1;
        exportFormats.forEach(function (format) {
            var chip = doc.createElement('button');
            chip.type = 'button';
            chip.className = 'chat-export-format-chip';
            chip.dataset.formatId = format.id;
            chip.textContent = format.label;
            markChip(chip, format.id === state.exportFormat);
            chip.addEventListener('click', function () {
                if (state.exportFormat === format.id) return;
                state.exportFormat = format.id;
                renderControls();
                schedulePreviewRender();
            });
            modal.formatGroup.appendChild(chip);
        });

        // image options (style + format)
        modal.imageOptions.innerHTML = '';
        if (state.exportFormat === 'image') {
            var styleGroup = doc.createElement('div');
            styleGroup.className = 'chat-export-style-group nk-seg';
            getImageExportStyles().forEach(function (style) {
                var chip = doc.createElement('button');
                chip.type = 'button';
                chip.className = 'chat-export-style-chip';
                chip.textContent = style.label;
                markChip(chip, style.id === state.imageExportStyle);
                chip.addEventListener('click', function () {
                    if (state.imageExportStyle === style.id) return;
                    state.imageExportStyle = style.id;
                    renderControls();
                    schedulePreviewRender();
                });
                styleGroup.appendChild(chip);
            });
            modal.imageOptions.appendChild(styleGroup);

            var formatGroup2 = doc.createElement('div');
            formatGroup2.className = 'chat-export-image-format-group nk-seg';
            getImageExportFormats().forEach(function (format) {
                var chip = doc.createElement('button');
                chip.type = 'button';
                chip.className = 'chat-export-image-format-chip';
                chip.textContent = format.label;
                markChip(chip, format.id === state.imageExportFormat);
                chip.addEventListener('click', function () {
                    if (state.imageExportFormat === format.id) return;
                    state.imageExportFormat = format.id;
                    renderControls();
                    schedulePreviewRender();
                });
                formatGroup2.appendChild(chip);
            });
            modal.imageOptions.appendChild(formatGroup2);
        }

        // update copy button label based on format
        modal.copyButton.disabled = state.isCopying;
        modal.copyButton.textContent = translateLabel('chat.copyToClipboard', 'Copy to Clipboard');

        // update download button label
        var currentFormat = getCurrentExportFormat();
        modal.downloadButton.textContent = translateText(
            'chat.confirmExportAs',
            'Export {{format}}',
            { format: currentFormat.label }
        );
    }

    function schedulePreviewRender() {
        if (!state.previewModal) return;
        state.previewRenderToken += 1;
        var myToken = state.previewRenderToken;
        requestAnimationFrame(function () {
            if (myToken !== state.previewRenderToken) return;
            renderPreviewModal();
        });
    }

    async function renderPreviewModal() {
        var modal = state.previewModal || ensurePreviewModal();
        var entries = getSelectedEntries();

        renderControls();
        updateSummary();

        var formatId = state.exportFormat;

        if (entries.length === 0) {
            state.previewRenderPending = false;
            modal.frame.hidden = true;
            modal.previewImageWrap.hidden = true;
            modal.placeholder.hidden = false;
            modal.placeholder.textContent = translateLabel('chat.exportPreviewEmpty', 'There is nothing selected to preview.');
            modal.downloadButton.disabled = true;
            modal.openWindowButton.disabled = true;
            return;
        }

        modal.downloadButton.disabled = state.isExporting;
        modal.openWindowButton.disabled = false;

        if (state.isPreviewRendering) {
            state.previewRenderPending = true;
            return;
        }
        state.previewRenderPending = false;
        state.isPreviewRendering = true;
        modal.placeholder.hidden = false;
        modal.placeholder.textContent = translateLabel('chat.exportPreviewLoading', 'Generating preview...');

        var myToken = state.previewRenderToken;

        try {
            var payload = await getOrBuildPreviewPayload(entries, formatId);
            if (myToken !== state.previewRenderToken) return;
            state.previewCurrentCacheKey = payload.cacheKey;

            if (payload.previewKind === 'image') {
                modal.previewImage.src = payload.previewUrl;
                modal.previewImageWrap.hidden = false;
                modal.frame.hidden = true;
                modal.placeholder.hidden = true;
            } else {
                modal.previewImageWrap.hidden = true;
                mountMarkdownPreviewFrame(modal, payload.previewDocument, myToken);
            }
        } catch (error) {
            if (myToken !== state.previewRenderToken) return;
            logExportError('renderPreviewModal', error);
            modal.placeholder.hidden = false;
            modal.placeholder.textContent = translateLabel('chat.exportPreviewFailed', 'Failed to build the preview.')
                + ': ' + getErrorMessage(error);
            modal.frame.hidden = true;
            modal.previewImageWrap.hidden = true;
        } finally {
            state.isPreviewRendering = false;
            if (
                state.previewRenderPending
                && state.previewModal
                && state.previewModal.panel
                && !state.previewModal.panel.hidden
            ) {
                state.previewRenderPending = false;
                schedulePreviewRender();
            }
        }
    }

    function buildExportWindowFeatures() {
        var width = Math.min(980, Math.max(760, Math.round((window.screen && window.screen.availWidth ? window.screen.availWidth : 980) * 0.72)));
        var height = Math.min(860, Math.max(620, Math.round((window.screen && window.screen.availHeight ? window.screen.availHeight : 760) * 0.78)));
        var left = Math.max(0, Math.round(((window.screen && window.screen.availWidth ? window.screen.availWidth : width) - width) / 2));
        var top = Math.max(0, Math.round(((window.screen && window.screen.availHeight ? window.screen.availHeight : height) - height) / 2));
        return 'popup=yes,toolbar=no,location=no,status=no,menubar=no,scrollbars=yes,resizable=yes,width='
            + width + ',height=' + height + ',left=' + left + ',top=' + top;
    }

    async function openExportPreviewWindow() {
        var previewTitle = translateLabel('chat.exportPreviewTitle', 'Export Preview');
        var existingPreviewWindow = isReusableExportPreviewWindow(state.previewWindow)
            ? state.previewWindow
            : null;
        if (state.previewWindow && !existingPreviewWindow && !state.previewWindow.closed) {
            console.warn('[ChatExport] ignoring stale export preview window handle', {
                href: getWindowHref(state.previewWindow)
            });
            state.previewWindow = null;
        }
        var isExistingWindow = !!existingPreviewWindow;
        const previewWindow: PreviewWindow | null = isExistingWindow
            ? existingPreviewWindow
            : window.open('', getExportPreviewWindowName('main'), buildExportWindowFeatures());
        if (!previewWindow) return null;
        if (isCurrentChatWindowHandle(previewWindow)) {
            console.warn('[ChatExport] export preview window resolved to the current chat window; aborting.');
            if (state.previewWindow === previewWindow) state.previewWindow = null;
            return null;
        }
        var returnedHref = getWindowHref(previewWindow);
        if (returnedHref && returnedHref !== 'about:blank' && !isExportPreviewShellUrl(returnedHref)) {
            console.warn('[ChatExport] export preview window returned unexpected handle; aborting.', {
                href: returnedHref
            });
            if (state.previewWindow === previewWindow) state.previewWindow = null;
            return null;
        }

        if (isExistingWindow) {
            disposePreviewModal(false);
        }
        state.previewWindow = previewWindow;
        if (!isExistingWindow) {
            var openedShellWindow = isExportPreviewShellUrl(returnedHref);
            if (openedShellWindow) {
                var canRewritePreview = await waitForExportPreviewRewriteGate(previewWindow, getExportPreviewShellUrl());
                if (!previewWindow || previewWindow.closed) return null;
                if (!canRewritePreview) {
                    if (state.previewWindow === previewWindow) state.previewWindow = null;
                    try {
                        previewWindow.close();
                    } catch (_) {}
                    return null;
                }
            }
        }
        try {
            if (typeof previewWindow.stop === 'function') previewWindow.stop();
        } catch (_) {}
        try {
            previewWindow.__nekoChatExportPreviewWindow = true;
        } catch (_) {}
        var doc = previewWindow.document;
        doc.open();
        doc.write('<!DOCTYPE html><html lang="' + escapeHtml(document.documentElement.lang || 'en') + '"' + getPreviewThemeAttributesHtml() + '><head><meta charset="utf-8">'
            + '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
            + '<title>' + escapeHtml(previewTitle) + '</title>'
            + buildStylesheetHtml('/static/css/neko-ui.css')
            + buildWindowControlAssetsHtml()
            + buildStylesheetHtml('/static/css/neko-page.css')
            + buildStylesheetHtml('/static/css/chat_export_preview.css')
            + '<script src="' + getVersionedExportAssetUrl('/static/neko-ui.js') + '" defer></script>'
            + '</head><body class="nk nk-standalone-page chat-export-window"></body></html>');
        doc.close();
        try {
            previewWindow.__nekoChatExportPreviewWindow = true;
        } catch (_) {}
        applyPreviewThemeToDocument(doc);
        previewWindow.focus();
        if (!previewWindow._chatExportBeforeUnloadHandler) {
            var beforeUnloadHandler = function () {
                if (state.previewWindow === previewWindow) {
                    disposePreviewModal(false, true);
                }
            };
            previewWindow._chatExportBeforeUnloadHandler = beforeUnloadHandler;
            previewWindow.addEventListener('beforeunload', beforeUnloadHandler, { once: true });
        }
        return previewWindow;
    }

    async function openPreviewModal(previewWindow: PreviewWindow) {
        previewWindow = previewWindow || await openExportPreviewWindow();
        if (!previewWindow) {
            showToast('chat.previewOpenBlocked', 'Unable to open a new preview window.', 4000);
            return;
        }
        var modal = ensurePreviewModal(previewWindow.document);
        applyPreviewThemeToDocument(previewWindow.document);

        // Re-register localeHandler if it was removed on previous close
        if (!modal._localeHandler) {
            var localeHandler = function () {
                modal.closeButton.setAttribute('aria-label', translateLabel('common.close', 'Close'));
                modal.title.textContent = translateLabel('chat.exportPreviewTitle', 'Export Preview');
                modal.frame.setAttribute('title', translateLabel('chat.exportPreviewTitle', 'Export Preview'));
                modal.previewImage.alt = translateLabel('chat.exportPreviewTitle', 'Export Preview');
                modal.selectAllButton.textContent = translateLabel('chat.exportSelectAll', 'Select All');
                modal.selectNoneButton.textContent = translateLabel('chat.exportSelectNone', 'Clear');
                modal.selectInvertButton.textContent = translateLabel('chat.exportSelectInvert', 'Invert');
                modal.copyButton.textContent = translateLabel('chat.copyToClipboard', 'Copy to Clipboard');
                modal.openWindowButton.textContent = translateLabel('chat.previewOpenWindow', 'Open In Window');
                syncPinButtonLocale(modal.pinButton);
                const view: PreviewWindow | null = modal.panel.ownerDocument.defaultView;
                if (view && view.nekoWindowControls && typeof view.nekoWindowControls.refresh === 'function') {
                    view.nekoWindowControls.refresh();
                }
            };
            window.addEventListener('localechange', localeHandler);
            modal._localeHandler = localeHandler;
        }

        modal.backdrop.hidden = true;
        modal.panel.hidden = false;

        // Force a reflow before adding is-open so the opacity transition fires
        void modal.panel.offsetHeight;

        modal.panel.classList.add('is-open');
        modal.backdrop.classList.add('is-open');
        modal.panel.ownerDocument.body.classList.add('chat-export-modal-open');

        if (!state.previewEscHandler) {
            state.previewEscHandler = function (event) {
                if (event.key === 'Escape') closePreviewModal();
            };
            modal.panel.ownerDocument.addEventListener('keydown', state.previewEscHandler);
        }

        renderSelectionList();
        renderControls();
        await renderPreviewModal();
    }

    function closePreviewModal() {
        disposePreviewModal(true);
        clearPreviewCache();
    }

    // ======================== Compact inline API ========================

    function getCompactInlineExportOptions() {
        return {
            formats: getExportFormats(),
            imageStyles: getImageExportStyles(),
            imageFormats: getImageExportFormats(),
            state: {
                exportFormat: state.exportFormat,
                imageExportStyle: state.imageExportStyle,
                imageExportFormat: state.imageExportFormat,
                isCopying: state.isCopying,
                isExporting: state.isExporting
            }
        };
    }

    function applyCompactInlineExportSelection(options: InlineExportOptions) {
        const opts: InlineExportOptions = options && typeof options === 'object' ? options : {};
        var messageIds = Array.isArray(opts.messageIds) ? opts.messageIds : [];
        const selectedIds = new Set<string>();
        messageIds.map(function (id) { return String(id); }).filter(Boolean).some(function (id) {
            selectedIds.add(id);
            return selectedIds.size >= MAX_EXPORT_SELECTION;
        });
        state.allMessages = getReactMessages();
        state.selectedIds = selectedIds;
        state.exportFormat = normalizeExportFormatId(opts.format);
        state.imageExportStyle = normalizeImageExportStyleId(opts.imageStyle);
        state.imageExportFormat = normalizeImageExportFormatId(opts.imageFormat);
        return getSelectedEntries();
    }

    function restoreCompactInlineExportState(previous: ExportSelection) {
        state.allMessages = previous.allMessages;
        state.selectedIds = previous.selectedIds;
        state.exportFormat = previous.exportFormat;
        state.imageExportStyle = previous.imageExportStyle;
        state.imageExportFormat = previous.imageExportFormat;
    }

    async function buildCompactInlinePreview(options: InlineExportOptions): Promise<InlinePreview> {
        var previous = {
            allMessages: state.allMessages,
            selectedIds: state.selectedIds,
            exportFormat: state.exportFormat,
            imageExportStyle: state.imageExportStyle,
            imageExportFormat: state.imageExportFormat
        };
        try {
            var entries = applyCompactInlineExportSelection(options);
            if (!entries.length) {
                return { previewKind: 'empty' };
            }
            var exportData = await buildExportDocument(entries, state.exportFormat);
            if (!('previewBlob' in exportData)) {
                return {
                    previewKind: 'document',
                    previewDocument: buildMarkdownPreviewDocument(exportData.content)
                };
            }
            return {
                previewKind: 'image',
                previewUrl: URL.createObjectURL(exportData.previewBlob)
            };
        } finally {
            restoreCompactInlineExportState(previous);
        }
    }

    async function runCompactInlineExportAction(options: InlineExportOptions, action: (entries: ExportEntry[]) => Promise<void>) {
        var previous = {
            allMessages: state.allMessages,
            selectedIds: state.selectedIds,
            exportFormat: state.exportFormat,
            imageExportStyle: state.imageExportStyle,
            imageExportFormat: state.imageExportFormat
        };
        try {
            var entries = applyCompactInlineExportSelection(options);
            if (!entries.length) {
                showToast('chat.exportSelectionEmpty', 'Select at least one message to export.');
                return;
            }
            await action(entries);
        } finally {
            restoreCompactInlineExportState(previous);
        }
    }

    async function copyCompactInlineSelection(options: InlineExportOptions) {
        if (state.isCopying) return;
        var requestedFormat = normalizeExportFormatId(options && options.format);
        state.isCopying = true;
        try {
            await runCompactInlineExportAction(options, async function (entries) {
                if (state.exportFormat === 'markdown') {
                    var markdownData = await buildExportDocument(entries, 'markdown');
                    var markdownOk = await copyTextToClipboard(markdownData.content);
                    if (markdownOk) showToast('chat.copyMarkdownSuccess', 'Markdown copied to clipboard.');
                    else showToast('chat.copyMarkdownFailed', 'Failed to copy Markdown.', 4000);
                    return;
                }
                var imgData = await buildExportDocument(entries, 'image');
                var imgBlob = imgData.previewBlob || imgData.content;
                var imgOk = await copyImageToClipboard(imgBlob);
                if (imgOk) showToast('chat.copyImageSuccess', 'Image copied to clipboard.');
                else showToast('chat.copyImageFailed', 'Failed to copy image to clipboard.', 4000);
            });
        } catch (error) {
            logExportError('copyCompactInlineSelection', error);
            if (requestedFormat === 'markdown') {
                showToast('chat.copyMarkdownFailed', 'Failed to copy Markdown.', 4000);
            } else {
                showToast('chat.copyImageFailed', 'Failed to copy image to clipboard.', 4000);
            }
        } finally {
            state.isCopying = false;
        }
    }

    function finishExport() {
        state.isExporting = false;
        // The selection or the preview window may have changed during the save.
        if (state.previewModal) state.previewModal.downloadButton.disabled = state.selectedIds.size === 0;
    }

    async function downloadCompactInlineSelection(options: InlineExportOptions) {
        if (state.isExporting) return;
        state.isExporting = true;
        try {
            let data: ExportDocument | undefined;
            await runCompactInlineExportAction(options, async function (entries) {
                data = await buildExportDocument(entries, state.exportFormat);
            });
            // Release the temporary selection before waiting on the user's save dialog.
            if (data) await downloadExportFile(data.fileName, data.content, data.contentType, window);
        } catch (error) {
            logExportError('downloadCompactInlineSelection', error);
            showToastMessage(getErrorMessage(error), 4000);
        } finally {
            finishExport();
        }
    }

    // ======================== Action handlers ========================

    async function handleDownloadClick() {
        if (state.isExporting) return;
        var entries = getSelectedEntries();
        if (entries.length === 0) {
            showToast('chat.exportSelectionEmpty', 'Select at least one message to export.');
            return;
        }
        state.isExporting = true;
        const modal = state.previewModal;
        if (modal) modal.downloadButton.disabled = true;
        try {
            var payload = await getOrBuildPreviewPayload(entries, state.exportFormat);
            if (modal !== state.previewModal || state.previewWindow?.closed) return;
            var data = payload.exportData;
            await downloadExportFile(data.fileName, data.content, data.contentType);
        } catch (error) {
            logExportError('handleDownloadClick', error);
            showToastMessage(getErrorMessage(error), 4000);
        } finally {
            finishExport();
        }
    }

    async function handleCopyClick() {
        if (state.isCopying) return;
        var entries = getSelectedEntries();
        if (entries.length === 0) {
            showToast('chat.exportSelectionEmpty', 'Select at least one message to export.');
            return;
        }
        state.isCopying = true;
        const modal = state.previewModal;
        if (modal) modal.copyButton.disabled = true;
        try {
            if (state.exportFormat === 'markdown') {
                var markdownPayload = await getOrBuildPreviewPayload(entries, 'markdown');
                var markdownOk = await copyTextToClipboard(markdownPayload.exportData.content);
                if (markdownOk) showToast('chat.copyMarkdownSuccess', 'Markdown copied to clipboard.');
                else showToast('chat.copyMarkdownFailed', 'Failed to copy Markdown.', 4000);
                return;
            }
            var imgPayload = await getOrBuildPreviewPayload(entries, 'image');
            var imgBlob = imgPayload.exportData.previewBlob || imgPayload.exportData.content;
            var imgOk = await copyImageToClipboard(imgBlob);
            if (imgOk) showToast('chat.copyImageSuccess', 'Image copied to clipboard.');
            else showToast('chat.copyImageFailed', 'Failed to copy image to clipboard.', 4000);
        } catch (error) {
            logExportError('handleCopyClick', error);
            if (state.exportFormat === 'markdown') {
                showToast('chat.copyMarkdownFailed', 'Failed to copy Markdown.', 4000);
            } else {
                showToast('chat.copyImageFailed', 'Failed to copy image to clipboard.', 4000);
            }
        } finally {
            state.isCopying = false;
            if (modal) modal.copyButton.disabled = false;
        }
    }

    /** 构建无边框 Electron 窗口使用的自绘标题栏。 */
    function buildWindowChromeHtml(title: string) {
        var closeLabel = escapeHtml(translateLabel('chat.previewClose', 'Close'));
        var pinLabel = escapeHtml(translateLabel('common.pinWindow', 'Pin Window'));
        var unpinLabel = escapeHtml(translateLabel('common.unpinWindow', 'Unpin Window'));
        // 滚动条颜色随正文的文字色走：正文是要导出的文档，底色由它自己定
        var scrollbarCss = '<style>'
            + 'html,body{scrollbar-width:thin;scrollbar-color:color-mix(in srgb,currentColor 32%,transparent) transparent;}'
            + '</style>';
        return scrollbarCss
            + '<div class="chat-export-child-bar">'
            + '<span class="chat-export-child-title">' + escapeHtml(title) + '</span>'
            + '<div class="neko-window-controls chat-export-child-window-controls">'
            + '<button type="button" class="neko-window-control-btn" data-neko-window-control="pin" hidden '
            + 'data-i18n-title="common.pinWindow" data-i18n-aria="common.pinWindow" '
            + 'data-neko-pin-label="' + pinLabel + '" data-neko-unpin-label="' + unpinLabel + '" title="' + pinLabel
            + '" aria-label="' + pinLabel + '" aria-pressed="false">' + filledWindowControlIconSvg('pin', 'neko-window-pin-icon') + '</button>'
            + '<button type="button" class="neko-window-control-btn chat-export-child-close" onclick="window.close()" title="' + closeLabel
            + '" aria-label="' + closeLabel + '">' + filledWindowControlIconSvg('x', 'neko-window-close-icon') + '</button>'
            + '</div>'
            + '</div>';
    }

    /** 子窗口的标题栏要用的样式：变量、窗口钮、标题栏。 */
    function buildChildWindowAssetsHtml() {
        return buildStylesheetHtml('/static/css/neko-ui.css')
            + buildWindowControlAssetsHtml()
            + buildStylesheetHtml('/static/css/chat_export_preview.css');
    }

    async function handleOpenWindowClick() {
        var entries = getSelectedEntries();
        if (entries.length === 0) {
            showToast('chat.exportSelectionEmpty', 'Select at least one message to export.');
            return;
        }
        try {
            var payload = await getOrBuildPreviewPayload(entries, state.exportFormat);
            var previewTitle = translateLabel('chat.exportPreviewTitle', 'Export Preview');
            var chromeHtml = buildWindowChromeHtml(previewTitle);
            if (payload.previewKind === 'image') {
                if (!isSafeUrl(payload.previewUrl)) {
                    showToast('chat.previewOpenFailed', 'The preview URL uses an unsupported protocol.', 4000);
                    return;
                }
                var imgWin = window.open('', getExportPreviewWindowName('child'));
                if (!imgWin) {
                    showToast('chat.previewOpenBlocked', 'Unable to open a new preview window.', 4000);
                    return;
                }
                // 窗口用自己的一份地址：预览那份会跟着缓存一起释放
                var imgUrl = URL.createObjectURL(payload.exportData.previewBlob);
                imgWin.document.write('<!DOCTYPE html><html' + getPreviewThemeAttributesHtml() + '><head><title>'
                    + escapeHtml(previewTitle)
                    + '</title>' + buildChildWindowAssetsHtml()
                    + '</head><body class="chat-export-child-image">'
                    + chromeHtml
                    + '<img src="' + escapeHtml(imgUrl) + '"/></body></html>');
                imgWin.document.close();
                rememberChildWindow(imgWin, imgUrl);
                return;
            }
            var doc = payload.previewDocument;
            // 写入新窗口前先清理不安全协议
            doc = sanitizeHtmlUrls(doc);
            doc = doc.replace(/<\/head>/i, buildChildWindowAssetsHtml() + '</head>');
            // 注入自绘标题栏并给正文留出顶部空间
            doc = doc.replace(/(<body[^>]*>)/, '$1' + chromeHtml + '<div style="padding-top:44px;">');
            doc = doc.replace(/<\/body>/, '</div></body>');
            var win = window.open('', getExportPreviewWindowName('child'));
            if (!win) {
                showToast('chat.previewOpenBlocked', 'Unable to open a new preview window.', 4000);
                return;
            }
            win.document.write(doc);
            win.document.close();
            rememberChildWindow(win, '');
        } catch (error) {
            logExportError('handleOpenWindowClick', error);
            showToast('chat.previewOpenFailed', 'Failed to open the preview window.', 4000);
        }
    }

    // ======================== Entry point ========================

    async function handleExportButtonClick(event?: Event) {
        if (event) {
            event.preventDefault();
            event.stopPropagation();
        }
        if (state.isPreparingPreview) {
            return;
        }

        var host = getReactChatHost();
        if (host && typeof host.ensureBundleLoaded === 'function') {
            try {
                await host.ensureBundleLoaded();
            } catch (error) {
                logExportError('ensureBundleLoaded', error);
            }
        }

        var messages = getReactMessages();
        if (messages.length === 0) {
            showToast('chat.exportEmpty', 'There is no conversation to export yet.', 3000);
            return;
        }

        state.isPreparingPreview = true;
        try {
            var previewWindow = await openExportPreviewWindow();
            if (!previewWindow) {
                showToast('chat.previewOpenBlocked', 'Unable to open a new preview window.', 4000);
                return;
            }
            state.allMessages = getReactMessages();
            state.selectedIds = new Set();
            clearPreviewCache();
            await openPreviewModal(previewWindow);
        } catch (error) {
            logExportError('handleExportButtonClick', error);
            showToastMessage(
                translateLabel('chat.exportPreviewFailed', 'Failed to build the preview.')
                + ': ' + getErrorMessage(error),
                5000
            );
        } finally {
            state.isPreparingPreview = false;
        }
    }

    function init() {
        var button = document.getElementById('exportConversationButton');
        if (!button) return;

        button.addEventListener('click', handleExportButtonClick);

        window.addEventListener('localechange', function () {
            if (!state.previewModal || state.previewModal.panel.hidden) return;
            clearPreviewCache();
            renderSelectionList();
            renderControls();
            schedulePreviewRender();
        });

        // 只换配色、不换日夜时发的是 neko-palette-changed；缓存按配色分开存，不用清
        window.addEventListener('neko-palette-changed', function () {
            syncPreviewWindowTheme();
            if (!state.previewModal || state.previewModal.panel.hidden) return;
            schedulePreviewRender();
        });

        window.addEventListener('neko-theme-changed', function () {
            syncPreviewWindowTheme();
            if (!state.previewModal || state.previewModal.panel.hidden) return;
            clearPreviewCache();
            schedulePreviewRender();
        });
    }

    async function initAfterStorageBarrier() {
        if (typeof window.waitForStorageLocationStartupBarrier === 'function') {
            try {
                await window.waitForStorageLocationStartupBarrier();
            } catch (_) {}
        } else if (window.__nekoStorageLocationStartupBarrier
            && typeof window.__nekoStorageLocationStartupBarrier.then === 'function') {
            try {
                await window.__nekoStorageLocationStartupBarrier;
            } catch (_) {}
        }
        init();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initAfterStorageBarrier);
    } else {
        initAfterStorageBarrier();
    }

    window.appChatExport = {
        open: handleExportButtonClick,
        close: closePreviewModal,
        refreshMessageReaction: refreshMessageReaction,
        getCompactInlineOptions: getCompactInlineExportOptions,
        buildCompactInlinePreview: buildCompactInlinePreview,
        copyCompactInlineSelection: copyCompactInlineSelection,
        downloadCompactInlineSelection: downloadCompactInlineSelection
    };
}
