from pathlib import Path
from tests.support.shell_template import expand_init_domains
from tests.static_app_parts import read_path_or_parts, read_visit_chat_sources


ROOT = Path(__file__).resolve().parents[2]


def test_social_hub_assets_are_loaded_before_primary_click_handler():
    template = expand_init_domains((ROOT / "templates" / "index.html").read_text(encoding="utf-8"))
    assert "/static/css/social-hub.css" in template
    assert "/static/social-hub.js" in template
    assert template.index("/static/social-hub.js") < template.index(
        'data-init-domain="ui"'
    )


def test_community_button_prefers_hub_and_keeps_full_community_bypass():
    source = read_path_or_parts(
        ROOT / "static" / "app" / "app-ui" / "surface-floating-controls.js"
    )
    assert "window.nekoSocialHub.handlePrimaryClick" in source
    assert "window.electronShell.openSocialHub" in source
    assert source.index("window.nekoSocialHub.handlePrimaryClick") < source.index(
        "window.electronShell.openSocialHub"
    )
    assert "socialButton.getBoundingClientRect()" in source
    assert "anchorRect: rect ?" in source
    assert "window.__nekoOpenFullCommunityOnce" in source


def test_hub_has_targeted_friend_flow_without_invite_code_entry():
    source = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")
    styles = (ROOT / "static" / "css" / "social-hub.css").read_text(encoding="utf-8")
    assert "/api/community/visit-hub" in source
    assert "/api/community/visit-invitations" in source
    assert "bridge.createDirectInvite(friend.id, requestedMode)" in source
    assert "visit.createDirectInvitation(friend.id, requestedMode)" in source
    assert "visit_mode: actualMode" in source
    assert "actualMode !== requestedMode" in source
    assert "visit.socialHub.modeMismatch" in source
    assert "tr('visit.socialHub.modeMismatch', '串门创建失败，请重试')" in source
    assert "inviteFriend(friend.id, 'model')" in source
    assert "inviteFriend(friend.id, 'cat')" not in source
    assert "visit.socialHub.modelVisit" not in source
    assert "visit.socialHub.catVisit" not in source
    assert "neko-social-hub-mode-actions" not in source
    assert "neko-social-hub-mode-actions" not in styles
    assert "visit_id: visitId" in source
    assert "invite_code: code" not in source
    assert "在线好友" in source
    assert "离线好友" in source
    assert "friend.online" in source
    assert "上次在线 " in source
    assert "if (social() && view)" in source
    assert "else if (social() && friend.online)" in source
    assert "setInterval(function () { refresh(true); }, 60000)" in source
    assert "controller.abort()" in source
    assert "}, 8000)" in source
    assert "signal: controller ? controller.signal : undefined" in source
    assert "kind === 'presence_changed'" in source
    assert "applyPresenceChanged(notification)" in source
    assert "/api/community/friend-presence" in source
    assert "setInterval(function () { refreshPresence(); }, 3000)" in source
    assert "if (!state.open || !state.loggedIn || presenceRefreshInFlight)" in source
    assert "presencePushRevisions.get(friend.id)" in source
    assert "dismissedRecommendationIds.has(item.id)" in source
    assert "function keepPanelInViewport()" in source
    assert "notif.kind === 'presence_changed'" in (ROOT / "static" / "app-social-ui.js").read_text(encoding="utf-8")
    assert "target_offline" in source
    assert "邀请来玩" in source
    assert "使用邀请码（备用）" not in source
    assert "renderFallback" not in source
    assert "neko-social-hub-fallback" not in styles
    assert "async function joinWithCode(rawCode)" in source
    assert "visit.joinWithCode" in source
    assert "visit.presentDirectInvitation" in source
    assert "prototype-" not in source
    assert "小雨" not in source
    assert "neko-social-hub-close" not in source
    assert "panel.contains(event.target)" in source
    assert "event.target.closest('[id$=\"-btn-social\"]')" in source
    assert "manager.closeAllPopups()" in source
    assert "'neko-avatar-popup-opening'" in source
    assert "'neko-avatar-overlay-visibility-changed'" in source
    assert "function panelViewport()" in source
    assert "screenRef.availHeight" in source
    assert "window.visualViewport" in source
    assert "top = clamp(rect.top, topEdge, bottomEdge - height)" in source
    assert "panel.style.maxHeight = Math.max(1, Math.floor(maxHeight)) + 'px'" in source
    assert "panel.offsetHeight || panel.scrollHeight" in source
    render_source = source.split("function render()", 1)[1].split(
        "function panelViewport()", 1
    )[0]
    assert "positionPanel" not in render_source


