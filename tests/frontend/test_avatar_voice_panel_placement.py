"""Browser regressions for voice menus near viewport and toolbar boundaries."""

import json

import pytest
from playwright.sync_api import Page

from tests.frontend.voice_popover_harness import (
    ROOT,
    install_voice_popover_harness,
)

BUTTON_PARTS = (
    "core.js", "idle-assets-and-question.js", "idle-playground.js",
    "idle-actions-and-audio.js", "idle-drag-and-subactions.js",
    "idle-journey-and-presentation.js", "idle-cat-mind-observations.js",
    "methods-setup.js", "methods-buttons.js", "methods-return.js",
    "methods-state-and-cleanup.js",
)


def _install_toolbar(
    page: Page, *, width=1420, height=786, x=1029, scale=1, pet=False, open_voice=True,
    side="right",
) -> None:
    """Mount the real toolbar with its left edge at ``x``, on ``side`` of the model."""
    install_voice_popover_harness(page, deferred_permission=False)
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate("""({zh, pet}) => {
        document.getElementById('live2d-popup-mic').remove();
        document.body.insertAdjacentHTML('beforeend',
            '<canvas id="live2d-canvas"></canvas><div id="react-chat-window-root"></div>');
        window.isMobileWidth = () => !pet && innerWidth <= 768;
        window.Live2DManager = class {};
        window.t = key => {
            let value = zh;
            for (const part of key.split('.')) value = value?.[part];
            return typeof value === 'string' ? value : key;
        };
        navigator.mediaDevices.getDisplayMedia = () => {};
        const style = document.createElement('style');
        style.textContent = 'body{margin:0;font-family:Segoe UI,Arial;pointer-events:none;overflow:hidden;'
            + '--neko-popup-text:#eee;--neko-popup-text-sub:#bbb;--neko-popup-bg:#444;'
            + '--neko-popup-separator:#777;--neko-popup-hover:#666}';
        document.head.appendChild(style);
    }""", {"zh": json.loads((ROOT / "static/locales/zh-CN.json").read_text(encoding="utf-8")),
           "pet": pet})
    for part in BUTTON_PARTS:
        page.add_script_tag(path=str(ROOT / "static/avatar/avatar-ui-buttons" / part))
    for filename in (
        "static/neko-ui.js",
        "static/avatar/avatar-popup-common.js", "static/avatar/avatar-ui-popup.js",
        "static/avatar/avatar-ui-popup-config.js", "static/live2d/live2d-ui-buttons.js",
    ):
        page.add_script_tag(path=str(ROOT / filename))
    page.evaluate("""({x, scale, side}) => {
        const manager = window.live2dManager = new Live2DManager();
        manager.isLocked = false;
        const configs = manager.getDefaultButtonConfigs();
        // Only the unrelated settings/Agent contents are omitted. The voice
        // toolbar, popup creation, show animation and click handler are real.
        manager.getDefaultButtonConfigs = () => configs.filter(c => c.id === 'mic');
        manager._syncButtonStatesWithGlobalState = () => {};
        const ticks = [];
        manager.pixi_app = { ticker: { add(fn) { ticks.push(fn); }, remove() {} },
            view: document.getElementById('live2d-canvas') };
        // Production puts the toolbar on her outer side, 18% of her width in
        // from the edge, and mirrors it once her centre passes the middle of
        // the screen. Pick a silhouette that lands the toolbar's left edge on
        // x: on her right side a toolbar near the right screen edge means a
        // model wide enough for her centre to stay in the left half.
        window.__setModelBounds = (x, scale, side = 'right') => {
            const height = 576 * scale;
            const centerY = 350 + 144 * scale;
            let left = x - 2;
            let width = 400;
            if (side === 'right') {
                const center = Math.min(x - 128, innerWidth * 0.49);
                width = (x - center) / 0.32;
                left = center - width / 2;
            }
            window.__bounds = { left, right: left + width,
                top: centerY - height / 2, bottom: centerY + height / 2 };
        };
        window.__setModelBounds(x, scale, side);
        manager.setupFloatingButtons({ parent: {}, getBounds: () => window.__bounds });
        window.__toolbarTick = () => ticks.forEach(fn => fn());
        window.__toolbarTick();
        const toolbar = document.getElementById('live2d-floating-buttons');
        for (let i = 1; i < 5; i++) {
            const {btnWrapper, btn} = manager.createButtonElement({ id: 'test-' + i, title: 'test' }, toolbar);
            btnWrapper.appendChild(btn);toolbar.appendChild(btnWrapper);
        }
        toolbar.style.display = 'flex';
        window.__toolbarTick();
        // Every scenario below is described by where the toolbar stands. If the
        // production rule changes, fail here instead of testing another layout.
        const placed = { side: toolbar.dataset.nkSide, left: toolbar.getBoundingClientRect().left };
        if (placed.side !== side || Math.abs(placed.left - x) > 1) {
            throw new Error('toolbar is at ' + JSON.stringify(placed) + ', expected '
                + JSON.stringify({ side, left: x }));
        }
        window.__placements = 0;
        const position = AvatarPopupUI.positionSidePanel;
        AvatarPopupUI.positionSidePanel = (...args) => {
            window.__placements++;return position(...args);
        };
    }""", {"x": x, "scale": scale, "side": side})
    if not open_voice:
        return
    page.locator(".live2d-trigger-btn").click()
    page.locator('[data-neko-mic-main-action="screen"]').wait_for(state="visible")
    page.wait_for_function("""() => {
        const popup = document.getElementById('live2d-popup-mic');
        return getComputedStyle(popup).opacity === '1' && !popup.getAnimations().length
            && !popup.classList.contains('is-positioning');
    }""")


