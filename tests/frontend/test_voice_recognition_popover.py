import pytest
from playwright.sync_api import Page

from tests.frontend.voice_popover_harness import (
    APP_SCREEN,
    DESKTOP_CAPTURE_PROVIDER,
    NEKO_UI,
    ROOT,
    VOICE_POPOVER_GLOBAL_LISTENERS,
    VOICE_POPOVER_RETIRED_LISTENERS,
    extract_device_change_source,
    extract_voice_settings_pending_source,
    install_voice_popover_harness,
)


@pytest.mark.frontend
def test_overlapping_voice_popover_renders_keep_one_owned_instance(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=True)

    result = page.evaluate(
        """async () => {
            const popup = window.__voicePopoverTest.popup();
            const first = window.renderFloatingMicList(popup);
            const second = window.renderFloatingMicList(popup);
            if (window.__voicePopoverTest.pendingPermissions() !== 2) {
                throw new Error('expected two pending permission requests');
            }
            window.__voicePopoverTest.resolvePermissions();
            const renderResults = await Promise.all([first, second]);
            const afterOverlap = {
                renderResults,
                panels: window.__voicePopoverTest.panels(),
                deviceActions: document.querySelectorAll(
                    '[data-neko-mic-main-action="device"]'
                ).length,
                capturedErrors: [...window.__voicePopoverTest.capturedErrors],
                listenerBalance: { ...window.__voicePopoverTest.listenerBalance },
            };
            const third = await window.renderFloatingMicList(popup);
            window.__voicePopoverTest.action('device').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const panel = window.__voicePopoverTest.panel('device');
            return {
                afterOverlap,
                third,
                panelsAfterRerender: window.__voicePopoverTest.panels(),
                panelOwner: panel?.getAttribute('data-neko-sidepanel-owner'),
                panelIsSidePanel: panel?.hasAttribute('data-neko-sidepanel'),
                panelActionKey: panel?.getAttribute('data-neko-mic-action-key'),
                listenerBalanceAfterRerender: {
                    ...window.__voicePopoverTest.listenerBalance,
                },
            };
        }"""
    )

    assert result["afterOverlap"]["renderResults"] == [False, True]
    assert not result["afterOverlap"]["capturedErrors"]
    assert result["afterOverlap"]["panels"] == 0
    assert result["afterOverlap"]["deviceActions"] == 1
    assert result["third"] is True
    assert result["panelsAfterRerender"] == 1
    assert result["panelOwner"] == "live2d-popup-mic"
    assert result["panelIsSidePanel"] is True
    assert result["panelActionKey"] == "device"

    expected_global_listeners = {
        key: 1 for key in VOICE_POPOVER_GLOBAL_LISTENERS
    }
    assert {
        key: value
        for key, value in result["afterOverlap"]["listenerBalance"].items()
        if value
    } == expected_global_listeners
    assert {
        key: value
        for key, value in result["listenerBalanceAfterRerender"].items()
        if value
    } == expected_global_listeners
    # The former speech-recognition row's listeners are gone with the row.
    for snapshot in (
        result["afterOverlap"]["listenerBalance"],
        result["listenerBalanceAfterRerender"],
    ):
        assert all(
            not snapshot.get(key) for key in VOICE_POPOVER_RETIRED_LISTENERS
        )


@pytest.mark.frontend
def test_stale_voice_popover_failure_cannot_clear_new_render(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=True)

    result = page.evaluate(
        """async () => {
            const popup = window.__voicePopoverTest.popup();
            const first = window.renderFloatingMicList(popup);
            const second = window.renderFloatingMicList(popup);
            window.__voicePopoverTest.resolvePermission(1);
            const secondResult = await second;
            const currentMarkup = popup.innerHTML;
            console.warn = () => {
                throw new Error('forced permission failure');
            };
            window.__voicePopoverTest.rejectPermission(0);
            const firstResult = await first;
            return {
                firstResult,
                secondResult,
                markupPreserved: popup.innerHTML === currentMarkup,
                errors: [...window.__voicePopoverTest.capturedErrors],
            };
        }"""
    )

    assert result == {
        "firstResult": False,
        "secondResult": True,
        "markupPreserved": True,
        "errors": [],
    }


@pytest.mark.frontend
def test_hung_core_capability_refresh_does_not_block_microphone_popup(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            window.__voicePopoverTest.state.coreApiSupportsIndependentAsr = null;
            const refreshCalls = [];
            window.refreshCoreApiCapability = (options) => {
                refreshCalls.push(options);
                return new Promise(() => {});
            };
            const popup = window.__voicePopoverTest.popup();
            return Promise.race([
                window.renderFloatingMicList(popup).then(async (rendered) => {
                    const panelsBeforeOpen = window.__voicePopoverTest.panels();
                    window.__voicePopoverTest.action('device').click();
                    await new Promise((resolve) => setTimeout(resolve, 0));
                    return {
                        rendered,
                        refreshCalls,
                        panelsBeforeOpen,
                        panelsAfterOpen: window.__voicePopoverTest.panels(),
                    };
                }),
                new Promise((resolve) => setTimeout(
                    () => resolve({ timedOut: true }),
                    250
                )),
            ]);
        }"""
    )

    # The render still kicks off one background capability refresh, and a hung
    # refresh neither blocks the render nor opening a subwindow.
    assert result == {
        "rendered": True,
        "refreshCalls": [{"force": True}],
        "panelsBeforeOpen": 0,
        "panelsAfterOpen": 1,
    }


@pytest.mark.frontend
def test_current_voice_popover_failure_disposes_owned_portal(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            const popup = window.__voicePopoverTest.popup();
            window.__voicePopoverTest.failMicVolumeVisualization();
            const rendered = await window.renderFloatingMicList(popup);
            return {
                rendered,
                panels: window.__voicePopoverTest.panels(),
                errorText: popup.textContent,
                listenerBalance: {
                    ...window.__voicePopoverTest.listenerBalance,
                },
            };
        }"""
    )

    assert result["rendered"] is True
    assert result["panels"] == 0
    assert result["errorText"] == "microphone.loadFailed"
    assert not {
        key: value
        for key, value in result["listenerBalance"].items()
        if value
    }


@pytest.mark.frontend
def test_voice_popover_setup_failure_disposes_registered_listeners(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            const popup = window.__voicePopoverTest.popup();
            // The last listener the panel registers: by then the earlier ones
            // (screen-source-changed, ...) are in place and must be undone.
            window.__voicePopoverTest.failVoiceControlsSetupOn(
                'neko:speaker-device-changed'
            );
            const rendered = await window.renderFloatingMicList(popup);
            return {
                rendered,
                panels: window.__voicePopoverTest.panels(),
                errorText: popup.textContent,
                listenerBalance: {
                    ...window.__voicePopoverTest.listenerBalance,
                },
            };
        }"""
    )

    assert result["rendered"] is True
    assert result["panels"] == 0
    assert result["errorText"] == "microphone.loadFailed"
    assert not {
        key: value
        for key, value in result["listenerBalance"].items()
        if value
    }


@pytest.mark.frontend
def test_voice_popover_disposes_when_popup_host_is_removed(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            const popup = window.__voicePopoverTest.popup();
            await window.renderFloatingMicList(popup);
            window.__voicePopoverTest.action('device').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const panelsBeforeRemoval = window.__voicePopoverTest.panels();
            popup.remove();
            await Promise.resolve();
            await new Promise((resolve) => setTimeout(resolve, 0));
            return {
                panelsBeforeRemoval,
                panels: window.__voicePopoverTest.panels(),
                listenerBalance: { ...window.__voicePopoverTest.listenerBalance },
            };
        }"""
    )

    assert result["panelsBeforeRemoval"] == 1
    assert result["panels"] == 0
    assert not {
        key: value
        for key, value in result["listenerBalance"].items()
        if value
    }