def test_incoming_friend_invitation_is_asked_by_the_current_catgirl_in_chat():
    hub = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")
    chat = read_visit_chat_sources()

    assert "deliverIncomingToChat" in hub
    assert "visit.presentDirectInvitation" in hub
    assert "renderIncoming" not in hub
    assert "acceptIncoming" not in hub
    assert "requestAnimationFrame(refresh)" in hub
    assert "'neko-social-incoming-resolved'" in hub
    assert "kind === 'visit_invite_response'" in hub
    assert "'neko-social-invite-response'" in hub

    assert "DIRECT_INVITE_ACTION = 'visit_direct_invite_decision'" in chat
    assert "/question?catgirl=" in chat
    assert "barAction('direct_accept', isCatInvite" in chat
    assert "t('visit.directInvite.acceptCat'" in chat
    assert "t('visit.directInvite.accept'" in chat
    assert "barAction('direct_decline', t('visit.directInvite.decline'" in chat
    assert "barAction('invite'," not in chat
    assert "barAction('go'," not in chat
    assert "barAction('cancel'," not in chat
    assert "barAction('copy'," not in chat
    assert "joinDirect(visitId, true, payload.visit_mode)" in chat
    assert "presentDirectInvitation: presentDirectInvitation" in chat
    assert "pollDirectInvitations: pollDirectInvitations" in chat
    assert "action.action === DIRECT_INVITE_ACTION" in chat
    assert "/api/community/visit-invitations/" in chat
    assert "setInterval(pollDirectInvitations, 5000)" in chat
    assert "socialNotifications.onNotifyIncoming" in chat

    direct_action = chat[chat.index("async function decideDirectInvitation") : chat.index(
        "async function onDirectInviteAction"
    )]
    assert "/respond'" in chat
    assert "reportDirectInviteDecision(payload, false)" in direct_action
    assert "clearPendingDirectInvitation(payload, false)" in direct_action
    legacy_action = chat[chat.index("async function onDirectInviteAction") : chat.index(
        "async function presentDirectInvitation"
    )]
    assert "pendingDirectInvitation" in legacy_action
    present_direct = chat[chat.index("async function presentDirectInvitation") : chat.index(
        "var directInvitationPollInFlight"
    )]
    assert "refreshCompactGeometry();" in present_direct
    assert "type: 'buttons'" not in present_direct
    deliver_legacy = chat[chat.index("async function deliverLegacyInvitationQuestion") : chat.index("async function presentDirectInvitation")]
    assert "'/deliver-question'" in deliver_legacy
    assert "await deliverLegacyInvitationQuestion(presentation, visitId, catgirl)" in present_direct
    assert "host.appendMessage({" not in present_direct
    assert "host.updateMessage(" not in present_direct
    assert "host.openWindow()" not in present_direct
    assert "messageId: messageId, payload: payload, busy: false, questionDelivered: false" in present_direct
    assert "catgirl: catgirl" in present_direct
    assert "currentCatgirl() !== catgirl" in present_direct
    assert present_direct.index("/question?catgirl=") < present_direct.rindex("await deliverLegacyInvitationQuestion(presentation")
    assert "directInvitationExpired(payload)" in direct_action
    assert "connectInvitationInvalid(result)" in direct_action
    invalid_result = chat.split("function connectInvitationInvalid(result:", 1)[1].split(
        "async function decideDirectInvitation", 1
    )[0]
    assert "result.status === 404 || result.status === 410" in invalid_result
    assert "'invite_invalid', 'invite_expired', 'invite_expiring'" in invalid_result
    assert "try {\n            result = await joinDirect(visitId, true, payload.visit_mode);" in direct_action
    assert "pending.busy = false" in direct_action
    assert "resolvedDirectInvitationIds.has(notificationId)" in present_direct
    assert "!session.releaseEnabled || !userSwitchOn()" in present_direct
    assert "if (inVisit())" in present_direct
    assert "if (session.visit.visitId === visitId)" in present_direct
    poll_direct = chat[chat.index("async function pollDirectInvitations") : chat.index(
        "function closeInviteDialog"
    )]
    assert "result.body.notifications_ok === true" in poll_direct
    assert "incoming_invite_ids" in poll_direct
    assert "return await presentDirectInvitation(pendingPayload);" in poll_direct
    assert "markDirectInviteRead" not in poll_direct