def _open_action(page: Page, key="screen") -> None:
    page.locator(f'[data-neko-mic-main-action="{key}"]').hover()
    page.wait_for_function("""() => {
        const panel = document.querySelector('.neko-mic-subwindow');
        return panel && panel.dataset.placement;
    }""")
    page.evaluate("async()=>{await new Promise(requestAnimationFrame);await new Promise(requestAnimationFrame)}")


def _snapshot(page: Page) -> dict:
    # The panel rises into place when it opens. Measure where it ends up, not
    # a frame of the entry animation.
    page.wait_for_function("""() => {
        const panel = document.querySelector('.neko-mic-subwindow');
        return panel && panel.getAnimations().every(animation => animation.playState === 'finished');
    }""")
    return page.evaluate("""() => {
        const popup = document.getElementById('live2d-popup-mic');
        const panel = document.querySelector('.neko-mic-subwindow');
        const rect = e => {
            const r = e.getBoundingClientRect();
            return {left:r.left, right:r.right, top:r.top, bottom:r.bottom, width:r.width, height:r.height};
        };
        const r = rect(panel);
        const overlap = (a,b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
        const close = panel.querySelector('[aria-label="Close"]').getBoundingClientRect();
        const hit = document.elementFromPoint((close.left+close.right)/2,(close.top+close.bottom)/2);
        return {popup:rect(popup), panel:r, placement:panel.dataset.placement,
            opensLeft:popup.dataset.opensLeft, goLeft:panel.dataset.goLeft,
            hitsButton: [...document.querySelectorAll('[id^="live2d-btn-"], .live2d-trigger-btn')]
                .some(e => {const b=rect(e);return b.width && b.height && overlap(r,b);}),
            closeReachable: !!hit && panel.querySelector('[aria-label="Close"]').contains(hit),
            bodyHeight: panel.querySelector('.neko-mic-subwindow-body').clientHeight,
            errors:window.__voicePopoverTest.capturedErrors};
    }""")


def _assert_usable(result: dict, width: int, height: int) -> None:
    r = result["panel"]
    assert 0 <= r["left"] < r["right"] <= width + 0.5
    assert 0 <= r["top"] < r["bottom"] <= height + 0.5
    # Enough viewport for a whole normal control row, not merely a positive
    # height (the former check accepted the three-pixel compact-body regression).
    assert result["bodyHeight"] >= 36
    assert result["closeReachable"]
    assert not result["hitsButton"]
    assert not result["errors"]


@pytest.mark.frontend
@pytest.mark.parametrize("key", ["screen", "device", "speaker-device"])
@pytest.mark.parametrize("scale", [0.5, 0.75, 1])
@pytest.mark.parametrize("pet", [False, True])
def test_voice_panel_uses_other_side_without_moving_usable_owner(page: Page, key, scale, pet):
    _install_toolbar(page, x=1420 - 391 * scale, scale=scale, pet=pet)
    before = page.locator("#live2d-popup-mic").bounding_box()
    _open_action(page, key)
    result = _snapshot(page)
    assert page.locator("#live2d-popup-mic").bounding_box() == before
    assert result["placement"] == "side"
    assert result["panel"]["right"] < result["popup"]["left"]
    _assert_usable(result, 1420, 786)


@pytest.mark.frontend
@pytest.mark.parametrize("key", ["screen", "device", "speaker-device"])
def test_voice_panel_opens_outward_from_a_mirrored_toolbar(page: Page, key):
    # She stands in the right half, so the toolbar is on her left and both the
    # menu and its panel open further left, away from her.
    _install_toolbar(page, x=900, side="left")
    _open_action(page, key)
    result = _snapshot(page)
    toolbar = page.locator("#live2d-floating-buttons").bounding_box()
    assert result["opensLeft"] == "true"
    assert result["placement"] == "side"
    assert result["panel"]["right"] < result["popup"]["left"]
    assert result["popup"]["right"] < toolbar["x"]
    _assert_usable(result, 1420, 786)


@pytest.mark.frontend
@pytest.mark.parametrize("height", [400, 420, 480, 540])
@pytest.mark.parametrize("key", ["screen", "device", "speaker-device"])
def test_voice_panel_remains_operable_in_short_windows(page: Page, height, key):
    _install_toolbar(page, height=height)
    _open_action(page, key)
    result = _snapshot(page)
    _assert_usable(result, 1420, height)
    assert result["popup"]["bottom"] <= height - 60 + 0.5
    assert result["panel"]["height"] >= 80


