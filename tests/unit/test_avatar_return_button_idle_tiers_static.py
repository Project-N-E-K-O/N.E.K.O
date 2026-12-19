import json
import shutil
import subprocess
from pathlib import Path

import re
_TS_ANY_PARAM_RE = re.compile(r"(\b[A-Za-z_$][\w$]*)\??:\s*any\b")
def _normalize_contract_ts(source: str) -> str:
    return _TS_ANY_PARAM_RE.sub(r"\1", source)


import pytest
from PIL import Image

from main_routers import pages_router
from tests.node_harness import run_node_script
from tests.static_app_parts import read_js_parts, read_path_or_parts
from tests.unit.avatar_ui_buttons_source import read_avatar_ui_buttons_source


PROJECT_ROOT = Path(__file__).resolve().parents[2]
AVATAR_UI_BUTTONS_DIR = PROJECT_ROOT / "static" / "avatar" / "avatar-ui-buttons"
IDLE_ASSETS_AND_QUESTION_PATH = AVATAR_UI_BUTTONS_DIR / "idle-assets-and-question.js"
PLAYGROUND_YARN_ASSET_PATH = (
    PROJECT_ROOT / "static" / "assets" / "neko-idle" / "chat-minimized-yarn-ball-playground.png"
)


def _read_avatar_ui_buttons_source() -> str:
    return read_avatar_ui_buttons_source()