def test_friend_invitation_status_follows_the_real_visit_lifecycle():
    hub = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")
    chat = read_visit_chat_sources()

    assert "invitations: new Map()" in hub
    assert "'neko-visit-status-change'" in hub
    assert "detail.action === 'ended'" in hub
    assert "state.invitations.delete(friendId)" in hub
    assert "invitationExpired(invitation)" in hub
    for copy in ("正在准备邀请", "等待回应", "正在连接", "等待接待", "正在串门", "正在道别", "正在收尾"):
        assert copy in hub

    assert "visit_id: session.visit.visitId || null" in chat
    assert "dispatchVisitStatus(frame);" in chat
    assert "getState: publicVisitState" in chat
    assert "new CustomEvent('neko-visit-status-change'" in chat


def test_invite_code_join_is_a_public_visit_chat_capability():
    source = read_visit_chat_sources()
    export_start = source.index("window.nekoVisitChat = {")
    public_exports = source[export_start : export_start + 700]
    assert "joinWithCode: joinWithCode" in public_exports
    assert "createInviteCode: createInviteCode" in public_exports
    assert "joinDirect: joinDirect" in public_exports
    assert "presentDirectInvitation: presentDirectInvitation" in public_exports
    assert "createDirectInvitation: createDirectInvitation" in public_exports


def test_standalone_hub_page_uses_the_same_production_assets():
    page = (ROOT / "templates" / "social_hub.html").read_text(encoding="utf-8")
    source = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")
    assert "__NEKO_SOCIAL_HUB_STANDALONE__" in page
    assert "/static/css/social-hub.css" in page
    assert "/static/i18n-i18next.js" in page
    assert "/static/theme-manager.js" in page
    assert 'data-i18n="visit.socialHub.windowTitle"' in page
    assert "/static/social-hub.js" in page
    # The shared motion helpers (spinner fade, content swap) come from the style library's script.
    assert page.index("/static/neko-ui.js") < page.index("/static/social-hub.js")
    assert "tr('visit.socialHub.windowTitle'" in source
    assert "window.addEventListener('localechange'" in source
    assert "(window.i18n && window.i18n.language)" in source


def test_hub_styles_include_dark_responsive_and_reduced_motion_states():
    source = (ROOT / "static" / "css" / "social-hub.css").read_text(encoding="utf-8")
    # Night colours come from theme variables re-bound on the panel, so the
    # dark block sets variables instead of restyling the panel selector.
    assert '[data-theme="dark"] {' in source
    assert ".neko-social-hub-panel,\n.neko-social-hub-presence-menu {\n  /*" in source
    assert "@media (max-width: 520px)" in source
    assert "@media (prefers-reduced-motion: reduce)" in source


