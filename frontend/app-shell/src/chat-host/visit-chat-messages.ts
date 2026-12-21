/** Local submissions, streamed lines, transcripts and debrief messages for a visit. */
import type {
    AudioSubmission, AudioVerdict, ChatAction, ChatBlocksFrame, ChatMessage, ConfirmOptions, DebriefAck,
    DebriefChoice, DebriefFrame, DebriefWrites, Recipient, SendOptions, SendVisitLine, StickerBlock,
    StickerItem, StickerSubmission, TextSubmission, VisitBlock, VisitChatContext, VisitLineFrame,
    VisitParticipant, VisitSide, VisitTyping, VisitTypingFrame,
} from './visit-chat-types';
import type { DialogButton, VisitDialog, VisitPorts } from './visit-chat';

interface LocalBubble {
    requestId: string;
    messageId: string;
    text: string;
    submitSeq: number;
    stickerBlocks: StickerBlock[] | null;
}
interface LineEntry {
    key: string;
    lineId: string;
    visitId: string;
    messageId: string;
    requestId?: string;
    speaker: VisitParticipant;
    addressee: VisitParticipant;
    peerName: string;
    peerShortId: string;
    lp?: number;
    sideRank?: 0 | 1;
    clauses: (string | undefined)[];
    text: string;
    final: boolean;
    truncated: boolean;
    rendered: boolean;
    aborted?: boolean;
    fromSnapshot?: boolean;
    stickerBlocks?: StickerBlock[];
    stallTimer: ReturnType<typeof setTimeout> | 0;
}
interface EndedVisit {
    visitId: string;
    side?: string | null;
    peerName?: string;
}

interface TranscriptCopy {
    from?: string;
    text?: string;
    truncated?: boolean;
}
interface Transcript {
    visit_id: string;
    source?: string;
    side?: VisitSide;
    role?: VisitSide;
    lines?: (TranscriptCopy & { side: VisitSide; speaker_kind?: string; ts?: number })[];
}
interface DetailRow {
    status: 'agree' | 'only_host' | 'only_guest' | 'differ';
    side: VisitSide;
    host?: TranscriptCopy;
    guest?: TranscriptCopy;
}
interface VisitDetails {
    requester_role?: VisitSide;
    duration_s?: number;
    free_minutes_deducted?: number;
    usage?: { llm_input_tokens?: number; llm_output_tokens?: number; tts_requests?: number; tts_chars?: number };
    uploaded?: Partial<Record<VisitSide, boolean>>;
    lines?: DetailRow[];
    next_cursor?: string;
}
interface ChoiceResult {
    applied?: string;
    written?: DebriefWrites;
    unconfirmed?: DebriefWrites;
    completed?: boolean;
    state?: string;
    chat_blocks?: ChatBlocksFrame;
}
type ChoiceSelection = 'all' | string[];

interface VisitMessagePorts extends VisitPorts {
    I: Partial<VisitChatContext> & Pick<VisitChatContext, 'isVisitChatActive'>;
    ownCatName(): string;
    peerCatName(): string;
    userName(): string;
    peerCatFallbackName(code: string): string;
    endedVisitPeers: Map<string, { peerName: string; peerShortId: string }>;
    ENDED_ACTION: string;
    DETAILS_ACTION: string;
    EXPORT_ACTION: string;
    REPORT_ACTION: string;
    sendSocketFrame(frame: DebriefAck): boolean;
    confirmDialog(text: string, options?: ConfirmOptions): Promise<boolean>;
}