def _run_node_harness(script: str) -> subprocess.CompletedProcess[str]:
    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("node not found")
    return run_node_script(
        node_path,
        script,
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


def test_cat1_playground_yarn_asset_is_centered_square_rgba():
    with Image.open(PLAYGROUND_YARN_ASSET_PATH) as asset:
        rgba = asset.convert("RGBA")
        assert rgba.size == (512, 512)
        # 看得见的球是 512 画布四边各内缩 62 的那个圆（物理和桌面 Pet 都按它算）。新画的球比宽略高一点（约 3%），
        # 左右边比 62 往里几像素；上下贴着 62 / 450，并且居中
        left, top, right, bottom = rgba.getchannel("A").point(lambda v: 255 if v > 128 else 0).getbbox()
        assert abs(top - 62) <= 1 and abs(bottom - 450) <= 1
        assert 62 <= left <= 68 and 444 <= right <= 450
        assert abs((left + right) - 512) <= 2 and abs((top + bottom) - 512) <= 2


APP_UI_PATH = PROJECT_ROOT / "static" / "app" / "app-ui"
APP_INTERPAGE_PATH = PROJECT_ROOT / "static" / "app" / "app-interpage"
APP_REACT_CHAT_WINDOW_PATH = PROJECT_ROOT / "static" / "app" / "app-react-chat-window"
COMMON_UI_HUD_PATH = PROJECT_ROOT / "static" / "common-ui-hud.js"
LIVE2D_UI_BUTTONS_PATH = PROJECT_ROOT / "static" / "live2d" / "live2d-ui-buttons.js"
VRM_UI_BUTTONS_PATH = PROJECT_ROOT / "static" / "vrm" / "vrm-ui-buttons.js"
MMD_UI_BUTTONS_PATH = PROJECT_ROOT / "static" / "mmd" / "mmd-ui-buttons.js"
LIVE2D_CORE_PATH = PROJECT_ROOT / "static" / "live2d" / "live2d-core.js"
LIVE2D_INTERACTION_PATH = PROJECT_ROOT / "static" / "live2d" / "live2d-interaction.js"
INDEX_CSS_PATH = PROJECT_ROOT / "static" / "css" / "index.css"
CAT1_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "idle" / "cat-idle-cat1.webp"
CAT1_CLICK_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "click" / "cat-idle-cat1-click.webp"
CAT2_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "idle" / "cat-idle-cat2.webp"
CAT2_CLICK_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "click" / "cat-idle-cat2-click.webp"
CAT3_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "idle" / "cat-idle-cat3.webp"
CAT3_CLICK_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "click" / "cat-idle-cat3-click.webp"
CAT1_VOICE_CLICK_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "voice" / "dev_neko" / "interaction" / "cat1-voice-click.mp3"
CAT1_VOICE1_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "voice" / "dev_neko" / "ambient" / "cat1-voice1.mp3"
CAT1_VOICE2_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "voice" / "dev_neko" / "ambient" / "cat1-voice2.mp3"
CAT1_VOICE3_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "voice" / "dev_neko" / "ambient" / "cat1-voice3.mp3"
CAT2_SLEEP_SOUND_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "voice" / "dev_neko" / "sleep" / "cat2-sleep1.mp3"
CAT2_SLEEP_SOUND2_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "voice" / "dev_neko" / "sleep" / "cat2-sleep2.mp3"
CAT3_SLEEP_SOUND_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "voice" / "dev_neko" / "sleep" / "cat3-sleep1.mp3"
CAT3_SLEEP_SOUND2_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "voice" / "dev_neko" / "sleep" / "cat3-sleep2.mp3"
CAT1_WALK_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "movement" / "cat-idle-cat4-1.gif"
CAT1_STRETCH_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "movement" / "cat-idle-cat4-2.gif"
CAT1_INTERACTIVE_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "movement" / "cat-idle-cat4-3.gif"
CAT1_DRAG_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "drag" / "cat-idle-cat-move-1.webp"
CAT2_DRAG_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "drag" / "cat-idle-cat-move-2.webp"
CAT3_DRAG_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "drag" / "cat-idle-cat-move-3.webp"
CAT4_DRAG_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "drag" / "cat-idle-cat-move-4.webp"
CAT1_RAPID_DRAG_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "appearance" / "dev_neko" / "drag" / "cat-idle-cat-move-5.webp"
CAT1_RAPID_DRAG_SOUND_PATH = PROJECT_ROOT / "static" / "assets" / "cat-resources" / "voice" / "dev_neko" / "interaction" / "cat1-voice-funny.mp3"
CAT1_QUESTION_MARK_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "neko-idle" / "cat1-question-mark.png"
CAT_MODEL_CHANGE_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "neko-idle" / "cat_model_change.gif"
THOUGHT_BUBBLE_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "neko-idle" / "thought-items" / "cloud-thought-bubble.gif"
THOUGHT_BUBBLE_POP_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "neko-idle" / "thought-items" / "cloud-thought-bubble-pop.gif"
SLEEPING_THOUGHT_BUBBLE_ASSET_PATH = PROJECT_ROOT / "static" / "assets" / "neko-idle" / "thought-items" / "sleeping-zzz.gif"
THOUGHT_BUBBLE_ITEM_ASSET_PATHS = (
    PROJECT_ROOT / "static" / "assets" / "neko-idle" / "thought-items" / "catnip-pouch.png",
    PROJECT_ROOT / "static" / "assets" / "neko-idle" / "thought-items" / "fish-cookie.png",
    PROJECT_ROOT / "static" / "assets" / "neko-idle" / "thought-items" / "toy-mouse.png",
)


def _source_slice_between(source, start_marker, end_marker, block_name):
    start = source.find(start_marker)
    assert start != -1, f"{block_name} start marker not found: {start_marker}"
    end = source.find(end_marker, start + len(start_marker))
    assert end != -1, f"{block_name} end marker not found after start: {end_marker}"
    assert start < end, f"{block_name} start marker must precede end marker"
    return source[start:end]


def _assert_source_contains(block, expected, block_name):
    assert expected in block, f"{block_name} missing expected source: {expected}"


def _assert_source_order(block, block_name, *expected_markers):
    positions = []
    for marker in expected_markers:
        position = block.find(marker)
        assert position != -1, f"{block_name} missing expected source: {marker}"
        positions.append(position)
    assert positions == sorted(positions), f"{block_name} expected order: {' -> '.join(expected_markers)}"


def test_return_button_idle_tier_assets_are_mapped_in_source():
    source = _read_avatar_ui_buttons_source()
    app_ui_source = read_js_parts(APP_UI_PATH)

    # Non-click states
    assert "/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat1.webp" in source
    assert "/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat2.webp" in source
    assert "/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat3.webp" in source
    assert "/static/assets/cat-resources/appearance/dev_neko/movement/cat-idle-cat4-1.gif" in source
    assert "/static/assets/cat-resources/appearance/dev_neko/movement/cat-idle-cat4-2.gif" in source
    assert '_NEKO_IDLE_TIER_CAT1' in source
    assert '_NEKO_IDLE_TIER_CAT2' in source
    assert '_NEKO_IDLE_TIER_CAT3' in source

    # Click states
    assert "/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat1-click.webp" in source
    assert "/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat2-click.webp" in source
    assert "/static/assets/cat-resources/appearance/dev_neko/click/cat-idle-cat3-click.webp" in source
    assert "/static/assets/cat-resources/voice/dev_neko/interaction/cat1-voice-click.mp3" in source
    assert "/static/assets/cat-resources/voice/dev_neko/ambient/cat1-voice1.mp3" in source
    assert "/static/assets/cat-resources/voice/dev_neko/ambient/cat1-voice2.mp3" in source
    assert "/static/assets/cat-resources/voice/dev_neko/ambient/cat1-voice3.mp3" in source
    assert "/static/assets/cat-resources/voice/dev_neko/sleep/cat2-sleep1.mp3" in source
    assert "/static/assets/cat-resources/voice/dev_neko/sleep/cat3-sleep1.mp3" in source
    assert "/static/assets/cat-resources/appearance/dev_neko/movement/cat-idle-cat4-3.gif" in source
    assert "/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-1.webp" in source
    assert "/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-2.webp" in source
    assert "/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-3.webp" in source
    assert "/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-4.webp" in source
    assert "/static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-5.webp" in source
    assert "/static/assets/cat-resources/voice/dev_neko/interaction/cat1-voice-funny.mp3" in source
    assert "/static/assets/neko-idle/cat_model_change.gif" in app_ui_source
    assert '_getNekoIdleReturnClickAssetUrl' in source
    assert '_getNekoIdleReturnDragAssetUrl' in source
    assert "avatarBaseState.returnDragAssetUrlsByTier = Object.freeze({" in source
    assert "[_NEKO_IDLE_TIER_CAT1]: Object.freeze([" in source
    assert "[_NEKO_IDLE_TIER_CAT2]: Object.freeze([" in source
    assert "[_NEKO_IDLE_TIER_CAT3]: Object.freeze([" in source
    assert "function _pickNekoIdleReturnDragAssetUrl(tier?: any)" in source

    cat1_drag_pool = _source_slice_between(
        source,
        "[_NEKO_IDLE_TIER_CAT1]: Object.freeze([",
        "[_NEKO_IDLE_TIER_CAT2]: Object.freeze([",
        "cat1 drag asset pool",
    )
    assert "..._getNekoCatAppearanceUrls('drag.cat1')" in cat1_drag_pool

    cat2_drag_pool = _source_slice_between(
        source,
        "[_NEKO_IDLE_TIER_CAT2]: Object.freeze([",
        "[_NEKO_IDLE_TIER_CAT3]: Object.freeze([",
        "cat2 drag asset pool",
    )
    assert "..._getNekoCatAppearanceUrls('drag.cat2')" in cat2_drag_pool

    cat3_drag_pool = _source_slice_between(
        source,
        "[_NEKO_IDLE_TIER_CAT3]: Object.freeze([",
        "    });",
        "cat3 drag asset pool",
    )
    assert "..._getNekoCatAppearanceUrls('drag.cat3')" in cat3_drag_pool


def test_cat1_question_mark_keyboard_trigger_replaces_drag_sequence():
    source = _read_avatar_ui_buttons_source()
    pages_router_paths = {path.relative_to(PROJECT_ROOT).as_posix() for path in pages_router._YUI_GUIDE_ASSET_VERSION_PATHS}

    assert CAT1_QUESTION_MARK_ASSET_PATH.exists()
    assert "static/assets/neko-idle/cat1-question-mark.png" in pages_router_paths
    assert "_NEKO_IDLE_CAT1_QUESTION_MARK_ASSET_URL = '/static/assets/neko-idle/cat1-question-mark.png'" in source
    assert "_NEKO_IDLE_CAT1_QUESTION_MARK_VISIBLE_MS = 10 * 1000" in source
    assert "_NEKO_IDLE_CAT1_QUESTION_MARK_KEY_SEQUENCE = Object.freeze([" in source
    assert "'ArrowUp', 'ArrowUp', 'ArrowDown', 'ArrowDown'," in source
    assert "'ArrowLeft', 'ArrowLeft', 'ArrowRight', 'ArrowRight'," in source
    assert "'KeyB', 'KeyA', 'KeyB', 'KeyA'" in source
    assert "document.addEventListener('keydown', _handleNekoIdleCat1QuestionMarkKeyboardEvent, true);" in source
    assert "function _handleNekoIdleCat1QuestionMarkDragSequenceForContainer(container, detail)" not in source
    assert "function _showNekoIdleCat1QuestionMark(button?: any)" in source
    assert "function _dispatchNekoIdleCat1QuestionMarkLayer(button?: any, active?: any, reason?: any)" in source
    assert "function _getNekoIdleCat1QuestionMarkLayerAssetUrl()" in source
    assert "function _getNekoIdleCat1QuestionMarkScreenRect(mark?: any)" in source
    assert "function _handleNekoIdleCat1QuestionMarkClick(button?: any, event?: any)" in source
    assert "'neko:idle-cat1-question-mark-layer'" in source
    assert "'neko:idle-cat1-playground-entry-request'" in source
    assert "questionMarkSequence" not in source

    keyboard_handler_block = _source_slice_between(
        source,
        "function _handleNekoIdleCat1QuestionMarkKeyboardEvent(event?: any)",
        "function _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button?: any)",
        "cat1 question mark keyboard handler",
    )
    assert "preventDefault" not in keyboard_handler_block
    assert "stopPropagation" not in keyboard_handler_block
    assert "_showNekoIdleCat1QuestionMark(state.button)" in keyboard_handler_block
    assert "_isNekoIdleCat1QuestionMarkKeyboardEditableTarget(event && event.target)" in keyboard_handler_block

    layer_block = _source_slice_between(
        source,
        "function _dispatchNekoIdleCat1QuestionMarkLayer(button?: any, active?: any, reason?: any)",
        "function _dispatchNekoIdleCat1PlaygroundEntryRequest(_button?: any, source?: any)",
        "cat1 question mark layer dispatch",
    )
    assert "assetUrl: _getNekoIdleCat1QuestionMarkLayerAssetUrl()" in layer_block
    assert "screenRect: active ? _getNekoIdleCat1QuestionMarkScreenRect(mark) : null" in layer_block
    assert "visibleMs: _NEKO_IDLE_CAT1_QUESTION_MARK_VISIBLE_MS" in layer_block


def test_cat1_playground_drop_lifecycle_and_physics_are_centralized():
    source = _read_avatar_ui_buttons_source()

    assert "function _acquireNekoIdleCat1PlaygroundDropLifecycle(button?: any, entryDetail?: any)" in source
    assert "function _releaseNekoIdleCat1PlaygroundDropLifecycle(button?: any, reason?: any, options: any = {})" in source
    assert "function _isNekoIdleCat1PlaygroundDropActive(button?: any)" in source
    assert "function _isNekoIdleCat1PlaygroundEntryOrDropActive(button?: any, capability?: any, options: any = {})" in source
    assert "function _isAnyNekoIdleCat1PlaygroundDropLifecycleActive()" in source
    assert "function _isNekoIdleCat1PlaygroundPairMoveFeedback(detail?: any)" in source
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE = 'cat1-playground-pair-move'" in source
    pair_move_feedback_block = _source_slice_between(
        source,
        "function _isNekoIdleCat1PlaygroundPairMoveFeedback(detail?: any)",
        "function _isNekoIdleCat1PlaygroundCapabilityBlocked(button?: any, capability?: any, options: any = {})",
        "cat1 playground pair-move feedback helper"
    )
    assert "detail.reason === _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE" in pair_move_feedback_block
    assert "detail.source === _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE" in pair_move_feedback_block
    assert "detail.reason === 'idle-pair-move'" not in pair_move_feedback_block
    assert "detail.reason === 'cat1-pair-move'" not in pair_move_feedback_block
    assert "detail.source === 'cat1-pair-move'" not in pair_move_feedback_block
    assert "function _isNekoIdleCat1PlaygroundCapabilityBlocked(button?: any, capability?: any, options: any = {})" in source
    assert "function _handleNekoIdleCat1PlaygroundEntryRequest(event?: any)" in source
    assert "window.addEventListener('neko:idle-cat1-playground-entry-request', _handleNekoIdleCat1PlaygroundEntryRequest);" in source
    assert "button.__nekoIdleCat1PlaygroundDropState" in source
    assert "avatarBaseState.playgroundAirAssetUrl = _getNekoCatAppearanceUrl('playground.cat1.air', { random: false })" in source
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_YARN_ASSET_URL = '/static/assets/neko-idle/chat-minimized-yarn-ball-playground.png'" in source
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_GROUND_DAMPING = 0.988" in source
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_YARN_GROUND_DAMPING_AT_60HZ = 0.90" in source
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC = 3" in source
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_CAT_BODY_MASS = 2" in source
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS = 0.65" in source
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_BODY_MASS = 5" in source
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_CLICK_EVENT = 'neko:idle-cat1-playground-question-block-click'" in source
    assert "const _NEKO_IDLE_CAT1_PLAYGROUND_CAT_VISIBLE_INSET_RATIOS = Object.freeze({" in source
    assert "left: 112 / 512" in source
    assert "top: 2 / 512" in source
    assert "right: 97 / 512" in source
    assert "bottom: 15 / 512" in source
    assert "const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_VISIBLE_INSET_RATIOS = Object.freeze({" in source
    assert "left: 62 / 512" in source
    assert "top: 62 / 512" in source
    assert "right: 62 / 512" in source
    assert "bottom: 62 / 512" in source
    assert "const _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_COLLISION_INSET_RATIOS = Object.freeze({" in source
    assert "left: 20 / 512" in source
    assert "function _normalizeNekoIdleCat1PlaygroundBodyMass(mass?: any)" in source
    assert "function _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(ratios?: any)" in source
    assert "function _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(body?: any, insetRatios: any = null)" in source
    assert "function _getNekoIdleCat1PlaygroundBodyCollisionRect(body?: any)" in source
    assert "function _getNekoIdleCat1PlaygroundViewportBottomPx()" in source
    assert "function _refreshNekoIdleCat1PlaygroundViewportBottom()" in source
    assert "function _registerNekoIdleCat1PlaygroundPhysicsBodies(button?: any, options: any = {})" in source
    assert "if (options.catOnly)" in source
    assert "function _stepNekoIdleCat1PlaygroundPhysics(button?: any, now?: any)" in source
    assert "disabledCapabilities: new Set(" in source
    assert "'question-mark-keyboard'" in source
    assert "'random-actions'" in source

    playground_gate_block = _source_slice_between(
        source,
        "function _isNekoIdleCat1PlaygroundEntryOrDropActive(button?: any, capability?: any, options: any = {})",
        "function _isAnyNekoIdleCat1PlaygroundDropActive(capability?: any, options: any = {})",
        "cat1 playground central entry/drop gate",
    )
    assert "_isNekoIdleCat1PlaygroundEntryPending(button)" in playground_gate_block
    assert "_isNekoIdleCat1PlaygroundCapabilityBlocked(button, capability, options)" in playground_gate_block
    assert "_isNekoIdleCat1PlaygroundDropActive(button)" not in playground_gate_block

    acquire_block = _source_slice_between(
        source,
        "function _acquireNekoIdleCat1PlaygroundDropLifecycle(button?: any, entryDetail?: any)",
        "function _releaseNekoIdleCat1PlaygroundDropLifecycle(button?: any, reason?: any, options: any = {})",
        "cat1 playground lifecycle acquire",
    )
    assert "_cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });" in acquire_block
    assert "_cancelNekoIdleCat1EatAction(button, { restoreArt: false });" in acquire_block
    assert "_cancelNekoIdleCat1PlayAction(button, { restoreArt: false });" in acquire_block
    assert "_finishNekoIdleReturnDragAction(button, { restoreArt: false });" in acquire_block
    assert "_clearNekoIdleThoughtBubble(button);" in acquire_block
    assert "_setNekoIdleCat1QuestionMarkKeyboardTarget(null);" in acquire_block
    assert "_clearNekoIdleCat1QuestionMark(button);" in acquire_block
    assert "state.entryQuestionBlockElement = _consumeNekoIdleCat1PlaygroundQuestionBlockClone(button);" in acquire_block
    assert "_dispatchNekoIdleCat1PlaygroundState(button, true, 'acquire');" in acquire_block

    register_block = _source_slice_between(
        source,
        "function _registerNekoIdleCat1PlaygroundPhysicsBodies(button?: any, options: any = {})",
        "function _setNekoIdleCat1PlaygroundBodyPosition(body?: any, left?: any, top?: any, options: any = {})",
        "cat1 playground register physics bodies",
    )
    yarn_attach_block = _source_slice_between(
        source,
        "function _attachNekoIdleCat1PlaygroundYarnBody(button?: any, target?: any, options: any = {})",
        "function _registerNekoIdleCat1PlaygroundPhysicsBodies(button?: any, options: any = {})",
        "cat1 playground attach yarn body",
    )
    assert "id: 'cat'" in register_block
    assert "id: 'yarn'" in yarn_attach_block
    assert "id: 'desktop-yarn'" in yarn_attach_block
    assert "id: 'question-block'" in register_block
    assert "mass: _NEKO_IDLE_CAT1_PLAYGROUND_CAT_BODY_MASS" in register_block
    assert "collisionDeformationProfile: { strength: 1, renderMode: 'legacy-child' }" in register_block
    assert "collisionDeformationElement: button" in register_block
    assert yarn_attach_block.count("collisionDeformationProfile: { strength: 0.5 }") == 2
    # Both yarn bodies read the user-tunable mass; the reader falls back to the
    # original constant, so users without the setting keep the original physics.
    assert yarn_attach_block.count("mass: _readNekoIdleCat1PlaygroundYarnMass()") == 2
    yarn_mass_reader_block = _source_slice_between(
        source,
        "function _readNekoIdleCat1PlaygroundYarnMass()",
        "function _applyNekoIdleCat1PlaygroundYarnMass(mass?: any)",
        "cat1 playground yarn mass reader",
    )
    assert yarn_mass_reader_block.count("return _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS;") == 1
    assert "? _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS : value" in yarn_mass_reader_block
    assert yarn_attach_block.count(
        "groundHorizontalDampingAt60Hz: _NEKO_IDLE_CAT1_PLAYGROUND_YARN_GROUND_DAMPING_AT_60HZ"
    ) == 2
    assert "mass: _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_BODY_MASS" in register_block
    assert yarn_attach_block.count("rotationEnabled: true") == 2
    assert register_block.count("rotationEnabled: true") == 1
    assert "angularDamping: _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_ANGULAR_DAMPING" in register_block
    assert "angularGroundDamping: _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_GROUND_ANGULAR_DAMPING" in register_block
    assert yarn_attach_block.count("rotationBehaviors: { circularRolling: { radiusScale: 1 } }") == 2
    assert "rotationBehaviors: { steppedRest: { stepRad: Math.PI / 2, offsetRad: 0 } }" in register_block
    assert "visibleInsetRatios: _NEKO_IDLE_CAT1_PLAYGROUND_CAT_VISIBLE_INSET_RATIOS" in register_block
    assert yarn_attach_block.count("visibleInsetRatios: _NEKO_IDLE_CAT1_PLAYGROUND_YARN_VISIBLE_INSET_RATIOS") == 2
    assert yarn_attach_block.count(
        "bodyCollisionInsetRatios: _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_COLLISION_INSET_RATIOS"
    ) == 2
    assert "visibleInsetRatios: _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_VISIBLE_INSET_RATIOS" in register_block
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_DESKTOP_CHAT_BODY_MASS" not in source
    assert "const visual = _createNekoIdleCat1PlaygroundDesktopYarnMirror(target.rect);" in yarn_attach_block
    assert "const mirror = visual && visual.element;" in yarn_attach_block
    assert "state.targetElement = mirror;" in yarn_attach_block
    assert "desktop: true" in yarn_attach_block
    assert "mirror.parentNode.removeChild(mirror)" in yarn_attach_block
    assert "_getNekoIdleCat1PairMoveChatTarget()," in register_block
    assert "{ refresh: false }" in register_block
    assert "state.start = _captureNekoIdleCat1PlaygroundStartPositions(state);" in register_block

    playground_bounds_block = _source_slice_between(
        source,
        "function _getNekoIdleCat1PlaygroundViewportBottomPx()",
        "function _createNekoIdleCat1PlaygroundPhysicsBody(id?: any, element?: any, options: any = {})",
        "cat1 playground platform bottom bounds",
    )
    assert "window.electronScreen" in playground_bounds_block
    assert "getDesktopCoordinateSnapshot" in playground_bounds_block
    assert "snapshot.display.workArea" in playground_bounds_block
    assert "renderer.screenOrigin" in playground_bounds_block
    assert "areaY + areaHeight - screenY" in playground_bounds_block
    assert "top: areaY - screenY" in playground_bounds_block
    assert "Math.min(windowBottom, workArea.bottom)" in playground_bounds_block
    assert "window.innerHeight - body.height" not in source
    assert "visibleInsetRatios: _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(options.visibleInsetRatios)" in source
    assert "body.floorY = Math.max(0, _getNekoIdleCat1PlaygroundViewportBottomPx() - body.height + insets.bottom);" in source
    assert "body.ceilingY = _getNekoIdleCat1PlaygroundViewportTopPx() - (Number(insets.top) || 0);" in source
    assert "body.wallLeft = _getNekoIdleCat1PlaygroundViewportLeftPx() - insets.left;" in source
    assert "body.wallRight = Math.max(body.wallLeft, _getNekoIdleCat1PlaygroundViewportRightPx() - body.width + insets.right);" in source
    assert "function _reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange(body?: any)" in source
    reclamp_block = _source_slice_between(
        source,
        "function _reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange(body?: any)",
        "function _resolveNekoIdleCat1PlaygroundBodyCollisionPair(state?: any, first?: any, second?: any, contacts: any = null, options: any = {})",
        "cat1 playground resize reclamp",
    )
    assert "const wasGrounded = !!body.grounded;" in reclamp_block
    assert "if (body.y < body.floorY - 0.5) body.grounded = false;" in reclamp_block
    assert "isDesktopSupported" in reclamp_block
    assert "body.y = body.floorY;" in reclamp_block
    assert "_setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y, { force: body.desktop });" in reclamp_block
    assert "getImageData" not in source

    assert "function _createNekoIdleCat1PlaygroundDesktopYarnMirror(rect?: any)" in source
    assert "function _createNekoIdleCat1PlaygroundQuestionBlockClone(rect?: any, button?: any)" in source
    assert "function _clearNekoIdleCat1PlaygroundQuestionBlockClone(button?: any)" in source
    desktop_mirror_block = _source_slice_between(
        source,
        "function _createNekoIdleCat1PlaygroundDesktopYarnMirror(rect?: any)",
        "function _createNekoIdleCat1PlaygroundQuestionBlockClone(rect?: any, button?: any)",
        "cat1 playground desktop yarn mirror",
    )
    assert "document.createElement('button')" in desktop_mirror_block
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_YARN_ASSET_URL" in desktop_mirror_block
    assert "position: 'fixed'" in desktop_mirror_block
    assert "pointerEvents: 'auto'" in desktop_mirror_block
    assert "_NEKO_IDLE_CAT1_QUESTION_MARK_ASSET_URL" in source
    question_block_clone_block = _source_slice_between(
        source,
        "function _createNekoIdleCat1PlaygroundQuestionBlockClone(rect?: any, button?: any)",
        "function _registerNekoIdleCat1PlaygroundPhysicsBodies(button?: any, options: any = {})",
        "cat1 playground question block clone",
    )
    assert "document.createElement('button')" in question_block_clone_block
    assert "neko-idle-cat1-playground-question-block" in question_block_clone_block
    assert "_getNekoIdleCat1QuestionMarkAssetUrl()" in question_block_clone_block
    assert "position: 'fixed'" in question_block_clone_block
    assert "addEventListener('click'" in question_block_clone_block
    assert "capture: true" in question_block_clone_block

    physics_block = _source_slice_between(
        source,
        "function _stepNekoIdleCat1PlaygroundPhysics(button?: any, now?: any)",
        "function _startNekoIdleCat1PlaygroundPhysics(button?: any)",
        "cat1 playground physics tick",
    )
    assert "function _resolveNekoIdleCat1PlaygroundBodyCollisions(state?: any, options: any = {})" in source
    assert "function _resolveNekoIdleCat1PlaygroundBodyCollisionPair(state?: any, first?: any, second?: any, contacts: any = null, options: any = {})" in source
    assert "_resolveNekoIdleCat1PlaygroundBodyCollisions(state)" in physics_block
    assert "body.vy += state.gravityPxPerSecond2 * dt;" in physics_block
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_RESTITUTION" in physics_block
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_REST_SPEED_PX_PER_SEC" in physics_block
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_GROUND_DAMPING" in physics_block
    assert "Number.isFinite(body.groundHorizontalDampingAt60Hz)" in physics_block
    assert "Math.pow(body.groundHorizontalDampingAt60Hz, Math.max(0, dt * 60))" in physics_block
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC" in physics_block
    assert "body.vx = 0;" in physics_block
    assert "body.y = body.floorY;" in physics_block
    resize_listener_block = _source_slice_between(
        source,
        "bind(window, 'resize', () => {",
        "function _dispatchNekoIdleReturnClickFromButton(button?: any)",
        "cat1 playground resize listener",
    )
    assert "state.bodies.forEach(_reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange);" in resize_listener_block
    collision_tick_block = _source_slice_between(
        source,
        "if (resolvedBodyPairs) {",
        "const catBody = state.bodies.get('cat');",
        "cat1 playground collision tick settling",
    )
    assert "needsNextFrame = true;\n        allGrounded = true;" not in collision_tick_block
    assert "if (body.dragging) needsNextFrame = true;" in collision_tick_block
    assert "if (!state.pointerHandlers || !state.pointerHandlers.length) {" in physics_block
    assert "_getNekoIdleCat1PlaygroundBodyMinY" not in source
    assert "_dispatchNekoIdleDesktopChatPairMoveBounds" in source
    collision_block = _source_slice_between(
        source,
        "function _resolveNekoIdleCat1PlaygroundBodyCollisionPair(state?: any, first?: any, second?: any, contacts: any = null, options: any = {})",
        "function _stepNekoIdleCat1PlaygroundPhysics(button?: any, now?: any)",
        "cat1 playground generic body collision",
    )
    assert "const firstRect = _getNekoIdleCat1PlaygroundBodyCollisionRect(first);" in collision_block
    assert "const secondRect = _getNekoIdleCat1PlaygroundBodyCollisionRect(second);" in collision_block
    assert "Array.from(state.bodies.values())" in collision_block
    assert "for (let i = 0; i < bodies.length; i += 1)" in collision_block
    assert "for (let j = i + 1; j < bodies.length; j += 1)" in collision_block
    assert "state, bodies[i], bodies[j], contacts" in collision_block
    assert "state.bodyCollisionContacts = contacts;" in collision_block
    assert "const mass = _normalizeNekoIdleCat1PlaygroundBodyMass(options.mass);" in source
    assert "mass: mass" in source
    assert "inverseMass: 1 / mass" in source
    assert "rotationEnabled: !!options.rotationEnabled" in source
    assert "angularVelocity: Number(options.angularVelocity) || 0" in source
    assert "angularDamping: Number(options.angularDamping) || _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_ANGULAR_DAMPING" in source
    assert "angularGroundDamping: Number(options.angularGroundDamping) || _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_GROUND_ANGULAR_DAMPING" in source
    assert "rotationBehaviors: rotationBehaviors" in source
    assert "steppedRest: steppedRest && Number(steppedRest.stepRad) > 0" in source
    assert "circularRolling: circularRolling" in source
    assert "rotationBehaviorState:" in source
    assert "function _normalizeNekoIdleCat1PlaygroundCollisionDeformationProfile(profile?: any)" in source
    assert "collisionDeformationProfile: collisionDeformationProfile" in source
    assert "collisionDeformationElement: options.collisionDeformationElement || null" in source
    assert "rotationElement: questionBlockImage || questionBlockElement" in register_block
    assert "function _activateNekoIdleCat1PlaygroundBodyCollisionDeformation(button?: any, body?: any)" in source
    assert "function _renderNekoIdleCat1PlaygroundCollisionDeformations(state?: any, timestamp?: any, reducedMotion?: any)" in source
    assert "rotationSettling: false" in source
    assert "function _getNekoIdleCat1PlaygroundThrowAngularVelocity(body?: any, velocity?: any, state?: any)" in source
    assert "function _getNekoIdleCat1PlaygroundNearestRestRotation(body?: any)" in source
    assert "function _shouldNekoIdleCat1PlaygroundBodySettleRotation(body?: any)" in source
    assert "function _stepNekoIdleCat1PlaygroundBodyRestRotation(body?: any, dt?: any)" in source
    assert "function _stepNekoIdleCat1PlaygroundBodyRotation(body?: any, dt?: any)" in source
    assert "function _stepNekoIdleCat1PlaygroundCircularRollingPosition(body?: any, nextX?: any)" in source
    assert "function _getNekoIdleCat1PlaygroundCircularRollingRadius(body?: any)" in source
    assert "function _isNekoIdleCat1PlaygroundBodyRestRotationPending(body?: any)" in source
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_MAX_ANGULAR_VELOCITY_RAD_PER_SEC" in source
    assert "Math.round((rotation - offset) / step) * step + offset" in source
    assert "_isNekoIdleCat1PlaygroundBodySettlingRotation(body)" in physics_block
    assert "_isNekoIdleCat1PlaygroundBodyRestRotationPending(body)" in physics_block
    assert "const linearActive = !body.grounded || Math.abs(body.vx) > 0.05 || Math.abs(body.vy) > 0.05;" in physics_block
    assert "const angularActive = _isNekoIdleCat1PlaygroundBodyRotating(body)" in physics_block
    assert "_stepNekoIdleCat1PlaygroundBodyRestRotation(body, dt);" in physics_block
    assert "body.id === 'question-block'" not in physics_block
    settle_should_block = _source_slice_between(
        source,
        "function _shouldNekoIdleCat1PlaygroundBodySettleRotation(body?: any)",
        "function _stepNekoIdleCat1PlaygroundBodyRestRotation(body?: any, dt?: any)",
        "cat1 playground rotation settle gate",
    )
    assert "body.grounded" in settle_should_block
    assert "!body.dragging" in settle_should_block
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC" not in settle_should_block
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC" not in settle_should_block
    rest_rotation_block = _source_slice_between(
        source,
        "function _stepNekoIdleCat1PlaygroundBodyRestRotation(body?: any, dt?: any)",
        "function _stepNekoIdleCat1PlaygroundBodyRotation(body?: any, dt?: any)",
        "cat1 playground grounded rotation settle",
    )
    assert "body.rotationSettleTarget = _getNekoIdleCat1PlaygroundNearestRestRotation(body);" in rest_rotation_block
    assert "body.rotation = body.rotationSettleTarget;" in rest_rotation_block
    assert "_applyNekoIdleCat1PlaygroundBodyRotation(body);" in rest_rotation_block
    assert "const damping = Math.exp(-settleSpeed * 0.9 * Math.max(0, dt));" in rest_rotation_block
    assert "delta * settleSpeed * settleSpeed * dt" in rest_rotation_block
    assert "body.angularVelocity = _clampNekoIdleCat1PlaygroundAngularVelocity(" in rest_rotation_block
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC" not in rest_rotation_block
    assert "body.id === 'yarn'" not in rest_rotation_block
    assert "first.inverseMass" in collision_block
    assert "second.inverseMass" in collision_block
    assert "first.mass" in collision_block
    assert "second.mass" in collision_block
    assert "totalInverseMass" in collision_block
    assert "pusherMass / pushedMass" in collision_block
    assert "draggedPushRatio" in collision_block
    assert "firstShare = firstCanMove && secondCanMove ? 0.5" not in collision_block
    assert "body.id === 'cat'" not in collision_block
    assert "body.id === 'yarn'" not in collision_block
    assert "if (firstCanMove) {" in collision_block
    assert "if (secondCanMove) {" in collision_block
    assert "else if (second.id === 'cat'" not in collision_block
    set_position_block = _source_slice_between(
        source,
        "function _setNekoIdleCat1PlaygroundBodyPosition(body?: any, left?: any, top?: any, options: any = {})",
        "function _updateNekoIdleCat1PlaygroundBodyBounds(body?: any)",
        "cat1 playground body position",
    )
    assert "if (body.element) {" in set_position_block
    assert "_setNekoIdleCat1PairMoveChatPosition(body.element, body.x, body.y);" in set_position_block
    assert "body.id === 'yarn'" in set_position_block
    assert "_setNekoIdleCat1PlaygroundFixedBodyPosition(body.element, body.x, body.y);" in set_position_block
    assert "function _setNekoIdleCat1PlaygroundFixedBodyPosition(element?: any, left?: any, top?: any)" in set_position_block
    assert "_applyNekoIdleCat1PlaygroundBodyRotation(body);" in set_position_block
    assert "element.style.transformOrigin = 'center center';" in set_position_block
    assert "element.style.transform = `rotate(${Number(body.rotation) || 0}rad)`;" in set_position_block
    assert set_position_block.index("body.id === 'yarn'") < set_position_block.rindex("_setNekoIdleCat1PlaygroundFixedBodyPosition(body.element, body.x, body.y);")
    # Cat and generic fixed bodies may share the bottom-level writer; it must
    # never route back through the behavior position entry and recurse.
    assert "_setNekoIdleCat1ContainerPosition(" not in set_position_block

    release_block = _source_slice_between(
        source,
        "function _releaseNekoIdleCat1PlaygroundDropLifecycle(button?: any, reason?: any, options: any = {})",
        "function _isNekoIdleCat1PlaygroundDropActive(button?: any)",
        "cat1 playground lifecycle release",
    )
    assert "_stopNekoIdleCat1PlaygroundPhysics(button);" in release_block
    assert "_clearNekoIdleCat1PlaygroundPointerListeners(button);" in release_block
    assert "_syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);" in release_block
    assert "if (state.released) {" in release_block
    assert "options.preserveThoughtBubbleInput !== true" in release_block
    assert "state.thoughtBubblePointerIds.clear();" in release_block
    assert "state.bodies.forEach((body?: any) => {" in release_block
    assert "_disposeNekoIdleCat1PlaygroundBody(state, body);" in release_block
    assert "state.cleanups" not in release_block
    assert "_dispatchNekoIdleCat1PlaygroundState(button, false, reason || 'release');" in release_block

    assert "function _dispatchNekoIdleCat1PlaygroundState(button?: any, active?: any, reason?: any, options: any = {})" in source
    playground_state_block = _source_slice_between(
        source,
        "function _dispatchNekoIdleCat1PlaygroundState(button?: any, active?: any, reason?: any, options: any = {})",
        "function _acquireNekoIdleCat1PlaygroundDropLifecycle(button?: any, entryDetail?: any)",
        "cat1 playground desktop shell state dispatch",
    )
    assert "new CustomEvent('neko:idle-cat1-playground-state'" in playground_state_block
    assert "active: !!active" in playground_state_block
    assert "reason: reason || (active ? 'active' : 'inactive')" in playground_state_block
    assert "restoreChatOnExit:" in playground_state_block

    assert "function _releaseAllNekoIdleCat1PlaygroundDropLifecycles(reason?: any, options: any = {})" in source
    page_release_block = _source_slice_between(
        source,
        "function _releaseAllNekoIdleCat1PlaygroundDropLifecycles(reason?: any, options: any = {})",
        "function _isNekoIdleCat1PlaygroundDropActive(button?: any)",
        "cat1 playground page lifecycle release",
    )
    assert "_releaseNekoIdleCat1PlaygroundDropLifecycle(button, reason || 'page-destroy', {" in page_release_block
    assert "preserveThoughtBubbleInput: options.restorePresentation === true" in page_release_block
    assert "_clearNekoIdleCat1PlaygroundQuestionBlockClone(button);" in page_release_block
    assert "window.addEventListener('pagehide', () => {" in source
    assert "_releaseAllNekoIdleCat1PlaygroundDropLifecycles('pagehide');" in source
    assert "window.addEventListener('beforeunload', () => {" in source
    assert "_releaseAllNekoIdleCat1PlaygroundDropLifecycles('beforeunload');" in source

def test_cat1_playground_click_exit_is_not_armed_as_drag_on_pointerdown():
    source = _read_avatar_ui_buttons_source()

    assert "function _getNekoIdleCat1PlaygroundPointerVelocity(state?: any, cancelled: any = false, releasedAt: any = Date.now())" in source
    assert "function _handleNekoIdleCat1PlaygroundCatClick(button?: any, event?: any)" in source
    assert "function _handleNekoIdleCat1PlaygroundPointerDownForBody(button?: any, body?: any, event?: any)" in source
    assert "function _handleNekoIdleCat1PlaygroundDesktopPointerEvent(event?: any)" in source
    assert "window.addEventListener('neko:idle-cat1-playground-desktop-pointer', _handleNekoIdleCat1PlaygroundDesktopPointerEvent);" in source

    pointer_down_block = _source_slice_between(
        source,
        "function _handleNekoIdleCat1PlaygroundPointerDownForBody(button?: any, body?: any, event?: any)",
        "function _handleNekoIdleCat1PlaygroundPointerMove(button?: any, event?: any)",
        "cat1 playground pointer down for body",
    )
    assert "state.pointerBodyId = body.id;" in pointer_down_block
    assert "state.draggingBodyId = body.id;" not in pointer_down_block
    assert "state.container.setAttribute('data-neko-cat1-playground-pointer', body.id);" in pointer_down_block
    assert "body.id === 'question-block'" in pointer_down_block
    assert "event.preventDefault()" not in pointer_down_block
    assert "body.angularVelocity = 0;" in pointer_down_block
    assert "body.rotationSettling = false;" in pointer_down_block

    desktop_pointer_block = _source_slice_between(
        source,
        "function _handleNekoIdleCat1PlaygroundDesktopPointerEvent(event?: any)",
        "function _handleNekoIdleCat1PlaygroundCatClick(button?: any, event?: any)",
        "cat1 playground desktop pointer event",
    )
    assert "_getNekoIdleCat1PlaygroundActiveDesktopBody()" in desktop_pointer_block
    assert "!active.body.desktop" in desktop_pointer_block
    assert "clientX: Number(detail.screenX) - (Number(window.screenX) || 0)" in desktop_pointer_block
    assert "clientY: Number(detail.screenY) - (Number(window.screenY) || 0)" in desktop_pointer_block
    assert "_handleNekoIdleCat1PlaygroundPointerDownForBody(button, body, pointerEvent)" in desktop_pointer_block
    assert "_handleNekoIdleCat1PlaygroundPointerMove(button, pointerEvent)" in desktop_pointer_block
    assert "_handleNekoIdleCat1PlaygroundPointerUp(button, pointerEvent)" in desktop_pointer_block

    pointer_move_block = _source_slice_between(
        source,
        "function _handleNekoIdleCat1PlaygroundPointerMove(button?: any, event?: any)",
        "function _handleNekoIdleCat1PlaygroundPointerUp(button?: any, event?: any)",
        "cat1 playground pointer move",
    )
    assert "const pointer = _resolveNekoIdleCat1PlaygroundPointerClient(state, body, event);" in pointer_move_block
    assert "if (!state.draggingBodyId) {" in pointer_move_block
    assert "_isNekoIdleReturnCatDragMovement(deltaX, deltaY)" in pointer_move_block
    assert "Math.hypot(deltaX, deltaY) > _NEKO_IDLE_CAT1_PLAYGROUND_MIN_CLICK_DRAG_PX" in pointer_move_block
    assert "if (!movedPastThreshold) return true;" in pointer_move_block
    assert "_stopNekoIdleCat1PlaygroundPhysics(button);" not in pointer_move_block
    assert "_startNekoIdleCat1PlaygroundPhysics(button);" in pointer_move_block
    assert "state.draggingBodyId = body.id;" in pointer_move_block
    assert "pointer.x - state.pointerOffsetX" in pointer_move_block
    assert "pointer.y - state.pointerOffsetY" in pointer_move_block
    assert "const clampedX = Math.max(body.wallLeft, Math.min(nextX, body.wallRight));" in pointer_move_block
    assert "const clampedY = Math.max(body.ceilingY, Math.min(nextY, body.floorY));" in pointer_move_block
    assert "x: clampedX + state.pointerOffsetX" in pointer_move_block
    assert "y: clampedY + state.pointerOffsetY" in pointer_move_block

    pointer_up_block = _source_slice_between(
        source,
        "function _handleNekoIdleCat1PlaygroundPointerUp(button?: any, event?: any)",
        "function _clearNekoIdleCat1PlaygroundPointerListeners(button?: any)",
        "cat1 playground pointer up",
    )
    assert "if (!state.draggingBodyId) {" in pointer_up_block
    assert "state.pointerBodyId = '';" in pointer_up_block
    _assert_source_order(
        pointer_up_block,
        "playground yarn only activates on a completed click and waits for desktop confirmation",
        "const cancelled = !!(event && event.type === 'pointercancel');",
        "if (!cancelled && !state.pendingYarnActivationId && (body.id === 'yarn' || body.id === 'desktop-yarn')) {",
        "const activationResult = _dispatchNekoIdleCat1PlaygroundYarnActivate",
        "state.pendingYarnActivationId = activationResult;",
        "state.pendingYarnActivationGeneration = Number(body.yarnGeneration) || 0;",
    )
    assert "state.phase = 'ballistic';" in pointer_up_block
    assert "_suppressNekoIdleCat1PlaygroundClick(button, body.id);" in pointer_up_block
    assert "_finishNekoIdleCat1PlaygroundBubblePointer(button, event)" in pointer_up_block
    bubble_pointer_block = _source_slice_between(
        source,
        "function _finishNekoIdleCat1PlaygroundBubblePointer(button?: any, event?: any)",
        "function _handleNekoIdleCat1PlaygroundPointerUp(button?: any, event?: any)",
        "playground bubble pointer terminal and handoff",
    )
    assert "state.thoughtBubblePointerIds.delete(event && event.pointerId)" in bubble_pointer_block
    assert "_suppressNekoIdleCat1PlaygroundClick(button, 'thought-bubble');" in bubble_pointer_block
    assert "body.angularVelocity = _getNekoIdleCat1PlaygroundThrowAngularVelocity(body, velocity, state);" in pointer_up_block
    suppress_click_block = _source_slice_between(
        source,
        "function _suppressNekoIdleCat1PlaygroundClick(button?: any, bodyId?: any)",
        "function _handleNekoIdleCat1PlaygroundPointerUp(button?: any, event?: any)",
        "playground shared post-gesture click suppression",
    )
    assert "state.suppressClickBodyId = bodyId;" in suppress_click_block
    assert "state.suppressClickTimer = setTimeout" in suppress_click_block
    assert "}, 80);" in suppress_click_block
    assert "state.pointerId = null;\n    state.pointerId = null;" not in pointer_up_block
    assert "_releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold(state);" in pointer_up_block
    assert "_releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold(state, { notify: false });" in pointer_up_block

    click_block = _source_slice_between(
        source,
        "function _handleNekoIdleCat1PlaygroundCatClick(button?: any, event?: any)",
        "function _startNekoIdleCat1PlaygroundDrop(button?: any, detail?: any, options: any = {})",
        "cat1 playground cat click",
    )
    assert "state.suppressClickBodyId === 'cat'" in click_block
    assert "pointerMoved" not in click_block
    assert "_releaseNekoIdleCat1PlaygroundDropLifecycle(button, 'cat-click');" in click_block
    assert "_dispatchNekoIdleReturnClickFromButton(button);" in click_block
    assert "function _captureNekoIdleCat1PlaygroundStartPositions(state?: any)" in source
    assert "function _restoreNekoIdleCat1PlaygroundStartPositions(button?: any)" in source
    restore_start_block = _source_slice_between(
        source,
        "function _restoreNekoIdleCat1PlaygroundStartPositions(button?: any)",
        "function _handleNekoIdleCat1PlaygroundQuestionBlockCloneClick(button?: any, element?: any, event?: any)",
        "cat1 playground restore start positions",
    )
    assert "['cat', 'yarn', 'desktop-yarn'].forEach" in restore_start_block
    assert "_setNekoIdleCat1PlaygroundBodyPosition(body, start.x, start.y, { force: true });" in restore_start_block
    question_click_block = _source_slice_between(
        source,
        "function _handleNekoIdleCat1PlaygroundQuestionBlockCloneClick(button?: any, element?: any, event?: any)",
        "function _storeNekoIdleCat1PlaygroundQuestionBlockClone(button?: any, element?: any)",
        "cat1 playground question block click",
    )
    assert "state.suppressClickBodyId === 'question-block'" in question_click_block
    assert "pointerMoved" not in question_click_block
    assert "_restoreNekoIdleCat1PlaygroundStartPositions(button);" in question_click_block
    assert "_releaseNekoIdleCat1PlaygroundDropLifecycle(button, 'question-block-click', {" in question_click_block
    assert "preserveThoughtBubbleInput: true" in question_click_block
    _assert_source_order(
        question_click_block,
        "question exit restores presentation after releasing physics ownership",
        "_restoreNekoIdleCat1PlaygroundStartPositions(button);",
        "_releaseNekoIdleCat1PlaygroundDropLifecycle(button, 'question-block-click', {",
        "_syncNekoIdleReturnCurrentArt(button);",
    )
    assert "_dispatchNekoIdleReturnClickFromButton(button);" not in question_click_block

    assert "function _suppressNekoIdleCat1PlaygroundNonCatNativeEvent(event?: any)" in source
    assert "function _removeNekoIdleCat1PlaygroundYarnBody(button?: any)" in source
    assert "function _dispatchNekoIdleCat1PlaygroundYarnActivate(detail?: any)" in source
    assert "activationId," in source
    assert "neko:idle-cat1-playground-yarn-activate" in source
    assert "neko:idle-cat1-playground-yarn-activation-ack" in source
    assert "currentBody.yarnGeneration === activationGeneration" in source
    assert "return dispatched ? activationId : false;" in source
    assert "action: 'idle_cat1_playground_yarn_activate'" in source
    assert "function _bindNekoIdleCat1PlaygroundBodyInput(button?: any, body?: any, bind?: any)" in source

    body_input_block = _source_slice_between(
        source,
        "function _bindNekoIdleCat1PlaygroundBodyInput(button?: any, body?: any, bind?: any)",
        "function _installNekoIdleCat1PlaygroundPointerListeners(button?: any)",
        "cat1 playground body input binding",
    )
    assert "bind(body.element, 'pointerdown', (event?: any) => {" in body_input_block
    assert "if (body.id === 'cat') {" in body_input_block
    assert "_handleNekoIdleCat1PlaygroundCatClick(button, event);" in body_input_block
    assert "bind(body.element, 'click', _suppressNekoIdleCat1PlaygroundNonCatNativeEvent, true);" in body_input_block
    assert "question-block" not in body_input_block

    mouse_down_block = _source_slice_between(
        source,
        "container.addEventListener('mousedown', (e?: any) => {",
        "this._returnButtonDragHandlers = {",
        "return button mousedown handler",
    )
    mouse_down_left_click_path = mouse_down_block[mouse_down_block.index(
        "const button = _getNekoIdleReturnButtonFromContainer(container);"
    ):]
    _assert_source_order(
        mouse_down_left_click_path,
        "ordinary mousedown leaves playground click alone before preventDefault",
        "const button = _getNekoIdleReturnButtonFromContainer(container);",
        "if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) return;",
        "handleStart(point.x, point.y, 'mouse', e, point);",
    )

    touch_start_block = _source_slice_between(
        source,
        "container.addEventListener('touchstart', (e?: any) => {",
        "document.addEventListener('touchmove'",
        "return button touchstart handler",
    )
    _assert_source_order(
        touch_start_block,
        "ordinary touchstart leaves playground click alone before preventDefault",
        "const button = _getNekoIdleReturnButtonFromContainer(container);",
        "if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) return;",
        "handleStart(point.x, point.y, 'touch', e.touches[0], point);",
    )


def test_cat1_playground_entry_minimizes_chat_to_yarn_before_drop():
    source = _read_avatar_ui_buttons_source()
    interpage_source = read_js_parts(APP_INTERPAGE_PATH)
    app_source = _normalize_contract_ts(read_js_parts(APP_REACT_CHAT_WINDOW_PATH))

    assert "function _requestNekoIdleCat1PlaygroundYarnTarget(detail?: any)" in source
    assert "function _startNekoIdleCat1PlaygroundDropAfterYarnTargetReady(button?: any, detail?: any)" in source
    assert "function _isNekoIdleCat1PlaygroundEntryPending(button?: any)" in source
    assert "function _cancelNekoIdleCat1PlaygroundPendingEntry(button?: any, options: any = {})" in source
    assert "_NEKO_IDLE_CAT1_PLAYGROUND_YARN_TARGET_WAIT_MS" in source

    entry_block = _source_slice_between(
        source,
        "function _handleNekoIdleCat1PlaygroundEntryRequest(event?: any)",
        "if (typeof window !== 'undefined')",
        "cat1 playground entry request",
    )
    assert "const detail = event && event.detail ? event.detail : null;" in entry_block
    assert "if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) {" in entry_block
    assert "_clearNekoIdleCat1QuestionMark(button);" in entry_block
    assert "_clearNekoIdleCat1PlaygroundQuestionBlockClone(button);" in entry_block
    assert "return false;" in entry_block
    assert "_createNekoIdleCat1PlaygroundQuestionBlockCloneFromScreenRect(detail.questionBlockScreenRect, button)" in entry_block
    assert "_startNekoIdleCat1PlaygroundDropAfterYarnTargetReady(button, detail)" in entry_block
    assert "_startNekoIdleCat1PlaygroundDrop(button, detail, { catOnly: true })" in entry_block

    start_drop_block = _source_slice_between(
        source,
        "function _startNekoIdleCat1PlaygroundDrop(button?: any, detail?: any, options: any = {})",
        "function _handleNekoIdleCat1PlaygroundEntryRequest(event?: any)",
        "cat1 playground start drop",
    )
    _assert_source_order(
        start_drop_block,
        "playground pointer listeners are installed before initial physics can settle",
        "if (!_registerNekoIdleCat1PlaygroundPhysicsBodies(button, {",
        "_installNekoIdleCat1PlaygroundPointerListeners(button);",
        "_startNekoIdleCat1PlaygroundPhysics(button);",
    )

    request_block = _source_slice_between(
        source,
        "function _requestNekoIdleCat1PlaygroundYarnTarget(detail?: any)",
        "function _cancelNekoIdleCat1PlaygroundPendingEntry(button?: any, options: any = {})",
        "cat1 playground yarn target request",
    )
    assert "_getNekoIdleCat1PairMoveChatTarget()" in request_block
    assert "new CustomEvent('neko:idle-cat1-playground-yarn-request'" in request_block
    assert "action: 'idle_cat1_playground_yarn_request'" in request_block
    assert "channel.postMessage" in request_block
    assert "reason: 'cat1-playground-entry'" in request_block
    assert "source: detail && detail.source ? detail.source : 'cat1-playground'" in request_block

    assert "case 'idle_cat1_playground_yarn_request':" in interpage_source
    assert "function dispatchIdleCat1PlaygroundYarnRequest(detail" in interpage_source
    assert "case 'idle_cat1_playground_yarn_activate':" in interpage_source
    assert "function dispatchIdleCat1PlaygroundYarnActivate(detail" in interpage_source
    interpage_yarn_block = _source_slice_between(
        interpage_source,
        "function dispatchIdleCat1PlaygroundYarnRequest(detail",
        "function dispatchIdleChatPairMoveBounds(detail",
        "cat1 playground yarn request interpage dispatch",
    )
    assert "new CustomEvent('neko:idle-cat1-playground-yarn-request'" in interpage_yarn_block
    assert "reason: 'cat1-playground-entry'" in interpage_yarn_block
    assert "via: 'broadcast-channel'" in interpage_yarn_block

    wait_block = _source_slice_between(
        source,
        "function _startNekoIdleCat1PlaygroundDropAfterYarnTargetReady(button?: any, detail?: any)",
        "function _startNekoIdleCat1PlaygroundDrop(button?: any, detail?: any, options: any = {})",
        "cat1 playground yarn wait before drop",
    )
    assert "_requestNekoIdleCat1PlaygroundYarnTarget(detail);" in wait_block
    assert "_setNekoIdleCat1QuestionMarkKeyboardTarget(null);" in wait_block
    assert "_getNekoIdleCat1PairMoveChatTarget()" in wait_block
    assert "restoreChatOnExit: false" in wait_block
    assert "restoreChatOnExit: true" in wait_block
    assert "_startNekoIdleCat1PlaygroundDrop(button, pending.detail);" in wait_block
    assert "window.requestAnimationFrame(poll);" in wait_block
    assert "Date.now() - startedAt >= _NEKO_IDLE_CAT1_PLAYGROUND_YARN_TARGET_WAIT_MS" in wait_block

    presentation_block = _source_slice_between(
        source,
        "function _applyNekoIdleReturnPresentation(button?: any, tier?: any)",
        "function _readNekoAutoGoodbyeVisualTier()",
        "return presentation tier-change cleanup",
    )
    assert "_cancelNekoIdleCat1PlaygroundPendingEntry(button);" in presentation_block
    assert "_clearNekoIdleCat1PlaygroundQuestionBlockClone(button);" in presentation_block

    independent_action_block = _source_slice_between(
        source,
        "function _isNekoIdleCat1IndependentActionActive(button?: any, capability?: any, options: any = {})",
        "function _isAnyNekoIdleCat1IndependentActionActive(capability?: any, options: any = {})",
        "cat1 independent action active",
    )
    assert "_isNekoIdleCat1PlaygroundEntryOrDropActive(button, capability, options)" in independent_action_block

    assert "function _handleIdleCat1PlaygroundYarnRequest(event)" in app_source
    assert "window.addEventListener('neko:idle-cat1-playground-yarn-request', _handleIdleCat1PlaygroundYarnRequest);" in app_source
    assert "function _handleIdleCat1PlaygroundYarnActivate(event)" in app_source
    assert "window.addEventListener('neko:idle-cat1-playground-yarn-activate', _handleIdleCat1PlaygroundYarnActivate);" in app_source
    assert "window.addEventListener('neko:idle-cat1-playground-state', _handleIdleCat1PlaygroundState);" in app_source
    app_block = _source_slice_between(
        app_source,
        "function _handleIdleCat1PlaygroundYarnRequest(event)",
        "function cycleChatSurfaceMode()",
        "cat1 playground yarn request handler",
    )
    assert "setChatSurfaceMode('minimized')" in app_block
    assert "getCurrentChatSurfaceMode() === 'minimized'" in app_block
    assert "window.__NEKO_DESKTOP_RUNTIME__ && detail.via === 'broadcast-channel'" in app_block
    assert "neko:idle-cat1-playground-yarn-activation-ack" in app_block
    assert "detail.restoreChatOnExit !== true" in app_block
    assert "detail.restoreChatOnExit !== true" in app_block
    assert "cat1-playground-entry" not in app_block


def test_model_cat_transition_contract_is_present():
    source = read_js_parts(APP_UI_PATH)
    avatar_source = _read_avatar_ui_buttons_source()

    assert "function playNekoModelCatTransition" in source
    assert "window.playNekoModelCatTransition = rt.playNekoModelCatTransition" in source
    assert "nekoModelCatTransitionActive = null" in source
    assert "function isNekoModelCatTransitionActive(direction = '')" in source
    assert "function reserveNekoModelCatTransition(direction)" in source
    assert "function releaseNekoModelCatTransition(token)" in source
    assert "function isNekoModelCatTransitionTokenCurrent(token: any)" in source
    assert "const goodbyeTransitionToken = rt.reserveNekoModelCatTransition('model-to-cat')" in source
    assert "transitionToken: goodbyeTransitionToken" in source
    assert "rt.releaseNekoModelCatTransition(goodbyeTransitionToken)" in source
    assert "window.isNekoModelCatTransitionActive = rt.isNekoModelCatTransitionActive" in source
    assert "blocked: true" in source
    assert "isNekoModelCatTransitionActive()" in source
    assert "isNekoModelCatTransitionActive('model-to-cat')" in source
    assert "window.isNekoModelCatTransitionActive()" in avatar_source
    assert "data-neko-model-cat-transitioning" in source
    assert "function playModelReturnEnter(container, rect)" in source
    assert "window._nekoModelReturnEnterRect = returnRect || savedRect || null" in source
    assert "consumeModelReturnEnterRect()" in source
    assert "function ensureModelViewportReadyBeforeShowCurrentModel(options = {})" in source
    assert "function restoreReturnBallAfterBlockedModelViewport(event: any)" in source
    assert "function shouldBlockCatToModelTransitionForModelViewport(direction: any)" in source
    assert "const modelViewportReady = await rt.ensureModelViewportReadyBeforeShowCurrentModel({ isCurrent });" in source
    assert "blocked model display because Pet viewport is still return-ball sized" in source
    assert "function setPendingNativeModelViewportRestoreBounds(bounds)" in source
    assert "if (rt.isNativeReturnBallViewportSize(width, height)) {" in source
    assert "const pendingRestoreBounds = restoreBounds || {" in source
    assert "setPendingNativeModelViewportRestoreBounds(pendingRestoreBounds);" in source
    assert "setPendingNativeModelViewportRestoreBounds(finalBounds || {" in source
    assert "bounds.requestedBounds || (" in source
    assert "NEKO_MODEL_CAT_TRANSITION_MODEL_SCALE = 0.38" in source
    assert "function getModelCatTransitionScaleTransform()" in source
    assert "getModelCatTransitionScaleTransform()" in source
    assert "function prepareModelReturnContainer(container, rect, options = {})" in source
    assert "container.style.transform = 'scale(1) translateZ(0)'" in source
    assert "function startModelReturnEnterWait(container: any)" in source
    assert "function waitForModelReturnEnterToSettle()" in source
    assert "resolveModelReturnEnter('cleanup')" in source
    assert "NEKO_MODEL_RETURN_ENTER_TRANSITION = 'opacity 1120ms ease-out, transform 1080ms cubic-bezier(0.22, 1, 0.36, 1)'" in source
    assert "NEKO_MODEL_RETURN_ENTER_CLEANUP_MS = 1160" in source
    assert "NEKO_MODEL_RETURN_CANVAS_FADE_TRANSITION = 'opacity 1.12s ease-out'" in source
    assert "NEKO_MODEL_RETURN_CANVAS_FADE_CLEANUP_MS = 1160" in source
    assert "1450" not in source
    return_enter_block = source[
        source.index("function playModelReturnEnter(container, rect)"):
        source.index("function mergeNekoTransitionAnchorRect(anchorRect: any, coverRect: any)")
    ]
    assert "}, rt.NEKO_MODEL_RETURN_ENTER_CLEANUP_MS)" in return_enter_block
    assert "NEKO_MODEL_RETURN_CANVAS_FADE_CLEANUP_MS" not in return_enter_block
    _assert_source_order(
        return_enter_block,
        "model return enter exposes completion before cleanup",
        "startModelReturnEnterWait(container);",
        "container.style.transform = getModelCatTransitionScaleTransform();",
        "container.style.transform = 'scale(1) translateZ(0)';",
        "window._nekoModelReturnEnterTimer = setTimeout(() => {",
        "resolveModelReturnEnter('cleanup')",
    )
    assert "NEKO_MODEL_GOODBYE_VISUAL_FADE_TRANSITION = 'opacity 240ms ease-in'" in source
    assert "function getActiveModelTransitionRect()" in source
    assert "getModelScreenBounds" in source
    assert "toNekoVirtualTransitionRect" in source
    assert "cropApi.toVirtualRect" in source
    assert "getNekoTransitionVirtualViewportSize" in source
    assert "virtualViewport.width - containerWidth" in source
    assert "virtualViewport.height - containerHeight" in source
    assert "savedGoodbyeRect = rt.toNekoVirtualTransitionRect(r)" in source
    assert "savedGoodbyeRect = savedModelRect || savedGoodbyeRect" in source
    assert "NEKO_MODEL_CAT_REVEAL_BEFORE_SMOKE_HIDE_MS = 48" in source
    assert "NEKO_MODEL_CAT_TRANSITION_DURATION_MS = 850" in source
    assert "NEKO_MODEL_CAT_TRANSITION_LOOP_GUARD_MS = 70" in source
    assert "NEKO_MODEL_CAT_TRANSITION_LOAD_FALLBACK_MS = 1200" in source
    assert "NEKO_MODEL_CAT_TO_MODEL_LOCK_MS = 1120" in source
    assert "function getNekoModelCatOverlayVisibleMs()" in source
    assert "function getNekoModelCatSettleMs(direction: any)" in source
    assert "rt.NEKO_MODEL_CAT_TRANSITION_DURATION_MS - rt.NEKO_MODEL_CAT_TRANSITION_LOOP_GUARD_MS" in source
    assert "overflow: 'hidden'" in source
    assert "borderRadius: '50%'" in source
    assert "NEKO_MODEL_CAT_TRANSITION_EDGE_MASK = 'radial-gradient(circle at center" in source
    assert "rgba(0,0,0,0.18) 72%" in source
    assert "rgba(0,0,0,0) 88%" in source

    assert "function applyNekoTransitionMask(element: any)" in source
    assert "maskImage: rt.NEKO_MODEL_CAT_TRANSITION_EDGE_MASK" in source
    assert "element.style.webkitMaskImage = rt.NEKO_MODEL_CAT_TRANSITION_EDGE_MASK" in source
    assert "element.style.setProperty('-webkit-mask-image', rt.NEKO_MODEL_CAT_TRANSITION_EDGE_MASK)" in source
    assert "function createNekoModelCatTransitionOverlay(rect: any, direction: any, token: any)" in source
    assert "applyNekoTransitionMask(overlay)" in source
    assert "applyNekoTransitionMask(image)" in source
    assert "const ensureOverlayVisible = () => {" in source
    assert "const startVisibleSmokePlayback = () => {" in source
    _assert_source_order(
        source,
        "transition preload ordering",
        "startVisibleSmokePlayback();",
        "preloadImage.src = src",
    )
    assert "parseGifDurationMs" not in source
    assert "getNekoModelCatTransitionDurationMs" not in source
    assert "NEKO_MODEL_CAT_TRANSITION_MIN_SIZE = 260" in source
    assert "NEKO_MODEL_CAT_TRANSITION_MAX_SIZE = 680" in source
    assert "NEKO_MODEL_CAT_TRANSITION_SIZE_FACTOR = 0.86" in source
    assert "Math.round(basis * rt.NEKO_MODEL_CAT_TRANSITION_SIZE_FACTOR)" in source
    transition_rect_block = source[
        source.index("function normalizeNekoTransitionRect(anchorRect: any, container: any, coverRect: any)"):
        source.index("function clearNekoModelCatTransitionOverlay(keepToken = '')")
    ]
    assert "left: Math.round(centerX - size / 2)" in transition_rect_block
    assert "top: Math.round(centerY - size / 2)" in transition_rect_block
    assert "maxLeft" not in transition_rect_block
    assert "maxTop" not in transition_rect_block
    assert "toNekoVirtualTransitionRect(activeReturnButtonContainer.getBoundingClientRect())" in source
    assert "function mergeNekoTransitionAnchorRect(anchorRect: any, coverRect: any)" in source
    assert "const coverRect = options.coverRect || null" in source
    assert "coverRect: window._savedGoodbyeRect || rt.getActiveModelTransitionRect()" in source
    assert "coverRect: window._savedGoodbyeRect || null" in avatar_source
    assert "direction: 'model-to-cat'" in source
    assert "direction: 'cat-to-model'" in source
    assert "return-ball-model-cat-transition-done" in source

    assert "return-ball-model-cat-transition-fallback" in source
    assert "NEKO_MODEL_CAT_TRANSITION_MODEL_EXIT_WAIT_MS" not in source
    assert "dispatchClickEvent();" in source
    assert "window.playNekoModelCatTransition" in avatar_source
    assert "window.dispatchEvent(event);" in avatar_source
    assert "const commitReturn = () => {" in avatar_source
    assert "if (_guardNekoVisitCatReturn(commitReturn)) return true;" in avatar_source
    assert "returnButtonContainer.setAttribute('data-neko-model-cat-transitioning', 'cat-to-model');" not in avatar_source
    # Reveal restarts alternate two URLs so they stay in the HTTP cache.
    assert "nekoModelCatRevealPlaybackToken" not in source
    assert "function nextNekoModelCatRevealPlaybackUrl(src: any)" in source
    assert "function buildNekoModelCatRevealPlaybackUrl(src: any, playbackToken: any)" in source
    assert "url.searchParams.set('reveal'" in source
    assert "function restartNekoModelCatRevealArt(container)" in source
    assert "const isCurrentTransition = () => isNekoModelCatTransitionTokenCurrent(token)" in source
    assert "if (!isCurrentTransition()) return;" in source
    transition_function_block = source[
        source.index("function playNekoModelCatTransition(options = {})"):
        source.index("function resetReturnBallTemporaryStyle(container: any)")
    ]
    _assert_source_order(
        transition_function_block,
        "cat-to-model transition blocks before reserving transition state",
        "if (shouldBlockCatToModelTransitionForModelViewport(direction)) {",
        "reason: 'model-viewport-not-restored'",
        "if (rt.nekoModelCatTransitionActive) {",
        "container.setAttribute('data-neko-model-cat-transitioning', direction);",
    )
    viewport_guard_start = source.index("const modelViewportReady = await rt.ensureModelViewportReadyBeforeShowCurrentModel({ isCurrent });")
    show_current_model_block = source[
        viewport_guard_start:
        source.index("try {", viewport_guard_start)
    ]
    _assert_source_order(
        show_current_model_block,
        "showCurrentModel viewport guard ordering",
        "const modelViewportReady = await rt.ensureModelViewportReadyBeforeShowCurrentModel({ isCurrent });",
        "if (!modelViewportReady.ready) {",
        "            return false;",
    )
    goodbye_reset_index = source.index("// 重置 goodbye 标志")
    assert viewport_guard_start < goodbye_reset_index
    return_handler_guard_start = source.index("let modelDisplayReady = true;")
    return_handler_block = source[
        return_handler_guard_start:
        source.index("await rt.settleReturnedModelBounds(returnModelWasMoved,", return_handler_guard_start)
    ]
    _assert_source_order(
        return_handler_block,
        "return handler stops when model viewport is still shrunken",
        "let modelDisplayReady = true;",
        "modelDisplayReady = await rt.showCurrentModel({ isCurrent: isCurrentReturn, prepareModelForm: true });",
        "if (modelDisplayReady === false) {",
        "                return;",
        "await rt.ensureModelReturnFormReady(returnEnterSequence);",
    )
    return_handler_start = source.index("const handleReturnClick = async (event: any) => {")
    return_handler_full_block = source[
        return_handler_start:
        source.index("await rt.settleReturnedModelBounds(returnModelWasMoved,", return_handler_start)
    ]
    pre_return_guard_start = return_handler_full_block.index("const preReturnViewportReady = await rt.ensureModelViewportReadyBeforeShowCurrentModel({ isCurrent: isCurrentReturn });")
    return_handler_start_block = return_handler_full_block[
        pre_return_guard_start:
        return_handler_full_block.index("const isReturningToPngtuber")
    ]
    _assert_source_order(
        return_handler_start_block,
        "return handler preserves cat state until viewport can restore",
        "const preReturnViewportReady = await rt.ensureModelViewportReadyBeforeShowCurrentModel({ isCurrent: isCurrentReturn });",
        "if (!preReturnViewportReady.ready) {",
        "restoreReturnBallAfterBlockedModelViewport(event);",
        "                    return;",
    )
    assert "window._goodbyeResetClickTimerId = setTimeout(() => {" in source
    assert "const goodbyeStillActive = !!(" in source
    assert "跳过过期的 resetSession" in source
    assert "const hadPendingGoodbyeReset = !!window._goodbyeResetClickTimerId;" in source
    assert "runGoodbyeResetClickIfActive('return-viewport-blocked')" in source
    _assert_source_order(
        return_handler_full_block,
        "return handler neutralizes stale goodbye reset before viewport await",
        "const hadPendingGoodbyeReset = !!window._goodbyeResetClickTimerId;",
        "if (hadPendingGoodbyeReset) {",
        "clearTimeout(window._goodbyeResetClickTimerId);",
        "window._goodbyeResetClickTimerId = null;",
        "if (window._goodbyeHideTimerId) {",
        "clearTimeout(window._goodbyeHideTimerId);",
        "window._goodbyeHideTimerId = null;",
        "const preReturnViewportReady = await rt.ensureModelViewportReadyBeforeShowCurrentModel({ isCurrent: isCurrentReturn });",
    )
    return_handler_after_viewport_guard_block = return_handler_full_block[
        pre_return_guard_start:
    ]
    _assert_source_order(
        return_handler_after_viewport_guard_block,
        "return handler runs goodbye reset cleanup when viewport remains blocked",
        "if (!preReturnViewportReady.ready) {",
        "restoreReturnBallAfterBlockedModelViewport(event);",
        "if (hadPendingGoodbyeReset) {",
        "runGoodbyeResetClickIfActive('return-viewport-blocked');",
        "                    return;",
    )
    assert return_handler_full_block.index("const preReturnViewportReady = await rt.ensureModelViewportReadyBeforeShowCurrentModel({ isCurrent: isCurrentReturn });") < return_handler_full_block.index("window.live2dManager._goodbyeClicked = false;")
    restore_block = source[
        source.index("function restoreReturnBallAfterBlockedModelViewport(event: any)"):
        source.index("// 请她回来按钮（统一处理函数）")
    ]
    assert "String(event && event.type || '')" in restore_block
    assert "document.getElementById(`${match[1]}-return-button-container`)" in restore_block
    assert "rt.revealReturnBallContainer(container, 'return-ball-model-viewport-blocked')" in restore_block
    assert "rt.showReturnBallContainer(container, returnRect)" in restore_block
    settle_block = source[
        source.index("async function settleReturnedModelBounds(shouldSaveWhenUnchanged, options = {})"):
        source.index("function cancelReturnBallReveal(container: any)")
    ]
    _assert_source_order(
        settle_block,
        "return settle waits for model enter animation before snap/save",
        "await waitForModelReturnEnterToSettle();",
        "await rt.waitForAnimationFrames(2);",
        "const mmdManager = getAvatarManager('mmd');",
        "if (mmdManager && mmdManager.currentModel",
        "const vrmManager = getAvatarManager('vrm');",
        "if (vrmManager && vrmManager.currentModel",
        "const live2dManager = getAvatarManager('live2d');",
        "if (live2dManager && isModelContainerVisible('live2d-container')) {",
    )
    viewport_ready_block = source[
        source.index("async function ensureModelViewportReadyBeforeShowCurrentModel(options = {})"):
        source.index("// --- showCurrentModel ---")
    ]
    _assert_source_order(
        viewport_ready_block,
        "model viewport guard blocks raw return-ball viewport without trusting invalid target",
        "if (!restoreBounds) {",
        "rt.isNativeReturnBallViewportSize(window.innerWidth, window.innerHeight)",
        "                    ready: false,",
        "return { ready: true, skipped: true };",
    )

    transition_promise_start = source.index("const transitionPromise = new Promise((resolve) => {")
    transition_promise_block = source[
        transition_promise_start:
        source.index("if (rt.nekoModelCatTransitionActive && rt.nekoModelCatTransitionActive.token === token)", transition_promise_start)
    ]
    assert "const startTransitionPlayback = () => {" in transition_promise_block
    assert "const preloadImage = new Image()" in transition_promise_block
    assert "preloadImage.addEventListener('load'" in transition_promise_block
    assert "preloadImage.addEventListener('error'" in transition_promise_block
    assert "document.body.appendChild(overlay);" in transition_promise_block
    assert "image.removeAttribute('src')" not in transition_promise_block
    assert "imageLoadFallbackTimer = setTimeout" in transition_promise_block
    assert "image.src = src;" in transition_promise_block
    _assert_source_order(
        transition_promise_block,
        "transition playback scheduling",
        "image.src = src;",
        "playbackStartedAt = getNekoTransitionNowMs();",
        "scheduleTransitionTimers(resolve);",
    )

    reveal_active_block = source[
        source.index("const revealActiveReturnBall = (reason: any) => {"):
        source.index("requestAnimationFrame(() => {", source.index("const revealActiveReturnBall = (reason: any) => {"))
    ]
    assert reveal_active_block.index("rt.restartNekoModelCatRevealArt(activeReturnButtonContainer)") < reveal_active_block.index("rt.revealReturnBallContainer(activeReturnButtonContainer, reason)")


def test_goodbye_idle_breathing_ball_shape_contract_is_present():
    app_ui_source = read_js_parts(APP_UI_PATH)
    avatar_source = _read_avatar_ui_buttons_source()
    css_source = INDEX_CSS_PATH.read_text(encoding="utf-8")

    assert "NEKO_GOODBYE_IDLE_APPEARANCE_BALL = 'ball'" in app_ui_source
    assert "NEKO_GOODBYE_IDLE_BALL_ASSET = '/static/icons/expand_icon_off_ball.png'" in app_ui_source
    assert "window.getNekoGoodbyeIdleAppearance = getNekoGoodbyeIdleAppearance" in app_ui_source
    assert "window.addEventListener('neko:goodbye-idle-appearance'" in app_ui_source
    assert "function applyGoodbyeIdleAppearanceToReturnButton" in app_ui_source
    assert "function getRestorableNekoIdleReturnTier(fallbackTier = '')" in app_ui_source
    assert "appearance: appearance" in app_ui_source
    assert "return-ball-legacy-ball" in app_ui_source
    assert "rt.getReturnButtonAppearance(activeReturnButtonContainer) === rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL" in app_ui_source
    appearance_block = _source_slice_between(
        app_ui_source,
        "function applyGoodbyeIdleAppearanceToReturnButton",
        "function syncGoodbyeIdleAppearanceForReturnButtons",
        "goodbye idle appearance application",
    )
    assert "chat-minimized-yarn-ball.png" not in appearance_block
    assert "art.src = rt.NEKO_GOODBYE_IDLE_BALL_ASSET;" in appearance_block
    assert "art.setAttribute('aria-hidden', 'true')" in appearance_block
    assert "art.src = art.dataset.nekoGoodbyeIdleCatSrc;" in appearance_block
    assert "button.dataset.nekoGoodbyeIdleCatTier = getRestorableNekoIdleReturnTier(" in appearance_block
    assert "const restoredTier = getRestorableNekoIdleReturnTier(button && button.dataset.nekoGoodbyeIdleCatTier);" in appearance_block
    assert "if (!button.dataset.nekoGoodbyeIdleCatTier)" not in appearance_block
    app_auto_goodbye_listener_block = _source_slice_between(
        app_ui_source,
        "window.addEventListener('neko:auto-goodbye:state-change'",
        "window.addEventListener('neko:goodbye-idle-appearance'",
        "app auto goodbye visual tier listener",
    )
    _assert_source_order(
        app_auto_goodbye_listener_block,
        "breathing ball state change sends one desktop bridge payload",
        "const container = rt.getVisibleIdleReturnBallContainer();",
        "if (getNekoGoodbyeIdleAppearance() === rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {",
        "syncGoodbyeIdleAppearanceForReturnButtons('goodbye-idle-appearance-visual-tier');",
        "return;\n        }\n        if (container && container.__nekoLive2DPeekEdgeAnchor) {",
        "rt.scheduleIdleReturnBallDesktopBridge(",
    )
    dispatch_return_ball_block = _source_slice_between(
        app_ui_source,
        "function dispatchReturnBallClick()",
        "function markDragPointerActivity()",
        "desktop return ball click dispatch",
    )
    _assert_source_order(
        dispatch_return_ball_block,
        "desktop return ball skips cat smoke in ball appearance",
        "const dispatchClickEvent = () => {",
        "if (rt.getReturnButtonAppearance(container) === rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {",
        "dispatchClickEvent();",
        "return;\n            }\n            rt.playNekoModelCatTransition({",
        "rt.playNekoModelCatTransition({",
    )

    assert "_NEKO_GOODBYE_IDLE_APPEARANCE_BALL = 'ball'" in avatar_source
    assert "function _isNekoGoodbyeIdleBallButton(button?: any)" in avatar_source
    assert "function _stopNekoGoodbyeIdleBallCatSounds()" in avatar_source
    assert "window.addEventListener('neko:goodbye-idle-appearance'" in avatar_source
    dispatch_click_block = _source_slice_between(
        avatar_source,
        "function _dispatchNekoIdleReturnClickFromButton(button?: any)",
        "function _handleNekoIdleCat1PlaygroundCatClick(button?: any, event?: any)",
        "return click dispatch skips cat transition in ball appearance",
    )
    assert "!_isNekoGoodbyeIdleBallButton(button)" in dispatch_click_block
    auto_goodbye_listener_block = _source_slice_between(
        avatar_source,
        "window.addEventListener('neko:auto-goodbye:state-change', (event?: any) => {",
        "window.addEventListener('neko:goodbye-idle-appearance'",
        "auto goodbye visual tier listener",
    )
    _assert_source_order(
        auto_goodbye_listener_block,
        "breathing ball state change mutes cat sounds before syncing buttons",
        "if (_getNekoGoodbyeIdleAppearance() === _NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {",
        "_stopNekoGoodbyeIdleBallCatSounds();",
        "_syncAllNekoIdleReturnButtons(detail.tier);\n            return;",
        "_syncNekoIdleSleepSoundForTier(detail.tier);",
    )

    assert '[data-neko-goodbye-idle-appearance="ball"]' in css_source
    assert "nekoGoodbyeIdleBallBreathing" in css_source
    ball_button_block = _extract_css_block(
        css_source,
        '.neko-idle-return-button-container[data-neko-goodbye-idle-appearance="ball"] > .neko-idle-return-btn',
    )
    ball_art_block = _extract_css_block(
        css_source,
        '.neko-idle-return-button-container[data-neko-goodbye-idle-appearance="ball"] .neko-idle-return-art',
    )
    assert "background: transparent;" in ball_button_block
    assert "animation: nekoGoodbyeIdleBallBreathing 2000ms ease-in-out infinite;" in ball_button_block
    assert "display: block !important;" in ball_art_block
    assert "object-fit: contain;" in ball_art_block
    assert '[data-neko-goodbye-idle-appearance="ball"] > .neko-idle-return-btn::before' not in css_source
    assert '[data-neko-goodbye-idle-appearance="ball"] > .neko-idle-return-btn::after' in css_source


def test_pngtuber_return_restores_pointer_events():
    source = read_js_parts(APP_UI_PATH)
    branch = source[
        source.index("} else if (effectiveModelType === 'pngtuber') {"):
        source.index("const live2dContainerPngtuber = document.getElementById('live2d-container');")
    ]

    assert "prepareModelReturnContainer(pngtuberContainer, modelReturnEnterRect, { clearPointerEvents: true });" in branch
    assert "pngtuberContainer.style.setProperty('pointer-events', 'none', 'important');" in branch
    assert "pngtuberContainer.querySelectorAll<HTMLElement>('.pngtuber-image').forEach((pngtuberImage) => {" in branch
    assert "pngtuberImage.style.removeProperty('transition');" in branch
    assert "pngtuberImage.style.removeProperty('opacity');" in branch
    assert "pngtuberImage.style.setProperty('visibility', 'visible', 'important');" in branch
    assert "pngtuberImage.style.setProperty('pointer-events', 'auto');" in branch
    assert "pngtuberImage.style.setProperty('pointer-events', 'auto', 'important');" not in branch
    assert "pngtuberContainer.style.setProperty('pointer-events', 'auto', 'important');" not in branch


def test_pngtuber_return_replays_model_enter_animation_after_preparing_container():
    source = read_js_parts(APP_UI_PATH)
    branch = source[
        source.index("} else if (effectiveModelType === 'pngtuber') {"):
        source.index("const live2dContainerPngtuber = document.getElementById('live2d-container');")
    ]

    assert "const modelReturnEnterRect = pngtuberContainer ? rt.consumeModelReturnEnterRect() : null;" in branch
    assert branch.count("consumeModelReturnEnterRect()") == 1
    assert branch.index("await (window.loadPNGTuberAvatar as any)(pngtuberConfig, { isCurrent });") < branch.index("const modelReturnEnterRect = pngtuberContainer ? rt.consumeModelReturnEnterRect() : null;")
    assert "prepareModelReturnContainer(pngtuberContainer, modelReturnEnterRect, { clearPointerEvents: true });" in branch
    assert "if (modelReturnEnterRect || (options.prepareModelForm === true && !rt.shouldAnimateModelCatTransition())) {" in branch
    assert "playModelReturnEnter(pngtuberContainer, modelReturnEnterRect);" in branch
    assert branch.index("prepareModelReturnContainer(pngtuberContainer, modelReturnEnterRect, { clearPointerEvents: true });") < branch.index("playModelReturnEnter(pngtuberContainer, modelReturnEnterRect);")


def test_pngtuber_show_without_return_rect_clears_prepared_inline_opacity():
    # prepareModelReturnContainer leaves inline opacity:1 / transition:none when there is
    # no return rect. Inline opacity outranks #pngtuber-container.locked-hover-fade, so the
    # locked hover fade only works if the no-rect path clears both (flush first so the
    # minimized -> visible snap does not animate).
    source = read_js_parts(APP_UI_PATH)
    branch = source[
        source.index("} else if (effectiveModelType === 'pngtuber') {"):
        source.index("const live2dContainerPngtuber = document.getElementById('live2d-container');")
    ]

    enter_call = branch.index("playModelReturnEnter(pngtuberContainer, modelReturnEnterRect);")
    no_rect_branch = branch[
        branch.index("} else {", enter_call):
        branch.index("pngtuberContainer.style.setProperty('pointer-events', 'none', 'important');")
    ]
    flush = no_rect_branch.index("void pngtuberContainer.offsetWidth;")
    assert flush < no_rect_branch.index("pngtuberContainer.style.removeProperty('transition');")
    assert flush < no_rect_branch.index("pngtuberContainer.style.removeProperty('opacity');")


def test_return_button_idle_tier_styles_are_present():
    source = INDEX_CSS_PATH.read_text(encoding="utf-8")
    app_ui_source = read_js_parts(APP_UI_PATH)

    assert '.neko-idle-return-btn[data-neko-idle-tier="cat2"]' in source
    assert '.neko-idle-return-btn[data-neko-idle-tier="cat3"]' in source
    assert '.neko-idle-return-btn.is-cat1-facing-right' in source
    assert '.neko-idle-return-btn.is-cat1-edge-peek-left > .neko-idle-return-art' in source
    assert '.neko-idle-return-btn.is-cat1-edge-peek-right > .neko-idle-return-art' in source
    assert '.neko-idle-return-btn.is-cat1-edge-peek-top > .neko-idle-return-art' in source
    assert '.neko-idle-return-btn.is-cat1-edge-peek-bottom > .neko-idle-return-art' in source
    assert '.neko-idle-return-btn.is-cat1-edge-peek-top-left > .neko-idle-return-art' in source
    assert '.neko-idle-return-btn.is-cat1-edge-peek-top-right > .neko-idle-return-art' in source
    assert '.neko-idle-return-btn.is-cat1-edge-peek-bottom-left > .neko-idle-return-art' in source
    assert '.neko-idle-return-btn.is-cat1-edge-peek-bottom-right > .neko-idle-return-art' in source
    assert "--neko-idle-return-edge-transform: rotate(0deg);" in source
    assert "--neko-idle-return-edge-transform: rotate(60deg);" in source
    assert "--neko-idle-return-edge-transform: rotate(-60deg);" in source
    assert "--neko-idle-return-edge-transform: rotate(180deg);" in source
    assert "--neko-idle-return-edge-transform: rotate(120deg);" in source
    assert "--neko-idle-return-edge-transform: rotate(240deg);" in source
    assert "--neko-idle-return-edge-visual-shift-y: 0px;" in source
    assert "top: var(--neko-idle-return-edge-visual-shift-y);" in source
    assert "transform: var(--neko-idle-return-facing-transform) var(--neko-idle-return-edge-transform);" in source
    assert "function _getNekoIdleCat1EdgePeekVisualShiftY" in app_ui_source
    assert "actualBoundsOffset" in app_ui_source
    assert "placement.visualShiftY" in app_ui_source
    assert "art.style.setProperty('--neko-idle-return-edge-visual-shift-y'" in app_ui_source
    assert "art.style.removeProperty('--neko-idle-return-edge-visual-shift-y')" in app_ui_source
    assert "button.style.setProperty('--neko-idle-return-edge-visual-shift-y'" not in app_ui_source
    assert "--neko-idle-return-edge-visual-shift-y:-30px" not in app_ui_source


def test_cat1_edge_peek_only_applies_after_drag_release():
    source = _read_avatar_ui_buttons_source()
    app_ui_source = read_js_parts(APP_UI_PATH)

    assert "_NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO = 0.025" in source
    assert "_NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO = 0.4" in source
    assert "NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO = 0.025" in app_ui_source
    assert "NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO = 0.4" in app_ui_source
    for class_name in (
        "is-cat1-edge-peek-left",
        "is-cat1-edge-peek-right",
        "is-cat1-edge-peek-top",
        "is-cat1-edge-peek-bottom",
        "is-cat1-edge-peek-top-left",
        "is-cat1-edge-peek-top-right",
        "is-cat1-edge-peek-bottom-left",
        "is-cat1-edge-peek-bottom-right",
    ):
        assert class_name in source
        assert class_name in app_ui_source

    placement_block = _source_slice_between(
        source,
        "function _getNekoIdleCat1EdgePeekPlacement(left?: any, top?: any, width?: any, height?: any, viewportWidth?: any, viewportHeight?: any)",
        "function _applyNekoIdleCat1EdgePeek(container?: any, placement?: any)",
        "cat1 edge peek placement",
    )
    _assert_source_order(
        placement_block,
        "cat1 edge peek top corner priority",
        "const centerX = currentLeft + w / 2;",
        "if (nearTop) {",
        "if (nearLeft || centerX <= w) edge = 'top-left';",
        "else if (nearRight || centerX >= viewportW - w) edge = 'top-right';",
        "else edge = 'top';",
        "} else if (nearBottom) {",
        "if (nearLeft || centerX <= w) edge = 'bottom-left';",
        "else if (nearRight || centerX >= viewportW - w) edge = 'bottom-right';",
        "else edge = 'bottom';",
        "} else if (nearLeft) {",
        "edge = 'left';",
    )
    assert "const horizontalThreshold = w * _NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO;" in placement_block
    assert "const verticalThreshold = h * _NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO;" in placement_block
    assert "const hiddenX = w * _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO;" in placement_block
    assert "const hiddenY = h * _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO;" in placement_block
    assert "nextLeft = -hiddenX;" in placement_block
    assert "nextLeft = viewportW - w + hiddenX;" in placement_block
    assert "nextTop = -hiddenY;" in placement_block
    assert "nextTop = viewportH - h + hiddenY;" in placement_block
    assert "const centerX = currentLeft + w / 2;" in app_ui_source
    assert "if (nearLeft || centerX <= w) edge = 'top-left';" in app_ui_source
    assert "else if (nearRight || centerX >= viewportW - w) edge = 'top-right';" in app_ui_source
    assert "if (nearLeft || centerX <= w) edge = 'bottom-left';" in app_ui_source
    assert "else if (nearRight || centerX >= viewportW - w) edge = 'bottom-right';" in app_ui_source

    edge_apply_block = _source_slice_between(
        source,
        "function _applyNekoIdleCat1EdgePeekAfterDrag(container?: any, left?: any, top?: any, viewportWidth?: any, viewportHeight?: any)",
        "function _restoreNekoIdleCat1EdgePeekBeforeDrag(container?: any)",
        "cat1 edge peek apply after drag",
    )
    assert "if (!container || !_isNekoIdleCat1EdgePeekEligible(container)) return false;" in edge_apply_block
    assert "_getNekoIdleCat1EdgePeekPlacement(left, top, w, h, viewportWidth, viewportHeight)" in edge_apply_block
    assert "EDGE_PEEK_AFTER_DRAG" not in edge_apply_block
    assert "_dispatchNekoIdleCat1EdgePeekAfterDragObservation" not in edge_apply_block
    assert "function _isNekoIdleCat1EdgePeekActive(containerOrButton?: any)" in source
    assert "function _isNekoIdleCat1TransferredPeekAnchorActive(containerOrButton?: any)" in source
    assert "function _isNekoIdleCat1MovementAnchored(containerOrButton?: any)" in source
    assert "function _getNekoIdleCat1EdgePeekActiveEdge(containerOrButton?: any)" in source
    assert "function _reclampNekoIdleCat1EdgePeekToViewport(containerOrButton?: any)" in source
    assert "return button.classList.contains(className);" in source
    assert "function _clearNekoIdleCat1EdgePeekForTierExit(container?: any)" in source

    clear_edge_block = _source_slice_between(
        source,
        "function _clearNekoIdleCat1EdgePeek(containerOrButton?: any)",
        "function _isNekoIdleCat1EdgePeekActive(containerOrButton?: any)",
        "cat1 edge peek clear",
    )
    _assert_source_order(
        clear_edge_block,
        "cat1 edge peek clear owns the visual shift lifecycle",
        "button.classList.remove(className);",
        "button.querySelector('.neko-idle-return-art');",
        "art.style.removeProperty('--neko-idle-return-edge-visual-shift-y');",
        "_syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);",
    )

    edge_active_block = _source_slice_between(
        source,
        "function _isNekoIdleCat1EdgePeekActive(containerOrButton?: any)",
        "function _getNekoIdleCat1EdgePeekActiveEdge(containerOrButton?: any)",
        "cat1 edge peek active predicate",
    )
    assert "_NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES.some" in edge_active_block
    assert "data-neko-live2d-peek-anchor" not in edge_active_block

    transferred_anchor_block = _source_slice_between(
        source,
        "function _isNekoIdleCat1TransferredPeekAnchorActive(containerOrButton?: any)",
        "function _isNekoIdleCat1MovementAnchored(containerOrButton?: any)",
        "transferred live2d peek anchor predicate",
    )
    assert "data-neko-live2d-peek-anchor" in transferred_anchor_block
    assert "_NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES" not in transferred_anchor_block

    movement_anchor_block = _source_slice_between(
        source,
        "function _isNekoIdleCat1MovementAnchored(containerOrButton?: any)",
        "function _dispatchNekoIdleCat1EdgePeekAfterDragObservation(containerOrButton?: any)",
        "cat1 movement anchor predicate",
    )
    _assert_source_order(
        movement_anchor_block,
        "cat1 movement anchor combines but does not merge edge states",
        "_isNekoIdleCat1EdgePeekActive(containerOrButton)",
        "_isNekoIdleCat1TransferredPeekAnchorActive(containerOrButton)",
    )
    assert source.count("_isNekoIdleCat1MovementAnchored(") == 8
    assert source.count("_isNekoIdleCat1TransferredPeekAnchorActive(") == 2

    edge_observation_block = _source_slice_between(
        source,
        "function _dispatchNekoIdleCat1EdgePeekAfterDragObservation(containerOrButton?: any)",
        "function _isNekoIdleCat1EdgePeekEligible(containerOrButton?: any)",
        "cat1 edge peek drag observation",
    )
    _assert_source_order(
        edge_observation_block,
        "cat1 edge peek drag observation retains its detail contract",
        "const edge = _getNekoIdleCat1EdgePeekActiveEdge(button);",
        "if (!button || !edge) return false;",
        "_NEKO_CAT_IDLE_OBSERVATION_TYPES.EDGE_PEEK_AFTER_DRAG",
        "source: 'return-ball'",
        "tier: button.getAttribute('data-neko-idle-tier')",
        "reason: 'drag-edge-peek'",
        "edge: edge",
        "return true;",
    )
    assert "data-neko-live2d-peek-anchor" not in edge_observation_block
    assert source.count("_dispatchNekoIdleCat1EdgePeekAfterDragObservation(") == 2

    apply_edge_block = _source_slice_between(
        source,
        "function _applyNekoIdleCat1EdgePeek(container?: any, placement?: any)",
        "function _applyNekoIdleCat1EdgePeekAfterDrag(container?: any, left?: any, top?: any, viewportWidth?: any, viewportHeight?: any)",
        "cat1 edge peek apply",
    )
    _assert_source_order(
        apply_edge_block,
        "cat1 edge peek cancels queued automatic movement",
        "button.classList.add(`is-cat1-edge-peek-${placement.edge}`);",
        "_cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });",
        "container.style.left = `${placement.left}px`;",
    )

    edge_reclamp_block = _source_slice_between(
        source,
        "function _reclampNekoIdleCat1EdgePeekToViewport(containerOrButton?: any)",
        "function _restoreNekoIdleCat1EdgePeekBeforeDrag(container?: any)",
        "cat1 edge peek viewport reclamp",
    )
    _assert_source_order(
        edge_reclamp_block,
        "cat1 edge peek viewport reclamp preserves the active edge",
        "const edge = _getNekoIdleCat1EdgePeekActiveEdge(button);",
        "const virtualViewport = _getNekoDesktopVirtualViewportSize();",
        "const viewportW = Math.max(w, virtualViewport.width || 0);",
        "const viewportH = Math.max(h, virtualViewport.height || 0);",
        "const nextLeft = edge.includes('left')",
        "? -hiddenX",
        "? viewportW - w + hiddenX",
        ": _clampNekoIdleCat1EdgePeekCoordinate(currentLeft, 0, viewportW - w));",
        "const nextTop = edge.includes('top')",
        "? -hiddenY",
        "? viewportH - h + hiddenY",
        ": _clampNekoIdleCat1EdgePeekCoordinate(currentTop, 0, viewportH - h));",
    )
    _assert_source_order(
        edge_reclamp_block,
        "cat1 edge peek viewport reclamp rewrites fixed position",
        "container.style.left = `${Math.round(nextLeft)}px`;",
        "container.style.top = `${Math.round(nextTop)}px`;",
        "container.style.right = '';",
        "container.style.bottom = '';",
        "container.style.transform = 'none';",
    )

    finish_drag_block = _source_slice_between(
        source,
        "const finishDragState = (moved?: any, safetyToken?: any, suppressClick: any = moved) => {",
        "const resetDragStateAfterMissingEnd = (safetyToken?: any) => {",
        "return button drag finish",
    )
    regular_finish_block = finish_drag_block.split(
        "if (!dragActivityFacts) {", 1
    )[1].split("return;", 1)[1]
    _assert_source_order(
        regular_finish_block,
        "cat1 edge peek before drag-end event",
        "if (moved) {",
        "const finalLeft = parseFloat(container.style.left);",
        "const finalTop = parseFloat(container.style.top);",
        "_applyNekoIdleCat1EdgePeekAfterDrag(",
        "Number.isFinite(finalLeft) ? finalLeft : containerStartX,",
        "Number.isFinite(finalTop) ? finalTop : containerStartY,",
        "container.setAttribute('data-dragging', 'false');",
        "const dispatchLeft = parseFloat(container.style.left);",
        "const dispatchTop = parseFloat(container.style.top);",
        "_dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-end'",
        "Number.isFinite(dispatchLeft) ? dispatchLeft : containerStartX",
        "Number.isFinite(dispatchTop) ? dispatchTop : containerStartY",
    )

    journey_sync_block = _source_slice_between(
        source,
        "function _syncNekoIdleCat1Journey(button?: any, tier?: any)",
        "function _pauseNekoIdleCat1Journey(button?: any)",
        "cat1 journey sync",
    )
    _assert_source_order(
        journey_sync_block,
        "cat1 movement anchors block automatic walk",
        "if (!button) return;",
        "if (_isNekoIdleCat1MovementAnchored(button)) {",
        "_cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });",
        "if (_isNekoIdleCompactSurfaceDragging()) return;",
    )
    assert (
        "_cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });\n"
        "        return;\n"
        "    }\n"
        "    if (_isNekoIdleCompactSurfaceDragging()) return;"
    ) in journey_sync_block

    walk_start_block = _source_slice_between(
        source,
        "function _startNekoIdleCat1Walk(button?: any, target?: any)",
        "function _scheduleNekoIdleCat1WalkStart(button?: any, target?: any)",
        "cat1 walk start",
    )
    _assert_source_order(
        walk_start_block,
        "cat1 movement anchors block already queued walk start",
        "if (!state) return;",
        "if (_isNekoIdleCat1MovementAnchored(button)) {",
        "_cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });",
    )
    assert (
        "_cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });\n"
        "        return;\n"
        "    }\n"
        "    if (_isNekoIdleReturnDragActionActive(button)) return;"
    ) in walk_start_block

    schedule_walk_block = _source_slice_between(
        source,
        "function _scheduleNekoIdleCat1WalkStart(button?: any, target?: any)",
        "function _canScheduleNekoIdleCat1PairMove(button?: any, state?: any)",
        "cat1 walk scheduling",
    )
    _assert_source_order(
        schedule_walk_block,
        "cat1 movement anchors block new walk scheduling",
        "if (!state || state.paused) return;",
        "if (_isNekoIdleCat1MovementAnchored(button)) {",
        "_cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });",
    )
    assert (
        "_cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });\n"
        "        return;\n"
        "    }\n"
        "    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;"
    ) in schedule_walk_block

    pair_move_prepare_block = _source_slice_between(
        source,
        "function _prepareNekoIdleCat1PairMoveStart(button?: any, state?: any)",
        "function _canScheduleNekoIdleCat1PairMove(button?: any, state?: any)",
        "cat1 pair move preparation gate",
    )
    _assert_source_order(
        pair_move_prepare_block,
        "cat1 movement anchors block pair move preparation",
        "if (!button || !state || state.paused || state.pairMovePlan || state.pairMoveFrame) return;",
        "if (_isNekoIdleCat1MovementAnchored(button)) return;",
        "if (_isNekoIdleCat1IndependentActionActive(button)) return;",
    )

    pair_move_gate_block = _source_slice_between(
        source,
        "function _canScheduleNekoIdleCat1PairMove(button?: any, state?: any)",
        "function _finishNekoIdleCat1PairMove(button?: any)",
        "cat1 pair move scheduling gate",
    )
    _assert_source_order(
        pair_move_gate_block,
        "cat1 movement anchors block random pair move scheduling",
        "if (!button || !state || state.paused || state.pairMovePlan || state.pairMoveFrame) return false;",
        "if (_isNekoIdleCat1MovementAnchored(button)) return false;",
        "const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;",
    )

    start_pair_move_block = _source_slice_between(
        source,
        "function _startNekoIdleCat1PairMove(button?: any, ..._extraArgs: any[])",
        "function _refreshNekoIdleCat1Observer",
        "cat1 pair move start",
    )
    _assert_source_order(
        start_pair_move_block,
        "cat1 movement anchors block already queued pair move",
        "const isCatMindRun = catMindRunOptions.source === 'cat_mind';",
        "if (!isCatMindRun) return false;",
        "const state = _getNekoIdleCat1Journey(button);",
        "if (_isNekoIdleCat1MovementAnchored(button)) {",
        "_cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });",
    )
    assert (
        "_cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });\n"
        "        return false;\n"
        "    }\n"
        "    if (!state || !_canScheduleNekoIdleCat1PairMove(button, state)) {"
    ) in start_pair_move_block

    journey_schedule_block = _source_slice_between(
        source,
        "function _scheduleNekoIdleCat1JourneySync(button?: any)",
        "function _pauseNekoIdleCat1Journey(button?: any)",
        "cat1 journey sync scheduling",
    )
    _assert_source_order(
        journey_schedule_block,
        "cat1 movement anchors block queued journey sync while only cat edge peek reclamps",
        "if (_isNekoIdleCat1MovementAnchored(button)) {",
        "if (_isNekoIdleCat1EdgePeekActive(button)) {",
        "_reclampNekoIdleCat1EdgePeekToViewport(button);",
        "_cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });",
        "const state = _getNekoIdleCat1Journey(button);",
        "if (!state || state.syncFrame) return;",
    )
    assert (
        "if (_isNekoIdleCat1MovementAnchored(button)) {\n"
        "        if (_isNekoIdleCat1EdgePeekActive(button)) {\n"
        "            _reclampNekoIdleCat1EdgePeekToViewport(button);\n"
        "        }\n"
        "        _cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });\n"
        "        return;\n"
        "    }\n"
        "    const state = _getNekoIdleCat1Journey(button);\n"
        "    if (!state || state.syncFrame) return;\n"
        "    if (_isNekoIdleCompactSurfaceDragging() || avatarBaseState.compactSurfaceSettleTimer) return;"
    ) in journey_schedule_block
    assert journey_schedule_block.count("_reclampNekoIdleCat1EdgePeekToViewport(button);") == 1

    drag_start_block = _source_slice_between(
        source,
        "const handleStart = (clientX?: any, clientY?: any, pointerType: any = 'mouse', sourceEvent: any = null, startPoint: any = null) => {",
        "const handleEnd = () => {",
        "return button drag start",
    )
    _assert_source_order(
        drag_start_block,
        "cat1 edge peek clears before drag",
        "_restoreNekoIdleCat1EdgePeekBeforeDrag(container);",
        "_dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-start', {",
        "dragSessionId: safetyToken",
    )

    presentation_block = _source_slice_between(
        source,
        "function _applyNekoIdleReturnPresentation(button?: any, tier?: any)",
        "function _readNekoAutoGoodbyeVisualTier()",
        "return presentation",
    )
    assert "if (normalizedTier !== _NEKO_IDLE_TIER_CAT1) {" in presentation_block
    assert "_clearNekoIdleCat1EdgePeekForTierExit(container);" in presentation_block

    tier_exit_block = _source_slice_between(
        source,
        "function _clearNekoIdleCat1EdgePeekForTierExit(container?: any)",
        "function _getNekoIdleCat1RapidDragAssetUrl(button?: any, tier?: any)",
        "cat1 edge peek tier exit",
    )
    _assert_source_order(
        tier_exit_block,
        "cat1 edge peek tier exit clamps the non-cat1 position on-screen",
        "const wasEdgePeekActive = _isNekoIdleCat1EdgePeekActive(container);",
        "_clearNekoIdleCat1EdgePeek(container);",
        "if (!wasEdgePeekActive) return;",
        "const w = container.offsetWidth || 64;",
        "const virtualViewport = _getNekoDesktopVirtualViewportSize();",
        "const viewportW = Math.max(w, virtualViewport.width || 0);",
        "container.style.left = `${Math.round(_clampNekoIdleCat1EdgePeekCoordinate(currentLeft, 0, viewportW - w))}px`;",
        "container.style.top = `${Math.round(_clampNekoIdleCat1EdgePeekCoordinate(currentTop, 0, viewportH - h))}px`;",
    )

    manual_move_block = _source_slice_between(
        source,
        "window.addEventListener('neko:return-ball-manual-move', (event?: any) => {",
        "window.addEventListener('neko:idle-chat-minimized-state'",
        "return-ball manual move handler",
    )
    _assert_source_order(
        manual_move_block,
        "cat1 edge peek dispatches one shared drag-end observation before cancelling movement",
        "if (detail.reason === 'return-ball-drag-end') {",
        "_finishNekoIdleReturnDragActionForContainer(detail.container);",
        "if (_isNekoIdleCat1EdgePeekActive(detail.container)) {",
        "const dragMoved = [",
        "detail.movedDistancePx,",
        "detail.displacementPx,",
        "detail.pathDistancePx",
        "].some((distance?: any) => Number(distance) > 0);",
        "if (detail.dragCancelled !== true && dragMoved) {",
        "_dispatchNekoIdleCat1EdgePeekAfterDragObservation(detail.container);",
        "_cancelNekoIdleCat1JourneyForContainer(detail.container, {",
        "resetArt: false,",
        "preserveObservers: true",
        "_updateNekoIdleCat1CompactTopEdgeRearmAfterManualMove(detail.container);",
    )
    assert manual_move_block.count("_dispatchNekoIdleCat1EdgePeekAfterDragObservation(detail.container);") == 1
    assert (
        "_cancelNekoIdleCat1JourneyForContainer(detail.container, {\n"
        "                    resetArt: false,\n"
        "                    preserveObservers: true\n"
        "                });\n"
        "                return;\n"
        "            }\n"
        "            const compactTopEdgeRearmState = _updateNekoIdleCat1CompactTopEdgeRearmAfterManualMove(detail.container);"
    ) in manual_move_block

    native_finish_block = _source_slice_between(
        app_ui_source,
        "async function finishDrag(screenX: any, screenY: any, finishOptions?: any)",
        "function isThoughtBubbleEventTarget(event: any) {",
        "native return-ball drag finish",
    )
    _assert_source_order(
        native_finish_block,
        "native cat1 edge peek before desktop drag end",
        "const placement = rt.isNekoIdleCat1EdgePeekEligible(container)",
        "if (!rt.applyNekoIdleCat1EdgePeek(container, placement)) {",
        "rt.scheduleIdleReturnBallDesktopBridge('return-ball-drag-end', container);",
    )
    assert "getNekoIdleCat1EdgePeekPlacement(" in native_finish_block

    native_begin_block = _source_slice_between(
        app_ui_source,
        "function beginDrag(screenX: any, screenY: any, event?: any)",
        "function updateDrag(screenX: any, screenY: any, sourcePoint: any = null)",
        "native return-ball drag start",
    )
    _assert_source_order(
        native_begin_block,
        "native return-ball drag start restores edge peek before dispatch",
        "const dragStarted = window.nekoPetDrag.start(screenX, screenY);",
        "rt.restoreNekoIdleCat1EdgePeekBeforeDrag(container);",
        "window.dispatchEvent(new CustomEvent('neko:return-ball-manual-move', {",
        "state.isDragging = true;",
    )


def test_model_goodbye_exit_shrinks_in_place_instead_of_sliding_right():
    source = INDEX_CSS_PATH.read_text(encoding="utf-8")
    app_ui_source = read_js_parts(APP_UI_PATH)

    assert "translateX(300px)" not in source
    assert "#live2d-container.minimized" in source
    assert "#vrm-container.minimized" in source
    assert "#mmd-container.minimized" in source
    assert "transform: scale(0.38) translateZ(0);" in source
    assert "--neko-model-opacity-transition: opacity 280ms ease-in;" in source
    assert "--neko-model-transform-transition: transform 400ms cubic-bezier(0.22, 1, 0.36, 1);" in source
    assert "--neko-model-visibility-delay: 400ms;" in source
    assert "transition: var(--neko-model-opacity-transition), var(--neko-model-transform-transition)" in source
    assert "height 0ms var(--neko-model-visibility-delay)" in source
    assert "transform-origin: var(--neko-model-exit-origin-x, 50%) var(--neko-model-exit-origin-y, 50%);" in source
    assert source.count("transform-origin: var(--neko-model-exit-origin-x, 50%) var(--neko-model-exit-origin-y, 50%);") >= 3
    assert "function setModelExitTransformOrigin(container: any, rect: any)" in app_ui_source
    assert "function playModelGoodbyeExit(container, rect)" in app_ui_source
    assert "function applyModelGoodbyeVisualFade(container: any, options: Record<string, any> = {})" in app_ui_source
    assert "visualLayer.style.transition = rt.NEKO_MODEL_GOODBYE_VISUAL_FADE_TRANSITION" in app_ui_source
    assert "if (options.restart !== false)" in app_ui_source
    assert "visualLayer.style.opacity = '0'" in app_ui_source
    assert "applyModelGoodbyeVisualFade(container, { restart: false })" in app_ui_source
    assert "applyModelGoodbyeVisualFade(container, { restart: true })" in app_ui_source
    assert "const isGoodbyeExiting = container.getAttribute('data-neko-model-goodbye-exiting') === 'true';" in app_ui_source
    assert "if (live2dCanvasForHide && !isGoodbyeExiting)" in app_ui_source
    assert "container.style.transition = NEKO_MODEL_GOODBYE_EXIT_TRANSITION" not in app_ui_source
    assert "container.classList.add('minimized')" in app_ui_source
    assert "playModelGoodbyeExit(live2dContainerForGoodbye, savedGoodbyeRect)" in app_ui_source
    assert "playModelGoodbyeExit(vrmContainer, savedGoodbyeRect)" in app_ui_source
    assert "playModelGoodbyeExit(mmdContainer, savedGoodbyeRect)" in app_ui_source
    assert "mmdCanvas.style.transition = 'opacity 0.62s ease-out'" not in app_ui_source

    live2d_minimized_block = _extract_css_block(source, "#live2d-container.minimized")
    vrm_minimized_block = _extract_css_block(source, "#vrm-container.minimized")
    mmd_minimized_block = _extract_css_block(source, "#mmd-container.minimized")
    assert "visibility: hidden" not in live2d_minimized_block
    assert "visibility: hidden" not in vrm_minimized_block
    assert "visibility: hidden" not in mmd_minimized_block


def test_desktop_return_ball_drag_viewport_preserves_measured_cat_size():
    source = read_js_parts(APP_UI_PATH)

    assert "MULTI_WINDOW_RETURN_BALL_DRAG_SHRINK_SIZE = 160" in source
    assert "container.style.setProperty('--neko-ball-drag-size', `${state.savedBallWidth}px`)" in source
    assert "--neko-idle-return-size:var(--neko-ball-drag-size)!important" in source
    assert "body[data-neko-ball-drag] .neko-idle-return-art" in source
    assert "container.style.removeProperty('--neko-ball-drag-size')" in source


def test_desktop_return_ball_drag_stops_native_drag_without_waiting_for_frame():
    source = read_js_parts(APP_UI_PATH)

    finish_index = source.index("async function finishDrag(screenX: any, screenY: any, finishOptions?: any)")
    hide_index = source.index("container.style.visibility = 'hidden';", finish_index)
    flush_index = source.index("void container.offsetWidth;", hide_index)
    stop_index = source.index("await window.nekoPetDrag.stop(screenX, screenY)", flush_index)
    resolve_index = source.index("const finalBounds = await resolveFinalWindowBounds", flush_index)
    finish_body = source[finish_index:resolve_index]

    assert finish_index < hide_index < flush_index < stop_index
    assert finish_index < hide_index < flush_index < resolve_index
    assert "await waitForAnimationFrames(2);" not in finish_body
    assert "visibility: container.style.visibility" in source
    assert "container.style.visibility = savedStyle.visibility" in source
    assert "container.style.visibility = getSavedBallStyleValue('visibility')" in source


def test_desktop_return_ball_drag_lifecycle_waits_for_restored_viewport_before_reveal():
    source = read_js_parts(APP_UI_PATH)

    assert "MULTI_WINDOW_RETURN_BALL_DRAG_SHRINK_FALLBACK_MS = 220" in source
    assert "MULTI_WINDOW_RETURN_BALL_DRAG_RESTORE_FALLBACK_MS = 600" in source
    assert "MULTI_WINDOW_RETURN_BALL_REVEAL_FALLBACK_MS = 600" in source
    assert "RETURN_BALL_LONG_PRESS_DRAG_MS" not in source
    assert "RETURN_BALL_LONG_PRESS_PENDING_ATTR" not in source
    assert "continueOnFallback" in source
    assert "waitForViewportSize timed out; continuing best-effort cleanup" in source
    assert "keeping return-ball hidden until viewport is restored" in source
    assert "waitForViewportSize hard timeout; continuing best-effort cleanup" in source
    assert "clearMultiWindowReturnBallDeferredWork(state)" in source
    assert "state.viewportWaitFallbackTimer = setTimeout(pollViewportRestore, 50)" in source
    assert "runWhenStable({ timedOut: true })" in source
    assert "function revealReturnBallDragWindow()" in source
    assert "window.nekoPetDrag.reveal" in source
    assert "function dispatchReturnBallRevealFailed(reason?: any, error?: any)" in source
    assert "'return-ball-reveal-failed'" in source
    assert "'neko:return-ball-reveal-failed'" in source
    assert "Promise.resolve(revealResult)" in source
    assert "dispatchReturnBallRevealFailed('reveal-timeout')" in source
    assert "await revealReturnBallDragWindow()" not in source
    assert "function isNativeReturnBallDragDisabled()" in source
    assert "isNativeReturnBallDragDisabled() || !window.nekoPetDrag" in source
    assert "function isNiriPhysicalCropReturnBallDragActive()" in source
    assert "window.__nekoNiriPetPhysicalCrop" in source
    niri_active_block = _source_slice_between(
        source,
        "function isNiriPhysicalCropReturnBallDragActive()",
        "function cleanupMultiWindowReturnBallDrag()",
        "niri return-ball crop active check",
    )
    assert "return typeof cropApi.isActive === 'function' || typeof cropApi.getState === 'function';" not in niri_active_block
    assert "document.documentElement.classList.contains('neko-niri-pet-physical-crop')" in niri_active_block
    assert "const dragStarted = window.nekoPetDrag.start(screenX, screenY)" in source
    assert "if (dragStarted === false)" in source
    assert "state.niriPhysicalCropDrag = rt.isNiriPhysicalCropReturnBallDragActive();" in source
    assert "function sendReturnBallNativeDragMove(screenX: any, screenY: any)" in source
    assert "typeof window.nekoPetDrag.move !== 'function'" in source
    assert "window.nekoPetDrag.move(screenX, screenY);" in source
    assert "function syncIdleReturnBallDesktopStateFromManualMove(detail: any)" in source
    assert "reason.startsWith('return-ball-drag-')" in source
    assert "rt.scheduleIdleReturnBallDesktopDragState(container, screenRect);" in source
    assert "rt.scheduleIdleReturnBallDesktopBridge('return-ball-dragging', container);" in source
    assert "rt.scheduleIdleReturnBallDesktopBridge(reason, container);" in source
    cleanup_block = _source_slice_between(
        source,
        "function cleanupMultiWindowReturnBallDrag()",
        "function ensureMultiWindowReturnBallDrag(container)",
        "native return-ball drag cleanup",
    )
    assert "state.container.removeAttribute('data-neko-return-click-suppressed');" in cleanup_block
    _assert_source_order(
        source,
        "manual return-ball drag publishes desktop state",
        "function syncIdleReturnBallDesktopStateFromManualMove(detail: any)",
        "if (reason === 'return-ball-drag-motion')",
        "rt.scheduleIdleReturnBallDesktopDragState(container, screenRect);",
        "rt.scheduleIdleReturnBallDesktopBridge('return-ball-dragging', container);",
        "window.addEventListener('neko:return-ball-manual-move', (event) => {",
        "syncIdleReturnBallDesktopStateFromManualMove(detail);",
    )

    begin_index = source.index("function beginDrag(screenX: any, screenY: any, event?: any)")
    native_start_index = source.index("const dragStarted = window.nekoPetDrag.start(screenX, screenY)", begin_index)
    dispatch_start_index = source.index("reason: 'return-ball-drag-start'", begin_index)
    drag_style_index = source.index("document.body.dataset.nekoBallDrag = '1'", begin_index)

    assert begin_index < native_start_index < dispatch_start_index < drag_style_index
    begin_block = _source_slice_between(
        source,
        "function beginDrag(screenX: any, screenY: any, event?: any)",
        "function sendReturnBallNativeDragMove(screenX: any, screenY: any)",
        "native return-ball drag start",
    )
    niri_begin_block = _source_slice_between(
        begin_block,
        "if (state.niriPhysicalCropDrag) {",
        "} else {",
        "niri native return-ball drag start branch",
    )
    assert "container.style.opacity = '0';" not in niri_begin_block
    assert "container.style.left = `${centeredLeft}px`;" not in niri_begin_block
    assert "waitForViewportSize(" not in niri_begin_block

    assert "function scheduleLongPressDrag" not in source
    assert "function updatePendingLongPressDrag" not in source
    assert "pendingLongPress" not in source
    assert "setTimeout(() => {\n                state.pendingLongPressTimer" not in source
    update_drag_block = _source_slice_between(
        source,
        "function updateDrag(screenX: any, screenY: any, sourcePoint: any = null)",
        "async function finishDrag(screenX: any, screenY: any, finishOptions?: any)",
        "native return-ball drag move",
    )
    _assert_source_order(
        update_drag_block,
        "niri native return-ball forwards live renderer cursor before motion side effects",
        "state.releaseScreenX = screenX;",
        "state.releaseScreenY = screenY;",
        "sendReturnBallNativeDragMove(screenX, screenY);",
        "const dx = screenX - state.startScreenX;",
    )
    mouse_move_block = _source_slice_between(
        source,
        "state.handleMouseMove = (event: any) => {",
        "state.handleMouseUp = (event: any) => {",
        "native return-ball mousemove handler",
    )
    _assert_source_order(
        mouse_move_block,
        "native return-ball mousemove recovers released mouse before moving",
        "if (finishDragIfMouseButtonReleased(event, 'mousemove-buttons-released')) return;",
        "updateDrag(event.screenX, event.screenY, event);",
    )
    mouse_up_block = _source_slice_between(
        source,
        "state.handleMouseUp = (event: any) => {",
        "state.handlePointerMove = (event: any) => {",
        "native return-ball mouseup handler",
    )
    assert mouse_up_block.strip() == "state.handleMouseUp = (event: any) => {\n            void finishDrag(event.screenX, event.screenY);\n        };"
    click_guard_block = _source_slice_between(
        source,
        "state.handleClick = (event: any) => {",
        "container.addEventListener('mousedown', state.handleMouseDown, true);",
        "native return-ball click guard",
    )
    _assert_source_order(
        click_guard_block,
        "native return-ball blocks DOM clicks while drag/click suppression is active",
        "const isSuppressed = container.getAttribute('data-neko-return-click-suppressed') === 'true';",
        "const isNativeDragActive = container.getAttribute('data-dragging') === 'true' ||",
        "container.getAttribute('data-dragging') === 'pending';",
        "if (!isSuppressed && !isNativeDragActive) return;",
        "event.preventDefault();",
        "event.stopImmediatePropagation();",
        "if (!isNativeDragActive) {",
        "setReturnBallDomClickSuppressed(false);",
    )

    finish_index = source.index("async function finishDrag(screenX: any, screenY: any, finishOptions?: any)")
    no_move_start = source.index("if (!state.hasMoved) {", finish_index)
    no_move_end = source.index("const finalBounds = await resolveFinalWindowBounds", no_move_start)
    no_move_block = source[no_move_start:no_move_end]
    finish_block = _source_slice_between(
        source,
        "async function finishDrag(screenX: any, screenY: any, finishOptions?: any)",
        "function isThoughtBubbleEventTarget(event: any) {",
        "native return-ball drag finish",
    )
    hide_guard_block = _source_slice_between(
        finish_block,
        "if (!state.niriPhysicalCropDrag) {",
        "if (!state.hasMoved) {",
        "niri native return-ball drag finish hide guard",
    )
    assert "container.style.opacity = '0';" in hide_guard_block
    assert "container.style.visibility = 'hidden';" in hide_guard_block
    assert "if (state.niriPhysicalCropDrag) {\n                    completeNoMoveDrag();" in finish_block
    assert "if (state.niriPhysicalCropDrag) {\n                completeMovedDrag();" in finish_block

    _assert_source_order(
        no_move_block,
        "no-move drag records pending bounds only while the drag token is current",
        "const pendingRestoreBounds = restoreBounds || {",
        "if (!isActiveDragToken(dragToken)) return;",
        "setPendingNativeModelViewportRestoreBounds(pendingRestoreBounds);",
    )
    assert no_move_block.index("revealReturnBallDragWindow();") < no_move_block.index("dispatchReturnBallClick();")
    assert "reason: 'return-ball-drag-cancel'" not in no_move_block
    suppress_click_block = _source_slice_between(
        no_move_block,
        "if (suppressNoMoveClick) {",
        "} else {",
        "no-move suppressed return-ball drag branch",
    )
    _assert_source_contains(
        suppress_click_block,
        "reason: 'return-ball-drag-end'",
        "no-move suppressed return-ball drag branch",
    )
    _assert_source_contains(
        suppress_click_block,
        "movedDistancePx: 0",
        "no-move suppressed return-ball drag branch",
    )
    _assert_source_contains(
        suppress_click_block,
        "dragCancelled: true",
        "no-move suppressed return-ball drag branch",
    )
    normal_click_block = no_move_block.split("} else {", 1)[1]
    assert "reason: 'return-ball-drag-end'" not in normal_click_block
    assert "dragCancelled: false" not in normal_click_block
    assert "dispatchReturnBallClick();" in normal_click_block


def test_desktop_return_ball_drag_recovers_when_mouse_release_is_lost():
    source = read_js_parts(APP_UI_PATH)

    assert "RETURN_BALL_DRAG_RECOVERY_POLL_MS = 250" in source
    assert "RETURN_BALL_DRAG_STALE_RECOVERY_MS = 12000" in source
    assert "function getReturnBallDragScreenCoordinate(value, fallback)" in source
    assert "Number.isFinite(value) ? value : fallback" in source
    assert "state.releaseScreenX || state.startScreenX" not in source
    assert "state.releaseScreenY || state.startScreenY" not in source
    assert "function finishDragIfMouseButtonReleased(event: any, reason?: any)" in source
    assert "event.pointerType && event.pointerType !== 'mouse'" in source
    assert "event.buttons !== 0" in source
    window_blur_start = source.index("state.handleWindowBlur = () => {")
    window_blur_end = source.index("};", window_blur_start)
    window_blur_block = source[window_blur_start:window_blur_end]
    _assert_source_order(
        window_blur_block,
        "native return-ball blur keeps active drag recovery",
        "if (!state.isDragging) return;",
        "scheduleReturnBallDragRecoveryCheck();",
    )
    assert "cancelActiveDrag('visibility-hidden')" in source
    assert "cancelActiveDrag('pagehide')" in source
    assert "cancelActiveDrag('pointercancel')" in source
    assert "cancelActiveDrag('stale-pointer-timeout')" in source
    assert "document.addEventListener('pointermove', state.handlePointerMove, true)" in source
    assert "document.addEventListener('pointerup', state.handlePointerUp, true)" in source
    assert "document.addEventListener('pointercancel', state.handlePointerCancel, true)" in source
    assert "window.addEventListener('blur', state.handleWindowBlur)" in source
    assert "document.addEventListener('visibilitychange', state.handleVisibilityChange)" in source
    assert "suppressNoMoveClick ? 'return-ball-drag-cancel' : 'return-ball-drag-click'" in source
    assert "const suppressClick = options.suppressClick === true;" in source
    assert "dragCancelled: true" in source
    assert "movedDistancePx: 0" in source
    assert "dispatchReturnBallClick();" in source
    assert "window.nekoPetDrag.stop(stopScreenX, stopScreenY)" in source
    # Propagate cancellation when an already-moved drag is interrupted by a screenshot, blur, or timeout;
    # otherwise the moved branch emits drag-end and app-auto-goodbye treats it as a real release, lowering the cat tier.
    assert "dragCancelled: suppressClick" in source


def test_return_button_drag_has_single_owner_per_runtime_path():
    avatar_source = _read_avatar_ui_buttons_source()
    live2d_source = LIVE2D_UI_BUTTONS_PATH.read_text(encoding="utf-8")
    vrm_source = VRM_UI_BUTTONS_PATH.read_text(encoding="utf-8")
    mmd_source = MMD_UI_BUTTONS_PATH.read_text(encoding="utf-8")

    assert "function _isNekoNativeReturnBallDragDisabled()" in avatar_source
    assert "this._setupReturnButtonDrag(returnButtonContainer)" in avatar_source
    assert "Keep the DOM drag owner available on every platform" in avatar_source
    assert "Live2DManager.prototype.setupReturnButtonContainerDrag = function(container)" in live2d_source
    assert "this.setupReturnButtonContainerDrag(returnButtonContainer)" not in live2d_source
    assert "this._setupReturnButtonDrag(container)" not in live2d_source
    assert "this._setupReturnButtonDrag(returnButtonContainer)" not in vrm_source
    assert "this._setupReturnButtonDrag(returnButtonContainer)" not in mmd_source

    vrm_handle_end_marker = "const handleEnd = (cancelled = false) => {"
    vrm_handle_start = _source_slice_between(
        vrm_source,
        "const handleStart = (clientX, clientY) => {",
        vrm_handle_end_marker,
        "VRM return-button drag start handler",
    )
    vrm_handle_end = vrm_source[
        vrm_source.index(vrm_handle_end_marker):
        vrm_source.index("returnButtonContainer.addEventListener('mousedown'", vrm_source.index(vrm_handle_end_marker))
    ]
    assert vrm_handle_end.index("commitDragPosition();") < vrm_handle_end.index("const moved =")
    assert "if (isDragging) return;" in vrm_handle_start
    assert "document.addEventListener('touchcancel', this._returnButtonDragHandlers.touchCancel);" in vrm_source
    assert "document.removeEventListener('touchcancel', this._returnButtonDragHandlers.touchCancel);" in vrm_source


def test_return_button_crop_ack_listener_is_removed_on_rebuild_and_cleanup():
    return_source = read_path_or_parts(AVATAR_UI_BUTTONS_DIR / "methods-return.js")
    setup_source = read_path_or_parts(AVATAR_UI_BUTTONS_DIR / "methods-setup.js")
    cleanup_source = read_path_or_parts(AVATAR_UI_BUTTONS_DIR / "methods-state-and-cleanup.js")
    event_name = "'neko:niri-pet-physical-crop-state-applied'"

    assert event_name in return_source
    assert "this._returnButtonDragHandlers.cropStateApplied" in return_source
    for source in (setup_source, cleanup_source):
        assert (
            "window.removeEventListener(\n"
            "                        'neko:niri-pet-physical-crop-state-applied',\n"
            "                        this._returnButtonDragHandlers.cropStateApplied\n"
            "                    );"
        ) in source


def test_return_button_drag_cleanup_cancels_delayed_release_before_rebuild_or_dom_removal():
    return_source = read_path_or_parts(AVATAR_UI_BUTTONS_DIR / "methods-return.js")
    setup_source = read_path_or_parts(AVATAR_UI_BUTTONS_DIR / "methods-setup.js")
    cleanup_source = read_path_or_parts(AVATAR_UI_BUTTONS_DIR / "methods-state-and-cleanup.js")

    cleanup_drag = _source_slice_between(
        return_source,
        "const cleanupDragState = () => {",
        "const buildDragPointSnapshot = (localX?: any, localY?: any, virtualX?: any, virtualY?: any) => ({",
        "return button drag cleanup",
    )
    _assert_source_order(
        cleanup_drag,
        "return button cleanup silently invalidates delayed callbacks",
        "dragSafetyToken += 1;",
        "clearDragSafetyTimer();",
        "stopDragCursorPolling();",
        "clearDragReleasePending();",
        "clearDragCropHoldPending();",
        "dragActivity = null;",
    )
    assert "cancelDragState();" not in cleanup_drag
    assert "cleanup: cleanupDragState," in return_source

    setup_cleanup = _source_slice_between(
        setup_source,
        "if (this._returnButtonDragHandlers) {",
        "this._returnButtonDragHandlers = null;",
        "return button rebuild cleanup",
    )
    _assert_source_order(
        setup_cleanup,
        "return button rebuild cancels closure-owned work before dropping listeners",
        "this._returnButtonDragHandlers.cleanup();",
        "document.removeEventListener('mousemove', this._returnButtonDragHandlers.mouseMove);",
    )

    _assert_source_order(
        cleanup_source,
        "return button disposal cancels closure-owned work before removing the DOM",
        "this._returnButtonDragHandlers.cleanup();",
        "document.querySelectorAll(`#${opts.containerElementId}, #${opts.lockIconId}, #${opts.returnContainerId}`)",
        "this._returnButtonDragHandlers = null;",
    )


def test_return_button_drag_publishes_token_before_synchronous_start_hooks_and_always_cleans():
    source = _read_avatar_ui_buttons_source()
    handle_start = _source_slice_between(
        source,
        "const handleStart = (clientX?: any, clientY?: any, pointerType: any = 'mouse', sourceEvent: any = null, startPoint: any = null) => {",
        "const handleEnd = () => {",
        "return button drag start handler",
    )
    _assert_source_order(
        handle_start,
        "return button drag publishes the token before synchronous start hooks",
        "const safetyToken = dragSafetyToken + 1;",
        "dragSafetyToken = safetyToken;",
        "startDragActivity(safetyToken, rect.left, rect.top);",
        "_restoreNekoIdleCat1EdgePeekBeforeDrag(container);",
        "_dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-start'",
    )

    finish_state = _source_slice_between(
        source,
        "const finishDragState = (moved?: any, safetyToken?: any, suppressClick: any = moved) => {",
        "const resetDragStateAfterMissingEnd = (safetyToken?: any) => {",
        "return button drag finish state",
    )
    missing_activity_cleanup = _source_slice_between(
        finish_state,
        "if (!dragActivityFacts) {",
        "if (moved) {",
        "return button missing activity cleanup",
    )
    _assert_source_order(
        missing_activity_cleanup,
        "return button duplicate finish still clears blocking attributes",
        "if (!dragActivityFacts) {",
        "container.setAttribute('data-dragging', 'false');",
        "setReturnClickSuppressed(false);",
        "return;",
    )


def test_cat1_walk_cancels_when_virtual_container_rect_is_unavailable():
    source = _read_avatar_ui_buttons_source()
    step_walk = _source_slice_between(
        source,
        "function _stepNekoIdleCat1Walk(button?: any, timestamp?: any, ..._extraArgs: any[])",
        "function _startNekoIdleCat1Walk(button?: any, target?: any)",
        "cat1 walk step",
    )
    start_walk = _source_slice_between(
        source,
        "function _startNekoIdleCat1Walk(button?: any, target?: any)",
        "function _scheduleNekoIdleCat1WalkStart(button?: any, target?: any)",
        "cat1 walk start",
    )
    for block, name, rect_name in (
        (step_walk, "cat1 walk step", "rect"),
        (start_walk, "cat1 walk start", "currentRect"),
    ):
        rect_guard = _source_slice_between(
            block,
            f"const {rect_name} = ",
            "state.facingRight = _resolveNekoIdleCat1TargetFacing(",
            f"{name} virtual rect guard",
        )
        _assert_source_order(
            rect_guard,
            name,
            "_getNekoDesktopVirtualElementRect(",
            f"if (!{rect_name}) {{",
            "_cancelNekoIdleCat1Journey(button, { resetArt: true, preserveObservers: true });",
            "return;",
        )


def test_return_button_drag_reports_one_terminal_physical_activity_summary():
    avatar_source = _read_avatar_ui_buttons_source()
    app_ui_source = read_js_parts(APP_UI_PATH)

    for source, start_name, record_name, finish_name in (
        (
            avatar_source,
            "const startDragActivity = (safetyToken?: any, left?: any, top?: any) => {",
            "const recordDragActivityPoint = (left?: any, top?: any) => {",
            "const finishDragActivity = (safetyToken?: any) => {",
        ),
        (
            app_ui_source,
            "function startReturnBallDragActivity(dragToken: any, screenX: any, screenY: any)",
            "function recordReturnBallDragActivityPoint(dragToken: any, screenX: any, screenY: any)",
            "function finishReturnBallDragActivity(dragToken: any, screenX: any, screenY: any)",
        ),
    ):
        assert start_name in source
        assert record_name in source
        assert finish_name in source
        assert "pathDistancePx += Math.hypot" in source
        assert "terminalReported = true" in source
        assert "activityId:" in source
        assert "pathDistancePx:" in source
        assert "displacementPx:" in source
        assert "durationMs:" in source

    manual_finish = _source_slice_between(
        avatar_source,
        "const finishDragState = (moved?: any, safetyToken?: any, suppressClick: any = moved) => {",
        "const resetDragStateAfterMissingEnd = (safetyToken?: any) => {",
        "manual drag terminal summary",
    )
    assert manual_finish.count("...dragActivityFacts") == 2
    assert "'return-ball-drag-end'" in manual_finish
    assert "'return-ball-drag-cancel'" in manual_finish
    manual_motion = _source_slice_between(
        avatar_source,
        "const handleMove = (clientX?: any, clientY?: any, sourceEvent: any = null, movePoint: any = null) => {",
        "const scheduleDragCursorPollFrame = () => {",
        "manual drag motion",
    )
    assert "...dragActivityFacts" not in manual_motion

    native_finish = _source_slice_between(
        app_ui_source,
        "async function finishDrag(screenX: any, screenY: any, finishOptions?: any)",
        "function isThoughtBubbleEventTarget(event: any) {",
        "native drag terminal summary",
    )
    assert native_finish.count("...dragActivityFacts") == 3
    assert "movedDistancePx: movedDistancePx" in native_finish
    assert "movedDistancePx: 0" in native_finish
    native_motion = _source_slice_between(
        app_ui_source,
        "function updateDrag(screenX: any, screenY: any, sourcePoint: any = null)",
        "async function finishDrag(screenX: any, screenY: any, finishOptions?: any)",
        "native drag motion",
    )
    assert "...dragActivityFacts" not in native_motion


def test_cat1_small_move_done_reports_actual_path_duration_and_run_activity_id():
    source = _read_avatar_ui_buttons_source()
    finish_block = _source_slice_between(
        source,
        "function _finishNekoIdleCat1PairMove(button?: any)",
        "function _stepNekoIdleCat1PairMove(button?: any, startedAt?: any, timestamp?: any)",
        "cat1 small move completion",
    )
    _assert_source_order(
        finish_block,
        "cat1 small move snapshots its plan before clearing it",
        "const completedPlan = state.pairMovePlan;",
        "_applyNekoIdleCat1PairMovePlan(completedPlan, 1);",
        "state.pairMovePlan = null;",
        "_getNekoIdleCat1PairMoveActivityFacts(completedPlan, Date.now())",
        "detail: Object.assign({ restored: true }, activityFacts)",
    )
    facts_block = _source_slice_between(
        source,
        "function _beginNekoIdleCat1PairMoveActivity(plan?: any, run?: any)",
        "function _dispatchNekoIdleCat1MotionInputRegionState(",
        "cat1 small move measured activity",
    )
    _assert_source_order(
        facts_block,
        "measure the real path even when the planned destination differs",
        "plan.activityId = run && run.runId",
        "const actualDistance = Math.hypot(actualOffsetX, actualOffsetY);",
        "Number(plan.activityPathDistancePx)",
        "activityId: plan.activityId || '',",
        "distancePx: actualDistance,",
        "pathDistancePx: actualPathDistance,",
        "plannedDurationMs: Math.max(0, Number(plan.durationMs) || 0)",
        "facts.durationMs = Math.max(0, finishedAt - Number(plan.activityStartedAt));",
    )

    start_block = _source_slice_between(
        source,
        "function _startNekoIdleCat1PairMove(button?: any, ..._extraArgs: any[])",
        "function _refreshNekoIdleCat1Observer(button?: any)",
        "cat1 small move start",
    )
    assert "_beginNekoIdleCat1PairMoveActivity(plan, run);" in start_block


def test_cat1_walk_done_near_chat_reports_actual_terminal_path_facts():
    source = _read_avatar_ui_buttons_source()

    assert "function _beginNekoIdleCat1WalkActivity(state?: any, rect?: any)" in source
    assert "function _appendNekoIdleCat1WalkActivityPoint(state?: any, left?: any, top?: any)" in source
    assert "function _completeNekoIdleCat1WalkActivity(state?: any)" in source
    assert "_appendNekoIdleCat1WalkActivityPoint(state, nextLeft, nextTop);" in source

    finish_block = _source_slice_between(
        source,
        "function _finishNekoIdleCat1Walk(button?: any)",
        "function _finishNekoIdleCat1CompactTopEdgeWalk(button?: any)",
        "cat1 walk completion",
    )
    _assert_source_order(
        finish_block,
        "cat1 walk publishes facts only with its existing terminal observation",
        "const walkActivityFacts = typeof _completeNekoIdleCat1WalkActivity === 'function'",
        "_NEKO_CAT_IDLE_OBSERVATION_TYPES.CAT1_WALK_DONE_NEAR_CHAT",
        "}, walkActivityFacts || {}));",
    )


def test_return_button_idle_tier_switch_uses_crossfade_motion():
    button_source = _read_avatar_ui_buttons_source()
    css_source = INDEX_CSS_PATH.read_text(encoding="utf-8")

    assert '_NEKO_IDLE_RETURN_TRANSITION_MS = 820' in button_source
    assert '_setNekoIdleReturnArtSource' in button_source
    assert 'neko-idle-return-art-next' in button_source
    assert "button.classList.add('is-tier-transitioning')" in button_source
    assert '_shouldReduceNekoIdleMotion' in button_source

    assert '@keyframes nekoIdleTierOut' in css_source
    assert '@keyframes nekoIdleTierIn' in css_source
    assert '.neko-idle-return-btn.is-tier-transitioning' in css_source
    assert 'position: relative;' in _extract_neko_return_btn_block(css_source)
    assert '@media (prefers-reduced-motion: reduce)' in css_source


def test_return_button_hover_click_animation_finishes_before_restore():
    source = _read_avatar_ui_buttons_source()

    assert '_NEKO_IDLE_RETURN_GIF_DURATION_CACHE: any = new Map()' in source
    assert '_NEKO_IDLE_RETURN_GIF_PLAYBACK_SOURCE_CACHE: any = new Map()' in source
    assert '_parseGifDurationMs' in source
    assert '_patchGifDelayRate' in source
    assert '_getNekoIdleGifPlaybackSource' in source
    assert '_getNekoIdleGifDurationMs' in source
    assert '_getNekoIdleAnimationDurationMs' in source
    assert '_playNekoIdleHoverArt' in source
    assert '_finishNekoIdleHoverArtAfterPlayback' in source
    assert '_clearNekoIdleHoverPlayback' in source
    assert '__nekoIdleHoverToken' in source
    assert '__nekoIdleHoverTimer' in source
    # #3762 gates the repeat-hover branch on a completed CAT1 hover cycle, so the
    # previous source is read from the tier-scoped snapshot instead of `art` directly.
    assert "const previousHoverSrc = art.__nekoIdleHoverTier === normalizedTier ? art.__nekoIdleHoverSrc : '';" in source
    assert '!hoverCycleEnded && previousHoverSrc === clickSrc' in source
    assert 'Math.max(0, durationMs - elapsedMs)' in source
    assert 'keepHoverPlayback' in source


def test_cat1_walk_hover_invalidates_pending_playback_rate_source():
    source = _read_avatar_ui_buttons_source()

    play_hover_block = source[
        source.index('function _playNekoIdleHoverArt'):
        source.index('function _finishNekoIdleHoverArtAfterPlayback')
    ]

    assert '_clearNekoIdleGifPlaybackSource(art)' in play_hover_block
    assert play_hover_block.index('_clearNekoIdleGifPlaybackSource(art)') < play_hover_block.index('art.src = clickSrc')
    # #3762 replaced the unconditional `art.__nekoIdleHoverSrc === clickSrc` repeat
    # branch with a cycle-gated one; the repeat path must still discard the pending
    # GIF playback rate source before reusing the click source.
    repeat_hover_block = play_hover_block[
        play_hover_block.index('if (!hoverCycleEnded && previousHoverSrc === clickSrc)'):
        play_hover_block.index('_clearNekoIdleHoverPlayback(art)')
    ]
    assert '_clearNekoIdleGifPlaybackSource(art)' in repeat_hover_block
    assert 'art.src = clickSrc' in repeat_hover_block


def test_idle_thought_bubble_hides_during_drag_action():
    source = _read_avatar_ui_buttons_source()
    app_ui_source = read_js_parts(APP_UI_PATH)
    css_source = INDEX_CSS_PATH.read_text(encoding="utf-8")

    assert "_NEKO_IDLE_RETURN_DRAG_PENDING_CLASS = 'is-drag-action-pending'" in source
    assert "function _setNekoIdleReturnDragPendingClasses(button?: any, active?: any)" in source
    assert "_NEKO_IDLE_RETURN_LONG_PRESS_PENDING_ATTR" not in source
    assert "_setNekoIdleReturnDragPendingClasses(button, true);" in source
    assert "_setNekoIdleReturnDragPendingClasses(button, false);" in source

    prepare_block = _source_slice_between(
        source,
        "function _prepareNekoIdleReturnDragActionForContainer(container?: any, options: any = {})",
        "function _startNekoIdleReturnDragActionForContainer(container?: any, options: any = {})",
        "return button drag pending preparation",
    )
    _assert_source_contains(
        prepare_block,
        "_setNekoIdleReturnDragPendingClasses(button, true);",
        "return button drag pending preparation",
    )

    start_block = _source_slice_between(
        source,
        "function _startNekoIdleReturnDragActionForContainer(container?: any, options: any = {})",
        "function _finishNekoIdleReturnDragAction(button?: any, options: any = {})",
        "return button drag active start",
    )
    _assert_source_order(
        start_block,
        "return button drag active start",
        "_setNekoIdleReturnDragPendingClasses(button, false);",
        "_setNekoIdleReturnDragActionClasses(button, true);",
    )

    finish_block = _source_slice_between(
        source,
        "function _finishNekoIdleReturnDragAction(button?: any, options: any = {})",
        "function _finishNekoIdleReturnDragActionForContainer(container?: any, options: any = {})",
        "return button drag finish",
    )
    _assert_source_contains(
        finish_block,
        "_setNekoIdleReturnDragPendingClasses(button, false);",
        "return button drag finish",
    )

    assert "'return-ball-drag-cancel'" in app_ui_source
    cancel_handler = _source_slice_between(
        source,
        "if (detail.reason === 'return-ball-drag-cancel')",
        "if (detail.reason === 'return-ball-drag-start')",
        "return button drag cancel handler",
    )
    _assert_source_contains(
        cancel_handler,
        "restoreArt: playgroundGesture && detail.restoreArt !== false",
        "return button drag cancel handler",
    )
    assert ".neko-idle-return-btn.is-drag-action-pending .neko-idle-thought-bubble" in css_source
    assert 'data-neko-return-long-press-pending' not in css_source


def test_return_button_drag_randomizes_asset_once_per_drag_action():
    source = _read_avatar_ui_buttons_source()

    set_drag_art_block = _source_slice_between(
        source,
        "function _getNekoIdleReturnDragActionAssetUrl(button?: any, tier?: any)",
        "function _prepareNekoIdleReturnDragActionForContainer(container?: any, options: any = {})",
        "return drag action art",
    )
    _assert_source_contains(
        set_drag_art_block,
        "const cachedDragSrc = button.__nekoIdleReturnDragAssetTier === normalizedTier",
        "return drag action art",
    )
    _assert_source_contains(
        set_drag_art_block,
        "const dragSrc = rapidSrc || cachedDragSrc || _pickNekoIdleReturnDragAssetUrl(normalizedTier);",
        "return drag action art",
    )
    _assert_source_contains(
        set_drag_art_block,
        "button.__nekoIdleReturnDragAssetUrl = dragSrc;",
        "return drag action art",
    )
    _assert_source_contains(
        set_drag_art_block,
        "button.__nekoIdleReturnDragAssetTier = normalizedTier;",
        "return drag action art",
    )
    _assert_source_order(
        set_drag_art_block,
        "drag rendering consumes the shared cached selection",
        "function _setNekoIdleReturnDragActionArt(button?: any, tier?: any)",
        "_getNekoIdleReturnDragActionAssetUrl(button, normalizedTier)",
        "_setNekoIdleReturnArtSource(",
    )

    start_drag_block = _source_slice_between(
        source,
        "function _startNekoIdleReturnDragActionForContainer(container?: any, options: any = {})",
        "function _finishNekoIdleReturnDragAction(button?: any, options: any = {})",
        "return drag action start",
    )
    _assert_source_order(
        start_drag_block,
        "return drag action start",
        "state.tier = tier;",
        "button.__nekoIdleReturnDragAssetTier = tier;",
        "button.__nekoIdleReturnDragAssetUrl = _pickNekoIdleReturnDragAssetUrl(tier);",
        "_setNekoIdleReturnDragActionArt(button, tier);",
    )
    assert "src: button.__nekoIdleReturnDragAssetUrl" in start_drag_block

    finish_drag_block = _source_slice_between(
        source,
        "function _finishNekoIdleReturnDragAction(button?: any, options: any = {})",
        "function _finishNekoIdleReturnDragActionForContainer(container?: any, options: any = {})",
        "return drag action finish",
    )
    _assert_source_contains(
        finish_drag_block,
        "button.__nekoIdleReturnDragAssetUrl = '';",
        "return drag action finish",
    )
    _assert_source_contains(
        finish_drag_block,
        "button.__nekoIdleReturnDragAssetTier = _NEKO_IDLE_TIER_NONE;",
        "return drag action finish",
    )


def test_local_return_button_drag_safety_timer_waits_for_active_drag_inactivity():
    source = _read_avatar_ui_buttons_source()

    safety_block = _source_slice_between(
        source,
        "const resetDragStateAfterMissingEnd = (safetyToken?: any) => {",
        "const handleStart = (clientX?: any, clientY?: any, pointerType: any = 'mouse', sourceEvent: any = null, startPoint: any = null) => {",
        "local return-ball drag safety timer",
    )
    _assert_source_order(
        safety_block,
        "local return-ball drag safety timer",
        "const moved = container.getAttribute('data-dragging') === 'true';",
        "const finishAsMoved = moved;",
        "if (finishAsMoved) {",
        "const inactiveMs = Math.max(0, Date.now() - lastMovedAt);",
        "if (inactiveMs < ACTIVE_DRAG_STALE_MS) {",
        "resetDragStateAfterMissingEnd(safetyToken);",
        "finishDragState(finishAsMoved, safetyToken, moved);",
    )
    assert "moved && !dragCropHoldPending" not in safety_block


def test_local_return_button_drag_recovers_lost_release_without_active_timeout():
    source = _read_avatar_ui_buttons_source()

    drag_setup = _source_slice_between(
        source,
        "ManagerPrototype._setupReturnButtonDrag = function(this: any, container?: any) {",
        "ManagerPrototype._addReturnButtonBreathingAnimation = function() {",
        "local return-ball drag setup",
    )
    _assert_source_contains(
        drag_setup,
        "let dragPointerType = '';",
        "local return-ball drag setup",
    )
    _assert_source_contains(
        drag_setup,
        "const cancelDragState = () => {",
        "local return-ball drag setup",
    )
    mouse_move_block = _source_slice_between(
        drag_setup,
        "mouseMove: (e?: any) => {",
        "mouseUp: handleEnd,",
        "local return-ball mousemove handler",
    )
    _assert_source_order(
        mouse_move_block,
        "local return-ball lost mouseup recovery",
        "if (!isDragging) return;",
        "if (dragPointerType === 'mouse' &&",
        "e.buttons === 0 &&",
        "!shouldIgnoreMissingMouseButtons()) {",
        "handleEnd();",
        "const rawPoint = getDragPoint(e, e.clientX, e.clientY);",
        "const point = getContinuousDomMouseDragPoint(rawPoint, e);",
        "handleMove(point.x, point.y, e, point);",
    )
    _assert_source_contains(
        mouse_move_block,
        "e.buttons === 0 &&\n"
        "                            !shouldIgnoreMissingMouseButtons()) {\n"
        "                            handleEnd();\n"
        "                            return;\n"
        "                        }",
        "local return-ball lost mouseup recovery ends drag without moving",
    )
    _assert_source_order(
        drag_setup,
        "local return-ball cancel recovery",
        "touchCancel: cancelDragState,",
        "windowBlur: () => {",
        "visibilityChange: () => {",
        "if (document.hidden) cancelDragState();",
    )
    window_blur_block = _source_slice_between(
        drag_setup,
        "windowBlur: () => {",
        "visibilityChange: () => {",
        "local return-ball window blur handler",
    )
    _assert_source_order(
        window_blur_block,
        "local return-ball window blur recovery",
        "if (isDragging &&",
        "(dragCropHoldPending ||",
        "dragReleasePending ||",
        "shouldUseGlobalCursorForMouseDrag() ||",
        "(dragActiveDispatched && shouldIgnoreMissingMouseButtons()))) {",
        "return;",
        "cancelDragState();",
    )
    assert "const ACTIVE_DRAG_STALE_MS = 30000;" in source
    assert "dragActivity.lastMovedAt = Date.now();" in source


def test_cat1_rapid_drag_reaction_is_same_drag_motion_only():
    source = _read_avatar_ui_buttons_source()
    app_ui_source = read_js_parts(APP_UI_PATH)

    assert "avatarBaseState.rapidDragAssetUrl = _getNekoCatAppearanceUrl('drag.rapid', { random: false })" in source
    assert "_getNekoCatVoiceUrl('cat1.rapid_drag')" in source
    assert "_NEKO_IDLE_CAT1_RAPID_DRAG_REACTION_MS = 5000" in source
    assert "_NEKO_IDLE_CAT1_RAPID_DRAG_WINDOW_MS = 1100" in source
    assert "_NEKO_IDLE_CAT1_RAPID_DRAG_MIN_DISTANCE_PX = 28" in source
    assert "_NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SPAN_MS = 420" in source
    assert "_NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SUSTAINED_SPEED_PX_PER_SEC = 800" in source
    assert "_NEKO_IDLE_CAT1_RAPID_DRAG_REQUIRED_REVERSALS = 6" in source
    assert "_NEKO_IDLE_CAT1_RAPID_DRAG_REVERSE_DOT_THRESHOLD = 0" in source
    assert "function _handleNekoIdleCat1RapidDragMotionForContainer(container?: any, detail?: any)" in source
    assert "function _activateNekoIdleCat1RapidDragReaction(button?: any, tier?: any)" in source
    assert "function _clearNekoIdleCat1RapidDragReaction(button?: any)" in source
    assert "function _isNekoIdleCat1RapidDragCurrentTier(button?: any)" in source
    assert "function _restoreNekoIdleCat1NormalDragArt(button?: any)" in source
    assert "function _isNekoIdleCat1RapidDragWindowReady(reversals?: any)" in source
    assert "function _getNekoIdleCat1RapidDragVector(point?: any, motion?: any)" in source
    assert "function _isNekoIdleCat1RapidDragReversal(previousVector?: any, currentVector?: any)" in source
    assert "const speed = distance / (elapsedMs / 1000);" not in source
    assert "lastAxis" not in source
    assert "lastDirection" not in source
    assert "axis === motion.lastAxis" not in source
    assert "direction !== motion.lastDirection" not in source
    assert "totalDistance / (spanMs / 1000)" in source
    assert "if (spanMs < _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SPAN_MS) return false;" in source
    assert "sustainedSpeed >= _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SUSTAINED_SPEED_PX_PER_SEC" in source
    assert "dot / (previousLength * currentLength)" in source
    assert "cosine <= _NEKO_IDLE_CAT1_RAPID_DRAG_REVERSE_DOT_THRESHOLD" in source

    current_tier_block = _source_slice_between(
        source,
        "function _isNekoIdleCat1RapidDragCurrentTier(button?: any)",
        "function _resetNekoIdleCat1RapidDragMotion(button?: any)",
        "cat1 rapid drag current tier gate",
    )
    _assert_source_contains(
        current_tier_block,
        "return _normalizeNekoIdleReturnTier(button && button.getAttribute('data-neko-idle-tier')) === _NEKO_IDLE_TIER_CAT1;",
        "cat1 rapid drag current tier gate",
    )

    restore_drag_block = _source_slice_between(
        source,
        "function _restoreNekoIdleCat1NormalDragArt(button?: any)",
        "function _clearNekoIdleCat1RapidDragReaction(button?: any)",
        "cat1 rapid drag restore",
    )
    _assert_source_order(
        restore_drag_block,
        "cat1 rapid drag restore gates against current tier",
        "const currentTier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));",
        "if (currentTier !== _NEKO_IDLE_TIER_CAT1 || state.tier !== _NEKO_IDLE_TIER_CAT1) return;",
        "_setNekoIdleReturnDragActionArt(button, currentTier);",
        "_playNekoIdleCat1DragSound(currentTier);",
    )
    assert "state.tier || button.getAttribute('data-neko-idle-tier')" not in restore_drag_block

    activate_drag_block = _source_slice_between(
        source,
        "function _activateNekoIdleCat1RapidDragReaction(button?: any, tier?: any)",
        "function _getNekoIdleDragMotionPoint(detail?: any)",
        "cat1 rapid drag activation",
    )
    _assert_source_order(
        activate_drag_block,
        "cat1 rapid drag activation gates against current tier",
        "if (!button || normalizedTier !== _NEKO_IDLE_TIER_CAT1) return false;",
        "if (!_isNekoIdleCat1RapidDragCurrentTier(button)) return false;",
        "const state = _getNekoIdleReturnDragActionState(button);",
    )
    rapid_timer_block = _source_slice_between(
        activate_drag_block,
        "state.rapidTimer = setTimeout(() => {",
        "}, _NEKO_IDLE_CAT1_RAPID_DRAG_REACTION_MS);",
        "cat1 rapid drag timer",
    )
    _assert_source_order(
        rapid_timer_block,
        "cat1 rapid drag timer clears without restoring after tier drift",
        "if (state.rapidToken !== rapidToken || !state.active || state.tier !== _NEKO_IDLE_TIER_CAT1) return;",
        "const currentTier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));",
        "state.rapidTimer = 0;",
        "state.rapidActive = false;",
        "_resetNekoIdleCat1RapidDragMotion(button);",
        "if (currentTier !== _NEKO_IDLE_TIER_CAT1) return;",
        "_restoreNekoIdleCat1NormalDragArt(button);",
    )

    motion_point_block = _source_slice_between(
        source,
        "function _getNekoIdleDragMotionPoint(detail?: any)",
        "function _isNekoIdleCat1RapidDragWindowReady(reversals?: any)",
        "cat1 rapid drag motion point",
    )
    _assert_source_order(
        motion_point_block,
        "cat1 rapid drag motion uses screen coordinates before client fallback",
        "const screenX = Number(detail && detail.screenX);",
        "const screenY = Number(detail && detail.screenY);",
        "const clientX = Number(detail && detail.clientX);",
        "const clientY = Number(detail && detail.clientY);",
        "const hasScreenPoint = Number.isFinite(screenX) && Number.isFinite(screenY);",
        "const rawX = hasScreenPoint ? screenX : clientX;",
        "const rawY = hasScreenPoint ? screenY : clientY;",
    )

    motion_block = _source_slice_between(
        source,
        "function _handleNekoIdleCat1RapidDragMotionForContainer(container?: any, detail?: any)",
        "function _setNekoIdleReturnDragActionArt(button?: any, tier?: any)",
        "cat1 rapid drag motion handler",
    )
    _assert_source_order(
        motion_block,
        "cat1 rapid drag motion gates against current tier before tracking movement",
        "const tier = _normalizeNekoIdleReturnTier(state && state.tier);",
        "if (!state || !state.active || tier !== _NEKO_IDLE_TIER_CAT1 || state.rapidActive) return false;",
        "if (!_isNekoIdleCat1RapidDragCurrentTier(button)) return false;",
        "const point = _getNekoIdleDragMotionPoint(detail);",
    )

    set_drag_art_block = _source_slice_between(
        source,
        "function _getNekoIdleReturnDragActionAssetUrl(button?: any, tier?: any)",
        "function _setNekoIdleReturnDragActionArt(button?: any, tier?: any)",
        "return drag action asset selection",
    )
    _assert_source_order(
        set_drag_art_block,
        "return drag action art",
        "const normalizedTier = _normalizeNekoIdleReturnTier(tier);",
        "const rapidSrc = _getNekoIdleCat1RapidDragAssetUrl(button, normalizedTier);",
        "const cachedDragSrc = button.__nekoIdleReturnDragAssetTier === normalizedTier",
        "const dragSrc = rapidSrc || cachedDragSrc || _pickNekoIdleReturnDragAssetUrl(normalizedTier);",
    )

    start_drag_block = _source_slice_between(
        source,
        "function _startNekoIdleReturnDragActionForContainer(container?: any, options: any = {})",
        "function _finishNekoIdleReturnDragAction(button?: any, options: any = {})",
        "return drag action start",
    )
    _assert_source_order(
        start_drag_block,
        "return drag action start",
        "_resetNekoIdleCat1RapidDragMotion(button);",
        "button.__nekoIdleReturnDragAssetTier = tier;",
        "button.__nekoIdleReturnDragAssetUrl = _pickNekoIdleReturnDragAssetUrl(tier);",
    )

    finish_drag_block = _source_slice_between(
        source,
        "function _finishNekoIdleReturnDragAction(button?: any, options: any = {})",
        "function _finishNekoIdleReturnDragActionForContainer(container?: any, options: any = {})",
        "return drag action finish",
    )
    _assert_source_order(
        finish_drag_block,
        "return drag action finish",
        "_clearNekoIdleCat1RapidDragReaction(button);",
        "button.__nekoIdleReturnDragAssetUrl = '';",
        "button.__nekoIdleReturnDragAssetTier = _NEKO_IDLE_TIER_NONE;",
    )

    presentation_block = _source_slice_between(
        source,
        "function _applyNekoIdleReturnPresentation(button?: any, tier?: any)",
        "function _readNekoAutoGoodbyeVisualTier()",
        "return presentation",
    )
    _assert_source_order(
        presentation_block,
        "tier changes clear cat1 rapid drag state before repaint",
        "const dragState = button.__nekoIdleReturnDragActionState;",
        "const dragActive = _isNekoIdleReturnDragActionActive(button);",
        "if (dragActive && normalizedTier !== _NEKO_IDLE_TIER_CAT1) {",
        "const wasCat1Drag = dragState && dragState.tier === _NEKO_IDLE_TIER_CAT1;",
        "_clearNekoIdleCat1RapidDragReaction(button);",
        "if (wasCat1Drag) _fadeOutNekoIdleCat1DragSound();",
        "button.setAttribute('data-neko-idle-tier', normalizedTier);",
        "_setNekoIdleReturnDragActionArt(button, normalizedTier);",
    )

    manual_move_handler = _source_slice_between(
        source,
        "window.addEventListener('neko:return-ball-manual-move', (event?: any) => {",
        "window.addEventListener('neko:idle-chat-minimized-state'",
        "return-ball manual move handler",
    )
    _assert_source_contains(
        manual_move_handler,
        "if (detail.reason === 'return-ball-drag-motion')",
        "return-ball manual move handler",
    )
    _assert_source_contains(
        manual_move_handler,
        "_handleNekoIdleCat1RapidDragMotionForContainer(detail.container, detail);",
        "return-ball manual move handler",
    )

    local_drag_setup = _source_slice_between(
        source,
        "ManagerPrototype._setupReturnButtonDrag = function(this: any, container?: any) {",
        "ManagerPrototype._addReturnButtonBreathingAnimation = function()",
        "return button drag setup",
    )
    _assert_source_order(
        local_drag_setup,
        "return button drag setup",
        "_dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-active', {",
        "dragSessionId: dragSafetyToken",
        "_dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-motion'",
    )
    _assert_source_contains(
        local_drag_setup,
        "const handleMove = (clientX?: any, clientY?: any, sourceEvent: any = null, movePoint: any = null) => {",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "const getDragPoint = (sourceEvent?: any, fallbackX?: any, fallbackY?: any) => {",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "if (!isDragNiriCropCoordinateActive()) {\n                        const localX = Number(fallbackX);",
        "return button drag setup",
    )
    _assert_source_order(
        local_drag_setup,
        "plain return-button drag does not read niri crop coordinates",
        "const getDragPoint = (sourceEvent?: any, fallbackX?: any, fallbackY?: any) => {",
        "if (!isDragNiriCropCoordinateActive()) {",
        "offsetX: 0,",
        "const offset = getDragCropOffset();",
        "cropApi.getEventCoordinates(sourceEvent)",
    )
    _assert_source_contains(
        local_drag_setup,
        "const isUsableDragPoint = (point?: any) => {",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "const isNiriReturnBallFullCropReady = (",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "state.geometryVerified !== true",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "dragPendingPoint = buildDragPointSnapshot(",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "'neko:niri-pet-physical-crop-state-applied'",
        "return button drag setup",
    )
    crop_state_applied_block = _source_slice_between(
        local_drag_setup,
        "cropStateApplied: (event?: any) => {",
        "document.addEventListener('mousemove'",
        "return button verified crop state handler",
    )
    _assert_source_order(
        crop_state_applied_block,
        "verified niri crop state refreshes the authoritative cursor before flushing",
        "cropStateApplied: (event?: any) => {",
        "if (!isNiriReturnBallFullCropReady(detail, true, dragSafetyToken)) return;",
        "const fallbackPoint = dragPendingPoint;",
        "window.electronScreen.getCursorPoint()",
        "const point = getDragPointFromScreenPoint(screenPoint);",
        "flushPoint(isUsableDragPoint(point) ? point : fallbackPoint);",
    )
    _assert_source_order(
        crop_state_applied_block,
        "verified niri crop state releases a pending drag without requiring a final point",
        "clearDragCropHoldPending();",
        "if (isUsableDragPoint(point)) {",
        "handleMove(point.localX, point.localY, null, point);",
        "if (dragReleasePending && !dragCropHoldPending) {",
        "clearDragReleasePending();",
        "finishDragState(true, safetyToken);",
    )
    assert "if (!isUsableDragPoint(point)) return;" not in crop_state_applied_block
    _assert_source_contains(
        local_drag_setup,
        "cropApi.getEventCoordinates(sourceEvent)",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "const getDragContainerVirtualRect = () => {",
        "return button drag setup",
    )
    drag_container_rect_block = _source_slice_between(
        local_drag_setup,
        "const getDragContainerVirtualRect = () => {",
        "const getDragScreenPointFromVirtualPoint = (virtualX?: any, virtualY?: any, sourceEvent: any = null, fallbackX: any = virtualX, fallbackY: any = virtualY) => {",
        "return button drag container rect",
    )
    _assert_source_order(
        drag_container_rect_block,
        "plain return-button drag container rect does not include niri crop offset",
        "const getDragContainerVirtualRect = () => {",
        "if (!isDragNiriCropCoordinateActive()) {",
        "left: Number.isFinite(left) ? left : 0,",
        "left: Number(rect.left),",
        "const offset = getDragCropOffset();",
        "left: Number(rect.left) + offset.x",
    )
    _assert_source_contains(
        local_drag_setup,
        "left: Number.isFinite(left) ? left : 0",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "left: Number(rect.left) + offset.x",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "const getDragScreenPointFromVirtualPoint = (virtualX?: any, virtualY?: any, sourceEvent: any = null, fallbackX: any = virtualX, fallbackY: any = virtualY) => {",
        "return button drag setup",
    )
    handle_move_block = _source_slice_between(
        local_drag_setup,
        "const handleMove = (clientX?: any, clientY?: any, sourceEvent: any = null, movePoint: any = null) => {",
        "const scheduleDragCursorPollFrame = () => {",
        "return button drag move handler",
    )
    _assert_source_order(
        handle_move_block,
        "local return-ball drag motion emits client and screen coordinates",
        "const point = movePoint || getDragPoint(sourceEvent, clientX, clientY);",
        "const deltaX = point.virtualX - dragStartVirtualX;",
        "const virtualViewport = _getNekoDesktopVirtualViewportSize();",
        "Math.min(point.virtualX - dragGrabOffsetX, virtualViewport.width - w)",
        "Math.min(point.virtualY - dragGrabOffsetY, virtualViewport.height - h)",
        "const screenPoint = getDragScreenPointFromVirtualPoint(nextVirtualLeft + w / 2, nextVirtualTop + h / 2, sourceEvent, clientX, clientY);",
        "clientX: point.localX,",
        "clientY: point.localY,",
        "screenX: Number.isFinite(screenPoint.x)",
        "screenY: Number.isFinite(screenPoint.y)",
        "deltaX: deltaX,",
        "deltaY: deltaY,",
        "timestamp: Date.now()",
    )
    _assert_source_order(
        handle_move_block,
            "niri return-ball waits for verified full carrier before moving",
            "const movedPastThreshold = _isNekoIdleReturnCatDragMovement(deltaX, deltaY);",
            "if (!movedPastThreshold) return;",
            "_dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-active', {",
            "dragSessionId: dragSafetyToken",
            "!isNiriReturnBallFullCropReady(",
        "dragCropHoldPending = true;",
        "container.style.left = `${nextVirtualLeft}px`;",
        "container.style.top = `${nextVirtualTop}px`;",
    )
    _assert_source_contains(
        handle_move_block,
        "dragPendingPoint = buildDragPointSnapshot(\n"
        "                            point.localX,\n"
        "                            point.localY,\n"
        "                            point.virtualX,\n"
        "                            point.virtualY\n"
        "                        );\n"
        "                        return;",
        "niri return-ball caches the latest point while crop hold is pending",
    )
    _assert_source_contains(
        local_drag_setup,
        "handleMove(point.x, point.y, e, point);",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "handleMove(point.x, point.y, e.touches[0]);",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "const getDragPointFromScreenPoint = (screenPoint?: any) => {",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "const canPollNiriDragCursor = () => {",
        "return button drag setup",
    )
    _assert_source_contains(
        local_drag_setup,
        "typeof window.electronScreen.getCursorPoint === 'function'",
        "return button drag setup",
    )
    cursor_poll_block = _source_slice_between(
        local_drag_setup,
        "const scheduleDragCursorPollFrame = () => {",
        "const startDragCursorPolling = () => {",
        "return button niri cursor poll",
    )
    _assert_source_order(
        cursor_poll_block,
        "niri return-ball cursor polling converts screen cursor into virtual drag motion",
        "window.electronScreen.getCursorPoint()",
        "const point = getDragPointFromScreenPoint(screenPoint);",
        "if (point && isUsableDragPoint(point)) {",
        "handleMove(point.localX, point.localY, null, point);",
    )

    native_drag_motion_block = _source_slice_between(
        app_ui_source,
        "function updateDrag(screenX: any, screenY: any, sourcePoint: any = null)",
        "async function finishDrag(screenX: any, screenY: any, finishOptions?: any)",
        "native return-ball drag motion",
    )
    _assert_source_order(
        native_drag_motion_block,
        "native return-ball drag motion emits client and screen coordinates",
        "reason: 'return-ball-drag-motion'",
        "clientX: sourcePoint && Number.isFinite(sourcePoint.clientX) ? sourcePoint.clientX : screenX,",
        "clientY: sourcePoint && Number.isFinite(sourcePoint.clientY) ? sourcePoint.clientY : screenY,",
        "screenX: screenX",
        "screenY: screenY",
        "deltaX: dx",
        "deltaY: dy",
        "timestamp: Date.now()",
    )
    assert "updateDrag(event.screenX, event.screenY, event);" in app_ui_source
    assert "updateDrag(point.x, point.y, event.touches[0]);" in app_ui_source


def test_idle_thought_bubble_is_sound_triggered_with_fade():
    source = _read_avatar_ui_buttons_source()
    app_ui_source = read_js_parts(APP_UI_PATH)
    css_source = INDEX_CSS_PATH.read_text(encoding="utf-8")

    assert "_NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS = 'is-thought-bubble-active'" in source
    assert "_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS = 'is-thought-bubble-sleeping'" in source
    assert "_NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS = 'is-thought-bubble-popping'" in source
    assert "_NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL = '/static/assets/neko-idle/thought-items/cloud-thought-bubble.gif'" in source
    assert "_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_ASSET_URL = '/static/assets/neko-idle/thought-items/sleeping-zzz.gif'" in source
    assert "_NEKO_IDLE_THOUGHT_BUBBLE_POP_ASSET_URL = '/static/assets/neko-idle/thought-items/cloud-thought-bubble-pop.gif'" in source
    assert "const _NEKO_IDLE_THOUGHT_BUBBLE_ITEM_ASSET_URLS = Object.freeze([" in source
    assert "'/static/assets/neko-idle/thought-items/catnip-pouch.png'" in source
    assert "'/static/assets/neko-idle/thought-items/fish-cookie.png'" in source
    assert "'/static/assets/neko-idle/thought-items/toy-mouse.png'" in source
    assert "fish-cookie-transparent.png" not in source
    assert "_NEKO_IDLE_THOUGHT_BUBBLE_VISIBLE_MS = 5000" in source
    assert "_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_FALLBACK_VISIBLE_MS = 8000" in source
    assert "_NEKO_IDLE_THOUGHT_BUBBLE_POP_VISIBLE_MS = 540" in source
    assert "_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_VISIBLE_MS" not in source
    assert "function _pickNekoIdleThoughtBubbleBgAsset(tier?: any)" in source
    assert "normalizedTier === _NEKO_IDLE_TIER_CAT2 && roll < 1 / 3" in source
    assert "normalizedTier === _NEKO_IDLE_TIER_CAT3 && roll < 2 / 3" in source
    assert "function _getNekoIdleAudioRemainingMs(audio?: any)" in source
    assert "function _getNekoIdleThoughtBubbleVisibleMs(bubbleConfig?: any, audio?: any)" in source
    assert "function _scheduleNekoIdleThoughtBubbleHide(button?: any, token?: any, visibleMs?: any)" in source
    assert "thoughtBubblePopPreloadImage: null," in source
    assert "function _preloadNekoIdleThoughtBubblePopAsset()" in source
    assert "function _setNekoIdleThoughtBubbleFocusable(button?: any, focusable?: any)" in source
    assert "function _isNekoIdleThoughtBubbleEventTarget(event?: any)" in source
    assert "function _isNekoIdleThoughtBubbleEventHit(button?: any, event?: any)" in source
    assert "if (audio) return _getNekoIdleAudioRemainingMs(audio) || _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_FALLBACK_VISIBLE_MS;" in source
    assert "function _getNekoIdleThoughtBubbleBgAssetUrl(assetUrl?: any, restartToken: any = 0)" in source
    assert "function _getNekoIdleThoughtBubbleItemAssetUrl(assetUrl?: any)" in source
    assert "function _pickNekoIdleThoughtBubbleItemAssetUrl(previousAssetUrl: any = '')" in source
    assert "const availableUrls = urls.length > 1 && previousAssetUrl" in source
    assert "urls.filter((url?: any) => url !== previousAssetUrl)" in source
    assert "function _restartNekoIdleThoughtBubbleArt(button?: any, tier?: any)" in source
    assert "function _dispatchNekoIdleThoughtBubblePop(button?: any, detail: any = {})" in source
    assert "function _popNekoIdleThoughtBubble(button?: any, detail: any = {})" in source
    assert "function _handleNekoIdleThoughtBubbleClick(button?: any, event?: any)" in source
    assert "function _clearNekoIdleThoughtBubble(button?: any)" in source
    assert "function _showNekoIdleThoughtBubbleForSound(tier?: any, audio: any = null)" in source
    assert "function _runAfterNekoIdleSoundStarted(state?: any, audio?: any, callback?: any)" in source
    assert "audio.__nekoIdlePlayStarted = playStarted;" in source
    assert "if (state.audio !== audio || audio.paused || audio.ended) return;" in source
    assert "playStarted.then(run).catch(() => {});" in source
    assert "button.__nekoIdleThoughtBubbleTier = normalizedTier;" in source
    assert "if (button.__nekoIdleThoughtBubbleTier && button.__nekoIdleThoughtBubbleTier !== normalizedTier)" in source
    assert "_NEKO_IDLE_THOUGHT_BUBBLE_VISIBLE_MS" in source

    bubble_helper_block = _source_slice_between(
        source,
        "function _showNekoIdleThoughtBubbleForSound(tier?: any, audio: any = null)",
        "function _clearNekoIdleSleepSoundTimer()",
        "thought bubble helper",
    )
    _assert_source_order(
        bubble_helper_block,
        "thought bubble helper",
        "const bubbleConfig = _restartNekoIdleThoughtBubbleArt(button, normalizedTier);",
        "_preloadNekoIdleThoughtBubblePopAsset();",
        "button.classList.add(_NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS);",
        "_setNekoIdleThoughtBubbleFocusable(button, true);",
        "const visibleMs = _getNekoIdleThoughtBubbleVisibleMs(bubbleConfig, audio);",
        "_scheduleNekoIdleThoughtBubbleHide(button, timerToken, visibleMs);",
    )
    _assert_source_contains(
        bubble_helper_block,
        "audio.addEventListener('loadedmetadata'",
        "thought bubble helper",
    )
    _assert_source_contains(
        bubble_helper_block,
        "audio.addEventListener('ended'",
        "thought bubble helper",
    )
    _assert_source_contains(
        bubble_helper_block,
        "audio.addEventListener('error'",
        "thought bubble helper",
    )
    bubble_restart_block = _source_slice_between(
        source,
        "function _restartNekoIdleThoughtBubbleArt(button?: any, tier?: any)",
        "function _showNekoIdleThoughtBubbleForSound(tier?: any, audio: any = null)",
        "thought bubble restart helper",
    )
    _assert_source_contains(
        bubble_restart_block,
        "button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS);",
        "thought bubble restart helper",
    )
    _assert_source_contains(
        bubble_restart_block,
        "button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS);",
        "thought bubble restart helper",
    )
    _assert_source_contains(
        bubble_restart_block,
        "const bubbleConfig = _pickNekoIdleThoughtBubbleBgAsset(tier);",
        "thought bubble restart helper",
    )
    _assert_source_contains(
        bubble_restart_block,
        "button.classList.toggle(_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS, !!bubbleConfig.sleeping);",
        "thought bubble restart helper",
    )
    _assert_source_contains(
        bubble_restart_block,
        "bg.src = _getNekoIdleThoughtBubbleBgAssetUrl(bubbleConfig.assetUrl, button.__nekoIdleThoughtBubbleRestartToken);",
        "thought bubble restart helper",
    )
    _assert_source_contains(
        bubble_restart_block,
        "const item = button.querySelector('.neko-idle-thought-bubble-item');",
        "thought bubble restart helper",
    )
    _assert_source_contains(
        bubble_restart_block,
        "const itemAssetUrl = _pickNekoIdleThoughtBubbleItemAssetUrl(button.__nekoIdleThoughtBubbleItemAssetUrl);",
        "thought bubble restart helper",
    )
    _assert_source_contains(
        bubble_restart_block,
        "button.__nekoIdleThoughtBubbleItemAssetUrl = itemAssetUrl;",
        "thought bubble restart helper",
    )
    _assert_source_contains(
        bubble_restart_block,
        "item.src = _getNekoIdleThoughtBubbleItemAssetUrl(itemAssetUrl);",
        "thought bubble restart helper",
    )
    _assert_source_contains(
        bubble_restart_block,
        "return bubbleConfig;",
        "thought bubble restart helper",
    )
    _assert_source_contains(
        bubble_restart_block,
        "void button.offsetWidth;",
        "thought bubble restart helper",
    )
    bubble_clear_block = _source_slice_between(
        source,
        "function _clearNekoIdleThoughtBubble(button?: any)",
        "function _getNekoIdleAudioRemainingMs(audio?: any)",
        "thought bubble clear helper",
    )
    _assert_source_contains(
        bubble_clear_block,
        "button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS);",
        "thought bubble clear helper",
    )

    sleep_play_block = _source_slice_between(
        source,
        "function _playNekoIdleSleepSound(tier?: any, token?: any, ..._extraArgs: any[])",
        "function _syncNekoIdleSleepSoundForTier(tier?: any)",
        "sleep sound playback",
    )
    _assert_source_order(
        sleep_play_block,
        "sleep sound playback",
        "const sleepSlot = tier === _NEKO_IDLE_TIER_CAT3 ? 'cat3.sleep' : 'cat2.sleep';",
        "_getNekoCatVoiceUrl(sleepSlot),",
        "_runAfterNekoIdleSoundStarted(_nekoIdleSleepSoundState, audio, () => {",
        "if (token !== _nekoIdleSleepSoundState.token || _nekoIdleSleepSoundState.tier !== tier) return;",
        "_showNekoIdleThoughtBubbleForSound(tier, audio);",
    )

    ambient_play_block = _source_slice_between(
        source,
        "function _playNekoIdleCat1AmbientSound(token?: any, ..._extraArgs: any[])",
        "function _stopNekoIdleCat1AmbientSound(options: any = {})",
        "cat1 ambient sound playback",
    )
    _assert_source_order(
        ambient_play_block,
        "cat1 ambient sound playback",
        "const audio = _playNekoIdleSound(",
        "_runAfterNekoIdleSoundStarted(_nekoIdleCat1AmbientSoundState, audio, () => {",
        "_showNekoIdleThoughtBubbleForSound(_NEKO_IDLE_TIER_CAT1, audio);",
        "_playNekoIdleCat1SoundReaction();",
    )
    _assert_source_contains(
        ambient_play_block,
        "token !== _nekoIdleCat1AmbientSoundState.token ||",
        "cat1 ambient sound playback",
    )

    bubble_block = _extract_css_block(css_source, ".neko-idle-thought-bubble")
    assert "opacity: 0;" in bubble_block
    assert "visibility: hidden;" in bubble_block
    assert "transition: opacity 360ms ease, visibility 0s linear 360ms;" in bubble_block

    active_block = _extract_css_block(
        css_source,
        ".neko-idle-return-btn.is-thought-bubble-active .neko-idle-thought-bubble",
    )
    assert "opacity: 1;" in active_block
    assert "visibility: visible;" in active_block
    assert "transition-delay: 0s;" in active_block
    assert "pointer-events: auto;" in active_block
    assert "cursor: pointer;" in active_block

    popping_block = _extract_css_block(
        css_source,
        ".neko-idle-return-btn.is-thought-bubble-popping .neko-idle-thought-bubble",
    )
    assert "pointer-events: none;" in popping_block
    popping_item_block = _extract_css_block(
        css_source,
        ".neko-idle-return-btn.is-thought-bubble-popping .neko-idle-thought-bubble-item",
    )
    assert "display: none;" in popping_item_block
    assert "scale(1.18)" not in css_source

    assert "const thoughtBubble = document.createElement('span');" in source
    assert "thoughtBubble.setAttribute('role', 'button');" in source
    assert "thoughtBubble.setAttribute('tabindex', '-1');" in source
    assert "const thoughtBubbleAriaLabel = typeof window.t === 'function'" in source
    assert "? window.t('buttons.thoughtBubblePop')" in source
    assert ": 'Pop thought bubble';" in source
    assert "thoughtBubble.setAttribute('aria-label', thoughtBubbleAriaLabel);" in source
    assert "thoughtBubble.setAttribute('data-i18n-aria', 'buttons.thoughtBubblePop');" in source
    assert "const stopThoughtBubblePointerStart = (event?: any) => {" in source
    assert "thoughtBubble.addEventListener('mousedown', stopThoughtBubblePointerStart);" in source
    assert "event.preventDefault();" in source
    assert "thoughtBubble.addEventListener('touchstart', stopThoughtBubblePointerStart, { passive: false });" in source
    assert "thoughtBubble.addEventListener('touchend', (event?: any) => {" in source
    assert "_handleNekoIdleThoughtBubbleClick(returnBtn, event);" in source
    assert "const thoughtBubbleBg = document.createElement('img');" in source
    assert "thoughtBubbleBg.className = 'neko-idle-thought-bubble-bg';" in source
    assert "thoughtBubbleBg.src = _getNekoIdleThoughtBubbleBgAssetUrl(_NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL);" in source
    assert "const thoughtBubbleItem = document.createElement('img');" in source
    assert "thoughtBubbleItem.className = 'neko-idle-thought-bubble-item';" in source
    assert "thoughtBubbleItem.src = _getNekoIdleThoughtBubbleItemAssetUrl(_NEKO_IDLE_THOUGHT_BUBBLE_ITEM_ASSET_URLS[0]);" in source
    assert "thoughtBubble.appendChild(thoughtBubbleBg);" in source
    assert "thoughtBubble.appendChild(thoughtBubbleItem);" in source

    bubble_pop_block = _source_slice_between(
        source,
        "function _popNekoIdleThoughtBubble(button?: any, detail: any = {})",
        "function _handleNekoIdleThoughtBubbleClick(button?: any, event?: any)",
        "thought bubble pop helper",
    )
    _assert_source_order(
        bubble_pop_block,
        "thought bubble pop helper",
        "_preloadNekoIdleThoughtBubblePopAsset();",
        "button.__nekoIdleThoughtBubbleTimerToken = (button.__nekoIdleThoughtBubbleTimerToken || 0) + 1;",
        "button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS);",
        "button.classList.add(_NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS);",
        "_setNekoIdleThoughtBubbleFocusable(button, false);",
        "_NEKO_IDLE_THOUGHT_BUBBLE_POP_ASSET_URL,",
        "_dispatchNekoIdleThoughtBubblePop(button, detail);",
        "_scheduleNekoIdleThoughtBubbleHide(button, timerToken, _NEKO_IDLE_THOUGHT_BUBBLE_POP_VISIBLE_MS);",
    )
    _assert_source_contains(
        bubble_pop_block,
        "button.__nekoIdleThoughtBubbleAudio = null;",
        "thought bubble pop helper",
    )
    dispatch_pop_block = _source_slice_between(
        source,
        "function _dispatchNekoIdleThoughtBubblePop(button?: any, detail: any = {})",
        "function _popNekoIdleThoughtBubble(button?: any, detail: any = {})",
        "thought bubble pop dispatch helper",
    )
    assert "new CustomEvent('neko:thought-bubble-pop'" in dispatch_pop_block
    assert "source: detail.source || 'click'" in dispatch_pop_block
    hide_bubble_block = _source_slice_between(
        source,
        "function _hideNekoIdleThoughtBubble(button?: any, token?: any)",
        "function _restartNekoIdleThoughtBubbleArt(button?: any, tier?: any)",
        "thought bubble hide helper",
    )
    assert "_NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS" not in hide_bubble_block
    assert "_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS" not in hide_bubble_block

    return_click_block = _source_slice_between(
        source,
        "returnBtn.addEventListener('click', (e?: any) => {",
        "const thoughtBubble = document.createElement('span');",
        "return button click handler before thought bubble",
    )
    _assert_source_order(
        return_click_block,
        "return button ignores thought bubble clicks",
        "if (_isNekoIdleThoughtBubbleEventHit(returnBtn, e)) {",
        "e.preventDefault();",
        "e.stopPropagation();",
        "return;",
        "_finishNekoIdleReturnDragAction(returnBtn, { restoreArt: false });",
    )
    assert "returnBtn.addEventListener('mouseenter', (event?: any) => {" in source
    assert "if (_isNekoIdleThoughtBubbleEventHit(returnBtn, event)) return;" in source
    assert "_playNekoIdleHoverArt(returnArt, tier, { userInitiated: true });" in source
    hover_leave_block = _source_slice_between(
        source,
        "returnBtn.addEventListener('mouseleave', () => {",
        "returnBtn.addEventListener('click', (e?: any) => {",
        "return button hover leave completion",
    )
    assert "_isNekoIdleThoughtBubbleEventHit" not in hover_leave_block
    _assert_source_order(
        hover_leave_block,
        "return button only completes an active hover",
        "if (!(returnArt as any).__nekoIdleHoverSrc) return;",
        "_finishNekoIdleHoverArtAfterPlayback(returnArt, tier);",
    )
    native_drag_block = _source_slice_between(
        app_ui_source,
        "function isThoughtBubbleEventTarget(event: any) {",
        "state.handleMouseMove = (event: any) => {",
        "desktop native return-ball drag thought bubble guard",
    )
    _assert_source_order(
        native_drag_block,
        "desktop native return-ball drag thought bubble guard",
        "const bubble = target.closest('.neko-idle-thought-bubble');",
        "return !!(bubble && bubble.closest('.neko-idle-return-btn.is-thought-bubble-active'));",
        "state.handleMouseDown = (event: any) => {",
        "if (isThoughtBubbleEventTarget(event)) return;",
        "beginDrag(event.screenX, event.screenY, event);",
    )
    assert (
        "state.handleTouchStart = (event: any) => {"
        "\n            if (isVisitCatSceneActiveForReturnBallDrag()) return;"
        "\n            if (isThoughtBubbleEventTarget(event)) return;"
    ) in app_ui_source
    native_touch_drag_block = _source_slice_between(
        app_ui_source,
        "state.handleTouchStart = (event: any) => {",
        "state.handleTouchMove = (event: any) => {",
        "desktop native return-ball touch drag start",
    )
    native_touch_lock_block = _source_slice_between(
        native_touch_drag_block,
        "if (window.NekoEdgePeekController && window.NekoEdgePeekController.shouldBlockReturnBallDrag(edgeButton, container)) {",
        "const point = getTouchScreenPoint(event.touches[0]);",
        "locked native touch returns before starting a drag",
    )
    assert "preventDefault" not in native_touch_lock_block
    _assert_source_order(
        native_touch_lock_block,
        "locked native touch preserves tap activation while blocking drag propagation",
        "event.stopImmediatePropagation();",
        "return;",
    )
    # Scope the ordinary drag assertions past the early-return guard: the same
    # propagation call occurs in both branches, and the helper finds the first.
    native_touch_unlocked_block = native_touch_drag_block[
        native_touch_drag_block.index("const point = getTouchScreenPoint(event.touches[0]);"):
    ]
    _assert_source_order(
        native_touch_unlocked_block,
        "desktop native return-ball touch drag blocks default gestures before drag",
        "const point = getTouchScreenPoint(event.touches[0]);",
        "if (!point) return;",
        "event.preventDefault();",
        "event.stopImmediatePropagation();",
        "beginDrag(point.x, point.y, event);",
    )

    bubble_bg_block = _extract_css_block(css_source, ".neko-idle-thought-bubble-bg")
    assert "position: absolute;" in bubble_bg_block
    assert "inset: 0;" in bubble_bg_block
    assert "width: 100%;" in bubble_bg_block
    assert "height: 100%;" in bubble_bg_block
    assert "object-fit: contain;" in bubble_bg_block
    assert "transform-origin: center center;" in bubble_bg_block

    with Image.open(THOUGHT_BUBBLE_POP_ASSET_PATH) as pop_asset:
        pop_durations = []
        pop_bboxes = []
        for frame_index in range(pop_asset.n_frames):
            pop_asset.seek(frame_index)
            pop_durations.append(pop_asset.info.get("duration"))
            pop_bboxes.append(pop_asset.convert("RGBA").getchannel("A").getbbox())
        assert pop_asset.size == (248, 244)
        assert pop_asset.n_frames == 6
        assert pop_durations == [80, 90, 100, 120, 150, 520]
        assert sum(pop_durations) == 1060
        assert sum(duration for duration, bbox in zip(pop_durations, pop_bboxes) if bbox is not None) == 540
        assert pop_bboxes[-1] is None
        assert pop_bboxes[0] == (8, 49, 248, 202)

    bubble_item_block = _extract_css_block(css_source, ".neko-idle-thought-bubble-item")
    assert "position: absolute;" in bubble_item_block
    assert "left: 50%;" in bubble_item_block
    assert "top: 36%;" in bubble_item_block
    assert "width: 47%;" in bubble_item_block
    assert "max-height: 38%;" in bubble_item_block
    assert "transform: translate(-50%, -50%);" in bubble_item_block
    assert "animation:" not in bubble_item_block
    active_item_block = _extract_css_block(
        css_source,
        ".neko-idle-return-btn.is-thought-bubble-active .neko-idle-thought-bubble-item",
    )
    assert "animation: neko-idle-thought-bubble-item-float 3600ms steps(24, end) infinite;" in active_item_block
    assert "@keyframes neko-idle-thought-bubble-item-float" in css_source
    assert "25% { transform: translate(-50%, calc(-50% - 1px)); }" in css_source
    assert "75% { transform: translate(-50%, calc(-50% + 1px)); }" in css_source
    thought_bubble_reduced_motion_block = _source_slice_between(
        css_source,
        "@media (prefers-reduced-motion: reduce) {\n    .neko-idle-return-btn.is-thought-bubble-active .neko-idle-thought-bubble-item",
        ".neko-idle-return-btn[data-neko-idle-tier=\"cat1\"] .neko-idle-thought-bubble",
        "thought bubble reduced motion block",
    )
    assert "animation: none;" in thought_bubble_reduced_motion_block
    sleeping_item_block = _extract_css_block(
        css_source,
        ".neko-idle-return-btn.is-thought-bubble-sleeping .neko-idle-thought-bubble-item",
    )
    assert "display: none;" in sleeping_item_block


def test_sleeping_cat_tiers_schedule_soft_random_sound_once_per_interval():
    source = _read_avatar_ui_buttons_source()

    assert "Dev-only short interval for CAT2/CAT3 sleep sounds and their thought bubble." not in source
    assert "window.nekoIdleCatAudio = Object.freeze({" in source
    assert "isEnabled: isNekoIdleCatAudioEnabled," in source
    assert "setEnabled: setNekoIdleCatAudioEnabled," in source
    assert "let _nekoIdleCatAudioEnabledMemory = true;" in source
    assert "_NEKO_IDLE_SLEEP_SOUND_INTERVAL_MS = 5 * 60 * 1000" in source
    assert "_NEKO_IDLE_SLEEP_SOUND_VOLUME = 0.06" in source
    cat_audio_setting_block = _source_slice_between(
        source,
        "function isNekoIdleCatAudioEnabled()",
        "function _getActiveNekoIdleReturnTier()",
        "cat audio setting block",
    )
    assert "_nekoIdleCatAudioEnabledMemory = enabled;" in cat_audio_setting_block
    assert "return _nekoIdleCatAudioEnabledMemory;" in cat_audio_setting_block
    assert "_nekoIdleCatAudioEnabledMemory = next;" in cat_audio_setting_block
    assert "function _playNekoIdleSound(state?: any, src?: any, volume?: any)" in source
    assert "if (!isNekoIdleCatAudioEnabled()) {" in source
    assert "_stopNekoIdleSoundAudio(state);" in source
    assert "_stopNekoIdleSleepSound();" in source
    assert "function _getActiveNekoIdleReturnTier()" in source
    active_tier_block = _source_slice_between(
        source,
        "function _getActiveNekoIdleReturnTier()",
        "function _stopNekoIdleCat1ActionSounds()",
        "active return tier lookup block",
    )
    assert "_forEachNekoIdleReturnButton((button?: any) => {" in active_tier_block
    assert "button.getAttribute('data-neko-idle-tier')" in active_tier_block
    assert "_readNekoAutoGoodbyeVisualTier()" in active_tier_block
    sleep_sync_block = _source_slice_between(
        source,
        "function _syncNekoIdleSleepSoundForTier(tier?: any)",
        "function _clearNekoIdleCat1AmbientSoundTimer()",
        "sleep sound sync block",
    )
    assert "if (!isNekoIdleCatAudioEnabled()) {" in sleep_sync_block
    assert "_stopNekoIdleSleepSound({ reason: 'audio-disabled' });" in sleep_sync_block
    assert "[_NEKO_IDLE_TIER_CAT2]" in source
    assert "[_NEKO_IDLE_TIER_CAT3]" in source
    assert "srcs: Object.freeze([" in source
    assert "..._getNekoCatVoiceUrls('cat2.sleep')" in source
    assert "..._getNekoCatVoiceUrls('cat3.sleep')" in source
    assert "function _pickNekoIdleSleepSoundSrc" not in source
    assert "_playNekoIdleSound(" in source
    assert "_getNekoCatVoiceUrl(sleepSlot)" in source
    sfx_gain_block = _source_slice_between(
        source,
        "function _readNekoIdleSfxGain()",
        "function _prepareNekoIdleSound(state?: any, src?: any, volume?: any)",
        "idle sound sfx gain helper block",
    )
    assert "typeof window.getSfxGain === 'function'" in sfx_gain_block
    assert "Math.max(0, Math.min(1, sfxGain))" in sfx_gain_block
    prepare_sound_block = _source_slice_between(
        source,
        "function _prepareNekoIdleSound(state?: any, src?: any, volume?: any)",
        "function _startNekoIdleSound(state?: any, audio?: any, options: any = {})",
        "prepare idle sound block",
    )
    assert "const sfxGain = _readNekoIdleSfxGain();" in prepare_sound_block
    assert "if (!isNekoIdleCatAudioEnabled() || sfxGain <= 0) {" in prepare_sound_block
    assert "_stopNekoIdleSoundAudio(state);" in prepare_sound_block
    assert "audio.__nekoIdleBaseVolume = Math.max(0, Math.min(1, Number(volume) || 0.2));" in prepare_sound_block
    assert "audio.volume = audio.__nekoIdleBaseVolume * sfxGain;" in prepare_sound_block
    start_sound_block = _source_slice_between(
        source,
        "function _startNekoIdleSound(state?: any, audio?: any, options: any = {})",
        "function _playNekoIdleSound(state?: any, src?: any, volume?: any)",
        "start idle sound block",
    )
    assert "const sfxGain = _readNekoIdleSfxGain();" in start_sound_block
    assert "if (sfxGain <= 0) {" in start_sound_block
    assert "_stopNekoIdleSoundAudio(state);" in start_sound_block
    assert "if (typeof audio.__nekoIdleBaseVolume === 'number') audio.volume = audio.__nekoIdleBaseVolume * sfxGain;" in start_sound_block
    assert "audio.__nekoIdlePlayStarted = playStarted;" in start_sound_block
    assert "audio.dispatchEvent(new Event('error'));" in start_sound_block
    assert "function _scheduleNekoIdleSleepSoundInterval" not in source
    assert "_syncNekoIdleSleepSoundForTier(detail.tier)" in source
    assert "_stopNekoIdleSleepSoundAudio({ reason: 'tier-change' });" in source
    assert "_clearNekoIdleSleepSoundTimer()" in source


def test_idle_sound_playback_applies_sfx_gain_and_mute_gates():
    script = """
const assert = require('node:assert/strict');
const path = require('node:path');
const vm = require('node:vm');
const { readAvatarPartSource } = require(path.join(__PROJECT_ROOT__, 'tests', 'frontend', '_avatar_base_vm_helper.cjs'));

const fullSource = readAvatarPartSource('idle-assets-and-question.js');
const startMarker = 'function _stopNekoIdleSoundAudio(';
const endMarker = 'function _runAfterNekoIdleSoundStarted(';
const startIdx = fullSource.indexOf(startMarker);
const endIdx = fullSource.indexOf(endMarker, startIdx);
assert.notEqual(startIdx, -1, 'missing _stopNekoIdleSoundAudio');
assert.notEqual(endIdx, -1, 'missing _runAfterNekoIdleSoundStarted');
const snippet = fullSource.slice(startIdx, endIdx);

let catAudioEnabled = true;
let createdAudios = [];
let nextPlayBehavior = 'resolve';

class FakeEvent {
    constructor(type) {
        this.type = type;
    }
}

class FakeAudio {
    constructor(src) {
        this.src = src;
        this.preload = '';
        this.volume = 1;
        this.currentTime = 1.5;
        this.paused = false;
        this.ended = false;
        this.pauseCount = 0;
        this.playCalls = [];
        this.dispatchedEvents = [];
        this.listeners = new Map();
        createdAudios.push(this);
    }
    addEventListener(type, fn) {
        if (!this.listeners.has(type)) this.listeners.set(type, []);
        this.listeners.get(type).push(fn);
    }
    dispatchEvent(event) {
        this.dispatchedEvents.push(event.type);
        const fns = this.listeners.get(event.type) || [];
        for (const fn of fns) fn(event);
    }
    pause() {
        this.paused = true;
        this.pauseCount += 1;
    }
    play() {
        this.playCalls.push({ volume: this.volume });
        if (nextPlayBehavior === 'reject') {
            return Promise.reject(new Error('play blocked'));
        }
        return Promise.resolve();
    }
}

const sandboxWindow = {
    Audio: FakeAudio,
};

const sandbox = {
    window: sandboxWindow,
    Event: FakeEvent,
    console,
    cancelAnimationFrame: () => {},
    requestAnimationFrame: () => 0,
    performance: { now: () => 0 },
    isNekoIdleCatAudioEnabled: () => catAudioEnabled,
    _buildNekoIdleSoundUrl: (src) => src,
};

const ctx = vm.createContext(sandbox);
vm.runInContext(snippet, ctx);

const approxEqual = (actual, expected, msg) => {
    assert.ok(Math.abs(actual - expected) < 1e-9, `${msg}: expected ${expected}, got ${actual}`);
};

let completed = false;
process.on('exit', () => {
    if (!completed) {
        console.error('idle sound harness did not complete');
        process.exitCode = 1;
    }
});

async function run() {
    // 1. Without window.getSfxGain (preview pages), play at clamped base volume with 0.2 fallback.
    const state = { audio: null, fadeFrame: 0, fadeToken: 0 };
    const sleepAudio = ctx._playNekoIdleSound(state, '/cat2-sleep1.mp3', 0.06);
    assert.ok(sleepAudio);
    approxEqual(sleepAudio.__nekoIdleBaseVolume, 0.06, 'sleep base volume');
    approxEqual(sleepAudio.volume, 0.06, 'sleep effective volume without getSfxGain');
    assert.equal(sleepAudio.playCalls.length, 1);
    approxEqual(sleepAudio.playCalls[0].volume, 0.06, 'volume observed at play()');

    const fallbackAudio = ctx._playNekoIdleSound(state, '/fallback.mp3', undefined);
    approxEqual(fallbackAudio.__nekoIdleBaseVolume, 0.2, 'fallback base volume');
    approxEqual(fallbackAudio.volume, 0.2, 'fallback effective volume');

    const clampedHighAudio = ctx._playNekoIdleSound(state, '/high.mp3', 2.5);
    approxEqual(clampedHighAudio.__nekoIdleBaseVolume, 1, 'upper volume clamp');
    approxEqual(clampedHighAudio.volume, 1, 'upper effective volume');

    // 2. window.getSfxGain scales effective volume, clamps > 1, and falls back on non-finite values.
    sandboxWindow.getSfxGain = () => 0.5;
    const scaledAudio = ctx._playNekoIdleSound(state, '/cat3-sleep1.mp3', 0.06);
    assert.ok(scaledAudio);
    approxEqual(scaledAudio.__nekoIdleBaseVolume, 0.06, 'scaled base volume preserved');
    approxEqual(scaledAudio.volume, 0.03, 'scaled volume at 0.5 gain');
    approxEqual(scaledAudio.playCalls[0].volume, 0.03, 'scaled volume observed at play()');

    sandboxWindow.getSfxGain = () => 1.8;
    const highGainAudio = ctx._playNekoIdleSound(state, '/cat3-sleep2.mp3', 0.06);
    approxEqual(highGainAudio.volume, 0.06, 'gain > 1 clamps to 1');

    sandboxWindow.getSfxGain = () => Number.NaN;
    const nanGainAudio = ctx._playNekoIdleSound(state, '/cat2-sleep2.mp3', 0.06);
    approxEqual(nanGainAudio.volume, 0.06, 'non-finite gain falls back to 1');

    // 3. Muted SFX (gain <= 0) stops active audio and skips creating a new Audio instance.
    const countBeforeMute = createdAudios.length;
    sandboxWindow.getSfxGain = () => 0;
    const mutedResult = ctx._prepareNekoIdleSound(state, '/muted.mp3', 0.06);
    assert.equal(mutedResult, null);
    assert.equal(state.audio, null);
    assert.equal(nanGainAudio.pauseCount, 1);
    assert.equal(nanGainAudio.currentTime, 0);
    assert.equal(createdAudios.length, countBeforeMute);

    sandboxWindow.getSfxGain = () => -0.25;
    const negativeGainResult = ctx._prepareNekoIdleSound(state, '/negative.mp3', 0.06);
    assert.equal(negativeGainResult, null);
    assert.equal(createdAudios.length, countBeforeMute);

    // 4. Cat audio toggle disabled stops active audio even when SFX gain is 1.
    sandboxWindow.getSfxGain = () => 1;
    const activeAudio = ctx._playNekoIdleSound(state, '/active.mp3', 0.06);
    assert.ok(activeAudio);
    const countBeforeDisable = createdAudios.length;
    catAudioEnabled = false;
    const disabledResult = ctx._prepareNekoIdleSound(state, '/disabled.mp3', 0.06);
    assert.equal(disabledResult, null);
    assert.equal(state.audio, null);
    assert.equal(activeAudio.pauseCount, 1);
    assert.equal(createdAudios.length, countBeforeDisable);
    catAudioEnabled = true;

    // 5. Delayed start applies gain at prepare time and recomputes from current getSfxGain before play().
    sandboxWindow.getSfxGain = () => 0.5;
    const delayedAudio = ctx._prepareNekoIdleSound(state, '/delayed.mp3', 0.12);
    assert.ok(delayedAudio);
    approxEqual(delayedAudio.__nekoIdleBaseVolume, 0.12, 'prepared base volume');
    approxEqual(delayedAudio.volume, 0.06, 'prepared volume scaled at gain 0.5');
    sandboxWindow.getSfxGain = () => 0.25;
    const startedDelayed = ctx._startNekoIdleSound(state, delayedAudio);
    assert.equal(startedDelayed, delayedAudio);
    assert.equal(delayedAudio.playCalls.length, 1);
    approxEqual(delayedAudio.playCalls[0].volume, 0.03, 'recomputed volume before delayed play()');
    approxEqual(delayedAudio.__nekoIdleBaseVolume, 0.12, 'base volume unchanged after delayed play');

    // 6. Delayed start stops and aborts when SFX gain becomes 0 before start.
    sandboxWindow.getSfxGain = () => 1;
    const mutedBeforeStartAudio = ctx._prepareNekoIdleSound(state, '/delayed-mute.mp3', 0.12);
    assert.ok(mutedBeforeStartAudio);
    sandboxWindow.getSfxGain = () => 0;
    const abortedStart = ctx._startNekoIdleSound(state, mutedBeforeStartAudio);
    assert.equal(abortedStart, null);
    assert.equal(state.audio, null);
    assert.equal(mutedBeforeStartAudio.pauseCount, 1);
    assert.equal(mutedBeforeStartAudio.playCalls.length, 0);

    // 7. Rejected play() clears state.audio and dispatches error event.
    sandboxWindow.getSfxGain = () => 0.5;
    nextPlayBehavior = 'reject';
    const rejectedAudio = ctx._playNekoIdleSound(state, '/rejected.mp3', 0.06);
    assert.ok(rejectedAudio);
    assert.ok(rejectedAudio.__nekoIdlePlayStarted && typeof rejectedAudio.__nekoIdlePlayStarted.then === 'function');
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(state.audio, null);
    assert.deepEqual(rejectedAudio.dispatchedEvents, ['error']);

    completed = true;
    process.stdout.write('ok');
}

run().catch((err) => {
    console.error(err);
    process.exitCode = 1;
});
""".replace("__PROJECT_ROOT__", json.dumps(str(PROJECT_ROOT)))

    result = _run_node_harness(script)
    assert result.returncode == 0, f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    assert result.stdout.strip() == "ok"


def test_cat1_voice_sounds_are_limited_to_non_drag_and_drag_states():
    source = _read_avatar_ui_buttons_source()

    assert "Dev-only short interval for tuning cat sounds and the linked thought bubble." not in source
    assert "_NEKO_IDLE_CAT1_AMBIENT_SOUND_INTERVAL_MS = 3 * 60 * 1000" in source
    assert "_NEKO_IDLE_CAT1_EAT_SOUND_VOLUME = 0.12" in source
    assert "_NEKO_IDLE_CAT1_PLAY_SOUND_VOLUME = 0.10" in source
    assert "_NEKO_IDLE_CAT1_AMBIENT_SOUND_VOLUME = 0.10" in source
    assert "_NEKO_IDLE_CAT1_DRAG_SOUND_VOLUME = 0.12" in source
    assert "_NEKO_IDLE_CAT1_DRAG_SOUND_FADE_OUT_MS = 900" in source
    assert "_getNekoCatVoiceUrl('cat1.ambient')" in source
    assert "_getNekoCatVoiceUrl('cat1.drag')" in source
    assert "_getNekoCatVoiceUrl('cat1.rapid_drag')" in source
    # Sounds are looked up per call; no load-time URL constants linger beside the registry.
    for retired in ("_NEKO_IDLE_CAT1_AMBIENT_SOUND_URLS", "_NEKO_IDLE_CAT1_DRAG_SOUND_URL",
                    "_NEKO_IDLE_CAT1_RAPID_DRAG_SOUND_URL", "_NEKO_IDLE_CAT1_EAT_SOUND_URL",
                    "_NEKO_IDLE_CAT1_PLAY_SOUND_URL", "_NEKO_IDLE_CAT1_CHAT_HISS_SOUND_URL"):
        assert retired not in source, retired
    assert "const _nekoIdleCat1RapidDragSoundState: any = {" in source
    assert "function _scheduleNekoIdleCat1AmbientSoundInterval" not in source
    assert "urls[Math.floor(Math.random() * urls.length)]" in source
    assert "normalizedTier !== _NEKO_IDLE_TIER_CAT1 || _isAnyNekoIdleReturnDragActionActive()" in source
    assert "_playNekoIdleCat1SoundReaction()" in source
    assert "state.targetKind !== _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE" in source
    assert "_playNekoIdleHoverArt(art, _NEKO_IDLE_TIER_CAT1);" in source
    assert "if (options.userInitiated !== true) return;" in source
    assert "const reactionSrc = art.__nekoIdleHoverSrc;" in source
    assert "const reactionStartedAt = Math.max(0, Number(art.__nekoIdleHoverStartedAt) || Date.now());" in source
    assert "_finishNekoIdleHoverArtAfterPlayback(art, _NEKO_IDLE_TIER_CAT1);" in source
    assert "_playNekoIdleCat1DragSound(tier, { reason: 'return-ball-drag-active' })" in source
    assert "_fadeOutNekoIdleCat1DragSound()" in source
    assert "_fadeOutNekoIdleSoundAudio(_nekoIdleCat1DragSoundState, _NEKO_IDLE_CAT1_DRAG_SOUND_FADE_OUT_MS)" in source
    assert "_fadeOutNekoIdleSoundAudio(_nekoIdleCat1RapidDragSoundState, _NEKO_IDLE_CAT1_DRAG_SOUND_FADE_OUT_MS)" in source
    assert "audio.volume = Math.max(0, startVolume * (1 - progress))" in source
    assert "_normalizeNekoIdleReturnTier(tier) !== _NEKO_IDLE_TIER_CAT1" in source
    assert "_syncNekoIdleCat1AmbientSoundForTier(detail.tier)" in source
    assert "_stopNekoIdleCat1AmbientSound()" in source
    assert "_syncNekoIdleCat1AmbientSoundForTier(_getActiveNekoIdleReturnTier())" in source
    assert "function _stopNekoIdleCat1ActionSounds()" in source
    action_sound_stop_block = _source_slice_between(
        source,
        "function _stopNekoIdleCat1ActionSounds()",
        "export const AvatarButtonMixin: any = {",
        "cat1 action sound stop block",
    )
    assert "_stopNekoIdleSoundAudio(button.__nekoIdleCat1EatActionState);" in action_sound_stop_block
    assert "_stopNekoIdleSoundAudio(button.__nekoIdleCat1PlayActionState);" in action_sound_stop_block
    assert "neko:idle-cat-audio-setting-changed" not in source
    ambient_sync_block = _source_slice_between(
        source,
        "function _syncNekoIdleCat1AmbientSoundForTier(tier?: any)",
        "function _playNekoIdleCat1DragSound(tier?: any, options: any = {})",
        "cat1 ambient sync block",
    )
    assert "if (!isNekoIdleCatAudioEnabled()) {" in ambient_sync_block
    assert "_stopNekoIdleCat1AmbientSound({ reason: 'audio-disabled' });" in ambient_sync_block

    rapid_drag_sound_block = _source_slice_between(
        source,
        "function _playNekoIdleCat1RapidDragSound(tier?: any, options: any = {})",
        "function _fadeOutNekoIdleCat1DragSound()",
        "cat1 rapid drag sound",
    )
    _assert_source_order(
        rapid_drag_sound_block,
        "cat1 rapid drag sound",
        "_stopNekoIdleSoundAudio(_nekoIdleCat1DragSoundState);",
        "_playNekoIdleSound(",
        "_nekoIdleCat1RapidDragSoundState,",
        "_getNekoCatVoiceUrl('cat1.rapid_drag'),",
    )

    normal_drag_sound_block = _source_slice_between(
        source,
        "function _playNekoIdleCat1DragSound(tier?: any, options: any = {})",
        "function _playNekoIdleCat1RapidDragSound(tier?: any, options: any = {})",
        "cat1 normal drag sound",
    )
    _assert_source_order(
        normal_drag_sound_block,
        "cat1 normal drag sound",
        "_stopNekoIdleSoundAudio(_nekoIdleCat1RapidDragSoundState);",
        "_playNekoIdleSound(",
        "_nekoIdleCat1DragSoundState,",
        "_getNekoCatVoiceUrl('cat1.drag'),",
    )


def test_cat1_walk_to_minimized_chat_contract_is_present():
    source = _read_avatar_ui_buttons_source()
    app_ui_source = read_js_parts(PROJECT_ROOT / "static" / "app" / "app-ui")

    assert "_NEKO_IDLE_CAT1_SUBSTATE_WALKING = 'walking-to-chat'" in source
    assert "_NEKO_IDLE_CAT1_SUBSTATE_STRETCH" not in source
    assert '_NEKO_IDLE_CAT1_CHAT_GAP_PX = 24' in source
    assert '_NEKO_IDLE_CAT1_MINIMIZED_RIGHT_TO_LEFT_APPROACH_PX = 0' in source
    assert 'function _getNekoIdleCat1MinimizedSideApproachOffsetPx(facingRight?: any, chatRect?: any)' in source
    assert 'if (facingRight) return 0;' in source
    assert 'chatRect.right + profile.target.gapPx - approachOffsetPx' in source
    assert 'approachOffsetPx: approachOffsetPx' in source
    assert '_NEKO_IDLE_CAT1_WALK_SPEED_PX_PER_SEC = 82' in source
    assert '_NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX = 14' in source
    assert '_NEKO_IDLE_CAT1_WALK_MAX_SPEED_RATE = 1.5' in source
    assert '_NEKO_IDLE_CAT1_WALK_DISTANCE_INCREASE_THRESHOLD_PX' in source
    assert '_NEKO_IDLE_CAT1_WALK_DISTANCE_GROWTH_FOR_MAX_RATE_PX' in source
    assert '_NEKO_IDLE_CAT1_STRETCH_FINAL_HOLD_MS = 700' in source
    assert '_NEKO_IDLE_CAT1_WALK_ENTER_DISTANCE_PX = 180' in source
    assert '_NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX' in source
    assert '_NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX' in source
    assert '_NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_SPEED_PX_PER_SEC = 1100' in source
    assert '_NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_STEP_PX = 210' in source
    assert '_NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_FAST_MOVE_COUNT = 3' in source
    assert 'compactTopEdgeFastMoveCount: 0' in source
    assert 'state.compactTopEdgeFastMoveCount = 0' in source
    assert 'state.compactTopEdgeFastMoveCount >= _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_FAST_MOVE_COUNT' in source
    assert "function _postNekoIdleCat1CompactMirrorState(payload?: any)" in source
    assert "new CustomEvent('neko:idle-cat1-compact-mirror-state'" in source
    assert "via: 'local'" in source
    assert "return dispatchedLocal;" in source
    mirror_active_block = source.split(
        "const surfaceScreenRect = _getNekoIdleScreenRectFromCompactSurfaceRect(options.surfaceRect)",
        1,
    )[1].split("if (!posted) return false;", 1)[0]
    _assert_source_order(
        mirror_active_block,
        "cat1 compact mirror active payload",
        "const assetUrl = options.assetUrl || currentArtUrl || _getNekoIdleReturnAssetUrl(_NEKO_IDLE_TIER_CAT1);",
        "const artLayout = requestedArtLayout === 'wide-centered' || requestedArtLayout === 'tall-bottom'",
        "_postNekoIdleCat1CompactMirrorState({",
        "active: true,",
        "assetUrl,",
        "artLayout,",
    )
    mirror_state_block = source.split("function _setNekoIdleCat1CompactMirrorActive", 1)[1].split(
        "const surfaceScreenRect = _getNekoIdleScreenRectFromCompactSurfaceRect(options.surfaceRect)",
        1,
    )[0]
    assert "inactiveReason === 'compact-surface-settled'" in mirror_state_block
    assert "clearTimeout(container.__nekoIdleCat1CompactMirrorSettleTimer);" in mirror_state_block
    immediate_clear_index = mirror_state_block.rindex("clearTimeout(container.__nekoIdleCat1CompactMirrorSettleTimer);")
    assert mirror_state_block.index("inactiveReason === 'compact-surface-settled'") < immediate_clear_index
    assert immediate_clear_index < mirror_state_block.index(
        "if (!container.__nekoIdleCat1CompactMirrorActive) return true;"
    )
    assert "_syncNekoIdleCat1CompactMirrorReaction(button, container, reactionSrc, 'cat1-sound-reaction')" in source
    assert "_getNekoIdleAnimationDurationMs(reactionSrc)" in source
    assert "const remainingMs = Math.max(0, (Number(durationMs) || 0) - elapsedMs);" in source
    assert '_NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW' in source
    assert '_NEKO_IDLE_RETURN_SUBACTION_PROFILES' in source
    assert '_getNekoIdleReturnSubactionProfile' in source
    assert '_getNekoIdleReturnSubactionState' in source
    assert 'preserveObservers' in source
    assert "{ resetArt: true, preserveObservers: true }" in source
    assert source.count("{ resetArt: true, preserveObservers: true }") >= 2
    assert '_getNekoIdleCat1Target' in source
    assert '_startNekoIdleCat1Walk' in source
    assert '_stepNekoIdleCat1Walk' in source
    assert '_scheduleNekoIdleCat1WalkStart' in source
    assert '_updateNekoIdleCat1WalkSpeedRate' in source
    assert '_resetNekoIdleCat1WalkSpeed' in source
    assert 'profile.target.speedPxPerSec * speedRate * elapsedMs' in source
    assert 'data-neko-gif-playback-rate' in source
    assert '--neko-idle-gif-playback-rate' in source
    assert '_applyNekoIdleGifPlaybackRate' in source
    assert '_clearNekoIdleGifPlaybackSource' in source
    assert 'Math.round(originalDelayCs / playbackRate)' in source
    assert '_pickNekoIdleReturnSubactionStartDelayMs' in source
    assert 'startDelay' in source
    assert 'pendingWalkTimer' in source
    assert 'pendingWalkReady' in source
    assert '_cancelNekoIdleReturnPendingWalk' in source
    walk_start_block = source[
        source.index('function _scheduleNekoIdleCat1WalkStart'):
        source.index('function _canScheduleNekoIdleCat1PairMove')
    ]
    assert "if (art && art.__nekoIdleHoverSrc)" in walk_start_block
    assert "_finishNekoIdleHoverArtAfterPlayback(art, profile.tier)" in walk_start_block
    assert walk_start_block.index("if (art && art.__nekoIdleHoverSrc)") < walk_start_block.index("if (state.pendingWalkReady)")
    assert '_NEKO_IDLE_CAT1_WALK_LONG_DELAY_MAX_MS = 5 * 60 * 1000' in source
    assert '_NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MIN_MS = 5 * 1000' in source
    assert '_NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MAX_MS = 90 * 1000' in source
    assert '_NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MAX_MS = 5 * 60 * 1000' in source
    assert '_NEKO_IDLE_CAT1_PAIR_MOVE_SPEED_PX_PER_SEC = 82' in source
    assert 'pairMove: Object.freeze' in source
    assert 'intervalChoices' in source
    assert 'pairMoveTimer' in source
    assert 'pairMoveFrame' in source
    assert 'pairMovePlan' in source
    assert 'function _scheduleNekoIdleCat1PairMove' not in source
    assert '_startNekoIdleCat1PairMove' in source
    assert '_stepNekoIdleCat1PairMove' in source
    assert '_finishNekoIdleCat1PairMove' in source
    assert '_cancelNekoIdleCat1PairMove' in source
    assert '_getNekoIdleReactChatMinimizedShell' in source
    assert '_getNekoIdleReactChatExpandedShell' in source
    assert '_isNekoIdleDesktopChatExpandedRecent' in source
    assert '_canNekoIdleCat1MoveSoloWithExpandedChat' in source
    assert '_getNekoIdleCat1PairMoveChatTarget' in source
    assert '_pickNekoIdleCat1MoveVector' in source
    assert '_hasNekoIdleCat1MoveVectorSpace' in source
    assert '_clampNekoIdleCat1MoveVector' in source
    assert '_dispatchNekoIdleDesktopChatPairMoveBounds' in source
    assert "action: 'idle_chat_pair_move_bounds'" in source
    desktop_dispatch_block = source[
        source.index('function _dispatchNekoIdleDesktopChatPairMoveBounds'):
        source.index('function _getNekoIdleCat1PairMoveChatTarget')
    ]
    assert "const force = !!(options && options.force);" in desktop_dispatch_block
    assert "if (_isNekoDesktopLinuxRuntime() && !force) return false;" in desktop_dispatch_block
    assert "const source = typeof options.source === 'string' && options.source ? options.source : 'cat1-pair-move';" in desktop_dispatch_block
    assert "const reason = typeof options.reason === 'string' && options.reason ? options.reason : source;" in desktop_dispatch_block
    assert "source: source" in desktop_dispatch_block
    assert "reason: reason" in desktop_dispatch_block
    assert "new CustomEvent('neko:idle-chat-pair-move-bounds'" in desktop_dispatch_block
    set_position_block = source[
        source.index("function _setNekoIdleCat1PlaygroundBodyPosition"):
        source.index("function _setNekoIdleCat1PlaygroundFixedBodyPosition")
    ]
    assert "reason: _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE" in set_position_block
    assert "source: _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE" in set_position_block
    minimized_state_block = source[
        source.index("window.addEventListener('neko:idle-chat-minimized-state'"):
        source.index("window.addEventListener('neko:idle-chat-compact-surface-state'")
    ]
    assert "_isAnyNekoIdleCat1PlaygroundDropLifecycleActive()" in minimized_state_block
    assert "_isNekoIdleCat1PlaygroundPairMoveFeedback(detail)" in minimized_state_block
    assert "const pairMoveFeedback = _isNekoIdleCat1PlaygroundPairMoveFeedback(detail);" in minimized_state_block
    react_chat_source = _normalize_contract_ts(read_js_parts(PROJECT_ROOT / "static" / "app" / "app-react-chat-window"))
    assert "async function applyElectronCat1PairMoveBounds(bounds, options)" in react_chat_source
    assert "function scheduleElectronCat1PairMoveBounds(bounds, options)" in react_chat_source
    assert "if (isElectronLinuxRuntime() && !force) return;" in react_chat_source
    assert "electronCat1PairMovePendingReason" in react_chat_source
    assert "scheduleElectronChatMinimizedState(reason);" in react_chat_source
    assert "reason: detail.reason || detail.source || 'cat1-pair-move'" in react_chat_source
    assert "chatMode: chatTarget ? chatTarget.mode : 'solo'" in source
    assert "dy: moveVector.dy" in source
    assert '_setNekoIdleCat1PairMoveChatPosition' in source
    assert "shell.style.right = ''" in source
    assert "shell.style.bottom = ''" in source
    assert "plan.chatMode === 'dom'" in source
    assert "plan.chatMode === 'desktop'" in source
    assert '_canNekoIdleCat1MoveSoloWithExpandedChat()' in source
    assert '_applyNekoIdleCat1PairMovePlan(plan, progress)' in source
    assert 'plan.catStartTop + offsetY' in source
    assert 'plan.chatStartScreenTop + offsetY' in source
    assert "const isCatMindRun = catMindRunOptions.source === 'cat_mind';" in source
    assert "if (!isCatMindRun) return false;" in source
    assert '_finishNekoIdleHoverArtAfterPlayback(art, profile.tier)' in source
    assert '_setNekoIdleReturnArtSource(art, state.profile.assets.walking()' in source
    assert 'state.substate === profile.idleSubstate && state.actionSettled' in source
    assert 'state.substate === profile.idleSubstate && !state.actionSettled' in source
    assert 'state.actionSettled = true' in source
    assert 'state.substate === profile.walkingSubstate && target.distance > profile.target.exitDistancePx' in source
    assert 'function _playNekoIdleCat1StretchAction(button?: any, options: any = {})' in source
    assert '_scheduleNekoIdleReturnSubactionSettle' not in source
    assert '_settleNekoIdleReturnSubactionToIdle' not in source
    assert '_NEKO_IDLE_CAT1_STRETCH_FINAL_HOLD_MS' in source
    assert 'containerObserver' in source
    assert (
        "attributeFilter: ['style', 'data-dragging', 'data-neko-live2d-peek-anchor']"
        in source
    )
    assert '_scheduleNekoIdleCat1JourneySyncForContainer' in source
    assert '_shouldRecheckNekoIdleCat1AfterManualMove' in source
    assert '_getNekoIdleRectCenterMoveDistance' in source
    assert '_isNekoIdleCat1Walking' in source
    assert 'movedDistancePx' in source
    assert 'isSmallDesktopChatMove' in source
    assert '_isNekoIdleCat1SettledOnMinimizedSide' in source
    assert 'if (isSmallDesktopChatMove && !_isNekoIdleCat1Walking(button) && !settledMinimizedSide) return;' in source
    assert '_dispatchNekoIdleReturnBallManualMove' in source
    assert '_getNekoIdleDesktopChatMinimizedRect' in source
    assert '_getNekoIdleChatMinimizedRect' in source
    assert "'neko:idle-chat-minimized-state'" in source
    assert "currentState && (currentState.pairMovePlan || currentState.pairMoveFrame)" in source
    assert '_NEKO_IDLE_DESKTOP_CHAT_RECT_STALE_MS' in source
    assert '_pauseNekoIdleCat1Journey' in source
    assert '_resumeNekoIdleCat1Journey' in source
    assert '_getNekoIdleReturnCurrentArtUrl' in source
    assert '_startNekoIdleReturnDragActionForContainer' in source
    assert '_finishNekoIdleReturnDragActionForContainer' in source
    assert 'state.actionSettled = true' in source
    assert '{ animate: true }' in source
    assert 'is-cat1-facing-right' in source
    assert 'state.paused = true' in source
    assert 'state.paused = false' in source
    assert 'state.substate !== profile.walkingSubstate' in source
    walk_start = source[
        source.index('function _startNekoIdleCat1Walk'):
        source.index('function _scheduleNekoIdleCat1WalkStart')
    ]
    assert '_stepNekoIdleCat1Walk(button, timestamp)' in walk_start
    assert 'window.requestAnimationFrame((timestamp)' not in walk_start
    assert 'resumeWalkAfterDrag' not in source
    assert 'preserveResumeAfterDrag' not in source
    assert '_prepareNekoIdleCat1ResumeAfterDragForContainer' not in source
    assert 'restoreArt: !resumeCat1Walking' not in source
    assert "'neko:return-ball-manual-move'" in source
    assert "'neko:return-ball-manual-move'" in app_ui_source
    assert "'return-ball-drag-pending'" not in source
    assert "detail.reason === 'return-ball-drag-start'" in source
    assert "resetArt: false" in source
    assert "'return-ball-drag-start'" in app_ui_source
    assert "'return-ball-drag-active'" in source
    assert "'return-ball-drag-active'" in app_ui_source
    assert "'return-ball-drag-end'" in source
    assert "'return-ball-drag-end'" in app_ui_source
    assert "movedDistancePx: movedDistancePx" in app_ui_source
    assert "this._setupReturnButtonDrag(returnButtonContainer)" in source
    assert "Keep the DOM drag owner available on every platform" in source


def test_cat1_walk_is_blocked_while_return_ball_drag_is_active_or_pending():
    source = _read_avatar_ui_buttons_source()

    assert "_NEKO_IDLE_RETURN_DRAG_LONG_PRESS_MS" not in source
    assert "_NEKO_IDLE_RETURN_LONG_PRESS_PENDING_ATTR" not in source
    assert "returnButtonContainer.getAttribute('data-neko-return-click-suppressed') === 'true'" in source
    assert "returnButtonContainer.getAttribute('data-dragging') === 'pending'" in source
    assert (
        "function _canNekoIdleReturnDragUseGlobalCursor("
        "runtime?: any, electronScreen?: any, cropCoordinateActive?: any)"
    ) in source
    assert "typeof electronScreen.getCursorPoint === 'function'" in source

    drag_setup = _source_slice_between(
        source,
        "ManagerPrototype._setupReturnButtonDrag = function(this: any, container?: any) {",
        "container.addEventListener('mousedown'",
        "return button drag setup",
    )
    handle_start = _source_slice_between(
        source,
        "const handleStart = (clientX?: any, clientY?: any, pointerType: any = 'mouse', sourceEvent: any = null, startPoint: any = null) => {",
        "const handleEnd = () => {",
        "return button drag start handler",
    )
    handle_end = _source_slice_between(
        source,
        "const handleEnd = () => {",
        "container.addEventListener('mousedown'",
        "return button drag end handler",
    )

    for expected in (
        "let dragSafetyTimer: any = 0;",
        "let dragSafetyToken = 0;",
        "let dragStartVirtualX = 0, dragStartVirtualY = 0;",
        "let dragVisualWidth = 64, dragVisualHeight = 64;",
        "let dragCursorPollFrame: any = 0;",
        "const getDragPoint = (sourceEvent?: any, fallbackX?: any, fallbackY?: any) => {",
        "cropApi.getEventCoordinates(sourceEvent)",
        "const getDragContainerVirtualRect = () => {",
        "left: Number.isFinite(left) ? left : 0",
        "left: Number(rect.left) + offset.x",
        "const getDragScreenPointFromVirtualPoint = (virtualX?: any, virtualY?: any, sourceEvent: any = null, fallbackX: any = virtualX, fallbackY: any = virtualY) => {",
        "const getDragPointFromScreenPoint = (screenPoint?: any) => {",
        "const globalPoint = _getNekoIdleReturnDragGlobalScreenPoint(screenPoint, cropState);",
        "const canPollNiriDragCursor = () => {",
        "_canNekoIdleReturnDragUseGlobalCursor(",
        "window.electronScreen,",
        "isDragNiriCropCoordinateActive()",
        "const stopDragCursorPolling = () => {",
        "const isUsableDragPoint = (point?: any) => {",
        "const clearDragSafetyTimer = () => {",
        "const resetDragStateAfterMissingEnd = (safetyToken?: any) => {",
        "if (dragSafetyToken !== safetyToken || !isDragging) return;",
        "const finishDragState = (moved?: any, safetyToken?: any, suppressClick: any = moved) => {",
        "if (safetyToken !== dragSafetyToken) return;",
        "container.setAttribute('data-dragging', 'false');",
        "_dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-end'",
    ):
        _assert_source_contains(drag_setup, expected, "return button drag setup")
    _assert_source_order(
        drag_setup,
        "return button cursor polling converts the IPC global point before virtual coordinates",
        "const getDragPointFromScreenPoint = (screenPoint?: any) => {",
        "const cropState = getDragCropState();",
        "const globalPoint = _getNekoIdleReturnDragGlobalScreenPoint(screenPoint, cropState);",
        "const screenX = globalPoint.x;",
        "const virtualX = screenX - origin.x;",
        "virtualX - offset.x,",
    )
    _assert_source_contains(
        handle_start,
        "const useLocalGrabAnchor = dragUsesGlobalCursor && localRect;",
        "return button drag start handler",
    )
    _assert_source_order(
        handle_start,
        "niri return-button drag keeps the exact raw local pointer grab point",
        "const point = startPoint || getDragPoint(sourceEvent, clientX, clientY);",
        "const rect = getDragContainerVirtualRect();",
        "const localRect = container.getBoundingClientRect && container.getBoundingClientRect();",
        "dragUsesGlobalCursor = pointerType === 'mouse' && canPollNiriDragCursor();",
        "const useLocalGrabAnchor = dragUsesGlobalCursor && localRect;",
        "const grabOffset = _getNekoIdleReturnDragGrabOffset(",
        "useLocalGrabAnchor ? localRect : rect,",
        "useLocalGrabAnchor ? 'local' : 'virtual'",
        "containerStartX = rect.left;",
        "dragGrabOffsetX = grabOffset.x;",
        "container.style.left = `${containerStartX}px`;",
    )
    _assert_source_order(
        drag_setup,
        "plain return-button drag bypasses niri crop point conversion",
        "const getDragPoint = (sourceEvent?: any, fallbackX?: any, fallbackY?: any) => {",
        "if (!isDragNiriCropCoordinateActive()) {",
        "virtualX: localX,",
        "offsetX: 0,",
        "const offset = getDragCropOffset();",
        "cropApi.getEventCoordinates(sourceEvent)",
    )
    drag_container_rect_block = _source_slice_between(
        drag_setup,
        "const getDragContainerVirtualRect = () => {",
        "const getDragScreenPointFromVirtualPoint = (virtualX?: any, virtualY?: any, sourceEvent: any = null, fallbackX: any = virtualX, fallbackY: any = virtualY) => {",
        "return button drag container rect",
    )
    _assert_source_order(
        drag_container_rect_block,
        "plain return-button drag bypasses niri crop container offset",
        "const getDragContainerVirtualRect = () => {",
        "if (!isDragNiriCropCoordinateActive()) {",
        "left: Number.isFinite(left) ? left : 0,",
        "left: Number(rect.left),",
        "const offset = getDragCropOffset();",
        "left: Number(rect.left) + offset.x",
    )
    _assert_source_order(
        drag_setup,
        "return button drag setup helpers",
        "const finishDragState = (moved?: any, safetyToken?: any, suppressClick: any = moved) => {",
        "const resetDragStateAfterMissingEnd = (safetyToken?: any) => {",
        "finishDragState(finishAsMoved, safetyToken, moved);",
    )
    assert "const scheduleLongPressDrag" not in drag_setup
    assert "const updatePendingLongPressDrag" not in drag_setup
    assert "dragLongPress" not in drag_setup
    mouse_down_block = _source_slice_between(
        source,
        "container.addEventListener('mousedown', (e?: any) => {",
        "this._returnButtonDragHandlers = {",
        "local return-ball mousedown handler",
    )
    mouse_down_contains_block = (
        "if (container.contains(e.target)) {"
        + mouse_down_block.split("if (container.contains(e.target)) {", 1)[1].split("}", 1)[0]
    )
    _assert_source_order(
        mouse_down_contains_block,
        "local return-ball mousedown starts drag immediately",
        "if (container.contains(e.target)) {",
        "e.preventDefault();",
        "e.stopImmediatePropagation();",
        "const point = getDragPoint(e, e.clientX, e.clientY);",
        "handleStart(point.x, point.y, 'mouse', e, point);",
    )
    _assert_source_contains(
        mouse_down_block,
        "e.stopImmediatePropagation();\n                        const point = getDragPoint(e, e.clientX, e.clientY);\n                        handleStart(point.x, point.y, 'mouse', e, point);",
        "local return-ball mousedown handler",
    )
    _assert_source_contains(
        handle_start,
        "container.setAttribute('data-dragging', 'pending')",
        "return button drag start handler",
    )
    _assert_source_order(
        handle_start,
        "return button drag start re-entry guard",
        "if (isDragging) return;",
        "clearDragSafetyTimer();",
        "startDragActivity(safetyToken, rect.left, rect.top);",
    )
    _assert_source_contains(handle_start, "const safetyToken = dragSafetyToken + 1", "return button drag start handler")
    _assert_source_contains(handle_start, "dragSafetyTimer = setTimeout(() => {", "return button drag start handler")
    _assert_source_contains(
        handle_start,
        "resetDragStateAfterMissingEnd(safetyToken);",
        "return button drag start handler",
    )
    _assert_source_contains(handle_start, "}, 5000);", "return button drag start handler")
    _assert_source_order(
        handle_start,
        "return button drag start handler",
        "clearDragSafetyTimer();",
        "stopDragCursorPolling();",
        "container.setAttribute('data-dragging', 'pending')",
        "dragSafetyTimer = setTimeout(() => {",
        "startDragCursorPolling();",
    )
    _assert_source_contains(handle_end, "clearDragSafetyTimer();", "return button drag end handler")
    _assert_source_contains(handle_end, "stopDragCursorPolling();", "return button drag end handler")
    _assert_source_contains(handle_end, "if (!isDragging || dragReleasePending) return;", "return button drag end handler")
    _assert_source_contains(
        source,
        "windowBlur: () => {\n"
        "                        // Niri can briefly blur the compact Pet window while applying\n"
        "                        // the full drag carrier.",
        "niri return button drag blur guard",
    )
    _assert_source_contains(
        source,
        "if (isDragging &&\n"
        "                            (dragCropHoldPending ||\n"
        "                                dragReleasePending ||\n"
        "                                shouldUseGlobalCursorForMouseDrag() ||\n"
        "                                (dragActiveDispatched && shouldIgnoreMissingMouseButtons()))) {\n"
        "                            return;\n"
        "                        }\n"
        "                        cancelDragState();",
        "niri return button drag blur guard",
    )
    _assert_source_order(
        handle_start,
        "invalid return button drag coordinates do not leave click suppression active",
        "const point = startPoint || getDragPoint(sourceEvent, clientX, clientY);",
        "if (!isUsableDragPoint(point)) return;",
        "setReturnClickSuppressed(true);",
    )
    _assert_source_contains(handle_end, "const safetyToken = dragSafetyToken;", "return button drag end handler")
    _assert_source_contains(handle_end, "if (movedPastThreshold && dragCropHoldPending) {", "return button drag end handler")
    _assert_source_contains(handle_end, "dragReleasePending = true;", "return button drag end handler")
    _assert_source_contains(
        handle_end,
        "finishDragState(true, safetyToken, true);",
        "crop hold timeout preserves the completed drag terminal event",
    )
    _assert_source_contains(
        handle_end,
        "finishDragState(true, safetyToken);",
        "return button drag end handler",
    )
    _assert_source_order(
        handle_end,
        "no-move return click clears pending state before browser click",
        "requestAnimationFrame(() => {",
        "requestAnimationFrame(() => {",
        "finishDragState(true, safetyToken);",
    )
    _assert_source_order(
        handle_end,
        "return button drag end handler",
        "clearDragSafetyTimer();",
        "if (!isDragging || dragReleasePending) return;",
        "const safetyToken = dragSafetyToken;",
        "if (movedPastThreshold && dragCropHoldPending) {",
        "dragReleasePending = true;",
        "}, 600);\n                        return;\n                    }\n                    isDragging = false;",
        "finishDragState(true, safetyToken);",
    )
    mouse_move_block = _source_slice_between(
        source,
        "mouseMove: (e?: any) => {",
        "mouseUp: handleEnd,",
        "local return-ball mousemove handler",
    )
    _assert_source_order(
        mouse_move_block,
        "niri return-ball ignores unreliable renderer button state before local release recovery",
        "if (!isDragging) return;",
        "if (shouldUseGlobalCursorForMouseDrag()) return;",
        "if (dragPointerType === 'mouse' &&",
        "e.buttons === 0 &&",
        "!shouldIgnoreMissingMouseButtons()) {",
        "handleEnd();",
        "const rawPoint = getDragPoint(e, e.clientX, e.clientY);",
        "const point = getContinuousDomMouseDragPoint(rawPoint, e);",
        "handleMove(point.x, point.y, e, point);",
    )
    _assert_source_contains(
        mouse_move_block,
        "if (dragPointerType === 'mouse' &&\n"
        "                            e.buttons === 0 &&\n"
        "                            !shouldIgnoreMissingMouseButtons()) {\n"
        "                            handleEnd();\n"
        "                            return;\n"
        "                        }",
        "local return-ball mousemove ends released drag without moving",
    )

    finish_drag_state_block = _source_slice_between(
        drag_setup,
        "const finishDragState = (moved?: any, safetyToken?: any, suppressClick: any = moved) => {",
        "const resetDragStateAfterMissingEnd = (safetyToken?: any) => {",
        "return button drag finish state",
    )
    _assert_source_contains(
        finish_drag_state_block,
        "if (suppressClick) {\n                        setTimeout(() => setReturnClickSuppressed(false), 120);\n                    } else {\n                        setReturnClickSuppressed(false);\n                    }",
        "completed or safely cancelled drag suppresses click while a no-move release restores it immediately",
    )

    sync_block = _source_slice_between(
        source,
        "function _syncNekoIdleCat1Journey",
        "function _scheduleNekoIdleCat1JourneySync(button?: any)",
        "cat1 journey sync",
    )
    for expected in (
        "const initialContainer = _getNekoIdleReturnContainerFromButton(button)",
        "const initialDragging = initialContainer && initialContainer.getAttribute('data-dragging')",
        "if (initialDragging && initialDragging !== 'false') return",
    ):
        _assert_source_contains(sync_block, expected, "cat1 journey sync")
    _assert_source_order(
        sync_block,
        "cat1 journey sync drag guard",
        "if (_isNekoIdleCompactSurfaceDragging()) return",
        "if (initialDragging && initialDragging !== 'false') return",
        "const normalizedTier",
    )

    container_observer = _source_slice_between(
        source,
        "state.containerObserver = new MutationObserver((mutations?: any) => {",
        "state.containerObserver.observe(container",
        "cat1 container observer",
    )
    _assert_source_order(
        container_observer,
        "transferred anchor interrupts a running walk through the existing sync gate",
        "const transferredAnchorChanged = mutations.some((mutation?: any) =>",
        "mutation.attributeName === 'data-neko-live2d-peek-anchor');",
        "if (currentState.substate === currentState.profile.walkingSubstate && !transferredAnchorChanged) return;",
        "_scheduleNekoIdleCat1JourneySync(button);",
    )
    _assert_source_contains(
        container_observer,
        "const observerDragging = container.getAttribute('data-dragging');",
        "cat1 container observer",
    )
    _assert_source_contains(
        container_observer,
        "if (observerDragging && observerDragging !== 'false') return;",
        "cat1 container observer",
    )
    _assert_source_contains(
        source,
        "attributeFilter: ['style', 'data-dragging', 'data-neko-live2d-peek-anchor']",
        "cat1 container observer",
    )

    walk_start = _source_slice_between(
        source,
        "function _startNekoIdleCat1Walk",
        "function _scheduleNekoIdleCat1WalkStart",
        "cat1 walk start",
    )
    for expected in (
        "if (_isNekoIdleReturnDragActionActive(button)) return",
        "const walkContainer = _getNekoIdleReturnContainerFromButton(button)",
        "const walkDragging = walkContainer && walkContainer.getAttribute('data-dragging')",
        "if (walkDragging && walkDragging !== 'false') return",
    ):
        _assert_source_contains(walk_start, expected, "cat1 walk start")
    _assert_source_order(
        walk_start,
        "cat1 walk start drag guard",
        "if (!state) return",
        "if (_isNekoIdleReturnDragActionActive(button)) return",
        "const profile = state.profile",
    )


def test_desktop_welcome_back_toast_routes_through_host_bridge():
    source = read_path_or_parts(APP_UI_PATH / "surface-floating-controls.js")
    welcome_toast = _source_slice_between(
        source,
        "const welcomeBackText = window.t",
        "// 恢复主动搭话与主动视觉调度",
        "desktop welcome-back toast",
    )

    _assert_source_order(
        welcome_toast,
        "desktop welcome-back toast routes through the host bridge instead of the cropped Pet DOM",
        "const welcomeBackText = window.t",
        "if (typeof window.showStatusToast === 'function') {",
        "window.showStatusToast(welcomeBackText, 3000);",
        "} else if (typeof rt.showStatusToast === 'function') {",
        "rt.showStatusToast(welcomeBackText, 3000);",
    )
    assert "const showWelcomeBackToast" not in source


def test_return_button_local_no_move_release_clears_pending_drag_state():
    source = _read_avatar_ui_buttons_source()

    drag_setup = _source_slice_between(
        source,
        "ManagerPrototype._setupReturnButtonDrag = function(this: any, container?: any) {",
        "ManagerPrototype._addReturnButtonBreathingAnimation = function()",
        "return button drag setup",
    )
    finish_drag_state = _source_slice_between(
        drag_setup,
        "const finishDragState = (moved?: any, safetyToken?: any, suppressClick: any = moved) => {",
        "const resetDragStateAfterMissingEnd = (safetyToken?: any) => {",
        "return button drag finish helper",
    )

    _assert_source_order(
        finish_drag_state,
        "return button no-move release cleanup branch",
        "if (moved) {",
        "_dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-end'",
        "} else {",
        "_dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-cancel'",
    )


def test_live2d_renderer_ignores_and_recovers_return_ball_viewport_size():
    core_source = LIVE2D_CORE_PATH.read_text(encoding="utf-8")
    interaction_source = LIVE2D_INTERACTION_PATH.read_text(encoding="utf-8")
    app_ui_source = read_js_parts(APP_UI_PATH)

    assert "const LIVE2D_RETURN_BALL_VIEWPORT_MAX_SIZE = 200;" in core_source
    assert "function isLive2DReturnBallViewportSize(width, height)" in core_source
    assert "if (!window.__LANLAN_IS_ELECTRON_PET__) return false;" in core_source
    assert "recoverRendererFromReturnBallViewport(reason = 'manual')" in core_source

    resize_block = _source_slice_between(
        core_source,
        "const doResize = (reason) => {",
        "this._screenChangeHandler = () => {",
        "live2d renderer resize",
    )
    resize_guard_block = resize_block[
        resize_block.index("const niriVirtualViewport = getLive2DNiriPetVirtualViewportSize();"):
    ]
    _assert_source_order(
        resize_guard_block,
        "live2d renderer skips temporary return-ball viewport before resize",
        "const niriVirtualViewport = getLive2DNiriPetVirtualViewportSize();",
        "niriVirtualViewport?.width || window.innerWidth",
        "niriVirtualViewport?.height || window.innerHeight",
        "if (isLive2DReturnBallViewportSize(newW, newH)) {",
        "return;",
        "renderer.resize(newW, newH);",
    )
    recovery_resize_block = resize_block[
        resize_block.index("const restoringFromReturnBallViewport ="):
    ]
    _assert_source_order(
        recovery_resize_block,
        "live2d renderer recovers polluted viewport before pending-display branch",
        "const restoringFromReturnBallViewport =",
        "renderer.resize(newW, newH);",
        "if (this._pendingDisplaySwitch || restoringFromReturnBallViewport || niriPhysicalCropActive) {",
    )
    pending_branch_block = resize_block[
        resize_block.index(
            "if (this._pendingDisplaySwitch || restoringFromReturnBallViewport || niriPhysicalCropActive) {"
        ):
    ]
    _assert_source_order(
        pending_branch_block,
        "live2d renderer skips model scaling after return-ball recovery",
        "if (this._pendingDisplaySwitch || restoringFromReturnBallViewport || niriPhysicalCropActive) {",
        "restoringFromReturnBallViewport",
        "return;",
        "this.currentModel.x *= wRatio;",
    )

    screen_change_block = _source_slice_between(
        core_source,
        "this._screenChangeHandler = () => {",
        "this._displayChangeHandler = () => {",
        "live2d window resize handler",
    )
    _assert_source_contains(
        screen_change_block,
        "const shouldRecoverReturnBallRenderer = !!(renderer && renderer.screen &&",
        "live2d window resize handler",
    )
    _assert_source_contains(
        screen_change_block,
        "isLive2DReturnBallViewportSize(renderer.screen.width, renderer.screen.height)",
        "live2d window resize handler",
    )
    _assert_source_contains(
        screen_change_block,
        "'window.resize:return-ball-renderer-recovery'",
        "live2d window resize handler",
    )

    recovery_method_block = _source_slice_between(
        core_source,
        "recoverRendererFromReturnBallViewport(reason = 'manual')",
        "// 加载用户偏好",
        "live2d return-ball renderer recovery method",
    )
    _assert_source_order(
        recovery_method_block,
        "live2d return-ball renderer recovery only touches renderer size",
        "if (isLive2DReturnBallViewportSize(currentW, currentH)) return false;",
        "isLive2DReturnBallViewportSize(renderer.screen.width, renderer.screen.height)",
        "renderer.resize(targetW, targetH);",
        "return true;",
    )
    assert "currentModel.x" not in recovery_method_block
    assert "currentModel.scale" not in recovery_method_block

    save_block = _source_slice_between(
        interaction_source,
        "Live2DManager.prototype._savePositionAfterInteraction = async function (options = {}) {",
        "// 防抖动保存位置的辅助函数",
        "live2d save position",
    )
    _assert_source_order(
        save_block,
        "live2d save recovers renderer before reading viewportInfo",
        "this.recoverRendererFromReturnBallViewport('save-position-before');",
        "const position = { x: this.currentModel.x, y: this.currentModel.y };",
        "let viewportInfo = null;",
        "viewportInfo = { width: rw, height: rh };",
        "this.saveUserPreferences",
    )

    viewport_ready_block = _source_slice_between(
        app_ui_source,
        "function recoverLive2DRendererFromReturnBallViewport(reason?: any)",
        "// --- showCurrentModel ---",
        "app-ui model viewport ready",
    )
    assert "window.live2dManager.recoverRendererFromReturnBallViewport(reason)" in viewport_ready_block
    assert "recoverLive2DRendererFromReturnBallViewport('ensure-model-viewport-ready:no-restore-bounds')" in viewport_ready_block
    assert "recoverLive2DRendererFromReturnBallViewport('ensure-model-viewport-ready:already-restored')" in viewport_ready_block
    assert "recoverLive2DRendererFromReturnBallViewport('ensure-model-viewport-ready:after-wait')" in viewport_ready_block


def test_cat1_minimized_ball_inside_cat_finishes_without_side_retarget_jitter():
    source = _read_avatar_ui_buttons_source()

    assert "function _isNekoIdleRectCenterInsideRect(innerRect?: any, outerRect?: any)" in source
    assert "function _makeNekoIdleCat1CurrentSideTarget(rect?: any, chatRect?: any, options?: any)" in source
    assert "function _getNekoIdleRectDirectionalOverlapPx" not in source
    assert "function _getNekoIdleCat1MinimizedContactTargetOverlapPx" not in source

    side_target_block = source.split("function _getNekoIdleCat1SideTarget(container?: any, chatRect?: any)", 1)[1].split(
        "function _getNekoIdleCat1CompactTopEdgeBounds",
        1,
    )[0]
    # #1758 extracted orientation-based side-point calculation into _computeNekoIdleCat1SideTargetForLook /
    # _pickNekoIdleCat1ForwardSideTarget; _getNekoIdleCat1SideTarget now only chooses the committed side with hysteresis.
    # Apply this ball-contact guard to the final target, whether from the first-frame forward pick or committed side, avoiding backward side-picking jitter near the ball.
    assert "_pickNekoIdleCat1ForwardSideTarget(rect, chatRect)" in side_target_block
    assert "_computeNekoIdleCat1SideTargetForLook(rect, chatRect, lookFacingRight)" in side_target_block
    assert "_isNekoIdleRectCenterInsideRect(chatRect, rect)" in side_target_block
    assert "target.moveFacingRight !== target.lookFacingRight" in side_target_block
    assert "_makeNekoIdleCat1CurrentSideTarget(rect, chatRect" in side_target_block
    assert "contactDistance <= profile.target.exitDistancePx" not in side_target_block
    # Apply the guard after resolving target but before committing/returning; check inside before selecting the stationary side target.
    assert side_target_block.index("const target = lookFacingRight === null") < side_target_block.index("_isNekoIdleRectCenterInsideRect(chatRect, rect)")
    assert side_target_block.index("_isNekoIdleRectCenterInsideRect(chatRect, rect)") < side_target_block.index("_makeNekoIdleCat1CurrentSideTarget(rect, chatRect")

    center_inside_block = source.split("function _isNekoIdleRectCenterInsideRect(innerRect?: any, outerRect?: any)", 1)[1].split(
        "function _makeNekoIdleCat1CurrentSideTarget",
        1,
    )[0]
    assert "const innerCenterX = innerLeft + innerWidth / 2;" in center_inside_block
    assert "const innerCenterY = innerTop + innerHeight / 2;" in center_inside_block
    assert "return innerCenterX >= outerLeft && innerCenterX <= outerRight &&" in center_inside_block
    assert "innerCenterY >= outerTop && innerCenterY <= outerBottom;" in center_inside_block

    current_target_block = source.split("function _makeNekoIdleCat1CurrentSideTarget(rect?: any, chatRect?: any, options?: any)", 1)[1].split(
        "function _getNekoIdleCat1SideTarget",
        1,
    )[0]
    assert "left: rect.left" in current_target_block
    assert "top: rect.top" in current_target_block
    assert "distance: 0" in current_target_block
    assert "moveFacingRight: null" in current_target_block
    assert "approachOffsetPx" in current_target_block
    assert "approachOffsetPx: _getNekoIdleCat1MinimizedSideApproachOffsetPx(facingRight, chatRect)" in current_target_block
    assert "kind: _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE" in current_target_block


def test_return_button_idle_tier_assets_are_version_tracked():
    for path in (COMMON_UI_HUD_PATH,
                 CAT1_ASSET_PATH, CAT1_CLICK_ASSET_PATH,
                 CAT2_ASSET_PATH, CAT2_CLICK_ASSET_PATH,
                 CAT3_ASSET_PATH, CAT3_CLICK_ASSET_PATH,
                 CAT1_VOICE_CLICK_PATH, CAT1_VOICE1_PATH,
                 CAT1_VOICE2_PATH, CAT1_VOICE3_PATH,
                 CAT2_SLEEP_SOUND_PATH, CAT2_SLEEP_SOUND2_PATH,
                 CAT3_SLEEP_SOUND_PATH, CAT3_SLEEP_SOUND2_PATH,
                 CAT1_WALK_ASSET_PATH, CAT1_STRETCH_ASSET_PATH,
                 CAT1_INTERACTIVE_ASSET_PATH,
                 CAT1_DRAG_ASSET_PATH, CAT2_DRAG_ASSET_PATH,
                 CAT3_DRAG_ASSET_PATH, CAT4_DRAG_ASSET_PATH,
                 CAT1_RAPID_DRAG_ASSET_PATH, CAT1_RAPID_DRAG_SOUND_PATH,
                 CAT_MODEL_CHANGE_ASSET_PATH,
                 THOUGHT_BUBBLE_ASSET_PATH, THOUGHT_BUBBLE_POP_ASSET_PATH,
                 SLEEPING_THOUGHT_BUBBLE_ASSET_PATH,
                 *THOUGHT_BUBBLE_ITEM_ASSET_PATHS):
        if path.is_dir():
            part_paths = tuple(sorted(path.glob("*.js")))
            assert part_paths
            assert all(part_path in pages_router._YUI_GUIDE_ASSET_VERSION_PATHS for part_path in part_paths)
            assert all(part_path.is_file() for part_path in part_paths)
        else:
            assert path in pages_router._YUI_GUIDE_ASSET_VERSION_PATHS
            assert path.is_file()

    # All migrated domains use versioned app-shell assets even before a local build.
    assert not APP_REACT_CHAT_WINDOW_PATH.exists()
    assert all(
        bundle_path in pages_router._REACT_CHAT_ASSET_VERSION_PATHS
        for bundle_path in pages_router._APP_SHELL_ASSET_VERSION_PATHS
    )
    assert not tuple(APP_INTERPAGE_PATH.glob("*.js"))
    assert not tuple(APP_UI_PATH.glob("*.js"))
    assert pages_router._APP_SHELL_ASSET_VERSION_PATHS
    assert all(
        bundle_path in pages_router._YUI_GUIDE_ASSET_VERSION_PATHS
        for bundle_path in pages_router._APP_SHELL_ASSET_VERSION_PATHS
    )
    assert APP_INTERPAGE_PATH not in pages_router._REACT_CHAT_ASSET_VERSION_PATHS
    assert APP_UI_PATH not in pages_router._REACT_CHAT_ASSET_VERSION_PATHS


def test_sleep_sound_assets_match_current_tier_assignment():
    assert CAT2_SLEEP_SOUND_PATH.is_file()
    assert CAT2_SLEEP_SOUND2_PATH.is_file()
    assert CAT3_SLEEP_SOUND_PATH.is_file()
    assert CAT3_SLEEP_SOUND2_PATH.is_file()
    assert CAT2_SLEEP_SOUND_PATH.stat().st_size > 0
    assert CAT2_SLEEP_SOUND2_PATH.stat().st_size > 0
    assert CAT3_SLEEP_SOUND_PATH.stat().st_size > 0
    assert CAT3_SLEEP_SOUND2_PATH.stat().st_size > 0


def test_no_box_shadow_or_border_in_base_return_btn_css():
    source = INDEX_CSS_PATH.read_text(encoding="utf-8")

    base_block = _extract_neko_return_btn_block(source)
    assert base_block
    assert 'box-shadow' not in base_block
    assert 'border' not in base_block
    assert 'backdrop-filter' not in base_block


def _extract_css_block(source, selector):
    """Extract a selector's CSS block body from source.

    Args:
        source: CSS source string to search.
        selector: Selector text whose following brace-delimited block is read.

    Returns:
        The string inside the matched braces, or '' when the selector/opening
        brace/closing brace is not found. Nested braces are handled with
        brace-depth tracking.
    """
    start = source.find(selector)
    if start == -1:
        return ''
    open_brace = source.find('{', start + len(selector))
    if open_brace == -1:
        return ''
    depth = 0
    for index in range(open_brace, len(source)):
        char = source[index]
        if char == '{':
            depth += 1
        elif char == '}':
            depth -= 1
            if depth == 0:
                return source[open_brace + 1:index]
    return ''


def _extract_neko_return_btn_block(source):
    selector = '.neko-idle-return-btn'
    start = source.find(selector)
    while start != -1:
        suffix_start = start + len(selector)
        prev_index = start - 1
        while prev_index >= 0 and source[prev_index].isspace():
            prev_index -= 1
        if prev_index >= 0 and source[prev_index] != '}':
            start = source.find(selector, suffix_start)
            continue
        open_brace = source.find('{', suffix_start)
        next_selector = source.find(selector, suffix_start)
        if open_brace == -1 or (next_selector != -1 and next_selector < open_brace):
            start = next_selector
            continue
        if source[suffix_start:open_brace].strip():
            start = source.find(selector, suffix_start)
            continue
        depth = 0
        for index in range(open_brace, len(source)):
            char = source[index]
            if char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
                if depth == 0:
                    return source[open_brace + 1:index]
        return ''
    return ''
