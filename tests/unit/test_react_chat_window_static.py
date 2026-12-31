import json
import re
import shutil

import pytest
from pathlib import Path
from tests.chat_styles import read_chat_styles
from tests.node_harness import run_node_script
from tests.static_app_parts import domain_source_paths, read_js_parts, read_path_or_parts, resolve_migrated_part_path
from tests.support.shell_template import expand_init_domains


_TS_ANY_PARAM_RE = re.compile(r"(\b[A-Za-z_$][\w$]*)\??:\s*any\b")


def _normalize_contract_ts(source: str) -> str:
    return _TS_ANY_PARAM_RE.sub(r"\1", source)


class JavaScriptParts:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def read_text(self, *, encoding: str) -> str:
        return _normalize_contract_ts(read_js_parts(self.directory, encoding=encoding))


APP_REACT_CHAT_WINDOW_PATH = JavaScriptParts(
    Path(__file__).resolve().parents[2] / "static" / "app" / "app-react-chat-window"
)
APP_JS_PATH = Path(__file__).resolve().parents[2] / "frontend/app-shell/src/foundation/app.ts"
APP_BUTTONS_PATH = resolve_migrated_part_path(Path(__file__).resolve().parents[2] / "static" / "app" / "app-buttons.js")
APP_CHAT_EXPORT_PATH = resolve_migrated_part_path(Path(__file__).resolve().parents[2] / "static" / "app" / "app-chat-export.js")
APP_INTERPAGE_PATH = JavaScriptParts(
    Path(__file__).resolve().parents[2] / "static" / "app" / "app-interpage"
)
AVATAR_UI_POPUP_PATH = Path(__file__).resolve().parents[2] / "static" / "avatar" / "avatar-ui-popup.js"
AVATAR_POPUP_COMMON_PATH = Path(__file__).resolve().parents[2] / "static" / "avatar" / "avatar-popup-common.js"
MUSIC_UI_PATH = Path(__file__).resolve().parents[2] / "static" / "jukebox" / "music_ui.js"
MUSIC_UI_CSS_PATH = Path(__file__).resolve().parents[2] / "static" / "css" / "music_ui.css"
STATIC_INDEX_CSS_PATH = Path(__file__).resolve().parents[2] / "static" / "css" / "index.css"
STATIC_DARK_MODE_CSS_PATH = Path(__file__).resolve().parents[2] / "static" / "css" / "dark-mode.css"
STATIC_INDEX_JS_PATH = Path(__file__).resolve().parents[2] / "static" / "js" / "index.js"
REACT_CHAT_APP_PATH = Path(__file__).resolve().parents[2] / "frontend" / "react-neko-chat" / "src" / "App.tsx"
COMPACT_SOURCE_DIR = REACT_CHAT_APP_PATH.parent / "compact"
REACT_CHAT_AVATAR_TOOL_MANAGER_PATH = (
    REACT_CHAT_APP_PATH.parent / "avatar-tools" / "manager" / "AvatarToolItemManager.tsx"
)
REACT_CHAT_FULL_SURFACE_PATH = Path(__file__).resolve().parents[2] / "frontend" / "react-neko-chat" / "src" / "FullChatSurface.tsx"
REACT_CHAT_MESSAGE_SCHEMA_PATH = (
    Path(__file__).resolve().parents[2] / "frontend" / "react-neko-chat" / "src" / "message-schema.ts"
)
REACT_CHAT_IIFE_PATH = Path(__file__).resolve().parents[2] / "static" / "react" / "neko-chat" / "neko-chat-window.iife.js"
CHAT_TEMPLATE_PATH = Path(__file__).resolve().parents[2] / "templates" / "chat.html"
INDEX_TEMPLATE_PATH = Path(__file__).resolve().parents[2] / "templates" / "index.html"
SUBTITLE_TEMPLATE_PATH = Path(__file__).resolve().parents[2] / "templates" / "subtitle.html"
PAGES_ROUTER_PATH = Path(__file__).resolve().parents[2] / "main_routers" / "pages_router.py"
MAIN_SERVER_PATH = Path(__file__).resolve().parents[2] / "app" / "main_server" / "__init__.py"
COMPACT_EXPORT_HISTORY_PANEL_PATH = (
    REACT_CHAT_APP_PATH.parent / "messages" / "ExportHistoryPanel.tsx"
)


def test_react_chat_source_root_contains_only_entry_points_and_shared_contracts():
    # This guard must run on backend-only checkouts without installing npm packages.
    root = REACT_CHAT_APP_PATH.parent
    sources = {
        path.name
        for path in root.iterdir()
        if path.is_file() and path.suffix in {".ts", ".tsx", ".js", ".jsx", ".css"}
    }
    assert sources == {
        "App.tsx", "App.test.tsx", "FullChatSurface.tsx",
        "main.tsx", "export.ts", "export.test.ts",
        "mount.tsx", "mount-malformed-message.test.tsx",
        "mount-plugin-content.tsx", "mount-plugin-content.test.tsx",
        "chat-store.ts", "chat-store.test.ts", "useChatStore.ts",
        "message-schema.ts", "message-schema.test.ts",
        "i18n.ts", "i18n.test.ts", "styles.css", "vite-env.d.ts",
    }


def css_block(styles: str, selector: str, next_selector: str) -> str:
    start = styles.find(selector)
    if start < 0:
        snippet = styles[:240].replace("\n", "\\n")
        raise AssertionError(
            f"css_block could not find selector {selector!r}; "
            f"next_selector={next_selector!r}; styles snippet={snippet!r}"
        )
    content_start = start + len(selector)
    end = styles.find(next_selector, content_start)
    if end < 0:
        snippet = styles[content_start : content_start + 240].replace("\n", "\\n")
        raise AssertionError(
            f"css_block could not find next_selector {next_selector!r} "
            f"after selector {selector!r}; styles snippet={snippet!r}"
        )
    return styles[content_start:end]


def assert_no_layout_transition(block: str) -> None:
    transition_section = block.split("transition:", 1)[1].split(";", 1)[0] if "transition:" in block else ""
    for prop in ("width", "height", "max-height", "min-height", "padding", "margin", "top", "right", "bottom", "left"):
        assert prop not in transition_section


def test_rps_result_hands_separate_smoothly_and_winner_is_already_above_on_approach():
    styles = read_chat_styles()

    assert ".avatar-tool-round-reveal.is-result .avatar-tool-round-reveal-hand.is-user" in styles
    assert "animation: avatar-tool-rps-user-separate" in styles
    assert "animation: avatar-tool-rps-avatar-separate" in styles
    assert "@keyframes avatar-tool-rps-user-separate" in styles
    assert "@keyframes avatar-tool-rps-avatar-separate" in styles
    assert ".avatar-tool-round-reveal.is-user_win.is-approach .avatar-tool-round-reveal-hand.is-user" in styles
    assert ".avatar-tool-round-reveal.is-avatar_win.is-approach .avatar-tool-round-reveal-hand.is-avatar" in styles


def test_chat_settings_cat_toggles_live_in_dedicated_cat_panel():
    source = AVATAR_UI_POPUP_PATH.read_text(encoding="utf-8")
    chat_settings_block = source.split("const chatToggles = [", 1)[1].split("];", 1)[0]
    cat_panel_block = source.split("function createCatSettingsSidePanel(", 1)[1].split(
        "function createTextGuardSlider(", 1
    )[0]

    # 自动变猫 / 重力猫猫 / 猫猫音效不再混入对话设置面板，改由独立「猫咪设置」
    # 侧边面板承载（浏览器部署的唯一入口，与桌面壳聚合设置页「通用 → 猫咪」
    # 分组共用状态层，双入口）。
    for toggle_id in ("'auto-cat'", "'gravity-cat'", "'cat-audio'"):
        assert toggle_id not in chat_settings_block
        assert f"id: {toggle_id}" in cat_panel_block
    order = [cat_panel_block.index(f"id: {toggle_id}") for toggle_id in ("'auto-cat'", "'gravity-cat'", "'cat-audio'")]
    assert order == sorted(order)
    assert "data-neko-sidepanel-type', 'cat-settings'" in cat_panel_block
    assert "settings.toggles.catSettings" in source

    # 弹层菜单顺序：动画设置 → 猫咪设置 → 主动搭话
    popup_content = source.split("function createSettingsPopupContent(", 1)[1]
    assert popup_content.index("animationSettings") < popup_content.index("catSettings")
    assert popup_content.index("catSettings") < popup_content.index("id: 'proactive-chat'")

    # 教程护栏：猫咪面板必须与对话/动画面板同样受 isTutorialHoverDisabled 保护，
    # 否则教程演示设置面板时悬停猫咪入口会展开交互面板、收掉演示中的面板。
    tutorial_guard_block = source.split("const isTutorialHoverDisabled = () => {", 1)[1].split(
        "].includes(sidePanelType);", 1
    )[0]
    assert "'cat-settings'" in tutorial_guard_block
    for sibling in ("'chat-settings'", "'animation-settings'", "'visit-settings'"):
        assert sibling in tutorial_guard_block

    # 教程侧按 data-neko-sidepanel-type 找面板的两处列表也要覆盖 cat-settings。
    repo_root = Path(__file__).resolve().parents[2]
    for tutorial_relative_path in (
        "static/tutorial/yui-guide/page-handoff.js",
        "static/tutorial/visual/resistance-controllers.js",
    ):
        tutorial_source = (repo_root / tutorial_relative_path).read_text(encoding="utf-8")
        assert '[data-neko-sidepanel-type="cat-settings"]' in tutorial_source, tutorial_relative_path

    # 行为断言：初始化确实读状态层 getter 赋值、切换确实调 setter(isChecked)，
    # 仅「字符串存在」级检查抓不到读错值 / 传错参数。
    for toggle_id, getter, setter in (
        ("'auto-cat'", "window.nekoAutoGoodbye.isAutoCatEnabled()", "window.nekoAutoGoodbye.setAutoCatEnabled(isChecked)"),
        ("'gravity-cat'", "window.nekoIdleCat1Playground.isGravityCatEnabled()", "window.nekoIdleCat1Playground.setGravityCatEnabled(isChecked)"),
        ("'cat-audio'", "window.nekoIdleCatAudio.isEnabled()", "window.nekoIdleCatAudio.setEnabled(isChecked)"),
    ):
        init_block = source.split(f"}} else if (toggle.id === {toggle_id}", 1)[1].split(
            "const indicator = document.createElement('div');", 1
        )[0]
        assert getter in init_block, toggle_id
        change_block = source.split(f"}} else if (toggle.id === {toggle_id}) {{", 1)[1].split("}", 1)[0]
        assert setter in change_block, toggle_id

    # 双入口同步：面板展开时重读 getter 同步复选框（桌面壳聚合设置页可回写状态层，
    # 弹层 DOM 只在页面加载时创建一次）。切块到包装器函数体，断言同步调用真实存在——
    # 只查标识符的话，删掉调用但留下定义的假实现仍会绿。
    expand_wrapper_block = cat_panel_block.split("container._expand = () => {", 1)[1].split("};", 1)[0]
    assert "syncCheckedStates();" in expand_wrapper_block
    assert "originalExpand();" in expand_wrapper_block

    assert "nekoAutoGoodbye.setAutoCatEnabled" in source
    assert "nekoIdleCat1Playground.setGravityCatEnabled" in source
    assert "nekoIdleCatAudio.setEnabled" in source

    dependency_block = source.split("const updateDependentToggleState = () => {", 1)[1].split(
        "const updateStyle = () => {",
        1,
    )[0]
    assert "toggle.dependsOnToggleId" in dependency_block
    assert "const parent = toggleItem.parentElement;" in dependency_block
    assert "parent.querySelector(`#${dependencyId}`)" in dependency_block
    assert "document.getElementById(dependencyId)" in dependency_block
    assert "checkbox.disabled = !dependencyChecked;" in dependency_block
    assert "aria-disabled" in dependency_block
    assert "toggleItem.setAttribute('tabIndex', dependencyChecked ? '0' : '-1');" in dependency_block
    assert "toggleItem.style.opacity = dependencyChecked ? '1' : '0.5';" in dependency_block
    assert "const cursor = dependencyChecked ? 'pointer' : 'default';" in dependency_block
    assert "[toggleItem, indicator, label].forEach(el => { el.style.cursor = cursor; });" in dependency_block
    assert "if (typeof toggleItem._nekoUpdateSettingsToggleStyle === 'function')" in source
    assert "toggleItem._nekoUpdateSettingsToggleStyle();" in source
    assert "const refreshDependentToggles = () => {" in source
    assert "candidate._nekoUpdateSettingsToggleStyle();" in source


def test_model_settings_proactive_controls_use_right_aligned_sliders():
    source = AVATAR_UI_POPUP_PATH.read_text(encoding="utf-8")
    settings_toggles_block = source.split("const settingsToggles = [", 1)[1].split("];", 1)[0]

    for toggle_id in ("proactive-chat", "proactive-vision"):
        toggle_object = re.search(
            rf"\{{[^{{}}]*id:\s*'{re.escape(toggle_id)}'[^{{}}]*\}}",
            settings_toggles_block,
        )
        assert toggle_object, f"missing settings toggle object for {toggle_id}"
        assert "controlStyle: 'slider'" in toggle_object.group(0)

    assert ".${prefix}-toggle-item.${prefix}-toggle-item-slider" in source
    slider_label_style = source.split(
        ".${prefix}-toggle-item-slider .${prefix}-toggle-label {", 1
    )[1].split("}", 1)[0]
    assert "flex: 1 1 auto;" in slider_label_style
    assert ".${prefix}-toggle-indicator.${prefix}-toggle-slider" in source
    assert "width: 36px;" in source
    assert "height: 20px;" in source
    assert ".${prefix}-toggle-slider[aria-checked=\"true\"] .${prefix}-toggle-thumb" in source
    assert "transform: translateX(16px);" in source

    settings_item_block = source.split("function createSettingsToggleItem", 1)[1].split(
        "function createMenuItem", 1
    )[0]
    slider_order_block = settings_item_block.split("toggleItem.appendChild(checkbox);", 1)[1].split(
        "toggleItem.addEventListener('mouseenter'", 1
    )[0]
    assert "if (usesSliderControl)" in slider_order_block
    assert slider_order_block.index("toggleItem.appendChild(label);") < slider_order_block.index(
        "toggleItem.appendChild(indicator);"
    )


def test_index_game_window_state_pauses_hidden_avatar_rendering():
    source = INDEX_TEMPLATE_PATH.read_text(encoding="utf-8")
    block = source.split("var pngtuberHiddenForGameWindow = false;", 1)[1].split(
        "window.addEventListener('neko-game-window-state-change'",
        1,
    )[0]

    assert "var pngtuberHiddenForGameWindow = false;" in source
    assert "function applyGameWindowRenderingState(paused) {" in block
    assert "window.live2dManager" in block
    assert "window.vrmManager" in block
    assert "window.mmdManager" in block
    assert "var manager = window.pngtuberManager;" in block
    assert "manager.hide();" in block
    assert "manager.show();" in block
    assert "var method = paused ? 'pauseRendering' : 'resumeRendering';" in block
    assert "manager[method]();" in block
    assert "applyGameWindowRenderingState(true);" in block
    assert "document.body.classList.add('neko-game-active');" in block
    assert block.index("applyGameWindowRenderingState(true);") < block.index("document.body.classList.add('neko-game-active');")
    assert "document.body.classList.remove('neko-game-active');" in block
    assert "if (!window.__nekoPetInteracting__) {" in block
    assert "applyGameWindowRenderingState(false);" in block


def css_z_index(block: str) -> int:
    match = re.search(r"\bz-index:\s*(\d+)\s*;", block)
    if not match:
        raise AssertionError(f"missing CSS z-index in block: {block[:240]!r}")
    return int(match.group(1))


def inline_z_index(block: str) -> int:
    match = re.search(r"\bzIndex:\s*['\"](\d+)['\"]", block)
    if not match:
        raise AssertionError(f"missing inline zIndex in block: {block[:240]!r}")
    return int(match.group(1))


def test_choice_prompt_sources_have_distinct_accessibility_labels():
    for path in (REACT_CHAT_APP_PATH, REACT_CHAT_FULL_SURFACE_PATH):
        source = path.read_text(encoding="utf-8")
        choice_prompt_block = source.split("data-choice-source={choicePrompt.source}", 1)[1].split(
            "{choicePrompt.options.slice",
            1,
        )[0]
        assert "<MiniGameInvitePrompt" in source
        assert "choicePrompt.source === 'new_user_icebreaker'" in choice_prompt_block
        assert "chat.newUserIcebreakerOptionsAriaLabel" in choice_prompt_block
    invitation_source = (REACT_CHAT_APP_PATH.parent / 'messages' / 'invitations' / 'MiniGameInvitePrompt.tsx').read_text(encoding='utf-8')
    assert "chat.miniGameInviteOptionsAriaLabel" in invitation_source
    assert "chat.newUserIcebreakerOptionsAriaLabel" not in invitation_source


def test_react_chat_host_can_clear_only_yui_guide_messages():
    source = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    clear_block = source.split("function clearGuideMessages()", 1)[1].split(
        "function clearMessages()",
        1,
    )[0]

    assert "function isYuiGuideChatMessage(message: HostMessage)" in source
    assert "message.id.indexOf('yui-guide-') === 0" in source
    assert "return !isYuiGuideChatMessage(message);" in clear_block
    assert "clearGuideMessages: clearGuideMessages" in source
    assert "state.messages = []" not in clear_block


def test_subtitle_window_dark_mode_keeps_transparent_background():
    source = STATIC_DARK_MODE_CSS_PATH.read_text(encoding="utf-8")
    selector = (
        'html[data-theme="dark"].subtitle-window-host,\n'
        'html[data-theme="dark"].subtitle-window-host body.subtitle-window-host {'
    )
    assert selector in source
    block = source.split(selector, 1)[1].split("}", 1)[0]

    assert "background: transparent !important;" in block
    assert source.index(selector) > source.index("background: #000 !important;")


def test_standalone_subtitle_page_initializes_theme_before_subtitle_scripts():
    source = SUBTITLE_TEMPLATE_PATH.read_text(encoding="utf-8")

    assert re.search(r'<script\s+src="/static/theme-manager\.js(?:\?[^"]*)?"\s*></script>', source)
    assert source.index('/static/theme-manager.js') < source.index('/static/subtitle/subtitle-shared.js')


def test_chat_surface_mode_preference_is_shared_with_electron():
    source = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    gate_block = source.split("function shouldPersistChatSurfaceModePreference()", 1)[1].split(
        "function readChatSurfaceModePreference()",
        1,
    )[0]
    read_block = source.split("function readChatSurfaceModePreference()", 1)[1].split(
        "function persistChatSurfaceModePreference(mode)",
        1,
    )[0]
    persist_block = source.split("function persistChatSurfaceModePreference(mode)", 1)[1].split(
        "function readGalgameModePreference()",
        1,
    )[0]

    assert "electron-chat-window" not in gate_block
    assert "return true;" in gate_block
    assert "localStorage.getItem(CHAT_SURFACE_MODE_STORAGE_KEY)" in read_block
    # Restorable surfaces (compact + the revived legacy full) persist; minimized
    # never does — it restores via lastRestorableChatSurfaceMode.
    assert "if (mode !== 'compact' && mode !== 'full') return;" in persist_block
    assert "localStorage.setItem(CHAT_SURFACE_MODE_STORAGE_KEY, mode)" in persist_block


def test_avatar_tool_result_names_track_the_current_participants():
    geometry_path = (
        Path(__file__).resolve().parents[2]
        / "static"
        / "app"
        / "app-react-chat-window"
        / "geometry-and-messages.js"
    )
    source = _normalize_contract_ts(read_path_or_parts(geometry_path))

    name_block = source.split("function getConfiguredAssistantName()", 1)[1].split(
        "function getCurrentAssistantName()",
        1,
    )[0]
    build_render_block = source.split("function buildRenderProps()", 1)[1].split(
        "function showToast",
        1,
    )[0]

    assert name_block.index("window.appState && window.appState.lanlan_name") < name_block.index(
        "window.lanlan_config && window.lanlan_config.lanlan_name"
    )
    assert "userName: getConfiguredUserName() || undefined" in build_render_block
    assert "assistantName: getConfiguredAssistantName() || undefined" in build_render_block


def test_goodbye_composer_hidden_survives_surface_mode_switches():
    source = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    build_render_block = source.split("function buildRenderProps()", 1)[1].split(
        "function showToast",
        1,
    )[0]
    submit_block = source.split("function handleComposerSubmit(payload)", 1)[1].split(
        "function prepareCompactHistoryDropSubmit",
        1,
    )[0]
    set_mode_block = source.split("function setChatSurfaceMode(nextMode)", 1)[1].split(
        "function cycleChatSurfaceMode()",
        1,
    )[0]
    goodbye_set_block = source.split("function setGoodbyeComposerHidden(hidden, reason)", 1)[1].split(
        "function syncGoodbyeComposerHidden",
        1,
    )[0]
    attachments_set_block = source.split("function setComposerAttachments(attachments)", 1)[1].split(
        "var MAX_MESSAGES",
        1,
    )[0]
    desktop_min_height_block = source.split("function getDesktopMinHeight()", 1)[1].split(
        "function createResizeEdges",
        1,
    )[0]
    effective_composer_hidden_block = source.split("function getEffectiveComposerHidden()", 1)[1].split(
        "function getNekoGoodbyeModeActive",
        1,
    )[0]

    assert "goodbyeComposerHidden: false" in source
    assert "function getEffectiveComposerHidden()" in source
    assert "function hasLocalGoodbyeModeSource()" in source
    assert "Standalone chat pages inherit window.isNekoGoodbyeModeActive" in source
    assert re.search(r"typeof (?:window|win)\.isNekoGoodbyeModeActive === 'function'", source)
    assert re.search(r"&& (?:window|win)\.isNekoGoodbyeModeActive\(\)", source)
    assert "function getEffectiveComposerAttachmentsVisible()" in source
    assert "function syncComposerAttachmentsVisibility(previousVisible)" in source
    assert "!state.homeTutorialInputLocked" in effective_composer_hidden_block
    assert "state.composerHidden || state.goodbyeComposerHidden" in effective_composer_hidden_block
    assert "isCatLocalChatActive" in effective_composer_hidden_block
    assert "composerHidden: getEffectiveComposerHidden()" in build_render_block
    assert "state.homeTutorialInteractionLocked" in submit_block
    assert "state.homeTutorialInputLocked" in submit_block
    assert "getEffectiveComposerHidden()" in submit_block
    assert "syncGoodbyeComposerHidden('chat-surface-mode-change', { localOnly: true });" in set_mode_block
    assert "requestGoodbyeComposerHiddenState('chat-surface-mode-change');" in set_mode_block
    assert "options && options.localOnly && !hasLocalGoodbyeModeSource()" in source
    assert "function requestGoodbyeComposerHiddenState(reason)" in source
    assert "window.requestGoodbyeChatComposerHiddenState(resolvedReason)" in source
    assert "neko:request-goodbye-chat-composer-hidden-state" in source
    assert "requestGoodbyeComposerHiddenState('initial-goodbye-state');" in source
    assert "syncComposerAttachmentsVisibility(previousAttachmentsVisible);" in goodbye_set_block
    assert "restoredEffectiveComposer && getEffectiveGalgameEnabled()" in goodbye_set_block
    assert "fetchGalgameOptionsForLatestTurn();" in goodbye_set_block
    assert "var previousVisible = getEffectiveComposerAttachmentsVisible();" in attachments_set_block
    assert "syncComposerAttachmentsVisibility(previousVisible);" in attachments_set_block
    assert "if (!getEffectiveGalgameEnabled()) return MIN_HEIGHT;" in desktop_min_height_block
    assert "EVENT_PREFIX + 'set-goodbye-composer-hidden'" in source
    assert "window.addEventListener('live2d-goodbye-click'" in source
    assert "setGoodbyeComposerHidden(true, 'live2d-goodbye-click')" in source
    assert "window.addEventListener('neko:cat-return-complete'" in source
    assert "source !== 'pngtuber-return-click'" in source
    assert "source !== 'live2d-return-click'" in source
    assert "setGoodbyeComposerHidden(false, 'return-complete')" in source
    assert "setGoodbyeComposerHidden(false, 'live2d-return-click')" not in source


