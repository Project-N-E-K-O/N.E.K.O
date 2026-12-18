/** Invitation setup, preview, delivery, reconciliation and reception. */
import type { DialogButton, DialogLine, VisitDialog, VisitPorts } from './visit-chat';
import type {
    ChatAction, ChatMessage, EndedFrame, HostRoom, IncomingInvitation, InvitationPayload,
    InvitationBridge, InvitationReceipt, InvitationSnapshot, PendingInvitation, RealtimeInvitation, VisitInviteFrame, VisitMode,
    VisitResponse, VisitSnapshot, VisitStateFrame, VisitStatusDetails,
} from './visit-chat-types';

type RoomRequest = () => Promise<VisitResponse<HostRoom>>;

interface CreateRoom {
    catgirl: string;
    crop: 'upper' | 'full';
    cat_asset: 'dev_neko' | 'yui_neko';
    visit_mode: VisitMode;
    target_user_id?: string;
}

interface RoomPreview {
    visit_id: string;
    host_display_name?: string;
    host_short_code?: string;
    cross_region?: boolean;
    locally_blocked?: boolean;
    expires_at?: number;
}

interface InvitationInbox {
    incoming_invite?: IncomingInvitation;
    incoming_invite_ids?: string[];
    notifications_ok?: boolean;
}

interface QuestionDelivery {
    ok?: boolean;
    delivered?: boolean;
}

interface ReadyRoom {
    visit_id: string | null;
    expires_at: number | null;
    phase: 'pending' | 'invite_ready';
}
type InviteCode = ReadyRoom & { invite_code: string };
type DirectInvitation = ReadyRoom & { target_user_id: string; visit_mode: VisitMode };

interface InvitationPorts extends VisitPorts {
    startFailures: Map<string, { code: string; details: { reason?: string } }>;
    onStateChange(frame: VisitStateFrame): void;
    applyState(state: VisitSnapshot, stale?: boolean): void;
    cancelDirectInvitation(visitId: string): Promise<boolean>;
    endRoute(reason: string): Promise<VisitResponse | null>;
    refreshCompactGeometry(): void;
    userSwitchOn(): boolean;
    inVisit(): boolean;
    onEnded(frame: EndedFrame): void;
    startNewVisit(visitId: string): void;
}