@pytest.mark.frontend
def test_popup_direction_is_measured_without_entry_animation(page: Page):
    _install_toolbar(page, x=1103)
    assert page.locator("#live2d-popup-mic").get_attribute("data-opens-left") == "true"
    _open_action(page)
    _assert_usable(_snapshot(page), 1420, 786)


@pytest.mark.frontend
def test_open_voice_panels_follow_toolbar_moves_and_window_resize(page: Page):
    _install_toolbar(page, x=400)
    _open_action(page)
    page.evaluate("__setModelBounds(1029, 1);__toolbarTick()")
    page.wait_for_function("document.querySelector('.neko-mic-subwindow').dataset.goLeft === 'true'")
    _assert_usable(_snapshot(page), 1420, 786)
    page.set_viewport_size({"width": 900, "height": 600})
    page.evaluate("__toolbarTick()")
    page.wait_for_timeout(120)
    result = _snapshot(page)
    _assert_usable(result, 900, 600)
    assert result["popup"]["right"] <= 900
    placements = page.evaluate("window.__placements")
    page.wait_for_timeout(400)
    assert page.evaluate("window.__placements") == placements
    page.locator("#live2d-popup-mic").evaluate("e=>e.remove()")
    page.wait_for_function("!document.querySelector('.neko-mic-subwindow')")
    page.evaluate("__setModelBounds(500, 0.75);__toolbarTick()")
    page.wait_for_timeout(120)
    assert page.evaluate("window.__placements") == placements


@pytest.mark.frontend
def test_device_hover_bridge_allows_transfer_but_not_parking_in_gap(page: Page):
    _install_toolbar(page)
    _open_action(page, "device")
    result = _snapshot(page)
    a, b = result["popup"], result["panel"]
    # The transfer corridor joins the row and the panel. A pause inside it is
    # still a transfer, so the panel outlives the plain leave delay (260 ms).
    gap_x = a["left"] - 6
    gap_y = b["top"] + 20
    page.mouse.move(gap_x, gap_y)
    page.wait_for_timeout(360)
    assert page.locator(".neko-mic-subwindow").count() == 1
    page.mouse.move(b["right"] - 6, gap_y)
    page.wait_for_timeout(360)
    assert page.locator(".neko-mic-subwindow").count() == 1
    # The grace is bounded (900 ms): parking in the gap is not hovering.
    page.mouse.move(gap_x, gap_y)
    page.wait_for_timeout(600)
    assert page.locator(".neko-mic-subwindow").count() == 1
    page.wait_for_function("!document.querySelector('.neko-mic-subwindow')", timeout=1800)
    # Leaving the corridor for a blank area collapses the panel without it.
    _open_action(page, "device")
    page.mouse.move(gap_x, gap_y)
    page.wait_for_timeout(100)
    page.mouse.move(b["right"] - 6, b["bottom"] + 60)
    page.wait_for_function("!document.querySelector('.neko-mic-subwindow')", timeout=600)


@pytest.mark.frontend
def test_device_panel_survives_menu_drift_under_resting_pointer(page: Page):
    _install_toolbar(page)
    _open_action(page, "device")
    # The toolbar keeps gliding under a resting pointer (model breathing and
    # mouse tracking). The synthetic mouseleave caused by that movement must
    # not collapse the panel while the pointer rests on the menu.
    page.evaluate("""() => {
        window.__drift = setInterval(() => {
            const scale = 1 + Math.round(Math.sin(performance.now() / 300)) / 50;
            __setModelBounds(1029, scale);
            __toolbarTick();
        }, 120);
    }""")
    page.wait_for_timeout(2000)
    assert page.locator(".neko-mic-subwindow").count() == 1
    # Parking on menu whitespace also keeps the panel: it follows the menu
    # session, not the single row that opened it.
    page.locator(".mic-gain-container").hover()
    page.wait_for_timeout(600)
    assert page.locator(".neko-mic-subwindow").count() == 1
    page.evaluate("() => clearInterval(window.__drift)")
    # Leaving the menu and panel entirely still collapses it.
    page.mouse.move(1400, 60)
    page.wait_for_function("!document.querySelector('.neko-mic-subwindow')", timeout=1800)


@pytest.mark.frontend
@pytest.mark.parametrize("scale", [0.5, 1, 1.25])
@pytest.mark.parametrize("opens_left,owner_left", [(False, 400), (True, 900), (False, 820)])
def test_adaptive_placement_preserves_existing_usable_side_layout(page: Page, scale, opens_left, owner_left):
    page.set_viewport_size({"width": 1420, "height": 786})
    page.set_content(f'''
        <div id="live2d-floating-buttons" style="transform:scale({scale});width:0;height:0"></div>
        <div id="live2d-popup-mic" data-opens-left="{str(opens_left).lower()}"
          style="position:fixed;left:{owner_left}px;top:120px;width:220px;height:420px"></div>
        <div id="panel" style="position:fixed;width:360px;height:137px;box-sizing:border-box"></div>
    ''')
    page.add_script_tag(path=str(ROOT / "static/avatar/avatar-popup-common.js"))
    result = page.evaluate("""() => {
        const popup = document.getElementById('live2d-popup-mic');
        const panel = document.getElementById('panel');panel._popupElement=popup;
        const snapshot = () => {
            const r=panel.getBoundingClientRect();return [r.left,r.top,r.width,r.height];
        };
        AvatarPopupUI.positionSidePanel(panel,popup,{},false);
        AvatarPopupUI.applySidePanelTransform(panel,'none');
        const before=snapshot();
        AvatarPopupUI.positionSidePanel(panel,popup,{adaptivePlacement:true});
        return {before,after:snapshot()};
    }""")
    assert result["after"] == pytest.approx(result["before"], abs=0.5)