def test_chat_full_endpoint_uses_chat_template_with_initial_full_surface():
    router_source = PAGES_ROUTER_PATH.read_text(encoding="utf-8")
    template_source = CHAT_TEMPLATE_PATH.read_text(encoding="utf-8")

    assert '@router.get("/chat_full", response_class=HTMLResponse)' in router_source
    assert '"initial_chat_surface_mode": "full"' in router_source
    assert '"initial_chat_surface_mode": "compact"' in router_source
    assert '"initial_chat_host_kind": "full"' in router_source
    assert '"initial_chat_host_kind": "compact"' in router_source
    assert 'data-chat-host-kind="{{ initial_chat_host_kind|default(\'compact\', true) }}"' in template_source
    assert 'data-initial-chat-surface-mode="{{ initial_chat_surface_mode|default(\'compact\', true) }}"' in template_source

    chat_route_block = router_source.split('async def get_chat_page', 1)[1].split(
        '@router.get("/chat_full"',
        1,
    )[0]
    assert '"initial_chat_surface_mode": "compact"' in chat_route_block
    assert '"initial_chat_host_kind": "compact"' in chat_route_block
    assert '"initial_chat_surface_mode": "full"' not in chat_route_block
    assert '"initial_chat_host_kind": "full"' not in chat_route_block


def test_full_inset_layout_gated_by_electron_runtime_marker():
    """The full 30px inset layout applies only to standalone Electron windows. chat.html serves both those windows
    and web /chat_full, sharing a template with static body.electron-chat-window even in browsers,
    so inset rules must gate on preload's runtime neko-electron-runtime marker,
    or web /chat_full incorrectly receives 30px insets."""
    source = CHAT_TEMPLATE_PATH.read_text(encoding="utf-8")

    # Gate inset rules by runtime markers, not static electron-chat-window, which also matches web /chat_full.
    assert (
        'body.neko-electron-runtime #react-chat-window-shell[data-chat-surface-mode="full"]'
        in source
    )
    assert (
        'body.electron-chat-window #react-chat-window-shell[data-chat-surface-mode="full"]'
        not in source
    )

    # An inline body script injects the marker from preload window.nekoChatWindow / Electron UA;
    # web browsers lack both, receive no marker, and retain base-centered full layout.
    assert "document.body.classList.add('neko-electron-runtime')" in source
    assert "w.nekoChatWindow" in source


def test_chat_templates_version_react_chat_bundle_from_react_assets():
    chat_template = expand_init_domains(CHAT_TEMPLATE_PATH.read_text(encoding="utf-8"))
    index_template = expand_init_domains(INDEX_TEMPLATE_PATH.read_text(encoding="utf-8"))

    assert 'neko-chat-window.css?v={{ react_chat_asset_version }}' in chat_template
    assert 'neko-chat-window.iife.js?v={{ react_chat_asset_version }}' in chat_template
    assert 'neko-chat-window.css?v={{ react_chat_asset_version }}' in index_template
    assert 'neko-chat-window.iife.js?v={{ react_chat_asset_version }}' in index_template
    assert '/static/dist/app-shell/neko-pet-shell.iife.js?v={{ static_asset_version }}' in index_template
    assert '/static/dist/app-shell/neko-chat-shell.iife.js?v={{ static_asset_version }}' in chat_template
    assert '/static/dist/app-shell/init.js?v={{ static_asset_version }}" data-init-domain="interpage"' in index_template
    assert '/static/dist/app-shell/init.js?v={{ static_asset_version }}" data-init-domain="interpage"' in chat_template
    assert '/static/app/app-interpage/' not in index_template
    assert '/static/app/app-interpage/' not in chat_template


def test_static_app_part_filenames_are_semantic_not_numbered():
    app_root = Path(__file__).resolve().parents[2] / "static" / "app"

    for directory_name in ("app-react-chat-window", "app-ui", "app-interpage"):
        part_names = [path.name for path in domain_source_paths(app_root / directory_name)]
        assert part_names, f"no source parts found under {directory_name}"
        assert all(not re.match(r"^\d", name) for name in part_names), part_names


def test_web_chat_compact_endpoint_uses_index_template_with_initial_compact_surface():
    router_source = PAGES_ROUTER_PATH.read_text(encoding="utf-8")
    index_template = INDEX_TEMPLATE_PATH.read_text(encoding="utf-8")

    assert '@router.get("/web_chat_compact", response_class=HTMLResponse)' in router_source
    assert "{% if initial_chat_surface_mode is defined and initial_chat_surface_mode %}" in index_template
    assert 'data-initial-chat-surface-mode="{{ initial_chat_surface_mode }}"' in index_template

    route_block = router_source.split("async def get_web_chat_compact_page", 1)[1].split(
        '@router.get("/subtitle"',
        1,
    )[0]
    assert 'TemplateResponse(request, "templates/index.html"' in route_block
    assert 'TemplateResponse(request, "templates/chat.html"' not in route_block
    assert '"initial_chat_surface_mode": "compact"' in route_block
    assert '"initial_chat_surface_mode": "full"' not in route_block

    root_route_block = router_source.split('async def get_default_index', 1)[1].split(
        'def _render_model_manager',
        1,
    )[0]
    assert '"initial_chat_surface_mode"' not in root_route_block


def test_chat_full_is_reserved_from_character_page_config_routing():
    source = STATIC_INDEX_JS_PATH.read_text(encoding="utf-8")

    assert "const RESERVED_PAGE_PATHS = new Set([" in source
    assert "'chat'" in source
    assert "'chat_full'" in source
    assert "'web_chat_compact'" in source
    assert "RESERVED_PAGE_PATHS.has(pathParts[0])" in source
    assert "isReservedPagePath(window.location.pathname)" in source


def test_chat_full_skips_startup_prominent_notice_queue():
    source = APP_JS_PATH.read_text(encoding="utf-8")
    load_block = source.split("window.addEventListener('load'", 1)[1].split(
        "// 监听 voice_id",
        1,
    )[0]

    assert "window.location.pathname === '/chat'" in load_block
    assert "window.location.pathname === '/chat/'" in load_block
    assert "window.location.pathname === '/chat_full'" in load_block
    assert "window.location.pathname === '/chat_full/'" in load_block
    assert "if (_isChatPage) return;" in load_block


def test_web_chat_compact_is_allowed_during_main_limited_mode():
    source = MAIN_SERVER_PATH.read_text(encoding="utf-8")

    allowed_page_paths_block = source.split("_MAIN_LIMITED_MODE_ALLOWED_PAGE_PATHS = {", 1)[1].split(
        "_MAIN_LIMITED_MODE_ALLOWED_PREFIXES",
        1,
    )[0]
    assert '"/web_chat_compact"' in allowed_page_paths_block


def test_chat_host_initial_surface_mode_prefers_template_override_before_storage():
    source = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    assert "function readInitialChatSurfaceMode()" in source
    initial_reader_block = source.split("function readInitialChatSurfaceMode()", 1)[1].split(
        "function persistChatSurfaceModePreference",
        1,
    )[0]
    assert re.search(r"\b(?:var|const) declaredModeAttr = body", initial_reader_block)
    assert "body.getAttribute('data-initial-chat-surface-mode')" in initial_reader_block
    assert "declaredModeAttr ? normalizeChatSurfaceMode(declaredModeAttr) : ''" in initial_reader_block
    assert "normalizeChatSurfaceMode(body.getAttribute('data-initial-chat-surface-mode'))" not in initial_reader_block
    assert "if (declaredMode === 'compact' || declaredMode === 'full')" in initial_reader_block
    assert "if (declaredMode === 'full' && isCompactOnlyElectronChatHost())" in initial_reader_block
    assert "return 'compact';" in initial_reader_block
    assert "return declaredMode;" in initial_reader_block
    assert initial_reader_block.index("return declaredMode;") < initial_reader_block.index("return readChatSurfaceModePreference();")

    assert "function isCompactOnlyElectronChatHost()" in source
    assert "body.getAttribute('data-chat-host-kind') === 'compact'" in source
    assert "body.getAttribute('data-initial-chat-surface-mode') === 'compact'" not in source
    assert "function coerceChatSurfaceModeForHost(mode)" in source
    assert "normalized === 'full' && isCompactOnlyElectronChatHost()" in source

    init_block = source.split("function init()", 1)[1].split(
        "function initAfterStorageBarrier()",
        1,
    )[0]
    initial_assignment = "var initialSurfaceMode = readInitialChatSurfaceMode();"
    storage_read = "readChatSurfaceModePreference()"

    assert initial_assignment in init_block
    assert "shellStateMachine.applyInitialSurfaceMode(initialSurfaceMode);" in init_block
    assert init_block.index(initial_assignment) < init_block.index("shellStateMachine.applyInitialSurfaceMode(initialSurfaceMode);")
    assert storage_read not in init_block.split(initial_assignment, 1)[0]


def test_close_from_minimized_preserves_compact_surface_mode():
    source = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    close_block = source.split("function closeWindow()", 1)[1].split(
        "window.addEventListener('neko:main-ui-hidden-by-model-manager-changed'",
        1,
    )[0]
    minimized_block = close_block.split("if (isSurfaceMinimized() || shellMinimizedApplied)", 1)[1].split("overlay.hidden = true;", 1)[0]

    assert "state.chatSurfaceMode = 'full'" not in minimized_block
    assert "shellMinimizedApplied = false;" in minimized_block
    # closeWindow clears the minimized shell without routing through
    # setChatSurfaceMode, so it must restore the logical surface to the last
    # restorable mode via the unified state machine. Otherwise the next
    # openWindow() rebuilds the React props with chatSurfaceMode:'minimized'.
    assert (
        "commitSurfaceMode(coerceChatSurfaceModeForHost(lastRestorableChatSurfaceMode),"
        in minimized_block
    )
    assert "syncChatSurfaceModeUI();" in minimized_block
    assert "overlay.hidden = true;" in close_block
    assert "resetCompactChatState();" in close_block


def test_open_from_minimized_restores_surface_mode_before_mounting():
    source = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    open_block = source.split("function applyOpenWithIntent(", 1)[1].split(
        "function openWindow(options)",
        1,
    )[0]
    restore_branch = open_block.split("if (wasMinimized) {", 1)[1]
    # The minimized restore branch must reset the logical surface BEFORE
    # mountWindow() so React rebuilds the compact body instead of the blank
    # minimized surface — symmetric with closeWindow's reset.
    restore_assignment = "machine.commitLocalSurfaceMode(restoredMode,"
    assert restore_assignment in restore_branch
    assert restore_branch.index(restore_assignment) < restore_branch.index("!mountWindow()")


def test_minimized_restore_uses_previous_real_surface_mode():
    source = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    assert "lastRestorableChatSurfaceMode = 'compact';" in source
    assert "CHAT_SURFACE_MODE_SEQUENCE = ['compact', 'minimized']" in source
    protocol_source = (
        Path(__file__).resolve().parents[2]
        / "frontend"
        / "shared-contracts"
        / "chat-surface-protocol.ts"
    ).read_text(encoding="utf-8")
    assert (
        re.search(r"COMPACT_CHAT_STATES(?:\s*:\s*[^=]+)?\s*=\s*\['default', 'options', 'input'\]", source)
        or (
            "COMPACT_CHAT_STATES = VALID_COMPACT_CHAT_STATES" in source
            and "'default'" in protocol_source
            and "'options'" in protocol_source
            and "'input'" in protocol_source
        )
    )
    assert "compactChatState: 'default'," in source
    assert "return COMPACT_CHAT_STATES.find(candidate => candidate === mode) ?? 'default';" in source
    assert "state.compactChatState = 'default';" in source

    next_mode_block = source.split("function getNextChatSurfaceMode(mode)", 1)[1].split(
        "function resetCompactChatState()",
        1,
    )[0]
    set_mode_block = source.split("function setChatSurfaceMode(nextMode)", 1)[1].split(
        "function cycleChatSurfaceMode()",
        1,
    )[0]
    set_view_props_block = source.split("function setViewProps(nextViewProps)", 1)[1].split(
        "function ensureBundleLoaded()",
        1,
    )[0]
    init_block = source.split("function init()", 1)[1].split(
        "function initAfterStorageBarrier()",
        1,
    )[0]

    assert "if (normalized === 'minimized')" in next_mode_block
    assert "lastRestorableChatSurfaceMode" in next_mode_block
    assert re.search(r"return coerceChatSurfaceModeForHost!?\(lastRestorableChatSurfaceMode\);", next_mode_block)
    assert "lastRestorableChatSurfaceMode = normalized;" in set_mode_block
    assert "lastRestorableChatSurfaceMode = previousMode;" in set_mode_block
    assert "shellStateMachine.applyViewPropsSurfaceMode(" in set_view_props_block
    assert "lastRestorableChatSurfaceMode = normalizedChatSurfaceMode;" in set_view_props_block
    assert "lastRestorableChatSurfaceMode = previousChatSurfaceMode;" in set_view_props_block
    assert "shellStateMachine.applyInitialSurfaceMode(initialSurfaceMode);" in init_block
    assert "lastRestorableChatSurfaceMode = initialSurfaceMode;" in init_block


def test_home_tutorial_input_lock_blocks_compact_capsule_input_state():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    react_source = (COMPACT_SOURCE_DIR / "CompactComposerBar.tsx").read_text(encoding="utf-8")

    handler_block = script.split("function handleCompactChatStateChange(nextCompactChatState)", 1)[1].split(
        "function handleMiniGameInviteChoice(option: PromptOption)",
        1,
    )[0]
    set_state_block = script.split("function setCompactChatState(nextCompactChatState", 1)[1].split(
        "function setChatSurfaceMode(nextMode)",
        1,
    )[0]
    capsule_block = react_source.split('className="compact-chat-capsule-button"', 1)[1].split(
        "requestCompactChatState('input');",
        1,
    )[0]

    assert "state.homeTutorialInputLocked || isHomeTutorialInteractionLocked()" in handler_block
    assert "normalized === 'input'" in set_state_block
    assert "state.homeTutorialInputLocked || isHomeTutorialInteractionLocked()" in set_state_block
    input_lock_block = script.split("function setHomeTutorialInputLocked(locked, reason)", 1)[1].split(
        "function setAvatarToolMenuOpen(open, reason)",
        1,
    )[0]
    assert "compactInputLocked: next" in input_lock_block
    assert "var previousAttachmentsVisible = getEffectiveComposerAttachmentsVisible();" in input_lock_block
    assert "syncComposerAttachmentsVisibility(previousAttachmentsVisible);" in input_lock_block
    assert "setHomeTutorialInteractionLocked(next" not in input_lock_block
    assert "disabled={compactTextEntryLocked}" in capsule_block
    assert "if (compactTextEntryLocked) return;" in capsule_block


def test_home_tutorial_events_lock_chat_buttons_and_collapse_compact_input():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    react_source = (COMPACT_SOURCE_DIR / "history" / "CompactInlineExportHistory.tsx").read_text(encoding="utf-8")

    interaction_lock_block = script.split("function setHomeTutorialInteractionLocked(locked, reason)", 1)[1].split(
        "function setHomeTutorialInputLocked(locked, reason)",
        1,
    )[0]
    started_block = script.split("window.addEventListener('neko:tutorial-started'", 1)[1].split(
        "window.addEventListener('neko:tutorial-completed'",
        1,
    )[0]
    completed_block = script.split("window.addEventListener('neko:tutorial-completed'", 1)[1].split(
        "window.addEventListener('neko:tutorial-skipped'",
        1,
    )[0]
    skipped_block = script.split("window.addEventListener('neko:tutorial-skipped'", 1)[1].split(
        "window.addEventListener('neko:tutorial-ended-without-completion'",
        1,
    )[0]
    ended_block = script.split("window.addEventListener('neko:tutorial-ended-without-completion'", 1)[1].split(
        "// Refresh option list whenever an assistant turn finishes streaming.",
        1,
    )[0]
    history_handle_block = react_source.split('className={`compact-history-visibility-handle', 1)[1].split(
        "onClick={handleCompactHistoryVisibilityClick}",
        1,
    )[0]

    assert "if (next && getCurrentCompactChatState() === 'input')" in interaction_lock_block
    assert "resetCompactChatState();" in interaction_lock_block
    assert "compactChatState: getCurrentCompactChatState()" in interaction_lock_block
    assert "setHomeTutorialInteractionLocked(true, 'tutorial-started');" in started_block
    assert "setHomeTutorialInteractionLocked(false, 'tutorial-completed');" in completed_block
    assert "setHomeTutorialInteractionLocked(false, 'tutorial-skipped');" in skipped_block
    assert "setHomeTutorialInteractionLocked(false, 'tutorial-ended-without-completion');" in ended_block
    assert "disabled={composerDisabled || theaterActive}" in history_handle_block


def test_home_tutorial_host_wires_avatar_tool_requests():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    interpage_source = APP_INTERPAGE_PATH.read_text(encoding="utf-8")

    assert "setHomeTutorialInputLocked: setHomeTutorialInputLocked" in script
    assert "setAvatarToolMenuOpen: setAvatarToolMenuOpen" in script
    assert "setCompactToolDrawerOpen: setCompactToolDrawerOpen" in script
    assert "setCompactToolFanOpen: setCompactToolDrawerOpen" in script
    assert "rotateCompactToolWheel: rotateCompactToolWheel" not in script
    assert "setCompactToolWheelIndex: setCompactToolWheelIndex" not in script
    build_render_block = script.split("function buildRenderProps()", 1)[1].split(
        "function showToast",
        1,
    )[0]
    for key, prop in (
        ("avatarToolMenuOpenRequest", "avatarToolMenuOpenRequest"),
        ("compactToolDrawerOpenRequest", "compactToolDrawerOpenRequest"),
        ("compactToolFanOpenRequest", "compactToolDrawerOpenRequest"),
    ):
        assert re.search(rf"{key}: state\.viewProps\??\.{prop} \|\| null", build_render_block)
    assert "compactToolWheelRotateRequest" not in script
    assert "compactToolWheelIndexRequest" not in script

    assert "case 'yui_guide_set_chat_input_locked':" in interpage_source
    assert "case 'yui_guide_set_avatar_tool_menu_open':" in interpage_source
    assert "case 'yui_guide_set_compact_tool_drawer_open':" in interpage_source
    assert "case 'yui_guide_set_compact_tool_fan_open':" in interpage_source
    assert "case 'yui_guide_rotate_compact_tool_wheel':" not in interpage_source
    assert "case 'yui_guide_set_compact_tool_wheel_index':" not in interpage_source
    assert "host.setHomeTutorialInputLocked(locked === true" in interpage_source
    assert "host.setAvatarToolMenuOpen(open === true" in interpage_source
    assert "host?.setCompactToolDrawerOpen ?? host?.setCompactToolFanOpen" in interpage_source
    assert "command.call(host, open === true" in interpage_source


def test_icebreaker_home_template_loads_daily_runtime_before_autostart():
    source = INDEX_TEMPLATE_PATH.read_text(encoding="utf-8")
    static_root = Path(__file__).resolve().parents[2] / "static"
    assert '/static/tutorial/yui-guide/days/' not in source
    assert '/static/tutorial/yui15/lessons/' not in source
    position = -1
    for script in [
        "tutorial/core/seven-day-state.js",
        "tutorial/yui15/schedule.js",
        "tutorial/core/avatar-floating-boot-predictor.js",
        "tutorial/yui15/relay.js",
        "tutorial/yui15/chat.js",
        "tutorial/yui15/view.js",
        "tutorial/yui15/runtime.js",
        "tutorial/core/universal-manager.js",
        "tutorial/icebreaker/new-user-icebreaker.js",
    ]:
        marker = f'<script src="/static/{script}'
        assert source.count(marker) == 1
        assert source.index(marker) > position
        position = source.index(marker)
        assert (static_root / script).is_file()
    for day in range(1, 15):
        assert (static_root / f"tutorial/yui15/lessons/{day:02}.js").is_file()
    assert (static_root / "tutorial/encounter/stage.html").is_file()


def test_idle_cat1_compact_mirror_ignores_pet_window_local_events():
    source = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    assert re.search(r"function shouldIgnoreIdleCat1CompactMirrorState\(detail(?:\s*:\s*[^)]+)?\)", source)
    ignore_block, after_ignore = re.split(
        r"function handleIdleCat1CompactMirrorState\(event(?:\s*:\s*[^)]+)?\)", source, maxsplit=1
    )
    ignore_block = re.split(
        r"function shouldIgnoreIdleCat1CompactMirrorState\(detail(?:\s*:\s*[^)]+)?\)",
        ignore_block,
        maxsplit=1,
    )[1]
    assert re.search(r"(?:window|win)\.__NEKO_IS_ELECTRON_PET__", ignore_block)
    assert "detail.via === 'local'" in ignore_block
    assert "detail.source === 'pet-window'" in ignore_block

    handler_block = after_ignore.split(
        "function dispatchCompactSurfaceLayoutChange(rect)",
        1,
    )[0]
    ignore_call = "if (shouldIgnoreIdleCat1CompactMirrorState(detail)) return;"
    inactive_branch = "if (!detail || !detail.active)"
    assert ignore_call in handler_block
    assert handler_block.index(ignore_call) < handler_block.index(inactive_branch)


def test_desktop_compact_history_uses_workarea_not_browserwindow_viewport():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    styles = read_chat_styles()

    assert "normalizeCompactDesktopWorkArea" in script
    assert "--compact-desktop-workarea-width" in script
    assert "--compact-desktop-workarea-height" in script

    desktop_history_block = styles.split(
        "body.electron-chat-window.subtitle-web-host .compact-export-history-anchor",
        1,
    )[1].split(".compact-export-history-panel", 1)[0]

    assert "--compact-desktop-workarea-width" in desktop_history_block
    assert "--compact-desktop-workarea-height" in desktop_history_block
    assert "vh" not in desktop_history_block
    assert "vw" not in desktop_history_block


def test_compact_history_size_tokens_are_ratio_based_for_ui_optimization():
    styles = read_chat_styles()

    anchor_block = css_block(
        styles,
        ".compact-export-history-anchor {",
        "body.electron-chat-window.subtitle-web-host .compact-export-history-anchor",
    )
    desktop_history_block = styles.split(
        "body.electron-chat-window.subtitle-web-host .compact-export-history-anchor",
        1,
    )[1].split(".compact-export-history-panel", 1)[0]
    bubble_block = css_block(styles, ".compact-export-history-bubble {", ".compact-export-history-message.is-disabled")
    system_bubble_block = css_block(
        styles,
        ".compact-export-history-message.is-system .compact-export-history-bubble {",
        ".compact-export-history-message.is-selected",
    )
    preview_bubble_block = css_block(
        styles,
        ".compact-export-preview-bubble {",
        ".compact-export-preview-message.is-user",
    )
    preview_system_bubble_block = css_block(
        styles,
        ".compact-export-preview-message.is-system .compact-export-preview-bubble {",
        ".compact-export-preview-meta",
    )
    link_anchor_block = css_block(
        styles,
        ".compact-export-history-anchor:has(.compact-export-history-content > .message-block-link) {",
        ".compact-export-history-bubble:has(> .compact-export-history-content > .message-block-link)",
    )
    active_inline_size_marker = "--compact-export-history-active-inline-size:"
    assert active_inline_size_marker in link_anchor_block
    active_inline_size = link_anchor_block.split(active_inline_size_marker, 1)[1].split(";", 1)[0]

    assert "--compact-export-history-width-ratio:" in anchor_block
    assert "--compact-export-surface-width: var(--compact-surface-resize-width, var(--desktop-compact-surface-width, var(--compact-surface-width, 430px)));" in anchor_block
    assert "--compact-export-history-inline-size: min(" in anchor_block
    assert "calc(var(--compact-export-surface-width) * var(--compact-export-history-width-ratio))" in anchor_block
    assert "--compact-export-history-active-inline-size: var(--compact-export-history-inline-size);" in anchor_block
    assert "width: var(--compact-export-history-active-inline-size);" in anchor_block
    assert "min(" in active_inline_size
    assert (
        "max(var(--compact-export-history-inline-size), var(--compact-export-link-history-min-inline-size))"
        in active_inline_size
    )
    assert "var(--compact-export-history-max-inline-size)" in active_inline_size
    assert "--compact-export-history-max-inline-size: calc(100vw - var(--compact-export-history-viewport-gutter));" in anchor_block
    assert "--compact-export-preview-min-height: 360px;" in anchor_block
    assert "--compact-export-preview-max-height: min(78vh, var(--compact-stack-cap));" in anchor_block
    assert "--compact-export-preview-region-height: min(" in anchor_block
    assert "max(var(--compact-export-history-region-height), var(--compact-export-preview-min-height))" in anchor_block
    assert "var(--compact-export-preview-max-height)" in anchor_block
    assert "max-height: var(--compact-export-preview-max-height);" in anchor_block
    assert "\n  max-height: 78vh;" not in anchor_block
    assert "--compact-export-history-max-inline-size: calc(" in desktop_history_block
    assert "var(--compact-desktop-workarea-width, 1440px) - var(--compact-export-history-viewport-gutter)" in desktop_history_block
    assert "--compact-export-preview-max-height: min(" in desktop_history_block
    assert "calc(var(--compact-export-surface-width) * 1.46)" in desktop_history_block
    assert "calc(var(--compact-desktop-workarea-height, 900px) * 0.78)" in desktop_history_block
    assert "max-height: var(--compact-export-preview-max-height);" in desktop_history_block
    assert "max-width: var(--compact-history-bubble-max-ratio, var(--compact-export-history-bubble-max-ratio));" in bubble_block
    assert "max-width: var(--compact-history-bubble-max-ratio, var(--compact-export-history-system-bubble-max-ratio));" in system_bubble_block
    assert "max-width: var(--compact-export-preview-bubble-max-ratio);" in preview_bubble_block
    assert "max-width: var(--compact-export-preview-system-bubble-max-ratio);" in preview_system_bubble_block