export function createVisitInvitations(ports: InvitationPorts) {
    const {
        session, window, WAITING_PHASES, VISIT_ID_RE, endedVisitIds,
        now, getHost, render, currentCatgirl, isUiWindow, toast, t, api, bodyCode, openDialog,
        startFailures, onStateChange, applyState, cancelDirectInvitation, endRoute,
        refreshCompactGeometry, userSwitchOn, inVisit, onEnded, startNewVisit,
    } = ports;
    var INVITE_CODE_RE = /^[A-Z2-7]{10}$/;
    var starting = false;
    var directInvitationPresenting = new Set<string>();
    var resolvedDirectInvitationIds = new Set<string>();
    let inviteDialog: { visitId: string; handle: VisitDialog; timer: ReturnType<typeof setInterval> | 0 } | null = null;

    // ── 发起：邀请客人（host）/ 去别人家（guest）──────────────────────────

    async function withPersonaRetry(request: RoomRequest, catgirl: string) {
        var result = await request();
        if (result.status === 409 && bodyCode(result) === 'VISIT_PERSONA_UNREVIEWED') {
            if (typeof window.openVisitPersonaPreview !== 'function') {
                toast(t('visit.persona.unreviewed', '出门前先看一眼她的串门自我介绍'));
                return result;
            }
            // 确认串门人设之前不重发；确认后自动重试一次
            // 面板开的是发起请求的那位（别的窗口中途换了角色也不串）；确认后角色已换就不再重试
            var confirmed = await window.openVisitPersonaPreview(catgirl || currentCatgirl(), { requireConfirm: true });
            if (confirmed !== true) return result;
            if (catgirl && currentCatgirl() !== catgirl) return result;
            result = await request();
        }
        return result;
    }

    function startErrorText(result: VisitResponse) {
        var code = bodyCode(result);
        var body = result.body || {};
        if (result.status === 0) return t('visit.error.unreachable', '连不上本机服务');
        if (result.status === 403 && code === 'csrf_validation_failed') {
            return t('visit.error.localAuth', '本机串门凭证已失效，请重试');
        }
        if (code === 'VISIT_DISABLED') return t('visit.error.disabled', '「允许串门」还没有打开，请先在设置里打开');
        if (code === 'VISIT_PERSONA_UNREVIEWED') return t('visit.persona.unreviewed', '出门前先看一眼她的串门自我介绍');
        if (code === 'VISIT_QUOTA_EXCEEDED') return t('visit.status.VISIT_QUOTA_EXCEEDED', '今天的串门时间用完了');
        if (code === 'VISIT_UNSUPPORTED_ON_THIS_MACHINE'
                && ((body.details && body.details.reason) || body.reason) === 'insecure_context') {
            return t('visit.error.insecure_context', '自定义后端地址需要 https 或 localhost 才能串门');
        }
        if (code === 'VISIT_INVITE_INVALID') {
            var reason = (body.details && body.details.reason) || body.reason || '';
            if (reason === 'invite_expired') return t('visit.preview.expired', '邀请码已过期');
            if (reason === 'invite_expiring') return t('visit.inviteError.invite_expiring', '邀请即将过期，请让对方重新邀请');
            if (reason === 'room_full') return t('visit.inviteError.room_full', '房间已满');
            if (reason === 'self_invite') return t('visit.inviteError.self_invite', '不能接受自己发出的邀请');
            if (reason === 'role_taken') return t('visit.inviteError.role_taken', '这个位置已经有人了');
            if (reason === 'peer_blocked') return t('visit.join.blocked', '你已屏蔽此人');
            return t('visit.preview.invalid', '邀请码无效');
        }
        if (code.indexOf('VISIT_') === 0) {
            var text = t('visit.status.' + code, '');
            if (text) return text;
        }
        if (code === 'voice_session_active') return t('visit.error.voiceSession', '先结束语音通话再串门');
        if (code === 'already_visiting') return t('visit.error.alreadyVisiting', '她已经在串门了');
        return t('visit.error.generic', '操作失败，请重试');
    }

    function rememberStartFailure(visitId: string | undefined, code: string, details: VisitStatusDetails) {
        if (!VISIT_ID_RE.test(visitId || '')) return;
        startFailures.set(visitId!, { code: code, details: { reason: details && details.reason } });
        while (startFailures.size > 20) startFailures.delete(startFailures.keys().next().value!);
    }

    function startFailureResult(visitId: string | null | undefined) {
        var failure = startFailures.get(visitId!);
        if (!failure) return null;
        return {
            ok: false, visit_id: visitId, code: failure.code,
            error: failure.code ? startErrorText({ status: 409, body: failure })
                : t('visit.error.generic', '操作失败，请重试')
        };
    }

    // 构图偏好由设置分组（visit-settings.js，只在 index.html）写进 localStorage；chat.html 直接读同一个键
    function readCrop(): CreateRoom['crop'] {
        if (window.nekoVisitSettings && typeof window.nekoVisitSettings.getCrop === 'function') {
            return window.nekoVisitSettings.getCrop();
        }
        try {
            var value = localStorage.getItem('nekoVisitCrop');
            if (value === 'upper' || value === 'full') return value;
        } catch (_) { /* noop */ }
        return 'full';
    }

    function readCatAsset(): CreateRoom['cat_asset'] {
        var registry = window.NekoCatResourceRegistry;
        var selected = registry && registry.selectedAppearanceGroupId;
        return selected === 'yui_neko' ? 'yui_neko' : 'dev_neko';
    }

    // 建房 / 入房请求在途时换了角色：后端照样收下了那位，这一页却已不管她——立刻把那一场硬结束，免得空占角色与邀请码
    async function abandonIfCharacterSwitched(result: VisitResponse<HostRoom>, catgirl: string) {
        var visitId = result && result.status === 202 && result.body ? String(result.body.visit_id || '') : '';
        if (!visitId || currentCatgirl() === catgirl) return false;
        await api('POST', '/api/visit/route/end', { lanlan_name: catgirl, visit_id: visitId, reason: 'route_end' });
        return true;
    }

    function currentHostRoomUrl(catgirl: string) {
        return '/api/visit/rooms/current?catgirl=' + encodeURIComponent(catgirl);
    }

    /** 把恢复接口 / 建房响应变成本页的权威阶段；返回恢复到的场次，格式不对则 null。 */
    function applyHostRoomResponse(result: VisitResponse<HostRoom>, catgirl: string, seqAtSend: number) {
        if (!result || (result.status !== 200 && result.status !== 202) || currentCatgirl() !== catgirl) return null;
        // HTTP 恢复/建房响应没有服务端帧序号；请求期间只要收到过更新帧，页面状态就比它新，绝不能倒退。
        if (typeof seqAtSend === 'number' && session.stateFrameSeq !== seqAtSend) return null;
        var body = result.body || {};
        var visitId = typeof body.visit_id === 'string' ? body.visit_id : '';
        var phase = body.phase === 'invite_ready' ? 'invite_ready' : (body.phase === 'pending' ? 'pending' : '');
        if (!VISIT_ID_RE.test(visitId) || !phase) return null;
        var frame: VisitStateFrame = { type: 'visit_state_change', action: phase, side: 'host', visit_id: visitId };
        if (phase === 'invite_ready' && typeof body.invite_code === 'string') frame.invite_code = body.invite_code;
        if (typeof body.invite_expires_at === 'number') frame.invite_expires_at = body.invite_expires_at;
        if (typeof body.target_user_id === 'string') frame.target_user_id = body.target_user_id;
        if (body.visit_mode === 'cat' || body.visit_mode === 'model') frame.visit_mode = body.visit_mode;
        onStateChange(frame);
        return {
            visitId: visitId, phase: phase,
            hasCode: INVITE_CODE_RE.test(String(body.invite_code || '')),
            targetUserId: String(body.target_user_id || ''),
            visitMode: body.visit_mode === 'cat' ? 'cat' : 'model'
        };
    }

    /** 建房是异步的；即使 invite_ready 的 WS 帧丢了，也从受保护的本机接口把原邀请码补回来。 */
    function scheduleInviteRecovery(catgirl: string, visitId: string, attempt: number) {
        var delays = [300, 700, 1200, 2000, 3000, 3000];
        var index = Number.isInteger(attempt) ? attempt : 0;
        if (index >= delays.length) return;
        setTimeout(async function () {
            if (currentCatgirl() !== catgirl || session.visit.visitId !== visitId
                    || (session.visit.phase !== 'pending' && session.visit.phase !== 'invite_ready') || session.visit.inviteCode) return;
            var seqAtSend = session.stateFrameSeq;
            var current: VisitResponse<HostRoom> = await api('GET', currentHostRoomUrl(catgirl));
            if (currentCatgirl() !== catgirl || session.visit.visitId !== visitId) return;
            if (session.stateFrameSeq !== seqAtSend) {
                if (session.visit.phase === 'pending' && !session.visit.inviteCode) {
                    scheduleInviteRecovery(catgirl, visitId, index + 1);
                }
                return;
            }
            if (current.status === 404) {
                // /rooms/current only covers pending host invitations.  A 404
                // may mean the visit ended or advanced, so reconcile against
                // the authoritative state instead of leaving stale controls.
                var stateResult = await api<VisitSnapshot>('GET', '/api/visit/state?catgirl=' + encodeURIComponent(catgirl));
                if (currentCatgirl() !== catgirl || session.visit.visitId !== visitId || session.stateFrameSeq !== seqAtSend) return;
                if (stateResult.status === 200 && stateResult.body && typeof stateResult.body === 'object') {
                    applyState(stateResult.body, false);
                    if (session.visit.visitId !== visitId || session.visit.phase !== 'pending' || session.visit.inviteCode) return;
                }
            }
            var restored = applyHostRoomResponse(current, catgirl, seqAtSend);
            if (restored && restored.hasCode) return;
            if (session.visit.visitId === visitId && session.visit.phase === 'pending') {
                scheduleInviteRecovery(catgirl, visitId, index + 1);
            }
        }, delays[index]);
    }

    function recoverCurrentHostInviteIfWaiting(catgirl: string) {
        if (currentCatgirl() !== catgirl || session.visit.side !== 'host' || !VISIT_ID_RE.test(String(session.visit.visitId || ''))) return;
        if ((session.visit.phase === 'pending' || session.visit.phase === 'invite_ready') && !session.visit.inviteCode && !session.visit.targetUserId) {
            scheduleInviteRecovery(catgirl, session.visit.visitId!, 0);
        }
    }

    async function startInvite(targetUserId?: string, requestedMode?: string) {
        var catgirl = currentCatgirl();
        if (!catgirl) return { ok: false, error: t('visit.error.noCharacter', '当前没有可串门的角色') };
        targetUserId = String(targetUserId || '');
        requestedMode = requestedMode === 'cat' ? 'cat' : 'model';
        if (targetUserId && !/^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(targetUserId)) {
            return { ok: false, error: '好友账号格式无效，请刷新好友列表后重试' };
        }
        if (starting) return { ok: false, error: t('visit.error.starting', '正在准备串门房间，请稍候') };
        starting = true;
        render();
        try {
            // 页面错过 invite_ready 或重新载入时，先恢复仍有效的原房间；绝不为同一场再建一个。
            var currentSeq = session.stateFrameSeq;
            var current: VisitResponse<HostRoom> = await api('GET', currentHostRoomUrl(catgirl));
            if (currentCatgirl() !== catgirl) {
                return { ok: false, error: t('visit.error.characterSwitched', '角色已切换，请重新邀请') };
            }
            var currentFailure = startFailureResult(current.body && current.body.visit_id);
            if (currentFailure) return currentFailure;
            if (session.stateFrameSeq !== currentSeq) {
                if (String(session.visit.targetUserId || '') !== targetUserId) {
                    return { ok: false, error: '当前已有另一条串门邀请，请先结束后再继续' };
                }
                if (session.visit.visitMode !== requestedMode) {
                    return { ok: false, error: t('visit.error.otherVisitActive', '已有其他串门，请先结束') };
                }
                recoverCurrentHostInviteIfWaiting(catgirl);
                return { ok: true, visit_id: session.visit.visitId };
            }
            var restored = applyHostRoomResponse(current, catgirl, currentSeq);
            if (restored) {
                if (restored.targetUserId !== targetUserId) {
                    return { ok: false, error: '当前已有另一条串门邀请，请先结束后再邀请这位好友' };
                }
                if (restored.visitMode !== requestedMode) {
                    return { ok: false, error: t('visit.error.otherVisitActive', '已有其他串门，请先结束') };
                }
                if (!targetUserId && !restored.hasCode) scheduleInviteRecovery(catgirl, restored.visitId, 0);
                return { ok: true, visit_id: restored.visitId };
            }
            // 只有明确不存在待客邀请码时才新建。读取失败不能被当成“不存在”，否则可能重复建房。
            if (current.status !== 404) {
                var currentError = startErrorText(current);
                toast(currentError, 6000);
                return { ok: false, error: currentError };
            }
            var crop = readCrop();
            var createSeq = session.stateFrameSeq;
            var result = await withPersonaRetry(function () {
                var room: CreateRoom = {
                    catgirl: catgirl, crop: crop, cat_asset: readCatAsset(),
                    visit_mode: requestedMode as VisitMode
                };
                if (targetUserId) room.target_user_id = targetUserId;
                return api<HostRoom>('POST', '/api/visit/rooms', room);
            }, catgirl);
            if (await abandonIfCharacterSwitched(result, catgirl)) {
                return { ok: false, error: t('visit.error.characterSwitched', '角色已切换，请重新邀请') };
            }
            var createFailure = startFailureResult(result.body && result.body.visit_id);
            if (createFailure) return createFailure;
            if (session.stateFrameSeq !== createSeq) {
                if (String(session.visit.targetUserId || '') !== targetUserId) {
                    return { ok: false, error: '当前已有另一条串门邀请，请先结束后再继续' };
                }
                if (session.visit.visitMode !== requestedMode) {
                    return { ok: false, error: t('visit.error.otherVisitActive', '已有其他串门，请先结束') };
                }
                recoverCurrentHostInviteIfWaiting(catgirl);
                return { ok: true, visit_id: session.visit.visitId };
            }
            var created = applyHostRoomResponse(result, catgirl, createSeq);
            if (created) {
                if (created.visitMode !== requestedMode) {
                    if (targetUserId) {
                        try { await cancelDirectInvitation(created.visitId); } catch (_) { /* keep visible for manual retry */ }
                    }
                    return { ok: false, error: t('visit.socialHub.modeMismatch', '串门创建失败，请重试') };
                }
                if (!targetUserId && !created.hasCode) scheduleInviteRecovery(catgirl, created.visitId, 0);
                return { ok: true, visit_id: created.visitId };
            }
            // GET 与 POST 之间另一窗口可能刚建好房间：再恢复一次，而不是停在 already_visiting。
            if (result.status === 409 && ((result.body || {}).reason === 'already_visiting')) {
                var raceSeq = session.stateFrameSeq;
                var raced: VisitResponse<HostRoom> = await api('GET', currentHostRoomUrl(catgirl));
                var racedFailure = startFailureResult(raced.body && raced.body.visit_id);
                if (racedFailure) return racedFailure;
                if (session.stateFrameSeq !== raceSeq) {
                    if (String(session.visit.targetUserId || '') !== targetUserId) {
                        return { ok: false, error: '当前已有另一条串门邀请，请先结束后再继续' };
                    }
                    if (session.visit.visitMode !== requestedMode) {
                        return { ok: false, error: t('visit.error.otherVisitActive', '已有其他串门，请先结束') };
                    }
                    recoverCurrentHostInviteIfWaiting(catgirl);
                    return { ok: true, visit_id: session.visit.visitId };
                }
                var recovered = applyHostRoomResponse(raced, catgirl, raceSeq);
                if (recovered) {
                    if (recovered.targetUserId !== targetUserId) {
                        return { ok: false, error: '当前已有另一条串门邀请，请先结束后再邀请这位好友' };
                    }
                    if (recovered.visitMode !== requestedMode) {
                        return { ok: false, error: t('visit.error.otherVisitActive', '已有其他串门，请先结束') };
                    }
                    if (!targetUserId && !recovered.hasCode) scheduleInviteRecovery(catgirl, recovered.visitId, 0);
                    return { ok: true, visit_id: recovered.visitId };
                }
            }
            var resultError = startErrorText(result);
            toast(resultError, 6000);
            return { ok: false, error: resultError };
        } finally {
            starting = false;
            render();
        }
    }

    /** 独立串门浮窗使用：创建或恢复本角色的邀请码，并等待异步建房完成。 */
    async function createInviteCode(): Promise<InviteCode> {
        if (session.visit.inviteCode && (session.visit.phase === 'pending' || session.visit.phase === 'invite_ready')) {
            return {
                invite_code: session.visit.inviteCode, expires_at: session.visit.inviteExpiresAt || null,
                visit_id: session.visit.visitId || null, phase: session.visit.phase
            };
        }
        var started = await startInvite();
        if (!started || started.ok !== true) {
            throw new Error((started && started.error) || '没能创建串门房间，请稍后再试');
        }
        var expectedVisitId = started.visit_id || session.visit.visitId;
        return new Promise<InviteCode>(function (resolve, reject) {
            var deadline = now() + 15000;
            var timer = setInterval(function () {
                var failure = startFailureResult(expectedVisitId);
                if (failure) {
                    clearInterval(timer);
                    reject(new Error(failure.error));
                    return;
                }
                if (session.visit.visitId === expectedVisitId && session.visit.inviteCode
                        && (session.visit.phase === 'pending' || session.visit.phase === 'invite_ready')) {
                    clearInterval(timer);
                    resolve({
                        invite_code: session.visit.inviteCode, expires_at: session.visit.inviteExpiresAt || null,
                        visit_id: session.visit.visitId || null, phase: session.visit.phase
                    });
                    return;
                }
                if (now() >= deadline) {
                    clearInterval(timer);
                    reject(new Error('没有拿到串门邀请码，请稍后再试'));
                }
            }, 120);
        });
    }

    /** 好友面板使用：房间直接绑定接收账号，不生成、传递或兑换邀请码。 */
    async function createDirectInvitation(targetUserId: string, requestedMode: string): Promise<DirectInvitation> {
        // Phase-one outgoing invitations are desktop-only: friendRow and
        // inviteFriend require nekoSocial. Browser HTTP receive fallback does
        // not enable an outgoing invitation entry point.
        if (!window.nekoSocial) throw new Error(t('visit.directInvite.unavailable', '现在还出不了门，可以再试一次'));
        targetUserId = String(targetUserId || '');
        requestedMode = requestedMode === 'cat' ? 'cat' : 'model';
        if (session.visit.targetUserId === targetUserId && session.visit.visitMode === requestedMode
                && session.visit.visitId && session.visit.phase === 'invite_ready') {
            return {
                target_user_id: targetUserId, expires_at: session.visit.inviteExpiresAt || null,
                visit_id: session.visit.visitId, phase: session.visit.phase, visit_mode: requestedMode as VisitMode
            };
        }
        var started = await startInvite(targetUserId, requestedMode);
        if (!started || started.ok !== true) {
            throw new Error((started && started.error) || '没能创建定向串门房间，请稍后再试');
        }
        var expectedVisitId = started.visit_id || session.visit.visitId;
        try {
            return await new Promise<DirectInvitation>(function (resolve, reject) {
                var deadline = now() + 15000;
                var timer = setInterval(function () {
                    var failure = startFailureResult(expectedVisitId);
                    if (failure) {
                        clearInterval(timer);
                        reject(new Error(failure.error));
                        return;
                    }
                    if (session.visit.targetUserId === targetUserId && session.visit.visitMode === requestedMode
                            && session.visit.visitId === expectedVisitId && session.visit.phase === 'invite_ready') {
                        clearInterval(timer);
                        resolve({
                            target_user_id: targetUserId, expires_at: session.visit.inviteExpiresAt || null,
                            visit_id: session.visit.visitId, phase: session.visit.phase, visit_mode: requestedMode as VisitMode
                        });
                        return;
                    }
                    if (now() >= deadline) {
                        clearInterval(timer);
                        reject(new Error('定向串门房间没有准备好，请稍后再试'));
                    }
                }, 120);
            });
        } catch (error) {
            var cleanupNeeded = !startFailures.has(expectedVisitId!) && session.visit.visitId === expectedVisitId
                && session.visit.targetUserId === targetUserId && WAITING_PHASES.indexOf(session.visit.phase) !== -1;
            // The local room may have been created even if its invite_ready frame
            // missed the 15 s UI deadline. Retire that room before unlocking the hub.
            if (cleanupNeeded) {
                await endRoute('route_end');
            }
            throw error;
        }
    }

    function normalizeInviteCode(raw: unknown) {
        return String(raw || '').toUpperCase().replace(/[^A-Z2-7]/g, '').slice(0, 10);
    }

    function previewErrorText(result: VisitResponse) {
        var code = bodyCode(result);
        if (result.status === 404 || code === 'invite_invalid') return t('visit.preview.invalid', '邀请码无效');
        if (result.status === 410 || code === 'invite_expired') return t('visit.preview.expired', '邀请码已过期');
        if (result.status === 403 && code === 'VISIT_BANNED') return t('visit.preview.banned', '你的串门功能暂时受限');
        if (code === 'VISIT_QUOTA_EXCEEDED') return t('visit.status.VISIT_QUOTA_EXCEEDED', '今天的串门时间用完了');
        if (code === 'VISIT_CONCURRENCY_LIMIT') return t('visit.status.VISIT_CONCURRENCY_LIMIT', '同时进行的串门或邀请太多了，请先结束一个再试');
        if (result.status === 429) return t('visit.preview.rateLimited', '试得太频繁了，过一会儿再试');
        if (result.status === 503) return t('visit.preview.unreachable', '暂时连不上串门服务，稍后再试');
        if (code === 'VISIT_LOGIN_REQUIRED') return t('visit.status.VISIT_LOGIN_REQUIRED', '请先登录');
        if (code === 'invite_code_format') return t('visit.join.codeFormat', '邀请码是 10 位，由字母和数字 2–7 组成');
        return t('visit.error.generic', '操作失败，请重试');
    }

    /** 先预览（只读、不消耗邀请码），预览失败不弹确认框、不发 join。 */
    async function previewThenConfirm(inviteCode: string, catgirl: string, directVisitId?: string) {
        var previewUrl = directVisitId
            ? '/api/visit/direct/' + encodeURIComponent(directVisitId) + '/preview'
            : '/api/visit/invites/' + encodeURIComponent(inviteCode) + '/preview';
        var preview = await api<RoomPreview>('GET', previewUrl);
        // 预览期间别的窗口换了角色：确认框与 join 都钉在发起时那位，已不是当前角色就作罢
        if (currentCatgirl() !== catgirl) return null;
        if (preview.status !== 200 || !preview.body || !VISIT_ID_RE.test(String(preview.body.visit_id || ''))) {
            toast(previewErrorText(preview), 6000);
            return null;
        }
        var data = preview.body;
        var hostName = String(data.host_display_name || '').trim()
            || t('visit.speaker.peerCat', '对方的猫娘');
        var shortCode = String(data.host_short_code || '');
        var linesOut: DialogLine[] = [t('visit.join.confirmBody', '让 {{cat}} 去 {{host}}（{{code}}）家串门？', {
            cat: catgirl, host: hostName, code: shortCode
        })];
        if (data.cross_region === true) linesOut.push({ text: t('visit.join.crossRegion', '对方在另一个地区，连接可能不太稳定'), tone: 'warning' });
        var buttons: DialogButton[] = [{ id: 'cancel', label: t('visit.common.cancel', '取消') }];
        if (data.locally_blocked === true) {
            linesOut.push({ text: t('visit.join.blocked', '你已屏蔽此人'), tone: 'warning' });
        } else {
            buttons.push({ id: 'go', label: t('visit.join.confirm', '出门'), variant: 'primary' });
        }
        var answer = await openDialog({ title: t('visit.join.confirmTitle', '让她出门吗？'), lines: linesOut, buttons: buttons }).result;
        if (answer !== 'go' || data.locally_blocked === true) return null;
        if (currentCatgirl() !== catgirl) return null;
        return data;
    }

    async function joinWithCode(inviteCode: string) {
        var catgirl = currentCatgirl();
        if (!catgirl) return null;
        var data = await previewThenConfirm(inviteCode, catgirl);
        if (!data) return null;
        var visitId = String(data.visit_id);
        session.previewedPeer = {
            visitId: visitId, name: String(data.host_display_name || '').trim(),
            shortCode: String(data.host_short_code || ''), crossRegion: data.cross_region === true
        };
        var result = await withPersonaRetry(function () {
            return api<HostRoom>('POST', '/api/visit/rooms/' + encodeURIComponent(visitId) + '/join', {
                catgirl: catgirl, invite_code: inviteCode, confirm: true, crop: readCrop(),
                cat_asset: readCatAsset()
            });
        }, catgirl);
        if (await abandonIfCharacterSwitched(result, catgirl)) return null;
        if (result.status !== 202) toast(startErrorText(result), 6000);
        return result;
    }

    async function joinDirect(visitId: string, alreadyConfirmed: boolean, requestedMode?: string) {
        visitId = String(visitId || '');
        requestedMode = requestedMode === 'cat' ? 'cat' : 'model';
        if (!VISIT_ID_RE.test(visitId)) throw new Error('定向串门邀请格式无效');
        var catgirl = currentCatgirl();
        if (!catgirl) return null;
        var data: RoomPreview | null;
        if (alreadyConfirmed === true) {
            var preview = await api<RoomPreview>('GET', '/api/visit/direct/' + encodeURIComponent(visitId) + '/preview');
            if (currentCatgirl() !== catgirl) return null;
            if (preview.status !== 200 || !preview.body || String(preview.body.visit_id || '') !== visitId) {
                toast(previewErrorText(preview), 6000);
                return preview;
            }
            if (preview.body.locally_blocked === true) {
                toast(t('visit.join.blocked', '你已屏蔽此人'), 6000);
                return { status: 409, body: { code: 'peer_blocked' } };
            }
            data = preview.body;
        } else {
            data = await previewThenConfirm('', catgirl, visitId);
        }
        if (!data) return null;
        if (String(data.visit_id || '') !== visitId) throw new Error('定向串门邀请不匹配');
        session.previewedPeer = {
            visitId: visitId, name: String(data.host_display_name || '').trim(),
            shortCode: String(data.host_short_code || ''), crossRegion: data.cross_region === true
        };
        var result = await withPersonaRetry(function () {
            return api<HostRoom>('POST', '/api/visit/rooms/' + encodeURIComponent(visitId) + '/join-direct', {
                catgirl: catgirl, confirm: true, crop: readCrop(), cat_asset: readCatAsset(),
                visit_mode: requestedMode as VisitMode
            });
        }, catgirl);
        if (await abandonIfCharacterSwitched(result, catgirl)) return null;
        if (result.status !== 202) toast(startErrorText(result), 6000);
        return result;
    }

    function directInviteMessageId(notificationId: string) {
        return 'visit-direct-invite-' + String(notificationId || '').replace(/[^A-Za-z0-9_-]/g, '').slice(0, 80);
    }

    async function markDirectInviteRead(notificationId: string) {
        if (!notificationId) return;
        try {
            await api('POST', '/api/community/visit-invitations/' + encodeURIComponent(notificationId) + '/read', {});
        } catch (_) { /* 已读同步失败不应阻断用户接受或拒绝 */ }
    }

    function notifyDirectInviteResolved(payload: InvitationPayload, accepted: boolean) {
        try {
            window.dispatchEvent(new CustomEvent('neko-social-incoming-resolved', {
                detail: {
                    id: String(payload.invitation_id || payload.notification_id || ''),
                    actorId: String(payload.actor_id || ''),
                    visitId: String(payload.visit_id || ''),
                    expiresAt: Number(payload.expires_at) || 0,
                    accepted: accepted === true
                }
            }));
        } catch (_) { /* noop */ }
    }

    async function reportDirectInviteDecision(payload: InvitationPayload, accepted: boolean) {
        if (payload.invitation_id) {
            var snapshot = await window.nekoSocial!.getInvitations();
            if (snapshot.accountKey !== payload.account_key) return { status: 409, body: {} };
            var queued = await window.nekoSocial!.reportInvitationDecision(payload.invitation_id, accepted === true, snapshot.generation);
            return { status: queued && queued.ok ? 200 : 503, body: queued };
        }
        var notificationId = String(payload.notification_id || '');
        if (!notificationId) return { status: 400, body: {} };
        return api('POST', '/api/community/visit-invitations/'
            + encodeURIComponent(notificationId) + '/respond', { accepted: accepted === true });
    }

    function clearPendingDirectInvitation(payload: InvitationPayload, accepted: boolean) {
        if (!session.pendingDirectInvitation || session.pendingDirectInvitation.payload !== payload) return;
        var notificationId = String(payload.notification_id || '');
        if (notificationId) {
            resolvedDirectInvitationIds.add(notificationId);
            while (resolvedDirectInvitationIds.size > 128) {
                resolvedDirectInvitationIds.delete(resolvedDirectInvitationIds.values().next().value!);
            }
        }
        session.pendingDirectInvitation = null;
        notifyDirectInviteResolved(payload, accepted);
        render();
        refreshCompactGeometry();
    }

    function directInvitationExpired(payload: InvitationPayload) {
        var expiresAt = Number(payload && payload.expires_at) || 0;
        return expiresAt > 0 && expiresAt <= now() / 1000;
    }
    function connectInvitationInvalid(result: VisitResponse | null) {
        if (!result) return false;
        if (result.status === 404 || result.status === 410) return true;
        var body = result.body || {};
        // The local host wraps Connect codes as VISIT_INVITE_INVALID + reason.
        // Other reasons (for example peer_blocked/room_full) remain retryable UI errors.
        return ['invite_invalid', 'invite_expired', 'invite_expiring'].indexOf(String(body.reason || body.code || '')) !== -1;
    }

    async function decideDirectInvitation(decision: string) {
        var pending = session.pendingDirectInvitation;
        if (!pending || pending.busy === true) return;
        var payload = pending.payload || {};
        var visitId = String(payload.visit_id || '');
        if (!VISIT_ID_RE.test(visitId) || (decision !== 'accept' && decision !== 'decline')) return;
        if (payload.catgirl && payload.catgirl !== currentCatgirl()) {
            if (payload.invitation_id) {
                payload.catgirl = currentCatgirl();
            } else {
                session.pendingDirectInvitation = null;
                render();
                refreshCompactGeometry();
                await presentDirectInvitation({
                    id: payload.notification_id,
                    actor_id: payload.actor_id,
                    visit_id: payload.visit_id,
                    expires_at: payload.expires_at,
                    visit_mode: payload.visit_mode
                });
                return;
            }
        }
        if (directInvitationExpired(payload)) {
            if (!payload.invitation_id) await markDirectInviteRead(String(payload.notification_id || ''));
            clearPendingDirectInvitation(payload, false);
            toast(t('visit.directInvite.expired', '这次邀请已经失效了'), 5000);
            return;
        }
        pending.busy = true;
        render();
        if (decision === 'decline') {
            try {
                var declined = await reportDirectInviteDecision(payload, false);
                if (declined.status === 404 || declined.status === 410) {
                    await markDirectInviteRead(String(payload.notification_id || ''));
                    clearPendingDirectInvitation(payload, false);
                    toast(t('visit.directInvite.expired', '这次邀请已经失效了'), 5000);
                    return;
                }
                if (declined.status < 200 || declined.status >= 300) throw new Error('response_failed');
            } catch (_) {
                pending.busy = false;
                render();
                toast(t('visit.directInvite.responseFailed', '拒绝结果没有发出去，请再试一次'), 5000);
                return;
            }
            clearPendingDirectInvitation(payload, false);
            return;
        }
        var result: Awaited<ReturnType<typeof joinDirect>>;
        try {
            result = await joinDirect(visitId, true, payload.visit_mode);
        } catch (_) {
            pending.busy = false;
            render();
            toast(t('visit.directInvite.unavailable', '现在还出不了门，可以再试一次'), 5000);
            return;
        }
        if (result && result.status === 202) {
            clearPendingDirectInvitation(payload, true);
            // 房间连接本身已经让邀请方知道“接受”；社区结果只负责把通知收口，失败不反悔这次串门。
            reportDirectInviteDecision(payload, true).then(function (response) {
                if (!payload.invitation_id && (!response || response.status < 200 || response.status >= 300)) {
                    markDirectInviteRead(String(payload.notification_id || ''));
                }
            }).catch(function () {
                if (!payload.invitation_id) markDirectInviteRead(String(payload.notification_id || ''));
            });
            return;
        }
        pending.busy = false;
        render();
        if (connectInvitationInvalid(result)) {
            if (payload.invitation_id) await invalidateRealtimeInvitation(payload);
            else await markDirectInviteRead(String(payload.notification_id || ''));
            clearPendingDirectInvitation(payload, false);
            toast(t('visit.directInvite.expired', '这次邀请已经失效了'), 5000);
            return;
        }
        toast(t('visit.directInvite.unavailable', '现在还出不了门，可以再试一次'), 5000);
    }

    async function onDirectInviteAction(_message: ChatMessage, action: ChatAction) {
        // Compatibility for a persisted bubble produced by an earlier build:
        // transfer its payload to the floating bar and handle the same decision.
        var payload = action && action.payload && typeof action.payload === 'object' ? action.payload : {};
        session.pendingDirectInvitation = { messageId: '', payload: payload, busy: false };
        await decideDirectInvitation(String(payload.decision || ''));
    }

    async function deliverLegacyInvitationQuestion(presentation: PendingInvitation, visitId: string, catgirl: string) {
        presentation.questionAttempted = true;
        presentation.deliveryInFlight = true;
        try {
            var delivered = await api<QuestionDelivery>('POST', '/api/visit/direct/' + encodeURIComponent(visitId) + '/deliver-question', {
                catgirl: catgirl
            });
            presentation.questionDelivered = delivered.status === 200 && delivered.body && delivered.body.delivered === true;
            // Only these local-route replies prove that no assistant turn began.
            // Unknown failures and lost responses remain uncertain side effects.
            var body = delivered.body || {};
            var refusedBeforeWrite = delivered.status >= 400 && delivered.status < 500 && body.ok === false
                && ['visit_id_format', 'catgirl_required', 'VISIT_E_UNAUTHORIZED', 'VISIT_DISABLED',
                    'VISIT_LOGIN_REQUIRED', 'direct_invite_question_not_ready'].indexOf(body.code!) !== -1;
            if (refusedBeforeWrite || delivered.status === 200 && body.delivered === false
                    && body.reason === 'project_tts_unavailable') presentation.questionAttempted = false;
        } finally {
            presentation.deliveryInFlight = false;
            if (realtimeInvitationState && realtimeInvitationState.realtimeEnabled) void reconcileRealtimeInvitations();
        }
    }

    /** 把喵宇宙定向邀请变成当前猫娘的一条聊天提问，而不是悬浮窗卡片。 */
    async function presentDirectInvitation(incoming: IncomingInvitation) {
        if (realtimeInvitationState && realtimeInvitationState.realtimeEnabled) {
            await reconcileRealtimeInvitations();
            return true;
        }
        incoming = incoming && typeof incoming === 'object' ? incoming : {};
        var visitId = String(incoming.visit_id || incoming.visitId || '');
        var notificationId = String(incoming.notification_id || incoming.id || '');
        if (!isUiWindow() || !session.releaseEnabled || !userSwitchOn()
                || !VISIT_ID_RE.test(visitId) || !notificationId) return false;
        var accountAtStart = String(realtimeInvitationState && realtimeInvitationState.accountKey || '');
        function stillLegacyOwner() {
            return !(realtimeInvitationState && realtimeInvitationState.realtimeEnabled)
                && String(realtimeInvitationState && realtimeInvitationState.accountKey || '') === accountAtStart;
        }
        if (resolvedDirectInvitationIds.has(notificationId)) {
            await markDirectInviteRead(notificationId);
            return true;
        }
        if (inVisit()) {
            if (session.visit.visitId === visitId) {
                await markDirectInviteRead(notificationId);
                return true;
            }
            // 正在另一场串门（含邀请方等待回应）时保留未读通知。等当前场结束后，
            // 轮询会再次展示；此时不能打断语音，因为串门栏也没有接受/拒绝按钮。
            return false;
        }
        var messageId = directInviteMessageId(notificationId);
        if (directInvitationPresenting.has(messageId)) return true;
        var host = getHost();
        var catgirl = currentCatgirl();
        if (!host || !catgirl) return false;
        if (session.pendingDirectInvitation && session.pendingDirectInvitation.payload
                && String(session.pendingDirectInvitation.payload.visit_id || '') === visitId) {
            if (session.pendingDirectInvitation.payload.catgirl !== catgirl) {
                session.pendingDirectInvitation = null;
                render();
                refreshCompactGeometry();
            } else {
                render();
                if (!session.pendingDirectInvitation.questionDelivered) {
                    await deliverLegacyInvitationQuestion(session.pendingDirectInvitation, visitId, catgirl);
                }
                return true;
            }
        }
        directInvitationPresenting.add(messageId);
        try {
            // 先由 Connect 用当前登录账号核验定向房间；聊天里不展示伪造或已失效的通知。
            var preview = await api<RoomPreview>('GET', '/api/visit/direct/' + encodeURIComponent(visitId) + '/preview');
            if (currentCatgirl() !== catgirl || !stillLegacyOwner()) return false;
            if (preview.status !== 200 || !preview.body || String(preview.body.visit_id || '') !== visitId) {
                if (preview.status === 410) await markDirectInviteRead(notificationId);
                return false;
            }
            var payload: InvitationPayload = {
                notification_id: notificationId,
                account_key: accountAtStart,
                actor_id: String(incoming.actor_id || incoming.actorId || ''),
                visit_id: visitId,
                visit_mode: incoming.visit_mode === 'cat' || incoming.visitMode === 'cat' ? 'cat' : 'model',
                expires_at: Number(incoming.expires_at || incoming.expiresAt) || Number(preview.body.expires_at) || 0,
                catgirl: catgirl
            };
            // 先把最终问句生成好，再交给标准助手回复链路；该链路统一负责
            // 气泡、语音、口型、自动展开与 turn 生命周期。
            var generated = await api<{ question?: string }>('GET', '/api/visit/direct/' + encodeURIComponent(visitId)
                + '/question?catgirl=' + encodeURIComponent(catgirl));
            if (generated.status !== 200 || !generated.body || !String(generated.body.question || '').trim()) {
                return false;
            }
            if (currentCatgirl() !== catgirl || !stillLegacyOwner()) return false;
            var presentation = {
                messageId: messageId, payload: payload, busy: false, questionDelivered: false
            };
            session.pendingDirectInvitation = presentation;
            render();
            refreshCompactGeometry();
            await deliverLegacyInvitationQuestion(presentation, visitId, catgirl);
            return true;
        } finally {
            directInvitationPresenting.delete(messageId);
            if (realtimeInvitationState && realtimeInvitationState.realtimeEnabled) void reconcileRealtimeInvitations();
        }
    }

    // 多窗口模式下，喵宇宙按钮位于 Pet 窗口，真正的聊天消息却只能由
    // /chat 跟随窗写入。接收方聊天窗自己读取未读邀请；SSE 只负责提速，
    // 轮询负责覆盖本地 Verse 断流、窗口晚启动和通知重放丢失。
    var directInvitationPollInFlight = false;
    async function pollDirectInvitations() {
        if (realtimeInvitationState && realtimeInvitationState.realtimeEnabled) return reconcileRealtimeInvitations();
        if (!invitationBridgeReady) return false;
        if (!isUiWindow() || !session.releaseEnabled || !userSwitchOn() || directInvitationPollInFlight) return false;
        directInvitationPollInFlight = true;
        try {
            var result = await api<InvitationInbox>('GET', '/api/community/visit-invitations');
            // A cached chat page can meet an older local host during an upgrade.
            // Older hosts have POST on this path, so GET can return 405 as well
            // as 404. Other failures must not look like invitation withdrawal.
            if (result.status === 404 || result.status === 405) {
                result = await api<InvitationInbox>('GET', '/api/community/visit-hub');
            }
            var incoming = result.status === 200 && result.body && result.body.incoming_invite;
            if (realtimeInvitationState && realtimeInvitationState.realtimeEnabled) return false;
            var notificationIds = result.status === 200 && result.body
                && Array.isArray(result.body.incoming_invite_ids)
                ? result.body.incoming_invite_ids.map(String) : [];
            if (session.pendingDirectInvitation) {
                var pendingPayload = session.pendingDirectInvitation.payload || {};
                var pendingNotificationId = String(pendingPayload.notification_id || '');
                if (pendingNotificationId && notificationIds.indexOf(pendingNotificationId) !== -1) {
                    // The notification is still authoritative, but presentation may be incomplete:
                    // retry a failed delivery or regenerate the question after a character switch.
                    return await presentDirectInvitation(pendingPayload);
                }
                if (result.status === 200 && result.body && result.body.notifications_ok === true) {
                    clearPendingDirectInvitation(pendingPayload, false);
                } else {
                    return false;
                }
            }
            if (!incoming || !incoming.visit_id || !incoming.id) {
                return false;
            }
            return await presentDirectInvitation(incoming);
        } finally {
            directInvitationPollInFlight = false;
        }
    }

    // The main process is the only invitation replica and delivery arbiter. Renderer
    // retries only request an existing pending row; they never read cloud invitations.
    var realtimeInvitationState: InvitationSnapshot | null = null;
    var realtimeInvitationFlight = false;
    var realtimeInvitationWake = false;
    let legacyInvitationTimer: ReturnType<typeof setInterval> | 0 = 0;
    let invitationBridgeTimer: ReturnType<typeof setTimeout> | 0 = 0;
    var invitationBridgeReady = !(window.nekoSocial && typeof window.nekoSocial.getInvitations === 'function'
        && typeof window.nekoSocial.onInvitationsChanged === 'function');

    function recoverLegacyInvitationRead() {
        if (invitationBridgeReady) return;
        invitationBridgeReady = true;
        if (!legacyInvitationTimer) legacyInvitationTimer = setInterval(pollDirectInvitations, 5000);
        void pollDirectInvitations();
    }

    function realtimePayload(item: RealtimeInvitation, snapshot: InvitationSnapshot): InvitationPayload {
        return { invitation_id: item.id, notification_id: item.notification_id || '',
            actor_id: item.sender_id, visit_id: item.visit_id,
            visit_mode: item.visit_mode === 'cat' ? 'cat' : 'model',
            expires_at: new Date(item.expires_at).getTime() / 1000,
            catgirl: currentCatgirl(), account_key: snapshot.accountKey, generation: snapshot.generation };
    }
    async function realtimeInvitationApi<T extends object>(method: string, path: string, item: RealtimeInvitation, body?: unknown) {
        var controller = typeof AbortController === 'function' ? new AbortController() : null;
        var timer: ReturnType<typeof setTimeout> | undefined;
        var timeout = new Promise<VisitResponse<Partial<T>>>(function (resolve) {
            timer = setTimeout(function () {
                if (controller) controller.abort();
                resolve({ status: 0, body: {} });
            }, Math.max(0, Math.min(15000, new Date(item.expires_at).getTime() - now())));
        });
        try { return await Promise.race([api<T>(method, path, body, controller?.signal), timeout]); }
        finally { clearTimeout(timer); }
    }
    async function invalidateRealtimeInvitation(payload: InvitationPayload) {
        var snapshot = await window.nekoSocial!.getInvitations();
        if (snapshot.accountKey === payload.account_key) {
            await window.nekoSocial!.markInvitationInvalid(payload.invitation_id!, snapshot.generation);
        }
    }
    function receiveRealtimeInvitations(snapshot: InvitationSnapshot) {
        if (!snapshot || !Number.isSafeInteger(snapshot.generation)
                || realtimeInvitationState && snapshot.generation < realtimeInvitationState.generation) return;
        realtimeInvitationState = snapshot;
        invitationBridgeReady = true;
        clearTimeout(invitationBridgeTimer); invitationBridgeTimer = 0;
        if (snapshot.realtimeEnabled && legacyInvitationTimer) {
            clearInterval(legacyInvitationTimer); legacyInvitationTimer = 0;
        } else if (!snapshot.realtimeEnabled && isUiWindow() && !legacyInvitationTimer) {
            legacyInvitationTimer = setInterval(pollDirectInvitations, 5000);
        }
        if (snapshot.realtimeEnabled || session.pendingDirectInvitation) {
            void reconcileRealtimeInvitations();
        }
    }
    async function confirmLegacyInvitationDelivery(presentation: PendingInvitation, snapshot: InvitationSnapshot) {
        // Both callers already hold a delivery token for this invitation.
        // Before the first attempt there is no deadline, so the JS comparison
        // with undefined intentionally falls through to the first request.
        var confirmation = presentation.legacyDelivery!;
        if (confirmation.nextAt! > now()) return false;
        var delay = Math.min(30000, 1000 * Math.pow(2, Math.min(confirmation.attempts || 0, 5)));
        confirmation.attempts = (confirmation.attempts || 0) + 1;
        confirmation.nextAt = now() + delay;
        var result: InvitationReceipt | undefined;
        try {
            result = await window.nekoSocial!.completeInvitationDelivery(presentation.payload.invitation_id!,
                confirmation.token!, snapshot.generation);
        } catch (_) { /* retain this claim for a bounded completion-only retry */ }
        if (result && (result.ok || result.error === 'stale_claim' || result.error === 'not_delivering')) {
            clearTimeout(confirmation.timer);
            presentation.legacyDelivery = null;
            return !!result.ok;
        }
        clearTimeout(confirmation.timer);
        confirmation.timer = setTimeout(function () {
            if (session.pendingDirectInvitation === presentation && presentation.legacyDelivery === confirmation
                    && realtimeInvitationState && realtimeInvitationState.accountKey === snapshot.accountKey
                    && realtimeInvitationState.generation === snapshot.generation) void reconcileRealtimeInvitations();
        }, delay);
        return false;
    }
    async function reconcileRealtimeInvitations() {
        if (!isUiWindow()) return false;
        if (realtimeInvitationFlight) { realtimeInvitationWake = true; return false; }
        var snapshot = realtimeInvitationState;
        if (!snapshot) return false;
        var items = Array.isArray(snapshot.items) ? snapshot.items : [];
        var legacyItem: RealtimeInvitation | null | false | undefined = null, legacyAttempted = false, legacyConfirmed = false;
        if (session.pendingDirectInvitation && session.pendingDirectInvitation.payload.invitation_id) {
            var old = session.pendingDirectInvitation.payload;
            var stillPending = snapshot.accountKey === old.account_key && items.some(function (i) {
                return i.id === old.invitation_id && i.actionable;
            });
            if (!stillPending) { session.pendingDirectInvitation = null; render(); refreshCompactGeometry(); }
        }
        else if (session.pendingDirectInvitation) {
            var legacy = session.pendingDirectInvitation;
            var sameAccount = !legacy.payload.account_key || legacy.payload.account_key === snapshot.accountKey;
            if (snapshot.realtimeEnabled) {
                legacyItem = sameAccount && items.find(function (i) {
                    return i.actionable && i.notification_id === legacy.payload.notification_id
                        && i.visit_id === legacy.payload.visit_id;
                });
                if (legacyItem) {
                    if (legacy.deliveryInFlight) return false;
                    legacyConfirmed = !!legacy.questionDelivered;
                    legacyAttempted = !!(legacy.questionAttempted || legacyConfirmed);
                }
            }
            if (!sameAccount || snapshot.realtimeEnabled && !legacyItem) {
                // Withdrawing a stale toolbar is not a user decision or a read
                // receipt. Never send either action under the replacement account.
                session.pendingDirectInvitation = null; render(); refreshCompactGeometry();
            }
        }
        if (!snapshot.realtimeEnabled || !session.releaseEnabled || !userSwitchOn() || inVisit()) return false;
        var handoff = session.pendingDirectInvitation && session.pendingDirectInvitation.legacyDelivery
            && items.find(function (i) { return i.id === session.pendingDirectInvitation!.payload.invitation_id && i.actionable; });
        var item = legacyItem || handoff || items.find(function (i) { return i.actionable; });
        var catgirl = currentCatgirl();
        if (!item || !catgirl || !getHost()) return false;
        // A delivered/delivering question still leaves a decision in the toolbar,
        // including after a renderer/process restart or a character switch.
        if (!session.pendingDirectInvitation || session.pendingDirectInvitation.payload.invitation_id !== item.id) {
            session.pendingDirectInvitation = { messageId: directInviteMessageId(item.id),
                payload: realtimePayload(item, snapshot), busy: false, questionDelivered: legacyConfirmed || !item.promptEligible,
                legacyDelivery: legacyAttempted ? { confirmed: legacyConfirmed } : null };
            render(); refreshCompactGeometry();
        } else {
            session.pendingDirectInvitation.payload.catgirl = catgirl;
            if (session.pendingDirectInvitation.legacyDelivery) {
                legacyAttempted = true;
                legacyConfirmed = session.pendingDirectInvitation.legacyDelivery.confirmed;
            }
        }
        var confirmation = session.pendingDirectInvitation.legacyDelivery;
        if (!item.promptEligible && !(confirmation && confirmation.token)) return true;
        realtimeInvitationFlight = true;
        var bridge = window.nekoSocial!;
        var claim: Awaited<ReturnType<InvitationBridge['claimInvitation']>> | undefined;
        var delivering = false;
        function current() {
            return realtimeInvitationState && realtimeInvitationState.realtimeEnabled
                && realtimeInvitationState.accountKey === snapshot!.accountKey
                && realtimeInvitationState.generation === snapshot!.generation
                && currentCatgirl() === catgirl && !inVisit() && userSwitchOn()
                && realtimeInvitationState.items.some(function (i) { return i.id === item!.id && i.actionable; });
        }
        try {
            if (confirmation && confirmation.token) {
                // beginDelivery is not repeatable once durable 'delivering' is
                // recorded. Retry only completion with the original owned claim.
                if (confirmation.generation !== snapshot.generation) {
                    session.pendingDirectInvitation.legacyDelivery = null; return false;
                }
                if (!current()) return false;
                return await confirmLegacyInvitationDelivery(session.pendingDirectInvitation, snapshot);
            }
            claim = await bridge.claimInvitation(item.id, snapshot.generation);
            if (!claim || !claim.ok || !current()) return false;
            if (legacyAttempted) {
                // Adopt a pre-takeover HTTP side effect into the owner's durable
                // delivery state. An uncertain attempt must not generate a second question.
                var adoptedPresentation = session.pendingDirectInvitation;
                var adopted = await bridge.beginInvitationDelivery(item.id, claim.token, snapshot.generation);
                if (!adopted || !adopted.ok) return false;
                delivering = true;
                if (legacyConfirmed) {
                    // A character switch may retire this invocation after begin.
                    // Retain the original claim on its captured card before fencing.
                    adoptedPresentation.legacyDelivery!.token = claim.token;
                    adoptedPresentation.legacyDelivery!.generation = snapshot.generation;
                }
                if (!current()) return false;
                if (legacyConfirmed) {
                    return await confirmLegacyInvitationDelivery(adoptedPresentation, snapshot);
                }
                adoptedPresentation.legacyDelivery = null;
                return true;
            }
            var preview = await realtimeInvitationApi<RoomPreview>('GET', '/api/visit/direct/' + encodeURIComponent(item.visit_id) + '/preview', item);
            if (!current()) return false;
            if (connectInvitationInvalid(preview)) {
                await invalidateRealtimeInvitation(realtimePayload(item, snapshot)); return false;
            }
            if (preview.status !== 200 || !preview.body || preview.body.visit_id !== item.visit_id) return false;
            var generated = await realtimeInvitationApi<{ question?: string }>('GET', '/api/visit/direct/' + encodeURIComponent(item.visit_id)
                + '/question?catgirl=' + encodeURIComponent(catgirl), item);
            if (!current() || generated.status !== 200 || !generated.body || !String(generated.body.question || '').trim()) return false;
            var permission = await bridge.beginInvitationDelivery(item.id, claim.token, snapshot.generation);
            if (!permission || !permission.ok) return false;
            delivering = true;
            if (!current()) return false;
            // Durable 'delivering' precedes the side effect; an uncertain POST is
            // never retried automatically, even when its response is lost.
            var delivered = await realtimeInvitationApi<QuestionDelivery>('POST', '/api/visit/direct/' + encodeURIComponent(item.visit_id) + '/deliver-question', item, { catgirl: catgirl });
            if (delivered.status === 200 && delivered.body && delivered.body.delivered === true) {
                await bridge.completeInvitationDelivery(item.id, claim.token, snapshot.generation);
            }
            return true;
        } catch (_) { return false; }
        finally {
            if (claim && claim.ok && !delivering) {
                try { await bridge.releaseInvitation(item.id, claim.token, snapshot.generation); } catch (_) { /* owner fences stale claims */ }
            }
            realtimeInvitationFlight = false;
            if (realtimeInvitationWake) { realtimeInvitationWake = false; Promise.resolve().then(reconcileRealtimeInvitations); }
        }
    }

    // ── host 的接待确认（visit_invite，60 s）───────────────────────────

    function closeInviteDialog(visitId?: string) {
        if (!inviteDialog) return;
        if (visitId && inviteDialog.visitId !== visitId) return;
        if (inviteDialog.timer) clearInterval(inviteDialog.timer);
        inviteDialog.handle.close(null);
        inviteDialog = null;
    }

    async function answerInvite(visitId: string, accept: boolean) {
        var result = await api('POST', '/api/visit/rooms/' + encodeURIComponent(visitId) + '/accept', {
            catgirl: currentCatgirl(), accept: !!accept
        });
        if (result.status === 404) toast(t('visit.invite.expired', '接待时间已经过了'));
        return result;
    }

    function onInvite(frame: VisitInviteFrame) {
        var visitId = String(frame.visit_id || '');
        if (!visitId || !isUiWindow()) return;
        // 已结束的那一场的邀请（迟到 / 重放）：不复活、不弹框
        if (endedVisitIds.indexOf(visitId) !== -1) return;
        // visit_invite 是这一场的权威起点（bind 重放只补邀请、不补之前的阶段帧）：
        // 页面还挂着旧一场时先给它收尾，再进新一场，之后 started 等帧才对得上
        if (session.visit.visitId !== visitId) {
            if (session.visit.visitId && inVisit()) onEnded({ visit_id: session.visit.visitId, side: session.visit.side, reason: '' });
            startNewVisit(visitId);
        }
        session.visit.side = 'host';
        session.visit.phase = 'awaiting_accept';
        session.visitStateKnown = true;
        if (frame.peer_name) session.visit.peerName = String(frame.peer_name);
        if (frame.peer_short_id) session.visit.peerShortId = String(frame.peer_short_id);
        if (frame.peer_human_label) session.visit.peerHumanLabel = String(frame.peer_human_label);
        session.visit.crossRegion = frame.cross_region === true;
        render();
        // 重连后 bind 会重推同一份邀请：已经弹着就不再弹
        if (inviteDialog && inviteDialog.visitId === visitId) return;
        closeInviteDialog();
        var expiresAt = Number(frame.expires_at) || (now() / 1000 + 60);
        var lineList = function () {
            var left = Math.max(0, Math.round(expiresAt - now() / 1000));
            var inviteName = String(frame.peer_name || '').trim()
                || session.visit.peerName
                || t('visit.speaker.peerCat', '对方的猫娘');
            var out: DialogLine[] = [t('visit.invite.body', '{{name}}（{{code}}）来串门了，要接待吗？', {
                name: inviteName, code: String(frame.peer_short_id || '')
            })];
            if (frame.cross_region === true) out.push({ text: t('visit.join.crossRegion', '对方在另一个地区，连接可能不太稳定'), tone: 'warning' });
            if (failed) out.push({ text: failedText || t('visit.error.generic', '操作失败，请重试'), tone: 'warning' });
            out.push({ text: t('visit.invite.countdown', '{{s}} 秒后自动婉拒', { s: left }), tone: 'muted' });
            return out;
        };
        var inviteButtons = function (busy: boolean) {
            return [
                { id: 'decline', label: t('visit.invite.decline', '婉拒'), disabled: busy, onClick: function (h: VisitDialog) { answer(h, false); } },
                { id: 'accept', label: t('visit.invite.accept', '接待'), variant: 'primary', disabled: busy, onClick: function (h: VisitDialog) { answer(h, true); } }
            ];
        };
        var failed = false;
        var failedText = '';
        var answer = async function (h: VisitDialog, accept: boolean) {
            h.setButtons(inviteButtons(true));
            var result = await answerInvite(visitId, accept);
            if (h.closed) return;
            var answerCode = bodyCode(result);
            if (result.status === 200 || result.status === 404 || (result.status === 409 && answerCode !== 'VISIT_DISABLED')) {
                h.close(accept ? 'accept' : 'decline');
                return;
            }
            if (answerCode === 'VISIT_DISABLED') {
                // 「允许串门」已关：不接待，但邀请还没定，婉拒照样能点
                failedText = t('visit.error.disabled', '「允许串门」还没有打开，请先在设置里打开');
            }
            // 本机请求一时失败（网络 / 5xx）：框留着、按钮恢复，期限内可以再点
            failed = true;
            h.setLines(lineList());
            h.setButtons(inviteButtons(false));
        };
        var handle = openDialog({
            title: t('visit.invite.title', '有客人来了'),
            lines: lineList(),
            dismissible: false,
            buttons: inviteButtons(false)
        });
        var entry = { visitId: visitId, handle: handle, timer: 0 as ReturnType<typeof setInterval> | 0 };
        entry.timer = setInterval(function () {
            if (now() / 1000 >= expiresAt) {
                closeInviteDialog(visitId);
                return;
            }
            handle.setLines(lineList());
        }, 1000);
        inviteDialog = entry;
        handle.result.then(function () {
            if (inviteDialog === entry) {
                if (entry.timer) clearInterval(entry.timer);
                inviteDialog = null;
            }
        });
    }

    function startInvitationListeners() {
        if (!isUiWindow()) return;
        setTimeout(pollDirectInvitations, 500);
        if (invitationBridgeReady) legacyInvitationTimer = setInterval(pollDirectInvitations, 5000);
        var socialNotifications = window.nekoSocial;
        if (socialNotifications && typeof socialNotifications.onInvitationsChanged === 'function'
                && typeof socialNotifications.getInvitations === 'function') {
            socialNotifications.onInvitationsChanged(receiveRealtimeInvitations);
            invitationBridgeTimer = setTimeout(recoverLegacyInvitationRead, 3000);
            Promise.resolve().then(function () { return socialNotifications!.getInvitations(); })
                .then(function (snapshot) {
                    receiveRealtimeInvitations(snapshot);
                    if (!invitationBridgeReady) recoverLegacyInvitationRead();
                }).catch(recoverLegacyInvitationRead).finally(function () {
                    clearTimeout(invitationBridgeTimer); invitationBridgeTimer = 0;
                });
        }
        window.addEventListener('neko-visit-status-change', function () { void reconcileRealtimeInvitations(); });
        window.addEventListener('neko-visit-bound', function () { void reconcileRealtimeInvitations(); });
        if (socialNotifications && typeof socialNotifications.onNotifyIncoming === 'function') {
            socialNotifications.onNotifyIncoming(function (notification) {
                var payload = notification && notification.payload;
                if (notification && (notification.kind === 'visit_invite'
                        || payload && payload.type === 'visit_invite')) {
                    pollDirectInvitations();
                }
            });
        }
    }

    return {
        reconcileRealtimeInvitations, closeInviteDialog, rememberStartFailure,
        decideDirectInvitation, onDirectInviteAction, onInvite, joinWithCode, joinDirect,
        presentDirectInvitation, pollDirectInvitations, createInviteCode,
        createDirectInvitation, normalizeInviteCode, startInvite, startInvitationListeners,
    };
}
