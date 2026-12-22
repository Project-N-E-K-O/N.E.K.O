"""Verify static frontend contracts after theater moved into N.E.K.O capsules."""  # noqa: DOCSTRING_CJK

import json
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment
import pytest


from tests.static_app_parts import read_path_or_parts
from tests.support.shell_template import expand_init_domains


ROOT = Path(__file__).resolve().parents[2]


def _source(path: str) -> str:
    return read_path_or_parts(ROOT / path)


def test_theater_page_is_numeric_story_selector_only():
    html = _source("templates/theater.html")
    script = _source("static/js/theater_selector.js")

    assert "data-theater-selector-app" in html
    assert "/static/css/theater.css" not in html
    assert "/static/css/theater_selector.css" in html
    assert "/static/js/theater_selector.js" in html
    for element_id in (
        "theater-story-list",
        "theater-detail-background",
        "theater-detail-player",
        "theater-detail-catgirl",
        "theater-start-btn",
        "theater-continue-btn",
        "theater-end-btn",
        "theater-delete-btn",
    ):
        assert f'id="{element_id}"' in html

    assert "/api/theater/free/" not in script
    assert "theater-restart-btn" not in html
    assert "theater-restart-btn" not in script
    assert "RP-Hub" not in html
    assert "free_history" not in script


def test_selector_uses_two_stage_handoff_and_start_replacement():
    script = _source("static/js/theater_selector.js")

    assert "theater:launch-request" in script
    assert "theater:launch-ready" in script
    assert "theater:selector-ready" in script
    assert "theater:post-end" in script
    assert "theater:external-end" in script
    assert "async function endSession()" in script
    assert "开始新的演绎？" in script
    assert "async function beginSession()" in script
    assert "replace_existing: replaceExisting === true" in script
    assert "persistent: true" in script


def test_selector_targets_launch_to_opener_and_covers_host_wait_window():
    """With an opener, startup requests must not broadcast to other hosts; the wait must cover host mounting."""  # noqa: DOCSTRING_CJK

    script = _source("static/js/theater_selector.js")
    post_start = script.index("function postMessage(message, preferOpener)")
    post_end = script.index("function setBusy(", post_start)
    handoff_start = script.index("async function handoff(")
    handoff_end = script.index("async function launchSnapshot(", handoff_start)

    assert "preferOpener === true && opener" in script[post_start:post_end]
    assert "opener.postMessage(payload, window.location.origin); return true;" in script[post_start:post_end]
    assert "if (!postMessage(payload, true))" in script[handoff_start:handoff_end]
    assert "}, 75000);" in script[handoff_start:handoff_end]


def test_selector_binds_delayed_confirmations_to_original_selection():
    """Queued confirmation dialogs may act only on the script and Session shown when opened."""  # noqa: DOCSTRING_CJK

    script = _source("static/js/theater_selector.js")
    end_block = script[
        script.index("async function endSession()"):
        script.index("async function beginSession()")
    ]
    begin_block = script[
        script.index("async function beginSession()"):
        script.index("async function deleteStory()")
    ]
    forget_block = script[
        script.index("async function forgetStoryMemory()"):
        script.index("async function importStory(")
    ]

    assert "selectedSessionMatches(targetStoryId, targetSessionId)" in end_block
    assert "story_id: targetStoryId" in end_block
    assert "selectedSessionMatches(targetStoryId, targetSessionId)" in begin_block
    assert "sessionKind() === targetSessionKind" in begin_block
    assert "targetCharacterEpoch !== characterEpoch" in forget_block
    assert "state.storyId !== targetStoryId" in forget_block
    assert "var targetCharacterId = state.characterId;" in forget_block
    assert "character_id: targetCharacterId" in forget_block


def test_capsule_runtime_separates_narration_and_dialogue_tts():
    runtime = _source("static/app/app-theater-runtime.js")
    buttons = _source("static/app/app-buttons.js")
    host_api = _source("static/app/app-react-chat-window/resize-drag-and-api.js")
    host_messages = _source(
        "static/app/app-react-chat-window/message-bundle-actions-and-prompts.js"
    )

    assert "/session/speak-block" in runtime
    assert "if (block.type === 'dialogue')" in runtime
    assert "typeBlock(historyId: string, block: Block, token: number, immediate: boolean | undefined)" in runtime
    assert "playDialogue(group, item.block, item.blockIndex, revision, token)" in runtime
    assert "if (speechPromise && !await speechPromise) return" in runtime
    assert "theaterPresentation" in runtime
    assert "window.nekoTheaterRuntime" in runtime
    assert "var theaterRuntime = window.nekoTheaterRuntime" in buttons
    assert "theaterRuntime.isActive()" in buttons
    assert "handleComposerSubmit" in buttons
    assert "setOnTheaterSubmit" in runtime
    assert "submit(text, 'freeform')" in runtime
    assert "submit(text, source)" in runtime
    assert "input_source: normalizedInputSource" in runtime
    assert "setOnTheaterSuggestedInputSelect(submitSuggestedFromHost)" in runtime
    assert "setOnTheaterSubmit" in host_api
    assert "I.handleTheaterSubmit" in host_messages
    theater_branch = buttons[buttons.index("if (theaterRuntime &&"):]
    assert theater_branch.index("if (hasExtraImages)") < theater_branch.index(
        "theaterRuntime.handleComposerSubmit(text)"
    )
    assert "if (hasScreenshots || hasExtraImages)" not in theater_branch[:600]