def test_compact_surface_resize_handles_keep_width_in_dom_geometry_contract():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    styles = read_chat_styles()
    app_source = REACT_CHAT_APP_PATH.read_text(encoding="utf-8")
    desktop_source = (COMPACT_SOURCE_DIR / "layout" / "desktop-layout.ts").read_text(encoding="utf-8")
    resize_source = (COMPACT_SOURCE_DIR / "layout" / "useCompactSurfaceResize.ts").read_text(encoding="utf-8")

    metrics_block = script.split("function getCompactSurfaceMetrics()", 1)[1].split(
        "function clampCompactSurfacePosition(left, top, metrics)",
        1,
    )[0]
    include_block = script.split("function shouldIncludeCompactGeometryElement(element)", 1)[1].split(
        "function getCompactGeometryElementRect(element)",
        1,
    )[0]
    resize_shell_block = css_block(styles, ".compact-chat-surface-shell {", ".compact-chat-surface-frame")
    frame_block = css_block(styles, "\n.compact-chat-surface-frame {", "\n}")
    handle_block = css_block(styles, ".compact-chat-resize-handle {", ".compact-chat-resize-handle-left")
    resize_clamp_block = script.split("function clampCompactSurfaceResizeWidthForSide", 1)[1].split(
        "function applyCompactSurfaceResizeRequest",
        1,
    )[0]

    assert re.search(r"\b(?:var|const) measuredWidth = rect && rect\.width > 0 \? rect\.width : 0;", metrics_block)
    assert re.search(r"\b(?:var|const) storedWidth = loadCompactSurfaceStoredWidth\(\);", metrics_block)
    assert re.search(r"getCompactSurfaceResizeMaxWidth!?\(\)", metrics_block)
    assert "item !== 'resizeHandle'" in include_block
    assert "function applyCompactSurfaceResizeRequest(detail)" in script
    assert "function isDesktopHomeCompactSurfaceRoute()" in script
    assert "if (!isHomeCompactSurfaceRoute() && !isDesktopHomeCompactSurfaceRoute()) return;" in script
    assert "compactSurfaceDesktopResizeActive = false;" in script
    assert "if (isElectronChatWindow() && detail && detail.screenRect)" in script
    assert "compactSurfaceDesktopResizeActive = phase !== 'end';" in script
    assert "if (compactSurfaceDesktopResizeActive && isElectronChatWindow())" in script
    assert "function handleDesktopCompactLayoutChange(layout)" in script
    assert "if (baseAnchorChanged && !compactSurfaceDesktopResizeActive)" in script
    assert "compactSurfaceResizeSession = null;" in script
    assert re.search(r"surfaceScreenRect(?::\s*surfaceScreenRect|,)", script)
    assert "function getCompactSurfaceDesktopWindowX()" in script
    assert "function getCompactSurfaceDesktopScreenRect()" in script
    assert "function getCompactDesktopWorkAreaEdge(workArea, edge)" in script
    assert "if (edge === 'right' && Number.isFinite(x) && Number.isFinite(width)) return x + width;" in script
    assert ": currentRect.left + windowX" in script
    assert ": currentRect.left + currentRect.width + windowX" in script
    assert "var desktopSurfaceRect = getCompactSurfaceDesktopScreenRect();" in script
    assert "anchorTopScreen: desktopSurfaceRect" in script
    assert "var workAreaLeft = getCompactDesktopWorkAreaEdge(workArea, 'left');" in script
    assert "var workAreaRight = getCompactDesktopWorkAreaEdge(workArea, 'right');" in script
    assert "workArea.left + COMPACT_SURFACE_VIEWPORT_PAD_X" not in resize_clamp_block
    assert "workArea.right - COMPACT_SURFACE_VIEWPORT_PAD_X" not in resize_clamp_block
    assert "if (!Number.isFinite(sideMax) || sideMax <= 0)" in resize_clamp_block
    assert "? compactSurfaceResizeSession.anchorRightScreen - windowX - width" in script
    assert ": compactSurfaceResizeSession.anchorLeftScreen - windowX;" in script
    assert "persist: phase === 'end'" in script
    assert "phase === 'end' && isElectronChatWindow()" in script
    assert "compactSurfaceResizeSession = null;" in script
    assert "neko:compact-surface-resize-request" in script
    assert "neko:compact-surface-layout-change" in script
    assert "neko:compact-surface-resize-width-change" in script
    assert "function isDesktopCompactSurfaceLayoutActive()" in desktop_source
    assert "document.documentElement.style.removeProperty('--compact-surface-resize-width');" in resize_source
    assert "&& !isDesktopCompactSurfaceLayoutActive()" in app_source
    assert "const getClampedCompactSurfaceResizeWidthForSide = useCallback" in resize_source
    assert "resizeState.anchorRightScreen - areaLeft" in resize_source
    assert "areaRight - resizeState.anchorLeftScreen" in resize_source
    assert "if (!isDesktopCompactSurfaceLayoutActive()) {\n      setCompactSurfaceResizeWidth(startWidth);" in resize_source
    assert "if (!isDesktopCompactSurfaceLayoutActive()) {\n      setCompactSurfaceResizeWidth(nextWidth);" in resize_source
    assert "if (isDesktopCompactSurfaceLayoutActive()) {\n        setCompactSurfaceResizeWidth(null);" in resize_source
    assert "applyCompactSurfaceResizeWidthVar(null);\n        return;\n      }\n      const resizeState = compactSurfaceResizeStateRef.current;" in resize_source

    assert "--compact-surface-active-width: var(--compact-surface-resize-width, var(--compact-surface-width, 430px));" in resize_shell_block
    assert "width: var(--compact-surface-active-width);" in resize_shell_block
    # 玻璃跟着外框的宽度（拉宽改的是外框）：左右贴齐，不另写宽度
    assert "left: 0;" in frame_block
    assert "right: 0;" in frame_block
    assert "width:" not in frame_block.split("transition:", 1)[0]
    # 拉宽的把手：两端各 16px（一半在玻璃外），高度跟着玻璃（玻璃往上往下长时两端照样能拉）
    assert "width: 16px;" in handle_block
    assert "height: var(--compact-frame-h);" in handle_block
    assert "cursor: ew-resize;" in handle_block
    assert "pointer-events: auto;" in handle_block
    assert "touch-action: none;" in handle_block
    assert "z-index: 100004;" in handle_block
    assert css_block(styles, ".compact-chat-resize-handle-left {", "}").strip() == "left: -8px;"
    assert css_block(styles, ".compact-chat-resize-handle-right {", "}").strip() == "right: -8px;"
    # 鼠标靠近两端时端头显出一小段主色的弧（提示这里能拖），平时看不见
    arc_block = css_block(styles, ".compact-chat-resize-handle::after {", "}")
    assert "opacity: 0;" in arc_block
    assert "pointer-events: none;" in arc_block
    assert "border-left-color: var(--nk-primary);" in css_block(styles, ".compact-chat-resize-handle-left::after {", "}")
    assert "border-right-color: var(--nk-primary);" in css_block(styles, ".compact-chat-resize-handle-right::after {", "}")
    assert "opacity: 1;" in css_block(styles, ".compact-chat-resize-handle:hover::after,", "}")


def test_mobile_web_compact_surface_respects_width_bounds_and_position_vars():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    styles = STATIC_INDEX_CSS_PATH.read_text(encoding="utf-8")
    constants = (COMPACT_SOURCE_DIR / "constants.ts").read_text(encoding="utf-8")
    resize_source = (COMPACT_SOURCE_DIR / "layout" / "useCompactSurfaceResize.ts").read_text(encoding="utf-8")

    mobile_compact_block = css_block(
        styles,
        'body:not(.electron-chat-window):where(:not(.neko-pet-mode)) #react-chat-window-shell[data-chat-surface-mode="compact"]:not(.is-minimized):not(.is-collapsing):not(.is-expanding) {',
        'body:not(.electron-chat-window):where(:not(.neko-pet-mode)) #react-chat-window-shell #react-chat-window-root',
    )
    mobile_compact_overflow_block = css_block(
        styles,
        'body:not(.electron-chat-window):where(:not(.neko-pet-mode)) #react-chat-window-shell[data-chat-surface-mode="compact"]:not(.is-minimized):not(.is-collapsing):not(.is-expanding) #react-chat-window-root,',
        'body:not(.electron-chat-window):where(:not(.neko-pet-mode)) #react-chat-window-shell .app-shell',
    )
    metrics_block = script.split("function getCompactSurfaceMetrics()", 1)[1].split(
        "function clampCompactSurfacePosition(left, top, metrics)",
        1,
    )[0]
    stored_width_block = script.split("function loadCompactSurfaceStoredWidth()", 1)[1].split(
        "function saveCompactSurfacePosition",
        1,
    )[0]
    resize_clamp_block = script.split("function clampCompactSurfaceResizeWidthForSide", 1)[1].split(
        "function applyCompactSurfaceResizeRequest",
        1,
    )[0]
    mobile_width_bounds_block = script.split("function getCompactSurfaceMobileWidthBounds()", 1)[1].split(
        "function getCompactSurfaceResizeMaxWidth()",
        1,
    )[0]

    assert "COMPACT_SURFACE_RESIZE_MOBILE_MIN_WIDTH = 180" in constants
    assert "COMPACT_SURFACE_RESIZE_MOBILE_VIEWPORT_GUTTER = 16" in constants
    assert "getCompactSurfaceResizeMinAvailableWidth" in resize_source
    assert "getCompactSurfaceResizeViewportGutter" in resize_source
    assert "maxAvailableWidth - viewportGutter" in resize_source
    assert "window.innerWidth <= 768" in resize_source
    assert "neko-pet-mode" in resize_source
    assert "__NEKO_IS_ELECTRON_PET__" in resize_source
    assert "COMPACT_SURFACE_MOBILE_MIN_WIDTH = 180" in script
    assert "COMPACT_SURFACE_MOBILE_VIEWPORT_GUTTER" in script
    assert "COMPACT_SURFACE_RESIZE_MAX_WIDTH" in mobile_width_bounds_block
    assert "viewportWidth - COMPACT_SURFACE_MOBILE_VIEWPORT_GUTTER" in mobile_width_bounds_block
    assert re.search(r"isMobileWidth!?\(\) && storedWidth", metrics_block)
    assert re.search(r"getCompactSurfaceMobileWidthBounds!?\(\)\.minWidth", stored_width_block)
    assert "getCompactSurfaceMobileWidthBounds().minWidth" in resize_clamp_block
    assert "width: var(--compact-surface-width, calc(100vw - 16px)) !important;" in mobile_compact_block
    assert "left: var(--compact-surface-left, 8px) !important;" in mobile_compact_block
    assert "right: auto;" in mobile_compact_block
    assert ".chat-window.chat-surface-mode-compact" in mobile_compact_overflow_block
    assert "overflow: visible;" in mobile_compact_overflow_block


def test_minimized_preview_css_is_in_the_shared_react_chat_asset_version():
    from main_routers.pages_router import _REACT_CHAT_ASSET_VERSION_PATHS

    stylesheet = Path(__file__).resolve().parents[2] / "static/css/minimized-chat-message.css"
    assert stylesheet in _REACT_CHAT_ASSET_VERSION_PATHS