def test_social_hub_uses_community_hue_avatars_without_cat_image_fallback():
    source = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")
    styles = (ROOT / "static" / "css" / "social-hub.css").read_text(encoding="utf-8")

    assert "function hashHue(seed)" in source
    assert "function avatarVisual(value, displayName, seed)" in source
    assert "var hueMatch = /^hue:" in source
    assert "avatarUrl: String(item && item.avatar_url || '')" in source
    assert "avatarUrl: String(item.actor_avatar_url || '')" in source
    assert ".neko-social-hub-avatar.is-hue" in styles


def test_social_hub_renders_own_community_identity_and_presence_picker():
    source = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")
    styles = (ROOT / "static" / "css" / "social-hub.css").read_text(encoding="utf-8")

    assert "state.account = normalizeAccount(body.account)" in source
    assert "function renderOwnAccount(target)" in source
    assert "function setOwnPresence(selected)" in source
    assert "fetch('/api/community/presence'" in source
    assert "['online', 'away', 'invisible']" in source
    assert "visit.socialHub.presenceOnlineHint" in source
    assert "visit.socialHub.presenceAwayHint" in source
    assert "visit.socialHub.presenceInvisibleHint" in source
    assert ".neko-social-hub-self" in styles
    assert ".neko-social-hub-presence-menu" in styles
    assert "neko-social-hub-self-title-row" in source
    assert "titleRow.appendChild(toggle)" in source
    # The presence arrow is the shared icon-registry chev-down (aria-hidden comes from the registry / fallback).
    assert "toggle.appendChild(hubIcon('chev-down', 'nk-icon--xs neko-social-hub-presence-arrow'))" in source
    assert "svg.setAttribute('aria-hidden', 'true')" in source
    assert ".neko-social-hub-self-title-row" in styles
    assert ".neko-social-hub-presence-arrow {" in styles
    assert ".neko-social-hub-presence-toggle" in styles
    # The registry arrow is drawn centred in its box, so the toggle no longer needs a hand-tuned optical nudge.
    toggle_rule = styles[styles.index(".neko-social-hub-presence-toggle {"):]
    assert "translateY" not in toggle_rule[:toggle_rule.index("}")]
    assert ".neko-social-hub-presence-picker.is-open .neko-social-hub-presence-arrow" not in styles
    assert ".neko-social-hub-status-dot.away" in styles
    assert ".neko-social-hub-status-dot.invisible" in styles