def test_capsule_runtime_restores_the_pre_theater_chat_surface():
    """Exiting theater must restore the prior chat-interface layout."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")

    assert "chatSurfaceModeRestore: null" in runtime
    assert "chatHost.getChatSurfaceMode()" in runtime
    assert "chatHost.setChatSurfaceMode(mode)" in runtime
    render = runtime.index("function render()")
    render_capture = runtime.index("captureChatSurfaceMode(chatHost);", render)
    force_compact = runtime.index("chatSurfaceMode: 'compact'", render)
    prepare = runtime.index("async function prepareLaunchSurface(")
    capture = runtime.index("captureChatSurfaceMode(chatHost);", prepare)
    launch_render = runtime.index("render();", capture)
    launch = runtime.index("async function performLaunch(", launch_render)
    clear = runtime.index("function clear(")
    restore = runtime.index("restoreChatSurfaceMode(chatHost);", clear)
    final_view = runtime.index("chatHost.setViewProps({", restore)

    assert render < render_capture < force_compact < prepare < capture < launch_render < launch < clear < restore < final_view


def test_capsule_runtime_pointer_only_survives_current_app_lifecycle():
    """Use session storage for playback pointers; a complete application exit must not automatically restore theater."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")

    assert "window.sessionStorage.setItem(POINTER_KEY" in runtime
    assert "window.sessionStorage.getItem(POINTER_KEY)" in runtime
    assert "window.sessionStorage.removeItem(POINTER_KEY)" in runtime
    assert "window.localStorage.setItem(POINTER_KEY" not in runtime
    assert "window.localStorage.getItem(POINTER_KEY)" not in runtime


def test_desktop_pet_runtime_routes_theater_to_the_compact_chat_host():
    """Desktop Pets must not play narrative in invisible hosts; start only through compact capsules."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")

    assert "function desktopRuntimeRole()" in runtime
    assert "function relayLaunchToDesktopChat(message: LaunchRequest)" in runtime
    assert "runtime_host_kind: 'compact'" in runtime
    assert "if (role === 'pet')" in runtime
    assert "if (role && role !== 'compact') return;" in runtime
    assert "message.action === 'theater:start-request'" in runtime
    assert "message.action === 'theater:start-ready'" in runtime


def test_selector_does_not_publish_stale_story_after_archive_load():
    """After asynchronous archive responses, revalidate the current selection before updating details or the address bar."""  # noqa: DOCSTRING_CJK

    script = _source("static/js/theater_selector.js")
    selection = script.index("async function selectStory(")
    active_await = script.index("result = await requestJson(api.active", selection)
    active_catch = script.index("} catch (_) {", active_await)
    active_failure = script.index("setStatus('theater.failed', '出错了');", active_catch)
    archive_await = script.index(
        "await loadMemoryArchives(storyId, selectionCharacterEpoch, 'selection');",
        selection,
    )
    archive_catch = script.index("} catch (_) {", archive_await)
    archive_failure = script.index("showArchiveListLoadError();", archive_catch)
    recheck = script.index(
        "if (state.storyId !== storyId || selectionCharacterEpoch !== characterEpoch || selectionEpoch !== storySelectionEpoch) return;",
        archive_await,
    )
    replace_url = script.index("window.history.replaceState", recheck)

    assert active_await < active_catch < active_failure < archive_await
    assert archive_await < archive_catch < archive_failure < recheck < replace_url


def test_capsule_runtime_projects_narration_display_kind_from_performance_phase():
    """performance positions determine actions/scenes; the frontend must not infer them from narrative keywords."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")
    assert "if (sceneNarration) blocks.push" in runtime
    assert "sceneNarration === LEGACY_EMPTY_TRANSITION_BRIDGE" in runtime
    schema = _source("frontend/react-neko-chat/src/message-schema.ts")
    history = _source("frontend/react-neko-chat/src/compact/history/CompactInlineExportHistory.tsx")

    assert "function narrationDisplayKind(phase: string)" in runtime
    assert "phase === 'ordinary' || phase === 'source_response'" in runtime
    assert "performance.transition_delivered ? 'transition_bridge' : 'ordinary'" in runtime
    assert "performanceHistoryGroups(session.opening_performance, 'opening')" in runtime
    assert "displayKind: z.enum(['action', 'scene']).optional()" in schema
    assert "function formatTheaterBlockText(" in history
    assert "`（${normalized}）`" in history


def test_capsule_runtime_streams_ordinary_performance_into_one_history_bubble():
    """Ordinary micro-actions and dialogue share neko messages; scene narration retains separate bubbles."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")
    schema = _source("frontend/react-neko-chat/src/message-schema.ts")
    history = _source("frontend/react-neko-chat/src/compact/history/CompactInlineExportHistory.tsx")
    caption = _source("frontend/react-neko-chat/src/compact/useCompactCaption.ts")

    assert "function performanceHistoryGroups(performance: PerformanceRecord | undefined, fallbackPhase: string)" in runtime
    assert "function mixedPerformanceBlocks(value: unknown, phase: string)" in runtime
    assert "block.displayText = rawText" in runtime
    assert "group.preserveSpacing ? '' : '\\n'" in runtime
    assert "block.type === 'narration' && block.displayKind === 'scene'" in runtime
    assert "groups.push({ type: 'narration'" in runtime
    assert "TYPEWRITER_INTERVAL_MS" in runtime
    assert "group.type === 'narration' ? 'scene' : undefined" in runtime
    assert "'streaming'" in runtime
    assert "completedEntry.status = 'sent'" in runtime
    assert "status: z.enum(['streaming', 'sent']).optional()" in schema
    assert "const compactMessagePreview = theaterActive" in caption
    assert "const compactMessagePreview = theaterActive\n    ? null" in caption
    assert "status: entry.status" in history


def test_capsule_runtime_shows_player_action_before_waiting_for_actor():
    """Recommended and manual input both enter history before awaiting model responses."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")
    submit_start = runtime.index("async function submit(")
    optimistic_history = runtime.index(
        "state.history.push(historyEntry(optimisticHistoryId",
        submit_start,
    )
    actor_request = runtime.index("result = await requestJson(api.input", submit_start)

    assert optimistic_history < actor_request
    assert "state.history = state.history.filter(function (entry)" in runtime
    assert "historyEntry(optimisticHistoryId, 'player_action', message, state.playerName)" in runtime
    assert "group.type === 'dialogue' ? state.catgirlName : undefined" in runtime
    assert "participants.player_name" in runtime
    assert "participants.catgirl_name" in runtime