@pytest.mark.frontend
def test_compact_voice_panel_keeps_close_and_last_control_reachable(page: Page):
    install_voice_popover_harness(page, deferred_permission=False)
    page.set_viewport_size({"width": 320, "height": 400})
    page.add_script_tag(path=str(ROOT / "static/avatar/avatar-popup-common.js"))
    page.evaluate("""async () => {
        navigator.mediaDevices.getDisplayMedia=()=>{};
        const popup=document.getElementById('live2d-popup-mic');
        await renderFloatingMicList(popup);
        Object.assign(popup.style,{left:'8px',top:'8px',height:'350px'});
        const button=document.createElement('button');button.id='live2d-btn-mic';
        button.style.cssText='position:fixed;left:240px;top:150px;width:48px;height:48px';
        document.body.appendChild(button);
        window.__voicePopoverTest.action('screen').click();
    }""")
    page.wait_for_function("document.querySelector('.neko-mic-subwindow')?.dataset.placement === 'compact'")
    _assert_usable(_snapshot(page), 320, 400)
    page.locator('[data-neko-browser-screen-share]').click()
    assert page.evaluate("window.__screenToggleCalls") == 1
    page.evaluate("window.__voicePopoverTest.action('device').click()")
    page.locator('.neko-mic-subwindow [aria-label="Close"]').click()
    assert page.locator('.neko-mic-subwindow').count() == 0


@pytest.mark.frontend
@pytest.mark.parametrize("width,height,dpr", [(3840, 2160, 1), (2560, 1440, 1.5),
    (1920, 1080, 2), (1536, 864, 2.5), (1280, 720, 3), (960, 540, 4)])
def test_4k_voice_layouts_are_usable_at_both_right_edge_positions(browser, width, height, dpr):
    with browser.new_context(device_scale_factor=dpr) as context:
        for x in [width - 391, width - 80]:
            page = context.new_page()
            try:
                _install_toolbar(page, width=width, height=height, x=x)
                _open_action(page)
                result = _snapshot(page)
                _assert_usable(result, width, height)
                assert result["placement"] == "side"
            finally:
                page.close()


@pytest.mark.frontend
@pytest.mark.parametrize("scale", [0.5, 1, 1.25])
@pytest.mark.parametrize("box_sizing", ["border-box", "content-box"])
def test_adaptive_height_bounds_include_padding_and_ui_scale(page: Page, scale, box_sizing):
    page.set_viewport_size({"width": 900, "height": 400})
    page.set_content(f'''
        <div id="live2d-floating-buttons" style="transform:scale({scale})"></div>
        <div id="live2d-popup-mic" data-opens-left="false"
          style="position:fixed;left:500px;top:8px;width:220px;height:350px"></div>
        <div id="panel" style="position:fixed;width:360px;height:500px;padding:8px;
          border:1px solid;box-sizing:{box_sizing}">content</div>
    ''')
    page.add_script_tag(path=str(ROOT / "static/avatar/avatar-popup-common.js"))
    result = page.evaluate("""() => {
        const panel=document.getElementById('panel'),popup=document.getElementById('live2d-popup-mic');
        panel._popupElement=popup;
        AvatarPopupUI.positionSidePanel(panel,popup,{adaptivePlacement:true});
        const r=panel.getBoundingClientRect();
        return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,height:r.height};
    }""")
    assert result["left"] >= 8
    assert result["right"] <= 892.5
    assert result["top"] >= 8
    assert result["bottom"] <= 340.5
    assert result["height"] >= 80 * scale


@pytest.mark.frontend
def test_open_voice_panel_tracks_scale_and_late_content_without_a_layout_loop(page: Page):
    _install_toolbar(page, x=1029, scale=0.5)
    _open_action(page)
    page.evaluate("__setModelBounds(1029,1);__toolbarTick()")
    page.wait_for_function("document.querySelector('.neko-mic-subwindow').dataset.nekoUiScale === '1'")
    # Scaling moves the action rows under a stationary mouse. Keep the pointer
    # inside the screen panel so a device-row mouseenter cannot replace the
    # panel whose late content this test is measuring.
    _open_action(page)
    page.locator('.neko-mic-subwindow').hover(position={"x": 20, "y": 20})
    page.locator('[data-neko-sidepanel-content]').evaluate("""body=>{
        const content=document.createElement('div');content.style.cssText='height:700px;flex-shrink:0';
        content.textContent='late sources';body.appendChild(content);
    }""")
    page.wait_for_timeout(120)
    result = _snapshot(page)
    _assert_usable(result, 1420, 786)
    assert result["panel"]["height"] > 300
    count = page.evaluate("window.__placements")
    page.wait_for_timeout(400)
    assert page.evaluate("window.__placements") == count