def test_social_hub_renders_three_followable_recommendations_without_auto_rotating():
    source = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")
    styles = (ROOT / "static" / "css" / "social-hub.css").read_text(encoding="utf-8")

    assert "state.recommendations = Array.isArray(body && body.recommendations)" in source
    assert "body.recommendations.slice(0, 3)" in source
    assert "var accountChanged = nextAccountId !== state.accountId" in source
    assert "if (accountChanged) {" in source
    assert "dismissedRecommendationIds.clear()" in source
    assert "replaceRecommendationsRequested = replaceRecommendationsRequested === true" in source
    assert "var shouldReplaceRecommendations = requestRecommendations && (replaceRecommendationsRequested || !silent || accountChanged)" in source
    assert "if (shouldReplaceRecommendations) {" in source
    assert "applyRecommendationSnapshot(body, refreshRevision)" in source
    assert "var refreshGeneration = openGeneration" in source
    assert "var refreshRevision = ++hubRefreshRevision" in source
    assert "var appliedRefreshRevision = 0" in source
    assert "var appliedRecommendationRevision = 0" in source
    assert "var loadingRefreshRevision = 0" in source
    assert "if (refreshRevision < appliedRefreshRevision)" in source
    assert "appliedRefreshRevision = refreshRevision" in source
    assert "function applyRecommendationSnapshot(body, revision)" in source
    assert "revision < appliedRecommendationRevision" in source
    assert "(replaceRecommendationsRequested || !silent) && nextAccountId === state.accountId" in source
    recommendation_snapshot = source.split("function applyRecommendationSnapshot", 1)[1].split(
        "async function refresh", 1
    )[0]
    assert "state.recommendationBusy.clear()" not in recommendation_snapshot
    refresh_source = source.split("async function refresh(silent, replaceRecommendationsRequested)", 1)[1]
    account_change = refresh_source.split("if (accountChanged) {", 1)[1].split("}", 1)[0]
    assert "state.recommendationBusy.clear()" in account_change
    assert "refreshRevision === loadingRefreshRevision" in source
    assert "var presenceRevisionAtStart = presencePushRevision" in source
    assert "var requestAccountId = state.accountId" in source
    assert "var requestGeneration = openGeneration" in source
    assert "openGeneration !== requestGeneration || state.accountId !== requestAccountId" in source
    assert "if (refreshGeneration !== openGeneration) {" in source
    assert "if (refreshGeneration === openGeneration)" in source
    assert "function applyInvitationSnapshot(body, revision)" in source
    assert "if (revision < invitationSnapshotRevision) return false" in source
    stale_refresh = source.split("if (refreshGeneration !== openGeneration) {", 1)[1].split("}", 1)[0]
    assert "applyInvitationSnapshot(body, refreshRevision)" in stale_refresh
    assert "renderRecommendations(panel)" in source
    assert "renderRecommendations(friendScroller)" not in source
    assert source.index("renderRecommendations(panel)") < source.index(
        "renderFriendGroup(tr('visit.socialHub.onlineFriends'"
    )
    assert "neko-social-hub-recommendation-section" in source
    assert "'/follow?expected_account_id=' + encodeURIComponent(followAccountId)" in source
    assert "state.recommendationBusy.has(recommendation.id)" in source
    assert "await refresh(true, true)" in source
    assert "await refresh(false)" not in source
    assert "var followGeneration = openGeneration" in source
    assert "var followAccountId = state.accountId" in source
    assert "var activeAtFollow = document.activeElement" in source
    assert "var restoreFollowFocus = !!(activeAtFollow" in source
    assert "function isCurrentFollow()" in source
    assert "function dismissRecommendation(recommendation)" in source
    assert "var pendingFocusOriginKey = '';" in source
    assert "pendingFocusOriginKey = followFocusKey" in source
    assert "pendingFocusKey = next ? 'recommendation-' + next.id : 'open-community'" in source
    assert "pendingFocusFallback" in source
    assert "activeKey === pendingFocusOriginKey" in source
    assert "active === document.body || active === panel" in source
    assert "用户在补位期间主动选择了面板内的其他控件" in source
    dismiss_source = source.split("function dismissRecommendation(recommendation)", 1)[1].split(
        "async function followRecommendation", 1
    )[0]
    assert "state.recommendations = remaining" in dismiss_source
    assert "fetch(" not in dismiss_source
    assert "refresh(" not in dismiss_source
    assert "neko-social-hub-recommendation-dismiss" in source
    assert ".neko-social-hub-recommendation-dismiss" in styles
    assert "min-height: 48px" in styles
    assert "width: 38px" in styles
    assert "setInterval(function () { refresh(true); }, 60000)" in source
    assert "recommendedUsersRefresh" not in source
    assert ".neko-social-hub-recommendations" in styles
    assert "width: min(360px, calc(100vw - 24px))" in styles
    assert "max-height: min(620px, calc(100vh - 24px))" in styles
    assert "panel.offsetWidth || 360" in source
    # The friend list scrolls under the library's floating scrollbar, which takes no width:
    # a reserved gutter would only leave an empty strip.
    assert "scrollbar-gutter" not in styles
    assert "background: rgba(226, 244, 255, 0.42)" not in styles
    assert "[data-theme=\"dark\"] .neko-social-hub-recommendations" not in styles
    assert "tr('visit.socialHub.recommendedUsers', '你可能感兴趣的人')" in source
    assert "' (' + state.recommendations.length + ')'" not in source
    assert "if (minutes < 1) return tr('visit.socialHub.justNow', '刚刚')" in source
    assert "formatter.format(0, 'minute')" not in source

    open_source = source.split("function open()", 1)[1].split("function close()", 1)[0]
    assert "if (state.open && panel && !standalone) return true" in open_source
    assert "layer.hidden = true" in open_source
    assert "if (!realtimeInvitations()) state.recommendations = []" in open_source
    assert "refreshOpenPanel(generation)" in open_source
    assert open_source.index("layer.hidden = true") < open_source.index("refreshOpenPanel(generation)")
    refresh_open_source = source.split("function refreshOpenPanel(generation)", 1)[1].split("function open()", 1)[0]
    assert "var loadingRevealTimer = setTimeout" in refresh_open_source
    assert "}, 300)" in refresh_open_source
    assert "clearTimeout(loadingRevealTimer)" in refresh_open_source
    assert "refresh().finally(function ()" in refresh_open_source
    assert "if (layer.hidden) revealOpenPanel(generation)" in refresh_open_source
    reveal_source = source.split("function revealOpenPanel(generation)", 1)[1].split(
        "function open()", 1
    )[0]
    assert "generation !== openGeneration" in reveal_source
    assert "layer.hidden = false" in reveal_source

    dismiss_labels = {
        "en": "Hide {{name}} for now",
        "ja": "{{name}}を一時的に非表示",
        "ko": "{{name}}님 잠시 숨기기",
        "zh-CN": "暂时隐藏 {{name}}",
        "zh-TW": "暫時隱藏 {{name}}",
        "ru": "Временно скрыть {{name}}",
        "pt": "Ocultar {{name}} por enquanto",
        "es": "Ocultar a {{name}} por ahora",
    }
    for locale in ("en", "ja", "ko", "zh-CN", "zh-TW", "ru", "pt", "es"):
        translations = (ROOT / "static" / "locales" / f"{locale}.json").read_text(encoding="utf-8")
        for key in (
            "recommendedUsers",
            "recommendationRecentFollower",
            "recommendationLikedYou",
            "recommendationActive",
            "followUser",
            "followingUser",
            "followedUser",
            "followFailed",
            "followBlocked",
            "dismissRecommendation",
        ):
            assert f'"{key}"' in translations
        assert f'"dismissRecommendation": "{dismiss_labels[locale]}"' in translations