def test_capsule_runtime_discards_turn_response_after_session_switch():
    """Late old-Session responses must not overwrite new-script capsule state."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")
    submit_start = runtime.index("async function submit(")
    request = runtime.index("result = await requestJson(api.input", submit_start)
    stale_guard = runtime.index("state.storyId !== submittedStoryId", request)
    apply_snapshot = runtime.index("applySnapshot(result);", stale_guard)

    assert "var submittedSessionId = state.sessionId" in runtime[submit_start:request]
    assert "state.pendingTurn.id !== submittedTurnId" in runtime[request:apply_snapshot]
    assert request < stale_guard < apply_snapshot


def test_capsule_runtime_invalidates_pending_launch_when_turn_advances():
    """Successful turns invalidate earlier startup snapshots for the same Session."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")
    submit_start = runtime.index("async function submit(")
    successful_turn = runtime.index("state.pendingTurn = null;", submit_start)
    invalidate_launch = runtime.index("launchEpoch += 1;", successful_turn)
    apply_snapshot = runtime.index("applySnapshot(result);", successful_turn)

    assert successful_turn < invalidate_launch < apply_snapshot


def test_theater_character_switch_invalidates_restore_and_selector_requests():
    """On neko changes, pending host restoration and script-selection requests must not publish old-character state."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")
    selector = _source("static/js/theater_selector.js")
    runtime_switch = runtime.index("else if (message.action === 'catgirl_switched')")
    runtime_invalidate = runtime.index("launchEpoch += 1;", runtime_switch)
    runtime_active_guard = runtime.index("if (state.active)", runtime_invalidate)
    selector_switch = selector.index("else if (message.action === 'catgirl_switched')")

    assert runtime_switch < runtime_invalidate < runtime_active_guard
    assert "var characterEpoch = 0;" in selector
    assert "selectionCharacterEpoch !== characterEpoch" in selector
    assert "loadCharacterEpoch !== characterEpoch" in selector
    assert "characterEpoch += 1;" in selector[selector_switch:]
    assert "state.characterId = '';" in selector[selector_switch:]
    assert "state.session = null;" in selector[selector_switch:]
    assert "loadStories(selectedStoryId, switchCharacterEpoch, reloadManualSelectionEpoch, ownGuard !== null)" in selector[selector_switch:]
    assert "manualSelectionEpochAtStart === undefined" in selector[selector_switch:]
    stories_start = selector.index("async function loadStories(")
    stories_response = selector.index("var result = await requestJson(api.stories + castQuery('?'));", stories_start)
    stories_guard = selector.index("storiesCharacterEpoch !== characterEpoch", stories_response)
    stories_publish = selector.index("state.stories = result.stories;", stories_guard)
    character_publish = selector.index("state.characterId = String(result.character_id || '');", stories_publish)

    assert stories_response < stories_guard < stories_publish < character_publish


def test_capsule_runtime_revalidates_conflict_refresh_ownership():
    """Revision-conflict refreshes must not overwrite newer startups with old Session snapshots."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")
    submit_start = runtime.index("async function submit(")
    conflict_start = runtime.index("result.reason === 'numeric_base_revision_mismatch'", submit_start)
    refresh = runtime.index("refreshed = await requestJson(", conflict_start)
    refresh_try = runtime.rindex("try {", conflict_start, refresh)
    refresh_catch = runtime.index("} catch (_)", refresh)
    refresh_error = runtime.index("state.errorMessage = t('theater.inputFailed'", refresh_catch)
    ownership_guard = runtime.index(
        "isCurrentLaunch(submittedLaunchEpoch, submittedStoryId, submittedSessionId)",
        refresh_error,
    )
    pending_guard = runtime.index("state.pendingTurn.id === submittedTurnId", ownership_guard)
    apply_snapshot = runtime.index("applySnapshot(refreshed);", pending_guard)

    assert "var submittedLaunchEpoch = launchEpoch;" in runtime[submit_start:conflict_start]
    assert refresh_try < refresh < refresh_catch < refresh_error < ownership_guard
    assert ownership_guard < pending_guard < apply_snapshot
    assert "chatHost.setOnTheaterSubmit(submitFromHost);" in runtime
    assert "void submit(text, 'freeform').catch" in runtime
    assert "void submit(text, source).catch" in runtime