@pytest.mark.frontend
def test_voice_panels_follow_visual_viewport_changes(page: Page):
    _install_toolbar(page)
    _open_action(page)
    page.evaluate("""()=>{
        const viewport = Object.assign(new EventTarget(),
            {offsetLeft:200,offsetTop:50,width:1000,height:500});
        Object.defineProperty(window,'visualViewport',{value:viewport,configurable:true});
        // Re-render so listeners attach to the new viewport test double.
        return renderFloatingMicList();
    }""")
    _open_action(page)
    page.wait_for_timeout(80)
    result = _snapshot(page)
    _assert_usable(result, 1200, 550)
    assert result["panel"]["left"] >= 208
    assert result["panel"]["top"] >= 58
    page.evaluate("visualViewport.height=400;visualViewport.dispatchEvent(new Event('resize'))")
    page.wait_for_timeout(80)
    result = _snapshot(page)
    assert result["panel"]["bottom"] <= 450
    assert result["popup"]["top"] >= 58
    assert result["popup"]["bottom"] <= 390.5


@pytest.mark.frontend
def test_compact_screen_header_with_long_translation_keeps_close_reachable(page: Page):
    install_voice_popover_harness(page, deferred_permission=False)
    page.set_viewport_size({"width": 320, "height": 400})
    page.add_script_tag(path=str(ROOT / "static/avatar/avatar-popup-common.js"))
    page.evaluate("""async()=>{
        window.getDesktopCaptureProvider=()=>({getSources(){},sourceEnumerationMayPrompt:false});
        window.t=key=>key==='app.screenSource.rememberWindow' ? 'Remember the previously selected window '.repeat(4) : key;
        const popup=window.__voicePopoverTest.popup();
        await renderFloatingMicList(popup);
        Object.assign(popup.style,{left:'8px',top:'8px',height:'350px'});
        const button=document.createElement('button');button.id='live2d-btn-mic';
        button.style.cssText='position:fixed;left:240px;top:150px;width:48px;height:48px';
        document.body.appendChild(button);
        window.__voicePopoverTest.action('screen').click();
    }""")
    page.wait_for_function("document.querySelector('.neko-mic-subwindow')?.dataset.placement === 'compact'")
    _assert_usable(_snapshot(page), 320, 400)
    page.locator('.neko-mic-subwindow [aria-label="Close"]').click()
    assert page.locator('.neko-mic-subwindow').count() == 0


@pytest.mark.frontend
@pytest.mark.parametrize("source,expected_left", [("niri:test", 1252), ("power-save:test", 728)])
def test_adaptive_option_uses_crop_source_for_placement(page: Page, source, expected_left):
    page.set_viewport_size({"width": 400, "height": 400})
    page.set_content('''
        <div id="live2d-popup-mic" data-opens-left="true"
          style="position:fixed;left:20px;top:20px;width:220px;height:300px"></div>
        <div id="panel" style="position:fixed;width:280px;height:120px"></div>
    ''')
    page.evaluate("""source=>{
        window.__nekoNiriPetPhysicalCrop={isActive:()=>true,
            getState:()=>({source,virtualBounds:{width:1920,height:1080}}),
            toVirtualRect:r=>({...r,x:r.x+1000,y:r.y+100})};
    }""", source)
    page.add_script_tag(path=str(ROOT / "static/avatar/avatar-popup-common.js"))
    result = page.evaluate("""()=>{
        const popup=document.getElementById('live2d-popup-mic'),panel=document.getElementById('panel');
        panel._popupElement=popup;
        AvatarPopupUI.positionSidePanel(panel,popup,{adaptivePlacement:true},false);
        return {left:parseFloat(panel.style.left),top:parseFloat(panel.style.top),
            crop:panel.dataset.niriPhysicalCropPositioned,down:panel.dataset.goDown};
    }""")
    assert result == {"left": expected_left, "top": 120, "crop": "true", "down": "false"}


@pytest.mark.frontend
@pytest.mark.parametrize("active", [False, True])
def test_popup_uses_virtual_bounds_only_for_active_niri_crop(page: Page, active):
    page.set_viewport_size({"width": 400, "height": 400})
    page.set_content('''
        <div style="position:fixed;left:300px;top:20px;width:48px;height:48px">
          <button id="live2d-btn-mic" style="width:48px;height:48px"></button>
          <div id="live2d-popup-mic" style="position:absolute;width:220px;height:120px;
            transform:translateX(-10px)"></div>
        </div>
    ''')
    page.evaluate("""active=>{
        window.__virtualRectCalls=0;
        window.__nekoNiriPetPhysicalCrop={isActive:()=>active,
            getState:()=>({virtualBounds:{width:1920,height:1080}}),
            toVirtualRect:r=>{window.__virtualRectCalls++;return {...r,x:r.x+1000,y:r.y+100}}};
    }""", active)
    page.add_script_tag(path=str(ROOT / "static/avatar/avatar-popup-common.js"))
    result = page.evaluate("""()=>{
        const popup=document.getElementById('live2d-popup-mic');
        const position=AvatarPopupUI.positionPopup(popup,{buttonId:'mic'});
        return {opensLeft:position.opensLeft,usedVirtualRect:window.__virtualRectCalls>0};
    }""")
    assert result == {"opensLeft": not active, "usedVirtualRect": active}