@pytest.mark.frontend
def test_voice_device_and_screen_actions_share_one_owned_subwindow(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            const test = window.__voicePopoverTest;
            await window.renderFloatingMicList(test.popup());

            async function openAndSnapshot(key) {
                test.action(key).click();
                await new Promise((resolve) => setTimeout(resolve, 0));
                const panels = Array.from(test.ownedPanels());
                return {
                    count: panels.length,
                    actionKey: panels[0]?.getAttribute(
                        'data-neko-mic-action-key'
                    ),
                    owner: panels[0]?.getAttribute(
                        'data-neko-sidepanel-owner'
                    ),
                    sidePanel: panels[0]?.hasAttribute('data-neko-sidepanel'),
                };
            }

            const device = await openAndSnapshot('device');
            const speaker = await openAndSnapshot('speaker-device');
            const screen = await openAndSnapshot('screen');
            // Back from the screen panel (which is cached, not removed) to a
            // light panel: still exactly one owned subwindow.
            const deviceAgain = await openAndSnapshot('device');
            const closeButton = test.ownedPanels()[0].querySelector(
                'button[aria-label="Close"]'
            );
            closeButton.click();
            return {
                device,
                speaker,
                screen,
                deviceAgain,
                panelsAfterClose: test.ownedPanels().length,
            };
        }"""
    )

    assert result["deviceAgain"] == {
        "count": 1,
        "actionKey": "device",
        "owner": "live2d-popup-mic",
        "sidePanel": True,
    }
    assert result["device"] == {
        "count": 1,
        "actionKey": "device",
        "owner": "live2d-popup-mic",
        "sidePanel": True,
    }
    assert result["speaker"] == {
        "count": 1,
        "actionKey": "speaker-device",
        "owner": "live2d-popup-mic",
        "sidePanel": True,
    }
    assert result["screen"] == {
        "count": 1,
        "actionKey": "screen",
        "owner": "live2d-popup-mic",
        "sidePanel": True,
    }
    assert result["panelsAfterClose"] == 0


@pytest.mark.frontend
@pytest.mark.parametrize("capability", [False, True, "browser"])
def test_screen_source_hover_defers_prompting_enumeration(
    page: Page, capability: bool | str,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    # Desktop shells may inject their bridge after the menu was rendered.
    page.evaluate(
        """(capability) => {
            window.getDesktopCaptureProvider = () => capability === 'browser'
                ? null : { getSources() {}, sourceEnumerationMayPrompt: capability };
        }""",
        capability,
    )
    # Unflagged providers are covered per platform by the tests below.
    prompting = capability is True
    action = page.locator('[data-neko-mic-main-action="screen"]')
    action.hover()
    page.wait_for_function("window.__screenRenderOptions.length === 1")
    # Every row expands on hover; only prompting providers wait for a click.
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    assert page.evaluate("window.__screenRenderOptions") == [
        {"deferEnumeration": prompting}
    ]
    load = page.locator("[data-neko-screen-source-deferred-load]")
    assert load.count() == (1 if prompting else 0)

    action.click()
    expected = [{"deferEnumeration": prompting}]
    if prompting:
        expected.append({"deferEnumeration": False})
    page.wait_for_function(
        "window.__screenRenderOptions.length === %d" % len(expected)
    )
    assert page.evaluate("window.__screenRenderOptions") == expected
    assert page.locator(".screen-source-title-filter").count() == 1
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    assert page.evaluate("window.__screenToggleCalls") == 0


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("capability", "platform", "prompting"),
    [
        # Legacy bridges without the flag: only Linux may show a portal.
        (None, "Macintosh; Intel Mac OS X 14_0", False),
        (None, "Windows NT 10.0; Win64; x64", False),
        (None, "X11; Linux x86_64", True),
        (None, "Linux; Android 14; Pixel 8", False),
        # An explicit flag always wins over the platform guess.
        (True, "Macintosh; Intel Mac OS X 14_0", True),
        (False, "X11; Linux x86_64", False),
    ],
)
def test_screen_source_hover_infers_legacy_provider_prompting(
    page: Page, capability: bool | None, platform: str, prompting: bool,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """([capability, platform]) => {
            Object.defineProperty(navigator, 'userAgent', {
                configurable: true,
                value: 'Mozilla/5.0 (' + platform + ') AppleWebKit/537.36 Chrome/130 Safari/537.36',
            });
            window.getDesktopCaptureProvider = () => {
                const provider = { getSources() {} };
                if (capability !== null) {
                    provider.sourceEnumerationMayPrompt = capability;
                }
                return provider;
            };
        }""",
        [capability, platform],
    )
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    page.locator('[data-neko-mic-main-action="screen"]').hover()
    page.wait_for_function("window.__screenRenderOptions.length === 1")
    assert page.evaluate("window.__screenRenderOptions") == [
        {"deferEnumeration": prompting}
    ]
    load = page.locator("[data-neko-screen-source-deferred-load]")
    assert load.count() == (1 if prompting else 0)
    assert page.locator(".screen-source-title-filter").count() == (
        0 if prompting else 1
    )
    assert page.evaluate("window.__screenToggleCalls") == 0


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("platform", "prompting"),
    [
        ("Macintosh; Intel Mac OS X 14_0", False),
        ("Windows NT 10.0; Win64; x64", False),
        ("X11; Linux x86_64", True),
    ],
)
def test_legacy_provider_hover_runs_real_source_enumeration(
    page: Page, platform: str, prompting: bool,
) -> None:
    """Hover drives the real app-screen.js list against an unflagged bridge."""
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """(platform) => {
            Object.defineProperty(navigator, 'userAgent', {
                configurable: true,
                value: 'Mozilla/5.0 (' + platform + ') AppleWebKit/537.36 Chrome/130 Safari/537.36',
            });
            const storedValues = new Map();
            Object.defineProperty(window, 'localStorage', {
                configurable: true,
                value: {
                    getItem: (key) => (storedValues.has(key) ? storedValues.get(key) : null),
                    setItem: (key, value) => { storedValues.set(key, String(value)); },
                    removeItem: (key) => { storedValues.delete(key); },
                },
            });
            window.appUtils.isMobile = () => false;
            window.appConst.SCREEN_SOURCE_THUMBNAIL_TIMEOUT = 15000;
            window.safeT = (_key, fallback) => fallback;
            window.__getSourcesCalls = [];
            const emptyThumbnail = { isEmpty: () => true, toDataURL: () => '' };
            // A bridge from before sourceEnumerationMayPrompt existed.
            window.electronDesktopCapturer = {
                getSources(options) {
                    window.__getSourcesCalls.push(options);
                    return Promise.resolve([
                        { id: 'screen:1', name: 'Entire Screen', display_id: '1', thumbnail: emptyThumbnail },
                        { id: 'window:2', name: 'Editor', display_id: '', thumbnail: emptyThumbnail },
                    ]);
                },
            };
        }""",
        platform,
    )
    page.add_script_tag(path=str(NEKO_UI))
    page.add_script_tag(path=str(DESKTOP_CAPTURE_PROVIDER))
    page.add_script_tag(path=str(APP_SCREEN))
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )

    page.locator('[data-neko-mic-main-action="screen"]').hover()
    panel = page.locator(
        '.neko-mic-subwindow[data-neko-mic-action-key="screen"]'
    )
    load = panel.locator("[data-neko-screen-source-deferred-load]")
    options = panel.locator(".screen-source-option")
    if prompting:
        load.wait_for()
        assert page.evaluate("window.__getSourcesCalls.length") == 0
        assert options.count() == 0
        load.click()

    options.first.wait_for()
    assert options.count() == 2
    if prompting:
        # A second getSources would reopen the portal on Wayland; the
        # thumbnail phase must reuse the first enumeration.
        page.wait_for_timeout(200)
        assert page.evaluate("window.__getSourcesCalls.length") == 1
    else:
        # Names first, then one cached thumbnail batch.
        page.wait_for_function("window.__getSourcesCalls.length === 2")
        page.wait_for_timeout(200)
        assert page.evaluate("window.__getSourcesCalls.length") == 2
        assert page.evaluate(
            "window.__getSourcesCalls[1].thumbnailCache"
        ) is True
    # Prompting providers keep a "choose again" button above the list;
    # macOS / Windows list sources with no extra button at all.
    assert load.count() == (1 if prompting else 0)
    assert page.evaluate("window.__screenToggleCalls") == 0


@pytest.mark.frontend
def test_deferred_screen_panel_loads_from_its_own_button(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            window.getDesktopCaptureProvider = () => ({
                getSources() {}, sourceEnumerationMayPrompt: true,
            });
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    page.locator('[data-neko-mic-main-action="screen"]').hover()
    load = page.locator("[data-neko-screen-source-deferred-load]")
    load.wait_for(state="visible")
    load.click()
    page.locator(".screen-source-title-filter").wait_for(state="attached")
    assert page.evaluate("window.__screenRenderOptions") == [
        {"deferEnumeration": True},
        {"deferEnumeration": False},
    ]
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1


@pytest.mark.frontend
def test_screen_row_summary_follows_selected_source_label(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            window.__screenLabel = 'Editor';
            window.getSelectedScreenSourceLabel = () => window.__screenLabel;
            const test = window.__voicePopoverTest;
            await window.renderFloatingMicList(test.popup());
            const summary = () => test.action('screen').querySelector(
                '.neko-mic-action-sub-label'
            );
            const snapshot = () => ({
                text: summary().textContent,
                title: summary().title,
            });
            const initial = snapshot();
            window.__screenLabel = 'Screen 2';
            window.dispatchEvent(new CustomEvent('neko:screen-source-changed'));
            const changed = snapshot();
            window.__screenLabel = '';
            window.dispatchEvent(new CustomEvent('neko:screen-source-changed'));
            const cleared = snapshot();
            // Sharing starts: the toggle reports it and the line says what is being shared.
            window.__screenActive = true;
            test.screenToggle().dispatchEvent(new CustomEvent('neko-share-active-change'));
            const sharingUnnamed = snapshot();
            window.__screenLabel = 'Editor';
            window.dispatchEvent(new CustomEvent('neko:screen-source-changed'));
            const sharingNamed = snapshot();
            window.__screenActive = false;
            test.screenToggle().dispatchEvent(new CustomEvent('neko-share-active-change'));
            return {
                initial,
                changed,
                cleared,
                sharingUnnamed,
                sharingNamed,
                stopped: snapshot(),
                live: summary().getAttribute('aria-live'),
            };
        }"""
    )

    # The harness t() echoes keys, so each line reads "<prefix key><source name>".
    selected = "app.screenSource.selectedPrefix"
    sharing = "app.screenSource.sharingPrefix"
    assert result == {
        # Not sharing, a source is picked: say which one.
        "initial": {"text": selected + "Editor", "title": selected + "Editor"},
        "changed": {"text": selected + "Screen 2", "title": selected + "Screen 2"},
        # Not sharing, nothing picked: a prompt, not a bare "Screen".
        "cleared": {
            "text": "app.screenSource.choosePrompt",
            "title": "app.screenSource.choosePrompt",
        },
        # Sharing: what is being shared (the browser's own picker gives no name).
        "sharingUnnamed": {
            "text": sharing + "app.screenSource.genericScreen",
            "title": sharing + "app.screenSource.genericScreen",
        },
        "sharingNamed": {"text": sharing + "Editor", "title": sharing + "Editor"},
        "stopped": {"text": selected + "Editor", "title": selected + "Editor"},
        "live": "polite",
    }