def test_selector_binds_session_start_to_displayed_character():
    """Start and restart must carry the stable ID of the character displayed at confirmation."""  # noqa: DOCSTRING_CJK

    selector = _source("static/js/theater_selector.js")
    start = selector[
        selector.index("async function startSession("):
        selector.index("async function continueSession(")
    ]

    assert "!state.characterId" in start
    assert "var startCharacterId = state.characterId;" in start
    assert "character_id: startCharacterId" in start


def test_selector_clears_unknown_session_state_on_confirmed_session_adoption():
    """Successful start/continue/end confirmations must clear the unknown-session lock."""

    selector = _source("static/js/theater_selector.js")
    helper = selector[
        selector.index("function adoptConfirmedSession("):
        selector.index("// 玩家主动退出", selector.index("function adoptConfirmedSession("))
    ]
    start = selector[
        selector.index("async function startSession("):
        selector.index("async function continueSession(")
    ]
    continue_block = selector[
        selector.index("async function continueSession("):
        selector.index("async function endSession(")
    ]
    end = selector[
        selector.index("async function endSession("):
        selector.index("async function beginSession(")
    ]

    assert "state.session = session;" in helper
    assert "state.sessionStatusUnknown = false;" in helper
    assert start.count("adoptConfirmedSession(active.session);") == 1
    assert start.count("adoptConfirmedSession(result.session);") == 1
    assert continue_block.count("adoptConfirmedSession(result.session);") == 1
    assert end.count("adoptConfirmedSession(result.session);") == 1


def test_selector_shows_preparing_status_before_opening_request():
    selector = _source("static/js/theater_selector.js")
    start = selector[
        selector.index("async function startSession("):
        selector.index("async function continueSession(")
    ]
    assert "setStatus('theater.loading', '正在准备舞台...');" in start
    assert start.index("setStatus('theater.loading'") < start.index("await requestJson(api.start")


def test_selector_hands_owned_window_start_to_runtime_before_model_wait():
    selector = _source("static/js/theater_selector.js")
    start = selector[
        selector.index("async function startSession("):
        selector.index("async function continueSession(")
    ]
    bridge = selector[
        selector.index("async function startThroughRuntime("):
        selector.index("async function launchSnapshot(")
    ]

    assert "window.opener && !window.opener.closed" in start
    assert "action: 'theater:start-request'" in start
    assert "await startThroughRuntime" in start
    assert start.index("await startThroughRuntime") < start.index("await requestJson(api.start")
    assert "'theater:start-accepted', 'theater:start-ready'" in bridge
    assert "window.close();" in start


def test_selector_reads_saved_performance_through_archive_detail_api():
    """Script-selection pages may show full performances only through identity-validated detail APIs."""  # noqa: DOCSTRING_CJK

    selector = _source("static/js/theater_selector.js")

    assert "memoryArchive: '/api/theater-numeric/memory/archive'" in selector
    assert "view.dataset.theaterViewSession" in selector
    assert "async function viewMemoryArchive(summary)" in selector
    assert "api.memoryArchive" in selector
    assert "function formatMemoryArchive(archive)" in selector
    assert "function formatStoredPerformance(entry, attributeLegacy)" in selector
    assert "formatStoredPerformance(opening, false)" in selector
    assert "formatStoredPerformance(turn, true)" in selector
    assert "part.kind === 'action' || part.kind === 'dialogue'" in selector
    assert "singleAction: true" in selector
    assert "transcript: true" in selector


def test_capsule_runtime_reasserts_composer_visibility_without_overwriting_restore_state():
    """Keep the input area visible on every theater render, but capture exit-restoration state only once."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")
    start = runtime.index("function claimComposerVisibility(")
    end = runtime.index("function restoreComposerVisibility(", start)
    claim = runtime[start:end]

    assert "if (!state.active || !chatHost) return;" in claim
    assert "if (!state.composerVisibilityRestore)" in claim
    assert "state.composerVisibilityRestore ||" not in claim
    assert "chatHost.setComposerHidden(false)" in claim
    assert "chatHost.setGoodbyeComposerHidden(false, THEATER_COMPOSER_REASON)" in claim


def test_selector_preserves_newer_end_receipt_during_memory_prompt():
    """Completed old-receipt archival may clear only itself; process newer receipts after releasing the serial gate."""  # noqa: DOCSTRING_CJK

    selector = _source("static/js/theater_selector.js")
    prompt_start = selector.index("async function maybePromptMemory()")
    prompt_end = selector.index("async function loadStories(", prompt_start)
    prompt = selector[prompt_start:prompt_end]

    assert "if (state.pendingEnd !== receipt)" in prompt
    assert "if (state.pendingEnd === receipt) state.pendingEnd = null;" in prompt
    assert "state.pendingEnd && state.pendingEnd !== receipt" in prompt
    assert "maybePromptMemory().catch" in prompt
    modal_await = prompt.index("var remember = await showModal(")
    current_guard = prompt.index("if (state.pendingEnd !== receipt)", modal_await)
    archive_request = prompt.index("result = await requestJson(", current_guard)

    assert modal_await < current_guard < archive_request


def test_end_receipt_uses_single_transport_and_stable_deduplication():
    """Known script-selection pages receive the completion fact once; duplicate ready events cannot replace an in-progress receipt object."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")
    selector = _source("static/js/theater_selector.js")
    send_start = runtime.index("function sendPendingEnd(")
    send_end = runtime.index("async function confirmEnd(", send_start)
    send_block = runtime[send_start:send_end]
    handler_start = selector.index("message.action === 'theater:post-end'")
    dedupe = selector.index(
        "state.pendingEnd.end_receipt_id === message.end_receipt_id",
        handler_start,
    )
    publish = selector.index("state.pendingEnd = Object.assign({}, message, {", dedupe)
    publish_end = selector.index("});", publish)

    assert "if (postDirect(target, directMessage)) return;" in send_block
    assert "postMessage(content);" in send_block
    assert "postMessage(Object.assign" not in send_block
    assert dedupe < publish
    # 本体侧广播不带选角，页面必须自己补上这场演绎的角色，且只认通知自带的角色，
    # 不能退回页面当前选角，否则回执会被错认成别人的。
    assert (
        "character_id: String(message.character_id || "
        "(state.session && state.session.character_id) || '')"
    ) in selector[publish:publish_end]


