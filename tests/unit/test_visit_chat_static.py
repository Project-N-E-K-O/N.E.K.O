# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Static contract of the visit chat surface (design §5 PR-12, §4.5, §3.6.6).

What the PR CI can check without a browser: the display socket wiring in
``app-websocket.js`` (bind first, every downlink type, every status code
spelled as the wire constant, the Blob branch untouched), the plain-text
rendering of visit lines on both layers (React schema + branch, the adapter,
the local bubble), the endpoints the chat surface and the persona panel call,
and the 8 locales.
"""

import json
import re
from pathlib import Path

import pytest

from tests.support.websocket_source_harness import read_websocket_source
from tests.support.shell_template import expand_init_domains

ROOT = Path(__file__).resolve().parents[2]
DESIGN = ROOT / "docs" / "design" / "visit-infrastructure.md"
CHAT = ROOT / "static" / "app" / "app-react-chat-window" / "visit-chat.js"
DISPLAY_RELAY = ROOT / "static" / "visit" / "display-relay.js"
CAT_SCENE = ROOT / "static" / "visit" / "cat-scene.js"
CAT_WORLD = ROOT / "static" / "visit" / "cat-world.js"
NATIVE_CAT_BRIDGE = ROOT / "static" / "visit" / "native-cat-bridge.js"
CAT_SCENE_CSS = ROOT / "static" / "css" / "visit-cat-scene.css"
CAT_WORLD_CSS = ROOT / "static" / "css" / "visit-cat-world.css"
CAT_RESOURCE_REGISTRY = ROOT / "static" / "avatar" / "avatar-ui-buttons" / "cat-resource-registry.js"
PERSONA = ROOT / "frontend/app-shell/src/foundation/visit-persona-panel.ts"
ADAPTER = ROOT / "static" / "app" / "app-chat-adapter.js"
SUBMIT = ROOT / "static" / "app" / "app-react-chat-window" / "message-bundle-actions-and-prompts.js"
SCHEMA = ROOT / "frontend" / "react-neko-chat" / "src" / "message-schema.ts"
BLOCK_VIEW = ROOT / "frontend" / "react-neko-chat" / "src" / "messages" / "MessageBlockView.tsx"
INDEX_CSS = ROOT / "static" / "css" / "index.css"
DIALOGS_CSS = ROOT / "static" / "css" / "visit-dialogs.css"
PERSONA_WINDOW_CSS = ROOT / "static" / "css" / "visit_persona_window.css"
PERSONA_TEMPLATE = ROOT / "templates" / "visit_persona.html"
TEMPLATES = (ROOT / "templates" / "index.html", ROOT / "templates" / "chat.html")
LOCALES = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


def _read(path: Path) -> str:
    from tests.static_app_parts import read_path_or_parts, read_visit_chat_sources

    return read_visit_chat_sources() if path == CHAT else read_path_or_parts(path)


def _function_body(source: str, name: str) -> str:
    """Body of ``function name(...) {...}`` (brace matched; good enough for these files)."""
    match = re.search(r"function\s+" + re.escape(name) + r"\s*\([^)]*\)(?:\s*:\s*[^{]+)?\s*\{", source)
    assert match, name
    depth, i = 1, match.end()
    while depth:
        ch = source[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    return source[match.end():i - 1]


def _design_section(title: str) -> str:
    text = _read(DESIGN)
    start = text.index(title)
    end = text.index("\n#### ", start + len(title))
    return text[start:end]


def _design_state_actions() -> set[str]:
    section = _design_section("#### visit_state_change")
    match = re.search(r"action:((?:'[a-z_]+'\|?)+)", section)
    assert match
    return set(re.findall(r"'([a-z_]+)'", match.group(1)))


def _design_status_codes() -> set[str]:
    section = _design_section("#### status（串门码）")
    match = re.search(r"code ∈ \{([^}]*)\}", section)
    assert match
    return {code.strip() for code in match.group(1).split(",")}


# ── display socket（app-websocket.js）────────────────────────────────


def test_onopen_sends_visit_bind_with_the_csrf_token():
    source = read_websocket_source()
    onopen = source[source.index("S.socket.onopen = function"):source.index("S.socket.onmessage = function")]
    assert "_sendVisitBind(_thisSocket)" in onopen
    bind = _function_body(source, "_sendVisitBind")
    assert "action: 'visit_bind'" in bind and "csrf_token: token" in bind
    assert "window.nekoDesktopRuntime" in bind and "desktop_run_id: desktopRunId" in bind
    # Token uses the same source as local HTTP mutation endpoints; nekoLocalMutationSecurity exposes only getMutationHeaders / refreshToken
    token = _function_body(source, "_visitCsrfToken")
    assert "security.getMutationHeaders()" in token and "security.refreshToken()" in token
    assert "getToken" not in token


def test_every_visit_downlink_type_is_dispatched():
    source = read_websocket_source()
    generic = source[source.index("// 串门帧（visit_*）统一再派发一份"):]
    generic = generic[:generic.index("Object.prototype.hasOwnProperty.call(handlers, response.type)")]
    assert "response.type.indexOf('visit_') === 0" in generic
    assert "new CustomEvent('neko-visit-frame', { detail: response })" in generic
    downlink = {"visit_line", "visit_line_delta", "visit_line_abort", "visit_typing",
                "visit_state_change", "visit_invite", "visit_debrief"}
    block = source[source.index("// 串门帧（§4.5 全部 visit_* 下行）"):]
    block = block[:block.index("} satisfies WsHandlers;")]
    found = set(re.findall(r"^        (visit_[a-z_]+): handleVisitFrame,", block, re.M))
    assert downlink <= found
    assert "nekoVisitChat.handleFrame(response)" in block
    # Cat scenes use the generic visit_* event and do not enter the dialogue state machine.
    assert "visit_cat_scene" not in block


def test_chat_surface_handles_every_state_change_action_of_the_design():
    body = _function_body(_read(CHAT), "onStateChange")
    cases = set(re.findall(r"case '([a-z_]+)':", body))
    assert cases == _design_state_actions()
    # invite_ready is the only path delivering invite codes to the host frontend
    assert "visit.inviteCode = frame.invite_code" in body


def test_status_toast_map_keys_are_exactly_the_design_codes():
    source = read_websocket_source()
    block = source[source.index("var VISIT_STATUS_TOAST_KEYS: Record<string, string> = {"):]
    block = block[:block.index("};")]
    keys = set(re.findall(r"^\s+([A-Za-z_]+):", block, re.M))
    assert keys == _design_status_codes()
    for value in re.findall(r":\s*'([^']+)'", block):
        assert value.startswith("visit.")


def test_blob_branch_is_untouched():
    source = read_websocket_source()
    pinned = (
        "            // Binary audio data\n"
        "            if (event.data instanceof Blob) {\n"
        "                if (window.DEBUG_AUDIO) {\n"
        "                    console.log(window.t('console.audioBinaryReceived'), event.data.size, "
        "window.t('console.audioBinaryBytes'));\n"
        "                }\n"
        "                if (typeof window.enqueueIncomingAudioBlob === 'function') {\n"
        "                    window.enqueueIncomingAudioBlob(event.data);\n"
        "                }\n"
        "                return;\n"
        "            }\n"
    )
    assert "\n".join(line[4:] for line in pinned.splitlines()) in source


def test_chat_window_skips_the_iframe_but_still_renders_lines():
    source = read_websocket_source()
    block = source[source.index("// 串门帧（§4.5 全部 visit_* 下行）"):]
    block = block[:block.index("} satisfies WsHandlers;")]
    bridge = block.index("nekoVisitParentBridge.onStateChange")
    guard = block.rfind("_isVisitChatFollowerWindow()", 0, bridge)
    assert guard != -1 and "!_isVisitChatFollowerWindow()" in block
    # Route dialogue to the chat surface regardless of window
    handle = block.index("nekoVisitChat.handleFrame(response)")
    assert "_isVisitChatFollowerWindow" not in block[block.index("if (window.nekoVisitChat"):handle]
    follower = _function_body(source, "_isVisitChatFollowerWindow")
    assert "__NEKO_MULTI_WINDOW__ === true" in follower and "chat(?:_full)?" in follower


def test_chat_window_relays_visit_lifecycle_to_the_pet_window():
    chat = _read(CHAT)
    state = _function_body(chat, "onStateChange")
    assert "window.nekoRelayVisitStateToDisplay(frame)" in state
    snapshot = _function_body(chat, "applyState")
    assert "relayStateSnapshotToDisplay(state, snapshotVisit)" in snapshot

    relay = _read(DISPLAY_RELAY)
    assert "new BroadcastChannel(CHANNEL_NAME)" in relay
    assert "neko_visit_display_v1" in relay
    assert "bridge.onStateChange(frame)" in relay
    # The transport bridge needs lifecycle metadata, not the host's invite code.
    assert "'action', 'side', 'visit_id'" in relay
    assert "frame.cat_scene === 2" in relay and "copy.cat_scene = 2" in relay
    for field in ("self_cat_asset", "peer_cat_asset"):
        assert f"'{field}'" in relay
    assert "value === 'dev_neko' || value === 'yui_neko'" in relay
    assert "invite_code" not in relay

    snapshot_relay = _function_body(chat, "relayStateSnapshotToDisplay")
    assert "state.cat_scene === 2" in snapshot_relay and "frame.cat_scene = 2" in snapshot_relay
    for field in ("self_cat_asset", "peer_cat_asset"):
        assert f"frame.{field} = state.{field}" in snapshot_relay
    assert "=== 'dev_neko'" in snapshot_relay and "=== 'yui_neko'" in snapshot_relay
    assert "state.cat_poses" in snapshot_relay
    assert "window.nekoRelayVisitCatPoseToDisplay" in snapshot_relay
    assert "phase: 'commit'" in snapshot_relay

    index = _read(ROOT / "templates" / "index.html")
    chat_template = expand_init_domains(_read(ROOT / "templates" / "chat.html"))
    assert index.index("/static/visit/parent-bridge.js") < index.index("/static/visit/display-relay.js")
    assert chat_template.index("/static/visit/display-relay.js") < chat_template.index(
        'data-init-domain="chat-host-features"'
    )


def test_cat_scene_relay_is_scoped_sanitized_and_bounded():
    relay = _read(DISPLAY_RELAY)
    safe = _function_body(relay, "safeCatFrame")
    assert "frame.type !== 'visit_cat_scene'" in safe
    assert "^[A-Za-z0-9_-]{22}$" in safe
    assert "frame.actor !== 'self' && frame.actor !== 'peer'" in safe
    for kind in ("greet", "play", "rest"):
        assert f"frame.kind !== '{kind}'" in safe
    assert "Number.isSafeInteger(frame.seq)" in safe and "frame.seq > 0xffffffff" in safe
    assert "Number.isSafeInteger(frame.seed)" in safe and "frame.seed > 0xffffffff" in safe
    assert "actor_side" not in safe
    assert "invite_code" not in safe

    remember = _function_body(relay, "rememberCatScene")
    key = _function_body(relay, "catSceneKey")
    assert "frame.visit_id" in key and "frame.actor" in key and "frame.seq" in key
    assert "CAT_SCENE_HISTORY_MAX = 256" in relay
    assert "catSceneOrder.length > CAT_SCENE_HISTORY_MAX" in remember

    on_frame = _function_body(relay, "onVisitFrame")
    assert "relayCatSceneToDisplay(sceneFrame)" in on_frame
    assert "dispatchCatScene(sceneFrame)" in on_frame
    dispatch = _function_body(relay, "dispatchCatScene")
    assert "new CustomEvent('neko-visit-cat-scene', { detail: frame })" in dispatch
    assert "visit_display_cat_scene" in relay
    assert "payload.catgirl !== sceneCatgirl" in relay
    # The relay copies a narrow contract rather than broadcasting the original object.
    post = _function_body(relay, "relayCatSceneToDisplay")
    assert "frame: normalized" in post and "frame: frame" not in post


def test_cat_pose_relay_is_semantic_sanitized_and_bounded():
    relay = _read(DISPLAY_RELAY)
    safe = _function_body(relay, "safeCatPoseFrame")
    assert "frame.type !== 'visit_cat_pose'" in safe
    assert "frame.actor !== 'self' && frame.actor !== 'peer'" in safe
    assert "frame.phase !== 'sample' && frame.phase !== 'commit'" in safe
    for field in ("motion_id", "sample_seq", "x_q16", "y_q16"):
        assert f"Number.isSafeInteger(frame.{field})" in safe
    for mode in ("idle", "walk", "drag", "airborne", "edge", "follow"):
        assert f"'{mode}'" in safe
    assert "CAT_POSE_SLOT_TIERS[frame.slot] !== frame.tier" in safe
    for forbidden in ("screen_x", "screen_y", "pixel_x", "pixel_y", "resource_url"):
        assert forbidden not in safe

    remember = _function_body(relay, "rememberCatPose")
    key = _function_body(relay, "catPoseKey")
    for field in ("visit_id", "actor", "phase", "motion_id", "sample_seq"):
        assert f"frame.{field}" in key
    assert "CAT_POSE_HISTORY_MAX = 512" in relay
    assert "catPoseOrder.length > CAT_POSE_HISTORY_MAX" in remember

    dispatch = _function_body(relay, "dispatchCatPose")
    assert "new CustomEvent('neko-visit-cat-pose', { detail: frame })" in dispatch
    assert "retainedCatPoses[frame.actor]" in dispatch
    assert "window.nekoVisitCatPoseSnapshots" in relay
    post = _function_body(relay, "relayCatPoseToDisplay")
    assert "safeCatPoseFrame(frame)" in post
    assert "frame: normalized" in post and "frame: frame" not in post
    assert "visit_display_cat_pose" in relay


def test_cat_world_relay_http_and_assets_form_one_bounded_pipeline():
    relay = _read(DISPLAY_RELAY)
    intent = _function_body(relay, "safeCatWorldIntentFrame")
    world = _function_body(relay, "safeCatWorldFrame")
    assert "frame.type !== 'visit_cat_world_intent'" in intent
    assert "frame.actor !== 'self' && frame.actor !== 'peer'" in intent
    for kind in ("yarn_spawn", "yarn_grab", "yarn_release", "question_tap", "pointer"):
        assert f"'{kind}'" in intent
    for field in ("intent_id", "x_q16", "y_q16"):
        assert f"Number.isSafeInteger(frame.{field})" in intent
    assert "frame.type !== 'visit_cat_world'" in world
    for field in (
        "world_seq", "yarn_x_q16", "yarn_y_q16", "yarn_vx_q12", "yarn_vy_q12",
        "question_x_q16", "question_y_q16", "collision_seq",
    ):
        assert f"Number.isSafeInteger(frame.{field})" in world
    assert "neko-visit-cat-world-intent" in relay
    assert "neko-visit-cat-world" in relay
    assert "visit_display_cat_world_intent" in relay
    assert "visit_display_cat_world" in relay
    assert "window.nekoVisitCatWorldSnapshot" in relay
    assert "window.nekoVisitCatWorldIntentSnapshots" in relay
    assert "CAT_WORLD_HISTORY_MAX = 512" in relay

    chat = _read(CHAT)
    for function_name, endpoint in (
        ("requestCatWorldIntent", "/api/visit/route/cat-world-intent"),
        ("requestCatWorldPointer", "/api/visit/route/cat-world-pointer"),
        ("requestCatWorldState", "/api/visit/route/cat-world-state"),
    ):
        body = _function_body(chat, function_name)
        assert endpoint in body
    snapshot = _function_body(chat, "relayStateSnapshotToDisplay")
    assert "state.cat_world" in snapshot
    assert "window.nekoRelayVisitCatWorldToDisplay" in snapshot
    assert "window.nekoVisitCatWorldApi = Object.freeze" in chat

    controller = _read(CAT_WORLD)
    assert "data-neko-visit-cat-input', 'object'" in controller
    assert "state.side !== 'host'" in controller
    assert "nekoVisitCatWorldApi" in controller
    assert "nekoVisitCatWorldSnapshot" in controller
    assert "nekoVisitCatPoseSnapshots" in controller
    assert "nekoVisitCatWorldIntentSnapshots" in controller
    assert "neko:visit-cat-scene-deactivated" in controller
    for forbidden in ("screen_x", "screen_y", "pixel_x", "resource_url"):
        assert forbidden not in controller
    scene = _read(CAT_SCENE)
    assert "addEventListener('neko:visit-cat-world-collision'" in scene
    assert "neko-visit-cat-collision" in scene and "neko-visit-cat-collision" in _read(CAT_SCENE_CSS)

    index = _read(ROOT / "templates" / "index.html")
    assert "/static/css/visit-cat-world.css" in index and CAT_WORLD_CSS.exists()
    assert index.index("/static/visit/cat-scene.js") < index.index("/static/visit/cat-world.js")


def test_cat_scene_visible_runner_is_loaded_after_chat_api_and_uses_group_resources():
    index = expand_init_domains(_read(ROOT / "templates" / "index.html"))
    assert "/static/css/visit-cat-scene.css" in index
    assert index.index("/static/visit/display-relay.js") < index.index(
        'data-init-domain="chat-host-features"'
    ) < index.index("/static/visit/native-cat-bridge.js") < index.index(
        "/static/visit/cat-scene.js"
    )

    relay = _read(DISPLAY_RELAY)
    dispatch = _function_body(relay, "dispatchDisplayState")
    assert "safeFrame(frame)" in dispatch
    assert "new CustomEvent('neko-visit-display-state', { detail: normalized })" in dispatch
    assert "window.nekoVisitDisplayStateSnapshot" in relay
    assert "retainedCatPhase || lastDisplayState" in relay

    registry = _read(CAT_RESOURCE_REGISTRY)
    assert re.search(
        r"function getAppearanceForGroup\(\s*groupId(?::\s*string)?,\s*slot(?::\s*string)?,\s*options\??(?::\s*Record<string,\s*any>)?,?\s*\)",
        registry,
    )
    read_slot = _function_body(registry, "readSlot")
    assert "Number.isSafeInteger(options.seed)" in read_slot
    assert "(options.seed >>> 0) % urls.length" in read_slot

    bridge = _read(NATIVE_CAT_BRIDGE)
    assert "global.NekoIdleCatVisitBridge = Object.freeze({ snapshot: snapshot })" in bridge
    snapshot = _function_body(bridge, "snapshot")
    for field in ("tier", "slot", "mode", "facing", "x_q16", "y_q16"):
        assert f"{field}:" in snapshot
    for forbidden in ("screenX", "screenY", "pixel_x", "pixel_y", "resource_url"):
        assert forbidden not in snapshot
    assert "addEventListener" not in bridge

    scene = _read(CAT_SCENE)
    for event_name in ("neko-visit-display-state", "neko-visit-cat-scene", "neko-visit-cat-pose"):
        assert f"addEventListener('{event_name}'" in scene
    assert "slots: { self: emptySlot('self'), peer: emptySlot('peer') }" in scene
    for kind in ("greet", "play", "rest"):
        assert f"{kind}: {{" in scene
    assert "getAppearanceForGroup(asset, slot, { seed: seed })" in scene
    assert "global.NekoIdleCatVisitBridge" in scene
    assert "requestCatPose" in scene
    assert "requestNativeCatEntry" in scene
    assert "positionSlot" not in scene and "moveSlot" not in scene
    assert "data-visit-cat-action'" not in scene
    assert "neko:visit-cat-geometry-changed" in scene
    assert "global.nekoVisitCatPoseSnapshots" in scene
    drain = _function_body(scene, "drainPoseQueue")
    assert drain.count("scene.pose.generation !== item.generation") == 3

    css = _read(CAT_SCENE_CSS)
    assert ".neko-visit-cat-world-layer" in css
    assert "--neko-visit-cat-x" in css and "--neko-visit-cat-y" in css
    assert "grid-template-columns: repeat(2" not in css
    assert ".neko-visit-cat-owner" in css
    assert '.neko-visit-cat-card[data-visit-cat-action-state="action.cat1.play_yarn"] {' in css
    assert "width: clamp(168px, 24.5vw, 213.5px)" in css
    assert "width: 175%" not in css
    assert "body.neko-visit-cat-scene-active [id$=\"-return-button-container\"]" not in css


def test_cat_scene_reuses_visit_http_and_guards_existing_model_return():
    chat = _read(CHAT)
    action = _function_body(chat, "requestCatAction")
    assert "'/api/visit/route/cat-action'" in action
    assert "visit_id: visitId" in action and "kind: kind" in action
    assert "t('visit.catScene.actionFailed', '动作传输失败，请重试')" in action
    end = _function_body(chat, "endCatVisitForModelReturn")
    assert "'/api/visit/route/end'" in end
    assert "reason: 'route_end'" in end and "lanlan_name: catgirl" in end
    assert "requestCatAction: requestCatAction" in chat
    pose = _function_body(chat, "requestCatPose")
    assert "'/api/visit/route/cat-pose'" in pose
    for field in ("motion_id", "sample_seq", "x_q16", "y_q16", "mode", "facing", "tier", "slot"):
        assert f"{field}: pose.{field}" in pose
    assert "actor" not in pose and "actor_side" not in pose
    assert "VISIT_CAT_POSE_STALE" in pose and "current_motion_id" in pose
    assert "requestCatPose: requestCatPose" in chat
    assert "endCatVisitForModelReturn: endCatVisitForModelReturn" in chat
    assert "t('visit.error.otherVisitActive', '已有其他串门，请先结束')" in chat
    assert "t('visit.socialHub.modeMismatch', '串门创建失败，请重试')" in chat
    reconcile = _function_body(chat, "confirmCatVisitEnded")
    assert "'/api/visit/state?catgirl='" in reconcile
    assert "result.body.active === false" in reconcile
    assert "activeVisitId !== visitId" in reconcile
    assert "stateFrameSeq !== seqAtRequest" in reconcile
    assert "applyState(result.body, false)" in reconcile
    assert "dispatchVisitStatus({ action: 'ended', visit_id: visitId })" in reconcile
    assert "confirmCatVisitEnded: confirmCatVisitEnded" in chat

    from tests.unit.avatar_ui_buttons_source import read_avatar_ui_button_part

    playground = read_avatar_ui_button_part("idle-playground.js")
    dispatch = _function_body(playground, "_dispatchNekoIdleReturnClickFromButton")
    guard_helper = _function_body(playground, "_guardNekoVisitCatReturn")
    guard = guard_helper.index("visitCatScene.guardModelReturn(commitReturn)")
    # The transition lives inside the deferred commit closure; the guard calls
    # that closure only after exit confirmation and a successful route end.
    assert "const commitReturn = () =>" in dispatch
    assert "window.playNekoModelCatTransition" in dispatch
    assert guard >= 0 and "_guardNekoVisitCatReturn(commitReturn)" in dispatch
    assert "return commitReturn();" in dispatch


# ── Plain-text dialogue (§3.6.6, two layers) ──────────────────────────────────────


def test_schema_declares_plain_text():
    schema = _read(SCHEMA)
    block = schema[schema.index("const textBlockSchema = z.object({"):]
    block = block[:block.index("});")]
    assert "plain_text: z.boolean().optional()" in block


def test_plain_text_branch_comes_before_smart_text_block():
    view = _read(BLOCK_VIEW)
    branch = view[view.index("if (block.type === 'text') {"):]
    plain = branch.index("if (block.plain_text)")
    smart = branch.index("<SmartTextBlock")
    assert plain < smart
    line = branch[plain:branch.index("\n", plain)]
    assert "SmartTextBlock" not in line and "{block.text}" in line


def test_adapter_and_local_bubble_mark_visit_lines_plain_text():
    adapter = _read(ADAPTER)
    render = _function_body(adapter, "renderVisitLine")
    assert "plain_text: true" in render
    role = _function_body(adapter, "visitLineRole")
    # Peers (visiting neko / the other household's human) always use role 'tool'
    assert "if (!speaker || speaker.self !== true) return 'tool';" in role
    assert set(re.findall(r"'(user|assistant|system|tool|[a-z]+)'", role)) <= {"tool", "user", "assistant", "human"}
    chat = _read(CHAT)
    assert "plain_text: true" in _function_body(chat, "localBubbleMessage")


def test_index_css_has_the_tool_rules():
    css = _read(INDEX_CSS)
    assert re.search(r"\.message-bubble-tool\s*\{", css)
    assert re.search(r"\.avatar-tool\s*\{", css)


# ── Loading and disabling capabilities ───────────────────────────────────────────────


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_both_templates_load_the_chat_surface_before_the_host_api(template):
    html = expand_init_domains(_read(template))
    chat = html.index('data-init-domain="chat-host-features"')
    persona = html.index('data-init-domain="visit-persona-panel"')
    host_api = html.index('data-init-domain="chat-host-api"')
    assert chat < persona < host_api


def test_chat_surface_has_no_raf_and_no_websocket():
    for path in (CHAT, PERSONA):
        source = _read(path)
        assert "requestAnimationFrame(" not in source
        assert "new WebSocket(" not in source


def test_composer_submit_goes_through_the_visit_gate_first():
    submit = _read(SUBMIT)
    gate = submit.index("I.isVisitChatActive()")
    assert gate < submit.index("I.state.onComposerSubmit(detail)")
    assert gate < submit.index("window.appButtons.sendTextPayload(detail.text")


# ── Confirmation dialogs contain no technical numbers; endpoint literals ─────────────────────────────────


def test_confirm_dialogs_show_no_technical_numbers():
    chat = _read(CHAT)
    for name in ("previewThenConfirm", "onInvite"):
        body = _function_body(chat, name).lower()
        for banned in ("usage", "token", "tts", "llm_"):
            assert banned not in body, (name, banned)
    for lang in LOCALES:
        visit = json.loads(_read(ROOT / "static" / "locales" / f"{lang}.json"))["visit"]
        for group in ("join", "invite"):
            for text in visit[group].values():
                low = text.lower()
                assert "token" not in low and "tts" not in low, (lang, group, text)


def test_details_calls_only_the_details_literal_and_passes_next_cursor_back():
    chat = _read(CHAT)
    url = _function_body(chat, "detailsUrl")
    assert "'/api/visit/details/' + encodeURIComponent(visitId) + '?catgirl='" in url
    assert "'&cursor=' + encodeURIComponent(cursor)" in url
    details = _function_body(chat, "openDetails")
    assert "data.next_cursor" in details and "loadPage(next)" in details
    assert "/api/visit/details/'" not in chat.replace("'/api/visit/details/' + encodeURIComponent", "")


def test_join_previews_first_and_never_joins_after_a_failed_preview():
    chat = _read(CHAT)
    preview = _function_body(chat, "previewThenConfirm")
    assert "'/api/visit/invites/' + encodeURIComponent(inviteCode) + '/preview'" in preview
    assert "/join" not in preview
    # The preview-failure branch returns first without opening a dialog
    fail = preview.index("if (preview.status !== 200")
    assert preview.index("return null;", fail) < preview.index("openDialog(")
    join = _function_body(chat, "joinWithCode")
    assert join.index("previewThenConfirm(inviteCode, catgirl)") < join.index("'/join'")
    assert "if (!data) return null;" in join


def test_all_visit_entry_requests_carry_the_page_cat_asset():
    chat = _read(CHAT)
    asset = _function_body(chat, "readCatAsset")
    assert "window.NekoCatResourceRegistry" in asset
    assert "registry.selectedAppearanceGroupId" in asset
    assert "selected === 'yui_neko' ? 'yui_neko' : 'dev_neko'" in asset

    start = _function_body(chat, "startInvite")
    coded = _function_body(chat, "joinWithCode")
    direct = _function_body(chat, "joinDirect")
    assert "cat_asset: readCatAsset()" in start
    assert "cat_asset: readCatAsset()" in coded
    assert "cat_asset: readCatAsset()" in direct


def test_invite_recovers_an_existing_room_before_creating_and_polls_after_creation():
    chat = _read(CHAT)
    url = _function_body(chat, "currentHostRoomUrl")
    assert "'/api/visit/rooms/current?catgirl=' + encodeURIComponent(catgirl)" in url
    start = _function_body(chat, "startInvite")
    assert start.index("currentHostRoomUrl(catgirl)") < start.index("'/api/visit/rooms'")
    assert "current.status !== 404" in start
    assert "scheduleInviteRecovery(catgirl" in start
    recovery = _function_body(chat, "scheduleInviteRecovery")
    assert "api('GET', currentHostRoomUrl(catgirl))" in recovery


def test_invite_creation_fails_immediately_when_start_does_not_succeed():
    chat = _read(CHAT)
    start = _function_body(chat, "startInvite")
    switched = "return { ok: false, error: t('visit.error.characterSwitched'"
    assert switched in start
    for function_name in ("createInviteCode", "createDirectInvitation"):
        body = _function_body(chat, function_name)
        assert "if (!started || started.ok !== true)" in body


def test_persona_409_opens_the_panel_before_any_retry():
    body = _function_body(_read(CHAT), "withPersonaRetry")
    first = body.index("await request()")
    gate = body.index("VISIT_PERSONA_UNREVIEWED")
    panel = body.index("window.openVisitPersonaPreview(")
    retry = body.index("await request()", first + 1)
    assert first < gate < panel < retry
    assert "if (confirmed !== true) return result;" in body[panel:retry]


def test_route_end_body_matches_the_design():
    body = _function_body(_read(CHAT), "endRoute")
    assert "'/api/visit/route/end'" in body
    assert "lanlan_name: currentCatgirl(), visit_id: visitId, reason: reason" in body


def test_debrief_choice_posts_the_button_payload_and_the_page_name():
    chat = _read(CHAT)
    body = _function_body(chat, "postDebriefChoice")
    assert "Object.assign({}, payload, { lanlan_name: currentCatgirl() })" in body
    assert "'/api/visit/debrief/choice'" in body
    blocks = _function_body(chat, "handleChatBlocks")
    assert "action: 'visit_debrief_chip_ack'" in blocks


def test_persona_panel_endpoints_and_review_flag():
    panel = _read(PERSONA)
    urls = set(re.findall(r"'(/api/visit/[^'?]*)", panel))
    assert urls == {"/api/visit/persona", "/api/visit/persona/regenerate"}
    assert "getMutationHeaders" in panel
    assert re.search(r"var body(?:: \w+)? = \{ reviewed: true \};", _function_body(panel, "save"))
    assert "window.openVisitPersonaPreview = function" in panel


def test_no_visit_url_has_a_trailing_slash_before_the_query():
    for path in (CHAT, PERSONA):
        for url in re.findall(r"'(/api/visit/[^']*)'", _read(path)):
            assert not url.endswith("/") or url in (
                "/api/visit/details/", "/api/visit/rooms/", "/api/visit/invites/", "/api/visit/direct/"
            ), url


# ── Eight languages ─────────────────────────────────────────────────────────


def _flatten(prefix: str, node) -> set[str]:
    if not isinstance(node, dict):
        return {prefix}
    keys = set()
    for key, value in node.items():
        keys |= _flatten(f"{prefix}.{key}" if prefix else key, value)
    return keys


def _locale(lang: str) -> dict:
    return json.loads(_read(ROOT / "static" / "locales" / f"{lang}.json"))


def test_visit_keys_match_across_the_eight_locales():
    sets = {lang: _flatten("visit", _locale(lang)["visit"]) for lang in LOCALES}
    reference = sets["zh-CN"]
    for lang, keys in sets.items():
        assert keys == reference, (lang, sorted(keys ^ reference))
    for lang in LOCALES:
        assert _locale(lang)["chat"]["visitBarAriaLabel"]


def test_every_key_the_chat_surface_uses_exists_in_every_locale():
    used = set()
    for path in (CHAT, PERSONA):
        used |= set(re.findall(r"\bt\('((?:visit|chat)\.[A-Za-z0-9_.]+[A-Za-z0-9_])'", _read(path)))
    ws = read_websocket_source()
    block = ws[ws.index("var VISIT_STATUS_TOAST_KEYS: Record<string, string> = {"):]
    used |= set(re.findall(r":\s*'(visit\.[^']+)'", block[:block.index("};")]))
    for lang in LOCALES:
        flat = _flatten("", _locale(lang))
        missing = sorted(key for key in used if key not in flat)
        assert not missing, (lang, missing)


def test_no_dehumanizing_address_in_visit_copy():
    banned = ("主人", "ご主人", "주인", "хозяин", "master")
    for lang in LOCALES:
        locale = _locale(lang)
        for key in _flatten("visit", locale["visit"]):
            node = locale
            for part in key.split("."):
                node = node[part]
            low = str(node).lower()
            for word in banned:
                assert word.lower() not in low, (lang, key, node)


def test_persona_panel_warns_about_a_stale_private_section_list():
    panel = _read(PERSONA)
    assert "data.sections_outdated === true" in _function_body(panel, "renderPrivate")


def test_persona_panel_escape_and_failed_first_generation():
    panel = _read(PERSONA)
    assert "document.addEventListener('keydown', onKeydown, true)" in panel
    assert "document.removeEventListener('keydown', onKeydown, true)" in panel
    load = _function_body(panel, "load")
    assert "started.status !== 202 && codeOf(started) !== 'persona_generating'" in load


def test_refused_bind_refreshes_the_token_and_retries_once_per_socket():
    source = read_websocket_source()
    status = _function_body(source, "_showVisitStatus")
    # Recognize only rejection of bind itself (backend reason:bind_refused), and retry using the connection that received this status
    assert "code === 'VISIT_E_UNAUTHORIZED' && details && details.reason === 'bind_refused'" in status
    assert "_retryVisitBindAfterRefusal(socket || S.socket)" in status
    assert "_showVisitStatus(statusCode, statusDetails || {}, _thisSocket);" in source
    retry = _function_body(source, "_retryVisitBindAfterRefusal")
    assert "_visitBindRefreshed.has(socket)" in retry and "_sendVisitBind(socket, true)" in retry
    assert "forceRefresh === true || attempt > 0" in _function_body(source, "_sendVisitBind")


def test_visit_line_render_carries_the_lamport_sort_key():
    # Pass visit-chat's (lp, side_rank) sorting key to the host with each message, or dialogue still sorts by arrival order
    render = _function_body(_read(ADAPTER), "renderVisitLine")
    assert "patch.sortKey = spec.sortKey" in render
    assert "sortKey: entry.rendered ? undefined : lineSortKey(entry)" in _function_body(_read(CHAT), "renderLine")


def test_galgame_choices_are_hidden_while_the_visit_owns_the_composer():
    # GalGame choices are generated for normal chat; clicking during visit ownership sends them to the guest as visit dialogue
    props = _function_body(_read(ROOT / "static" / "app" / "app-react-chat-window" / "geometry-and-messages.js"), "buildRenderProps")
    assert "var visitOwnsComposer = typeof I.isVisitChatActive === 'function' && I.isVisitChatActive();" in props
    assert "galgameOptions: !visitOwnsComposer &&" in props
    assert "galgameOptionsLoading: !visitOwnsComposer &&" in props


def test_refused_ordinary_submission_is_closed_by_request_id():
    buttons = _read(ROOT / "static" / "app" / "app-buttons.js")
    assert "rememberSentTextSubmission(requestId, reactOptimisticMessageAppended !== null ? reactOptimisticMessageId : '', !isVisitLine, startedTextSessionHere);" in buttons
    body = _function_body(buttons, "markTextSubmissionRefused")
    assert "updateMessage(record.messageId, { status: 'failed' })" in body
    assert "window._lastSubmittedRequestId === id" in body and "S.pendingTextTurnSubmitAt = 0;" in body
    # Identify in-flight replies by the sentence that started the turn, not _lastSubmittedRequestId (avatar drops do not write it)
    assert "if (lastTurnRequestId === id) {" in body


def test_choice_prompts_are_hidden_while_the_visit_owns_the_composer():
    # Both rendering and hit areas fetch choices through getRevealedChoicePrompt, which returns null while visits own the input
    reveal = _function_body(_read(SUBMIT), "getRevealedChoicePrompt")
    assert "if (typeof I.isVisitChatActive === 'function' && I.isVisitChatActive()) return null;" in reveal


def test_persona_panel_refreshes_compact_hit_geometry_on_open_and_close():
    source = _read(PERSONA)
    assert source.count("refreshCompactGeometry();") >= 2
    assert "new CustomEvent('neko:compact-interaction-geometry-refresh')" in source


def test_persona_panel_refreshes_compact_hit_geometry_after_async_content_changes():
    source = _read(PERSONA)
    for name in ("setNotice", "setButtons", "renderPrivate"):
        assert "refreshCompactGeometry();" in _function_body(source, name), name


def test_visit_dialog_owns_compact_input_until_it_closes():
    source = _read(CHAT)
    body = _function_body(source, "openDialog")
    assert "var releaseInteractive = acquireForceInteractiveLease();" in body
    close = body[body.index("close: function (value)"):body.index("setLines: function (lines)")]
    assert "releaseInteractive();" in close
    lease = _function_body(source, "acquireForceInteractiveLease").replace("state!.", "state.")
    assert "window.__nekoAcquireForceInteractiveLease" in lease
    assert "window.__nekoForceInteractiveLeaseState" in lease
    assert "state.count += 1;" in lease and "state.count = Math.max(0, state.count - 1);" in lease
    assert "if (state.count === 0)" in lease

    css = _read(DIALOGS_CSS)
    for template in TEMPLATES:
        assert "/static/css/visit-dialogs.css?v=" in _read(template), template.name
    overlay = re.search(r"\.visit-dialog-overlay\s*\{([^}]*)\}", css, re.S)
    dialog = re.search(r"\.visit-dialog\s*\{([^}]*)\}", css, re.S)
    assert overlay and "background: transparent" in overlay.group(1)
    assert overlay and "pointer-events: none" in overlay.group(1)
    assert dialog and "pointer-events: auto" in dialog.group(1)
    assert dialog and "-webkit-app-region: no-drag" in dialog.group(1)


def test_persona_panel_keeps_actions_outside_its_scrollable_body():
    source = _read(PERSONA)
    assert "? 'visit-persona-content'" in source
    assert "? 'visit-persona-actions'" in source
    assert "? 'visit-persona-editor'" in source
    assert "var header = el('div', 'modal-header');" in source
    assert "btnClass = 'visit-persona-action';" in source
    assert "body.appendChild(privateBox);" in source
    assert source.index("dialog.appendChild(body);") < source.index("dialog.appendChild(actions);")

    css = _read(PERSONA_WINDOW_CSS)
    root = re.search(r"#visit-persona-window-root\s*\{([^}]*)\}", css, re.S)
    actions = re.search(r"\.visit-persona-actions\s*\{([^}]*)\}", css, re.S)
    assert root and "overflow-y: auto" in root.group(1)
    assert "#visit-persona-window-root::-webkit-scrollbar" in css
    assert "width: 8px" in css and "var(--nk-line-strong)" in css
    assert actions and "flex: 0 0 auto" in actions.group(1)
    assert actions and "position: sticky" in actions.group(1) and "bottom: 0" in actions.group(1)


def test_persona_hides_private_card_sections_in_both_modes_and_standalone_close():
    source = _read(PERSONA)
    assert "return standalone ? [] : [closeButton()];" in _function_body(source, "passiveButtons")
    private = _function_body(source, "renderPrivate")
    assert "data.private_sections" not in private
    assert "visit-persona-private-list" not in private
    assert "data.sections_outdated === true" in private
    assert "data.scan_complete === false" in private


def test_persona_panel_owns_compact_input_and_has_no_dim_backdrop():
    source = _read(PERSONA)
    assert "modal-overlay visit-persona-overlay" in source
    assert "modal-dialog visit-persona" in source
    assert "modal-input visit-persona-text" in source
    assert "modal-btn-primary" in source and "modal-btn-secondary" in source
    assert "standalone ? function () {} : acquireForceInteractiveLease();" in source
    assert "if (!standalone)" in source
    assert "releaseInteractive();" in _function_body(source, "close")
    lease = _function_body(source, "acquireForceInteractiveLease")
    assert "window.__nekoAcquireForceInteractiveLease" in lease
    assert "window.__nekoForceInteractiveLeaseState" in lease

    css = _read(DIALOGS_CSS)
    overlay = re.search(r"\.modal-overlay\.visit-persona-overlay\s*\{([^}]*)\}", css, re.S)
    dialog = re.search(r"\.visit-persona-overlay \.visit-persona\s*\{([^}]*)\}", css, re.S)
    assert overlay and "background: transparent" in overlay.group(1)
    assert overlay and "pointer-events: none" in overlay.group(1)
    assert dialog and "pointer-events: auto" in dialog.group(1)


def test_visit_lines_do_not_toast_text_chatting():
    buttons = _read(ROOT / "static" / "app" / "app-buttons.js")
    assert """                    if (!isVisitLine) {
                        window.showStatusToast(window.t ? window.t('app.textChattingShort')""" in buttons


def test_persona_panel_is_reused_only_for_the_same_character():
    # Another window switched characters: confirmation in the old character's panel must not admit a visit for the new character
    source = _read(PERSONA)
    assert "if (openPanel.catgirl === catgirl) return openPanel.result;" in source
    assert "openPanel.close(false);" in source
    assert "close: close" in source


def test_persona_panel_displays_the_real_character_name_instead_of_the_placeholder():
    source = _read(PERSONA)
    render = _function_body(source, "renderPersonaText")
    assert "value.split('{LANLAN_NAME}').join(catgirl)" in render
    assert "loadedText = renderPersonaText(data.text, catgirl);" in source


def test_persona_preview_opens_as_a_standalone_neko_tool_window():
    source = _read(PERSONA)
    template = _read(PERSONA_TEMPLATE)
    css = _read(PERSONA_WINDOW_CSS)
    assert "window.open('/visit_persona?' + params.toString()" in source
    assert "window.buildCenteredPopupFeatures(820, 720)" in source
    assert "type: 'neko:visit-persona-result'" in source
    assert "window.__NEKO_VISIT_PERSONA_STANDALONE__ === true" in source
    assert "return openStandaloneVisitPersonaPreview(catgirl, options);" in source
    assert "visit-persona-page-surface" in source
    assert "data-compact-geometry-owner" in source and "if (!standalone)" in source
    assert "/static/common_dialogs.js" not in template
    assert "/static/css/index.css" not in template
    assert "modal-overlay" not in css and "modal-dialog" not in css
    assert "-webkit-app-region: no-drag !important" in css


def test_refused_ordinary_submission_releases_an_ack_only_text_session():
    # A normal submission also requests session startup, while visits return only ack; undo 'text session started' on rejection
    buttons = _read(ROOT / "static" / "app" / "app-buttons.js")
    assert "startedTextSessionHere = true;" in buttons
    assert "!isVisitLine, startedTextSessionHere);" in buttons
    body = _function_body(buttons, "markTextSubmissionRefused")
    assert "if (record.startedSession && lastSessionStartRequestId === id && S.isTextSessionActive === true) {" in body
    # Do not undo if a later sentence now owns the current session
    assert "if (startedSession === true) lastSessionStartRequestId = String(requestId);" in buttons
    assert "S.isTextSessionActive = false;" in body


def test_visit_lines_send_their_visit_id_on_the_wire():
    buttons = _read(ROOT / "static" / "app" / "app-buttons.js")
    assert "if (isVisitLine && typeof options.visitId === 'string' && options.visitId) {" in buttons
    assert "textMessage.visit_id = options.visitId;" in buttons


def test_persona_panel_exposes_a_close_hook_for_character_switches():
    source = _read(PERSONA)
    assert "window.closeVisitPersonaPreview = function closeVisitPersonaPreview()" in source
    assert "openPanel.close(false)" in _function_body(source, "closeVisitPersonaPreview")