@pytest.mark.frontend
def test_browser_screen_hover_waits_for_explicit_share_click(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            window.__browserPickerCalls = 0;
            navigator.mediaDevices.getDisplayMedia = () => {
                window.__browserPickerCalls += 1;
                throw new Error('hover must not capture');
            };
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    page.locator('[data-neko-mic-main-action="screen"]').hover()
    panel = page.locator('.neko-mic-subwindow[data-neko-mic-action-key="screen"]')
    panel.wait_for(state="visible", timeout=1500)
    assert page.evaluate("window.__browserPickerCalls") == 0
    assert page.evaluate("window.__screenToggleCalls") == 0
    assert panel.locator('.neko-screen-source-title-match-toggle').count() == 0
    panel.locator('[data-neko-browser-screen-share]').click()
    assert page.evaluate("window.__screenToggleCalls") == 1
    assert page.evaluate("window.__voicePopoverTest.panels()") == 0


@pytest.mark.frontend
@pytest.mark.parametrize("operation", ["start", "stop", "cancel"])
def test_browser_panel_rechecks_late_desktop_bridge(page: Page, operation: str) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate("""async () => {
        navigator.mediaDevices.getDisplayMedia = () => {};
        await window.renderFloatingMicList(window.__voicePopoverTest.popup());
    }""")
    page.locator('[data-neko-mic-main-action="screen"]').hover()
    page.locator('[data-neko-browser-screen-share]').wait_for(state="visible")
    page.evaluate("""(operation) => {
        window.getDesktopCaptureProvider = () => ({
            getSources() {}, sourceEnumerationMayPrompt: false,
        });
        window.__screenActive = operation === 'stop';
        window.isScreenSharingStartPending = () => operation === 'cancel';
    }""", operation)
    page.locator('[data-neko-browser-screen-share]').click()
    if operation == "start":
        page.locator('.screen-source-title-filter').wait_for(state="visible", timeout=1500)
        assert page.evaluate("window.__screenToggleCalls") == 0
        assert page.evaluate("window.__voicePopoverTest.panels()") == 1
        page.evaluate("window.__voicePopoverTest.popup().remove()")
        page.wait_for_function("window.__voicePopoverTest.panels() === 0")
    else:
        assert page.evaluate("window.__screenToggleCalls") == 1
        assert page.evaluate("window.__voicePopoverTest.panels()") == 0


@pytest.mark.frontend
@pytest.mark.parametrize("display_media", [False, True])
def test_mobile_share_panel_describes_camera(page: Page, display_media: bool) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate("""async (displayMedia) => {
        window.appUtils.isMobile = () => true;
        if (displayMedia) navigator.mediaDevices.getDisplayMedia = () => {};
        await window.renderFloatingMicList(window.__voicePopoverTest.popup());
    }""", display_media)
    page.locator('[data-neko-mic-main-action="screen"]').hover()
    panel = page.locator('.neko-mic-subwindow')
    panel.wait_for(state="visible")
    assert 'app.screenSource.mobileCameraHint' in panel.inner_text()
    assert 'app.screenSource.browserPickerHint' not in panel.inner_text()
    assert page.evaluate("window.__screenToggleCalls") == 0
    panel.locator('[data-neko-browser-screen-share]').click()
    assert page.evaluate("window.__screenToggleCalls") == 1


@pytest.mark.frontend
@pytest.mark.parametrize("shared_helper", [False, True])
@pytest.mark.parametrize("opens_left", [False, True])
@pytest.mark.parametrize("width", [320, 800])
def test_screen_panel_remains_usable_without_side_space(
    page: Page, shared_helper: bool, opens_left: bool, width: int,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    if shared_helper:
        page.add_script_tag(content=(ROOT / "static/avatar/avatar-popup-common.js").read_text(
            encoding="utf-8"
        ))
    page.set_viewport_size({"width": width, "height": 800})
    page.evaluate("""async (opensLeft) => {
        navigator.mediaDevices.getDisplayMedia = () => {};
        const popup = window.__voicePopoverTest.popup();
        await window.renderFloatingMicList(popup);
        popup.dataset.opensLeft = String(opensLeft);
        popup.style.left = opensLeft ? '8px' : (innerWidth - popup.offsetWidth - 8) + 'px';
        window.__voicePopoverTest.action('screen').click();
    }""", opens_left)
    # Include the shared helper's delayed collision check.
    page.wait_for_timeout(350)
    result = page.evaluate("""() => {
        const panel = window.__voicePopoverTest.ownedPanels()[0];
        const rect = panel.getBoundingClientRect();
        const close = panel.querySelector('[aria-label="Close"]').getBoundingClientRect();
        return { width: rect.width, left: rect.left, right: rect.right,
            closeLeft: close.left, closeRight: close.right };
    }""")
    assert result['width'] >= 240
    assert result['left'] >= 0
    assert result['right'] <= width
    assert 0 <= result['closeLeft'] < result['closeRight'] <= width
    page.locator('[data-neko-browser-screen-share]').click()
    assert page.evaluate("window.__screenToggleCalls") == 1


@pytest.mark.frontend
@pytest.mark.parametrize("opens_left", [False, True])
@pytest.mark.parametrize("shared_helper", [False, True])
@pytest.mark.parametrize("owner_top", [120, 180])
def test_screen_panel_avoids_owner_in_short_viewport(
    page: Page, opens_left: bool, shared_helper: bool, owner_top: int,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    if shared_helper:
        page.add_script_tag(content=(ROOT / "static/avatar/avatar-popup-common.js").read_text(
            encoding="utf-8"
        ))
    page.set_viewport_size({"width": 900, "height": 600})
    page.evaluate("""async ({opensLeft, ownerTop}) => {
        const test = window.__voicePopoverTest;
        await window.renderFloatingMicList(test.popup());
        const popup = test.popup();
        popup.dataset.opensLeft = String(opensLeft);
        Object.assign(popup.style, {top: ownerTop + 'px', height: '350px',
            left: opensLeft ? '8px' : (innerWidth - popup.offsetWidth - 8) + 'px'});
        const render = window.renderFloatingScreenSourceList;
        window.renderFloatingScreenSourceList = async (container) => {
            await render(container);
            const spacer = document.createElement('div');
            spacer.style.cssText = 'height:400px;flex-shrink:0';
            container.appendChild(spacer);
            const last = document.createElement('button');
            last.id = 'last-screen-source';last.textContent = 'last source';
            last.onclick = () => { window.__lastSourceClicked = true; };
            container.appendChild(last);
        };
        test.action('screen').click();
    }""", {"opensLeft": opens_left, "ownerTop": owner_top})
    page.wait_for_timeout(350)
    result = page.evaluate("""() => {
        const test = window.__voicePopoverTest;
        const a = test.popup().getBoundingClientRect();
        const b = test.ownedPanels()[0].getBoundingClientRect();
        return {clear: b.bottom <= a.top || b.top >= a.bottom
                || b.right <= a.left || b.left >= a.right,
            withinViewport: b.top >= 0 && b.bottom <= innerHeight,
            height: b.height};
    }""")
    assert result['clear']
    assert result['withinViewport']
    assert result['height'] >= 64
    page.locator('#last-screen-source').click()
    assert page.evaluate('window.__lastSourceClicked')
    page.set_viewport_size({"width": 900, "height": 1100})
    page.wait_for_timeout(350)
    restored = page.locator('.neko-mic-subwindow').bounding_box()
    assert restored and restored['height'] >= 300
    page.locator('.neko-mic-subwindow [aria-label="Close"]').click()
    assert page.evaluate('window.__voicePopoverTest.panels()') == 0


@pytest.mark.frontend
@pytest.mark.parametrize("opens_left", [False, True])
@pytest.mark.parametrize("shared_helper", [False, True])
def test_screen_and_device_panels_follow_owner_direction(
    page: Page, opens_left: bool, shared_helper: bool,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    if shared_helper:
        page.add_script_tag(content=(ROOT / "static/avatar/avatar-popup-common.js").read_text(
            encoding="utf-8"
        ))
    page.set_viewport_size({"width": 1100, "height": 800})
    result = page.evaluate(
        """async (opensLeft) => {
            const test = window.__voicePopoverTest;
            await window.renderFloatingMicList(test.popup());
            const popup = test.popup();
            Object.assign(popup.style, { left: '560px' });
            popup.dataset.opensLeft = String(opensLeft);
            async function snapshot(key) {
                test.action(key).click();
                await new Promise(requestAnimationFrame);
                const panel = test.ownedPanels()[0];
                const rect = panel.getBoundingClientRect();
                const owner = popup.getBoundingClientRect();
                return {
                    side: rect.left >= owner.right ? 'right'
                        : rect.right <= owner.left ? 'left' : 'overlap',
                    withinViewport: rect.left >= 0 && rect.right <= innerWidth,
                };
            }
            return { device: await snapshot('device'), screen: await snapshot('screen') };
        }""",
        opens_left,
    )
    expected = {"side": "left" if opens_left else "right", "withinViewport": True}
    assert result == {"device": expected, "screen": expected}


@pytest.mark.frontend
@pytest.mark.parametrize("box_sizing", ["border-box", "content-box"])
@pytest.mark.parametrize("scale", [1, 1.25])
def test_shared_stacked_panel_bounds_include_padding_and_scale(
    page: Page, box_sizing: str, scale: float,
) -> None:
    page.set_viewport_size({"width": 900, "height": 600})
    page.set_content(
        f'<div id="live2d-floating-buttons" style="width:0;height:0;transform:scale({scale})"></div>'
        '<div id="live2d-popup-mic" data-opens-left="true" '
        'style="position:fixed;left:8px;top:120px;width:220px;height:350px"></div>'
        f'<div id="panel" style="position:fixed;width:360px;height:320px;padding:8px;'
        f'border:1px solid;box-sizing:{box_sizing}"><div style="height:500px">content</div></div>'
    )
    page.add_script_tag(content=(ROOT / "static/avatar/avatar-popup-common.js").read_text(
        encoding="utf-8"
    ))
    result = page.evaluate("""async () => {
        const owner = document.getElementById('live2d-popup-mic');
        const panel = document.getElementById('panel');
        panel._popupElement = owner;
        window.AvatarPopupUI.positionSidePanel(panel, owner);
        window.AvatarPopupUI.applySidePanelTransform(panel, 'none');
        const a = owner.getBoundingClientRect(), initial = panel.getBoundingClientRect();
        const initiallyClear = initial.bottom <= a.top || initial.top >= a.bottom;
        // A newly visible floating button exercises the delayed collision pass.
        const button = document.createElement('button');
        button.id = 'live2d-btn-test';
        button.style.cssText = 'position:fixed;left:8px;top:8px;width:48px;height:48px';
        document.body.appendChild(button);
        await new Promise(resolve => setTimeout(resolve, 350));
        const b = panel.getBoundingClientRect(), c = button.getBoundingClientRect();
        return {initiallyClear, clear: b.bottom <= a.top || b.top >= a.bottom,
            buttonClear: b.bottom <= c.top || b.top >= c.bottom,
            inBounds: b.top >= 0 && b.bottom <= innerHeight,
            scrollable: panel.scrollHeight > panel.clientHeight};
    }""")
    assert result == {"initiallyClear": True, "clear": True, "buttonClear": True,
                      "inBounds": True, "scrollable": True}


@pytest.mark.frontend
@pytest.mark.parametrize("final_state", ["visible", "hidden", "detached"])
def test_side_panel_reposition_invalidates_older_collision_callbacks(
    page: Page, final_state: str,
) -> None:
    page.set_viewport_size({"width": 900, "height": 600})
    page.set_content(
        '<div id="live2d-popup-mic" data-opens-left="true" '
        'style="position:fixed;left:8px;top:120px;width:220px;height:350px"></div>'
        '<div id="panel" style="position:fixed;width:360px;height:320px;box-sizing:border-box"></div>'
    )
    page.add_script_tag(content=(ROOT / "static/avatar/avatar-popup-common.js").read_text(
        encoding="utf-8"
    ))
    result = page.evaluate("""(finalState) => {
        const popup = document.getElementById('live2d-popup-mic');
        const panel = document.getElementById('panel');
        panel._popupElement = popup;
        const originalSet = window.setTimeout, originalClear = window.clearTimeout;
        const pending = new Map(), scheduled = [];
        let nextId = 0, maxPending = 0;
        window.setTimeout = (fn, delay) => {
            const id = ++nextId;
            const timer = {id, fn, delay};
            pending.set(id, timer);scheduled.push(timer);
            maxPending = Math.max(maxPending, pending.size);
            return id;
        };
        window.clearTimeout = id => { pending.delete(id); };
        function position() {
            window.AvatarPopupUI.positionSidePanel(panel, popup);
            window.AvatarPopupUI.applySidePanelTransform(panel, 'none');
        }
        function snapshot() { return [panel.style.left, panel.style.top, panel.style.maxHeight]; }
        try {
            position();
            const old = scheduled[0];
            Object.assign(popup.style, {top: '250px', height: '120px'});
            for (let i = 0; i < 100; i++) position();
            const latest = scheduled[scheduled.length - 1];
            const button = document.createElement('button');
            button.id = 'live2d-btn-test';
            button.style.cssText = 'position:fixed;left:8px;top:8px;width:48px;height:48px';
            document.body.appendChild(button);
            const beforeOld = snapshot();
            // Exercise a superseded callback even if cancellation raced its dispatch.
            old.fn();
            const oldDidNotMove = JSON.stringify(snapshot()) === JSON.stringify(beforeOld);
            if (finalState === 'hidden') panel.style.display = 'none';
            if (finalState === 'detached') panel.remove();
            const beforeLatest = snapshot();
            pending.delete(latest.id);latest.fn();
            const a = popup.getBoundingClientRect(), b = panel.getBoundingClientRect();
            return {oldDidNotMove, maxPending, pending: pending.size,
                handleReleased: panel._nekoPositionCheckTimer == null,
                latestHandled: finalState === 'visible'
                    ? b.top >= a.bottom && b.bottom <= innerHeight
                    : JSON.stringify(snapshot()) === JSON.stringify(beforeLatest),
                delays: [...new Set(scheduled.map(timer => timer.delay))]};
        } finally {
            pending.clear();window.setTimeout = originalSet;window.clearTimeout = originalClear;
        }
    }""", final_state)
    assert result['oldDidNotMove']
    assert result['maxPending'] == 1
    assert result['pending'] == 0
    assert result['handleReleased']
    assert result['latestHandled']
    assert result['delays'] == [300]


@pytest.mark.frontend
@pytest.mark.parametrize("final_width", [700, 1200])
def test_delayed_stacked_collision_uses_current_viewport_without_rescheduling(
    page: Page, final_width: int,
) -> None:
    page.set_viewport_size({"width": 900, "height": 600})
    page.set_content(
        '<div id="live2d-popup-mic" data-opens-left="true" '
        'style="position:fixed;left:8px;top:120px;width:220px;height:350px"></div>'
        '<div id="panel" style="position:fixed;width:360px;height:320px;box-sizing:border-box"></div>'
    )
    page.add_script_tag(content=(ROOT / "static/avatar/avatar-popup-common.js").read_text(
        encoding="utf-8"
    ))
    page.evaluate("""() => {
        const popup = document.getElementById('live2d-popup-mic');
        const panel = document.getElementById('panel');
        panel._popupElement = popup;
        const originalSet = window.setTimeout;
        const timers = [];
        window.setTimeout = (fn, delay) => {timers.push({fn, delay}); return timers.length;};
        window.__collisionTest = {originalSet, timers};
        window.AvatarPopupUI.positionSidePanel(panel, popup);
        window.AvatarPopupUI.applySidePanelTransform(panel, 'none');
    }""")
    try:
        page.set_viewport_size({"width": final_width, "height": 900})
        result = page.evaluate("""() => {
            const popup = document.getElementById('live2d-popup-mic');
            const panel = document.getElementById('panel');
            Object.assign(popup.style, {left: innerWidth > 1000 ? '560px' : '8px',
                top: '250px', height: '120px'});
            const button = document.createElement('button');
            button.id = 'live2d-btn-test';
            button.style.cssText = 'position:fixed;left:8px;top:8px;width:48px;height:48px';
            document.body.appendChild(button);
            const revision = panel._nekoPositionRevision;
            const {timers} = window.__collisionTest;
            timers[0].fn();
            const a = popup.getBoundingClientRect(), b = panel.getBoundingClientRect();
            return {currentPosition: innerWidth > 1000
                ? b.right <= a.left && b.top === a.top : b.top >= a.bottom,
                restoredHeight: b.height === 320,
                inBounds: b.left >= 0 && b.right <= innerWidth && b.bottom <= innerHeight,
                onlyInitialPlacementBeforeCallback: revision === 1,
                scheduled: timers.length, handleReleased: panel._nekoPositionCheckTimer == null};
        }""")
    finally:
        page.evaluate("""() => {
            window.setTimeout = window.__collisionTest.originalSet;
            delete window.__collisionTest;
        }""")
    assert result == {"currentPosition": True, "restoredHeight": True, "inBounds": True,
                      "onlyInitialPlacementBeforeCallback": True,
                      "scheduled": 1, "handleReleased": True}


@pytest.mark.frontend
def test_screen_source_hover_panel_lifecycle(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            window.getDesktopCaptureProvider = () => ({
                getSources() {}, sourceEnumerationMayPrompt: false,
            });
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    panel = page.locator('.neko-mic-subwindow[data-neko-mic-action-key="screen"]')
    screen.hover()
    panel.wait_for(state="visible")
    panel.locator('.screen-source-title-filter').fill('Editor')
    page.locator('#outside-target').hover()
    page.wait_for_timeout(360)
    assert panel.count() == 1
    screen.hover()
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    panel.hover()
    page.locator('[data-neko-mic-main-action="device"]').hover()
    assert panel.count() == 0
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    screen.hover()
    panel.wait_for(state="visible")
    page.evaluate("window.__voicePopoverTest.popup().remove()")
    page.wait_for_function("window.__voicePopoverTest.panels() === 0")
    assert page.evaluate("window.__screenToggleCalls") == 0
    assert not {
        key: value for key, value in page.evaluate(
            "window.__voicePopoverTest.listenerBalance"
        ).items() if value
    }


@pytest.mark.frontend
def test_screen_source_subwindow_header_has_remember_window_toggle(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            const test = window.__voicePopoverTest;
            await window.renderFloatingMicList(test.popup());
            test.action('screen').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const panel = test.panel('screen');
            const control = panel.querySelector(
                '.neko-screen-source-remember-control'
            );
            const input = control.querySelector(
                '.neko-screen-source-title-match-toggle'
            );
            const closeButton = panel.querySelector('button[aria-label="Close"]');
            const initiallyChecked = input.checked;
            input.click();
            return {
                controlText: control.textContent,
                initiallyChecked,
                checkedAfterClick: input.checked,
                ariaLabel: input.getAttribute('aria-label'),
                controlBeforeClose: Boolean(
                    control.compareDocumentPosition(closeButton)
                        & Node.DOCUMENT_POSITION_FOLLOWING
                ),
                setterCalls: window.__rememberWindowSetCalls,
                enabledAfterClick: test.rememberWindowEnabled(),
            };
        }"""
    )

    assert result == {
        "controlText": "app.screenSource.rememberWindow",
        "initiallyChecked": True,
        "checkedAfterClick": False,
        "ariaLabel": "app.screenSource.rememberWindow",
        "controlBeforeClose": True,
        "setterCalls": [False],
        "enabledAfterClick": False,
    }


@pytest.mark.frontend
def test_screen_source_subwindow_ignores_leave_and_closes_on_parent_return(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            const test = window.__voicePopoverTest;
            await window.renderFloatingMicList(test.popup());
            test.action('screen').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
        }"""
    )

    filter_input = page.locator(
        '.neko-mic-subwindow[data-neko-mic-action-key="screen"] '
        '.screen-source-title-filter'
    )
    filter_input.focus()
    page.locator(
        '.neko-mic-subwindow[data-neko-mic-action-key="screen"]'
    ).hover()
    page.locator("#outside-target").hover()
    page.wait_for_timeout(360)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1

    page.evaluate(
        """() => {
            document.querySelector('.screen-source-title-filter').blur();
            window.dispatchEvent(new Event('blur'));
        }"""
    )
    page.wait_for_timeout(360)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1

    # Return to a non-action area: hovering the screen entry now reopens it.
    page.locator('.mic-gain-container').hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 0")


@pytest.mark.frontend
def test_screen_source_subwindow_closes_when_parent_popup_hides(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    result = page.evaluate(
        """async () => {
            const test = window.__voicePopoverTest;
            const popup = test.popup();
            await window.renderFloatingMicList(popup);
            test.action('screen').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const beforeHide = test.panels();
            popup.style.display = 'none';
            await Promise.resolve();
            await new Promise((resolve) => setTimeout(resolve, 0));
            return { beforeHide, afterHide: test.panels() };
        }"""
    )
    assert result == {"beforeHide": 1, "afterHide": 0}


@pytest.mark.frontend
@pytest.mark.parametrize("exit_event", ["mouseout", "blur"])
def test_light_subpanel_closes_after_the_pointer_leaves_the_window(
    page: Page, exit_event: str
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    page.locator('[data-neko-mic-main-action="device"]').hover()
    _wait_for_panel(page, "device")
    # Resting on the menu keeps the panel; the watch keeps polling.
    page.locator(".mic-gain-container").hover()
    page.wait_for_timeout(400)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    # Leaving the whole window sends no further pointermove; the last point
    # would otherwise sit in the keep zone forever.
    if exit_event == "mouseout":
        page.evaluate(
            """() => document.querySelector('.mic-gain-container').dispatchEvent(
                new MouseEvent('mouseout', { bubbles: true, relatedTarget: null }))"""
        )
    else:
        page.evaluate("() => window.dispatchEvent(new Event('blur'))")
    page.wait_for_function("window.__voicePopoverTest.panels() === 0")


@pytest.mark.frontend
def test_light_subpanel_closes_after_the_gap_grace(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    page.locator('[data-neko-mic-main-action="device"]').hover()
    _wait_for_panel(page, "device")
    # The pointer is still on the voice menu, but no longer on the row or the
    # panel. That gap only stays open for the short crossing grace.
    page.locator(".mic-gain-container").hover()
    page.wait_for_timeout(400)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    page.wait_for_function(
        "window.__voicePopoverTest.panels() === 0", timeout=3000
    )


@pytest.mark.frontend
def test_screen_subwindow_is_reused_when_row_hover_returns(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    device = page.locator('[data-neko-mic-main-action="device"]')
    screen.hover()
    page.wait_for_function("window.__screenRenderOptions.length === 1")
    page.wait_for_function("window.__voicePopoverTest.panels() === 1")
    device.hover()
    page.wait_for_function(
        """() => {
            const panel = document.querySelector('.neko-mic-subwindow');
            return panel && panel.dataset.nekoMicActionKey === 'device';
        }"""
    )
    assert page.evaluate("window.__screenRenderOptions.length") == 1
    screen.hover()
    page.wait_for_function(
        """() => {
            const panel = document.querySelector('.neko-mic-subwindow');
            return panel && panel.dataset.nekoMicActionKey === 'screen';
        }"""
    )
    # Row-to-row round trips reattach the cached screen panel instead of
    # rebuilding it: the enumeration must not run a second time.
    assert page.evaluate("window.__screenRenderOptions.length") == 1
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    assert page.locator(".screen-source-option").count() == 1


@pytest.mark.frontend
def test_screen_subwindow_cache_invalidates_on_source_change(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    device = page.locator('[data-neko-mic-main-action="device"]')
    screen.hover()
    page.wait_for_function("window.__screenRenderOptions.length === 1")
    device.hover()
    page.wait_for_function(
        """() => {
            const panel = document.querySelector('.neko-mic-subwindow');
            return panel && panel.dataset.nekoMicActionKey === 'device';
        }"""
    )
    # Selections, auto fallback and other windows' changes all dispatch this
    # event; the detached cached panel misses those document-wide refreshes,
    # so the cache must be dropped instead of reattached stale.
    page.evaluate(
        """() => window.dispatchEvent(new CustomEvent('neko:screen-source-changed',
            { detail: { sourceId: 'window:9', sourceLabel: 'Other' } }))"""
    )
    screen.hover()
    page.wait_for_function(
        """() => {
            const panel = document.querySelector('.neko-mic-subwindow');
            return panel && panel.dataset.nekoMicActionKey === 'screen';
        }"""
    )
    assert page.evaluate("window.__screenRenderOptions.length") == 2
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1


@pytest.mark.frontend
def test_screen_subwindow_failed_render_is_not_cached(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    page.evaluate(
        """async () => {
            window.__screenRenderFailures = 1;
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    device = page.locator('[data-neko-mic-main-action="device"]')

    def round_trip() -> None:
        device.hover()
        page.wait_for_function(
            """() => {
                const panel = document.querySelector('.neko-mic-subwindow');
                return panel && panel.dataset.nekoMicActionKey === 'device';
            }"""
        )
        screen.hover()
        page.wait_for_function(
            """() => {
                const panel = document.querySelector('.neko-mic-subwindow');
                return panel && panel.dataset.nekoMicActionKey === 'screen';
            }"""
        )

    screen.hover()
    page.wait_for_function("window.__screenRenderOptions.length === 1")
    page.wait_for_function(
        "document.querySelector('.neko-mic-subwindow [data-neko-screen-source-deferred-load]') !== null"
    )
    # A failed / empty enumeration leaves the same retry button as the Linux
    # deferred state, but must not be cached: coming back to the row has to
    # enumerate again on its own, as it did before the cache existed.
    round_trip()
    page.wait_for_function("window.__screenRenderOptions.length === 2")
    page.wait_for_function("document.querySelectorAll('.screen-source-option').length === 1")
    # The successful render is cached as usual.
    round_trip()
    assert page.evaluate("window.__screenRenderOptions.length") == 2
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1


@pytest.mark.frontend
def test_screen_subwindow_cache_invalidates_on_remote_remember_toggle(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    device = page.locator('[data-neko-mic-main-action="device"]')
    screen.hover()
    page.wait_for_function("window.__screenRenderOptions.length === 1")
    device.hover()
    page.wait_for_function(
        """() => {
            const panel = document.querySelector('.neko-mic-subwindow');
            return panel && panel.dataset.nekoMicActionKey === 'device';
        }"""
    )
    # Another window flipping "remember window" reaches this window only as a
    # storage event, which refreshes connected toggles and dispatches no
    # neko:screen-source-changed. The detached cached toggle would show the
    # old value, so the cache must be rebuilt.
    page.evaluate("() => window.__setRememberWindowFromOtherWindow(false)")
    screen.hover()
    page.wait_for_function(
        """() => {
            const panel = document.querySelector('.neko-mic-subwindow');
            return panel && panel.dataset.nekoMicActionKey === 'screen';
        }"""
    )
    assert page.evaluate("window.__screenRenderOptions.length") == 2
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    assert page.evaluate(
        "document.querySelector('.neko-screen-source-title-match-toggle').checked"
    ) is False


def _open_cached_screen_panel_then_device(page: Page):
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    device = page.locator('[data-neko-mic-main-action="device"]')
    screen.hover()
    page.wait_for_function("window.__screenRenderOptions.length === 1")
    device.hover()
    page.wait_for_function(
        """() => {
            const panel = document.querySelector('.neko-mic-subwindow');
            return panel && panel.dataset.nekoMicActionKey === 'device';
        }"""
    )
    return screen, device


def _wait_for_panel(page: Page, key: str) -> None:
    page.wait_for_function(
        """(key) => {
            const panel = document.querySelector('.neko-mic-subwindow');
            return panel && panel.dataset.nekoMicActionKey === key;
        }""",
        arg=key,
    )


@pytest.mark.frontend
@pytest.mark.parametrize("change", ["window_closed", "window_opened", "lookup_failed"])
def test_screen_subwindow_cache_rebuilds_when_sources_are_not_current(
    page: Page, change: str
) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    screen, _device = _open_cached_screen_panel_then_device(page)
    # The cached list is a snapshot. A window closed meanwhile would stay
    # clickable and, when picked, fall back to sharing a whole monitor; so
    # reuse re-checks the source ids first and rebuilds on any mismatch or
    # failed lookup.
    if change == "window_closed":
        page.evaluate("() => { window.__desktopSources = []; }")
    elif change == "window_opened":
        page.evaluate(
            "() => { window.__desktopSources.push({ id: 'window:7', name: 'New' }); }"
        )
    else:
        page.evaluate("() => { window.__desktopGetSourcesFails = true; }")
    screen.hover()
    _wait_for_panel(page, "screen")
    page.wait_for_function("window.__screenRenderOptions.length === 2")
    assert page.evaluate("window.__desktopGetSourcesCalls") == 1
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    # The rebuilt panel lists what exists now.
    expected_ids = {
        "window_closed": [],
        "window_opened": ["screen:0:0", "window:7"],
        "lookup_failed": ["screen:0:0"],
    }[change]
    assert page.evaluate(
        "Array.from(document.querySelectorAll('.screen-source-option'),"
        " (option) => option.dataset.sourceId)"
    ) == expected_ids


@pytest.mark.frontend
def test_screen_subwindow_cache_reuse_checks_sources_without_rerender(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    screen, _device = _open_cached_screen_panel_then_device(page)
    screen.hover()
    _wait_for_panel(page, "screen")
    assert page.evaluate("window.__desktopGetSourcesCalls") == 1
    assert page.evaluate("window.__screenRenderOptions.length") == 1
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1


@pytest.mark.frontend
def test_screen_cache_reuse_refreshes_names_in_place_when_only_titles_changed(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    screen, _device = _open_cached_screen_panel_then_device(page)
    page.evaluate(
        """() => {
            window.__refreshNamesCalls = [];
            window.refreshScreenSourceOptionNames = (container, sources) => {
                window.__refreshNamesCalls.push({
                    isScreenList: !!container
                        && container.classList.contains('neko-mic-popup-screen-sources'),
                    names: sources.map((source) => source.name),
                });
                // Like the real helper, renaming the selected source announces
                // it; the cache check must not mistake that for an outside change.
                window.dispatchEvent(new CustomEvent('neko:screen-source-changed',
                    { detail: { sourceId: null, sourceLabel: '' } }));
            };
            window.__desktopSources[0].name = 'Renamed';
        }"""
    )
    screen.hover()
    _wait_for_panel(page, "screen")
    # Titles change all the time (browser tabs, unread counts); the same id
    # set keeps the cached panel and only renames its cards.
    assert page.evaluate("window.__screenRenderOptions.length") == 1
    assert page.evaluate("window.__refreshNamesCalls") == [
        {"isScreenList": True, "names": ["Renamed"]}
    ]


@pytest.mark.frontend
def test_screen_cache_rebuilds_when_monitor_order_changes(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    page.evaluate(
        """() => {
            window.__desktopSources = [
                { id: 'screen:0:0', name: 'Screen A' },
                { id: 'screen:1:0', name: 'Screen B' },
            ];
        }"""
    )
    screen, _device = _open_cached_screen_panel_then_device(page)
    # Same ids, new display order: the cards' "Screen N" labels and indices
    # come from the order, so the cache must not be reused.
    page.evaluate("() => { window.__desktopSources.reverse(); }")
    screen.hover()
    _wait_for_panel(page, "screen")
    page.wait_for_function("window.__screenRenderOptions.length === 2")
    assert page.evaluate(
        "Array.from(document.querySelectorAll('.screen-source-option'),"
        " (option) => option.dataset.sourceId)"
    ) == ["screen:1:0", "screen:0:0"]


@pytest.mark.frontend
def test_stale_screen_cache_check_does_not_reattach_after_row_change(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    screen, device = _open_cached_screen_panel_then_device(page)
    page.evaluate(
        """() => {
            window.__desktopGetSourcesGate = new Promise((resolve) => {
                window.__releaseDesktopGetSources = resolve;
            });
        }"""
    )
    screen.hover()
    page.wait_for_function("window.__desktopGetSourcesCalls === 1")
    # The pointer moves on while the check is pending; the late result must
    # not hang the screen panel back next to the device row.
    device.hover()
    _wait_for_panel(page, "device")
    page.evaluate("() => window.__releaseDesktopGetSources()")
    page.wait_for_timeout(150)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    assert page.evaluate(
        "document.querySelector('.neko-mic-subwindow').dataset.nekoMicActionKey"
    ) == "device"
    assert page.locator(".screen-source-option").count() == 0


@pytest.mark.frontend
def test_stale_screen_cache_check_does_not_add_a_second_panel_after_reopen(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    screen, device = _open_cached_screen_panel_then_device(page)
    page.evaluate(
        """() => {
            window.__desktopGetSourcesGate = new Promise((resolve) => {
                window.__releaseDesktopGetSources = resolve;
            });
        }"""
    )
    screen.hover()
    page.wait_for_function("window.__desktopGetSourcesCalls === 1")
    # Leaving and returning while the check is pending starts a newer screen
    # open, which builds a fresh panel; the older check must then drop the
    # cached one instead of attaching a second screen panel.
    device.hover()
    _wait_for_panel(page, "device")
    screen.hover()
    page.wait_for_function("window.__screenRenderOptions.length === 2")
    page.evaluate("() => window.__releaseDesktopGetSources()")
    page.wait_for_timeout(150)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    assert page.locator(".screen-source-option").count() == 1


@pytest.mark.frontend
def test_screen_cache_is_rebuilt_when_selection_state_changes_during_the_check(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    screen, _device = _open_cached_screen_panel_then_device(page)
    page.evaluate(
        """() => {
            window.__desktopGetSourcesGate = new Promise((resolve) => {
                window.__releaseDesktopGetSources = resolve;
            });
        }"""
    )
    screen.hover()
    page.wait_for_function("window.__desktopGetSourcesCalls === 1")
    # The panel is off the global cache while its sources are checked, so a
    # change from another window in that gap must be caught after the await.
    page.evaluate("() => window.__setRememberWindowFromOtherWindow(false)")
    page.evaluate("() => window.__releaseDesktopGetSources()")
    page.wait_for_function("window.__screenRenderOptions.length === 2")
    _wait_for_panel(page, "screen")
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    assert page.evaluate(
        "document.querySelector('.neko-screen-source-title-match-toggle').checked"
    ) is False


@pytest.mark.frontend
def test_screen_cache_is_rebuilt_when_sources_change_during_the_check(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    screen, _device = _open_cached_screen_panel_then_device(page)
    page.evaluate(
        """() => {
            window.__desktopGetSourcesGate = new Promise((resolve) => {
                window.__releaseDesktopGetSources = resolve;
            });
        }"""
    )
    screen.hover()
    page.wait_for_function("window.__desktopGetSourcesCalls === 1")
    # A same-id rename/label change from elsewhere fires this event while the
    # panel is off the global cache; the check must not hand it back.
    page.evaluate(
        """() => window.dispatchEvent(new CustomEvent('neko:screen-source-changed',
            { detail: { sourceId: null, sourceLabel: '' } }))"""
    )
    page.evaluate("() => window.__releaseDesktopGetSources()")
    page.wait_for_function("window.__screenRenderOptions.length === 2")
    _wait_for_panel(page, "screen")
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1


@pytest.mark.frontend
def test_screen_subwindow_cache_is_rebuilt_without_enumerating_when_it_may_prompt(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    screen, _device = _open_cached_screen_panel_then_device(page)
    # On Linux enumeration can open the portal dialog, so hover may not check
    # the cached list; the panel is rebuilt in the click-to-enumerate state.
    page.evaluate("() => { window.electronDesktopCapturer.sourceEnumerationMayPrompt = true; }")
    screen.hover()
    _wait_for_panel(page, "screen")
    page.wait_for_function("window.__screenRenderOptions.length === 2")
    assert page.evaluate("window.__desktopGetSourcesCalls") == 0
    assert page.evaluate("window.__screenRenderOptions[1].deferEnumeration") is True


@pytest.mark.frontend
def test_screen_subwindow_with_pending_thumbnails_is_not_cached(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    page.evaluate(
        """async () => {
            window.__screenThumbnailsComplete = false;
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    device = page.locator('[data-neko-mic-main-action="device"]')
    screen.hover()
    page.wait_for_function("window.__screenRenderOptions.length === 1")
    # Switching away while phase-two thumbnails are pending must drop the
    # panel: the pending fill aborts once detached, and reattaching it would
    # show loading thumbnails forever.
    device.hover()
    page.wait_for_function(
        """() => {
            const panel = document.querySelector('.neko-mic-subwindow');
            return panel && panel.dataset.nekoMicActionKey === 'device';
        }"""
    )
    screen.hover()
    page.wait_for_function(
        """() => {
            const panel = document.querySelector('.neko-mic-subwindow');
            return panel && panel.dataset.nekoMicActionKey === 'screen';
        }"""
    )
    assert page.evaluate("window.__screenRenderOptions.length") == 2
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1

    # Once thumbnails settled the reuse path engages again: switching rows
    # and coming back must not re-enumerate.
    page.evaluate("() => window.__settleScreenThumbnails()")
    page.evaluate("() => { window.__screenThumbnailsComplete = true; }")
    device.hover()
    page.wait_for_function(
        """() => {
            const panel = document.querySelector('.neko-mic-subwindow');
            return panel && panel.dataset.nekoMicActionKey === 'device';
        }"""
    )
    screen.hover()
    page.wait_for_function(
        """() => {
            const panel = document.querySelector('.neko-mic-subwindow');
            return panel && panel.dataset.nekoMicActionKey === 'screen';
        }"""
    )
    assert page.evaluate("window.__screenRenderOptions.length") == 2
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    assert page.locator(".screen-source-thumbnail-loading").count() == 0


@pytest.mark.frontend
def test_screen_subwindow_return_close_respects_panel_zone(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    screen.hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 1")
    popup_box = page.evaluate(
        "() => { const r = window.__voicePopoverTest.popup().getBoundingClientRect();"
        " return { left: r.left, right: r.right, top: r.top }; }"
    )
    # Entering the menu arms the delayed return close; drifting back out to a
    # point still inside the panel's keep zone (just outside the menu edge)
    # must not close the panel.
    page.locator(".mic-gain-container").hover()
    page.mouse.move(popup_box["right"] + 4, popup_box["top"] + 10)
    page.wait_for_timeout(400)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    # Settling on non-action menu area still dismisses it.
    page.locator(".mic-gain-container").hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 0")


@pytest.mark.frontend
def test_screen_subwindow_closes_after_row_stop_then_menu_whitespace(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    screen.hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 1")
    panel = page.locator(".neko-mic-subwindow")
    panel.hover()
    page.wait_for_timeout(100)
    # Returning onto the screen row and staying past the debounce must not
    # consume the close decision: the watcher keeps watching while the
    # pointer rests on the row.
    screen.hover()
    page.wait_for_timeout(400)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    # Drifting from the row to menu whitespace then closes the panel — no
    # new mouseenter fires inside the menu, so the watcher is the only way
    # to see this.
    page.locator(".mic-gain-container").hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 0")


@pytest.mark.frontend
def test_screen_subwindow_closes_after_keep_zone_stop_then_menu_whitespace(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    screen.hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 1")
    page.locator(".neko-mic-subwindow").hover()
    page.wait_for_timeout(100)
    # The panel keep zone (panel rect + 16px, plus the row↔panel corridor)
    # reaches into the menu edge. Resting there past the debounce must not end
    # the watch either.
    point = page.evaluate(
        """() => {
            const popup = window.__voicePopoverTest.popup();
            const column = popup.querySelector('.neko-mic-popup-scroll');
            const c = column.getBoundingClientRect();
            const p = document.querySelector('.neko-mic-subwindow').getBoundingClientRect();
            // Just above the bottom edge of the expanded panel rect, at the
            // menu's right edge: menu whitespace below the action rows.
            const x = c.right - 3;
            const y = p.bottom + 16 - 2;
            const hit = document.elementFromPoint(x, y);
            return {
                x, y,
                inColumn: x >= c.left && x <= c.right && y >= c.top && y <= c.bottom,
                nearPanel: x >= p.left - 16 && x <= p.right + 16
                    && y >= p.top - 16 && y <= p.bottom + 16,
                offRows: !!hit && column.contains(hit)
                    && !hit.closest('[data-neko-mic-main-action-row], [data-neko-mic-main-action]'),
            };
        }"""
    )
    assert point["inColumn"] and point["nearPanel"] and point["offRows"], point
    page.mouse.move(point["x"], point["y"])
    page.wait_for_timeout(500)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    # Moving on to menu whitespace fires no new mouseenter inside the menu, so
    # only the still-running watch can close the panel.
    page.locator(".mic-gain-container").hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 0")


@pytest.mark.frontend
def test_screen_return_watch_stops_when_the_pointer_leaves_the_window(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    screen.hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 1")
    page.locator(".neko-mic-subwindow").hover()
    page.wait_for_timeout(100)
    # Back on the screen row: the return watch keeps polling there.
    screen.hover()
    page.wait_for_timeout(400)
    reads = page.evaluate(
        """async () => {
            let count = 0;
            const row = document.querySelector('[data-neko-mic-main-action-row="screen"]')
                || document.querySelector('[data-neko-mic-main-action="screen"]');
            const original = row.getBoundingClientRect.bind(row);
            row.getBoundingClientRect = () => { count += 1; return original(); };
            row.dispatchEvent(new MouseEvent('mouseout', { bubbles: true, relatedTarget: null }));
            await new Promise((resolve) => setTimeout(resolve, 100));
            const afterExit = count;
            await new Promise((resolve) => setTimeout(resolve, 400));
            return { afterExit, later: count };
        }"""
    )
    # No more polling once the pointer left the window; the panel itself stays
    # (the screen panel does not close on leaving, by design).
    assert reads["later"] == reads["afterExit"]
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1


@pytest.mark.frontend
def test_screen_return_watch_survives_a_focus_loss_with_the_pointer_on_the_menu(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    screen.hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 1")
    page.locator(".neko-mic-subwindow").hover()
    page.wait_for_timeout(100)
    screen.hover()
    page.wait_for_timeout(400)
    # Focus goes elsewhere (e.g. keyboard switch) while the pointer stays on
    # the screen row; moving on to menu whitespace afterwards still closes.
    page.evaluate("() => window.dispatchEvent(new Event('blur'))")
    page.wait_for_timeout(200)
    page.locator(".mic-gain-container").hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 0")


@pytest.mark.frontend
def test_screen_subwindow_survives_menu_edge_grazing(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False, desktop_bridge=True)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(window.__voicePopoverTest.popup());
        }"""
    )
    screen = page.locator('[data-neko-mic-main-action="screen"]')
    screen.hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 1")
    panel = page.locator(".neko-mic-subwindow")
    # The toolbar keeps drifting under a resting pointer (model breathing and
    # mouse tracking), so panel↔menu boundary crossings happen while the user
    # is only wiggling near the row. Round trips must not close the panel,
    # and the reopened panel must not re-enumerate.
    for _ in range(3):
        panel.hover()
        page.wait_for_timeout(80)
        screen.hover()
        page.wait_for_timeout(80)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    assert page.evaluate("window.__screenRenderOptions.length") == 1
    # Settling on a non-action menu area still dismisses it.
    page.locator(".mic-gain-container").hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 0")


@pytest.mark.frontend
def test_playback_device_action_position_and_pseudo_device_filtering(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            const test = window.__voicePopoverTest;
            await window.renderFloatingMicList(test.popup());
            const column = test.popup().firstElementChild;
            const order = Array.from(column.children).map((node) => (
                node.dataset.nekoMicMainActionRow
                || (node.classList.contains('speaker-volume-container')
                    ? 'speaker-volume'
                    : null)
            )).filter(Boolean);

            test.action('speaker-device').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const options = Array.from(
                test.panel('speaker-device').querySelectorAll('.speaker-option')
            ).map((option) => ({
                deviceId: option.dataset.deviceId,
                text: option.textContent,
                selected: option.classList.contains('selected'),
                pressed: option.getAttribute('aria-pressed'),
            }));
            const speakerB = test.panel('speaker-device').querySelector(
                '.speaker-option[data-device-id="speaker-b"]'
            );
            speakerB.click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            return {
                order,
                options,
                selections: window.__speakerSelections.slice(),
                selectedSpeakerId: test.state.selectedSpeakerId,
                summary: test.action('speaker-device').querySelector(
                    '.neko-mic-action-sub-label'
                ).textContent,
                summaryLive: test.action('speaker-device').querySelector(
                    '.neko-mic-action-sub-label'
                ).getAttribute('aria-live'),
            };
        }"""
    )

    # Top to bottom: screen sharing, the two device pickers, then the volume block. Independent
    # speech recognition no longer has a row here (it lives in the settings window).
    assert result["order"] == [
        "screen",
        "device",
        "speaker-device",
        "speaker-volume",
    ]
    assert [option["deviceId"] for option in result["options"]] == [
        "default",
        "speaker-a",
        "speaker-b",
    ]
    assert result["options"][0]["selected"] is True
    assert result["options"][0]["pressed"] == "true"
    assert all(option["pressed"] == "false" for option in result["options"][1:])
    assert result["selections"] == ["speaker-b"]
    assert result["selectedSpeakerId"] == "speaker-b"
    assert result["summary"] == "Speaker B"
    assert result["summaryLive"] == "polite"


@pytest.mark.frontend
def test_playback_device_summary_uses_the_latest_cached_devices(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            const test = window.__voicePopoverTest;
            test.state.selectedSpeakerId = 'restored-speaker';
            test.state.selectedSpeakerAvailable = false;
            await window.renderFloatingMicList(test.popup());
            const summary = test.action('speaker-device').querySelector(
                '.neko-mic-action-sub-label'
            );
            const beforeRestore = summary.textContent;
            test.state.effectiveSpeakerId = 'restored-speaker';
            window.dispatchEvent(new CustomEvent('neko:speaker-device-changed'));
            const failedFallback = summary.textContent;
            test.setCachedSpeakerDevices([
                { kind: 'audiooutput', deviceId: 'default', label: 'Default' },
                {
                    kind: 'audiooutput',
                    deviceId: 'restored-speaker',
                    label: 'Restored Speaker',
                },
            ]);
            test.state.selectedSpeakerAvailable = true;
            window.dispatchEvent(new CustomEvent('neko:speaker-device-changed'));
            const afterRestore = summary.textContent;
            test.state.selectedSpeakerId = 'default';
            test.state.effectiveSpeakerId = 'restored-speaker';
            window.dispatchEvent(new CustomEvent('neko:speaker-device-changed'));
            const failedDefaultRoute = summary.textContent;
            test.state.effectiveSpeakerId = 'default';
            window.dispatchEvent(new CustomEvent('neko:speaker-device-changed'));
            return {
                beforeRestore,
                failedFallback,
                afterRestore,
                failedDefaultRoute,
                successfulDefaultRoute: summary.textContent,
            };
        }"""
    )

    assert result == {
        "beforeRestore": "speaker.unavailableFallback",
        "failedFallback": "speaker.unavailableFallbackFailed",
        "afterRestore": "Restored Speaker",
        "failedDefaultRoute": "speaker.unavailableFallbackFailed",
        "successfulDefaultRoute": "speaker.defaultDevice",
    }


@pytest.mark.frontend
def test_playback_device_event_refreshes_open_option_selection(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            const test = window.__voicePopoverTest;
            await window.renderFloatingMicList(test.popup());
            test.action('speaker-device').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            test.state.selectedSpeakerId = 'speaker-b';
            test.state.selectedSpeakerAvailable = true;
            test.state.effectiveSpeakerId = 'speaker-b';
            window.dispatchEvent(new CustomEvent('neko:speaker-device-changed'));
            return Array.from(
                test.panel('speaker-device').querySelectorAll('.speaker-option')
            ).map((option) => ({
                deviceId: option.dataset.deviceId,
                selected: option.classList.contains('selected'),
                pressed: option.getAttribute('aria-pressed'),
            }));
        }"""
    )

    assert result == [
        {"deviceId": "default", "selected": False, "pressed": "false"},
        {"deviceId": "speaker-a", "selected": False, "pressed": "false"},
        {"deviceId": "speaker-b", "selected": True, "pressed": "true"},
    ]


@pytest.mark.frontend
def test_playback_device_false_result_shows_switch_failure(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            const test = window.__voicePopoverTest;
            await window.renderFloatingMicList(test.popup());
            test.action('speaker-device').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            test.setSpeakerSelectionResult(false);
            test.panel('speaker-device').querySelector(
                '.speaker-option[data-device-id="speaker-b"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            return {
                selected: test.state.selectedSpeakerId,
                toasts: window.__statusToasts.map((args) => args[0]),
            };
        }"""
    )

    assert result == {
        "selected": "default",
        "toasts": ["speaker.switchFailed"],
    }


@pytest.mark.frontend
def test_playback_device_exception_shows_switch_failure(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            const test = window.__voicePopoverTest;
            await window.renderFloatingMicList(test.popup());
            test.action('speaker-device').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            test.setSpeakerSelectionResult('throw');
            test.panel('speaker-device').querySelector(
                '.speaker-option[data-device-id="speaker-b"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            return {
                selected: test.state.selectedSpeakerId,
                toasts: window.__statusToasts.map((args) => args[0]),
                unhandledRejections: window.__unhandledRejectionCount,
            };
        }"""
    )

    assert result == {
        "selected": "default",
        "toasts": ["speaker.switchFailed"],
        "unhandledRejections": 0,
    }


@pytest.mark.frontend
def test_devicechange_discards_an_older_out_of_order_enumeration(
    page: Page,
) -> None:
    device_change_source = extract_device_change_source()
    page.set_content("<main>devicechange generation harness</main>")
    page.add_script_tag(
        content=(
            r"""
            (() => {
                const pendingEnumerations = [];
                const reconcileCalls = [];
                let deviceChangeListener = null;
                Object.defineProperty(navigator, 'mediaDevices', {
                    configurable: true,
                    value: {
                        enumerateDevices() {
                            return new Promise((resolve) => {
                                pendingEnumerations.push(resolve);
                            });
                        },
                        addEventListener(type, listener) {
                            if (type === 'devicechange') deviceChangeListener = listener;
                        },
                    },
                });
                var cachedMicDevices = null;
                var cachedSpeakerDevices = null;
                var mediaDeviceChangeGeneration = 0;
                var mediaDeviceEnumerationGeneration = 0;
                var latestMediaDeviceEnumerationPromise = Promise.resolve(null);
                window.reconcileSelectedSpeakerDevices = async (devices) => {
                    reconcileCalls.push(devices.map((device) => device.deviceId));
                };
                window.renderFloatingMicList = async () => true;
                __DEVICE_CHANGE_SOURCE__
                window.__deviceChangeTest = {
                    emit: () => deviceChangeListener(),
                    resolve(index, devices) {
                        pendingEnumerations[index](devices);
                    },
                    result: () => ({
                        speakers: (cachedSpeakerDevices || []).map(
                            (device) => device.deviceId
                        ),
                        reconcileCalls: reconcileCalls.slice(),
                    }),
                };
            })();
            """.replace("__DEVICE_CHANGE_SOURCE__", device_change_source)
        )
    )

    result = page.evaluate(
        """async () => {
            const test = window.__deviceChangeTest;
            const older = test.emit();
            const newer = test.emit();
            test.resolve(1, [
                { kind: 'audioinput', deviceId: 'mic-new' },
                { kind: 'audiooutput', deviceId: 'default' },
                { kind: 'audiooutput', deviceId: 'preferred-speaker' },
            ]);
            await new Promise((resolve) => setTimeout(resolve, 0));
            test.resolve(0, [
                { kind: 'audioinput', deviceId: 'mic-old' },
                { kind: 'audiooutput', deviceId: 'default' },
            ]);
            await Promise.all([older, newer]);
            return test.result();
        }"""
    )

    assert result == {
        "speakers": ["default", "preferred-speaker"],
        "reconcileCalls": [["mic-new", "default", "preferred-speaker"]],
    }


@pytest.mark.frontend
def test_permission_enumeration_cannot_overwrite_a_newer_devicechange_result(
    page: Page,
) -> None:
    device_change_source = extract_device_change_source()
    page.set_content("<main>shared media enumeration generation harness</main>")
    page.add_script_tag(
        content=(
            r"""
            (() => {
                const pendingEnumerations = [];
                const reconcileCalls = [];
                let deviceChangeListener = null;
                Object.defineProperty(navigator, 'mediaDevices', {
                    configurable: true,
                    value: {
                        async getUserMedia() {
                            return { getTracks: () => [{ stop() {} }] };
                        },
                        enumerateDevices() {
                            return new Promise((resolve) => {
                                pendingEnumerations.push(resolve);
                            });
                        },
                        addEventListener(type, listener) {
                            if (type === 'devicechange') deviceChangeListener = listener;
                        },
                    },
                });
                var micPermissionGranted = false;
                var cachedMicDevices = null;
                var cachedSpeakerDevices = null;
                var mediaDeviceChangeGeneration = 0;
                var mediaDeviceEnumerationGeneration = 0;
                var latestMediaDeviceEnumerationPromise = Promise.resolve(null);
                window.reconcileSelectedSpeakerDevices = async (devices) => {
                    reconcileCalls.push(devices.map((device) => device.deviceId));
                };
                window.renderFloatingMicList = async () => true;
                __DEVICE_CHANGE_SOURCE__
                window.__mediaEnumerationTest = {
                    startPermission: () => ensureMicrophonePermission(),
                    emitDeviceChange: () => deviceChangeListener(),
                    pendingCount: () => pendingEnumerations.length,
                    resolve(index, devices) {
                        pendingEnumerations[index](devices);
                    },
                    result: () => ({
                        microphones: (cachedMicDevices || []).map(
                            (device) => device.deviceId
                        ),
                        speakers: (cachedSpeakerDevices || []).map(
                            (device) => device.deviceId
                        ),
                        reconcileCalls: reconcileCalls.slice(),
                    }),
                };
            })();
            """.replace("__DEVICE_CHANGE_SOURCE__", device_change_source)
        )
    )

    result = page.evaluate(
        """async () => {
            const test = window.__mediaEnumerationTest;
            const waitForPendingCount = async (expected) => {
                for (let attempt = 0; attempt < 1000; attempt += 1) {
                    if (test.pendingCount() >= expected) return;
                    await new Promise((resolve) => setTimeout(resolve, 0));
                }
                throw new Error('expected media enumeration was not observed');
            };
            const permission = test.startPermission();
            await waitForPendingCount(1);
            const deviceChange = test.emitDeviceChange();
            await waitForPendingCount(2);
            test.resolve(1, [
                { kind: 'audioinput', deviceId: 'mic-new' },
                { kind: 'audiooutput', deviceId: 'default' },
                { kind: 'audiooutput', deviceId: 'preferred-speaker' },
            ]);
            await deviceChange;
            test.resolve(0, [
                { kind: 'audioinput', deviceId: 'mic-old' },
                { kind: 'audiooutput', deviceId: 'default' },
            ]);
            const permissionDevices = await permission;
            return {
                permissionDevices: permissionDevices.map(
                    (device) => device.deviceId
                ),
                ...test.result(),
            };
        }"""
    )

    assert result == {
        "permissionDevices": ["mic-new"],
        "microphones": ["mic-new"],
        "speakers": ["default", "preferred-speaker"],
        "reconcileCalls": [["mic-new", "default", "preferred-speaker"]],
    }


@pytest.mark.frontend
def test_newer_enumeration_reconciles_after_an_older_route_is_blocked(
    page: Page,
) -> None:
    device_change_source = extract_device_change_source()
    page.set_content("<main>media enumeration reconciliation ownership harness</main>")
    page.add_script_tag(
        content=(
            r"""
            (() => {
                const pendingEnumerations = [];
                const reconcileCalls = [];
                let deviceChangeListener = null;
                let releaseFirstReconciliation;
                const firstReconciliationGate = new Promise((resolve) => {
                    releaseFirstReconciliation = resolve;
                });
                let reconciliationTail = Promise.resolve();
                let effectiveDevices = [];
                Object.defineProperty(navigator, 'mediaDevices', {
                    configurable: true,
                    value: {
                        async getUserMedia() {
                            return { getTracks: () => [{ stop() {} }] };
                        },
                        enumerateDevices() {
                            return new Promise((resolve) => {
                                pendingEnumerations.push(resolve);
                            });
                        },
                        addEventListener(type, listener) {
                            if (type === 'devicechange') deviceChangeListener = listener;
                        },
                    },
                });
                var micPermissionGranted = false;
                var cachedMicDevices = null;
                var cachedSpeakerDevices = null;
                var mediaDeviceChangeGeneration = 0;
                var mediaDeviceEnumerationGeneration = 0;
                var latestMediaDeviceEnumerationPromise = Promise.resolve(null);
                window.reconcileSelectedSpeakerDevices = (devices) => {
                    const deviceIds = devices.map((device) => device.deviceId);
                    const operation = reconciliationTail.then(async () => {
                        reconcileCalls.push(deviceIds);
                        if (reconcileCalls.length === 1) {
                            await firstReconciliationGate;
                        }
                        effectiveDevices = deviceIds;
                    });
                    reconciliationTail = operation.catch(() => {});
                    return operation;
                };
                window.renderFloatingMicList = async () => true;
                __DEVICE_CHANGE_SOURCE__
                window.__mediaReconciliationTest = {
                    startPermission: () => ensureMicrophonePermission(),
                    emitDeviceChange: () => deviceChangeListener(),
                    pendingCount: () => pendingEnumerations.length,
                    reconcileCount: () => reconcileCalls.length,
                    resolve(index, devices) {
                        pendingEnumerations[index](devices);
                    },
                    releaseFirstReconciliation() {
                        releaseFirstReconciliation();
                    },
                    result: () => ({
                        microphones: (cachedMicDevices || []).map(
                            (device) => device.deviceId
                        ),
                        speakers: (cachedSpeakerDevices || []).map(
                            (device) => device.deviceId
                        ),
                        reconcileCalls: reconcileCalls.slice(),
                        effectiveDevices: effectiveDevices.slice(),
                    }),
                };
            })();
            """.replace("__DEVICE_CHANGE_SOURCE__", device_change_source)
        )
    )

    result = page.evaluate(
        """async () => {
            const test = window.__mediaReconciliationTest;
            const waitFor = async (predicate, message) => {
                for (let attempt = 0; attempt < 1000; attempt += 1) {
                    if (predicate()) return;
                    await new Promise((resolve) => setTimeout(resolve, 0));
                }
                throw new Error(message);
            };

            const deviceChange = test.emitDeviceChange();
            await waitFor(
                () => test.pendingCount() >= 1,
                'expected the devicechange enumeration'
            );
            test.resolve(0, [
                { kind: 'audioinput', deviceId: 'mic-old' },
                { kind: 'audiooutput', deviceId: 'default' },
            ]);
            await waitFor(
                () => test.reconcileCount() === 1,
                'expected the older reconciliation to block'
            );

            const permission = test.startPermission();
            await waitFor(
                () => test.pendingCount() >= 2,
                'expected the newer permission enumeration'
            );
            test.resolve(1, [
                { kind: 'audioinput', deviceId: 'mic-new' },
                { kind: 'audiooutput', deviceId: 'default' },
                { kind: 'audiooutput', deviceId: 'preferred-speaker' },
            ]);
            test.releaseFirstReconciliation();
            await Promise.all([deviceChange, permission]);
            return test.result();
        }"""
    )

    assert result == {
        "microphones": ["mic-new"],
        "speakers": ["default", "preferred-speaker"],
        "reconcileCalls": [
            ["mic-old", "default"],
            ["mic-new", "default", "preferred-speaker"],
        ],
        "effectiveDevices": ["mic-new", "default", "preferred-speaker"],
    }


@pytest.mark.frontend
def test_voice_action_uses_shared_260ms_hover_collapse(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(
                window.__voicePopoverTest.popup()
            );
        }"""
    )

    page.locator(
        '[data-neko-mic-main-action="device"]'
    ).hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 1")
    page.locator(
        '.neko-mic-subwindow[data-neko-mic-action-key="device"]'
    ).hover()
    page.wait_for_timeout(320)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1

    page.locator("#outside-target").hover()
    page.wait_for_timeout(100)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    page.wait_for_function(
        "window.__voicePopoverTest.panels() === 0", timeout=2000
    )


@pytest.mark.frontend
def test_voice_action_rerender_clears_the_previous_hover_timer(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(
                window.__voicePopoverTest.popup()
            );
        }"""
    )

    page.locator(
        '[data-neko-mic-main-action="device"]'
    ).hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 1")
    page.locator("#outside-target").hover()
    page.wait_for_timeout(50)

    page.evaluate(
        """async () => {
            const test = window.__voicePopoverTest;
            await window.renderFloatingMicList(test.popup());
            test.action('device').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
        }"""
    )
    page.wait_for_timeout(320)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 1
    assert page.evaluate("!!window.__voicePopoverTest.panel('device')") is True


@pytest.mark.frontend
def test_stale_screen_open_cannot_relabel_a_new_voice_subwindow(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    result = page.evaluate(
        """async () => {
            const test = window.__voicePopoverTest;
            const popup = test.popup();
            await window.renderFloatingMicList(popup);
            test.deferScreenSources();
            test.action('screen').click();
            if (test.pendingScreenSources() !== 1) {
                throw new Error('expected the old screen panel to be pending');
            }

            await window.renderFloatingMicList(popup);
            test.action('device').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const newDevicePanel = test.panel('device');
            const beforeResolve = {
                count: test.ownedPanels().length,
                actionKey: newDevicePanel?.getAttribute(
                    'data-neko-mic-action-key'
                ),
            };

            test.resolveScreenSources();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const currentPanel = test.ownedPanels()[0];
            return {
                beforeResolve,
                afterResolve: {
                    count: test.ownedPanels().length,
                    samePanel: currentPanel === newDevicePanel,
                    actionKey: currentPanel?.getAttribute(
                        'data-neko-mic-action-key'
                    ),
                },
            };
        }"""
    )

    expected = {"count": 1, "actionKey": "device"}
    assert result["beforeResolve"] == expected
    assert result["afterResolve"] == {
        **expected,
        "samePanel": True,
    }


@pytest.mark.frontend
def test_action_row_controls_are_siblings_and_do_not_cross_trigger(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            await window.renderFloatingMicList(
                window.__voicePopoverTest.popup()
            );
        }"""
    )

    structure = page.evaluate(
        """() => {
            const test = window.__voicePopoverTest;
            const screenAction = test.action('screen');
            const screenToggle = test.screenToggle();
            const screenRow = test.actionRow('screen');
            const deviceRow = test.actionRow('device');
            const speakerRow = test.actionRow('speaker-device');
            const spatialInput = document.querySelector(
                '.neko-voice-check-block .neko-voice-setting-toggle-input'
            );
            return {
                screenRowTag: screenRow?.tagName,
                screenToggleTag: screenToggle?.tagName,
                screenSiblings: screenAction?.parentElement === screenRow
                    && screenToggle?.parentElement === screenRow,
                screenNested: screenAction?.contains(screenToggle),
                // Rows without a control of their own hold just the action.
                deviceRowChildren: Array.from(deviceRow?.children || []).map(
                    (node) => node.dataset.nekoMicMainAction || node.tagName
                ),
                speakerRowChildren: Array.from(speakerRow?.children || []).map(
                    (node) => node.dataset.nekoMicMainAction || node.tagName
                ),
                inputsInsideActionButtons: document.querySelectorAll(
                    '[data-neko-mic-main-action] input'
                ).length,
                // The spatial audio check cell is a standalone block, not part
                // of any action row or button.
                spatialInRow: spatialInput?.closest(
                    '[data-neko-mic-main-action-row]'
                ) !== null,
                spatialInButton: spatialInput?.closest('button') !== null,
            };
        }"""
    )
    assert structure == {
        "screenRowTag": "DIV",
        "screenToggleTag": "BUTTON",
        "screenSiblings": True,
        "screenNested": False,
        "deviceRowChildren": ["device"],
        "speakerRowChildren": ["speaker-device"],
        "inputsInsideActionButtons": 0,
        "spatialInRow": False,
        "spatialInButton": False,
    }

    screen_toggle = page.locator(
        '[data-neko-mic-main-action-row="screen"] '
        '[data-neko-screen-share-action="toggle"]'
    )
    screen_toggle.focus()
    page.keyboard.press("Space")
    assert page.evaluate("window.__screenToggleCalls") == 1
    assert page.evaluate("window.__voicePopoverTest.panels()") == 0

    # Hovering the sibling control does not open the row's subwindow.
    screen_toggle.hover()
    page.wait_for_timeout(50)
    assert page.evaluate("window.__voicePopoverTest.panels()") == 0

    screen_toggle.click()
    page.wait_for_timeout(50)
    assert page.evaluate(
        """() => ({
            panels: window.__voicePopoverTest.panels(),
            toggleCalls: window.__screenToggleCalls,
        })"""
    ) == {"panels": 0, "toggleCalls": 2}

    # A check cell in the panel toggles its own setting and opens nothing.
    spatial_input = page.locator(
        ".neko-voice-check-block .neko-voice-setting-toggle-input"
    )
    spatial_input.click()
    page.wait_for_timeout(50)
    assert page.evaluate(
        """() => ({
            panels: window.__voicePopoverTest.panels(),
            spatial: window.__voicePopoverTest.state.spatialAudioEnabled,
            toggleCalls: window.__screenToggleCalls,
        })"""
    ) == {"panels": 0, "spatial": False, "toggleCalls": 2}
    spatial_input.focus()
    page.keyboard.press("Space")
    assert page.evaluate(
        """() => ({
            panels: window.__voicePopoverTest.panels(),
            spatial: window.__voicePopoverTest.state.spatialAudioEnabled,
        })"""
    ) == {"panels": 0, "spatial": True}

    # Open the row's subwindow from the keyboard, then rest on the sibling
    # toggle: the row owns the whole hover surface, so the subwindow stays and
    # the toggle is not triggered.
    screen_toggle.hover()
    screen_action = page.locator('[data-neko-mic-main-action="screen"]')
    screen_action.focus()
    page.keyboard.press("Enter")
    page.wait_for_function("window.__voicePopoverTest.panels() === 1")
    screen_toggle.hover()
    page.wait_for_timeout(320)
    assert page.evaluate(
        """() => ({
            panels: window.__voicePopoverTest.panels(),
            actionKey: window.__voicePopoverTest.ownedPanels()[0]
                ?.getAttribute('data-neko-mic-action-key'),
            toggleCalls: window.__screenToggleCalls,
        })"""
    ) == {"panels": 1, "actionKey": "screen", "toggleCalls": 2}
    # The screen subwindow ignores plain leaves; it closes once the pointer has
    # been in it and then returns to the menu's non-action area.
    page.locator('.neko-mic-subwindow[data-neko-mic-action-key="screen"]').hover()
    page.wait_for_timeout(100)
    page.locator(".mic-gain-container").hover()
    page.wait_for_function("window.__voicePopoverTest.panels() === 0")


@pytest.mark.frontend
def test_voice_settings_pending_clears_only_after_target_session(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        "(source) => { new Function('S', source)(window.appState); }",
        extract_voice_settings_pending_source(),
    )

    result = page.evaluate(
        """async () => {
            const test = window.__voicePopoverTest;
            const state = test.state;
            let pendingChangedEvents = 0;
            window.addEventListener('neko:voice-settings-pending-changed', () => {
                pendingChangedEvents += 1;
            });
            const snapshot = () => ({
                until: state.voiceSettingsPendingUntilEpoch,
                route: state.pendingVoiceRouteIndependentAsr,
                events: pendingChangedEvents,
            });

            state.voiceSessionStartEpoch = 10;
            window.markVoiceSettingsPending();
            const marked = snapshot();

            const settleBeforeTarget = window.settleVoiceSettingsPending();
            const afterEarlySettle = snapshot();

            // A session that started at the current epoch is not the target.
            window.dispatchEvent(new CustomEvent('neko:voice-session-started'));
            const afterCurrentEpochStart = snapshot();

            state.voiceSessionStartEpoch = 11;
            window.dispatchEvent(new CustomEvent('neko:voice-session-started'));
            const afterTargetSession = snapshot();

            // Nothing left to clear: no further change event.
            window.dispatchEvent(new CustomEvent('neko:voice-session-started'));
            const afterRepeatStart = snapshot();

            // Changed during a call: remember the route that call is really
            // on, and keep the first snapshot for the same target session.
            window.markVoiceSettingsPending(true);
            const routeMarked = snapshot();
            window.markVoiceSettingsPending(false);
            const routeKept = snapshot();

            // The panel itself no longer listens for session starts.
            await window.renderFloatingMicList(test.popup());
            const sessionListenersWithPanel = test.listenerBalance[
                'window:neko:voice-session-started'
            ];

            state.voiceSessionStartEpoch = 13;
            const settleAfterTarget = window.settleVoiceSettingsPending();
            const afterLateSettle = snapshot();

            const saveArgs = [];
            const syncArgs = [];
            let finishSync;
            window.appSettings = {
                saveSettings: (options) => { saveArgs.push(options); },
                syncSettingsToServer: (options) => {
                    syncArgs.push(options);
                    return new Promise((resolve) => { finishSync = resolve; });
                },
            };
            window.persistVoiceSettingChange();
            const syncPromise = state.pendingSettingsSyncPromise;
            const pendingWhileSyncing = syncPromise instanceof Promise;
            finishSync();
            await syncPromise;

            return {
                marked,
                settleBeforeTarget,
                afterEarlySettle,
                afterCurrentEpochStart,
                afterTargetSession,
                afterRepeatStart,
                routeMarked,
                routeKept,
                sessionListenersWithPanel,
                settleAfterTarget,
                afterLateSettle,
                saveArgs,
                syncArgs,
                pendingWhileSyncing,
                pendingAfterSync: state.pendingSettingsSyncPromise,
            };
        }"""
    )

    assert result["marked"] == {"until": 11, "route": None, "events": 0}
    assert result["settleBeforeTarget"] is False
    assert result["afterEarlySettle"] == {"until": 11, "route": None, "events": 0}
    assert result["afterCurrentEpochStart"] == {
        "until": 11,
        "route": None,
        "events": 0,
    }
    assert result["afterTargetSession"] == {
        "until": None,
        "route": None,
        "events": 1,
    }
    assert result["afterRepeatStart"] == {"until": None, "route": None, "events": 1}
    assert result["routeMarked"] == {"until": 12, "route": True, "events": 1}
    assert result["routeKept"] == {"until": 12, "route": True, "events": 1}
    # Only the module-level listener: rendering the panel adds none.
    assert result["sessionListenersWithPanel"] == 1
    assert result["settleAfterTarget"] is True
    assert result["afterLateSettle"] == {"until": None, "route": None, "events": 1}
    assert result["saveArgs"] == [{"skipServerSync": True}]
    assert result["syncArgs"] == [{"userInitiated": True}]
    assert result["pendingWhileSyncing"] is True
    assert result["pendingAfterSync"] is None


@pytest.mark.frontend
def test_voice_popover_keeps_keyboard_access(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    before_open = page.evaluate(
        """async () => {
            const popup = window.__voicePopoverTest.popup();
            await window.renderFloatingMicList(popup);
            const container = window.__voicePopoverTest.action('device');
            container.focus();
            return {
                actionTag: container.tagName,
                actionFocused: document.activeElement === container,
                panelsBeforeEnter: window.__voicePopoverTest.panels(),
            };
        }"""
    )
    page.keyboard.press("Enter")
    page.wait_for_function("window.__voicePopoverTest.panels() === 1")
    after_open = page.evaluate(
        """() => {
            const panel = window.__voicePopoverTest.panel('device');
            return {
                panels: window.__voicePopoverTest.panels(),
                actionKey: panel?.getAttribute('data-neko-mic-action-key'),
                options: panel ? panel.querySelectorAll('.mic-option').length : 0,
            };
        }"""
    )

    assert before_open == {
        "actionTag": "BUTTON",
        "actionFocused": True,
        "panelsBeforeEnter": 0,
    }
    assert after_open["panels"] == 1
    assert after_open["actionKey"] == "device"
    assert after_open["options"] >= 1


@pytest.mark.frontend
def test_voice_popover_preserves_cross_window_active_route_across_rerender(
    page: Page,
) -> None:
    install_voice_popover_harness(page, deferred_permission=False)

    result = page.evaluate(
        """async () => {
            const popup = window.__voicePopoverTest.popup();
            const state = window.__voicePopoverTest.state;
            await window.renderFloatingMicList(popup);

            // app-settings applies the other window's new preference to S, but
            // the current session remains on the route captured before that
            // preference changed. The shared pending snapshot must survive the
            // popup's owned-disposer rerender.
            state.voiceChatActive = true;
            state.independentAsrActive = true;
            state.pendingVoiceRouteIndependentAsr = true;
            state.voiceSettingsPendingUntilEpoch = 11;
            state.independentAsrEnabled = false;
            const rendered = await window.renderFloatingMicList(popup);
            return {
                rendered,
                route: state.pendingVoiceRouteIndependentAsr,
                until: state.voiceSettingsPendingUntilEpoch,
                preference: state.independentAsrEnabled,
            };
        }"""
    )

    assert result == {
        "rendered": True,
        "route": True,
        "until": 11,
        "preference": False,
    }


@pytest.mark.frontend
def test_voice_popover_keyboard_focus_ring_is_visible(page: Page) -> None:
    install_voice_popover_harness(page, deferred_permission=False)
    page.evaluate(
        """async () => {
            const popup = window.__voicePopoverTest.popup();
            await window.renderFloatingMicList(popup);
            const container = window.__voicePopoverTest.action('screen');
            container.focus();
        }"""
    )

    page.keyboard.press("Enter")
    page.wait_for_selector(
        '.neko-mic-subwindow[data-neko-mic-action-key="screen"] '
        ".neko-screen-source-title-match-toggle",
        state="attached",
    )

    result = page.evaluate(
        """() => {
            const panel = window.__voicePopoverTest.panel('screen');
            const input = panel.querySelector(
                '.neko-screen-source-title-match-toggle'
            );
            input.focus();
            // Small settings in the subwindows are shared check cells (NekoUI.createCheck): the real
            // checkbox is invisible and covers the cell, so the focus ring is drawn as an outline on the cell.
            const cell = input.closest('.nk-check');
            const style = getComputedStyle(cell);
            return {
                focused: document.activeElement === input,
                isCheckCell: !!cell && cell.querySelector('.nk-pawmark') !== null,
                outlineStyle: style.outlineStyle,
                outlineWidth: parseFloat(style.outlineWidth),
            };
        }"""
    )
    assert result["focused"] is True
    assert result["isCheckCell"] is True
    assert result["outlineStyle"] != "none"
    assert result["outlineWidth"] >= 2


@pytest.mark.frontend
def test_shared_audio_capture_script_is_safe_on_web_routes(
    page: Page, running_server: str
) -> None:
    audio_capture_console_errors: list[str] = []
    page_errors: list[str] = []
    script_responses: list[tuple[str, int]] = []

    page.on(
        "console",
        lambda message: audio_capture_console_errors.append(
            f"{message.text} @ {message.location}"
        )
        if (
            message.type == "error"
            and "/static/app/app-audio-capture.js"
            in message.location.get("url", "")
        )
        else None,
    )
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.on(
        "response",
        lambda response: script_responses.append((response.url, response.status))
        if "/static/app/app-audio-capture.js" in response.url
        else None,
    )

    root_page = page.context.new_page()
    root_audio_capture_console_errors: list[str] = []
    root_page_errors: list[str] = []
    root_script_responses: list[tuple[str, int]] = []
    root_page.on(
        "console",
        lambda message: root_audio_capture_console_errors.append(
            f"{message.text} @ {message.location}"
        )
        if (
            message.type == "error"
            and "/static/app/app-audio-capture.js"
            in message.location.get("url", "")
        )
        else None,
    )
    root_page.on(
        "pageerror",
        lambda error: root_page_errors.append(str(error)),
    )
    root_page.on(
        "response",
        lambda response: root_script_responses.append(
            (response.url, response.status)
        )
        if "/static/app/app-audio-capture.js" in response.url
        else None,
    )
    root_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    root_page.wait_for_function("typeof window.renderFloatingMicList === 'function'")
    assert any(status == 200 for _, status in root_script_responses)
    assert not root_page_errors, root_page_errors
    assert not root_audio_capture_console_errors, "\n".join(
        root_audio_capture_console_errors
    )
    root_page.close()

    page.goto(f"{running_server}/chat", wait_until="domcontentloaded")
    page.wait_for_function("typeof window.renderFloatingMicList === 'function'")
    page.wait_for_timeout(500)

    assert any(status == 200 for _, status in script_responses)
    assert page.locator(
        "#live2d-popup-mic, #vrm-popup-mic, #mmd-popup-mic"
    ).count() == 0
    assert page.locator('[id$="-voice-recognition-settings"]').count() == 0
    assert not page_errors, page_errors
    assert not audio_capture_console_errors, "\n".join(
        audio_capture_console_errors
    )