def test_capsule_runtime_requires_chat_host_before_launch_ready():
    """Unmounted React capsules must not acknowledge successful startup or retain invisible running state."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")
    prepare_start = runtime.index("async function prepareLaunchSurface(")
    host_wait = runtime.index("var hostReady = await waitForHost();", prepare_start)
    host_guard = runtime.index("if (!hostReady)", host_wait)
    clear_runtime = runtime.index("clear('launch-host-unavailable');", host_guard)
    complete_start = runtime.index("async function completeLaunch(", clear_runtime)
    launch_ready = runtime.index("action: 'theater:launch-ready'", complete_start)

    assert host_wait < host_guard < clear_runtime < complete_start < launch_ready


def test_capsule_runtime_clears_pointer_restore_when_chat_host_is_unavailable():
    """Startup-pointer restoration may retain active state only once the React capsule is truly available."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")
    restore_start = runtime.index("async function restorePointer()")
    host_wait = runtime.index("var hostReady = await waitForHost();", restore_start)
    host_guard = runtime.index("if (!hostReady)", host_wait)
    clear_runtime = runtime.index("clear('pointer-host-unavailable');", host_guard)
    final_render = runtime.index("render();", clear_runtime)

    assert host_wait < host_guard < clear_runtime < final_render


def test_story_deletion_clears_matching_capsule_runtime():
    """Successful script deletion must release matching running state still displayed in the host."""  # noqa: DOCSTRING_CJK

    selector = _source("static/js/theater_selector.js")
    runtime = _source("static/app/app-theater-runtime.js")
    delete_start = selector.index("async function deleteStory()")
    delete_end = selector.index("async function toggleArchivePin(", delete_start)
    delete_block = selector[delete_start:delete_end]
    runtime_handler = runtime.index("message.action === 'theater:story-deleted'")

    assert "var deletedStoryId = state.storyId;" in delete_block
    assert "postMessage({ action: 'theater:story-deleted', story_id: deletedStoryId });" in delete_block
    assert "message.story_id === state.storyId" in runtime[runtime_handler:]
    assert "clear('story-deleted')" in runtime[runtime_handler:]


def test_capsule_runtime_stops_old_audio_before_every_launch():
    """Restarting even the same Session must stop old playback coroutines and speech first."""  # noqa: DOCSTRING_CJK

    runtime = _source("static/app/app-theater-runtime.js")
    prepare_start = runtime.index("async function prepareLaunchSurface(")
    switch_guard = runtime.index("if (state.active)", prepare_start)
    clear_audio = runtime.index("claimAudioPlayback();", switch_guard)
    loading = runtime.index(
        "state.phase = 'loading';",
        switch_guard,
    )

    assert switch_guard < clear_audio < loading


def test_capsule_runtime_confirms_end_without_clearing_on_cancel():
    runtime = _source("static/app/app-theater-runtime.js")
    geometry = _source("static/app/app-react-chat-window/geometry-and-messages.js")
    css = _source("static/css/index.css")
    compact_css = "".join(css.split())

    assert "typeof window.showConfirm === 'function'" in runtime
    assert "if (!confirmed || !isSameSession()) return false" in runtime
    assert "if (!ownsEnd()) return false" in runtime
    assert "cancelText: t('common.cancel', '取消')" in runtime
    assert "skin: 'theater'" in runtime
    assert "onResolve: function (confirmed)" in runtime
    assert "preparedSelector = openSelector()" in runtime
    assert "returnToSelector(receipt, 'user-ended', preparedSelector)" in runtime
    assert "restoreSelectorWindow(selectorTarget)" in runtime
    assert "t('theater.endConnectionFailed'" in runtime
    assert "t('theater.endStateFailed'" in runtime
    assert "return returnToSelector(state.pendingEnd, 'natural-ending-return')" in runtime
    # The legacy evidence-migration API is removed; completion actions submit lifecycle state only.
    assert "migrateEvidence" not in runtime
    assert "migrate-evidence" not in runtime
    natural_return = runtime.index("return returnToSelector(state.pendingEnd, 'natural-ending-return')")
    user_return = runtime.index("return returnToSelector(receipt, 'user-ended', preparedSelector)")
    assert natural_return < user_return
    assert "message.action === 'theater:external-end'" in runtime
    assert "modal-dialog-theater" in geometry
    assert ".modal-overlay.modal-overlay-theater{background:transparent!important" in compact_css
    # The theater skin keeps only what it exists for (no scrim on the transparent desktop window);
    # its colours and buttons follow the shared dialog rules in static/css/neko-ui.css.
    assert ".modal-dialog-theater:focus{outline:none" in compact_css
    assert ".modal-dialog-theater.modal-btn" not in compact_css
    assert compact_css.count("modal-dialog-theater") == 1
    assert "modal-dialog-theater" not in _source("static/css/dark-mode.css")