@pytest.mark.frontend
# 164px is the shortest window that holds the wrapped header and one 36px row.
@pytest.mark.parametrize("width,height", [(240, 164), (260, 164), (240, 180), (280, 180)])
def test_compact_panel_remeasures_wrapped_header_and_relaxes_footer(page: Page, width, height):
    install_voice_popover_harness(page, deferred_permission=False)
    page.set_viewport_size({"width": width, "height": height})
    page.add_script_tag(path=str(ROOT / "static/avatar/avatar-popup-common.js"))
    page.evaluate("""async ({zh,width,height})=>{
        window.t=key=>{let value=zh;for(const part of key.split('.'))value=value?.[part];
            return typeof value==='string'?value:key};
        window.getDesktopCaptureProvider=()=>({getSources(){},sourceEnumerationMayPrompt:false});
        const popup=window.__voicePopoverTest.popup();await renderFloatingMicList(popup);
        Object.assign(popup.style,{left:'8px',top:'8px',height:'132px'});
        const button=document.createElement('button');button.id='live2d-btn-mic';
        button.style.cssText=`position:fixed;left:${width-80}px;top:8px;width:72px;height:${height-16}px`;
        document.body.appendChild(button);window.__voicePopoverTest.action('screen').click();
    }""", {"zh": json.loads((ROOT / "static/locales/zh-CN.json").read_text(encoding="utf-8")),
           "width": width, "height": height})
    page.wait_for_function("document.querySelector('.neko-mic-subwindow')?.dataset.placement === 'compact'")
    _assert_usable(_snapshot(page), width, height)
    # The taller wrapped title remains visible while the body exposes a whole
    # control row. Both the body input and close action still accept real input.
    field = page.locator('.neko-mic-subwindow .screen-source-title-filter')
    field.fill('Editor')
    assert field.input_value() == 'Editor'
    page.locator('.neko-mic-subwindow [aria-label="Close"]').click()
    assert page.locator('.neko-mic-subwindow').count() == 0


def _use_native_scrollbars(page: Page) -> None:
    # The floating scrollbar (neko-ui.js) measures whatever scrolls under the
    # pointer, this menu included, on its own schedule. The scan tests below are
    # about the voice panel's layout tracking, so keep that other reader out.
    page.evaluate("document.documentElement.dataset.nkScrollbar = 'native'")


@pytest.mark.frontend
def test_meter_and_hover_paint_updates_do_not_scan_layout(page: Page):
    _install_toolbar(page)
    _use_native_scrollbars(page)
    _open_action(page)
    page.wait_for_timeout(300)
    result = page.evaluate("""async()=>{
        const popup=document.getElementById('live2d-popup-mic');
        const read=popup.getBoundingClientRect.bind(popup);
        let reads=0;popup.getBoundingClientRect=()=>{reads++;return read()};
        const before=window.__placements;
        const meter=document.getElementById('mic-volume-bar-fill');
        const status=document.getElementById('mic-volume-status');
        const row=document.querySelector('[data-neko-mic-main-action-row="screen"]');
        for(let i=0;i<30;i++){
            meter.style.width=i+'%';status.textContent='level '+i;
            row.style.background=i%2?'#555':'#666';
            await new Promise(requestAnimationFrame);
        }
        await new Promise(requestAnimationFrame);await new Promise(requestAnimationFrame);
        delete popup.getBoundingClientRect;
        return {reads,placements:window.__placements-before};
    }""")
    assert result == {"reads": 0, "placements": 0}


@pytest.mark.frontend
def test_popup_layout_subscription_cancels_queued_work_and_is_idempotent(page: Page):
    page.set_content('<div id="popup" style="display:flex;opacity:1;width:220px;height:100px"></div>')
    page.add_script_tag(path=str(ROOT / 'static/avatar/avatar-popup-common.js'))
    result = page.evaluate("""async()=>{
        const popup=document.getElementById('popup');let callbacks=0,reads=0;
        const read=popup.getBoundingClientRect.bind(popup);
        popup.getBoundingClientRect=()=>{reads++;return read()};
        const observer=AvatarPopupUI.observePopupLayout(popup,()=>{callbacks++});
        observer.disconnect();observer.disconnect();
        popup.style.width='240px';window.dispatchEvent(new Event('resize'));
        await new Promise(requestAnimationFrame);await new Promise(requestAnimationFrame);
        return {callbacks,reads};
    }""")
    assert result == {"callbacks": 0, "reads": 0}