export function createVisitMessages(ports: VisitMessagePorts) {
    const {
        session, window, WAITING_PHASES, VISIT_ID_RE, endedVisitIds,
        now, getHost, render, currentCatgirl, isUiWindow, toast, t, api, bodyCode, openDialog,
        I, ownCatName, peerCatName, userName, peerCatFallbackName, endedVisitPeers,
        ENDED_ACTION, DETAILS_ACTION, EXPORT_ACTION, REPORT_ACTION, sendSocketFrame, confirmDialog,
    } = ports;
    var STREAM_STALL_MS = 20000;
    var TYPING_CLEAR_MS = 8000;
    var GAP_PLACEHOLDER = '…';
    var REPORT_REASONS = ['harassment', 'sexual', 'privacy', 'spam', 'other'];
    var REPORT_NOTE_MAX = 500;
    let typingTimer: ReturnType<typeof setTimeout> | 0 = 0;

    // ── 亲人打字 ────────────────────────────────────────────────────

    const pendingLocal: LocalBubble[] = [];   // [{requestId, messageId, text, submitSeq}] 已发出、还没等到回显的本地气泡（先进先出）
    var pendingStickerRecipients = new Map<string, Recipient>(); // messageId → 创建乐观气泡时锁定的收件人（own_cat / guest_cat）
    var submitSeq = 0;       // 每次交出去一句 +1：被拒那句之后又提交过，就不把旧文字塞回输入框
    var visitAckedTextSession = false;
    var lateEchoBubbles = new Map<string, LocalBubble>();   // request_id → 收尾时标了「未送达」的本地气泡（等迟到的回显认领）   // 「文本会话已开」是串门路由的 ack 给的（没有真的普通会话）

    // 串门收尾：把只由串门 ack 置上的文本会话标记撤掉，下一句普通聊天照常显式发开会话请求
    function releaseVisitTextSession() {
        if (!visitAckedTextSession) return;
        visitAckedTextSession = false;
        var appState = window.appState;
        if (appState && appState.isTextSessionActive === true) appState.isTextSessionActive = false;
    }

    function blockReason() {
        if (!I.isVisitChatActive()) return null;
        if (session.visit.side === 'guest') return 'VISIT_INPUT_REFUSED_AWAY';
        if (session.visit.phase === 'wrap_up') return 'VISIT_INPUT_REFUSED_WRAPUP';
        if (session.visit.reconnecting || WAITING_PHASES.indexOf(session.visit.phase) !== -1) return 'VISIT_INPUT_REFUSED_NOT_READY';
        return null;
    }

    // 与后端 sanitize.strip_control_chars 同一规则：删 Cc / Cs（留 \n \t）与 Cf（留 ZWNJ / ZWJ），再看剩下的是否全是空白
    function relayCleanIsEmpty(text: string) {
        var cleaned = String(text || '')
            .replace(/[\p{Cc}\p{Cs}]/gu, function (ch) { return ch === '\n' || ch === '\t' ? ch : ''; })
            .replace(/\p{Cf}/gu, function (ch) { return ch === '\u200c' || ch === '\u200d' ? ch : ''; });
        return !cleaned.trim();
    }

    function refusalToast(code: string) {
        if (code === 'VISIT_INPUT_REFUSED_WRAPUP') return t('visit.wrapUp.toastRefused', '她们正在道别，这句没有发出去');
        return t('visit.status.' + code, '');
    }

    function restoreDraft(requestId: string) {
        // 只在输入框此刻是空的（提交后没再编辑）时恢复：React 侧 rollbackDraft 只填空输入框
        if (typeof I.rollbackLastDraft === 'function') I.rollbackLastDraft(requestId);
    }

    function localBubbleMessage(messageId: string, text: string, status: string, customBlocks: StickerBlock[] | null, recipientOverride?: Recipient) {
        var recipient = recipientOverride || session.visit.recipient;
        var to = recipient === 'own_cat' ? ownCatName() : peerCatName();
        var author = t('visit.speaker.toArrow', '{{from}} → {{to}}', { from: userName(), to: to });
        var blocks: VisitBlock[] = (Array.isArray(customBlocks) && customBlocks.length > 0)
            ? customBlocks.slice()
            : [{ type: 'text', text: text, plain_text: true }];
        return {
            id: messageId,
            role: 'user' as const,
            author: author,
            time: typeof window.getCurrentTimeString === 'function' ? window.getCurrentTimeString() : '',
            createdAt: now(),
            avatarLabel: String(userName()).slice(0, 1).toUpperCase(),
            // 本地气泡默认纯文本（§3.6.6），贴纸消息携带本地 sticker 块
            blocks: blocks,
            status: status || 'sending'
        };
    }

    function buildVisitStickerBlocks(items?: StickerItem[]): StickerBlock[] {
        if (!Array.isArray(items)) return [];
        var out: StickerBlock[] = [];
        for (var i = 0; i < items.length; i += 1) {
            var item = items[i];
            if (!item || typeof item.id !== 'string' || !item.id.trim()
                    || typeof item.url !== 'string' || !item.url.trim()) continue;
            out.push({
                type: 'sticker',
                stickerId: item.id.trim(),
                url: item.url.trim(),
                label: typeof item.label === 'string' ? item.label : '',
                description: typeof item.description === 'string' ? item.description : '',
                animated: !!item.animated
            });
        }
        return out;
    }

    function formatVisitStickerLineText(items: StickerItem[]) {
        var parts: string[] = [];
        for (var i = 0; i < items.length; i += 1) {
            var item = items[i];
            if (!item) continue;
            var desc = String(item.description || '').trim();
            var label = String(item.label || '').trim();
            var piece = desc && label && desc !== label ? (label + '（' + desc + '）') : (desc || label);
            if (piece) parts.push(piece);
        }
        var prefix = t('chat.exportStickerLabel', 'Sticker');
        if (parts.length === 0) return '[' + prefix + ']';
        return '[' + prefix + ': ' + parts.join(' / ') + ']';
    }

    I.upsertVisitStickerBubble = function upsertVisitStickerBubble(detail: StickerSubmission) {
        if (!detail || !detail.messageId) return false;
        var refused = blockReason();
        if (refused) {
            toast(refusalToast(refused));
            return false;
        }
        var blocks = buildVisitStickerBlocks(detail.items);
        if (blocks.length === 0) return false;
        var host = getHost();
        if (!host) return false;
        var messageId = String(detail.messageId);
        var messages = typeof host.getState === 'function' ? (host.getState().messages || []) : [];
        var exists = messages.some(function (m) { return m && m.id === messageId; });
        if (exists && typeof host.updateMessage === 'function') {
            host.updateMessage(messageId, { blocks: blocks, status: 'sending' });
            return true;
        }
        if (typeof host.appendMessage === 'function') {
            var capturedRecipient = session.visit.recipient;
            pendingStickerRecipients.set(messageId, capturedRecipient);
            host.appendMessage(localBubbleMessage(messageId, '', 'sending', blocks, capturedRecipient));
            return true;
        }
        return false;
    };

    I.discardVisitStickerBubble = function discardVisitStickerBubble(messageId: string) {
        if (!messageId) return;
        var key = String(messageId);
        pendingStickerRecipients.delete(key);
        var host = getHost();
        if (host && typeof host.removeMessage === 'function') {
            host.removeMessage(key);
        }
    };

    I.submitVisitStickers = function submitVisitStickers(detail: StickerSubmission) {
        var rawItems = detail && Array.isArray(detail.items) ? detail.items : [];
        var requestId = detail && detail.requestId ? String(detail.requestId) : ('req-' + now());
        var messageId = detail && detail.messageId ? String(detail.messageId) : ('visit-local-' + requestId);
        var capturedRecipient = pendingStickerRecipients.get(messageId) || session.visit.recipient;
        pendingStickerRecipients.delete(messageId);
        var blocks = buildVisitStickerBlocks(rawItems);
        if (blocks.length === 0) return false;
        var refused = blockReason();
        if (refused) {
            toast(refusalToast(refused));
            var hostRefused = getHost();
            if (hostRefused && typeof hostRefused.removeMessage === 'function') {
                hostRefused.removeMessage(messageId);
            }
            return false;
        }
        var send = visitLineSender();
        if (!send) return false;
        var lineText = formatVisitStickerLineText(rawItems);
        return dispatchVisitLine(send, lineText, requestId, 'button', undefined, {
            messageId: messageId,
            stickerBlocks: blocks,
            recipient: capturedRecipient
        }).then(function (ok) {
            if (!ok) markNotDelivered(requestId, false);
            return ok;
        });
    };

    /**
     * React composer 的提交（handleComposerSubmit 在串门接管输入时转进来）。
     * 返回 false 表示被拦下、文字留在输入框；交出去了（发 WS）返回 Promise<boolean>，
     * 兑现为 false 表示前端自己没发出去（这句同时标「未送达」）。
     */
    I.submitVisitChatText = function submitVisitChatText(detail: TextSubmission) {
        var text = detail && typeof detail.text === 'string' ? detail.text : '';
        var requestId = detail && detail.requestId ? String(detail.requestId) : ('req-' + now());
        if (!text.trim()) return false;
        if (relayCleanIsEmpty(text)) {
            // 只剩零宽空格 / 双向控制符这类会被后端清洗掉的字符：发出去后端会静默丢掉，本地气泡永远等不到回显
            setTimeout(function () { restoreDraft(requestId); }, 0);
            return false;
        }
        var refused = blockReason();
        if (refused) {
            toast(refusalToast(refused));
            // React 提交后会清空输入框：下一拍把原文放回去（不调 sendTextPayload，不发 WS）
            setTimeout(function () { restoreDraft(requestId); }, 0);
            return false;
        }
        var send = visitLineSender();
        if (!send) {
            setTimeout(function () { restoreDraft(requestId); }, 0);
            return false;
        }
        return dispatchVisitLine(send, text, requestId, detail.submitMethod).then(function (ok) {
            // 前端自己没发出去（会话没起来 / WS 未连等）：同样标「未送达」
            if (!ok) markNotDelivered(requestId, true);
            return ok;
        });
    };

    function visitLineSender() {
        if (window.appButtons && typeof window.appButtons.sendTextPayload === 'function') {
            return window.appButtons.sendTextPayload;
        }
        return typeof window.sendTextPayload === 'function' ? window.sendTextPayload : null;
    }

    /**
     * 把一句已过阶段检查的亲人句交出去：出本地气泡、记进等回显的列表、按当前收件人发 WS。
     * 返回 Promise<boolean>：false 表示前端自己没发出去（调用方决定怎么收尾）。
     */
    function dispatchVisitLine(send: SendVisitLine, text: string, requestId: string, submitMethod?: string, expectedCharacterName?: string, extra?: { messageId?: string; stickerBlocks?: StickerBlock[]; recipient?: Recipient }) {
        extra = extra || {};
        var messageId = extra.messageId ? String(extra.messageId) : ('visit-local-' + requestId);
        var stickerBlocks = Array.isArray(extra.stickerBlocks) && extra.stickerBlocks.length > 0 ? extra.stickerBlocks : null;
        var targetRecipient = extra.recipient || session.visit.recipient;
        var appState = window.appState;
        // 页面还没有普通文本会话：这句会先发开会话请求，串门路由只回 ack、并不起普通会话
        if (appState && appState.isTextSessionActive !== true) visitAckedTextSession = true;
        var host = getHost();
        if (host) {
            var existingMsgs = typeof host.getState === 'function' ? (host.getState().messages || []) : [];
            var alreadyExists = existingMsgs.some(function (m) { return m && m.id === messageId; });
            if (alreadyExists && typeof host.updateMessage === 'function') {
                host.updateMessage(messageId, {
                    blocks: stickerBlocks || [{ type: 'text', text: text.trim(), plain_text: true }],
                    status: 'sending'
                });
            } else if (typeof host.appendMessage === 'function') {
                host.appendMessage(localBubbleMessage(messageId, text.trim(), 'sending', stickerBlocks, targetRecipient));
            }
        }
        submitSeq += 1;
        pendingLocal.push({
            requestId: requestId,
            messageId: messageId,
            text: text.trim(),
            submitSeq: submitSeq,
            stickerBlocks: stickerBlocks
        });
        var options: SendOptions = {
            source: 'neko_visit:' + targetRecipient as SendOptions['source'],
            visitId: session.visit.visitId || '',
            requestId: requestId,
            // 串门只收文字：待发截图留在输入区，不上传、不清掉
            ignoreComposerAttachments: true,
            submitMethod: submitMethod,
            visitLine: true,
            skipAvatarInteractionDeferral: true
        };
        // 语音消息：发送链路等完开会话、真正发出前再核对一次录音时的角色
        if (expectedCharacterName) options.expectedCharacterName = expectedCharacterName;
        try {
            return Promise.resolve(send(text, options)).then(function (ok) { return ok !== false; }, function () { return false; });
        } catch (_) {
            return Promise.resolve(false);
        }
    }

    // ── 语音消息的转写文本（app-buttons.js 的 sendAudioMessagePayload）──────────
    // 串门接管输入框时，转写文本和亲人打字走同一条串门链路（收件人、visitId、neko_visit: source）。
    // 与打字不同的是：录音草稿留在聊天窗里，要等这句的结果出来再决定清不清草稿——
    // 后端回显（认领本地气泡）算已发出；按 request_id 拒收、前端没发出去都算被拒，草稿保留可重发。
    // 本机后端的拒收与回显都很快；迟迟等不到时按已发出处理，之后的拒收照打字那样标「未送达」。
    var AUDIO_LINE_VERDICT_MS = 10000;
    var audioLineWaiters = new Map<string, {
        settle(verdict: AudioVerdict): void;
        timer: ReturnType<typeof setTimeout> | 0;
    }>();   // request_id → {settle, timer}

    function settleAudioLine(requestId: string, outcome: AudioVerdict) {
        var waiter = audioLineWaiters.get(requestId);
        if (!waiter) return false;
        audioLineWaiters.delete(requestId);
        clearTimeout(waiter.timer);
        waiter.settle(outcome);
        return true;
    }

    /**
     * detail: {text, requestId}（requestId 是录音的 id，重试沿用同一个）。
     * 返回 Promise<'sent' | 'refused' | 'empty'>：'empty' 表示清洗后没有可发的字（当作没识别到语音）。
     * 被拒时不往文字输入框塞转写文本，也不留「未送达」气泡（草稿还在，重发会再出一条）。
     */
    I.submitVisitAudioTranscript = function submitVisitAudioTranscript(detail: AudioSubmission): Promise<AudioVerdict> {
        var text = detail && typeof detail.text === 'string' ? detail.text.trim() : '';
        var requestId = detail && typeof detail.requestId === 'string' ? detail.requestId : '';
        if (!requestId) return Promise.resolve('refused');
        if (!text || relayCleanIsEmpty(text)) return Promise.resolve('empty');
        // 录音属于别的角色（排队期间换了角色）：不发进这一场串门
        var expectedCharacterName = detail && typeof detail.expectedCharacterName === 'string' ? detail.expectedCharacterName : '';
        if (expectedCharacterName && expectedCharacterName !== currentCatgirl().trim()) return Promise.resolve('refused');
        var refused = blockReason();
        if (refused) {
            toast(refusalToast(refused));
            return Promise.resolve('refused');
        }
        // 同一段录音还在等结果（重复提交）：不再发第二次
        if (audioLineWaiters.has(requestId) || pendingLocal.some(function (entry) { return entry.requestId === requestId; })) {
            return Promise.resolve('refused');
        }
        var send = visitLineSender();
        if (!send) return Promise.resolve('refused');
        // 上次被拒后重发：本地气泡沿用同一个 id，先撤掉可能留下的旧气泡与迟到回显登记
        lateEchoBubbles.delete(requestId);
        var host = getHost();
        if (host && typeof host.removeMessage === 'function') host.removeMessage('visit-local-' + requestId);
        return new Promise<AudioVerdict>(function (resolve) {
            var waiter = { settle: resolve, timer: 0 as ReturnType<typeof setTimeout> | 0 };
            audioLineWaiters.set(requestId, waiter);
            dispatchVisitLine(send!, text, requestId, undefined, expectedCharacterName).then(function (ok) {
                if (!ok) {
                    markNotDelivered(requestId, true);
                    return;
                }
                // 真正发出去之后才开始等回显：发送前可能还要先开文本会话（自带更长的超时），
                // 那段时间里按已发出处理会清掉草稿，之后开会话失败就没法再报被拒
                if (audioLineWaiters.get(requestId) === waiter) {
                    waiter.timer = setTimeout(function () { settleAudioLine(requestId, 'sent'); }, AUDIO_LINE_VERDICT_MS);
                }
            });
        });
    };

    function takePending(requestId: string) {
        for (var i = 0; i < pendingLocal.length; i++) {
            if (pendingLocal[i].requestId === requestId) return pendingLocal.splice(i, 1)[0];
        }
        return null;
    }

    function markNotDelivered(requestId: string, restore: boolean) {
        var entry = takePending(requestId);
        if (!entry) return false;
        var host = getHost();
        // 还在等结果的语音消息被拒（restore：拒收 / 前端没发出去）：录音草稿留着重发，撤掉本地气泡即可。
        // 场次结束（restore=false）不算拒收——这句可能已经送达，照打字那样标「未送达」、留给迟到的回显认领
        if (restore && settleAudioLine(requestId, 'refused')) {
            if (host && typeof host.removeMessage === 'function') host.removeMessage(entry.messageId);
            if (typeof I.clearPendingRollbackDraft === 'function') I.clearPendingRollbackDraft(requestId);
            return true;
        }
        settleAudioLine(requestId, 'sent');
        if (host && typeof host.updateMessage === 'function') {
            var message = localBubbleMessage(entry.messageId, entry.text, 'failed', entry.stickerBlocks);
            message.blocks.push({ type: 'status', tone: 'warning', text: t('visit.input.notDelivered', '未送达') });
            host.updateMessage(entry.messageId, { blocks: message.blocks, status: 'failed' });
        }
        // 之后又提交过别的句子：输入框空着也不是「没动过」，不恢复（React 侧另外只填空输入框）
        if (restore && entry.submitSeq === submitSeq) {
            restoreDraft(requestId);
        } else if (typeof I.clearPendingRollbackDraft === 'function') {
            I.clearPendingRollbackDraft(requestId);
        }
        return true;
    }

    // 后端回显的本侧亲人句认领本地气泡：按回显带的 request_id 认领（丢过一次回显也不会错位）；
    // 回显带了 id 却不在等的列表里（别的窗口发的 / 早已标掉）就不认领。只有不带 id 的旧后端才按先进先出
    function claimLocalBubble(entry: LineEntry) {
        var claimed: LocalBubble | null | undefined = null;
        if (entry && entry.requestId) {
            claimed = takePending(entry.requestId);
            if (!claimed && lateEchoBubbles.has(entry.requestId)) {
                claimed = lateEchoBubbles.get(entry.requestId);
                lateEchoBubbles.delete(entry.requestId);
            }
        } else if (!entry || !entry.fromSnapshot) {
            claimed = pendingLocal.shift() || null;
        }
        if (claimed && typeof I.clearPendingRollbackDraft === 'function') I.clearPendingRollbackDraft(claimed.requestId);
        // 回显到了：等结果的语音消息算已发出
        if (claimed) settleAudioLine(claimed.requestId, 'sent');
        return claimed;
    }

    // ── 台词拼接 ────────────────────────────────────────────────────

    // (visit_id, line_id) → {clauses[], text, final, truncated, messageId, speaker, addressee, stallTimer}
    // line_id 每场重新计数：按场次分开存，漏了阶段帧时新一场的 h:1 不会撞上上一场留着的 h:1
    var lines = new Map<string, LineEntry>();

    function lineKey(visitId: string | null, lineId: string) {
        return String(visitId || '') + '|' + String(lineId || '');
    }

    function lineEntry(frame: VisitLineFrame) {
        var id = String(frame.line_id || '');
        if (!id) return null;
        var entryVisit = String(frame.visit_id || session.visit.visitId || '');
        var key = lineKey(entryVisit, id);
        var entry = lines.get(key);
        if (!entry) {
            entry = {
                // line_id 每场重新计数（h:1、g:1…）：气泡 id 带上场次，下一场的同号台词不会改到上一场的气泡
                lineId: id, visitId: entryVisit, clauses: [], text: '', final: false,
                truncated: false, messageId: 'visit-line-' + entryVisit + ':' + id, speaker: frame.speaker || {}, addressee: frame.addressee || {},
                peerName: '', peerShortId: '',
                stallTimer: 0, rendered: false, key: key
            };
            lines.set(key, entry);
            while (lines.size > 512) {
                var oldest = lines.keys().next().value!;
                var old = lines.get(oldest);
                if (old && old.stallTimer) clearTimeout(old.stallTimer);
                lines.delete(oldest);
            }
        }
        if (frame.speaker) entry.speaker = frame.speaker;
        if (frame.addressee) entry.addressee = frame.addressee;
        if (!entry.requestId && typeof frame.request_id === 'string' && frame.request_id) entry.requestId = frame.request_id;
        if (entry.visitId && entry.visitId === session.visit.visitId) {
            session.visit.everStarted = true;
            entry.peerName = session.visit.peerName || '';
            if (session.visit.peerShortId) entry.peerShortId = session.visit.peerShortId;
        } else if (entry.visitId) {
            var endedPeer = endedVisitPeers.get(entry.visitId);
            if (endedPeer) {
                if (!entry.peerName && endedPeer.peerName) entry.peerName = endedPeer.peerName;
                if (!entry.peerShortId && endedPeer.peerShortId) entry.peerShortId = endedPeer.peerShortId;
            }
        }
        // 全序键 (lp, side_rank)：同 lp 时 host 在前（§3.6.6 ①），两侧页面显示顺序一致
        if (typeof entry.lp !== 'number' && Number.isInteger(frame.lp)) entry.lp = frame.lp;
        var side = frame.speaker && frame.speaker.side;
        if (side === 'host' || side === 'guest') entry.sideRank = side === 'host' ? 0 : 1;
        return entry;
    }

    function lineOrder(a: LineEntry, b: LineEntry) {
        return a.lp !== b.lp ? a.lp! - b.lp! : (a.sideRank || 0) - (b.sideRank || 0);
    }

    /**
     * 新上屏的一行按 (lp, side_rank) 落位：这一场已上屏、键比它大的行里最早的那条之前。
     * 没有更晚的行（绝大多数情况）就返回 undefined，照常追加到末尾。
     */
    function lineSortKey(entry: LineEntry) {
        if (typeof entry.lp !== 'number') return undefined;
        var next = null as LineEntry | null;
        lines.forEach(function (other) {
            if (other === entry || !other.rendered || other.visitId !== entry.visitId || typeof other.lp !== 'number') return;
            if (lineOrder(other, entry) > 0 && (!next || lineOrder(other, next) < 0)) next = other;
        });
        // 没有更晚的行、而这一场已经留了结束消息（空闲快照抢在最后几句前面收了尾）：排到结束消息之前
        var anchorId = next ? next.messageId
            : (endedVisitIds.indexOf(entry.visitId) !== -1 ? endedMessageId(entry.visitId) : '');
        if (!anchorId) return undefined;
        var host = getHost();
        var messages = host && typeof host.getState === 'function' ? ((host.getState() || {}).messages || []) : [];
        var nextMessage: ChatMessage | null = null;
        for (var i = 0; i < messages.length; i++) {
            if (messages[i] && messages[i].id === anchorId) { nextMessage = messages[i]; break; }
        }
        if (!nextMessage || typeof nextMessage.sortKey !== 'number') return undefined;
        var before = -Infinity;
        messages.forEach(function (message: ChatMessage) {
            var key = message && message.sortKey;
            if (typeof key === 'number' && key < nextMessage!.sortKey! && key > before) before = key;
        });
        return before === -Infinity ? nextMessage.sortKey - 1 : (before + nextMessage.sortKey) / 2;
    }

    /** 已到的分片按 i 拼起来：中间缺的片留一个占位、不补洞。 */
    function assembleClauses(clauses: readonly unknown[]) {
        var out: string[] = [];
        for (var i = 0; i < clauses.length; i++) {
            out.push(typeof clauses[i] === 'string' ? clauses[i] as string : GAP_PLACEHOLDER);
        }
        return out.join('');
    }

    function peerCatNameForEntry(entry?: LineEntry) {
        if (entry && entry.visitId && entry.visitId !== session.visit.visitId) {
            return entry.peerName || peerCatFallbackName(entry.peerShortId);
        }
        return session.visit.peerName || peerCatFallbackName(session.visit.peerShortId || (entry && entry.peerShortId) || '');
    }

    function speakerAuthor(speaker: VisitParticipant, addressee?: VisitParticipant, entry?: LineEntry) {
        speaker = speaker || {};
        if (speaker.self === true) {
            if (speaker.kind === 'human') {
                // 用这一行自己的 side（本侧）比：重载后 /state 还没回来时 visit.side 还是空的
                var ownSide = speaker.side || session.visit.side;
                var toOwn = addressee && addressee.side === ownSide && addressee.kind === 'cat';
                return t('visit.speaker.toArrow', '{{from}} → {{to}}', {
                    from: userName(), to: toOwn ? ownCatName() : peerCatNameForEntry(entry)
                });
            }
            return ownCatName();
        }
        var name = String(speaker.name || '').trim();
        if (speaker.kind === 'human') {
            return name || session.visit.peerHumanLabel || t('visit.speaker.peerHuman', '对方的家里人');
        }
        return name || peerCatNameForEntry(entry);
    }

    function participantName(participant: VisitParticipant) {
        participant = participant || {};
        var explicit = String(participant.name || '').trim();
        if (explicit) return explicit;
        var own = participant.self === true || !!(participant.side && participant.side === session.visit.side);
        if (participant.kind === 'cat') return own ? ownCatName() : peerCatName();
        if (participant.kind === 'human') {
            return own ? userName() : (session.visit.peerHumanLabel || t('visit.speaker.peerHuman', '对方的家里人'));
        }
        return '';
    }

    /**
     * 人名已由气泡头展示；兼容旧端或模型偶发模仿历史标记而输出的
     * ``[名字] 正文`` / ``【名字】：正文``。句首名称后是空白、冒号或横线时，按无意义
     * 标签整体去掉；名称在句中，或句首后直接跟逗号等有语义标点时，只拆掉括号、保留
     * 名字。其它方括号内容保留。流式首片只到 ``[na`` 时先不上屏，避免前缀闪一下。
     */
    function withoutRepeatedSpeakerPrefix(text: string, speaker: VisitParticipant, addressee: VisitParticipant) {
        var raw = String(text || '');
        var candidate = raw.replace(/^\s+/, '');
        var names = [participantName(speaker), participantName(addressee)].filter(function (name, index, all) {
            return !!name && all.indexOf(name) === index;
        });
        for (var n = 0; n < names.length; n++) {
            var prefixes = ['[' + names[n] + ']', '【' + names[n] + '】'];
            for (var i = 0; i < prefixes.length; i++) {
                var prefix = prefixes[i];
                if (candidate.indexOf(prefix) === 0) {
                    var rest = candidate.slice(prefix.length);
                    if (!rest) return '';
                    if (/^[\s:：\-—]+/.test(rest)) return rest.replace(/^[\s:：\-—]+/, '');
                    return names[n] + rest;
                }
                if (candidate && prefix.indexOf(candidate) === 0) return '';
            }
        }
        var normalized = raw;
        names.forEach(function (name) {
            normalized = normalized.split('[' + name + ']').join(name);
            normalized = normalized.split('【' + name + '】').join(name);
        });
        return normalized;
    }

    function renderLine(entry: LineEntry) {
        if (!isUiWindow()) return;
        // 实时的自家猫娘台词已由后端提交到标准 assistant_response 链路，不再画第二个
        // 专用气泡。页面重载时普通助手消息不会恢复，必须用 transcript 快照补回历史台词。
        if (!entry.fromSnapshot && entry.speaker
                && entry.speaker.self === true && entry.speaker.kind === 'cat') return;
        // 协议偶尔会在上游模型失败时收到空的 delta / final。空内容不是一条可见消息，
        // 不应占出一个只有作者和时间的气泡；带“被打断”提示的空行仍保留提示。
        var visibleText = withoutRepeatedSpeakerPrefix(entry.text, entry.speaker, entry.addressee);
        if (relayCleanIsEmpty(visibleText) && !entry.truncated) {
            if (entry.final) removeRenderedLine(entry);
            return;
        }
        var adapter = window.appChat;
        if (!adapter || typeof adapter.renderVisitLine !== 'function') return;
        var notice = entry.truncated ? t('visit.stream.truncated', '（被打断）') : '';
        var claimed: LocalBubble | null | undefined = null;
        if (!entry.rendered && entry.final && (!entry.fromSnapshot || entry.requestId)
                && entry.speaker && entry.speaker.self === true && entry.speaker.kind === 'human') {
            // 本侧亲人句：认领发送时的本地气泡，原地换成后端清洗后的那一句。快照重放的行只按 request_id 认领
            // （不带 id 的历史行按顺序猜会占掉刚发出的那句的气泡）
            claimed = claimLocalBubble(entry);
            if (claimed) {
                entry.messageId = claimed.messageId;
                if (Array.isArray(claimed.stickerBlocks) && claimed.stickerBlocks.length > 0) {
                    entry.stickerBlocks = claimed.stickerBlocks.slice();
                }
            }
        }
        var lineBlocks = Array.isArray(entry.stickerBlocks) && entry.stickerBlocks.length > 0
            ? entry.stickerBlocks : undefined;
        adapter.renderVisitLine({
            messageId: entry.messageId,
            // 第一次上屏（含认领本地气泡）时按全序键落位；之后的分片 / 终稿原地更新，不再挪
            sortKey: entry.rendered ? undefined : lineSortKey(entry),
            speaker: entry.speaker,
            author: speakerAuthor(entry.speaker, entry.addressee, entry),
            avatarUrl: entry.speaker && entry.speaker.self !== true && entry.speaker.kind === 'cat' ? session.peerAvatarUrl : '',
            text: visibleText,
            blocks: lineBlocks,
            notice: notice,
            replace: !!claimed
        });
        entry.rendered = true;
    }

    function removeRenderedLine(entry: LineEntry) {
        if (!entry || !entry.rendered) return;
        var host = getHost();
        if (host && typeof host.removeMessage === 'function') host.removeMessage(entry.messageId);
        entry.rendered = false;
    }

    function armStall(entry: LineEntry) {
        if (entry.stallTimer) clearTimeout(entry.stallTimer);
        entry.stallTimer = setTimeout(function () {
            entry.stallTimer = 0;
            if (entry.final) return;
            // 20 s 没有新片、也没等到 final：本地截断（之后 final 到了照样全文覆盖）
            entry.truncated = true;
            entry.text = assembleClauses(entry.clauses);
            renderLine(entry);
        }, STREAM_STALL_MS);
    }

    function typingMatchesSpeaker(typingState: VisitTyping, speaker?: VisitParticipant) {
        if (!typingState || !speaker) return false;
        if (typingState.side && typingState.kind && speaker.side && speaker.kind) {
            return typingState.side === speaker.side && typingState.kind === speaker.kind;
        }
        return speakerAuthor(speaker) === typingState.name;
    }

    function onLineDelta(frame: VisitLineFrame) {
        var entry = lineEntry(frame);
        if (!entry || entry.final) return;  // 收口之后迟到的片不再动气泡
        var i = Number(frame.i);
        if (!Number.isInteger(i) || i < 0 || i > 4096) return;
        if (entry.aborted && i >= entry.clauses.length) return;   // 截断点之后的片不再上屏
        entry.clauses[i] = String(frame.text || '');
        entry.text = assembleClauses(entry.clauses);
        if (session.typing && typingMatchesSpeaker(session.typing, frame.speaker)) {
            session.typing = null;
            render();
        }
        renderLine(entry);
        armStall(entry);
    }

    function onLineFinal(frame: VisitLineFrame, fromSnapshot?: boolean) {
        var entry = lineEntry(frame);
        if (!entry) return;
        if (fromSnapshot) {
            entry.fromSnapshot = true;
        } else if (entry.fromSnapshot && entry.rendered) {
            // 快照先把这一句上了屏、实时终稿后到：是刚发出的那句（读快照时后端已记下、回显还在路上）。
            // 认领它的本地气泡并撤掉，不留一条一直「发送中」、收尾时又被标未送达的重复气泡
            entry.fromSnapshot = false;
            if (entry.speaker && entry.speaker.self === true && entry.speaker.kind === 'human') {
                var claimed = claimLocalBubble(entry);
                var host = getHost();
                if (claimed && host && typeof host.removeMessage === 'function') host.removeMessage(claimed.messageId);
            }
        }
        if (entry.stallTimer) { clearTimeout(entry.stallTimer); entry.stallTimer = 0; }
        entry.final = true;
        entry.text = String(frame.text || '');
        entry.truncated = frame.truncated === true;
        if (session.typing && typingMatchesSpeaker(session.typing, frame.speaker)) {
            session.typing = null;
            render();
        }
        // authoritative final 为空时，撤掉此前 delta 形成的半截气泡；否则会留下“空回复”。
        if (relayCleanIsEmpty(entry.text) && !entry.truncated) {
            removeRenderedLine(entry);
            return;
        }
        renderLine(entry);
    }

    function onLineAbort(frame: VisitLineFrame) {
        var entry = lineEntry(frame);
        if (!entry || entry.final) return;
        if (entry.stallTimer) { clearTimeout(entry.stallTimer); entry.stallTimer = 0; }
        if (frame.reason === 'rejected') {
            // 后端整行作废（协议校验没过）：不会再有可靠终稿，已开出的半截气泡撤掉
            var host = getHost();
            if (entry.rendered && host && typeof host.removeMessage === 'function') host.removeMessage(entry.messageId);
            lines.delete(entry.key);
            return;
        }
        var done = Number(frame.i_done);
        // 分片可丢：i_done 比本页收到的多时补齐长度，缺的片照样显示占位，之后到的迟片还能落位
        if (Number.isInteger(done) && done >= 0 && done <= 4096) entry.clauses.length = done;
        entry.aborted = true;
        entry.truncated = true;
        entry.text = assembleClauses(entry.clauses);
        renderLine(entry);
    }

    function onTyping(frame: VisitTypingFrame) {
        var speaker = frame.speaker || {};
        if (frame.on === true) {
            session.typing = {
                name: speakerAuthor(speaker),
                side: speaker.side || '',
                kind: speaker.kind || '',
                until: now() + TYPING_CLEAR_MS
            };
        } else {
            session.typing = null;
        }
        if (typingTimer) clearTimeout(typingTimer);
        typingTimer = setTimeout(function () { session.typing = null; typingTimer = 0; render(); }, TYPING_CLEAR_MS);
        render();
    }

    // ── 结束后该场系统消息（折叠区：查看详情 / 导出 / 举报）──────────────

    function endedMessageId(visitId: string) {
        return 'visit-ended-' + visitId;
    }

    function appendEndedMessage(ended: EndedVisit) {
        if (!isUiWindow() || !ended.visitId) return;
        var host = getHost();
        if (!host || typeof host.appendMessage !== 'function') return;
        var text = ended.peerName
            ? t('visit.ended.bodyWith', '和 {{name}} 的串门结束了', { name: ended.peerName })
            : t('visit.ended.body', '这场串门结束了');
        host.appendMessage({
            id: endedMessageId(ended.visitId),
            role: 'system',
            author: currentCatgirl() || 'visit',
            time: typeof window.getCurrentTimeString === 'function' ? window.getCurrentTimeString() : '',
            createdAt: now(),
            blocks: [
                { type: 'text', text: text, plain_text: true },
                { type: 'buttons', buttons: [
                    { id: 'more', label: t('visit.ended.more', '更多…'), action: ENDED_ACTION, variant: 'secondary',
                      payload: { visit_id: ended.visitId } }
                ] }
            ],
            status: 'sent'
        });
    }

    function ensureEndedMessage(ended: EndedVisit) {
        var exists = messagesSnapshot().some(function (m) { return m && m.id === endedMessageId(ended.visitId); });
        if (!exists) {
            if (ended.side) rememberSide(ended.visitId, ended.side);
            session.lastEnded = ended;
            appendEndedMessage(ended);
        }
    }

    function expandEndedMessage(message: ChatMessage, visitId: string) {
        var host = getHost();
        if (!host || typeof host.updateMessage !== 'function' || !message) return;
        var blocks: VisitBlock[] = (message.blocks || []).filter(function (block) { return block.type !== 'buttons'; });
        blocks.push({ type: 'buttons', buttons: [
            { id: 'details', label: t('visit.details.open', '查看详情'), action: DETAILS_ACTION, payload: { visit_id: visitId } },
            { id: 'export', label: t('visit.export.button', '导出转录'), action: EXPORT_ACTION, payload: { visit_id: visitId } },
            { id: 'report', label: t('visit.report.button', '举报'), action: REPORT_ACTION, variant: 'danger', payload: { visit_id: visitId } }
        ] });
        host.updateMessage(message.id, { blocks: blocks });
    }

    // ── 详情视图（云端；一次一页，按 next_cursor 翻）─────────────────────

    function detailsUrl(visitId: string, cursor: string) {
        var url = '/api/visit/details/' + encodeURIComponent(visitId) + '?catgirl=' + encodeURIComponent(currentCatgirl());
        if (cursor) url += '&cursor=' + encodeURIComponent(cursor);
        return url;
    }

    function detailsError(status: number, code: string) {
        if (status === 403) return t('visit.details.forbidden', '你不是这场串门的参与者，看不了');
        if (status === 404) return t('visit.details.notFound', '找不到这场串门的记录');
        if (status === 409 && code === 'VISIT_LOGIN_REQUIRED') return t('visit.status.VISIT_LOGIN_REQUIRED', '请先登录');
        return t('visit.details.unavailable', '暂时连不上串门服务，稍后再试');
    }

    function versionLabel(role: string) {
        return role === 'host' ? t('visit.details.hostCopy', '邀请方记录') : t('visit.details.guestCopy', '来访方记录');
    }

    function rowNode(row: DetailRow, requesterRole: VisitSide | null) {
        var box = document.createElement('div');
        box.className = 'visit-details-row is-' + String(row.status || '');
        var mark = document.createElement('span');
        mark.className = 'visit-details-mark';
        var statusKey = ({ agree: 'agree', only_host: 'onlyHost', only_guest: 'onlyGuest', differ: 'differ' } as Record<string, string>)[row.status] || 'agree';
        mark.textContent = t('visit.details.status.' + statusKey, row.status || '');
        box.appendChild(mark);
        var versions: VisitSide[] = row.status === 'differ' ? ['host', 'guest'] : [row.host ? 'host' : 'guest'];
        versions.forEach(function (role) {
            var copy = row[role];
            if (!copy) return;
            var item = document.createElement('div');
            item.className = 'visit-details-copy';
            if (row.status === 'differ') {
                var label = document.createElement('span');
                label.className = 'visit-details-copy-label';
                label.textContent = versionLabel(role);
                item.appendChild(label);
            }
            var who = document.createElement('span');
            who.className = 'visit-details-from';
            who.textContent = transcriptSpeakerLabel(row.side, copy.from, requesterRole);
            item.appendChild(who);
            var text = document.createElement('span');
            text.className = 'visit-details-text';
            text.textContent = String(copy.text || '') + (copy.truncated ? ' ' + t('visit.stream.truncated', '（被打断）') : '');
            item.appendChild(text);
            box.appendChild(item);
        });
        return box;
    }

    /** 查看详情：GET /api/visit/details/{visit_id}（无末尾斜杠），带 next_cursor 就出「下一页」。 */
    async function openDetails(visitId: string) {
        var body = document.createElement('div');
        body.className = 'visit-details';
        var summary = document.createElement('div');
        summary.className = 'visit-details-summary';
        var list = document.createElement('div');
        list.className = 'visit-details-lines';
        body.appendChild(summary);
        body.appendChild(list);
        var dialog = openDialog({
            title: t('visit.details.title', '这场串门的详情'),
            lines: [t('visit.details.loading', '正在读取…')],
            body: body,
            buttons: [{ id: 'close', label: t('visit.common.close', '关闭') }]
        });
        var requesterRole: VisitSide | null = null;
        var loadPage = async function (cursor: string) {
            var result = await api<VisitDetails>('GET', detailsUrl(visitId, cursor));
            if (dialog.closed) return;
            if (result.status !== 200 || !result.body) {
                dialog.setLines([{ text: detailsError(result.status, bodyCode(result)), tone: 'warning' }]);
                return;
            }
            var data = result.body;
            if (data.requester_role === 'host' || data.requester_role === 'guest') requesterRole = data.requester_role;
            if (!cursor) {
                dialog.setLines([]);
                var duration = Math.max(0, Number(data.duration_s) || 0);
                var parts = [
                    t('visit.details.duration', '时长：{{m}} 分 {{s}} 秒', { m: Math.floor(duration / 60), s: duration % 60 }),
                    t('visit.details.freeMinutes', '扣减的免费分钟：{{n}}', { n: Number(data.free_minutes_deducted) || 0 })
                ];
                var usage = data.usage;
                parts.push(usage
                    ? t('visit.details.usage', '用量：输入 {{in}} tokens，输出 {{out}} tokens；语音 {{req}} 次、{{chars}} 字', {
                        in: Number(usage.llm_input_tokens) || 0, out: Number(usage.llm_output_tokens) || 0,
                        req: Number(usage.tts_requests) || 0, chars: Number(usage.tts_chars) || 0
                    })
                    : t('visit.details.usageNone', '用量：暂无记录'));
                if (data.uploaded && (data.uploaded.host === false || data.uploaded.guest === false)) {
                    parts.push(t('visit.details.uploadedPartial', '目前只有一方的记录传上来了'));
                }
                parts.forEach(function (line) {
                    var p = document.createElement('p');
                    p.textContent = line;
                    summary.appendChild(p);
                });
                var heading = document.createElement('p');
                heading.className = 'visit-details-heading';
                heading.textContent = t('visit.details.transcript', '完整转录');
                summary.appendChild(heading);
            }
            (Array.isArray(data.lines) ? data.lines : []).forEach(function (row) {
                list.appendChild(rowNode(row || {}, requesterRole));
            });
            var next = typeof data.next_cursor === 'string' && data.next_cursor ? data.next_cursor : '';
            var buttons: DialogButton[] = [{ id: 'close', label: t('visit.common.close', '关闭') }];
            if (next) {
                buttons.push({
                    id: 'next', label: t('visit.details.nextPage', '下一页'), variant: 'primary',
                    onClick: function () { dialog.setButtons([{ id: 'close', label: t('visit.common.close', '关闭') }]); loadPage(next); }
                });
            }
            dialog.setButtons(buttons);
        };
        await loadPage('');
        return dialog;
    }

    // ── 导出转录（按响应 source 分两种形态）──────────────────────────────

    function transcriptSpeakerLabel(side: string, from: string | undefined, mySide: string | null) {
        var kind = String(from || '').indexOf('human') !== -1 ? 'human' : 'cat';
        if (mySide !== 'host' && mySide !== 'guest') {
            // 不知道本侧是哪边：不猜「我 / 对方」，按邀请方 / 来访方标
            if (side === 'host') return kind === 'cat' ? t('visit.export.hostCat', '邀请方的猫娘') : t('visit.export.hostHuman', '邀请方的家里人');
            return kind === 'cat' ? t('visit.export.guestCat', '来访方的猫娘') : t('visit.export.guestHuman', '来访方的家里人');
        }
        var mine = side === mySide;
        if (kind === 'cat') return mine ? t('visit.export.ownCat', '我家猫娘') : t('visit.export.peerCat', '对方的猫娘');
        return mine ? t('visit.export.ownHuman', '我') : t('visit.export.peerHuman', '对方的家里人');
    }

    function formatTs(ts: unknown) {
        var value = Number(ts);
        if (!Number.isFinite(value) || value <= 0) return '';
        try {
            return new Date(value * 1000).toLocaleString();
        } catch (_) {
            return '';
        }
    }

    /** 按 source 分支：spool / memory 是本地完整形态，cloud / upload 是精简形态（缺的字段不显示、不补假值）。 */
    function buildTranscriptText(doc: Transcript) {
        var out = [t('visit.export.fileTitle', '串门转录') + (doc && doc.visit_id ? ' ' + doc.visit_id : '')];
        var lines = Array.isArray(doc && doc.lines) ? doc.lines! : [];
        var full = doc && (doc.source === 'spool' || doc.source === 'memory');
        if (full) {
            // 本地完整形态：没有 role，本侧是 speaker_kind 所在一侧的反面无从得知——按记录里本侧亲人 / 猫娘标记判断
            var mySide = doc.side || sideOfVisit(doc.visit_id);
            lines.forEach(function (line) {
                var label = transcriptSpeakerLabel(line.side, line.speaker_kind === 'human' ? 'human' : 'cat', mySide);
                var stamp = formatTs(line.ts);
                out.push((stamp ? '[' + stamp + '] ' : '') + label + '：' + String(line.text || '')
                    + (line.truncated ? ' ' + t('visit.stream.truncated', '（被打断）') : ''));
            });
        } else {
            var role = doc && (doc.role === 'host' || doc.role === 'guest') ? doc.role : null;
            lines.forEach(function (line) {
                var label = transcriptSpeakerLabel(line.side, line.from, role);
                var stamp = formatTs(line.ts);
                out.push((stamp ? '[' + stamp + '] ' : '') + label + '：' + String(line.text || '')
                    + (line.truncated ? ' ' + t('visit.stream.truncated', '（被打断）') : ''));
            });
        }
        return out.join('\n');
    }

    // 本侧按场次记（本地完整形态的转录不带本侧）：页面上见过的每场记一笔，最多留 64 场
    var SIDES_KEY = 'nekoVisitSides';

    function rememberSide(visitId: string, side: string | null) {
        if (!VISIT_ID_RE.test(String(visitId || '')) || (side !== 'host' && side !== 'guest')) return;
        try {
            var map: Record<string, VisitSide> = JSON.parse(localStorage.getItem(SIDES_KEY) || '{}') || {};
            if (map[visitId] === side) return;
            delete map[visitId];
            map[visitId] = side;
            var keys = Object.keys(map);
            while (keys.length > 64) delete map[keys.shift()!];
            localStorage.setItem(SIDES_KEY, JSON.stringify(map));
        } catch (_) { /* noop */ }
    }

    function sideOfVisit(visitId: string) {
        if (session.visit.visitId === visitId && session.visit.side) return session.visit.side;
        if (session.lastEnded && session.lastEnded.visitId === visitId && session.lastEnded.side) return session.lastEnded.side;
        try {
            var map: Record<string, VisitSide> = JSON.parse(localStorage.getItem(SIDES_KEY) || '{}') || {};
            var side = map[visitId];
            return side === 'host' || side === 'guest' ? side : null;
        } catch (_) {
            return null;
        }
    }

    async function exportTranscript(visitId: string) {
        var url = '/api/visit/transcript?catgirl=' + encodeURIComponent(currentCatgirl()) + '&visit_id=' + encodeURIComponent(visitId);
        var result = await api<Transcript>('GET', url);
        if (result.status === 404) {
            toast(t('visit.export.gone', '本机副本已清理，登录并联网后可从云端导出'), 6000);
            return null;
        }
        if (result.status === 502) {
            toast(t('visit.export.incomplete', '云端记录不完整，暂时没法导出'), 6000);
            return null;
        }
        if (result.status !== 200 || !result.body) {
            toast(t('visit.export.failed', '导出失败，请稍后再试'));
            return null;
        }
        var text = buildTranscriptText(result.body);
        try {
            var blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
            var href = URL.createObjectURL(blob);
            var a = document.createElement('a');
            a.href = href;
            a.download = 'visit-' + visitId + '.txt';
            (document.body || document.documentElement).appendChild(a);
            a.click();
            a.parentNode?.removeChild(a);
            setTimeout(function () { URL.revokeObjectURL(href); }, 1000);
        } catch (_) {
            toast(t('visit.export.failed', '导出失败，请稍后再试'));
        }
        return text;
    }

    // ── 举报（本机 POST /api/visit/report，后端代转）─────────────────────

    async function openReport(visitId: string, sourceMessage: ChatMessage) {
        var body = document.createElement('div');
        body.className = 'visit-report';
        var reasonField = document.createElement('div');
        reasonField.className = 'visit-report-reason-field nk-field';
        var select = document.createElement('select');
        select.className = 'visit-report-reason';
        REPORT_REASONS.forEach(function (reason) {
            var option = document.createElement('option');
            option.value = reason;
            option.textContent = t('visit.report.reason.' + reason, reason);
            select.appendChild(option);
        });
        var note = document.createElement('textarea');
        note.className = 'visit-report-note nk-textarea';
        note.maxLength = REPORT_NOTE_MAX;
        note.placeholder = t('visit.report.notePlaceholder', '补充说明（可选，最多 500 字）');
        var includeLabel = document.createElement('label');
        includeLabel.className = 'visit-report-include nk-check';
        var include = document.createElement('input');
        include.type = 'checkbox';
        include.checked = true;
        var includeMark = document.createElement('i');
        includeMark.className = 'nk-pawmark';
        includeMark.setAttribute('aria-hidden', 'true');
        var includeText = document.createElement('span');
        includeText.className = 'nk-check__title';
        includeText.textContent = t('visit.report.includeTranscript', '附上这场的对话记录');
        includeLabel.appendChild(include);
        includeLabel.appendChild(includeMark);
        includeLabel.appendChild(includeText);
        reasonField.appendChild(select);
        if (window.NekoIcons) reasonField.appendChild(window.NekoIcons.create('chev-down'));
        body.appendChild(reasonField);
        body.appendChild(note);
        body.appendChild(includeLabel);
        let submit: (handle: VisitDialog) => Promise<void>;
        var dialog = openDialog({
            title: t('visit.report.title', '举报这场串门'),
            lines: [],
            body: body,
            buttons: [
                { id: 'cancel', label: t('visit.common.cancel', '取消') },
                { id: 'submit', label: t('visit.report.submit', '提交举报'), variant: 'danger', onClick: function (handle) { submit(handle); } }
            ]
        });
        var submitButtons = function (busy: boolean) {
            return [
                { id: 'cancel', label: t('visit.common.cancel', '取消'), disabled: busy },
                { id: 'submit', label: t('visit.report.submit', '提交举报'), variant: 'danger', disabled: busy,
                  onClick: function (h: VisitDialog) { submit(h); } }
            ];
        };
        submit = async function (handle: VisitDialog) {
            handle.setButtons(submitButtons(true));
            var result = await api<{ queued?: boolean }>('POST', '/api/visit/report', {
                visit_id: visitId,
                reason: select.value,
                note: String(note.value || '').slice(0, REPORT_NOTE_MAX),
                include_transcript: !!include.checked
            });
            if (handle.closed) return;
            var code = bodyCode(result);
            var queuedLogin = result.status === 409 && code === 'VISIT_LOGIN_REQUIRED' && result.body && result.body.queued === true;
            var terminal = true;
            if (result.status === 200) {
                toast(t('visit.report.done', '举报已提交'));
                markReportButton(sourceMessage, t('visit.report.doneButton', '已举报'));
            } else if (result.status === 202 && result.body && result.body.queued === true) {
                toast(t('visit.report.queued', '举报已记录，网络恢复后自动提交'), 6000);
                markReportButton(sourceMessage, t('visit.report.queuedButton', '已排队'));
            } else if (result.status === 409 && code === 'already_queued') {
                toast(t('visit.report.already', '这场已经举报过了'));
                markReportButton(sourceMessage, t('visit.report.queuedButton', '已排队'));
            } else if (queuedLogin) {
                // 已先落盘排队，只是要原账号重新登录才能送出
                toast(t('visit.report.queuedLogin', '举报已记录，重新登录原来的账号后会自动提交'), 6000);
                markReportButton(sourceMessage, t('visit.report.queuedButton', '已排队'));
            } else if (result.status === 404) {
                toast(t('visit.details.notFound', '找不到这场串门的记录'));
            } else {
                terminal = false;
            }
            if (terminal) {
                handle.close('done');
                return;
            }
            // 没保存下来（网络 / 403 / 5xx / 没登录）：框留着，选的原因和补充说明都还在，可以直接再提交
            handle.setLines([{
                text: result.status === 409 && code === 'VISIT_LOGIN_REQUIRED'
                    ? t('visit.status.VISIT_LOGIN_REQUIRED', '请先登录')
                    : t('visit.report.persistFailed', '举报没能保存，请重试'),
                tone: 'warning'
            }]);
            handle.setButtons(submitButtons(false));
        };
        return dialog;
    }

    function markReportButton(message: ChatMessage, label: string) {
        var host = getHost();
        if (!message || !host || typeof host.updateMessage !== 'function') return;
        var blocks = (message.blocks || []).map(function (block) {
            if (block.type !== 'buttons') return block;
            return Object.assign({}, block, {
                buttons: block.buttons.map(function (button) {
                    if (button.action !== REPORT_ACTION) return button;
                    return Object.assign({}, button, { label: label, disabled: true });
                })
            });
        });
        host.updateMessage(message.id, { blocks: blocks });
    }

    // ── 回家汇报（debrief）芯片 ──────────────────────────────────────

    var debriefSeen = new Set<string>();   // 已渲染过的块 request_id（重放去重）

    function debriefRequestIdOf(messageId: string) {
        // appendReactChatBlocks 的消息 id = 'plugin-blocks-' + request_id + '-' + 时间戳 + '-' + 序号
        var match = /^plugin-blocks-(.+)-\d+-\d+$/.exec(String(messageId || ''));
        return match && parseDebriefRequestId(match[1]) ? match[1] : '';
    }

    function messagesSnapshot() {
        var host = getHost();
        var state = host && typeof host.getState === 'function' ? host.getState() : null;
        return state && Array.isArray(state.messages) ? state.messages : [];
    }

    function findDebriefMessages(predicate: (requestId: string, message: ChatMessage) => boolean | null) {
        return messagesSnapshot().filter(function (message: ChatMessage) {
            var requestId = debriefRequestIdOf(message && message.id);
            return requestId && predicate(requestId, message);
        });
    }

    function parseDebriefRequestId(requestId?: string) {
        var m = /^visit-debrief(-preview|-failed)?:([A-Za-z0-9_-]{22})(?::(\d+))?$/.exec(String(requestId || ''));
        if (!m) return null;
        return {
            kind: m[1] === '-preview' ? 'preview' : (m[1] === '-failed' ? 'failed' : 'chips'),
            visitId: m[2],
            seq: m[3] !== undefined ? Number(m[3]) : null
        };
    }

    /**
     * 改一条芯片 / 预览块 / 失败块：按钮置灰（disable: 'all' | [choice...]）并（可选）追加一条状态。
     * 同一条状态不重复追加。
     */
    function patchDebriefMessage(message: ChatMessage, disable: ChoiceSelection, statusText?: string, tone?: string) {
        var host = getHost();
        if (!message || !host || typeof host.updateMessage !== 'function') return;
        var blocks = (message.blocks || []).map(function (block) {
            if (block.type !== 'buttons') return block;
            return Object.assign({}, block, {
                buttons: block.buttons.map(function (button) {
                    var choice = button.payload && button.payload.choice;
                    var off = disable === 'all' || (Array.isArray(disable) && disable.indexOf(choice!) !== -1);
                    return off ? Object.assign({}, button, { disabled: true }) : button;
                })
            });
        });
        if (statusText) {
            var last = blocks[blocks.length - 1];
            if (!(last && last.type === 'status' && last.text === statusText)) {
                blocks.push({ type: 'status', tone: tone || 'info', text: statusText });
            }
        }
        message.blocks = blocks;
        host.updateMessage(message.id, { blocks: blocks });
    }

    function abandonStatusText(written?: DebriefWrites, unconfirmed?: DebriefWrites) {
        unconfirmed = unconfirmed || {};
        written = written || {};
        // 不明优先：有结果不明的写入就不能说「没有写入」
        if (unconfirmed.facts || unconfirmed.cache) return t('visit.debrief.abandonedUnknown', '已放弃：有一部分可能已写入，未能确认');
        if (written.facts) return t('visit.debrief.abandonedPartial', '已放弃：事实已写入，日记没有写入');
        return t('visit.debrief.abandoned', '已放弃，没有写入');
    }

    function sameVisitFailures(visitId: string) {
        return findDebriefMessages(function (requestId: string) {
            var parsed = parseDebriefRequestId(requestId);
            return parsed && parsed.kind === 'failed' && parsed.visitId === visitId;
        });
    }

    function seqOfMessage(message: ChatMessage) {
        var parsed = parseDebriefRequestId(debriefRequestIdOf(message.id));
        return parsed ? parsed.seq : null;
    }

    function previewMessages(visitId: string) {
        return findDebriefMessages(function (requestId: string) { return requestId === 'visit-debrief-preview:' + visitId; });
    }

    function chipMessages(visitId: string) {
        return findDebriefMessages(function (requestId: string) { return requestId === 'visit-debrief:' + visitId; });
    }

    function removeSupersededChipMessages(currentRequestId: string) {
        var host = getHost();
        if (!host || typeof host.removeMessage !== 'function') return;
        findDebriefMessages(function (requestId: string) {
            var parsed = parseDebriefRequestId(requestId);
            return requestId !== currentRequestId && parsed && parsed.kind === 'chips';
        }).forEach(function (message: ChatMessage) {
            host!.removeMessage!(message.id);
        });
    }

    function greyFailuresUpTo(visitId: string, seq: number, inclusive: boolean, statusText?: string) {
        sameVisitFailures(visitId).forEach(function (message: ChatMessage) {
            var s = seqOfMessage(message);
            if (s === null) return;
            if (inclusive ? s <= seq : s < seq) patchDebriefMessage(message, 'all', statusText, 'info');
        });
    }

    function onDebriefFrame(frame: DebriefFrame) {
        var visitId = String(frame.visit_id || '');
        if (!VISIT_ID_RE.test(visitId) || !isUiWindow()) return;
        var phase = frame.phase;
        var seq = Number(frame.seq);
        var committing = t('visit.debrief.committing', '正在记…暂时没写进去会自动再试');
        if (phase === 'committing') {
            previewMessages(visitId).forEach(function (m) { patchDebriefMessage(m, ['forget'], committing, 'info'); });
            if (Number.isInteger(seq)) greyFailuresUpTo(visitId, seq, true, committing);
        } else if (phase === 'commit_failed') {
            previewMessages(visitId).forEach(function (m) { patchDebriefMessage(m, 'all'); });
            if (Number.isInteger(seq)) greyFailuresUpTo(visitId, seq, false);
        } else if (phase === 'voided') {
            previewMessages(visitId).forEach(function (m) {
                patchDebriefMessage(m, 'all', t('visit.debrief.previewVoided', '这份记录已作废，没有写入'), 'warning');
            });
        } else if (phase === 'preview') {
            chipMessages(visitId).forEach(function (m) { patchDebriefMessage(m, 'all'); });
        } else if (phase === 'chosen') {
            var target = findDebriefMessages(function (requestId: string) { return requestId === frame.request_id; });
            var choice = frame.choice;
            var text = '';
            if (choice === 'diary') text = t('visit.debrief.savedDiary', '已记成日记，并留下了一条共同经历');
            else if (choice === 'forget') text = t('visit.debrief.forgot', '好的，这次不记');
            else if (choice === 'abandoned') {
                var parsed = parseDebriefRequestId(frame.request_id);
                text = parsed && parsed.kind === 'failed' ? abandonStatusText(frame.written, frame.unconfirmed) : '';
            }
            target.forEach(function (m) { patchDebriefMessage(m, 'all', text, choice === 'diary' ? 'success' : 'info'); });
            if (choice === 'abandoned') greyFailuresUpTo(visitId, Number.isInteger(seq) ? seq : Infinity, true);
        }
    }

    /**
     * app-websocket.js 的 chat_blocks 分支先问这里：串门芯片 / 预览块 / 失败块按 request_id 去重、
     * 渲染后回 visit_debrief_chip_ack。返回 true 表示已处理（渲染或判重跳过）。
     */
    function handleChatBlocks(response: ChatBlocksFrame) {
        var requestId = response && typeof response.request_id === 'string' ? response.request_id : '';
        var parsed = parseDebriefRequestId(requestId);
        if (!parsed) return false;
        if (!isUiWindow()) return true;
        var seenOnThisConnection = debriefSeen.has(requestId);
        var already = seenOnThisConnection || findDebriefMessages(function (id: string) { return id === requestId; }).length > 0;
        // 重连后 debriefSeen 会清空：即使当前 request_id 已经在历史里，也借这次
        // 权威重放把旧版本遗留的多张初始问题收口。相同连接上的迟到重复帧则不再
        // 触碰更新的问题，避免旧 request_id 反过来移除新卡片。
        if (parsed.kind === 'chips' && !seenOnThisConnection) removeSupersededChipMessages(requestId);
        if (!already) {
            // 每次串门都会产生一个新的“是否记日记”问题。用户连续串门但没有立刻
            // 选择时，旧问题仍保留在 spool 里供以后处理，却不应在聊天窗里堆成一列。
            // 只收起更早的初始问题；已经进入预览 / 写入失败流程的卡片继续保留。
            if (typeof window.appendReactChatBlocks !== 'function' || !window.appendReactChatBlocks(response)) return true;
            if (parsed.kind === 'failed' && parsed.seq !== null) {
                // 新版失败块到了：同一场更早的失败块按钮全部置灰（只留当前版可点）
                greyFailuresUpTo(parsed.visitId, parsed.seq, false);
            }
        }
        debriefSeen.add(requestId);
        sendSocketFrame({ action: 'visit_debrief_chip_ack', visit_id: parsed.visitId, request_id: requestId });
        return true;
    }

    async function postDebriefChoice(payload: DebriefChoice) {
        // 请求体 = 被点按钮的 payload 原样 + 发起页角色名（不挑字段重拼，免得丢 seq）
        var body = Object.assign({}, payload, { lanlan_name: currentCatgirl() });
        return api<ChoiceResult>('POST', '/api/visit/debrief/choice', body);
    }

    async function onDebriefAction(message: ChatMessage, action: ChatAction) {
        var payload = action && action.payload && typeof action.payload === 'object' ? action.payload : {};
        var visitId = String(payload.visit_id || '');
        var choice = String(payload.choice || '');
        if (!VISIT_ID_RE.test(visitId) || !choice) return;
        var requestId = debriefRequestIdOf(message && message.id);
        var parsed = parseDebriefRequestId(requestId) || { kind: 'chips', visitId: visitId, seq: null };
        var fromFailure = parsed.kind === 'failed';
        var committing = t('visit.debrief.committing', '正在记…暂时没写进去会自动再试');

        if (choice === 'abandon') {
            var unconfirmed = payload.unconfirmed || {};
            var written = payload.written || {};
            var question = '';
            if (unconfirmed.facts || unconfirmed.cache) question = t('visit.debrief.abandonUnknownConfirm', '有一部分可能已经写进记忆、没能确认，放弃后也不会撤回。确定放弃吗？');
            else if (written.facts && !written.cache) question = t('visit.debrief.abandonPartialConfirm', '事实已经写入，撤不回来；日记没有写入。确定放弃吗？');
            if (question && !(await confirmDialog(question, { danger: true }))) return;
        }

        // 点下立即置灰
        if (parsed.kind === 'chips') {
            patchDebriefMessage(message, 'all', choice === 'diary' ? t('visit.debrief.generating', '正在整理…') : '', 'info');
        } else if (fromFailure && choice === 'confirm') {
            patchDebriefMessage(message, 'all', committing, 'info');
        } else {
            patchDebriefMessage(message, 'all');
        }

        var result = await postDebriefChoice(payload);
        var status = result.status;
        var body = result.body || {};
        var error = String(body.error || body.code || '');

        if (status === 200) {
            if (body.applied === 'preview') {
                // 预览块平常由后端 chat_blocks 推来；推送没到这一页（显示连接断了 / 写失败）时，
                // 用应答里同一份块补上屏（按 request_id 去重：推送先到 / 后到都只留一份）。前端不自己拼预览
                var frame = body.chat_blocks;
                if (frame && frame.type === 'chat_blocks' && frame.request_id === 'visit-debrief-preview:' + visitId) {
                    handleChatBlocks(frame);
                    onDebriefFrame({ visit_id: visitId, phase: 'preview' });
                }
                return;
            }
            if (body.applied === 'diary') {
                patchDebriefMessage(message, 'all', t('visit.debrief.savedDiary', '已记成日记，并留下了一条共同经历'), 'success');
                return;
            }
            if (body.applied === 'forget') {
                patchDebriefMessage(message, 'all', t('visit.debrief.forgot', '好的，这次不记'), 'info');
                return;
            }
            if (body.applied === 'abandoned') {
                patchDebriefMessage(message, 'all', abandonStatusText(body.written, body.unconfirmed), 'info');
                greyFailuresUpTo(visitId, parsed.seq === null ? Infinity : parsed.seq, true);
                return;
            }
            return;
        }
        if (status === 409 && error === 'already_chosen') {
            if (body.completed === true) {
                patchDebriefMessage(message, 'all');
            } else if (body.state === 'commit_failed') {
                patchDebriefMessage(message, 'all');
            } else if (body.state === 'committing') {
                if (parsed.kind === 'preview') {
                    // 记忆服务恢复后还能从这里手动再试一次
                    restoreButtons(message, ['confirm']);
                    patchDebriefMessage(message, ['forget'], committing, 'info');
                } else {
                    patchDebriefMessage(message, 'all', committing, 'info');
                }
            }
            return;
        }
        if (status === 409 && error === 'not_previewed') {
            // 预览已失效：芯片恢复可点，需要重新点「记成日记」
            restoreButtons(message, 'all');
            return;
        }
        if (status === 409 && (error === 'stale_failure' || error === 'not_failed')) {
            // 点的是旧版失败块：只置灰它和更早的失败块，新版失败块保持可点，不弹错误
            patchDebriefMessage(message, 'all');
            if (parsed.seq !== null) greyFailuresUpTo(visitId, parsed.seq, true);
            return;
        }
        if (status === 502 && error === 'commit_failed') {
            // 「写入失败」块由后端推来；预览块两钮置灰
            previewMessages(visitId).forEach(function (m) { patchDebriefMessage(m, 'all'); });
            patchDebriefMessage(message, 'all');
            return;
        }
        if (status === 503) {
            if (choice === 'diary') {
                restoreButtons(message, 'all');
                toast(t('visit.choice.retryLater', '这会儿没整理出来，稍后再点一次'));
            } else if (choice === 'confirm' && fromFailure) {
                // 已转后台退避：失败块保持置灰、只显示「正在记」
                patchDebriefMessage(message, 'all', committing, 'info');
            } else if (choice === 'confirm') {
                restoreButtons(message, ['confirm']);
                patchDebriefMessage(message, ['forget'], committing, 'info');
            } else {
                restoreButtons(message, 'all');
                toast(t('visit.error.generic', '操作失败，请重试'));
            }
            return;
        }
        if (status === 404) {
            patchDebriefMessage(message, 'all', t('visit.choice.expired', '这次串门的记录已经过期了'), 'warning');
            return;
        }
        // 其他（400 / 网络错）：恢复可点，让用户再试
        restoreButtons(message, 'all');
        toast(t('visit.error.generic', '操作失败，请重试'));
    }

    function restoreButtons(message: ChatMessage, which: ChoiceSelection) {
        var host = getHost();
        if (!message || !host || typeof host.updateMessage !== 'function') return;
        var blocks = (message.blocks || []).map(function (block) {
            if (block.type !== 'buttons') return block;
            return Object.assign({}, block, {
                buttons: block.buttons.map(function (button) {
                    var choice = button.payload && button.payload.choice;
                    if (which === 'all' || (Array.isArray(which) && which.indexOf(choice!) !== -1)) {
                        var copy = Object.assign({}, button);
                        delete copy.disabled;
                        return copy;
                    }
                    return button;
                })
            });
        }).filter(function (block, index, all) {
            // 去掉点下时追加的「正在整理…」
            return !(block.type === 'status' && index === all.length - 1
                && block.text === t('visit.debrief.generating', '正在整理…'));
        });
        message.blocks = blocks;
        host.updateMessage(message.id, { blocks: blocks });
    }

    function findMessage(messageId: string) {
        var list = messagesSnapshot();
        for (var i = 0; i < list.length; i++) {
            if (list[i] && list[i].id === messageId) return list[i];
        }
        return null;
    }

    return {
        releaseVisitTextSession, lines, pendingLocal, pendingStickerRecipients,
        rememberSide, lateEchoBubbles, markNotDelivered, appendEndedMessage,
        findMessage, onDebriefAction, expandEndedMessage, openDetails, exportTranscript,
        openReport, renderLine, restoreDraft, lineKey, onLineFinal, ensureEndedMessage,
        debriefSeen, onLineDelta, onLineAbort, onTyping, onDebriefFrame, handleChatBlocks,
        assembleClauses, buildTranscriptText, relayCleanIsEmpty,
    };
}