def test_theater_assets_are_scoped_to_selector_and_main_chat_hosts():
    selector = _source("templates/theater.html")
    index = expand_init_domains(_source("templates/index.html"))
    chat = expand_init_domains(_source("templates/chat.html"))
    transport_path = "/static/js/theater_transport.js"
    assert chat.count('data-init-domain="app-chat-adapter"') == 1

    assert "/static/js/theater_selector.js" in selector
    assert 'data-init-domain="app-theater-runtime"' not in selector
    assert 'data-init-domain="app-theater-runtime"' in index
    assert 'data-init-domain="app-theater-runtime"' in chat
    assert "/static/js/theater_selector.js" not in index
    assert "/static/js/theater_selector.js" not in chat
    # All three hosts must load the shared protocol first, preventing initialization exit from missing dependencies.
    assert selector.index(transport_path) < selector.index("/static/js/theater_selector.js")
    assert index.index(transport_path) < index.index('data-init-domain="app-theater-runtime"')
    assert chat.index(transport_path) < chat.index('data-init-domain="app-theater-runtime"')


def test_theater_transport_owns_shared_request_and_message_protocol():
    """Implement protocol numbers, CSRF retries, and request IDs once in the shared layer."""  # noqa: DOCSTRING_CJK

    transport = _source("static/js/theater_transport.js")
    selector = _source("static/js/theater_selector.js")
    runtime = _source("static/app/app-theater-runtime.js")

    assert "window.nekoTheaterTransport = Object.freeze" in transport
    assert "async function requestJson" in transport
    assert "async function mutationHeaders" in transport
    assert "function createMessage" in transport
    assert "TURN_TIMEOUT_MS = 660000" in transport
    assert "START_TIMEOUT_MS = 180000" in transport
    assert "path === '/api/theater-numeric/session/input'" in transport
    assert "path === '/api/theater-numeric/session/start'" in transport
    assert "function createId" not in selector
    assert "async function requestJson" not in selector
    assert "function createId" not in runtime
    assert "async function requestJson" not in runtime


def test_theater_settings_entry_and_configuration_routes_are_removed():
    assert 'theater-settings-btn' not in _source('templates/theater.html')
    assert '/theater/settings' not in _source('main_routers/pages_router.py')
    assert 'theater_settings' not in _source('main_routers/pages_router.py')
    assert '@router.get("/options")' not in _source('main_routers/numeric_theater_router.py')
    assert '@router.post("/options")' not in _source('main_routers/numeric_theater_router.py')


def test_theater_locales_remain_valid_and_aligned():
    locales = ("en", "es", "ja", "ko", "pt", "ru", "zh-CN", "zh-TW")
    theater_keys = []
    for locale in locales:
        payload = json.loads(_source(f"static/locales/{locale}.json"))
        theater = payload["theater"]
        theater_keys.append(set(theater))
        for key in (
            "selectorTitle",
            "continueSession",
            "startAgainConfirmTitle",
            "startAgainConfirmBody",
            "rememberPerformanceTitle",
            "memorySaving",
            "inputFailed",
            "endConnectionFailed",
            "endStateFailed",
            "performanceHistory",
            "viewPerformance",
            "performanceArchiveTitle",
            "performanceArchiveOpening",
            "performanceArchiveTurn",
            "performanceArchiveLoadFailed",
        ):
            assert theater[key]
    assert all(keys == theater_keys[0] for keys in theater_keys[1:])


def test_theater_entry_uses_independent_proactive_invites():
    popup_config = _source("static/avatar/avatar-ui-popup-config.js")
    pngtuber = _source("static/pngtuber-core.js")
    assert "proactiveTheaterInviteEnabled" in _source("static/app/app-settings.js")
    assert "theater_invite_enabled" in _source("static/app/app-proactive.js")
    for source in (popup_config, pngtuber):
        assert "url: '/theater'" not in source
        assert "url: '/theater-home'" not in source
        assert "url: '/theater-numeric'" not in source


@pytest.mark.parametrize("market", ["browse", "random", ""])
def test_market_connection_keeps_window_controls(market):
    html = Environment(autoescape=True).from_string(_source("templates/theater.html")).render(
        request=SimpleNamespace(query_params={"market": market}), static_asset_version="test",
    )
    assert 'class="theater-title-bar page-title-bar"' in html
    for control in ("pin", "minimize", "maximize", "close"):
        assert html.count(f'data-neko-window-control="{control}"') == 1
    assert 'data-theater-selector-app' not in html
    assert 'href="/theater"' in html


def test_selector_renders_only_without_market_parameter():
    html = Environment(autoescape=True).from_string(_source("templates/theater.html")).render(
        request=SimpleNamespace(query_params={}), static_asset_version="test",
    )
    assert "data-theater-selector-app" in html
    assert "theater-market-connection" not in html


_VOID_HTML_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
})