@pytest.mark.frontend
def test_other_toolbar_content_does_not_rescan_buttons(page: Page):
    _install_toolbar(page)
    _use_native_scrollbars(page)
    _open_action(page)
    page.wait_for_timeout(300)
    result = page.evaluate("""async()=>{
        const toolbar=document.getElementById('live2d-floating-buttons');
        const popup=document.getElementById('live2d-popup-mic');
        const other=document.createElement('div');toolbar.appendChild(other);
        const query=toolbar.querySelectorAll.bind(toolbar),read=popup.getBoundingClientRect.bind(popup);
        let scans=0,reads=0;
        toolbar.querySelectorAll=(selector)=>{scans++;return query(selector)};
        popup.getBoundingClientRect=()=>{reads++;return read()};
        for(let i=0;i<30;i++){other.textContent='status '+i;await new Promise(requestAnimationFrame)}
        await new Promise(requestAnimationFrame);
        const unrelated={scans,reads};
        const button=document.createElement('button');button.id='live2d-btn-new';
        other.appendChild(button);
        await new Promise(requestAnimationFrame);await new Promise(requestAnimationFrame);
        const addedScans=scans;scans=0;
        button.remove();await new Promise(requestAnimationFrame);await new Promise(requestAnimationFrame);
        delete toolbar.querySelectorAll;delete popup.getBoundingClientRect;
        return {unrelated,addedScans,removedScans:scans};
    }""")
    assert result == {"unrelated": {"scans": 0, "reads": 0}, "addedScans": 1, "removedScans": 1}


@pytest.mark.frontend
def test_compact_search_measures_each_width_once(page: Page):
    page.set_viewport_size({"width": 320, "height": 400})
    page.set_content('''<div id="live2d-popup-mic" data-opens-left="false"
      style="position:fixed;left:8px;top:8px;width:220px;height:350px"></div>
      <div id="panel" style="position:fixed;width:360px;height:500px;padding:8px;
      box-sizing:border-box;max-height:420px">content</div>''')
    page.add_script_tag(path=str(ROOT / 'static/avatar/avatar-popup-common.js'))
    result = page.evaluate("""()=>{
        for(let i=0;i<10;i++){
            const b=document.createElement('button');b.id='live2d-btn-'+i;
            b.style.cssText=`position:fixed;left:${240+i%3*15}px;top:${8+i*36}px;width:48px;height:28px`;
            document.body.appendChild(b);
        }
        const panel=document.getElementById('panel');panel._popupElement=document.getElementById('live2d-popup-mic');
        const read=panel.getBoundingClientRect.bind(panel),widths=[];
        panel.getBoundingClientRect=()=>{widths.push(panel.style.maxWidth);return read()};
        AvatarPopupUI.positionSidePanel(panel,panel._popupElement,{adaptivePlacement:true},false);
        return {placement:panel.dataset.placement,reads:widths.length,unique:new Set(widths).size};
    }""")
    assert result["placement"] == "compact"
    assert result["reads"] == result["unique"]


@pytest.mark.frontend
def test_preserved_popup_direction_uses_normal_right_margin(page: Page):
    page.set_viewport_size({"width": 900, "height": 600})
    page.set_content('''<div style="position:fixed;left:610px;top:20px;width:48px">
      <button id="live2d-btn-mic" style="width:48px;height:48px"></button>
      <div id="live2d-popup-mic" data-opens-left="false" style="position:absolute;
        left:100%;margin-left:8px;width:220px;height:120px"></div></div>''')
    page.add_script_tag(path=str(ROOT / 'static/avatar/avatar-popup-common.js'))
    result = page.evaluate("""()=>{
        const popup=document.getElementById('live2d-popup-mic');
        const preserved=AvatarPopupUI.positionPopup(popup,{buttonId:'mic',preserveDirection:true});
        const fresh=AvatarPopupUI.positionPopup(popup,{buttonId:'mic'});
        return {preserved:preserved.opensLeft,fresh:fresh.opensLeft};
    }""")
    assert result == {"preserved": True, "fresh": True}


@pytest.mark.frontend
def test_adaptive_exit_motion_tracks_placement(page: Page):
    _install_toolbar(page)
    result = page.evaluate("""()=>['above','below','compact','side'].map(placement=>{
        const panel=document.createElement('div');
        Object.assign(panel.dataset,{placement,goDown:String(placement==='below'),goLeft:'true'});
        return getAvatarSidePanelExitMotion(panel);
    })""")
    assert result == ['translateY(6px)', 'translateY(-6px)', 'none', 'translateX(6px)']