def test_only_friend_area_scrolls_while_current_account_stays_fixed():
    source = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")
    styles = (ROOT / "static" / "css" / "social-hub.css").read_text(encoding="utf-8")

    assert "neko-social-hub-friend-scroller" in source
    assert "renderOwnAccount(panel)" in source
    assert "renderFriendGroup(tr('visit.socialHub.onlineFriends'" in source
    assert "renderFriendGroup(tr('visit.socialHub.offlineFriends'" in source
    assert ".neko-social-hub-panel" in styles
    assert "overflow: hidden" in styles
    assert ".neko-social-hub-friend-scroller" in styles
    assert "overflow-y: auto" in styles


def test_hub_preserves_friend_scroll_and_focus_across_renders():
    source = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")

    assert "var oldScrollTop = oldScroller ? oldScroller.scrollTop : 0" in source
    assert "friendScroller.scrollTop = oldScrollTop" in source
    assert "data-neko-focus-key" in source
    assert "node.focus({ preventScroll: true })" in source
    assert "if (invitation.phase !== phase)" in source


def test_waiting_direct_invitation_can_be_cancelled():
    hub = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")
    chat = read_visit_chat_sources()

    assert "canCancel: true" in hub
    assert "async function cancelInvitation(friendId, invitation)" in hub
    assert "bridge.cancelDirectInvite(visitId)" in hub
    assert "visit.cancelDirectInvitation(visitId)" in hub
    assert "async function cancelDirectInvitation(visitId:" in chat
    assert "cancelDirectInvitation: cancelDirectInvitation" in chat
    assert "await cancelDirectVisit(createdVisitId)" in hub
    assert "!restoredVisitId" in hub
    assert "function orphanInvitationFriends()" in hub
    assert "renderFriendGroup(tr('visit.socialHub.waitingResponse'" in hub