class _ElementAncestors(HTMLParser):
    """Collect each element's ancestor attributes to assert template nesting."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, dict[str, str | None]]] = []
        self.ancestors: dict[str, list[dict[str, str | None]]] = {}
        self.attributes: dict[str, dict[str, str | None]] = {}

    def _record(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        attributes = dict(attrs)
        node_id = attributes.get("id")
        if node_id:
            self.ancestors[node_id] = [dict(item) for _tag, item in self.stack]
            self.attributes[node_id] = attributes
        if tag in _VOID_HTML_TAGS:
            return False
        self.stack.append((tag, attributes))
        return True

    def handle_starttag(self, tag, attrs):
        self._record(tag, attrs)

    def handle_startendtag(self, tag, attrs):
        self._record(tag, attrs)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                return


def test_cast_controls_stay_outside_the_story_dependent_detail_panel():
    """With no story for the cast character, hiding the detail panel must not hide casting."""

    rendered = Environment(autoescape=True).from_string(_source("templates/theater.html")).render(
        request=SimpleNamespace(query_params={}), static_asset_version="test",
    )
    parser = _ElementAncestors()
    parser.feed(rendered)
    cast_ancestors = parser.ancestors["theater-cast-field"]
    ancestor_ids = [item.get("id") for item in cast_ancestors]
    ancestor_classes = {
        name
        for item in cast_ancestors
        for name in str(item.get("class") or "").split()
    }
    assert "theater-detail-content" not in ancestor_ids
    assert "theater-empty-state" not in ancestor_ids
    assert "theater-story-library" in ancestor_classes
    assert "theater-library-heading" in ancestor_classes
    assert "hidden" not in parser.attributes["theater-cast-field"]
    assert "hidden" in parser.attributes["theater-detail-content"]
    assert "hidden" not in parser.attributes["theater-cast-toggle"]
    assert "disabled" in parser.attributes["theater-cast-toggle"]
    assert "hidden" in parser.attributes["theater-cast-select"]
    assert "disabled" in parser.attributes["theater-cast-select"]
    assert "hidden" in parser.attributes["theater-cast-error"]
    assert "hidden" in parser.attributes["theater-cast-retry-btn"]
    for control_id in ("theater-cast-toggle", "theater-cast-select"):
        ancestors = parser.ancestors[control_id]
        assert "theater-cast-field" in [
            item.get("id") for item in ancestors
        ]
        # A hidden checkbox or wrapping label would leave both controls reachable in the tree yet invisible.
        assert all("hidden" not in item for item in ancestors), control_id


def test_inline_feedback_stays_outside_the_story_dependent_detail_panel():
    """With no story selected, import feedback must stay visible instead of hiding inside the detail panel."""

    rendered = Environment(autoescape=True).from_string(_source("templates/theater.html")).render(
        request=SimpleNamespace(query_params={}), static_asset_version="test",
    )
    parser = _ElementAncestors()
    parser.feed(rendered)
    feedback_ancestors = parser.ancestors["theater-inline-feedback"]
    ancestor_ids = [item.get("id") for item in feedback_ancestors]
    ancestor_classes = {
        name
        for item in feedback_ancestors
        for name in str(item.get("class") or "").split()
    }
    assert "theater-detail-content" not in ancestor_ids
    assert "theater-detail-placeholder" not in ancestor_ids
    assert "theater-empty-state" not in ancestor_ids
    assert "theater-story-detail" in ancestor_classes
    assert all("hidden" not in item for item in feedback_ancestors)
    assert "hidden" in parser.attributes["theater-inline-feedback"]
    assert "hidden" in parser.attributes["theater-detail-content"]


def test_selector_title_bar_has_shared_window_controls():
    """The selector is its own window; its title bar must keep the shared window buttons."""

    html = _source("templates/theater.html")
    selector_start = html.index("data-theater-selector-app")
    header = html[html.index("<header", selector_start):html.index("</header>", selector_start)]

    assert "/static/js/window_controls.js" in html
    assert "/static/css/window_controls.css" in html
    assert 'class="neko-window-controls' in header
    for control in ("pin", "minimize", "maximize", "close"):
        assert f'data-neko-window-control="{control}"' in header
    # Pin stays hidden until the desktop host reports it as available.
    assert 'data-neko-window-control="pin" hidden' in header

    css = _source("static/css/theater_selector.css")
    # The page-wide button min-height must not leak into the shared 30px controls.
    assert ".theater-window-controls .neko-window-control-btn{\nmin-height:0}" in css
    # An implicit min-content column would let a long status push the controls off-screen.
    shell = css[css.index(".theater-selector-shell{"):]
    assert "grid-template-columns:minmax(0,1fr);" in shell[:shell.index("}")]


_THEATER_FRONTEND_SOURCES = (
    "static/app/app-theater-runtime.js",
    "static/js/theater_selector.js",
    "static/js/theater_transport.js",
    "templates/theater.html",
)
_SUPPORTED_LOCALES = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


def _locale_has_key(node, key: str) -> bool:
    """Mirror i18next deepFind: a dotted key may address nested or flat dotted entries."""

    if not key:
        return True
    if not isinstance(node, dict):
        return False
    parts = key.split(".")
    for size in range(1, len(parts) + 1):
        head = ".".join(parts[:size])
        if head in node and _locale_has_key(node[head], ".".join(parts[size:])):
            return True
    return False


def test_every_theater_key_used_by_the_frontend_exists_in_every_locale():
    """A missing key renders as a raw token in every non-default UI language."""

    import re

    pattern = re.compile(r"""['"`](theater\.[A-Za-z0-9_.]*[A-Za-z0-9])['"`]""")
    used = set()
    for path in _THEATER_FRONTEND_SOURCES:
        used.update(pattern.findall(_source(path)))
    # Built dynamically as 'theater.tokenStage_' + stage.
    used.update(
        f"theater.tokenStage_{stage}"
        for stage in ("actor", "suggestions", "evaluator", "review", "dispute", "history_lookup")
    )
    assert "theater.performanceFailed" in used
    missing = {
        language: sorted(
            key for key in used
            if not _locale_has_key(
                json.loads(_source(f"static/locales/{language}.json")), key
            )
        )
        for language in _SUPPORTED_LOCALES
    }
    assert all(not keys for keys in missing.values()), missing