@pytest.mark.frontend
@pytest.mark.parametrize('key', ['Enter', 'Space', 'ArrowRight', 'mouse'])
def test_character_side_panel_supports_keyboard_navigation_and_emote_entry(page: Page, key):
    _install_toolbar(page, open_voice=False)
    page.evaluate("""() => {
        const manager = live2dManager;
        const parent = manager._createSettingsMenuButton({id:'character', label:'Character'});
        parent.id = 'keyboard-character-anchor';
        parent.style.cssText += ';position:fixed;left:40px;top:300px;pointer-events:auto';
        const before = document.createElement('button');
        before.id = 'before-character'; before.textContent = 'Before';
        document.body.append(before, parent);
        const panel = manager._createCharacterSettingsSidePanel();
        panel._anchorElement = parent;
        manager._attachSidePanelHover(parent, panel);
        window.__keyboardPanel = panel;
        window.__keyboardOpened = [];
        window.openOrFocusWindow = (url, name) => { window.__keyboardOpened.push({url,name}); };
    }""")
    parent = page.locator('#keyboard-character-anchor')
    if key == 'mouse':
        parent.hover()
        page.locator('#live2d-sidepanel-emote-maker').click()
        assert page.evaluate('window.__keyboardOpened') == [{'url':'/emote_maker', 'name':'neko_emote_maker'}]
        return
    page.locator('#before-character').focus()
    page.keyboard.press('Tab')
    assert parent.evaluate('node => node === document.activeElement')
    parent.press(key)
    page.wait_for_function("document.activeElement?.id === 'live2d-sidepanel-general'")
    # Focus must keep the panel open after the hover-collapse interval.
    parent.hover()
    page.mouse.move(1350, 740)
    page.wait_for_timeout(500)
    assert page.evaluate("getComputedStyle(window.__keyboardPanel).display") == 'flex'
    page.keyboard.press('Tab')
    assert page.evaluate('document.activeElement.id') == 'live2d-sidepanel-emote-maker'
    page.keyboard.press('Enter')
    assert page.evaluate('window.__keyboardOpened') == [{'url':'/emote_maker', 'name':'neko_emote_maker'}]
    page.keyboard.press('Escape')
    assert page.evaluate('document.activeElement.id') == 'keyboard-character-anchor'
    page.wait_for_function("getComputedStyle(window.__keyboardPanel).display === 'none'")


@pytest.mark.frontend
@pytest.mark.parametrize('toggle_id', ['proactive-chat', 'proactive-vision', 'visit-enabled'])
@pytest.mark.parametrize('key', ['Enter', 'Space', 'ArrowRight'])
def test_side_panel_switch_keeps_its_activation_keys(page: Page, toggle_id, key):
    _install_toolbar(page, open_voice=False)
    before = page.evaluate("""id => {
        Object.assign(window, {proactiveChatEnabled:false, proactiveVisionEnabled:false, visitEnabled:false});
        window.__settingSaves = 0;
        window.saveNEKOSettings = () => { window.__settingSaves += 1; };
        window.acquireProactiveVisionAfterUserEnable = () => {};
        const manager = live2dManager;
        const toggle = manager._createSettingsToggleItem({id, label:id, inverted:id==='proactive-vision'});
        toggle.id = 'review-side-switch';
        toggle.style.cssText += ';position:fixed;left:40px;top:300px;pointer-events:auto';
        document.body.append(toggle);
        const panel = manager._createSidePanelContainer();
        panel._anchorElement = toggle;
        const button = document.createElement('button');
        button.id = 'review-switch-detail'; button.textContent = 'Detail';
        panel.append(button); document.body.append(panel);
        manager._attachSidePanelHover(toggle, panel);
        window.__reviewSwitchPanel = panel;
        return toggle.querySelector('input').checked;
    }""", toggle_id)
    switch = page.locator('#review-side-switch')
    switch.focus()
    switch.press(key)
    after = page.evaluate("""() => ({
        checked:document.querySelector('#review-side-switch input').checked,
        saves:window.__settingSaves, focused:document.activeElement.id,
        panel:getComputedStyle(window.__reviewSwitchPanel).display,
    })""")
    if key == 'ArrowRight':
        assert after['checked'] == before and after['saves'] == 0, after
        assert after['focused'] == 'review-switch-detail' and after['panel'] == 'flex', after
        page.keyboard.press('Escape')
        assert page.evaluate('document.activeElement.id') == 'review-side-switch'
    else:
        assert after['checked'] != before and after['saves'] == 1, after
        assert after['focused'] == 'review-side-switch' and after['panel'] == 'none', after


@pytest.mark.frontend
@pytest.mark.parametrize('clicked', ['anchor', 'panel'])
def test_mouse_focus_does_not_keep_a_side_panel_open_after_pointer_leaves(page: Page, clicked):
    _install_toolbar(page, open_voice=False)
    page.evaluate("""target => {
        const manager = live2dManager;
        window.saveNEKOSettings = () => {};
        const anchor = target === 'anchor'
            ? manager._createSettingsToggleItem({id:'visit-enabled',label:'Visit'})
            : manager._createMenuItem({id:'review-hover',label:'Settings'});
        anchor.id = 'review-hover-anchor';
        anchor.style.cssText += ';position:fixed;left:40px;top:300px;pointer-events:auto';
        document.body.append(anchor);
        const panel = manager._createSidePanelContainer();
        panel._anchorElement = anchor;
        const control = manager._createSettingsToggleItem({id:'merge-messages',label:'Merge'});
        control.id = 'review-hover-control'; panel.append(control);
        document.body.append(panel);
        manager._attachSidePanelHover(anchor, panel);
        window.__reviewHoverPanel = panel;
    }""", clicked)
    page.locator('#review-hover-anchor').hover()
    page.wait_for_function("getComputedStyle(window.__reviewHoverPanel).opacity === '1'")
    control = page.locator('#review-hover-anchor' if clicked == 'anchor' else '#review-hover-control')
    control.click()
    assert control.evaluate('node => node === document.activeElement')
    page.mouse.move(1350, 740)
    page.wait_for_function("getComputedStyle(window.__reviewHoverPanel).display === 'none'", timeout=5000)