def test_friend_area_has_no_group_or_row_dividers():
    styles = (ROOT / "static" / "css" / "social-hub.css").read_text(encoding="utf-8")

    assert ".neko-social-hub-heading::after" not in styles
    assert ".neko-social-hub-friend:last-child" not in styles


def test_open_hub_keeps_every_avatar_toolbar_visible():
    source = (ROOT / "static" / "avatar" / "avatar-popup-common.js").read_text(
        encoding="utf-8"
    )
    assert "function hasVisibleSocialHub()" in source
    assert ".neko-social-hub-layer:not([hidden])" in source
    assert "hasVisibleSidePanel(ownerPrefix) || hasVisibleSocialHub()" in source
    assert "hasVisibleSocialHub," in source


def test_local_visual_preview_uses_the_production_hub_assets():
    preview = (ROOT / "static" / "social-hub-preview.html").read_text(encoding="utf-8")
    assert "/static/css/social-hub.css" in preview
    assert "/static/avatar/avatar-popup-common.js" in preview
    assert "/static/social-hub.js" in preview
    assert 'id="preview-btn-social"' in preview
    assert preview.index('/static/social-hub.js') < preview.index('src="social-hub-preview.js')
    activation = (ROOT / "static" / "social-hub-preview.js").read_text(encoding="utf-8")
    assert "window.nekoSocialHub.toggle()" in activation


def test_empty_states_offer_a_next_step_and_header_names_community_features():
    source = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")
    # 右上角入口直接写出完整社区里的功能，而不是含糊的“打开完整社区”。
    assert "'卡牌 · 铸造 · 私信'" in source
    assert "'打开完整社区'" not in source
    # 未登录、无好友、加载失败都有可点的下一步，而不是只有一段说明文字。
    assert "'empty-login'" in source
    assert "'empty-find-friends'" in source
    assert "'empty-retry'" in source
    # 网络错误不能被显示成“还没有登录”。
    assert "state.loadFailed" in source
    assert "body.detail === 'community_login_required'" in source
    # 独立窗口没有宿主桥时不能放打不开社区的按钮，未登录要退回设置登录指引。
    assert "function canOpenCommunity()" in source
    assert "!canOpenCommunity()" in source
    assert "'visit.socialHub.loginRequired'" in source


def test_retry_keeps_keyboard_focus_and_narrow_header_wraps():
    source = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")
    styles = (ROOT / "static" / "css" / "social-hub.css").read_text(encoding="utf-8")
    # 重试时按钮被“读取中”替换，结果回来后焦点要回到重试按钮。
    assert "pendingFocusKey = 'empty-retry'" in source
    # 窄屏下入口按钮放不下时换到第二行，而不是被面板裁掉。
    header = styles[styles.index(".neko-social-hub-header {"):]
    assert "flex-wrap: wrap" in header[:header.index("}")]


def test_header_link_hidden_without_bridge_and_network_errors_are_localized():
    source = (ROOT / "static" / "social-hub.js").read_text(encoding="utf-8")
    # 独立窗口打不开社区时，右上角入口也不显示。
    assert "if (canOpenCommunity()) header.appendChild(focusKey(communityLink, 'open-community'))" in source
    # 只有服务端给出的原因原样显示；网络异常用本地化的“连不上”文案。
    assert "serverError.fromServer = true" in source
    # 存的是原因代码、显示时才译：失败常早于语言包到位，存译好的字符串会一直停在中文。
    # 网络异常算作 community_unavailable，不带浏览器原文。
    assignment = source[source.index("state.loadError = error && error.fromServer"):]
    assignment = assignment[:assignment.index(";")]
    assert assignment.endswith("? error.detail || '' : 'community_unavailable'")
    assert "error.message" not in assignment
    assert "hint = detailText({ detail: state.loadError }" in source
    assert "body.detail === 'community_unavailable') return tr('visit.socialHub.communityUnavailable'" in source