def test_compact_position_restores_legacy_top_and_current_bottom():
    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("Node.js is required")

    repo_root = Path(__file__).resolve().parents[2]
    utils_path = json.dumps(str(repo_root / "static" / "app-part-test-utils.cjs"))
    probe = run_node_script(
        node_path,
        (
            f"const {{ resolveEsbuild }} = require({utils_path});\n"
            "let hasEsbuild = false;\n"
            "try { hasEsbuild = Boolean(resolveEsbuild()); } catch (_) {}\n"
            "const hasStrip = typeof require('node:module').stripTypeScriptTypes === 'function';\n"
            "process.exit(hasEsbuild || hasStrip ? 0 : 2);\n"
        ),
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode == 2:
        pytest.skip(
            "TypeScript transpilation requires either esbuild or Node.js >=22.13.0 (module.stripTypeScriptTypes)"
        )
    assert probe.returncode == 0, probe.stderr or probe.stdout

    script = f"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {{ runMigratedPartInContext }} = require({utils_path});
let position = {{ left: 100, top: 250 }};
const win = {{
    localStorage: {{ getItem: () => JSON.stringify(position), setItem: () => {{}} }},
    innerWidth: 1280,
    innerHeight: 720,
    addEventListener: () => {{}},
    removeEventListener: () => {{}},
    setTimeout,
    clearTimeout,
}};
win.window = win;
const ctx = vm.createContext({{
    window: win,
    document: {{ body: {{ classList: {{ contains: () => false }}, getAttribute: () => '' }} }},
    localStorage: win.localStorage,
    console,
    Math,
    Number,
    JSON,
    Object,
    Array,
    Date,
    setTimeout,
    clearTimeout,
}});
const mod = runMigratedPartInContext('frontend/app-shell/src/chat-host/bootstrap-state-and-geometry.ts', ctx);
const I = mod.initBootstrapStateAndGeometry();
I.clampCompactSurfacePosition = (left, top) => ({{ left, top }});
const measured = height => ({{ height, heightMeasured: true }});
// A placeholder height before the composer mounts must not lock the legacy bottom.
assert.equal(I.loadCompactSurfacePosition({{ height: 64 }}).top, 250);
assert.equal(I.loadCompactSurfacePosition(measured(110)).top, 250);
// A legacy record keeps the bottom from its first measured restore while the composer grows.
assert.equal(I.loadCompactSurfacePosition(measured(198)).top, 162);
assert.equal(I.loadCompactSurfacePosition(measured(110)).top, 250);
position.height = 110;
// New-format records also ignore placeholder heights.
assert.equal(I.loadCompactSurfacePosition({{ height: 64 }}).top, 250);
assert.equal(I.loadCompactSurfacePosition(measured(150)).top, 210);
"""
    result = run_node_script(
        node_path, script, cwd=Path(__file__).resolve().parents[2],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


def test_yui_guide_fixed_compact_chat_uses_400_width_and_left_middle_lower_position():
    styles = STATIC_INDEX_CSS_PATH.read_text(encoding="utf-8")

    fixed_block = css_block(
        styles,
        'body.yui-guide-compact-chat-fixed.subtitle-web-host:not(.neko-electron-runtime) #react-chat-window-shell[data-chat-surface-mode="compact"]:not(.is-minimized):not(.is-collapsing):not(.is-expanding) {',
        'body.yui-guide-compact-chat-fixed.subtitle-web-host:not(.neko-electron-runtime) > .compact-chat-choice-anchor[data-chat-surface-mode="compact"] {',
    )
    choice_anchor_block = css_block(
        styles,
        'body.yui-guide-compact-chat-fixed.subtitle-web-host:not(.neko-electron-runtime) > .compact-chat-choice-anchor[data-chat-surface-mode="compact"] {',
        '/* Agent HUD 空状态折叠按钮样式 */',
    )

    assert "body.yui-guide-compact-chat-fixed.subtitle-web-host:not(.electron-chat-window)" not in styles
    assert "left: clamp(24px, 6vw, 72px) !important;" in fixed_block
    assert "--guide-compact-surface-top: max(24px, calc(min(62vh + 58px, 100vh - 24px) - var(--compact-surface-height, 58px)));" in styles
    assert "top: auto !important;" in fixed_block
    assert "width: min(400px, calc(100vw - 32px)) !important;" in fixed_block
    assert "bottom: calc(100% - var(--guide-compact-surface-top) - var(--compact-surface-height, 58px)) !important;" in fixed_block
    assert "left: calc(clamp(24px, 6vw, 72px) + 200px);" in choice_anchor_block
    assert "top: calc(var(--guide-compact-surface-top) + var(--compact-surface-height, 58px) + 16px);" in choice_anchor_block
    assert "bottom: calc(100vh - var(--guide-compact-surface-top) + 16px);" in choice_anchor_block


def test_compact_tool_hangers_live_outside_the_glass_and_report_through_their_hit_regions():
    styles = read_chat_styles()
    app_source = REACT_CHAT_APP_PATH.read_text(encoding="utf-8")
    growth_source = (COMPACT_SOURCE_DIR / "layout" / "useCompactGeometryAndGrowth.ts").read_text(encoding="utf-8")
    hangers_source = (COMPACT_SOURCE_DIR / "toolbar" / "CompactToolHangers.tsx").read_text(encoding="utf-8")
    geometry_source = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    # 按钮挂在聊天条外面：跟着条走的绝对定位，不是挂在视口上的浮层，也不把玻璃撑高
    hang_block = css_block(styles, "\n.compact-tool-hang {", "\n}")
    assert "position: absolute;" in hang_block
    assert "position: fixed;" not in hang_block
    frame_block = css_block(styles, "\n.compact-chat-surface-frame {", "\n}")
    assert "height: var(--compact-frame-h);" in frame_block
    assert "--compact-drawer-h" not in styles
    assert "--compact-drawer-h" not in app_source
    assert "--compact-drawer-h" not in (COMPACT_SOURCE_DIR / "toolbar" / "useCompactToolPlacement.ts").read_text(encoding="utf-8")

    # 外面那两个框（一串圆钮、候选面板）只用来撑桌面窗口的大小，用 group 不用 item：
    # 壳给触屏画输入区域时会把带 item 的元素整块算进去，圆钮之间的空隙就点不穿了
    for group in ("toolHangers", "toolTray"):
        assert f'data-compact-geometry-group="{group}"' in hangers_source
    assert "data-compact-geometry-item=" not in hangers_source
    assert "data-compact-geometry-hit-scope" in hangers_source
    # 宿主得认 group，不然这两块报不上去，桌面窗口不长大，按钮被裁在窗口外面
    assert re.search(
        r"getAttribute\('data-compact-geometry-item'\)\s*\|\| element\.getAttribute\('data-compact-geometry-group'\)",
        geometry_source,
    )
    # 能点的是里面一颗颗圆钮、末尾的小加号、整块候选面板
    for region in ("`input:tool:${id}`", "input:tool-arrange", "input:tool-tray"):
        assert region in hangers_source
    # 开合、换了手上的道具都要让宿主重新量一遍；加减一颗、换位置由挂件自己报
    geometry_effect = growth_source.split(
        "window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-change'));", 1
    )[1].split("]);", 1)[0]
    for dependency in ("compactToolDrawerOpen", "activeAvatarToolId", "effectiveCompactChatState"):
        assert dependency in geometry_effect
    # 宿主只在收到 refresh 时重新采集；change 是它采完往外发的
    assert "new CustomEvent('neko:compact-interaction-geometry-refresh')" in hangers_source
    assert "neko:compact-interaction-geometry-change" not in hangers_source

    # 左边收成小球、右边圆钮都在玻璃里，按 --compact-down 跟着玻璃往下长的那一截走
    ball_block = css_block(styles, ".compact-chat-minimize-ball {", "\n}")
    assert "position: absolute;" in ball_block
    assert "bottom: calc(var(--compact-down) + 4px - var(--nk-stroke));" in ball_block
    plus_block = css_block(styles, ".compact-input-tool-plus {", "\n}")
    assert "position: absolute;" in plus_block
    assert "bottom: calc(var(--compact-down) + 27px - 16px - var(--nk-stroke));" in plus_block
    # 轮盘、抽屉那两套都没了
    for gone in (
        ".compact-input-tool-fan",
        "--compact-tool-wheel-",
        ".compact-input-tool-wheel-charge",
        "data-compact-tool-wheel-slot",
        ".compact-input-tool-slot",
        ".compact-input-tool-tooltip",
        ".compact-input-tool-drawer-page",
    ):
        assert gone not in styles


def test_compact_tool_hangers_let_clicks_through_the_gaps_and_never_animate_per_frame():
    styles = read_chat_styles()
    hangers_source = (COMPACT_SOURCE_DIR / "toolbar" / "CompactToolHangers.tsx").read_text(encoding="utf-8")

    # 首页宿主给上报区域里的所有元素写了 pointer-events: auto：这里得用 !important 压回去，只放开圆钮
    off_rule = styles.split(".compact-tool-hang .compact-tool-hangers *,", 1)[1].split("}", 1)[0]
    assert "pointer-events: none !important;" in off_rule
    on_rule = styles.split(
        '.compact-tool-hang:is([data-hang-phase="opening"], [data-hang-phase="open"]) .compact-tool-hangers .compact-tool-orb,', 1
    )[1].split("}", 1)[0]
    assert "pointer-events: auto !important;" in on_rule
    # 晃动是有限次的样式动画，没有常驻、没有逐帧循环
    block = styles[styles.index("/* ---------- 挂在条外面的按钮"):]
    block = block[:block.index("\n/* ---------- ", 10)]
    assert "infinite" not in block
    assert "requestAnimationFrame(" not in hangers_source.replace("window.requestAnimationFrame(notify)", "")
    assert "setInterval(" not in hangers_source


def test_guide_drawer_requests_use_explicit_open_state_across_host_and_react():
    host_source = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    drawer_source = (COMPACT_SOURCE_DIR / "toolbar" / "useCompactToolDrawer.ts").read_text(encoding="utf-8")
    schema_source = REACT_CHAT_MESSAGE_SCHEMA_PATH.read_text(encoding="utf-8")

    for source in (host_source, drawer_source, schema_source):
        assert "compactToolDrawerOpenRequest" in source
        assert "compactToolWheelRotateRequest" not in source
        assert "compactToolWheelIndexRequest" not in source
    assert "rotateCompactInputToolWheelSteps" not in drawer_source

    # Check artifacts after source and skip when absent instead of failing:
    # static/react/neko-chat/ is gitignored Vite output, present only after local builds
    # or packaging. Stale artifacts can also falsely pass by containing the symbol.
    # build-desktop rebuilds and validates artifacts every time; enforce artifact checks there.
    if not REACT_CHAT_IIFE_PATH.is_file():
        pytest.skip("react chat bundle not built (static/react/ is a gitignored vite output)")
    bundle_source = REACT_CHAT_IIFE_PATH.read_text(encoding="utf-8")
    assert "compactToolDrawerOpenRequest" in bundle_source
    assert "compactToolFanOpenRequest" in bundle_source
    assert "compactToolWheelRotateRequest" not in bundle_source
    assert "compactToolWheelIndexRequest" not in bundle_source


def test_compact_history_open_request_drives_export_panel():
    host_source = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    app_source = REACT_CHAT_APP_PATH.read_text(encoding="utf-8")
    history_source = (COMPACT_SOURCE_DIR / "history" / "useCompactHistory.ts").read_text(encoding="utf-8")
    schema_source = REACT_CHAT_MESSAGE_SCHEMA_PATH.read_text(encoding="utf-8")

    assert re.search(r"compactHistoryOpenRequest: state\.viewProps\??\.compactHistoryOpenRequest \|\| null", host_source)
    assert "setTutorialChatRequest('compactHistoryOpenRequest'" in host_source
    assert "compactChatState: open === true ? 'history' : 'idle'" not in host_source
    assert "setCompactHistoryOpen: setCompactHistoryOpen" in host_source

    assert "compactHistoryOpenRequest = null" in app_source
    assert "const lastCompactHistoryOpenRequestIdRef = useRef('');" in history_source
    assert "const request = compactHistoryOpenRequest;" in history_source
    assert "lastCompactHistoryOpenRequestIdRef.current = request.id;" in history_source
    assert "openCompactExportHistory();" in history_source
    assert "closeCompactExportHistory();" in history_source
    assert history_source.count("const lastCompactHistoryOpenRequestIdRef = useRef('');") == 1
    assert history_source.count("const request = compactHistoryOpenRequest;") == 1

    assert "const compactHistoryOpenRequestSchema = z.object({" in schema_source
    assert "compactHistoryOpenRequest: compactHistoryOpenRequestSchema.optional()" in schema_source


def test_compact_choice_hit_contract_uses_real_options_only():
    styles = read_chat_styles()
    host_styles = STATIC_INDEX_CSS_PATH.read_text(encoding="utf-8")
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    choice_selector = 'body > .compact-chat-choice-anchor[data-chat-surface-mode="compact"] {'
    slot_selector = (
        'body > .compact-chat-choice-anchor[data-chat-surface-mode="compact"] .composer-galgame-slot,\n'
        'body > .compact-chat-choice-anchor[data-chat-surface-mode="compact"] .composer-galgame-options {'
    )
    option_selector = (
        'body > .compact-chat-choice-anchor[data-chat-surface-mode="compact"] .composer-galgame-option {'
    )
    choice_block = css_block(styles, choice_selector, 'body > .compact-chat-choice-anchor[data-chat-surface-mode="compact"]::-webkit-scrollbar')
    host_choice_block = css_block(host_styles, choice_selector, 'body > .compact-chat-choice-anchor[data-chat-surface-mode="compact"]::-webkit-scrollbar')
    slot_block = css_block(styles, slot_selector, option_selector)
    host_slot_block = css_block(host_styles, slot_selector, option_selector)
    option_block = css_block(styles, option_selector, 'body > .compact-chat-choice-anchor[data-chat-surface-mode="compact"] .composer-galgame-options')
    host_option_block = css_block(host_styles, option_selector, 'body > .compact-chat-choice-anchor[data-chat-surface-mode="compact"][data-choice-layer-open="false"]')
    geometry_block = script.split("function getCompactGeometryElementRect(element)", 1)[1].split(
        "function getCompactHistoryScrollbarRect(element, parentRect)",
        1,
    )[0]

    assert "pointer-events: none;" in choice_block
    assert "pointer-events: none;" in host_choice_block
    assert "pointer-events: none;" in slot_block
    assert "pointer-events: none;" in host_slot_block
    assert "pointer-events: auto;" in option_block
    assert "pointer-events: auto;" in host_option_block
    assert "if (item === 'choice')" in geometry_block
    assert "querySelectorAll('.composer-galgame-option')" in geometry_block
    assert "var ownRect = normalizeCompactDomRect(element.getBoundingClientRect());" in geometry_block
    assert geometry_block.index("if (item === 'choice')") < geometry_block.index("var ownRect = normalizeCompactDomRect")


def test_desktop_compact_choice_placement_uses_surface_anchor_without_frame_polling():
    placement_effect = (COMPACT_SOURCE_DIR / "layout" / "useCompactChoicePlacement.ts").read_text(encoding="utf-8")
    styles = read_chat_styles()
    host_styles = STATIC_INDEX_CSS_PATH.read_text(encoding="utf-8")

    assert "if (!compactChoiceLayerOpen) return;" in placement_effect
    assert "const shellNode = compactInputShellRef.current;" in placement_effect
    assert "const nextShellNode = compactInputShellRef.current;" in placement_effect
    assert "appShellRef.current" not in placement_effect
    listener_args = "'neko:desktop-compact-layout-change', handleDesktopCompactLayoutChange, true"
    assert f"window.addEventListener({listener_args});" in placement_effect
    assert f"window.removeEventListener({listener_args});" in placement_effect
    assert "schedulePlacementUpdateWithDesktopLayout(layout);" in placement_effect
    assert "requestAnimationFrame(trackPlacement)" not in placement_effect
    assert "const trackPlacement = () =>" not in placement_effect

    above_choice = styles.split(
        'body > .compact-chat-choice-anchor[data-chat-surface-mode="compact"][data-compact-choice-placement="above"]',
        1,
    )[1].split(
        'body > .compact-chat-choice-anchor[data-chat-surface-mode="compact"][data-compact-choice-placement="below"]',
        1,
    )[0]
    assert "--compact-visit-layer-reserved-block-size" in above_choice
    choice_base = styles.split(
        'body > .compact-chat-choice-anchor[data-chat-surface-mode="compact"]',
        1,
    )[1].split(
        'body > .compact-chat-choice-anchor[data-chat-surface-mode="compact"]::-webkit-scrollbar',
        1,
    )[0]
    assert "--compact-choice-available-block-size" in choice_base
    desktop_selector = 'body.electron-chat-window.subtitle-web-host > .compact-chat-choice-anchor[data-chat-surface-mode="compact"] {'
    assert "var(--compact-choice-available-block-size, 240px)" in css_block(
        styles,
        desktop_selector,
        "/* 串门工具条使用独立 Portal",
    )
    visit_anchor = css_block(
        styles,
        'body > .compact-chat-visit-anchor[data-chat-surface-mode="compact"] {',
        ".composer-visit-bar",
    )
    assert "top: max(" in visit_anchor
    assert "--compact-visit-layer-reserved-block-size" in visit_anchor
    assert "bottom: auto;" in visit_anchor
    assert "var(--compact-choice-available-block-size, 240px)" in css_block(
        host_styles,
        desktop_selector,
        'body.subtitle-web-host #react-chat-window-shell[data-chat-surface-mode="compact"]',
    )
    assert "const requiredAbove = layerHeight + gap + visitReserve;" in placement_effect
    assert "availableAbove - gap - visitReserve" in placement_effect


def test_compact_visit_geometry_separates_visual_container_from_button_hits():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    collector = script.split("function collectCompactVisitGeometryItems(element)", 1)[1].split(
        "function collectCompactCompositeGeometryItems(element, kind)",
        1,
    )[0]
    surface = script.split("function collectCompactSurfaceGeometryItems()", 1)[1].split(
        "function getCompactInteractionGeometrySnapshot()",
        1,
    )[0]

    assert "var visualRect = normalizeCompactDomRect(element.getBoundingClientRect());" in collector
    visual = collector.split("id: 'visit:visual'", 1)[1].split("interactive: false", 1)[0]
    assert "visualRect: visualRect" in visual
    assert "hitRect: null" in visual and "nativeRect: null" in visual
    assert "querySelectorAll('.composer-visit-bar-action')" in collector
    action = collector.split("id: child.getAttribute('data-visit-bar-action')", 1)[1].split(
        "interactive: true",
        1,
    )[0]
    assert "hitRect: rect" in action and "nativeRect: rect" in action
    assert "if (compactGeometryItem === 'visit')" in surface
    assert "collectCompactVisitGeometryItems(element)" in surface


def test_desktop_compact_history_hit_regions_are_clipped_to_visible_parent():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    assert "function intersectCompactRects(a, b)" in script

    composite_block = script.split("function collectCompactCompositeGeometryItems(element, kind)", 1)[1].split(
        "function collectCompactSurfaceGeometryItems()",
        1,
    )[0]

    assert "var clippedRect = kind === 'musicPlayer'" in composite_block
    assert "? rect" in composite_block
    assert ": (parentRect ? intersectCompactRects(rect, parentRect) : rect);" in composite_block
    assert "if (!clippedRect) return null;" in composite_block
    assert "visualRect: clippedRect" in composite_block
    assert "hitRect: clippedRect" in composite_block
    assert "nativeRect: clippedRect" in composite_block
    assert "id: 'history:scrollbar'" in composite_block
    parent_native_block = composite_block.split("id: kind + ':native'", 1)[1].split("interactive: false", 1)[0]
    assert "hitRect: null" in parent_native_block
    assert "nativeRect: parentRect" in parent_native_block
    scrollbar_block = composite_block.split("id: 'history:scrollbar'", 1)[1].split("hitRegionKind: 'scrollbar'", 1)[0]
    assert "nativeRect: scrollbarRect" in scrollbar_block


def test_compact_geometry_snapshot_separates_base_surface_from_extra_islands():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    assert "function isCompactSurfaceBaseAnchorKind(kind)" in script
    assert "return kind === 'surfaceShell' || kind === 'capsule' || kind === 'input';" in script
    assert "function isCompactSurfaceBaseHitKind(kind)" in script
    assert "return kind === 'inputControl';" in script
    assert "function getCompactSurfaceGeometryRole(kind)" in script
    assert "if (kind === 'dragHandle') return 'baseHit';" not in script
    assert "if (isCompactSurfaceBaseHitKind(kind)) return 'baseHit';" in script
    assert "return 'extraIsland';" in script
    assert "item.geometryRole = getCompactSurfaceGeometryRole(item.kind);" in script

    snapshot_block = script.split("function getCompactInteractionGeometrySnapshot()", 1)[1].split(
        "function syncCompactInteractionGeometry()",
        1,
    )[0]

    assert "var baseSurfaceItems = surfaceItems.filter(function (item) {" in snapshot_block
    assert "return item && item.geometryRole === 'baseAnchor';" in snapshot_block
    assert "var extraIslandItems = surfaceItems.filter(function (item) {" in snapshot_block
    assert "return item && item.geometryRole === 'extraIsland';" in snapshot_block
    assert "var baseSurfaceNativeItems = surfaceItems.filter(function (item) {" in snapshot_block
    assert "item.geometryRole === 'baseAnchor' || item.geometryRole === 'baseHit'" in snapshot_block
    assert "function getCompactGeometryItemBoundsRects(item)" in script
    assert "if (item.visualRect) rects.push(item.visualRect);" in script
    assert "if (item.nativeRect) rects.push(item.nativeRect);" in script
    assert "var surfaceRects = surfaceItems.reduce(function (rects, item) {" in snapshot_block
    assert "var baseSurfaceRects = baseSurfaceItems.reduce(function (rects, item) {" in snapshot_block
    assert "return rects.concat(getCompactGeometryItemBoundsRects(item));" in snapshot_block
    assert "baseSurfaceItems: baseSurfaceItems" in snapshot_block
    assert "baseSurfaceRect: unionCompactRects(baseSurfaceRects)" in snapshot_block
    assert "baseSurfaceNativeRects: baseSurfaceNativeItems.map(function (item) { return item.nativeRect; }).filter(Boolean)" in snapshot_block
    assert "baseSurfaceHitRects:" in snapshot_block
    assert "extraIslandItems: extraIslandItems" in snapshot_block
    assert "extraIslandNativeRects:" in snapshot_block
    assert "extraIslandHitRects:" in snapshot_block


def test_externalized_chat_input_spotlight_uses_pc_overlay_rounded_rect_radius():
    script = read_js_parts(Path(__file__).resolve().parents[2] / "static" / "app" / "app-interpage")

    rect_block = script.split("function updateYuiGuideChatSpotlight(", 1)[1].split(
        "function applyYuiGuideChatSpotlight",
        1,
    )[0]

    assert (
        "const radius = kind === 'window' ? 26 : Math.min(34, Math.max(18, "
        "Math.round((sourceRect.height + padding * 2) / 2)));"
    ) in rect_block


def test_externalized_chat_input_spotlight_uses_global_overlay_only():
    script = read_js_parts(Path(__file__).resolve().parents[2] / "static" / "app" / "app-interpage")

    update_block = script.split("function updateYuiGuideChatSpotlight(", 1)[1].split(
        "function applyYuiGuideChatSpotlight(",
        1,
    )[0]

    assert "const pcOverlayAvailable = rt.isYuiGuidePcOverlayAvailable();" in update_block
    assert "if (pcOverlayAvailable) {" in update_block
    assert "const pcWindowMetrics = pcOverlayAvailable && typeof rt.getYuiGuideWindowMetrics === 'function'" in update_block
    assert "getYuiGuideChatSpotlightSourceRect(kind, rt.yuiGuideChatSpotlightVariant, rect, pcWindowMetrics)" in update_block
    assert "metrics.waylandWorkAreaCarrier === true" in script
    assert "metrics.niriWaylandRuntime !== true" in script
    assert "const sourceRect = sourceRectInfo ? sourceRectInfo.rect : rect;" in update_block
    assert "const bounds = spotlightBounds(sourceRect, padding);" in update_block
    assert "rt.toYuiGuideScreenRect(bounds, kind, rt.yuiGuideChatSpotlightVariant, pcWindowMetrics)" in update_block
    assert "kind !== 'input' && isYuiGuidePcOverlayAvailable()" not in update_block
    assert "hideYuiGuideChatSpotlightElement" not in script
    assert "hideYuiGuideChatSpotlightElements" not in script
    assert "is-plain-capsule" not in update_block
    assert "rt.getYuiGuideChatSpotlightElement(!pcOverlayAvailable)" in update_block
    assert "renderYuiGuideChatSpotlight(" not in update_block
    assert "function renderYuiGuideChatSpotlight" not in script


def test_yui_guide_state_messages_bypass_cross_channel_dedup_but_cursor_deltas_do_not():
    script = read_js_parts(Path(__file__).resolve().parents[2] / "static" / "app" / "app-interpage")

    bypass_block = script.split("function shouldBypassYuiGuideMessageDedup(", 1)[1].split(
        "function isMainUIHiddenByModelManager()",
        1,
    )[0]

    assert "message && message.bypassDedup === true" in bypass_block
    assert "action === 'yui_guide_set_chat_spotlight'" in bypass_block
    assert "action === 'yui_guide_set_chat_cursor'" in bypass_block
    assert "action === 'yui_guide_drag_chat_cursor'" not in bypass_block
    assert "action === 'yui_guide_arc_chat_cursor'" not in bypass_block
    assert "action === 'yui_guide_set_compact_history_open'" in bypass_block
    assert "action === 'yui_guide_set_compact_chat_fixed_layout'" in bypass_block
    assert "action === 'yui_guide_set_compact_tool_drawer_open'" in bypass_block
    assert "action === 'yui_guide_set_compact_tool_fan_open'" in bypass_block
    assert "tool_wheel" not in bypass_block
    assert "action === 'yui_guide_set_chat_buttons_disabled'" in bypass_block
    assert "!rt.shouldBypassYuiGuideMessageDedup(message.action, message)" in script
    assert "!rt.shouldBypassYuiGuideMessageDedup(event.data.action, event.data)" in script
    assert "case 'yui_guide_set_chat_cursor':" in script
    assert "case 'yui_guide_drag_chat_cursor':" in script
    assert "case 'yui_guide_arc_chat_cursor':" not in script
    assert "relayYuiGuideChatCommand(Object.assign({}, event.data," in script
    assert "neko:tutorial-overlay-relay" in script
    assert "__nekoTutorialOverlayRelay" in script


def test_yui_guide_external_compact_history_open_is_bridged_to_react_host():
    react_host = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    interpage = read_js_parts(Path(__file__).resolve().parents[2] / "static" / "app" / "app-interpage")

    assert "function setCompactHistoryOpen(open, reason)" in react_host
    assert "compactHistoryOpenRequest" in react_host
    assert "setCompactHistoryOpen: setCompactHistoryOpen" in react_host
    assert "case 'yui_guide_set_compact_history_open'" in interpage
    assert "function applyYuiGuideCompactHistoryOpen(" in interpage
    assert "host.setCompactHistoryOpen(open === true, reason || 'external-yui-guide');" in interpage


def test_yui_guide_compact_chat_fixed_layout_is_bridged_to_standalone_chat_body():
    interpage = APP_INTERPAGE_PATH.read_text(encoding="utf-8")

    relayed_block = interpage.split("function handleYuiGuideRelayedMessage(", 1)[1].split(
        "function ensureYuiGuideStandaloneInteractionShield",
        1,
    )[0]
    broadcast_block = interpage.split("rt.handleNekoBroadcastMessage = async function (event", 1)[1].split(
        "console.log('[BroadcastChannel] 初始化失败",
        1,
    )[0]
    scoped_block = interpage.split("function isYuiGuideLifecycleScopedAction(", 1)[1].split(
        "function resetYuiGuidePcOverlayRunForRetry()",
        1,
    )[0]
    cleanup_block = interpage.split("function clearYuiGuidePcOverlayBridgeState(", 1)[1].split(
        "function cleanupAppInterpageTransientResources()",
        1,
    )[0]

    assert "function applyYuiGuideCompactChatFixedLayout(" in interpage
    assert "document.body.classList.toggle('yui-guide-compact-chat-fixed', fixed === true);" in interpage
    assert "case 'yui_guide_set_compact_chat_fixed_layout':" in relayed_block
    assert "rt.applyYuiGuideCompactChatFixedLayout(message.fixed === true);" in relayed_block
    assert "case 'yui_guide_set_compact_chat_fixed_layout':" in broadcast_block
    assert "applyYuiGuideCompactChatFixedLayout(event.data.fixed === true);" in broadcast_block
    assert "case 'yui_guide_set_compact_chat_fixed_layout':" in scoped_block
    # prepare captures this tutorial's capsule restoration snapshot and must reject late old-run messages too.
    assert "case 'yui_guide_prepare_compact_chat':" in scoped_block
    assert "rt.applyYuiGuideCompactChatFixedLayout(false);" in cleanup_block


def test_interpage_defers_broadcast_binding_until_all_parts_are_loaded():
    root = Path(__file__).resolve().parents[2] / "static" / "app" / "app-interpage"
    relay_part = read_path_or_parts(root / "guide-message-relay.js")
    final_part = read_path_or_parts(root / "listeners-and-api.js")

    assert "rt.handleNekoBroadcastMessage = async function (event" in relay_part
    assert "rt.nekoBroadcastChannel.onmessage =" not in relay_part
    assert "rt.nekoBroadcastChannel.onmessage = rt.handleNekoBroadcastMessage;" in final_part


def test_interpage_defers_tutorial_relay_listeners_until_all_parts_are_loaded():
    root = Path(__file__).resolve().parents[2] / "static" / "app" / "app-interpage"
    bridge_part = read_path_or_parts(root / "cross-window-broadcast-and-bridge.js")
    final_part = read_path_or_parts(root / "listeners-and-api.js")

    assert "rt.handleYuiGuideRelayedCustomEvent = handleYuiGuideRelayedCustomEvent;" in bridge_part
    assert "rt.handleYuiGuideRelayedWindowMessage = handleYuiGuideRelayedWindowMessage;" in bridge_part
    assert "addEventListener(window, 'neko:tutorial-overlay-relay'" not in bridge_part
    assert "rt.handleYuiGuideRelayedCustomEvent" in final_part
    assert "rt.handleYuiGuideRelayedWindowMessage" in final_part


def test_new_user_icebreaker_choice_prompt_dispatches_host_event():
    react_host = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    choice_block = react_host.split("function handleChoiceSelect(option, source)", 1)[1].split(
        "function handleCompactChatStateChange",
        1,
    )[0]

    assert "source === 'new_user_icebreaker'" in choice_block
    before_icebreaker_block = choice_block.split("if (source === 'new_user_icebreaker')", 1)[0]
    assert "isHomeTutorialInteractionLocked()" not in before_icebreaker_block
    consume_block = react_host.split("function consumeIcebreakerPrompt(", 1)[1].split(
        "function handleComposerSubmit(", 1
    )[0]
    # Ordinary prompts clear. Seat and story prompts keep ownership while
    # the next line is pending, without leaving any clickable options.
    assert "if (prompt.seatStage !== 'question' && !prompt.story) return null;" in consume_block
    assert "prompt.story ? { story: prompt.story } : {}" in consume_block
    assert "source: 'new_user_icebreaker'" in consume_block
    assert "sessionId: prompt.sessionId" in consume_block
    assert "seatStage: 'waiting', options: []" in consume_block
    assert (
        choice_block.index("if (!prompt || prompt.source !== 'new_user_icebreaker') return;")
        < choice_block.index("const dismiss = option.choice === 'dismiss';")
        < choice_block.index("option.sessionId !== undefined && option.sessionId !== prompt.sessionId")
        < choice_block.index("option.storyNode !== undefined && option.storyNode !== prompt.story.node")
        < choice_block.index("if (!dismiss && prompt.seatStage === 'waiting') return;")
        < choice_block.index("if (dismiss) releaseStory();")
        < choice_block.index("state.choicePrompt = dismiss ? null : consumeIcebreakerPrompt(prompt);")
        < choice_block.index("window.dispatchEvent(new CustomEvent('neko:icebreaker-choice-selected'")
    )
    assert "choice: option.choice" in choice_block
    assert "label: option.label || ''" in choice_block
    assert "window.dispatchEvent(new CustomEvent('neko:icebreaker-choice-selected'" in choice_block
    assert "dispatchHostEvent('icebreaker-choice-selected', detail);" in choice_block
    assert "prompt.story ? { storyNode: prompt.story.node } : {}" in choice_block
    assert "interpage.postIcebreakerChoiceSelected(detail);" in choice_block


def test_new_user_icebreaker_prompt_is_exposed_by_react_host():
    react_host = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    start = react_host.index("function setNewUserIcebreakerPrompt(")
    prompt_block = react_host[start:react_host.index("function setChoicePrompt(", start)]

    assert "payload.gameType === 'new_user_icebreaker' ? payload.seatStage : undefined" in prompt_block
    assert "var waiting = seatStage === 'waiting' && Array.isArray(payload.options) && !rawOptions.length;" in prompt_block
    assert "if (!rawOptions.length && !waiting) return;" in prompt_block
    assert "if (!cleanedOptions.length && !waiting)" in prompt_block
    assert "waiting || seatStage === 'question' ? { seatStage } : {}" in prompt_block
    assert "!acceptStory(payload, sessionId, waiting)" in prompt_block
    assert "story ? { storyNode: story.node } : {}" in prompt_block
    assert "day: story.day, node: story.node, mode: story.mode, line: story.line" in prompt_block
    assert "story.ending !== undefined ? { ending: story.ending } : {}" in prompt_block
    assert "if (!waiting || story.ending) forgetIcebreakerDraft();" in prompt_block
    # The pet may reject a standalone chat submission during a switch. Recover
    # only the matching draft before dropping its pending request.
    assert (
        prompt_block.index("seatStage === 'question' && current?.sessionId === sessionId && !current.story")
        < prompt_block.index("current.seatStage === 'waiting' && icebreakerRequestId && payload.retryRequestId === icebreakerRequestId")
        < prompt_block.index("!state.rollbackDraft")
        < prompt_block.index("rollbackLastDraft(icebreakerRequestId);")
        < prompt_block.rindex("forgetIcebreakerDraft();")
    )

    assert "source: 'new_user_icebreaker'" in prompt_block
    assert "gameType: String(payload.gameType || 'new_user_icebreaker')" in prompt_block
    assert "invalidatePendingGalgameRequest();" in prompt_block
    assert "function setChoicePrompt(payload)" in react_host
    assert "setChoicePrompt: setChoicePrompt" in react_host
    assert "setNewUserIcebreakerPrompt: setNewUserIcebreakerPrompt" in react_host
    # Reveal delay hides visuals only: put prompt in state immediately to bind input routing;
    # record revealAt from revealDelayMs and let a timer reveal buttons later.
    assert "var revealDelayMs = Number(payload.revealDelayMs) || 0;" in prompt_block
    assert "revealAt: revealDelayMs > 0 ? Date.now() + revealDelayMs : 0" in prompt_block
    assert prompt_block.index("state.choicePrompt = {") < prompt_block.index("scheduleChoicePromptReveal();")


def test_icebreaker_choice_prompt_reveal_delay_hides_buttons_not_state():
    # Hide only buttons during reveal delay, never state.choicePrompt, or free text in the gap bypasses
    # icebreaker free-text routing and reaches ordinary chat.
    react_host = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    # Rendering uses getRevealedChoicePrompt, returning null before reveal to hide buttons; input routing still
    # reads state.choicePrompt directly, classifying gap-time typing as icebreaker free text.
    assert "function getRevealedChoicePrompt()" in react_host
    assert "choicePrompt: getRevealedChoicePrompt()," in react_host
    reveal_block = react_host.split("function getRevealedChoicePrompt()", 1)[1].split(
        "function setNewUserIcebreakerPrompt",
        1,
    )[0]
    # An empty waiting prompt stays hidden unless it is the closing line
    # of the same answered question. Closing lines have no further choices.
    assert "if (!prompt || (prompt.seatStage === 'waiting' && !prompt.story?.ending)) return null;" in reveal_block
    ending_block = react_host.split("function acceptStory(", 1)[1].split("function consumeIcebreakerPrompt(", 1)[0]
    assert "if (current?.story?.ending) return false;" in ending_block
    assert "return waiting && current?.seatStage === 'waiting' && current.story?.node === story.node" in ending_block
    assert "story.mode === 'open' && !!story.line.trim()" in ending_block
    assert "if (prompt.revealAt && Date.now() < prompt.revealAt) return null;" in reveal_block

    submit_block = react_host.split("function handleComposerSubmit(payload)", 1)[1].split(
        "function prepareCompactHistoryDropSubmit",
        1,
    )[0]
    assert "if (state.choicePrompt && state.choicePrompt.source === 'new_user_icebreaker')" in submit_block
    waiting_block = submit_block.split("if (prompt.seatStage === 'waiting') {", 1)[1].split("}", 1)[0]
    assert waiting_block.index("rollbackLastDraft(detail.requestId)") < waiting_block.index("return false;")
    assert "prompt.story ? { storyNode: prompt.story.node } : {}" in submit_block
    assert "if (prompt.story || prompt.seatStage === 'question') icebreakerRequestId = detail.requestId;" in submit_block
    assert "interpage.postIcebreakerFreeTextSubmitted(icebreakerDetail);" in submit_block
    ending_submit = submit_block.split("if (payload?.storyEnding === true) {", 1)[1].split("}", 1)[0]
    assert "prompt?.story?.ending && payload.sessionId === prompt.sessionId" in ending_submit
    assert "payload.storyNode === prompt.story.node) dismissStory();" in ending_submit
    assert ending_submit.index("dismissStory();") < ending_submit.index("return false;")

    clear_block = react_host.split("function clearIcebreakerChoicePrompt(sessionId, options)", 1)[1].split(
        "function dismissChoicePromptIfMatches(", 1
    )[0]
    assert (
        clear_block.index("if (options?.retryRequestId)")
        < clear_block.index("sessionId !== prompt.sessionId || prompt.seatStage !== 'waiting'")
        < clear_block.index("icebreakerRequestId !== options.retryRequestId) return false;")
        < clear_block.index("if (!state.rollbackDraft && visibleStorySurface()) rollbackLastDraft(icebreakerRequestId);")
        < clear_block.index("releaseStory();")
    )

    # Reveal only if the same prompt remains active, avoiding expired choices after replacement/clearing during the delay.
    schedule_block = react_host.split("function scheduleChoicePromptReveal()", 1)[1].split(
        "function getRevealedChoicePrompt",
        1,
    )[0]
    assert "if (state.choicePrompt === prompt)" in schedule_block

    # Galgame choice fetching yields while icebreaker prompts are active, including staged but unrevealed ones,
    # or turn-end injects galgame A/B/C into the slot before icebreaker choices reveal (Codex P2).
    galgame_fetch_block = react_host.split("function fetchGalgameOptionsForLatestTurn(options)", 1)[1].split(
        "function ",
        1,
    )[0]
    assert "if (state.choicePrompt && state.choicePrompt.source === 'new_user_icebreaker') return;" in galgame_fetch_block


def test_galgame_history_excludes_tutorial_guide_messages():
    react_host = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    history_block = react_host.split("function getRecentGalgameMessageHistory(options?: GalgameHandoff)", 1)[1].split(
        "function pickAcceptLanguage",
        1,
    )[0]

    assert "if (isYuiGuideChatMessage(m)) continue;" in history_block
    assert "if (!m) continue;" in history_block
    assert history_block.index("if (!m) continue;") < history_block.index("if (isYuiGuideChatMessage(m)) continue;")


def test_galgame_history_excludes_new_user_icebreaker_messages():
    react_host = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    history_block = react_host.split("function getRecentGalgameMessageHistory(options?: GalgameHandoff)", 1)[1].split(
        "function pickAcceptLanguage",
        1,
    )[0]

    assert "function isNewUserIcebreakerChatMessage(message: HostMessage)" in react_host
    assert "if (isNewUserIcebreakerChatMessage(m))" in history_block
    assert "if (!collected.length) return [];" in history_block
    append_block = react_host.split("function appendMessage(message)", 1)[1].split(
        "function updateMessage",
        1,
    )[0]
    assert "normalized.role === 'user' || isNewUserIcebreakerChatMessage(normalized)" in append_block
    assert "invalidatePendingGalgameRequest();" in append_block


def test_completed_icebreaker_handoff_seeds_galgame_once():
    react_host = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    react_host_runtime = _normalize_contract_ts(
        read_js_parts(
            APP_REACT_CHAT_WINDOW_PATH.directory,
            encoding="utf-8",
            contract_view=False,
        )
    )

    history_source = "function isNewUserIcebreakerChatMessage(message: HostMessage)" + react_host_runtime.split(
        "function isNewUserIcebreakerChatMessage(message: HostMessage)",
        1,
    )[1].split("function pickAcceptLanguage", 1)[0]
    history_block = history_source.split("function getRecentGalgameMessageHistory(options?: GalgameHandoff)", 1)[1]
    assert "icebreakerHandoffMessageId" in history_block
    assert "String(m.id || '') === icebreakerHandoffMessageId" in history_block
    assert "m.role === 'assistant'" in history_block

    handoff_listener = react_host.split(
        "window.addEventListener('neko:icebreaker-galgame-handoff'",
        1,
    )[1].split("function isNewUserIcebreakerTurnEndEvent", 1)[0]
    assert "clearIcebreakerChoicePrompt(String(detail.sessionId));" in handoff_listener
    assert "waitForAssistantBubblesFlushed(4000)" in handoff_listener
    assert "rememberIcebreakerGalgameHandoff(messageId)" in handoff_listener
    assert "pendingIcebreakerGalgameHandoffMessageId !== messageId" in handoff_listener
    assert "fetchPendingIcebreakerGalgameHandoffOrLatest()" in handoff_listener
    append_block = react_host.split("function appendMessage(message)", 1)[1].split(
        "function updateMessage",
        1,
    )[0]
    assert "!isYuiGuideChatMessage(normalized)" in append_block
    assert "clearedIcebreakerHandoff" in append_block
    assert "|| clearedIcebreakerHandoff" in append_block
    clear_source_block = react_host.split("function clearChoicePromptBySource(source, reason)", 1)[1].split(
        "function clearIcebreakerChoicePrompt",
        1,
    )[0]
    assert "hasPendingHandoff" in clear_source_block
    assert "state.pendingIcebreakerGalgameHandoffMessageId = '';" in clear_source_block

    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("node is required to verify the completed icebreaker handoff history")

    repo_root = Path(__file__).resolve().parents[2]
    utils_path = json.dumps(str(repo_root / "static" / "app-part-test-utils.cjs"))
    probe = run_node_script(
        node_path,
        (
            f"const {{ resolveEsbuild }} = require({utils_path});\n"
            "let hasEsbuild = false;\n"
            "try { hasEsbuild = Boolean(resolveEsbuild()); } catch (_) {}\n"
            "const hasStrip = typeof require('node:module').stripTypeScriptTypes === 'function';\n"
            "process.exit(hasEsbuild || hasStrip ? 0 : 2);\n"
        ),
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode == 2:
        pytest.skip(
            "TypeScript transpilation requires either esbuild or Node.js >=22.13.0 (module.stripTypeScriptTypes)"
        )
    assert probe.returncode == 0, probe.stderr or probe.stdout

    script = f"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {{ runMigratedPartInContext, transpileTsSource }} = require({utils_path});
const context = vm.createContext({{}});
const helpers = runMigratedPartInContext('frontend/app-shell/src/chat-host/context.ts', context);
context.requireHostFields = helpers.requireHostFields;
vm.runInContext(transpileTsSource(`
var I = {{ GALGAME_HISTORY_LIMIT: 6, state: {{ messages: [] }} }};
function isYuiGuideChatMessage() {{ return false; }}
${{{json.dumps(history_source)}}}
`, 'message-bundle-actions-and-prompts.ts'), context);

const handoff = {{
    id: 'icebreaker-assistant-final',
    role: 'assistant',
    blocks: [{{ type: 'text', text: 'final handoff' }}],
    icebreaker: {{ source: 'new_user_icebreaker', handoff: true }}
}};
const ordinaryBefore = {{
    id: 'ordinary-before',
    role: 'assistant',
    blocks: [{{ type: 'text', text: 'old ordinary history' }}]
}};
const icebreakerBefore = {{
    id: 'icebreaker-user-before',
    role: 'user',
    blocks: [{{ type: 'text', text: 'old scripted history' }}]
}};
const ordinaryAfter = {{
    id: 'ordinary-after',
    role: 'user',
    blocks: [{{ type: 'text', text: 'newer turn' }}]
}};
context.I.state.messages = [ordinaryBefore, icebreakerBefore, handoff];
assert.equal(JSON.stringify(vm.runInContext('getRecentGalgameMessageHistory()', context)), '[]');
assert.equal(
    JSON.stringify(vm.runInContext("getRecentGalgameMessageHistory({{ icebreakerHandoffMessageId: 'wrong' }})", context)),
    '[]'
);
assert.equal(
    JSON.stringify(vm.runInContext("getRecentGalgameMessageHistory({{ icebreakerHandoffMessageId: 'icebreaker-assistant-final' }})", context)),
    '[{{"role":"assistant","text":"final handoff"}}]'
);
context.I.state.messages.push(ordinaryAfter);
assert.equal(
    JSON.stringify(vm.runInContext("getRecentGalgameMessageHistory({{ icebreakerHandoffMessageId: 'icebreaker-assistant-final' }})", context)),
    '[]'
);
"""
    result = run_node_script(
        node_path,
        script,
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_galgame_turn_end_listener_ignores_new_user_icebreaker():
    react_host = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    guard_block = react_host.split("function isNewUserIcebreakerTurnEndEvent(", 1)[1].split(
        "window.addEventListener('neko-assistant-turn-end'",
        1,
    )[0]
    listener_block = react_host.split(
        "window.addEventListener('neko-assistant-turn-end', function (event",
        1,
    )[1].split("\n        });", 1)[0]

    assert "detail.meta" in guard_block
    assert "meta.source === 'new_user_icebreaker'" in guard_block
    assert "meta.kind === 'new_user_icebreaker'" in guard_block
    assert "meta.event" in guard_block
    assert "source === 'new_user_icebreaker'" in guard_block
    assert "if (isNewUserIcebreakerTurnEndEvent(event)) return;" in listener_block


def test_galgame_option_template_follows_interface_language():
    react_host = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    language_tail = react_host.split("function pickAcceptLanguage()", 1)[1].split(
        "var GALGAME_FETCH_TIMEOUT_MS",
        1,
    )[0]
    language_block = "function pickAcceptLanguage()" + language_tail
    assert "getConversationLanguagePreference" not in language_block
    assert "window.getCurrentLocale" in language_block
    assert "window.i18next.language" in language_block
    assert "navigator.language" in language_block
    assert language_block.index("window.getCurrentLocale") < language_block.index(
        "window.i18next.language"
    )
    assert language_block.index("window.i18next.language") < language_block.index(
        "navigator.language"
    )

    fetch_block = react_host.split("function fetchGalgameOptionsForLatestTurn(options)", 1)[1].split(
        "I.handleGalgameModeToggle",
        1,
    )[0]
    assert "language: pickAcceptLanguage()" in fetch_block

    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("node is required to verify GalGame language selection")
    script = f"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const functionSource = {json.dumps(language_block)};

function resolve(windowValue, navigatorLanguage) {{
    const context = {{ window: windowValue }};
    if (navigatorLanguage !== undefined) {{
        context.navigator = {{ language: navigatorLanguage }};
    }}
    vm.createContext(context);
    vm.runInContext(functionSource, context);
    return vm.runInContext('pickAcceptLanguage()', context);
}}

assert.equal(resolve({{
    getConversationLanguagePreference: () => 'pt',
    getCurrentLocale: () => 'ja',
    i18next: {{ language: 'en' }}
}}, 'ko'), 'ja');
assert.equal(resolve({{
    getCurrentLocale: () => '',
    i18next: {{ language: 'en' }}
}}, 'ko'), 'en');
assert.equal(resolve({{ i18next: {{}} }}, 'ko'), 'ko');
assert.equal(resolve({{ i18next: {{}} }}, undefined), '');
"""
    result = run_node_script(
        node_path,
        script,
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_icebreaker_reset_clears_prompt_by_source_without_session_match():
    react_host = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    assert "function clearChoicePromptBySource(source, reason)" in react_host
    reset_block = react_host.split("function clearChoicePromptBySource(source, reason)", 1)[1].split(
        "function clearIcebreakerChoicePrompt",
        1,
    )[0]
    assert "if (normalizedSource !== 'new_user_icebreaker') return false;" in reset_block
    assert "state.choicePrompt.source === normalizedSource" in reset_block
    assert "hasPendingHandoff" in reset_block
    assert "state.pendingIcebreakerGalgameHandoffMessageId = '';" in reset_block
    assert "clearChoicePromptBySource:', normalizedSource, reason || ''" in reset_block
    assert "state.choicePrompt = null;" in reset_block
    assert "invalidatePendingGalgameRequest();" in reset_block

    listeners_block = react_host.split("function bindBridgeEvents()", 1)[1].split(
        "function init()",
        1,
    )[0]
    assert "window.addEventListener('neko:new-user-icebreaker-reset'" in listeners_block
    assert "clearChoicePromptBySource('new_user_icebreaker', 'new-user-icebreaker-reset')" in listeners_block


def test_externalized_tutorial_chat_ready_replays_input_lock():
    takeover = (Path(__file__).resolve().parents[2] / "static" / "tutorial" / "core" / "interaction-takeover.js").read_text(
        encoding="utf-8"
    )
    bridge_bus = (Path(__file__).resolve().parents[2] / "static" / "tutorial" / "core" / "bridge-command-bus.js").read_text(
        encoding="utf-8"
    )
    interpage = read_js_parts(Path(__file__).resolve().parents[2] / "static" / "app" / "app-interpage")

    assert "yui_guide_set_chat_input_locked: true" in bridge_bus
    relay_handler_block = interpage.split("function handleYuiGuideRelayedMessage(", 1)[1].split(
        "function handleYuiGuideRelayedCustomEvent",
        1,
    )[0]
    assert "case 'yui_guide_set_chat_input_locked':" in relay_handler_block
    assert "rt.applyYuiGuideChatInputLocked(message.locked === true, message.reason || '')" in relay_handler_block
    assert "case 'yui_guide_set_chat_input_locked':" in interpage
    assert "applyYuiGuideChatInputLocked(event.data.locked === true, event.data.reason || '')" in interpage
    ready_block = takeover.split("onExternalChatReady()", 1)[1].split(
        "destroy()",
        1,
    )[0]
    assert "this.setExternalizedChatInputLocked(true, 'external-chat-ready')" in ready_block


def test_new_user_icebreaker_choice_listener_posts_context():
    script = (Path(__file__).resolve().parents[2] / "static" / "tutorial/icebreaker/new-user-icebreaker.js").read_text(encoding="utf-8")
    choice_block = script.split("function handleChoice(detail)", 1)[1].split(
        "function applyFreeTextInterpretation",
        1,
    )[0]
    append_block = script.split("function appendChatMessage(role, text, meta)", 1)[1].split(
        "function speakViaProjectTts",
        1,
    )[0]
    context_block = script.split("function postContextWithHeaders(headers, allowRetry)", 1)[1].split(
        "function recordChoiceToPool",
        1,
    )[0]

    assert "window.addEventListener('neko:icebreaker-choice-selected'" in script
    assert "handleChoice(event && event.detail);" in script
    assert "var choice = String(detail.choice || '');" in choice_block
    # Ordinary prompts preserve the displayed label with the localized text as fallback.
    # Clips accept only a current session and the localized option for the selected id.
    assert "return String(candidate.id || '') === choice;" in choice_block
    assert "if (!option) return;" in choice_block
    label = choice_block.index("var label = getText(session.localeData, option.labelKey);")
    legacy = choice_block.index("if (!node.clip) label = detail.option?.label || label;")
    clip = choice_block.index(
        "else if (!seatCurrent(session) || (detail.option?.label && detail.option.label !== label)) return;"
    )
    assert label < legacy < clip < choice_block.index("session.choiceInFlight = true;")
    assert "appendChatMessage('user', label, {" in choice_block
    # Hiding actions are local. Buttons and interpreted actions use the same ending.
    assert "...(node.clip === 1604 ? {seatLocal: true} : {})" in choice_block
    assert "return advanceWithChoice(session, option, choice, label, choiceNodeId);" in choice_block
    advance = script.split("function advanceWithChoice(", 1)[1].split("function handleChoice(", 1)[0]
    assert (
        advance.index("var clip = session.dayConfig.nodes[choiceNodeId]?.clip;")
        < advance.index("if (clip && !seatCurrent(session)) return Promise.resolve(false);")
        < advance.index("if (clip === 1604) return finishSeat(session, option.ending);")
        < advance.index("recordChoiceToPool(choicePayload)")
    )
    append_context = script.split("function appendLlmContext(role, text, meta)", 1)[1]
    assert append_context.index("if (meta?.seatLocal) return Promise.resolve(true);") < append_context.index(
        "function postContextWithHeaders(headers, allowRetry)"
    )
    assert "return appendLlmContext(role, messageText, meta || {}).then(" in append_block
    assert "var ICEBREAKER_API_BASE = '/api/icebreaker';" in script
    assert "fetch(ICEBREAKER_API_BASE + '/context'" in context_block
    assert "return !!(data && data.ok);" in script


def test_interpage_bundle_uses_static_asset_version_on_home_and_chat():
    index_template = expand_init_domains(INDEX_TEMPLATE_PATH.read_text(encoding="utf-8"))
    chat_template = expand_init_domains(CHAT_TEMPLATE_PATH.read_text(encoding="utf-8"))

    assert '/static/dist/app-shell/neko-pet-shell.iife.js?v={{ static_asset_version }}' in index_template
    assert '/static/dist/app-shell/neko-pet-shell.iife.js?v={{ react_chat_asset_version }}' not in index_template
    assert '/static/dist/app-shell/neko-chat-shell.iife.js?v={{ static_asset_version }}' in chat_template
    assert '/static/dist/app-shell/neko-chat-shell.iife.js?v={{ react_chat_asset_version }}' not in chat_template
    assert '/static/dist/app-shell/init.js?v={{ static_asset_version }}" data-init-domain="interpage"' in index_template
    assert '/static/dist/app-shell/init.js?v={{ static_asset_version }}" data-init-domain="interpage"' in chat_template
    assert '/static/dist/app-shell/init.js?v={{ react_chat_asset_version }}' not in index_template
    assert '/static/dist/app-shell/init.js?v={{ react_chat_asset_version }}' not in chat_template
    assert '/static/app/app-interpage/' not in index_template
    assert '/static/app/app-interpage/' not in chat_template


def test_externalized_chat_input_spotlight_retries_after_message_layout():
    script = read_js_parts(Path(__file__).resolve().parents[2] / "static" / "app" / "app-interpage")

    retry_block = script.split("function scheduleYuiGuideChatInputSpotlightRetry(", 1)[1].split(
        "function updateYuiGuideChatSpotlight(",
        1,
    )[0]

    assert "if (!isYuiGuideChatInputSpotlightKind(retryKind))" in retry_block
    assert "if (rt.yuiGuideChatSpotlightKind === retryKind)" in retry_block
    assert "updateYuiGuideChatSpotlight(retryKind, retryRunId);" in retry_block
    assert "scheduleYuiGuideChatInputSpotlightRetry(normalizedKind, pcOverlayRunId);" in script


def test_compact_tutorial_guide_preview_scrolls_without_ellipsis():
    styles = read_chat_styles()

    # 她那一行不再用省略号截断：单行那一层整段不折行，放不下时显示句尾（往左挪、左边渐隐），
    # 停一会儿还能往上长成全文
    line_block = css_block(styles, ".compact-chat-capsule-text {", "}")
    assert "white-space: pre;" in line_block
    assert "text-overflow" not in line_block
    assert "translate: var(--compact-speech-shift, 0px) 0;" in line_block
    view_block = css_block(styles, ".compact-chat-speech-view {", "\n}")
    assert "var(--compact-speech-fade-l)" in view_block
    assert "var(--compact-speech-fade-r)" in view_block


def test_compact_input_geometry_preserves_drag_surface_native_region():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    app_source = REACT_CHAT_APP_PATH.read_text(encoding="utf-8")
    composer_source = (COMPACT_SOURCE_DIR / "CompactComposerBar.tsx").read_text(encoding="utf-8")
    drawer_source = (COMPACT_SOURCE_DIR / "toolbar" / "useCompactToolDrawer.ts").read_text(encoding="utf-8")

    input_collector = script.split("function collectCompactInputSurfaceGeometryItems(element)", 1)[1].split(
        "function collectCompactCompositeGeometryItems(element, kind)",
        1,
    )[0]
    surface_collector = script.split("function collectCompactSurfaceGeometryItems()", 1)[1].split(
        "function getCompactInteractionGeometrySnapshot()",
        1,
    )[0]

    assert "id: element.id || 'input:surface'" in input_collector
    assert "kind: 'input'" in input_collector
    assert "var inputSurfaceIsDragSurface = element.getAttribute('data-compact-drag-surface') === 'true';" in input_collector
    assert "hitRect: inputSurfaceIsDragSurface ? parentRect : null" in input_collector
    assert "nativeRect: inputSurfaceIsDragSurface ? parentRect : null" in input_collector
    assert "interactive: inputSurfaceIsDragSurface" in input_collector
    assert "var hitRegionElements = [];" in input_collector
    assert 'element.getAttribute(\'data-compact-hit-region\') === \'true\'' in input_collector
    assert "hitRegionElements.push(element);" in input_collector
    assert 'element.querySelectorAll(\'[data-compact-hit-region="true"]\')' in input_collector
    assert "kind: 'inputControl'" in input_collector
    assert "hitRect: clippedRect" in input_collector
    assert "nativeRect: clippedRect" in input_collector
    assert "hitRegionKind: child.getAttribute('data-compact-hit-region-kind') || null" in input_collector
    assert "if (compactGeometryItem === 'input')" in surface_collector
    assert "return items.concat(collectCompactInputSurfaceGeometryItems(element));" in surface_collector
    assert "id: 'surface:shell'" in surface_collector
    shell_block = surface_collector.split("id: 'surface:shell'", 1)[1].split("interactive: false", 1)[0]
    assert "hitRect: null" in shell_block
    assert "nativeRect: null" in shell_block

    assert "data-compact-geometry-hit-scope={!composerHidden ? 'children' : undefined}" in app_source
    # 字幕态（没在打字）也能从圆钮打开工具抽屉：打开的前提只看 compact、语音模式、本地纯文字、小剧场，不看是不是输入态
    open_drawer_block = drawer_source.split("const openCompactToolDrawer = useCallback(", 1)[1].split("}, [", 1)[0]
    assert "if (!isCompactSurface || composerHidden || catLocalTextOnly || theaterActive) return false;" in open_drawer_block
    assert "effectiveCompactChatState" not in open_drawer_block
    assert "if (!isCompactSurface || effectiveCompactChatState !== 'input')" not in drawer_source
    assert 'data-compact-hit-region-id="input:text"' in composer_source
    assert 'data-compact-hit-region-kind="input-text"' in composer_source
    assert 'data-compact-hit-region-id="input:minimize"' in app_source
    assert 'data-compact-hit-region-kind="input-minimize"' in app_source
    assert 'data-compact-hit-region-id="input:tool-toggle"' in app_source
    assert 'data-compact-hit-region-kind="input-tool-toggle"' in app_source


def test_compact_avatar_tool_manager_uses_desktop_work_area_for_carrier_layout():
    manager_source = REACT_CHAT_AVATAR_TOOL_MANAGER_PATH.read_text(encoding="utf-8")
    styles = read_chat_styles()

    assert "__nekoDesktopCompactLayout" in manager_source
    assert "workAreaX - windowX" in manager_source
    assert "workAreaY - windowY" in manager_source
    assert "viewport.compactDesktop" in manager_source
    assert "getDesktopCompactDialogSize(viewport, preferredHeight)" in manager_source
    assert "neko:desktop-compact-layout-change" in manager_source
    assert "'--avatar-tool-manager-width'" in manager_source
    assert "'--avatar-tool-manager-height'" in manager_source
    assert "is-desktop-compact-layout" in manager_source

    desktop_compact_block = css_block(
        styles,
        ".avatar-tool-manager-dialog.is-desktop-compact-layout",
        ".avatar-tool-manager-dialog.is-dragging",
    )
    assert "width: var(--avatar-tool-manager-width, 460px);" in desktop_compact_block
    assert "height: var(--avatar-tool-manager-height, 680px);" in desktop_compact_block
    assert "max-height: var(--avatar-tool-manager-max-height, 680px);" in desktop_compact_block
    assert "100vw" not in desktop_compact_block
    assert "85vh" not in desktop_compact_block


def test_compact_surface_drag_uses_declared_surface_and_no_drag_exclusions():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    target_body = script.split("function isCompactDragSurfaceTarget(", 1)[1].split("function startDrag(", 1)[0]
    assert "if (!target || typeof target.closest !== 'function') return false;" in target_body
    assert "target.closest('[data-compact-no-drag=\"true\"]')" in target_body
    assert "target.closest('[data-compact-drag-surface=\"true\"]')" in target_body
    assert "function isCompactDragHandleTarget(target)" not in script
    assert "target.closest('[data-compact-drag-handle=\"true\"]')" not in script
    assert "if (dragState.compactSurface && !dragState.moved) return;" in script

    drag_block = script.split("document.addEventListener('mousedown', function (event)", 1)[1].split(
        "document.addEventListener('touchstart', function (event)",
        1,
    )[0]
    assert "if (!isCompactDragSurfaceTarget(event.target)) return;" in drag_block
    assert "compactSurface: true" in drag_block

    touch_block = script.split("document.addEventListener('touchstart', function (event)", 1)[1].split(
        "document.addEventListener('mousemove', function (event)",
        1,
    )[0]
    assert "if (!isCompactDragSurfaceTarget(event.target)) return;" in touch_block
    assert "compactSurface: true" in touch_block
    assert "compact capsule must still synthesize click" in touch_block
    assert "event.preventDefault();" not in touch_block
    assert "event.stopPropagation();" not in touch_block
    assert "}, { capture: true, passive: true });" in touch_block


def test_moved_drag_suppresses_trailing_release_click():
    # After moved drags, including compact-surface dragging, browsers synthesize a click at the mouseup
    # position. Landing on capsule buttons wrongly expands input; arm the guard when moved
    # and consume the immediately following click during document capture.
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    assert "suppressDragReleaseClick = false;" in script

    stop_block = script.split("function stopDrag(options", 1)[1].split(
        "function bindDragging()",
        1,
    )[0]
    assert "if (wasMoved) {" in stop_block
    assert "armDragReleaseClickGuard();" in stop_block

    arm_block = script.split("function armDragReleaseClickGuard()", 1)[1].split(
        "function consumeDragReleaseClickGuard",
        1,
    )[0]
    assert "suppressDragReleaseClick = true;" in arm_block
    # setTimeout(...,0) clears flags as fallback: same-task clicks consume first, while no-click cases cannot swallow later clicks.
    assert "window.setTimeout(function () {" in arm_block
    assert "suppressDragReleaseClick = false;" in arm_block

    consume_block = script.split("function consumeDragReleaseClickGuard(event)", 1)[1].split(
        "function getOverlay()",
        1,
    )[0]
    assert "if (!suppressDragReleaseClick) return;" in consume_block
    assert "suppressDragReleaseClick = false;" in consume_block
    assert "event.preventDefault();" in consume_block
    assert "event.stopPropagation();" in consume_block

    # Install in capture phase after the mobile expansion guard, preserving existing priority.
    assert "document.addEventListener('click', consumeDragReleaseClickGuard, true);" in script
    listeners_block = script.split(
        "document.addEventListener('click', blockMobileExpandSyntheticPointerEvent, true);",
        1,
    )[1]
    assert "document.addEventListener('click', consumeDragReleaseClickGuard, true);" in listeners_block


def test_minimized_yarn_drag_reports_forced_release_as_cancel():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    dispatch_block = script.split("function dispatchMinimizedYarnDragPhase", 1)[1].split(
        "function isCompactDragSurfaceTarget",
        1,
    )[0]
    start_block = script.split("function startDrag", 1)[1].split(
        "function updateDrag",
        1,
    )[0]
    assert "lifecycleSequence: dragState.yarnLifecycleSequence" in dispatch_block
    assert "yarnLifecycleSequence: getCurrentIdleChatLifecycleSequence()" in start_block

    stop_block = script.split("function stopDrag(options", 1)[1].split(
        "function bindDragging()",
        1,
    )[0]
    assert "dispatchMinimizedYarnDragPhase(opts.suppressClick ? 'cancel' : 'end'" in stop_block

    touch_cancel_block = script.split("document.addEventListener('touchcancel'", 1)[1].split(
        ");",
        1,
    )[0]
    assert "suppressClick: true" in touch_cancel_block


def test_react_chat_host_exports_compact_lifecycle_restore_api():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    host_block = script.rsplit("Object.assign(window.reactChatWindowHost", 1)[1].split(
        "connectSurfaceProtocolAndAdapters();",
        1,
    )[0]

    assert "republishCompactSurfaceLayoutChange: republishCompactSurfaceLayoutChange" in host_block
    assert "scheduleCompactMinimizeBallTracking: scheduleCompactMinimizeBallTracking" in host_block


def test_compact_minimize_targets_inline_yarn_ball_button_center():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    assert "compactMinimizeBallTargetAnchor = null;" in script
    assert "function getCompactMinimizeBallTargetRect()" in script
    assert "root.querySelector('.compact-chat-minimize-ball')" in script
    assert "width: MINIMIZED_SIZE" in script
    assert "height: MINIMIZED_SIZE" in script
    assert "left: buttonRect.left + buttonRect.width / 2 - MINIMIZED_SIZE / 2" in script
    assert "top: buttonRect.top + buttonRect.height / 2 - MINIMIZED_SIZE / 2" in script
    target_rect_block = script.split("function getCompactMinimizeBallTargetRect()", 1)[1].split(
        "function rememberCompactMinimizeBallTargetAnchor()",
        1,
    )[0]
    assert "document.querySelector('.compact-chat-minimize-ball')" not in target_rect_block
    assert "function getMinimizedTargetFromCompactAnchor(anchorRect)" in script
    assert "Math.round(anchorRect.left)" in script
    assert "Math.round(anchorRect.top)" in script

    cancel_block = script.split("function clearCompactMinimizePressTimer()", 1)[1].split(
        "function handleCompactMinimizeRequest()",
        1,
    )[0]
    assert "compactMinimizeBallTargetAnchor = null;" in cancel_block

    minimize_block = script.split("function handleCompactMinimizeRequest()", 1)[1].split(
        "function handleMiniGameInviteChoice(option: PromptOption)",
        1,
    )[0]
    assert "rememberCompactMinimizeBallTargetAnchor();" in minimize_block

    set_mode_block = script.split("function setChatSurfaceMode(nextMode)", 1)[1].split(
        "function cycleChatSurfaceMode()",
        1,
    )[0]
    assert "if (!previousMinimized && nextMinimized && previousMode === 'compact')" in set_mode_block
    assert "rememberCompactMinimizeBallTargetAnchor();" in set_mode_block
    assert set_mode_block.index("clearCompactMinimizePressTimer();") < set_mode_block.index(
        "rememberCompactMinimizeBallTargetAnchor();"
    )
    assert set_mode_block.index("rememberCompactMinimizeBallTargetAnchor();") < set_mode_block.index(
        "commitSurfaceMode(normalized,"
    )

    target_block = script.split("function getMinimizedTarget(rect)", 1)[1].split(
        "function getExpandedTargetFromSavedState()",
        1,
    )[0]
    assert "getMinimizedTargetFromCompactAnchor(consumeCompactMinimizeBallTargetAnchor())" in target_block
    assert "if (compactTarget) return compactTarget;" in target_block


def test_compact_minimize_collapse_origin_matches_target():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    collapse_block = script.split("// ---- 折叠动画", 1)[1].split(
        "// ---- 展开动画",
        1,
    )[0]

    assert "var originDenomX = 1 - sx;" in collapse_block
    assert "originX = (targetLeft - rect.left) / originDenomX;" in collapse_block
    assert "originY = (targetTop - rect.top) / originDenomY;" in collapse_block
    assert "shell.style.transformOrigin = originX + 'px ' + originY + 'px';" in collapse_block
    assert "shell.style.removeProperty('transform-origin');" in collapse_block


def test_compact_minimize_does_not_replay_full_shell_collapse_animation():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    request_block = script.split("function handleCompactMinimizeRequest()", 1)[1].split(
        "function handleMiniGameInviteChoice(option: PromptOption)",
        1,
    )[0]
    # React 已经把条收成了小球（拉线头）才调这里：宿主当场换成小球，没有要等的擦除、没有兜底定时器
    assert request_block.count(
        "setChatSurfaceMode('minimized', { skipShellCollapseAnimation: true, fromCompactMinimizeButton: true });"
    ) == 1
    assert "rememberCompactMinimizeBallTargetAnchor();" in request_block
    assert "setTimeout" not in request_block
    assert "animationend" not in request_block
    assert "neko-minimize-ball-pressing" not in script

    set_mode_block = script.split("function setChatSurfaceMode(nextMode)", 1)[1].split(
        "function cycleChatSurfaceMode()",
        1,
    )[0]
    assert "(transitionOptions.skipShellCollapseAnimation === true || isSameWindowHost())" in set_mode_block
    assert "&& previousMode === 'compact'" in set_mode_block
    # 小球由本页画的只有网页和同窗的桌面聊天页；桌面 Pet 页不画
    assert "var pageMinimizedBall = usesPageBall() && !window.__NEKO_IS_ELECTRON_PET__;" in set_mode_block
    assert "&& pageMinimizedBall" in set_mode_block
    assert "setMinimized(nextMinimized, { skipShellCollapseAnimation: true });" in set_mode_block
    assert "setMinimized(nextMinimized);" in set_mode_block

    minimize_block = script.split("function setMinimized(nextMinimized)", 1)[1].split(
        "// ---- 展开动画",
        1,
    )[0]
    instant_branch = minimize_block.split(
        "if (transitionOptions.skipShellCollapseAnimation === true)",
        1,
    )[1].split("// 3. 计算缩放比", 1)[0]
    assert "shell.classList.add('is-minimized');" in instant_branch
    assert "shell.classList.add('is-collapsing');" not in instant_branch
    assert "requestAnimationFrame" not in instant_branch


def test_web_compact_restore_does_not_replay_full_shell_expand_animation():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    styles = read_chat_styles()

    set_mode_block = script.split("function setChatSurfaceMode(nextMode)", 1)[1].split(
        "function cycleChatSurfaceMode()",
        1,
    )[0]
    assert "previousMinimized" in set_mode_block
    assert "normalized === 'compact'" in set_mode_block
    assert "!isElectronChatWindow()" in set_mode_block
    assert "!window.__NEKO_IS_ELECTRON_PET__" in set_mode_block
    assert "setMinimized(nextMinimized, { skipShellExpandAnimation: true });" in set_mode_block
    assert "setMinimized(nextMinimized);" in set_mode_block

    minimize_block = script.split("function setMinimized(nextMinimized)", 1)[1].split(
        "// ---- 展开动画",
        1,
    )[0]
    compact_restore = minimize_block.split(
        "if (!willMinimize && transitionOptions.skipShellExpandAnimation === true)",
        1,
    )[1].split("if (willMinimize)", 1)[0]
    assert "shell.style.visibility = 'hidden';" in compact_restore
    assert "shell.classList.remove('is-mobile-content-capped', 'is-minimized');" in compact_restore
    assert "syncCompactSurfaceAnchor();" in compact_restore
    assert "scheduleMobileContentLayout();" in compact_restore
    # 条自己从小球放线（compactYarnFold.ts）：宿主等它画出第一帧（onCompactUnfoldPainted）就放开形态锁，没等到按兜底时长放
    assert "finishCompactUnfoldTakeover = finishCompactExpand;" in compact_restore
    assert "COMPACT_UNFOLD_TAKEOVER_FALLBACK_MS" in compact_restore
    assert "shell.classList.add('is-expanding');" not in compact_restore
    assert "scale(" not in compact_restore

    # 换回条之前先把小球钉在原地，告诉条从哪颗球放线；条画好第一帧回调宿主拿掉它
    # 桌面端照快照展开也走同一个函数（reconcileAuthoritativeSnapshotToDom），在去掉小球形态之前调。
    assert set_mode_block.index("prepareCompactExpandFromBall();") < set_mode_block.index("renderWindow();")
    prepare_expand = script.split("function prepareCompactExpandFromBall()", 1)[1].split("setChatSurfaceMode", 1)[0]
    assert prepare_expand.index("prepareExpand()") < prepare_expand.index("pinMinimizedYarnGhost()")
    assert "compactUnfoldFrom = { x: pinnedBall.x, y: pinnedBall.y, seq: compactUnfoldSeq };" in prepare_expand
    reconcile = script.split("function reconcileAuthoritativeSnapshotToDom(change)", 1)[1]
    visible_branch = reconcile.split("authoritativeCloseTeardownOwed = false;", 2)[2]
    assert visible_branch.index("prepareCompactExpandFromBall();") < visible_branch.index("applyMinimizedShellState(nextMinimized")
    painted = script.split("handleCompactUnfoldPainted = function handleCompactUnfoldPainted()", 1)[1].split("};", 1)[0]
    assert "releaseMinimizedYarnGhost()" in painted
    assert "finishCompactUnfoldTakeover()" in painted
    fold_source = (COMPACT_SOURCE_DIR / "fold" / "useCompactYarnFold.ts").read_text(encoding="utf-8")
    assert "compactYarnFold.beginUnfold(compactUnfoldFrom ? [compactUnfoldFrom.x, compactUnfoldFrom.y] : null);" in fold_source
    # 旧的左右擦除不再有
    assert "neko-compact-expand-wipe" not in styles
    assert "COMPACT_EXPAND_WIPE_MS" not in script


def test_queued_surface_mode_preserves_compact_transition_options():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    set_mode_block = script.split("function setChatSurfaceMode(nextMode)", 1)[1].split(
        "function cycleChatSurfaceMode()",
        1,
    )[0]
    flush_block = script.split("function flushPendingChatSurfaceModeIfNeeded()", 1)[1].split(
        "function setMinimized(nextMinimized)",
        1,
    )[0]

    assert "pendingChatSurfaceMode = {" in set_mode_block
    assert "mode: normalized," in set_mode_block
    assert "transitionOptions: transitionOptions" in set_mode_block
    assert "var pendingSurfaceMode = pendingChatSurfaceMode;" in flush_block
    assert "var targetMode = pendingSurfaceMode.mode;" in flush_block
    assert "setChatSurfaceMode(targetMode, pendingSurfaceMode.transitionOptions);" in flush_block


def test_desktop_compact_layout_change_resets_anchor_only_when_base_surface_changes():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    assert re.search(r"\b(?:var|let) compactDesktopSurfaceAnchorSnapshot = '';", script)
    assert re.search(r"function serializeCompactSurfaceRectSnapshot\(rect(?:\s*:\s*[^)]+)?\)", script)
    assert re.search(r"function getCompactDesktopLayoutAnchorSnapshot\(layout(?:\s*:\s*[^)]+)?\)", script)
    assert "return 'version:' + Math.round(anchorVersion);" in script
    assert re.search(r"\b(?:var|const) screenSnapshot = serializeCompactSurfaceRectSnapshot\(layout\.surfaceScreenRect\);", script)
    assert "if (screenSnapshot) return 'screen:' + screenSnapshot;" in script

    after_handler = script.split("function handleDesktopCompactLayoutChange(layout)", 1)[1]
    end_marker = "getElectronCompactLayoutOverride = function"
    assert end_marker in after_handler, (
        f"Expected end marker {end_marker!r} after handleDesktopCompactLayoutChange"
    )
    handler_block = after_handler.split(end_marker, 1)[0]
    resize_drag_script = read_path_or_parts(APP_REACT_CHAT_WINDOW_PATH.directory / "resize-drag-and-api.js")
    stop_drag_block = resize_drag_script.split("I.stopDrag = function stopDrag(options", 1)[1].split(
        "function bindDragging()",
        1,
    )[0]
    listener_block = script.split("window.addEventListener('neko:desktop-compact-layout-change'", 1)[1].split(
        "window.addEventListener('neko:desktop-avatar-bounds-change'",
        1,
    )[0]

    assert re.search(r"\b(?:var|const) nextAnchorSnapshot = getCompactDesktopLayoutAnchorSnapshot\(layout\);", handler_block)
    assert "nextAnchorSnapshot !== compactDesktopSurfaceAnchorSnapshot" in handler_block
    assert "compactDesktopSurfaceAnchorSnapshot = nextAnchorSnapshot;" in handler_block
    assert re.search(r"if \(baseAnchorChanged && !(?:I\.)?compactSurfaceDesktopResizeActive\)", handler_block)
    assert "compactSurfaceAnchorLocked = false;" in handler_block
    assert "compactSurfaceAnchorSnapshot = '';" in handler_block
    assert "noteCompactSurfaceManualDragRelease" in script
    assert "isCompactSurfaceManualDragReleaseGuardActive" in handler_block
    assert "localCompactDragActive" in handler_block
    release_index = stop_drag_block.index(
        "I.noteCompactSurfaceManualDragRelease(compactRect);"
    )
    dispatch_index = stop_drag_block.index(
        "requireBinding(I, 'dispatchCompactSurfaceLayoutChange')(compactRect);"
    )
    assert release_index < dispatch_index
    guard_start = handler_block.index(
        "if (!localCompactDragActive && !manualDragReleaseGuardActive) {"
    )
    guard_end = handler_block.index("\n            }", guard_start)
    guard_block = handler_block[guard_start:guard_end]
    assert "compactSurfaceAnchorLocked = false;" in guard_block
    assert "compactSurfaceAnchorSnapshot = '';" in guard_block
    assert "scheduleCompactMinimizeBallTracking();" in handler_block
    assert "var layout = event && event.detail ? event.detail : window.__nekoDesktopCompactLayout;" in listener_block
    assert "handleDesktopCompactLayoutChange(layout || null);" in listener_block
    assert "compactSurfaceAnchorSnapshot = '';" not in listener_block


def test_compact_surface_tracking_stops_idle_raf_but_keeps_active_sessions():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    tracking_block = script.split("function scheduleCompactMinimizeBallTracking()", 1)[1].split(
        "function revealPendingCompactSurfaceOpen",
        1,
    )[0]
    drag_start_block = script.split("function startDrag(clientX", 1)[1].split(
        "function updateDrag",
        1,
    )[0]

    assert "COMPACT_SURFACE_IDLE_SETTLE_FRAME_COUNT = 3;" in script
    assert "compactSurfaceTrackingSettleFramesRemaining = 0;" in script
    assert "function isCompactSurfaceTrackingActive()" in script
    assert "(dragState && dragState.compactSurface)" in script
    assert "compactSurfaceDesktopDragActive" in script
    assert "compactSurfaceResizeSession" in script
    assert "compactSurfaceDesktopResizeActive" in script
    assert "compactSurfaceTrackingSettleFramesRemaining = COMPACT_SURFACE_IDLE_SETTLE_FRAME_COUNT;" in tracking_block
    assert "if (!trackingActive && compactSurfaceTrackingSettleFramesRemaining <= 0) {\n                return;\n            }" in tracking_block
    assert "compactMinimizeBallFrame = window.requestAnimationFrame(loop);" in tracking_block
    assert "COMPACT_SURFACE_IDLE_SYNC_INTERVAL_MS" not in script
    assert "if (compactSurface) {\n            scheduleCompactMinimizeBallTracking();\n        }" in drag_start_block


def test_electron_compact_chat_retires_full_surface_chrome():
    template = CHAT_TEMPLATE_PATH.read_text(encoding="utf-8")

    # The standalone /chat window renders the shared compact capsule (driven by
    # static/css/index.css's `body.subtitle-web-host #react-chat-window-shell
    # [data-chat-surface-mode="compact"]` rule set, which chat.html's
    # subtitle-web-host body opts into) instead of a bespoke full-window glass
    # panel. The retired full form used to paint an empty glass panel for one
    # frame before React mounted and collapsed it to compact (the full-before-
    # compact frame). chat.html must NOT re-introduce that full surface.
    #
    # Retired *un-gated* full-surface artifacts that must stay gone — these are the
    # ones that painted before React mounted on the SHARED /chat route (the full-before-
    # compact flash). Glass-flow effects later returned with a gate on standalone Electron full windows (see
    # test_full_chat_glass_flow_revived_and_gated), but the old ungated form must remain removed,
    # ensuring shared /chat never paints it.
    assert "@keyframes lightSweep" not in template            # Dead keyframes, not restored.
    # Four-edge fade masks returned under a full gate (see test_full_chat_glass_flow_revived_and_gated). Guard only the old
    # ungated form here: every -webkit-mask-image must immediately follow a full gate. Bare #react-chat-window-root
    # masks caused #1594's premount flash on shared /chat and must remain absent.
    _mask_token = "-webkit-mask-image"
    _gate_token = 'data-chat-surface-mode="full"'
    _scan = 0
    while True:
        _scan = template.find(_mask_token, _scan)
        if _scan == -1:
            break
        assert _gate_token in template[max(0, _scan - 400):_scan], "发现无门槛 mask（共享 /chat 闪帧根因）"
        _scan += len(_mask_token)
    assert "#react-chat-window-shell:not(.is-minimized)::before" not in template
    assert "#react-chat-window-shell:not(.is-minimized)::after" not in template
    assert "inset: 40px 25px 25px 20px" not in template       # Full-window shell geometry.

    # The shell font tweak survives (compact still uses #react-chat-window-root).
    assert "#react-chat-window-root {" in template
    # The overlay must start hidden so nothing paints before React mounts the
    # compact surface — parity with templates/index.html, which is what kills the
    # pre-mount full-form flash.
    assert 'id="react-chat-window-overlay" hidden' in template


def test_full_chat_glass_flow_revived_and_gated():
    """Restore glass-flow effects in standalone Electron full windows (part B), strictly gated.

    #1594 removed the original full glass panel with the shared /chat full shell because ungated
    rules painted empty glass before collapsing to compact, causing a flash. Full now uses
    a standalone /chat_full window with data-chat-surface-mode=\"full\" and neko-electron-
    runtime. Reattach glass effects under exactly the inset geometry gate, matching only Electron full
    shells, never compact or web /chat_full, and eliminating the flash.
    """
    template = CHAT_TEMPLATE_PATH.read_text(encoding="utf-8")

    # Three-color flow keyframes restored, referenced by ::after below.
    assert "@keyframes liquidFlow" in template
    # Only that gated ::after may reference liquidFlow.
    assert template.count("animation: liquidFlow") == 1

    # Static ::before highlights and three-color ::after flow apply only under the Electron full-shell gate.
    glass_gate = (
        'body.neko-electron-runtime '
        '#react-chat-window-shell[data-chat-surface-mode="full"]'
        ':not(.is-minimized):not(.neko-e-collapsed)'
    )
    assert glass_gate + "::before" in template      # Static edge/top highlights.
    assert glass_gate + "::after" in template        # Three-color flowing-light layer.

    # Restore glass edge-fade masks under exactly the same full gate as ::before/::after: fading opaque chat
    # content (.chat-body rgba 0.91) at all edges exposes ::before highlights, creating the actual glass. #1695 restored
    # only topmost ::after flow while opaque content covered highlights, producing flow without glass. Bare masks paint on shared
    # /chat before mounting and flash, why #1594 removed them; assert masks occur only on gated-root selectors.
    assert glass_gate + " #react-chat-window-root {" in template
    assert "-webkit-mask-image" in template

    # Honor reduced-motion settings by stopping flow under prefers-reduced-motion. Extract balanced-brace media
    # blocks rather than fixed slices so growth cannot distort assertions.
    reduced_idx = template.find("@media (prefers-reduced-motion: reduce)")
    assert reduced_idx != -1
    brace_start = template.index("{", reduced_idx)
    depth = 0
    block_end = brace_start
    for i in range(brace_start, len(template)):
        if template[i] == "{":
            depth += 1
        elif template[i] == "}":
            depth -= 1
            if depth == 0:
                block_end = i
                break
    media_block = template[reduced_idx:block_end + 1]
    assert "animation: none;" in media_block


def test_compact_history_resize_bar_is_draggable_and_persisted():
    styles = read_chat_styles()
    panel_source = COMPACT_EXPORT_HISTORY_PANEL_PATH.read_text(encoding="utf-8")
    resize_source = (COMPACT_SOURCE_DIR / "history" / "useCompactHistoryResize.ts").read_text(encoding="utf-8")

    # Top resize-bar styles: vertical drag, pointer reception, normally transparent visuals, no native-window dragging.
    bar_block = css_block(
        styles,
        ".compact-export-history-resize-bar {",
        ".compact-export-history-resize-bar::after",
    )
    assert "cursor: ns-resize;" in bar_block
    assert "pointer-events: auto;" in bar_block
    assert "-webkit-app-region: no-drag;" in bar_block
    # The bar itself must not be transparent: host geometry discards hit-regions at opacity<=0.01, causing Electron click-through.
    assert "opacity: 0;" not in bar_block
    # Hide only its visual pseudo-element grip normally, revealing on hover/drag.
    after_block = css_block(
        styles,
        ".compact-export-history-resize-bar::after {",
        ".compact-export-history-anchor:hover .compact-export-history-resize-bar::after",
    )
    assert "opacity: 0;" in after_block
    assert ".compact-export-history-resize-bar.is-active::after {" in styles
    # Hovering anywhere in history reveals the top height bar, reverting fd138cd's narrower linked resize-hotspot behavior
    # so the entire history-bubble area can reveal it.
    assert ".compact-export-history-anchor:hover .compact-export-history-resize-bar::after" in styles

    # Bar DOM: hittable, non-click-through region; dragging must not start panel / full-window dragging.
    assert "className={clsx('compact-export-history-resize-bar'" in panel_source
    # Gate hit-regions by historyInteractive && !choiceLayerAbove: when choices overlay history,
    # report no bar region, disabling it with scroll/controls so Electron retains no active draggable/nontransparent strip.
    assert "data-compact-hit-region-id={historyInteractive && !choiceLayerAbove ? 'history:resize' : undefined}" in panel_source
    assert "data-compact-hit-region-kind={historyInteractive && !choiceLayerAbove ? 'resize' : undefined}" in panel_source
    resize_bar_jsx = panel_source.split("compact-export-history-resize-bar", 1)[1].split("/>", 1)[0]
    assert 'data-compact-no-drag="true"' in resize_bar_jsx
    # Include the bar in under-choice pointer-events:none / dimming rules.
    assert ".compact-export-history-anchor.under-choice-prompt .compact-export-history-resize-bar," in styles
    # Plain clicks never persist; finish saves only when moved.
    assert "if (phase !== 'cancel' && resizeState.heightChanged && resizeState.lastHeight !== resizeState.initialHeight) {" in resize_source

    # Height limits use the reserved override variable and a separate localStorage key; changes trigger host geometry recalculation for Electron windows.
    assert "COMPACT_HISTORY_HEIGHT_STORAGE_KEY = 'neko.reactChatWindow.compactHistorySlotHeight'" in resize_source
    assert "'--compact-history-slot-height'" in resize_source
    assert "new CustomEvent('neko:compact-interaction-geometry-refresh')" in resize_source


def test_compact_visit_system_prompts_follow_choice_dimming_in_both_themes():
    styles = read_chat_styles()

    # Visit finished / save to diary cards follow the same choice-layer dimming
    # as ordinary history messages, while retaining their theme-aware contrast.
    assert ".compact-export-history-anchor.under-choice-prompt .compact-export-history-scroll," not in styles
    dimmed_message_block = css_block(
        styles,
        ".compact-export-history-anchor.under-choice-prompt .compact-export-history-message {",
        ".compact-export-history-anchor.under-choice-prompt .compact-export-history-bubble,",
    )
    assert "opacity: 0.32;" in dimmed_message_block
    assert "filter: blur(1.5px);" in dimmed_message_block
    assert ".compact-export-history-anchor.under-choice-prompt .compact-export-history-message:not(.is-system)" not in styles
    assert ".compact-export-history-anchor.under-choice-prompt .compact-export-history-message.is-system" not in styles

    light_system_block = css_block(
        styles,
        ".compact-export-history-message.is-system .compact-export-history-bubble {",
        ".compact-export-history-message.is-system .compact-export-history-meta",
    )
    assert "background: rgba(242, 246, 252, 0.96);" in light_system_block
    assert "color: #2f435e;" in light_system_block
    assert "border-color:" in light_system_block

    dark_system_block = css_block(
        styles,
        '[data-theme="dark"] .compact-export-history-message.is-system .compact-export-history-bubble {',
        '[data-theme="dark"] .compact-export-history-message.is-system .compact-export-history-meta',
    )
    assert "background: rgba(30, 42, 59, 0.96);" in dark_system_block
    assert "color: #edf4ff;" in dark_system_block
    assert "border-color:" in dark_system_block

    # The confirmation actions need explicit theme-aware contrast as well.
    assert ".compact-export-history-message.is-system .message-action-button.variant-secondary {" in styles
    assert ".compact-export-history-message.is-system .message-action-button.variant-danger {" in styles
    assert '[data-theme="dark"] .compact-export-history-message.is-system .message-action-button.variant-secondary {' in styles
    assert '[data-theme="dark"] .compact-export-history-message.is-system .message-action-button.variant-danger {' in styles


def test_compact_history_controls_collapse_gives_height_back_to_history_scroll():
    styles = read_chat_styles()

    anchor_block = css_block(
        styles,
        ".compact-export-history-anchor {",
        "body.electron-chat-window.subtitle-web-host .compact-export-history-anchor",
    )
    collapsed_anchor_block = css_block(
        styles,
        ".compact-export-history-anchor.controls-collapsed {",
        "body.electron-chat-window.subtitle-web-host .compact-export-history-anchor",
    )
    scroll_block = css_block(styles, ".compact-export-history-scroll {", ".compact-export-history-scroll-content")
    controls_block = css_block(
        styles,
        ".compact-export-history-controls {",
        ".compact-export-history-controls-content",
    )
    history_handle_block = css_block(styles, ".compact-history-visibility-handle {", "\n}")
    control_button_block = css_block(styles, ".compact-export-history-control {", ".compact-export-history-control:hover")

    assert "Geometry-critical" in anchor_block
    assert "--compact-export-controls-padding-y:" in anchor_block
    assert "--compact-export-controls-action-height:" in anchor_block
    assert "--compact-export-controls-collapsed-toggle-height:" in anchor_block
    assert "--compact-export-controls-expanded-block-size: calc(" in anchor_block
    assert "--compact-export-controls-collapsed-block-size: calc(" in anchor_block
    assert "--compact-export-controls-collapse-delta: 0px;" in anchor_block
    assert "--compact-export-controls-collapse-delta: var(--compact-export-controls-expanded-block-size);" in collapsed_anchor_block
    assert "24px" not in collapsed_anchor_block
    assert (
        "height: calc(var(--compact-export-history-region-height) + "
        "var(--compact-export-controls-collapse-delta));"
    ) in scroll_block
    assert (
        "max-height: calc(var(--compact-export-history-region-height) + "
        "var(--compact-export-controls-collapse-delta));"
    ) in scroll_block
    assert "height: 40px;" not in controls_block
    assert "min-height: 40px;" not in controls_block
    assert "padding: var(--compact-export-controls-padding-y) 6px;" in controls_block
    assert "padding 0.16s ease" not in controls_block
    assert ".compact-export-history-controls.is-collapsed" not in styles
    assert ".compact-export-history-controls-toggle" not in styles
    # 历史把手：玻璃顶边正中一道短横（两段），历史开着时连续地折成向下的小尖角
    assert "position: fixed;" in history_handle_block
    assert "top: calc(var(--desktop-compact-surface-top, var(--compact-surface-top, 68vh)) + 4px);" in history_handle_block
    assert "bottom: auto;" in history_handle_block
    assert "bottom: calc(100vh - var(--desktop-compact-surface-top" not in history_handle_block
    assert "transform: translateX(-50%);" in history_handle_block
    assert "z-index: 100002;" in history_handle_block
    assert "pointer-events: auto;" in history_handle_block
    assert "-webkit-app-region: no-drag;" in history_handle_block
    assert "rotate: calc(var(--compact-handle-fold) * 24deg);" in css_block(
        styles, ".compact-history-visibility-handle-seg-left {", "}"
    )
    assert "rotate: calc(var(--compact-handle-fold) * -24deg);" in css_block(
        styles, ".compact-history-visibility-handle-seg-right {", "}"
    )
    assert "@property --compact-handle-fold" in styles
    assert ".compact-history-visibility-handle-triangle" not in styles
    assert "height: var(--compact-export-controls-action-height);" in control_button_block


def test_history_handle_does_not_fade_out_when_the_bar_unfolds_from_the_ball():
    styles = read_chat_styles()
    # 收起时淡出；从毛线球展开时条是刚挂上来的，淡出会先闪一下这根把手。
    assert "transition: opacity" in css_block(
        styles, "\n.compact-history-visibility-handle.is-collapsing {", "}"
    )
    from_ball = css_block(
        styles,
        ".app-shell:has(.compact-chat-surface-shell[data-compact-yarn-from-ball]) "
        ".compact-history-visibility-handle.is-collapsing {",
        "}",
    )
    assert "transition: none;" in from_ball


def test_compact_history_layout_contract_avoids_jitter_feedback():
    styles = read_chat_styles()

    anchor_block = css_block(
        styles,
        ".compact-export-history-anchor {",
        "body.electron-chat-window.subtitle-web-host .compact-export-history-anchor",
    )
    panel_block = css_block(styles, ".compact-export-history-panel {", ".compact-export-history-anchor.under-choice-prompt")
    scroll_block = css_block(styles, ".compact-export-history-scroll {", ".compact-export-history-scroll-content")
    controls_block = css_block(
        styles,
        ".compact-export-history-controls {",
        ".compact-export-history-controls-content",
    )
    preview_block = css_block(
        styles.split(".compact-export-preview-region[hidden]", 1)[1],
        ".compact-export-preview-region {",
        ".compact-export-preview-header",
    )

    assert "transition:" not in anchor_block
    assert "transition:" not in panel_block
    assert "transition:" not in scroll_block
    assert_no_layout_transition(controls_block)
    assert "transition:" not in preview_block

    assert "height: calc(var(--compact-export-history-region-height)" in scroll_block
    assert "max-height: calc(var(--compact-export-history-region-height)" in scroll_block
    assert "height: var(--compact-export-preview-region-height);" in preview_block
    assert "max-height: var(--compact-export-preview-region-height);" in preview_block
    assert "height: var(--compact-export-history-region-height);" not in preview_block
    assert "max-height: var(--compact-export-history-region-height);" not in preview_block
    assert "max-height: inherit;" in panel_block


def _reduced_motion_media_blocks(styles: str) -> list[str]:
    # Balanced-brace extraction: features may append their own reduced-motion block after the shared one.
    marker = "@media (prefers-reduced-motion: reduce)"
    blocks = []
    start = styles.find(marker)
    while start != -1:
        depth = 0
        for i in range(styles.index("{", start), len(styles)):
            if styles[i] == "{":
                depth += 1
            elif styles[i] == "}":
                depth -= 1
                if depth == 0:
                    blocks.append(styles[start:i + 1])
                    break
        start = styles.find(marker, start + len(marker))
    return blocks


def test_compact_surface_reduced_motion_stops_every_transition_and_animation():
    styles = read_chat_styles()
    compact_blocks = [
        block for block in _reduced_motion_media_blocks(styles)
        if ".compact-chat-surface-shell *::after" in block
    ]
    assert len(compact_blocks) == 1, "the compact bar needs one reduced-motion block covering every descendant"
    block = compact_blocks[0]
    for selector in (
        ".compact-chat-surface-shell,",
        ".compact-chat-surface-shell *,",
        ".compact-chat-surface-shell *::before,",
        ".compact-chat-surface-shell *::after",
    ):
        assert selector in block
    assert "transition: none !important;" in block
    assert "animation: none !important;" in block


def test_compact_history_reduced_motion_closing_hides_immediately():
    styles = read_chat_styles()

    closing_selector = '.compact-export-history-anchor[data-compact-export-history-visibility="closing"] {'
    matching_blocks = [block for block in _reduced_motion_media_blocks(styles) if closing_selector in block]
    assert len(matching_blocks) == 1, "expected exactly one reduced-motion block covering the closing history"
    reduced_motion_block = matching_blocks[0]
    # 轮盘（连同它的抖动、蓄力环）已经拿掉，不该再有它的减少动效规则
    assert "compact-input-tool-fan" not in styles
    assert "compact-tool-wheel-charge-rattle" not in styles

    closing_block = css_block(
        reduced_motion_block,
        '.compact-export-history-anchor[data-compact-export-history-visibility="closing"] {',
        ".avatar-tool-visual-overlay-stage",
    )

    assert "opacity: 0 !important;" in closing_block
    assert "visibility: hidden !important;" in closing_block


def test_avatar_tool_visuals_stay_above_model_side_menus():
    styles = read_chat_styles()
    popup_source = AVATAR_UI_POPUP_PATH.read_text(encoding="utf-8")

    avatar_tool_visual_layer = css_z_index(css_block(
        styles,
        ".avatar-tool-visual-overlay {",
        ".avatar-tool-visual-overlay.is-compact",
    ))
    avatar_tool_impact_layer = css_z_index(css_block(
        styles,
        ".avatar-tool-impact-effect {",
        ".avatar-tool-impact-effect.is-compact",
    ))
    model_popup_layer = css_z_index(css_block(
        popup_source,
        ".${prefix}-popup {",
        ".${prefix}-popup.is-positioning",
    ))
    model_side_panel_layer = inline_z_index(
        popup_source.split("function createSidePanelContainer", 1)[1].split(
            "const stopEventPropagation",
            1,
        )[0]
    )
    interval_side_panel_layer = inline_z_index(
        popup_source.split("container.setAttribute('data-neko-sidepanel-type', `interval-${toggle.id}`);", 1)[1].split(
            "const stopEventPropagation",
            1,
        )[0]
    )
    max_model_menu_layer = max(model_popup_layer, model_side_panel_layer, interval_side_panel_layer)

    assert avatar_tool_visual_layer > max_model_menu_layer
    assert avatar_tool_impact_layer > max_model_menu_layer


def test_avatar_popup_actions_have_stable_input_region_markers():
    source = AVATAR_UI_POPUP_PATH.read_text(encoding="utf-8")

    assert "function markAvatarPopupActionElement(el, type)" in source
    assert "function setAvatarPopupActionDebugMetadata(el, item, source)" in source
    assert "data-neko-avatar-popup-action" in source
    assert "data-neko-avatar-popup-item-id" in source
    assert "data-neko-avatar-popup-url" in source
    assert "function dispatchAvatarPopupLifecycleEvent(eventName, buttonId, popup, prefix)" in source
    assert "function dispatchAvatarPopupNavigateEvent(item, finalUrl, windowName, source)" in source
    assert "neko-avatar-popup-opening" in source
    assert "neko-avatar-popup-opened" in source
    assert "neko-avatar-popup-closing" in source
    assert "neko-avatar-popup-closed" in source
    assert "neko-avatar-popup-navigate" in source
    assert "markAvatarPopupActionElement(btn, 'settings-menu');" in source
    assert "setAvatarPopupActionDebugMetadata(btn, config, 'settings-button');" in source
    assert "markAvatarPopupActionElement(menuItem, 'sidepanel-menu');" in source
    assert "setAvatarPopupActionDebugMetadata(menuItem, item, 'sidepanel-menu');" in source
    assert "markAvatarPopupActionElement(linkItem, 'settings-link');" in source
    assert "markAvatarPopupActionElement(toggleItem, 'settings-toggle');" in source
    assert "markAvatarPopupActionElement(menuItem, isSubmenuItem ? 'settings-submenu' : 'settings-menu');" in source
    assert "setAvatarPopupActionDebugMetadata(menuItem, item, isSubmenuItem ? 'settings-submenu' : 'settings-menu');" in source


def test_avatar_popup_positioning_uses_niri_physical_crop_coordinates_only_when_available():
    source = AVATAR_POPUP_COMMON_PATH.read_text(encoding="utf-8")
    position_popup_block = source.split("function positionPopup(popup, options = {})", 1)[1].split(
        "function getButtonZone",
        1,
    )[0]
    position_sidepanel_block = source.split("function positionSidePanel(", 1)[1].split(
        "window.AvatarPopupUI =",
        1,
    )[0]
    popup_measurement_block = source.split("function getPopupPlacementRect(", 1)[1].split(
        "function getOverlayViewport",
        1,
    )[0]

    assert "function getNiriPetPhysicalCropPlacementApi()" in source
    assert "window.__nekoNiriPetPhysicalCrop" in source
    assert "return api.isActive() ? api : null;" in source
    assert "const placementApi = niriViewport ? niriCropApi : null;" in position_popup_block
    assert "getPopupPlacementRect(popup, placementApi)" in position_popup_block
    assert "makePlacementRect(popup.getBoundingClientRect())" in popup_measurement_block
    assert "return toPlacementRect(rect, api);" in popup_measurement_block
    assert "const screenWidth = niriViewport ? niriViewport.width : window.innerWidth;" in position_popup_block
    assert "try {\n            const state = api.getState();" in source
    assert "try {\n            const virtualRect = api.toVirtualRect({" in source
    assert "catch (_) {\n            return normalized;" in source
    assert "container.dataset.niriPhysicalCropPositioned = 'true';" in position_sidepanel_block
    assert (
        "const goLeft = preserveCropPlacement\n"
        "            ? false\n"
        "            : (popup ? (popup.dataset.opensLeft === 'true' || !popup.dataset.opensLeft) : true);"
    ) in position_sidepanel_block
    assert "const popupRect = toPlacementRect" in position_sidepanel_block
    assert "placementApi)" in position_sidepanel_block
    niri_early_return_block = position_sidepanel_block.split("if (isNiriPetPhysicalCrop) {", 1)[1].split("}", 1)[0]
    assert "if (preserveCropPlacement) return;" in niri_early_return_block
    assert "const preserveCropPlacement = isNiriPetPhysicalCrop && !niriViewport.isPowerSave;" in position_sidepanel_block

    ui_source = AVATAR_UI_POPUP_PATH.read_text(encoding="utf-8")
    assert "container.dataset.niriPhysicalCropPositioned === 'true' && hasPositionStyles" in ui_source


def test_compact_history_closing_bubbles_disable_pointer_events():
    styles = read_chat_styles()

    closing_bubble_block = css_block(
        styles,
        '.compact-export-history-anchor[data-compact-export-history-visibility="closing"] .compact-export-history-bubble {',
        ".compact-export-history-message.is-disabled",
    )

    assert "animation: compact-history-message-exit" in closing_bubble_block
    assert "pointer-events: none;" in closing_bubble_block


def test_compact_history_bubbles_are_text_selectable_and_drag_free():
    """Avatar drag-and-drop subsystem removed: bubbles no longer capture pointers, allowing mouse text selection/copy.

    Assert explicit user-select:text / cursor:text overrides [role=\"button\"]
    user-select:none, with no JSX pointer-drag handlers; only onClick /
    onKeyDown remain for export selection."""
    styles = read_chat_styles()
    panel_source = COMPACT_EXPORT_HISTORY_PANEL_PATH.read_text(encoding="utf-8")

    bubble_block = css_block(
        styles,
        ".compact-export-history-bubble {",
        ".compact-export-history-anchor[data-compact-export-history-visibility=\"open\"]",
    )
    assert "user-select: text;" in bubble_block
    assert "-webkit-user-select: text;" in bubble_block
    assert "cursor: text;" in bubble_block
    assert "cursor: pointer;" not in bubble_block

    # Remove all drag CSS.
    assert "compact-history-drag-layer" not in styles
    assert "data-compact-history-drag" not in styles

    # Bubble JSX retains onClick / onKeyDown only, with no pointer-drag handlers.
    bubble_jsx = panel_source.split('className="compact-export-history-bubble"', 1)[1].split(
        "compact-export-history-check",
        1,
    )[0]
    assert "onClick={(event) => handleClick(event, message, selectable)}" in bubble_jsx
    assert "onKeyDown={(event) => handleKeyDown(event, message, selectable)}" in bubble_jsx
    assert "onPointerDown" not in bubble_jsx
    assert "onPointerMove" not in bubble_jsx
    assert "onPointerUp" not in bubble_jsx
    assert "handlePointerDown" not in panel_source
    assert "startCompactHistoryDrag" not in panel_source


def test_compact_history_hit_contract_keeps_transparent_wrappers_out_of_hit_regions():
    styles = read_chat_styles()
    music_ui_styles = MUSIC_UI_CSS_PATH.read_text(encoding="utf-8")
    panel_source = COMPACT_EXPORT_HISTORY_PANEL_PATH.read_text(encoding="utf-8")
    app_source = REACT_CHAT_APP_PATH.read_text(encoding="utf-8")
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    music_ui_source = MUSIC_UI_PATH.read_text(encoding="utf-8")

    anchor_block = css_block(
        styles,
        ".compact-export-history-anchor {",
        "body.electron-chat-window.subtitle-web-host .compact-export-history-anchor",
    )
    panel_block = css_block(styles, ".compact-export-history-panel {", ".compact-export-history-anchor.under-choice-prompt")
    scroll_block = css_block(styles, ".compact-export-history-scroll {", ".compact-export-history-scroll-content")
    scrollbar_hit_block = css_block(styles, ".compact-export-history-scrollbar-hit {", ".compact-export-history-message")
    content_block = css_block(
        styles,
        ".compact-export-history-scroll-content {",
        ".compact-export-history-scroll-content > .compact-export-history-message:first-child",
    )
    message_block = css_block(styles, ".compact-export-history-message {", ".compact-export-history-message.is-user")
    bubble_block = css_block(styles, ".compact-export-history-bubble {", ".compact-export-history-message.is-disabled")
    shared_hit_block = css_block(
        styles,
        ".compact-export-history-controls,\n.compact-export-preview-region {",
        ".compact-export-history-controls {",
    )
    scroll_jsx_block = panel_source.split('className="compact-export-history-scroll"', 1)[1].split(
        'className="compact-export-history-scroll-content"',
        1,
    )[0]
    message_hit_block = panel_source.split('className="compact-export-history-bubble"', 1)[1].split(
        'compact-export-history-check',
        1,
    )[0]
    controls_hit_block = panel_source.split('className="compact-export-history-controls"', 1)[1].split(
        'compact-export-history-controls-content',
        1,
    )[0]
    assert "pointer-events: none;" in anchor_block
    assert "pointer-events: none;" in panel_block
    assert "overflow-y: auto;" in scroll_block
    assert "pointer-events: none;" in scroll_block
    assert "position: absolute;" in scrollbar_hit_block
    assert "width: 20px;" in scrollbar_hit_block
    assert "pointer-events: auto;" in scrollbar_hit_block
    assert "pointer-events: none;" in content_block
    assert "pointer-events: none;" in message_block
    assert "pointer-events: auto;" in bubble_block
    assert ".compact-export-history-controls,\n.compact-export-preview-region {" in styles
    assert "pointer-events: auto;" in shared_hit_block
    assert "function getCompactHistoryScrollbarRect(element, parentRect)" in script
    assert "id: 'history:scrollbar'" in script
    assert "scrollNode.getAttribute('data-compact-scrollbar-visible') !== 'true'" in script
    assert "element.querySelector('.compact-export-history-scrollbar-hit')" in script
    scrollbar_block = script.split("function getCompactHistoryScrollbarRect(element, parentRect)", 1)[1].split(
        "function isCompactSurfaceBaseAnchorKind(kind)",
        1,
    )[0]
    assert "if (hitStyle && hitStyle.pointerEvents === 'none') return null;" in scrollbar_block
    assert "style.pointerEvents === 'none'" not in scrollbar_block
    assert "data-compact-hit-region={historyInteractive && !choiceLayerAbove ? 'true' : undefined}" in scroll_jsx_block
    assert "data-compact-hit-region-id={historyInteractive && !choiceLayerAbove ? 'history:scroll' : undefined}" in scroll_jsx_block
    assert "data-compact-hit-region-kind={historyInteractive && !choiceLayerAbove ? 'scroll' : undefined}" in scroll_jsx_block
    assert 'className="compact-export-history-scrollbar-hit"' in panel_source
    assert 'data-compact-scrollbar-hit="true"' in panel_source
    assert "hasPointerCapture?.(event.pointerId)" in panel_source
    assert 'data-compact-hit-region-id={historyInteractive ? `history:message:${message.id}` : undefined}' in panel_source
    assert "data-compact-hit-region={historyInteractive ? 'true' : undefined}" in message_hit_block
    assert "data-compact-hit-region-kind={historyInteractive ? 'message' : undefined}" in message_hit_block
    assert "data-compact-hit-region-id={historyInteractive ? 'history:controls' : undefined}" in panel_source
    assert "data-compact-hit-region={historyInteractive ? 'true' : undefined}" in controls_hit_block
    assert "data-compact-hit-region-kind={historyInteractive ? 'controls' : undefined}" in controls_hit_block
    assert "compact-export-history-music-mount" not in panel_source
    assert 'className="compact-music-player-mount"' in app_source
    assert 'data-music-player-mount="compact-surface"' in app_source
    assert 'data-compact-music-player-visibility={compactMusicPlayerVisibility}' in app_source
    assert "aria-hidden={compactMusicPlayerVisibility === 'open' ? undefined : true}" in app_source
    assert 'data-compact-geometry-item="musicPlayer"' in app_source
    assert 'data-compact-geometry-hit-scope="children"' in app_source
    assert "function getPreferredMusicMountTarget(" in music_ui_source
    assert "function getCompactMusicMountTarget()" in music_ui_source
    assert "document.querySelector('[data-music-player-mount=\"compact-surface\"]')" in music_ui_source
    assert "document.querySelectorAll('#music-player-mount')" in music_ui_source
    assert "chat-container" not in music_ui_source
    assert "text-input-area" not in music_ui_source
    assert "mutation.type === 'attributes' && isMusicMountMutationTarget(mutation.target)" in music_ui_source
    assert "function isCompactMusicGeometryMutationTarget(node)" in music_ui_source
    assert "node.closest('[data-music-player-mount=\"compact-surface\"]')" in music_ui_source
    assert "node.classList.contains('music-bar-volume-container')" in music_ui_source
    assert "node.classList.contains('music-bar-volume-slider-wrapper')" in music_ui_source
    assert "mutation.type === 'attributes' && isCompactMusicGeometryMutationTarget(mutation.target)" in music_ui_source
    assert "attributes: true" in music_ui_source
    assert "'data-music-player-mount'" in music_ui_source
    assert "mountMusicBar(musicBar)" in music_ui_source
    assert "musicBar.setAttribute('data-compact-hit-region-id', 'music-player')" in music_ui_source
    assert "neko:compact-interaction-geometry-refresh" in music_ui_source
    volume_toggle_segments = music_ui_source.split("volumeContainer.classList.toggle('expanded');")
    assert len(volume_toggle_segments) == 3
    for segment in volume_toggle_segments[1:]:
        assert "requestCompactMusicGeometrySync();" in segment[:96]
    volume_close_segments = music_ui_source.split("volumeContainer.classList.remove('expanded');")
    assert len(volume_close_segments) == 3
    for segment in volume_close_segments[1:]:
        assert "requestCompactMusicGeometrySync();" in segment[:96]
    assert "window.addEventListener('neko:compact-interaction-geometry-refresh'" in script
    assert "kind === 'musicPlayer'" in script
    assert music_ui_source.count('data-compact-hit-region-id="music-player:volume"') == 2
    assert music_ui_source.count('data-compact-hit-region-kind="music-volume"') == 2
    assert "#music-player-mount.compact-music-player-mount {" in styles
    assert "#music-player-mount.compact-music-player-mount {" in music_ui_styles
    assert '#music-player-mount.compact-music-player-mount[data-compact-music-player-visibility="closing"]' in styles
    assert '#music-player-mount.compact-music-player-mount[data-compact-music-player-visibility="closed"]' in styles
    assert "visibility: hidden;" in css_block(
        styles,
        '#music-player-mount.compact-music-player-mount[data-compact-music-player-visibility="closed"] {',
        '#music-player-mount.compact-music-player-mount[data-compact-music-player-visibility="closing"] *',
    )
    assert "width: min(calc(var(--compact-music-player-surface-width) - 16px), 360px, calc(100vw - 24px));" in styles
    assert "width: min(calc(var(--compact-music-player-surface-width) - 16px), 360px, calc(100vw - 24px));" in music_ui_styles
    assert "#music-player-mount.compact-music-player-mount > .music-player-bar" in styles
    assert "#music-player-mount.compact-music-player-mount > .music-player-bar" in music_ui_styles
    assert "max-inline-size: 100%;" in styles
    assert "max-inline-size: 100%;" in music_ui_styles
    assert "#music-player-mount.compact-music-player-mount .music-bar-info" in styles
    assert "#music-player-mount.compact-music-player-mount .music-bar-info" in music_ui_styles
    assert "--compact-music-player-reserved-block-size: 88px;" in styles
    assert "--compact-music-player-history-gap: 14px;" in styles
    assert "+ var(--compact-music-player-reserved-block-size, 88px)" in styles
    assert "+ var(--compact-music-player-history-gap, 14px)" in styles
    assert ".app-shell:has(> .compact-music-player-mount:not(:empty)) .compact-export-history-anchor" in styles
    # Expanded volume sliders extend upward into history, so raise the player above history(100001),
    # but below tool-wheel surface-shell(100003), preserving clicks and the wheel's priority over meme buttons.
    assert "z-index: 100002;" in css_block(
        styles,
        "#music-player-mount.compact-music-player-mount:has(.music-bar-volume-container.expanded) {",
        "#music-player-mount.compact-music-player-mount:empty",
    )
    assert 'data-compact-hit-region-id="history:preview"' in panel_source


def test_subtitle_web_host_keeps_compact_history_transparent_wrappers_click_through():
    styles = STATIC_INDEX_CSS_PATH.read_text(encoding="utf-8")

    compact_surface_prefix = (
        'body.subtitle-web-host #react-chat-window-shell[data-chat-surface-mode="compact"]:not(.is-minimized):'
        'not(.is-collapsing):not(.is-expanding)'
    )
    broad_surface_rule = (
        f'{compact_surface_prefix} [data-compact-geometry-owner="surface"],\n'
        f'{compact_surface_prefix} [data-compact-geometry-owner="surface"] *,\n'
        f'{compact_surface_prefix} #reactChatWindowMinimizeButton,\n'
        f'{compact_surface_prefix} #reactChatWindowMinimizeButton * {{\n'
        "    pointer-events: auto;\n"
        "}"
    )
    compact_music_interactive_rule = (
        f'{compact_surface_prefix} #music-player-mount,\n'
        f'{compact_surface_prefix} #music-player-mount * {{\n'
        "    pointer-events: auto;\n"
        "}"
    )
    compact_music_hidden_rule = (
        f'{compact_surface_prefix} #music-player-mount.compact-music-player-mount[data-compact-music-player-visibility="closing"],\n'
        f'{compact_surface_prefix} #music-player-mount.compact-music-player-mount[data-compact-music-player-visibility="closing"] *,\n'
        f'{compact_surface_prefix} #music-player-mount.compact-music-player-mount[data-compact-music-player-visibility="closed"],\n'
        f'{compact_surface_prefix} #music-player-mount.compact-music-player-mount[data-compact-music-player-visibility="closed"] * {{\n'
        "    pointer-events: none;\n"
        "}"
    )
    history_passthrough_rule = (
        f'{compact_surface_prefix} .compact-export-history-anchor,\n'
        f'{compact_surface_prefix} .compact-export-history-panel,\n'
        f'{compact_surface_prefix} .compact-export-history-scroll,\n'
        f'{compact_surface_prefix} .compact-export-history-scroll-content,\n'
        f'{compact_surface_prefix} .compact-export-history-message {{\n'
        "    pointer-events: none;\n"
        "}"
    )
    history_interactive_rule = (
        f'{compact_surface_prefix} .compact-export-history-bubble,\n'
        f'{compact_surface_prefix} .compact-export-history-controls,\n'
        f'{compact_surface_prefix} .compact-export-preview-region {{\n'
        "    pointer-events: auto;\n"
        "}"
    )

    assert broad_surface_rule in styles
    assert compact_music_interactive_rule in styles
    assert compact_music_hidden_rule in styles
    assert history_passthrough_rule in styles
    assert history_interactive_rule in styles
    assert styles.index(broad_surface_rule) < styles.index(compact_music_interactive_rule)
    assert styles.index(compact_music_interactive_rule) < styles.index(compact_music_hidden_rule)
    assert styles.index(compact_music_hidden_rule) < styles.index(history_passthrough_rule)
    assert styles.index(history_passthrough_rule) < styles.index(history_interactive_rule)
    assert ".compact-export-history-scroll,\n" in history_passthrough_rule
    # 工具抽屉长在聊天条那块玻璃里（玻璃带 data-compact-geometry-owner="surface"），跟着上面那条整体接鼠标；
    # 轮盘那套「圆形命中层放行、藏起来的格子不接、给音乐条挖洞」的规则都不要了
    assert "compact-input-tool-fan" not in styles
    assert "compact-tool-wheel" not in styles
    app_source = REACT_CHAT_APP_PATH.read_text(encoding="utf-8")
    frame_open_tag = app_source.split('className="compact-chat-surface-frame"', 1)[1].split("\n                  >", 1)[0]
    assert 'data-compact-geometry-owner="surface"' in frame_open_tag


def test_compact_inline_export_uses_windowless_app_chat_export_api():
    script = APP_CHAT_EXPORT_PATH.read_text(encoding="utf-8")

    translate_block = script.split("function translateText(", 1)[1].split(
        "function translateLabel(",
        1,
    )[0]

    assert "typeof translated === 'string' || typeof translated === 'number'" in translate_block
    assert "return String(translated);" in translate_block

    assert "getCompactInlineOptions: getCompactInlineExportOptions" in script
    assert "buildCompactInlinePreview: buildCompactInlinePreview" in script
    assert "copyCompactInlineSelection: copyCompactInlineSelection" in script
    assert "downloadCompactInlineSelection: downloadCompactInlineSelection" in script

    compact_api_block = script.split("// ======================== Compact inline API ========================", 1)[1].split(
        "// ======================== Action handlers ========================",
        1,
    )[0]

    assert "state.allMessages = getReactMessages();" in compact_api_block
    assert "state.selectedIds = selectedIds;" in compact_api_block
    assert "selectedIds.size >= MAX_EXPORT_SELECTION" in compact_api_block
    assert "normalizeExportFormatId(opts.format)" in compact_api_block
    assert "normalizeImageExportStyleId(opts.imageStyle)" in compact_api_block
    assert "normalizeImageExportFormatId(opts.imageFormat)" in compact_api_block
    assert "function buildCompactInlinePreview(options: InlineExportOptions)" in compact_api_block
    assert "buildExportDocument(entries, state.exportFormat)" in compact_api_block
    assert "URL.createObjectURL(exportData.previewBlob)" in compact_api_block
    assert "previewKind: 'document'," in compact_api_block
    assert "previewDocument: buildMarkdownPreviewDocument(exportData.content)" in compact_api_block
    assert "getOrBuildPreviewPayload" not in compact_api_block
    assert "clearPreviewCache()" not in compact_api_block
    assert "function runCompactInlineExportAction(" in compact_api_block
    assert "state.exportFormat = previous.exportFormat;" in compact_api_block
    assert "buildExportDocument(entries, 'image')" in compact_api_block
    assert "copyImageToClipboard(imgBlob)" in compact_api_block
    assert "buildExportDocument(entries, 'markdown')" in compact_api_block
    assert "copyTextToClipboard(markdownData.content)" in compact_api_block
    assert "downloadExportFile(data.fileName, data.content, data.contentType, window)" in compact_api_block
    assert "handleCopyClick" not in compact_api_block
    assert "handleDownloadClick" not in compact_api_block
    assert "openExportPreviewWindow" not in compact_api_block
    assert "window.open" not in compact_api_block


def test_chat_export_keeps_meme_and_music_as_media():
    script = APP_CHAT_EXPORT_PATH.read_text(encoding="utf-8")

    plain_text_block = script.split("function extractBlocksPlainText(", 1)[1].split(
        "function blocksToMarkdown(",
        1,
    )[0]
    assert "if (memeOnly && block.type !== 'image') return;" in plain_text_block
    assert "if (musicOnly && !isMusicExportBlock(message, block)) return;" in plain_text_block
    assert "if (block.title) parts.push(String(block.title));" in plain_text_block
    assert "if (block.description) parts.push(String(block.description));" in plain_text_block

    selection_list_block = script.split("function renderSelectionList()", 1)[1].split(
        "function renderControls()",
        1,
    )[0]
    assert "extractBlocksPlainText(message)" in selection_list_block
    assert "extractBlocksPlainText(message.blocks)" not in selection_list_block

    markdown_block = script.split("function blocksToMarkdown(", 1)[1].split(
        "function collectImageDescriptors(",
        1,
    )[0]
    assert "getMusicExportCover(block)" in markdown_block
    assert "String(block.url || '')" not in markdown_block.split("if (isMusicExportBlock(message, block))", 1)[1].split(
        "return;",
        1,
    )[0]

    media_block = script.split("function collectImageDescriptors(", 1)[1].split(
        "function buildExportEntry(",
        1,
    )[0]
    assert "fallbackSource: MUSIC_EXPORT_PLACEHOLDER_COVER" in media_block

    lyrics_block = script.split("async function renderLyricsStyleCanvas(", 1)[1].split(
        "async function renderImageCanvas(",
        1,
    )[0]
    assert "ctx.drawImage(image.image, textX, y, image.width, image.height);" in lyrics_block
    assert "translateLabel('chat.exportImageLabel'" not in lyrics_block


def test_compact_history_drop_payload_suppresses_real_send_in_voice_mode_only_at_host_send_boundary():
    script = APP_BUTTONS_PATH.read_text(encoding="utf-8")
    host_script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")

    assert "function shouldSuppressCompactHistoryDropSendForVoiceMode()" in script
    assert "window.shouldKeepVoiceComposerHidden()" in script
    assert "S.isRecording || S.voiceChatActive || S.voiceStartPending" in script
    assert "prepareCompactHistoryDropSubmit: prepareCompactHistoryDropSubmit" in host_script

    drop_block = script.split("async function sendCompactHistoryDropPayloadNow(", 1)[1].split(
        "window.sendCompactHistoryDropPayload = mod.sendCompactHistoryDropPayload",
        1,
    )[0]
    guard = "if (shouldSuppressCompactHistoryDropSendForVoiceMode()) {\n            return true;\n        }"
    assert guard in drop_block
    normalized = re.search(r"\bvar normalizedImages(?:\s*:[^=]+)?\s*=\s*\[\];", drop_block)
    assert normalized and drop_block.index(guard) < normalized.start()
    assert drop_block.index(guard) < drop_block.index("mod.sendTextPayload(text,")
    assert re.search(r"compactHistoryDropPayloadQueue(?:\s*:\s*[^=]+)?\s*=\s*Promise\.resolve\(\);", script)
    assert "sendCompactHistoryDropPayloadNow(payload)" in script
    assert "prepareCompactHistoryDropSubmit" in drop_block


def test_chat_image_file_drop_uses_import_pipeline_and_blocks_browser_navigation():
    script = APP_BUTTONS_PATH.read_text(encoding="utf-8")

    assert "function getImageFilesFromFileList(" in script
    assert "return file instanceof File && (file.type === '' || isLikelyImageFile(file));" in script
    assert "!file.type ||" not in script
    assert "return /^files$/i.test(String(type || ''));" in script
    assert "mod.importImageFilesToPendingList = function importImageFilesToPendingList(files, options)" in script
    assert "return Promise.resolve({ succeeded: 0, failed: inputFiles.length });" in script
    assert "window.t('app.importImagePartial', { success: succeeded, failed: failed })" in script

    change_anchor = "input.addEventListener('change', function (event) {"
    change_block = script.split(change_anchor, 1)[1].split(
        "mod._importImageInput = input;",
        1,
    )[0]
    assert script.index("function getImageFilesFromFileList(") < script.index(change_anchor)
    assert script.index(change_anchor) < script.index(
        "mod.importImageFilesToPendingList = function importImageFilesToPendingList(files, options)"
    )
    assert "mod.importImageFilesToPendingList(files, { logPrefix: '[导入图片]' })" in change_block

    drag_block = script.split("document.addEventListener('dragover'", 1)[1].split(
        "document.addEventListener('drop'",
        1,
    )[0]
    drop_block = script.split("document.addEventListener('drop'", 1)[1].split(
        "mod.ensureImportImageInput();",
        1,
    )[0]

    assert "shouldHandleChatFileDrop(e)" in drag_block
    assert "e.preventDefault();" in drag_block
    assert "e.stopPropagation();" in drag_block
    assert "e.dataTransfer.dropEffect = isHomeTutorialInteractionLocked() ? 'none' : 'copy';" in drag_block

    assert "shouldHandleChatFileDrop(e)" in drop_block
    assert "e.preventDefault();" in drop_block
    assert "e.stopPropagation();" in drop_block
    assert "showHomeTutorialLockedToast();" in drop_block
    assert "mod.importImageFilesToPendingList(imageFiles, { logPrefix: '[拖放图片]' });" in drop_block
    assert "window.NekoAvatarDropParser" in drop_block
    assert "parser.parseFiles(otherFiles)" in drop_block
    assert "mod.sendAvatarDropPayload" in drop_block


def test_chat_composer_user_images_use_text_attachment_input_type():
    script = APP_BUTTONS_PATH.read_text(encoding="utf-8")

    helper_block = script.split("function getPendingAttachmentInputType(", 1)[1].split(
        "mod.syncPendingComposerAttachments",
        1,
    )[0]
    assert "source === 'user-image'" in helper_block
    assert "source === 'clipboard-image'" in helper_block
    assert "source === 'compact-history'" in helper_block
    assert "return 'user_image';" in helper_block
    assert "return U.isMobile() ? 'camera' : 'screen';" in helper_block

    import_block = script.split(
        "mod.importImageFileToPendingList = function importImageFileToPendingList(file)",
        1,
    )[1].split(
        "mod.importImageFilesToPendingList = function importImageFilesToPendingList(files, options)",
        1,
    )[0]
    paste_block = script.split("document.addEventListener('paste'", 1)[1].split(
        "document.addEventListener('dragover'",
        1,
    )[0]
    send_block = script.split("// Send screenshots first", 1)[1].split(
        "if (!isReactWindowSource)",
        1,
    )[0]

    assert "mod.addScreenshotToList(dataUrl, null, { source: 'user-image' });" in import_block
    assert "mod.addScreenshotToList(dataUrl, null, { source: 'clipboard-image' });" in paste_block
    assert "input_type: getPendingAttachmentInputType(screenshotItems[i])" in send_block
    assert "input_type: U.isMobile() ? 'camera' : 'screen'" not in send_block


def test_text_mode_screenshot_payload_always_tags_interaction_request():
    script = APP_BUTTONS_PATH.read_text(encoding="utf-8")

    screenshot_block = script.split("// Send screenshots first", 1)[1].split(
        "if (!isReactWindowSource)",
        1,
    )[0]
    text_block = script.split("// Then send text (if any)", 1)[1].split(
        "if (!options.preserveInputValue)",
        1,
    )[0]

    assert "request_id: requestId" in screenshot_block
    assert "if (text)" not in screenshot_block
    assert "msg.request_id = requestId" not in screenshot_block
    assert "request_id: requestId" in text_block


def test_deferred_enter_submission_requests_auto_collapse_once_before_queue_flush():
    script = APP_BUTTONS_PATH.read_text(encoding="utf-8")
    public_send_block = script.split("async function sendTextPayload(", 1)[1].split(
        "mod.sendTextPayload = sendTextPayload",
        1,
    )[0]
    deferral_block = public_send_block.split("if (options.skipAvatarInteractionDeferral !== true", 1)[1].split(
        "return sendTextPayloadInternal",
        1,
    )[0]

    assert "var deferredOptions = Object.assign({}, options);" in deferral_block
    assert "requestChatAutoCollapseAfterAcceptedEnter(deferredOptions, deferredOptions.requestId)" in deferral_block
    assert "deferredOptions.autoCollapseAfterEnterRequested = true;" in deferral_block
    assert "queueDeferredTextSubmission(text, deferredOptions);" in deferral_block
    assert deferral_block.index("requestChatAutoCollapseAfterAcceptedEnter") < deferral_block.index(
        "queueDeferredTextSubmission"
    )

    internal_send_block = script.split("async function sendTextPayloadInternal(", 1)[1].split(
        "function shouldAppendLegacyUserMessage()",
        1,
    )[0]
    assert "if (options.autoCollapseAfterEnterRequested !== true)" in internal_send_block
    assert "requestChatAutoCollapseAfterAcceptedEnter(options, requestId);" in internal_send_block


def test_special_enter_submission_paths_request_auto_collapse_only_after_acceptance():
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    submit_block = script.split("function handleComposerSubmit(payload)", 1)[1].split(
        "function prepareCompactHistoryDropSubmit",
        1,
    )[0]

    helper_block = script.split("function requestAutoCollapseAfterAcceptedEnter(detail: ComposerDetail)", 1)[1].split(
        "function handleComposerSubmit(payload)",
        1,
    )[0]
    assert "detail.submitMethod !== 'enter'" in helper_block
    assert "window.nekoChatWindow.requestAutoCollapseAfterEnter({ requestId: detail.requestId });" in helper_block

    cat_block = submit_block.split("if (typeof isCatLocalChatActive", 1)[1].split(
        "var hasAttachments",
        1,
    )[0]
    assert "if (submitCatLocalChatText(detail))" in cat_block
    assert "requestAutoCollapseAfterAcceptedEnter(detail);" in cat_block
    assert cat_block.index("submitCatLocalChatText(detail)") < cat_block.index(
        "requestAutoCollapseAfterAcceptedEnter(detail)"
    )

    icebreaker_block = submit_block.split(
        "if (state.choicePrompt && state.choicePrompt.source === 'new_user_icebreaker')",
        1,
    )[1].split("if (typeof state.onComposerSubmit", 1)[0]
    assert "requestAutoCollapseAfterAcceptedEnter(detail);" in icebreaker_block
    assert icebreaker_block.index("dispatchHostEvent('icebreaker-free-text-submit'") < icebreaker_block.index(
        "requestAutoCollapseAfterAcceptedEnter(detail)"
    )


def test_composer_submit_hands_the_host_send_result_back_to_react():
    # 紧凑条点发送就亮「等她回复」的三个点；宿主没发出去（会话没起来、图片处理失败）时要靠这个返回值收掉
    script = APP_REACT_CHAT_WINDOW_PATH.read_text(encoding="utf-8")
    submit_block = script.split("function handleComposerSubmit(payload)", 1)[1].split(
        "function prepareCompactHistoryDropSubmit",
        1,
    )[0]
    lock_block = submit_block.split("getEffectiveComposerHidden()", 1)[1].split("var requestId", 1)[0]
    assert "return false;" in lock_block
    assert "submitResult = state.onComposerSubmit(detail);" in submit_block
    assert "submitResult = window.appButtons.sendTextPayload(detail.text, {" in submit_block
    after_dispatch = submit_block.split("dispatchHostEvent('submit', detail);", 1)[1]
    assert "return submitResult;" in after_dispatch
    # 串门：过了阶段检查返回的是真正发没发出去的 Promise，原样交回
    visit_block = submit_block.split("isVisitChatActive()", 1)[1].split("new_user_icebreaker", 1)[0]
    assert "return visitResult;" in visit_block
    # 选项模式点选项也走 handleComposerSubmit，结果接着往回交
    galgame_block = script.split("function handleGalgameOptionSelect(option)", 1)[1].split(
        "function handleChoiceSelect",
        1,
    )[0]
    assert "var submitResult = handleComposerSubmit(detail);" in galgame_block
    assert "return submitResult;" in galgame_block


def test_yarn_ball_new_reply_light_is_its_own_not_the_old_cyan_glow():
    # 新回复那一下，毛线球只有自己那一套（拽线头、一圈光、未读小星）；index.css 里给小球图标套的青光不能再叠上去
    index_css = STATIC_INDEX_CSS_PATH.read_text(encoding="utf-8")
    yarn_css = (STATIC_INDEX_CSS_PATH.parent / "chat-yarn-ball.css").read_text(encoding="utf-8")
    unread_icon_selectors = [
        selector.strip()
        for selector in re.findall(r"([^{}]+)\{", re.sub(r"/\*.*?\*/", "", index_css, flags=re.S))
        if "[data-minimized-message-unread]" in selector and ".react-chat-minimized-icon" in selector
    ]
    assert len(unread_icon_selectors) >= 2
    for selector in unread_icon_selectors:
        assert ':not([data-neko-yarn-skin="yarn"])' in selector, selector
    assert "animation: neko-yarn-ping" in yarn_css


def test_hover_bubble_aims_at_the_visible_yarn_ball_body():
    # 网页小球的球身偏左上（右下留给线头）：气泡摆放和尾巴按球身算，不按 51px 外框的中心
    preview = _normalize_contract_ts(
        read_path_or_parts(
            STATIC_INDEX_CSS_PATH.parents[1] / "app" / "app-react-chat-window" / "minimized-message-preview.js"
        )
    )
    place = preview.split("function placePreview()", 1)[1].split("function showPreview(", 1)[0]
    assert "I.getMinimizedBallAnchorRect(handle)" in place
    assert "ballCenter" in place


def _css_rules(css: str) -> list[tuple[str, str]]:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


def test_only_the_yarn_skin_waits_to_hide_while_it_rolls_into_the_cat():
    # 只有毛线球皮会滚进猫怀里：别的皮（旧 full 形态的呼吸灯球）收到「猫在玩毛线」立刻藏
    rules = _css_rules(STATIC_INDEX_CSS_PATH.read_text(encoding="utf-8"))
    delayed = [sel for sel, body in rules if "--neko-yarn-roll-in" in body]
    assert delayed
    for sel in delayed:
        assert '[data-neko-yarn-skin="yarn"]' in sel, sel
        assert '[data-neko-cat1-play-hidden="true"]' in sel, sel


def test_legacy_full_ball_mark_position_outranks_the_default_mark_position():
    # 默认定位的选择器带着 [data-kind]:not([data-kind=""])：旧呼吸灯球那条也要带上，才压得过它（贴右上角）
    rules = _css_rules(STATIC_INDEX_CSS_PATH.read_text(encoding="utf-8"))
    default = [sel for sel, body in rules if ".react-chat-minimized-ask-badge" in sel and "left: 27px" in body]
    legacy = [sel for sel, body in rules if ".is-legacy-full-ball" in sel and ".react-chat-minimized-ask-badge" in sel and "right: -2px" in body]
    assert default and legacy
    for sel in default + legacy:
        assert sel.endswith('.react-chat-minimized-ask-badge[data-kind]:not([data-kind=""])'), sel


def test_compact_drawer_names_the_galgame_toggle_inspiration_in_every_locale():
    # The drawer cell of the GalGame toggle carries a short word for what it gives (ideas for a
    # reply); the hover hint keeps the full "GalGame Mode". The cell fits about 49px of text, so a
    # new word has to be measured in the real page before it goes in here.
    locales_dir = Path(__file__).resolve().parents[2] / "static" / "locales"
    names = {
        path.stem: json.loads(path.read_text(encoding="utf-8"))["chat"]["toolDrawerChoices"]
        for path in sorted(locales_dir.glob("*.json"))
    }
    assert names == {
        "en": "Ideas",
        "es": "Ideas",
        "ja": "着想",
        "ko": "영감",
        "pt": "Ideias",
        "ru": "Идеи",
        "zh-CN": "灵感",
        "zh-TW": "靈感",
    }