def test_actor_retry_keeps_the_real_actor_call_budget():
    """Removing the UI leaves the existing retry attempt budget intact."""

    import asyncio
    import re
    from types import SimpleNamespace

    from services.theater.numeric_v2_actor_output import NumericV2ActorOutputError
    from services.theater.numeric_v2_workflow import _generate_actor_turn_with_output_retry

    calls = []

    class AlwaysInvalidActor:
        async def generate_turn(self, **kwargs):
            calls.append(kwargs.get("retry_hint"))
            raise NumericV2ActorOutputError("numeric_v2_actor_output_invalid")

    async def run():
        try:
            await _generate_actor_turn_with_output_retry(
                AlwaysInvalidActor(),
                allow_output_retry=True,
                outcome=SimpleNamespace(ledger_event={"from_node_id": "a", "to_node_id": "a"}),
                session=SimpleNamespace(session_id="copy", revision=1),
            )
        except NumericV2ActorOutputError:
            pass

    asyncio.run(run())
    budget = str(len(calls))
    assert budget == "4"


def test_cast_retry_list_reload_defers_while_busy_and_guards_detail_commits():
    script = _source("static/js/theater_selector.js")
    retry = script[
        script.index("async function retryLoadCastOptions("):script.index("function castSaveOutcomeMatches(")
    ]
    # 名册重试成功后的重载会推进角色世代：结束时请求在途时必须先记为待办、等忙碌解除后再重载，
    # 否则结束响应与 theater:external-end 通知都会被丢弃。
    assert "if (state.busy) {" in retry
    assert "pendingCastRetryStoriesReload = {" in retry
    assert "manualSelectionEpoch: retryManualSelectionEpoch," in retry
    assert "await reloadStoriesForCharacter(retryManualSelectionEpoch, true, !reloadNeedsNewView);" in retry
    busy = script[script.index("function setBusy(busy, options) {"):script.index("function selectedStory() {")]
    assert "if (!busy && pendingCastRetryStoriesReload) {" in busy
    assert "pendingCastRetryStoriesReload = null;" in busy
    reload = script[
        script.index("async function reloadStoriesForCharacter("):script.index("async function retryStoryListLoad(")
    ]
    # 重载期间复用列表重试的提交保护，并让保护跟着重载推进后的世代。
    assert "storiesRetryOwner = ownGuard;" in reload
    assert "storiesRetryInFlight = true;" in reload
    assert "storiesRetryCharacterEpoch = switchCharacterEpoch;" in reload
    assert "storiesRetryInFlight = false;" in reload


def test_cast_retry_reload_binds_its_guard_and_keeps_the_confirmed_session():
    script = _source("static/js/theater_selector.js")
    retry = script[
        script.index("async function retryLoadCastOptions("):script.index("function castSaveOutcomeMatches(")
    ]
    # 只有绑定变了、视图已作废、或列表仍停在别的登台角色上时才作废旧视图；
    # 绑定未变、只是上次列表读取失败时按同一角色重读列表，保留已确认的会话与详情。
    assert (
        "var reloadNeedsNewView = outcome.bindingChanged || reloadForInvalidatedView "
        "|| storiesNeedReloadForConfirmedCharacter();" in retry
    )
    assert "if (reloadNeedsNewView || storiesReadFailed) {" in retry
    assert "keepSession: !reloadNeedsNewView" in retry
    reload = script[
        script.index("async function reloadStoriesForCharacter("):script.index("async function retryStoryListLoad(")
    ]
    assert (
        "async function reloadStoriesForCharacter(manualSelectionEpochAtStart, guardDetailCommit, keepSession) {"
        in reload
    )
    assert "var switchCharacterEpoch = keepSession === true ? characterEpoch : invalidateCharacterView();" in reload
    # 保护必须绑定到这次列表请求的世代：被更新列表取代的旧请求不再锁住开演/续演/结束与重试入口。
    assert (
        "await loadStories(selectedStoryId, switchCharacterEpoch, reloadManualSelectionEpoch, ownGuard !== null);"
        in reload
    )
    assert "storiesRetryListEpoch = null;" in reload


def test_cast_retry_deferred_reload_drains_the_pending_end_notice_after_it_lands():
    script = _source("static/js/theater_selector.js")
    busy = script[script.index("function setBusy(busy, options) {"):script.index("function selectedStory() {")]
    # 延后重载会作废角色视图并清掉 state.pendingEnd：两条待处理读取必须等它落地后再接续，
    # 否则结束通知会被这次作废静默吞掉。
    assert "pendingCastRetryReload.keepSession === true" in busy
    assert "}).then(function () {" in busy
    assert "drainDeferredSelections();" in busy
    assert busy.index("drainDeferredSelections();") > busy.index("reloadStoriesForCharacter(")
    drain = script[
        script.index("function drainDeferredSelections() {"):script.index("function setBusy(busy, options) {")
    ]
    # 接续前把通知按新世代放回，否则 selectPendingEnd 会因 state.pendingEnd 已被清空而直接早退。
    assert "if (!state.pendingEnd) state.pendingEnd = deferredEndReceipt;" in drain
    assert "selectPendingEnd(deferredEndReceipt);" in drain
    assert "pendingUnknownSessionSelection = null;" in drain
