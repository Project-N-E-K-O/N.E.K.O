import json
from pathlib import Path

import pytest
from playwright.sync_api import Page


ROOT = Path(__file__).resolve().parents[2]
APP_SCREEN = ROOT / "static" / "app" / "app-screen.js"
DESKTOP_CAPTURE_PROVIDER = ROOT / "static" / "app" / "desktop-capture-provider.js"
# The screen-source list builds its buttons through window.NekoUI (shared components).
NEKO_UI = ROOT / "static" / "neko-ui.js"


def _install_screen_source_harness(
    page: Page,
    *,
    thumbnail_timeout_ms: int = 15_000,
    source_enumeration_may_prompt: bool = False,
    initial_storage: dict[str, str] | None = None,
    mobile: bool = False,
) -> None:
    page.set_content(
        '<div id="live2d-popup-screen" '
        'style="display:flex;opacity:1"></div>'
    )
    page.evaluate(
        """(options) => {
            const storedValues = new Map(Object.entries(options.initialStorage));
            Object.defineProperty(window, 'localStorage', {
                configurable: true,
                value: {
                    getItem(key) {
                        return storedValues.has(key) ? storedValues.get(key) : null;
                    },
                    setItem(key, value) {
                        storedValues.set(key, String(value));
                    },
                    removeItem(key) {
                        storedValues.delete(key);
                    },
                },
            });
            window.__storedValues = storedValues;
            window.appState = { selectedScreenSourceId: null };
            // app-proactive.js is not loaded here; its keep-the-stream rule
            // follows the appState flag these tests set.
            window.holdsProactiveVisionStream = () => window.appState.proactiveVisionEnabled === true;
            window.canProactiveVisionRunDuringSpeech = () => window.appState.proactiveVisionEnabled === true;
            window.appConst = {
                SCREEN_SOURCE_THUMBNAIL_TIMEOUT: options.thumbnailTimeoutMs,
            };
            window.appUtils = { isMobile: () => options.mobile };
            window.safeT = (_key, fallback) => fallback;
            window.t = (key, options = {}) => {
                if (key === 'app.screenSource.loading') return 'Loading...';
                if (key === 'app.screenSource.screenLabel') {
                    return `Screen ${options.index}`;
                }
                if (key === 'app.screenSource.titleFilterPlaceholder') {
                    return 'Filter window titles';
                }
                if (key === 'app.screenSource.titleFilterAriaLabel') {
                    return 'Filter windows by title';
                }
                if (key === 'app.screenSource.noWindowMatches') {
                    return 'No matching windows';
                }
                return key;
            };
            window.showStatusToast = () => {};
            window.__captureCalls = [];
            window.__metadataThumbnailReads = 0;
            window.__thumbnailResolve = null;
            const thumbnailPromise = new Promise((resolve) => {
                window.__thumbnailResolve = resolve;
            });
            const emptyMetadataThumbnail = {
                isEmpty() { return true; },
                toDataURL() {
                    window.__metadataThumbnailReads += 1;
                    return '';
                },
            };
            window.__metadataSources = [
                { id: 'screen:1', name: 'Entire Screen', display_id: '1', thumbnail: emptyMetadataThumbnail },
                { id: 'window:2', name: 'Editor', display_id: '', thumbnail: emptyMetadataThumbnail },
            ];
            window.__selectedSourceCalls = [];
            window.__desktopProvider = {
                sourceEnumerationMayPrompt: options.sourceEnumerationMayPrompt,
                getSources(options) {
                    window.__captureCalls.push(options);
                    if (options.thumbnailSize.width === 0) {
                        return Promise.resolve(window.__metadataSources);
                    }
                    return thumbnailPromise;
                },
                setSelectedSource(sourceId) {
                    window.__selectedSourceCalls.push(sourceId);
                    return Promise.resolve();
                },
            };
            window.electronDesktopCapturer = window.__desktopProvider;
        }""",
        {
            "thumbnailTimeoutMs": thumbnail_timeout_ms,
            "sourceEnumerationMayPrompt": source_enumeration_may_prompt,
            "initialStorage": initial_storage or {},
            "mobile": mobile,
        },
    )
    page.add_script_tag(path=str(NEKO_UI))
    page.add_script_tag(path=str(DESKTOP_CAPTURE_PROVIDER))
    page.add_script_tag(path=str(APP_SCREEN))


@pytest.mark.frontend
def test_screen_source_names_render_before_cached_thumbnails(page: Page) -> None:
    _install_screen_source_harness(page)

    rendered = page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    )
    assert rendered is True
    page.wait_for_function("window.__captureCalls.length === 2")

    before_thumbnails = page.evaluate(
        """() => ({
            labels: Array.from(document.querySelectorAll('.screen-source-option span'))
                .map((node) => node.textContent),
            loadingCount: document.querySelectorAll(
                '.screen-source-thumbnail-loading'
            ).length,
            imageCount: document.querySelectorAll(
                '.screen-source-thumbnail-ready img'
            ).length,
            metadataThumbnailReads: window.__metadataThumbnailReads,
            calls: window.__captureCalls,
        })"""
    )
    assert before_thumbnails == {
        "labels": ["Screen 1", "Editor"],
        "loadingCount": 2,
        "imageCount": 0,
        "metadataThumbnailReads": 0,
        "calls": [
            {
                "types": ["window", "screen"],
                "thumbnailSize": {"width": 0, "height": 0},
            },
            {
                "types": ["window", "screen"],
                "thumbnailSize": {"width": 160, "height": 100},
                "thumbnailCache": True,
            },
        ],
    }

    page.evaluate(
        """() => window.__thumbnailResolve([
            {
                id: 'screen:1',
                name: 'Entire Screen',
                display_id: '1',
                thumbnail: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='
            },
            {
                id: 'window:2',
                name: 'Editor',
                display_id: '',
                thumbnail: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='
            },
            {
                id: 'window:stale',
                name: 'Closed Window',
                display_id: '',
                thumbnail: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='
            },
        ])"""
    )
    page.wait_for_function(
        "document.querySelectorAll('.screen-source-thumbnail-ready img').length === 2"
    )

    after_thumbnails = page.evaluate(
        """() => ({
            optionCount: document.querySelectorAll('.screen-source-option').length,
            loadingCount: document.querySelectorAll(
                '.screen-source-thumbnail-loading'
            ).length,
            imageCount: document.querySelectorAll(
                '.screen-source-thumbnail-ready img'
            ).length,
        })"""
    )
    assert after_thumbnails == {
        "optionCount": 2,
        "loadingCount": 0,
        "imageCount": 2,
    }


@pytest.mark.frontend
def test_screen_source_hung_thumbnail_request_falls_back_after_timeout(
    page: Page,
) -> None:
    _install_screen_source_harness(page, thumbnail_timeout_ms=25)

    rendered = page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    )
    assert rendered is True
    page.wait_for_function(
        "document.querySelectorAll('.screen-source-thumbnail-fallback').length === 2"
    )

    state = page.evaluate(
        """() => ({
            calls: window.__captureCalls,
            loadingCount: document.querySelectorAll(
                '.screen-source-thumbnail-loading'
            ).length,
            fallbackCount: document.querySelectorAll(
                '.screen-source-thumbnail-fallback'
            ).length,
        })"""
    )
    assert state == {
        "calls": [
            {
                "types": ["window", "screen"],
                "thumbnailSize": {"width": 0, "height": 0},
            },
            {
                "types": ["window", "screen"],
                "thumbnailSize": {"width": 160, "height": 100},
                "thumbnailCache": True,
            },
        ],
        "loadingCount": 0,
        "fallbackCount": 2,
    }


@pytest.mark.frontend
def test_window_title_filter_is_local_and_keeps_screens_visible(page: Page) -> None:
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)
    page.evaluate(
        """() => {
            window.__metadataSources.push({
                id: 'window:3',
                name: 'Browser Preview',
                display_id: '',
                thumbnail: null,
            });
        }"""
    )

    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """() => {
            const input = document.querySelector('.screen-source-title-filter');
            input.value = '  EDIT  ';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            const filtered = Object.fromEntries(
                Array.from(document.querySelectorAll('.screen-source-option'))
                    .map((option) => [option.dataset.sourceName, option.hidden])
            );
            const editorDisplay = getComputedStyle(document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            )).display;
            const browserDisplay = getComputedStyle(document.querySelector(
                '.screen-source-option[data-source-id="window:3"]'
            )).display;
            input.value = 'missing title';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            return {
                filtered,
                editorDisplay,
                browserDisplay,
                filterBeforeScreens: Boolean(
                    input.compareDocumentPosition(document.querySelector(
                        '.screen-source-screen-label'
                    )) & Node.DOCUMENT_POSITION_FOLLOWING
                ),
                screenHiddenAfterNoMatch: document.querySelector(
                    '.screen-source-option[data-source-id="screen:1"]'
                ).hidden,
                noMatchHidden: document.querySelector(
                    '.screen-source-no-window-matches'
                ).hidden,
                captureCalls: window.__captureCalls,
            };
        }"""
    )
    assert result == {
        "filtered": {
            "Entire Screen": False,
            "Editor": False,
            "Browser Preview": True,
        },
        "editorDisplay": "flex",
        "browserDisplay": "none",
        "filterBeforeScreens": True,
        "screenHiddenAfterNoMatch": False,
        "noMatchHidden": False,
        "captureCalls": [
            {
                "types": ["window", "screen"],
                "thumbnailSize": {"width": 0, "height": 0},
            }
        ],
    }


@pytest.mark.frontend
def test_remembered_title_restores_only_one_normalized_exact_match(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=True,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "EDITOR",
            "selectedScreenSourceId": "window:stale",
        },
    )
    page.evaluate(
        """() => {
            window.__metadataSources[1].id = 'window:new';
            window.__metadataSources[1].name = '  Editor  ';
        }"""
    )

    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """() => ({
            selectedId: window.appState.selectedScreenSourceId,
            storedId: window.__storedValues.get('selectedScreenSourceId'),
            rememberedTitle: window.__storedValues.get('selectedScreenWindowTitle'),
            selectedSourceCalls: window.__selectedSourceCalls,
            selectedOptions: Array.from(document.querySelectorAll(
                '.screen-source-option.selected'
            )).map((option) => option.dataset.sourceId),
        })"""
    )
    assert result == {
        "selectedId": "window:new",
        "storedId": "window:new",
        "rememberedTitle": "EDITOR",
        "selectedSourceCalls": ["window:stale", "window:new"],
        "selectedOptions": ["window:new"],
    }


@pytest.mark.frontend
def test_remembered_title_does_not_guess_between_duplicate_windows(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=True,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:stale",
        },
    )
    page.evaluate(
        """() => {
            window.__metadataSources.push({
                id: 'window:3',
                name: ' editor ',
                display_id: '',
                thumbnail: null,
            });
        }"""
    )

    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """() => ({
            selectedId: window.appState.selectedScreenSourceId,
            hasStoredId: window.__storedValues.has('selectedScreenSourceId'),
            rememberedTitle: window.__storedValues.get('selectedScreenWindowTitle'),
            selectedSourceCalls: window.__selectedSourceCalls,
        })"""
    )
    assert result == {
        "selectedId": None,
        "hasStoredId": False,
        "rememberedTitle": "Editor",
        "selectedSourceCalls": ["window:stale", None],
    }


@pytest.mark.frontend
def test_current_explicit_selection_survives_duplicate_window_titles(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
        },
    )
    page.evaluate(
        """() => {
            window.__metadataSources.push({
                id: 'window:3',
                name: ' editor ',
                display_id: '',
                thumbnail: null,
            });
            window.selectScreenSource('window:2', 'Editor', 'Editor');
        }"""
    )

    result = page.evaluate(
        """async () => {
            const reconciliation = await window.appScreen
                .reconcileRememberedWindowSource(window.__metadataSources);
            return {
                status: reconciliation.status,
                sourceId: reconciliation.sourceId,
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId'),
                selectedSourceCalls: window.__selectedSourceCalls,
            };
        }"""
    )
    assert result == {
        "status": "matched",
        "sourceId": "window:2",
        "selectedId": "window:2",
        "storedId": "window:2",
        "selectedSourceCalls": [None, "window:2"],
    }


@pytest.mark.frontend
def test_remembered_title_wins_when_an_old_source_id_is_reused(page: Page) -> None:
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=True,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Browser Preview",
            "selectedScreenSourceId": "window:2",
        },
    )
    page.evaluate(
        """() => {
            window.__metadataSources.push({
                id: 'window:new-browser',
                name: 'Browser Preview',
                display_id: '',
                thumbnail: null,
            });
        }"""
    )

    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    assert page.evaluate("window.appState.selectedScreenSourceId") == (
        "window:new-browser"
    )
    assert page.evaluate("window.__selectedSourceCalls") == [
        "window:2",
        "window:new-browser",
    ]


@pytest.mark.frontend
def test_clicking_a_closed_window_asks_to_choose_again_instead_of_selecting(
    page: Page,
) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    result = page.evaluate(
        """async () => {
            window.__toasts = [];
            window.showStatusToast = (message) => window.__toasts.push(message);
            // The window closes after the list was rendered.
            window.__metadataSources = window.__metadataSources.filter(
                (source) => source.id !== 'window:2'
            );
            document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            return {
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId') || null,
                pushedToMain: window.__selectedSourceCalls.filter(Boolean),
                toasts: window.__toasts,
                closedOptionLeft: !!document.querySelector(
                    '.screen-source-option[data-source-id="window:2"]'
                ),
                screenOptionLeft: !!document.querySelector(
                    '.screen-source-option[data-source-id="screen:1"]'
                ),
                noWindowsHintShown: !document.querySelector(
                    '.screen-source-no-window-matches'
                ).hidden,
                windowGroupShown: document.querySelector(
                    '.screen-source-window-label'
                ).style.display !== 'none',
                screenGroupShown: document.querySelector(
                    '.screen-source-screen-label'
                ).style.display !== 'none',
            };
        }"""
    )
    # A stale option must not become the selection: starting to share with a
    # missing window falls back to a whole monitor.
    assert result == {
        "selectedId": None,
        "storedId": None,
        "pushedToMain": [],
        "toasts": ["所选来源已不存在（窗口可能已关闭），请重新选择"],
        "closedOptionLeft": False,
        "screenOptionLeft": True,
        # The emptied window group is hidden as a whole, not left as an empty
        # grid with a "no matches" hint for an empty filter.
        "noWindowsHintShown": False,
        "windowGroupShown": False,
        "screenGroupShown": True,
    }


@pytest.mark.frontend
def test_click_selection_proceeds_when_the_availability_lookup_fails(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    selected = page.evaluate(
        """async () => {
            const original = window.__desktopProvider.getSources;
            window.__desktopProvider.getSources = () => Promise.reject(new Error('bridge down'));
            document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__desktopProvider.getSources = original;
            return window.appState.selectedScreenSourceId;
        }"""
    )
    # A flaky bridge keeps the previous behaviour; sharing start still runs
    # its own existence check.
    assert selected == "window:2"


@pytest.mark.frontend
def test_click_selection_does_not_enumerate_when_it_may_prompt(page: Page) -> None:
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    result = page.evaluate(
        """async () => {
            const before = window.__captureCalls.length;
            document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            return {
                extraCalls: window.__captureCalls.length - before,
                selectedId: window.appState.selectedScreenSourceId,
            };
        }"""
    )
    # On Linux another enumeration could reopen the portal dialog.
    assert result == {"extraCalls": 0, "selectedId": "window:2"}


@pytest.mark.frontend
def test_later_click_supersedes_a_pending_availability_check(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    selected = page.evaluate(
        """async () => {
            const original = window.__desktopProvider.getSources;
            let releaseFirst = null;
            let calls = 0;
            window.__desktopProvider.getSources = (options) => {
                calls += 1;
                if (calls === 1) {
                    return new Promise((resolve) => {
                        releaseFirst = () => resolve(window.__metadataSources);
                    });
                }
                return original(options);
            };
            document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            ).click();
            document.querySelector(
                '.screen-source-option[data-source-id="screen:1"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            releaseFirst();
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__desktopProvider.getSources = original;
            return window.appState.selectedScreenSourceId;
        }"""
    )
    # The first click's late check must not overwrite the newer choice.
    assert selected == "screen:1"


@pytest.mark.frontend
def test_retitled_source_needs_a_second_click_on_the_refreshed_card(
    page: Page,
) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    result = page.evaluate(
        """async () => {
            window.__toasts = [];
            window.showStatusToast = (message) => window.__toasts.push(message);
            window.setScreenSourceTitleMatchEnabled(true);
            // The window retitled itself after the list was rendered — or the
            // id now belongs to a different window.
            window.__metadataSources = window.__metadataSources.map((source) => (
                source.id === 'window:2' ? { ...source, name: 'Editor - draft' } : source
            ));
            const option = document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            );
            option.click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            const afterFirst = {
                selectedId: window.appState.selectedScreenSourceId,
                cardName: option.dataset.sourceName,
                cardTitle: option.title,
                toasts: [...window.__toasts],
            };
            option.click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            return {
                afterFirst,
                selectedId: window.appState.selectedScreenSourceId,
                remembered: window.__storedValues.get('selectedScreenWindowTitle'),
            };
        }"""
    )
    # The first click only shows the current title; sharing a window the user
    # did not see is never committed from a stale card.
    assert result["afterFirst"] == {
        "selectedId": None,
        "cardName": "Editor - draft",
        "cardTitle": "Editor - draft",
        "toasts": ["app.screenSource.sourceRenamed"],
    }
    assert result["selectedId"] == "window:2"
    assert result["remembered"] == "Editor - draft"


@pytest.mark.frontend
def test_window_with_a_constantly_changing_title_is_selected_on_the_second_click(
    page: Page,
) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    result = page.evaluate(
        """async () => {
            const original = window.__desktopProvider.getSources;
            let tick = 0;
            // Download progress / blinking unread titles: every lookup differs.
            window.__desktopProvider.getSources = (options) => {
                tick += 1;
                window.__metadataSources = window.__metadataSources.map((source) => (
                    source.id === 'window:2'
                        ? { ...source, name: `Downloading ${tick * 10}%` } : source
                ));
                return original(options);
            };
            const option = document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            );
            option.click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            const afterFirst = window.appState.selectedScreenSourceId;
            option.click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__desktopProvider.getSources = original;
            return {
                afterFirst,
                afterSecond: window.appState.selectedScreenSourceId,
                cardName: option.dataset.sourceName,
            };
        }"""
    )
    # The confirmation stops only once; after the user has seen a fresh title
    # the next click selects with the latest one.
    assert result == {
        "afterFirst": None,
        "afterSecond": "window:2",
        "cardName": "Downloading 20%",
    }


@pytest.mark.frontend
def test_card_renamed_in_place_needs_one_confirmation(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    result = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            // A reused cached list got the current title, but its thumbnail
            // still shows whatever window had this id before.
            window.__metadataSources = window.__metadataSources.map((source) => (
                source.id === 'window:2' ? { ...source, name: 'Browser' } : source
            ));
            window.refreshScreenSourceOptionNames(popup, window.__metadataSources);
            const option = popup.querySelector('.screen-source-option[data-source-id="window:2"]');
            option.click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            const afterFirst = window.appState.selectedScreenSourceId;
            option.click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            return { afterFirst, afterSecond: window.appState.selectedScreenSourceId };
        }"""
    )
    assert result == {"afterFirst": None, "afterSecond": "window:2"}


@pytest.mark.frontend
def test_confirmed_click_still_selects_after_the_list_is_reopened(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    selected = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            const original = window.__desktopProvider.getSources;
            let release = null;
            let calls = 0;
            window.__desktopProvider.getSources = (options) => {
                calls += 1;
                if (calls === 1) {
                    return new Promise((resolve) => {
                        release = () => resolve(window.__metadataSources);
                    });
                }
                return original(options);
            };
            popup.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            await window.renderFloatingScreenSourceList(popup);
            release();
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__desktopProvider.getSources = original;
            return window.appState.selectedScreenSourceId;
        }"""
    )
    # Reopening the list is not a cancel: an existing, unchanged source the
    # user clicked is still selected.
    assert selected == "window:2"


@pytest.mark.frontend
def test_in_place_rename_refreshes_the_selected_source_label(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    labels = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            popup.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            const before = window.getSelectedScreenSourceLabel();
            window.__metadataSources = window.__metadataSources.map((source) => (
                source.id === 'window:2' ? { ...source, name: 'Editor - draft' } : source
            ));
            window.refreshScreenSourceOptionNames(popup, window.__metadataSources);
            return { before, after: window.getSelectedScreenSourceLabel() };
        }"""
    )
    # The settings row summary follows the card, as a full render would.
    assert labels == {"before": "Editor", "after": "Editor - draft"}


@pytest.mark.frontend
def test_window_losing_its_title_still_needs_confirmation(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    result = page.evaluate(
        """async () => {
            // The id now reports an empty title (an untitled window may have
            // taken it over); the card still shows "Editor".
            window.__metadataSources = window.__metadataSources.map((source) => (
                source.id === 'window:2' ? { ...source, name: '' } : source
            ));
            const option = document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            );
            window.setScreenSourceTitleMatchEnabled(true);
            const originalT = window.t;
            window.t = (key, options = {}) => {
                if (key === 'app.screenSource.sourceRenamed') {
                    window.__lastRenameToastSource = options.source;
                }
                return originalT(key, options);
            };
            option.click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            const afterFirst = {
                selectedId: window.appState.selectedScreenSourceId,
                cardName: option.dataset.sourceName,
            };
            // The confirming click must keep the verified empty title, not
            // fall back to the card's render-time "Editor".
            option.click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            return {
                afterFirst,
                selectedId: window.appState.selectedScreenSourceId,
                remembered: window.__storedValues.get('selectedScreenWindowTitle') || null,
            };
        }"""
    )
    assert result == {
        "afterFirst": {"selectedId": None, "cardName": ""},
        "selectedId": "window:2",
        "remembered": None,
    }
    # The confirmation names the verified (empty) title, not the stale one.
    assert page.evaluate("window.__lastRenameToastSource") == ""


@pytest.mark.frontend
def test_stale_render_result_is_checked_against_the_fresh_card(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    selected = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            const original = window.__desktopProvider.getSources;
            const oldSnapshot = window.__metadataSources.slice();
            let release = null;
            let calls = 0;
            window.__desktopProvider.getSources = (options) => {
                calls += 1;
                if (calls === 1) {
                    return new Promise((resolve) => { release = () => resolve(oldSnapshot); });
                }
                return original(options);
            };
            popup.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            // The list is reopened and now shows another window behind that id.
            window.__metadataSources = window.__metadataSources.map((source) => (
                source.id === 'window:2' ? { ...source, name: 'Browser' } : source
            ));
            await window.renderFloatingScreenSourceList(popup);
            release();  // the old lookup still says "Editor"
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__desktopProvider.getSources = original;
            return window.appState.selectedScreenSourceId;
        }"""
    )
    # The fresh list shows "Browser"; the stale result must not select it.
    assert selected is None


@pytest.mark.frontend
def test_failed_check_from_a_replaced_render_still_compares_titles(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    selected = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            const original = window.__desktopProvider.getSources;
            let fail = null;
            let calls = 0;
            window.__desktopProvider.getSources = (options) => {
                calls += 1;
                if (calls === 1) {
                    return new Promise((_resolve, reject) => {
                        fail = () => reject(new Error('bridge timeout'));
                    });
                }
                return original(options);
            };
            popup.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__metadataSources = window.__metadataSources.map((source) => (
                source.id === 'window:2' ? { ...source, name: 'Browser' } : source
            ));
            await window.renderFloatingScreenSourceList(popup);
            fail();  // the old check cannot verify anything
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__desktopProvider.getSources = original;
            return window.appState.selectedScreenSourceId;
        }"""
    )
    # The old card said "Editor", the fresh one says "Browser": no selection.
    assert selected is None


@pytest.mark.frontend
def test_in_place_refresh_reconciles_the_remembered_window(page: Page) -> None:
    _install_screen_source_harness(page)
    page.evaluate(
        """() => {
            window.__metadataSources = window.__metadataSources.concat([
                { id: 'window:3', name: 'Browser', display_id: '' },
            ]);
        }"""
    )
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    result = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            window.setScreenSourceTitleMatchEnabled(true);
            popup.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            const before = window.appState.selectedScreenSourceId;
            // Same ids, but the remembered "Editor" now lives behind window:3.
            const swapped = window.__metadataSources.map((source) => {
                if (source.id === 'window:2') return { ...source, name: 'Browser' };
                if (source.id === 'window:3') return { ...source, name: 'Editor' };
                return source;
            });
            window.refreshScreenSourceOptionNames(popup, swapped);
            return { before, after: window.appState.selectedScreenSourceId };
        }"""
    )
    # A reused list resolves the remembered title like a fresh render does.
    assert result == {"before": "window:2", "after": "window:3"}


@pytest.mark.frontend
def test_rename_confirmation_resets_and_skips_screens(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    result = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            const option = popup.querySelector('.screen-source-option[data-source-id="window:2"]');
            const rename = (id, name) => {
                window.__metadataSources = window.__metadataSources.map((source) => (
                    source.id === id ? { ...source, name } : source
                ));
            };
            const click = async (target) => {
                target.click();
                await new Promise((resolve) => setTimeout(resolve, 20));
                return window.appState.selectedScreenSourceId;
            };
            // Confirm once (first click prompts), leaving the card acknowledged…
            rename('window:2', 'Browser');
            const firstClick = await click(option);
            // …then the reused card is renamed in place again before the next click.
            rename('window:2', 'Mail');
            window.refreshScreenSourceOptionNames(popup, window.__metadataSources);
            const afterInPlaceRename = await click(option);
            // A monitor's name change is not a window retitle: no prompt.
            rename('screen:1', 'Built-in Display');
            const screenClick = await click(
                popup.querySelector('.screen-source-option[data-source-id="screen:1"]')
            );
            return { firstClick, afterInPlaceRename, screenClick };
        }"""
    )
    assert result == {
        "firstClick": None,
        "afterInPlaceRename": None,
        "screenClick": "screen:1",
    }


@pytest.mark.frontend
def test_refresh_option_names_updates_cards_and_filter_in_place(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    result = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            const filter = popup.querySelector('.screen-source-title-filter');
            filter.value = 'editor';
            filter.dispatchEvent(new Event('input'));
            window.refreshScreenSourceOptionNames(popup, [
                { id: 'screen:1', name: 'Entire Screen' },
                { id: 'window:2', name: 'Browser' },
            ]);
            const option = popup.querySelector('.screen-source-option[data-source-id="window:2"]');
            return {
                name: option.dataset.sourceName,
                label: option.querySelector('.screen-source-option-label').textContent,
                hiddenByFilter: option.hidden,
            };
        }"""
    )
    # The renamed card no longer matches the active filter.
    assert result == {"name": "Browser", "label": "Browser", "hiddenByFilter": True}


@pytest.mark.frontend
def test_refreshed_card_title_feeds_a_later_remember_toggle(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    remembered = page.evaluate(
        """async () => {
            window.__metadataSources = window.__metadataSources.map((source) => (
                source.id === 'window:2' ? { ...source, name: 'Editor - draft' } : source
            ));
            const option = document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            );
            option.click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            option.click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            // Enabling "remember window" afterwards reads the title from the card.
            window.setScreenSourceTitleMatchEnabled(true);
            return window.__storedValues.get('selectedScreenWindowTitle');
        }"""
    )
    assert remembered == "Editor - draft"


@pytest.mark.frontend
def test_pending_click_yields_to_a_choice_made_and_reverted_meanwhile(
    page: Page,
) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    selected = page.evaluate(
        """async () => {
            document.querySelector(
                '.screen-source-option[data-source-id="screen:1"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            const original = window.__desktopProvider.getSources;
            let release = null;
            window.__desktopProvider.getSources = () => new Promise((resolve) => {
                release = () => resolve(window.__metadataSources);
            });
            document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            // Another window picks window:9, then goes back to screen:1: the
            // final id equals the click-time one, but newer choices happened.
            for (const id of ['window:9', 'screen:1']) {
                window.__storedValues.set('selectedScreenSourceId', id);
                window.dispatchEvent(new StorageEvent('storage', {
                    key: 'selectedScreenSourceId', newValue: id,
                }));
            }
            release();
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__desktopProvider.getSources = original;
            return window.appState.selectedScreenSourceId;
        }"""
    )
    assert selected == "screen:1"


@pytest.mark.frontend
def test_pending_click_from_a_replaced_render_is_dropped(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    result = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            const original = window.__desktopProvider.getSources;
            let release = null;
            let calls = 0;
            window.__desktopProvider.getSources = (options) => {
                calls += 1;
                if (calls === 1) {
                    return new Promise((resolve) => {
                        // The old snapshot no longer has window:2.
                        release = () => resolve(window.__metadataSources.filter(
                            (source) => source.id !== 'window:2'
                        ));
                    });
                }
                return original(options);
            };
            popup.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            // The popup is closed and reopened while the check is pending.
            await window.renderFloatingScreenSourceList(popup);
            release();
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__desktopProvider.getSources = original;
            return {
                selectedId: window.appState.selectedScreenSourceId,
                freshWindowCardKept: !!popup.querySelector(
                    '.screen-source-option[data-source-id="window:2"]'
                ),
            };
        }"""
    )
    # The obsolete click neither selects nor prunes the fresh list.
    assert result == {"selectedId": None, "freshWindowCardKept": True}


@pytest.mark.frontend
def test_background_clear_does_not_drop_a_pending_click(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    selected = page.evaluate(
        """async () => {
            document.querySelector(
                '.screen-source-option[data-source-id="screen:1"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            const original = window.__desktopProvider.getSources;
            let release = null;
            window.__desktopProvider.getSources = () => new Promise((resolve) => {
                release = () => resolve(window.__metadataSources);
            });
            document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            // Another window cleared the selection: not a competing choice.
            window.__storedValues.delete('selectedScreenSourceId');
            window.dispatchEvent(new StorageEvent('storage', {
                key: 'selectedScreenSourceId', newValue: null,
            }));
            release();
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__desktopProvider.getSources = original;
            return window.appState.selectedScreenSourceId;
        }"""
    )
    assert selected == "window:2"


@pytest.mark.frontend
def test_pending_click_does_not_override_a_newer_cross_window_selection(
    page: Page,
) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True
    selected = page.evaluate(
        """async () => {
            const original = window.__desktopProvider.getSources;
            let release = null;
            window.__desktopProvider.getSources = () => new Promise((resolve) => {
                release = () => resolve(window.__metadataSources);
            });
            document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            // Another window picks a different source while the check runs.
            window.__storedValues.set('selectedScreenSourceId', 'screen:1');
            window.dispatchEvent(new StorageEvent('storage', {
                key: 'selectedScreenSourceId', newValue: 'screen:1',
            }));
            release();
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__desktopProvider.getSources = original;
            return window.appState.selectedScreenSourceId;
        }"""
    )
    assert selected == "screen:1"


@pytest.mark.frontend
def test_later_click_in_another_list_supersedes_a_pending_check(page: Page) -> None:
    _install_screen_source_harness(page)
    selected = page.evaluate(
        """async () => {
            const first = document.getElementById('live2d-popup-screen');
            const second = document.createElement('div');
            second.id = 'second-screen-list';
            second.style.display = 'flex';
            second.style.opacity = '1';
            document.body.appendChild(second);
            await window.renderFloatingScreenSourceList(first);
            await window.renderFloatingScreenSourceList(second);
            const original = window.__desktopProvider.getSources;
            let releaseFirst = null;
            let calls = 0;
            window.__desktopProvider.getSources = (options) => {
                calls += 1;
                if (calls === 1) {
                    return new Promise((resolve) => {
                        releaseFirst = () => resolve(window.__metadataSources);
                    });
                }
                return original(options);
            };
            first.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            second.querySelector('.screen-source-option[data-source-id="screen:1"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            releaseFirst();
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__desktopProvider.getSources = original;
            return window.appState.selectedScreenSourceId;
        }"""
    )
    # The click made later in the other list wins, whichever check ends last.
    assert selected == "screen:1"


@pytest.mark.frontend
def test_window_selection_and_toggle_bound_the_remembered_title(page: Page) -> None:
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """async () => {
            document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const hasTitleBeforeEnable = window.__storedValues.has(
                'selectedScreenWindowTitle'
            );
            window.setScreenSourceTitleMatchEnabled(true);
            const rememberedAfterEnable = window.__storedValues.get(
                'selectedScreenWindowTitle'
            );
            document.querySelector(
                '.screen-source-option[data-source-id="screen:1"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const hasTitleAfterScreen = window.__storedValues.has(
                'selectedScreenWindowTitle'
            );
            document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const rememberedAfterWindow = window.__storedValues.get(
                'selectedScreenWindowTitle'
            );
            window.setScreenSourceTitleMatchEnabled(false);
            return {
                hasTitleBeforeEnable,
                rememberedAfterEnable,
                hasTitleAfterScreen,
                rememberedAfterWindow,
                enabledAfterDisable: window.isScreenSourceTitleMatchEnabled(),
                hasRememberedTitleAfterDisable: window.__storedValues.has(
                    'selectedScreenWindowTitle'
                ),
            };
        }"""
    )
    assert result == {
        "hasTitleBeforeEnable": False,
        "rememberedAfterEnable": "Editor",
        "hasTitleAfterScreen": False,
        "rememberedAfterWindow": "Editor",
        "enabledAfterDisable": False,
        "hasRememberedTitleAfterDisable": False,
    }


@pytest.mark.frontend
def test_selected_source_label_is_bound_to_the_selected_id(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """async () => {
            const events = [];
            window.addEventListener('neko:screen-source-changed', (event) => {
                events.push(event.detail);
            });
            const record = () => JSON.parse(
                window.__storedValues.get('selectedScreenSourceLabel') || 'null'
            );
            async function pick(sourceId) {
                document.querySelector(
                    '.screen-source-option[data-source-id="' + sourceId + '"]'
                ).click();
                await new Promise((resolve) => setTimeout(resolve, 0));
                return { label: window.getSelectedScreenSourceLabel(), record: record() };
            }
            function syncFromOtherWindow(key, value) {
                window.__storedValues.set(key, value);
                window.dispatchEvent(new StorageEvent('storage', {
                    key,
                    newValue: value,
                }));
                return window.getSelectedScreenSourceLabel();
            }
            const windowPick = await pick('window:2');
            const screenPick = await pick('screen:1');
            // Another window writes the id first, then its label record.
            const idBeforeLabel = syncFromOtherWindow('selectedScreenSourceId', 'window:9');
            const idWithLabel = syncFromOtherWindow(
                'selectedScreenSourceLabel',
                JSON.stringify({ id: 'window:9', name: 'Browser' })
            );
            return {
                windowPick,
                screenPick,
                idBeforeLabel,
                idWithLabel,
                events,
            };
        }"""
    )

    assert result == {
        # "Remember window" is off: the title stays in memory, not in storage.
        "windowPick": {"label": "Editor", "record": {"id": "window:2"}},
        "screenPick": {"label": "Screen 1", "record": {"id": "screen:1", "screenIndex": 0}},
        # Unknown window title: say it is a window, never reuse another label.
        "idBeforeLabel": "app.screenSource.genericWindow",
        "idWithLabel": "Browser",
        "events": [
            {"sourceId": "window:2", "sourceLabel": "Editor"},
            {"sourceId": "screen:1", "sourceLabel": "Screen 1"},
            {"sourceId": "window:9", "sourceLabel": "app.screenSource.genericWindow"},
            {"sourceId": "window:9", "sourceLabel": "Browser"},
        ],
    }


@pytest.mark.frontend
def test_selected_window_title_is_stored_only_while_remembering(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """async () => {
            const record = () => JSON.parse(
                window.__storedValues.get('selectedScreenSourceLabel') || 'null'
            );
            document.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const off = record();
            window.setScreenSourceTitleMatchEnabled(true);
            const on = record();
            window.setScreenSourceTitleMatchEnabled(false);
            return {
                off,
                on,
                offAgain: record(),
                label: window.getSelectedScreenSourceLabel(),
            };
        }"""
    )

    assert result == {
        "off": {"id": "window:2"},
        "on": {"id": "window:2", "name": "Editor"},
        "offAgain": {"id": "window:2"},
        # The current page keeps showing the title it already knows.
        "label": "Editor",
    }


@pytest.mark.frontend
def test_disabling_remember_strips_title_from_a_record_this_page_did_not_write(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenSourceId": "window:2",
            "selectedScreenSourceLabel": '{"id":"window:2","name":"Editor"}',
        },
    )

    result = page.evaluate(
        """() => {
            const events = [];
            window.addEventListener('neko:screen-source-changed', (event) => {
                events.push(event.detail.sourceLabel);
            });
            const before = window.getSelectedScreenSourceLabel();
            window.setScreenSourceTitleMatchEnabled(false);
            return {
                before,
                record: JSON.parse(window.__storedValues.get('selectedScreenSourceLabel')),
                after: window.getSelectedScreenSourceLabel(),
                events,
            };
        }"""
    )

    assert result == {
        "before": "Editor",
        "record": {"id": "window:2"},
        "after": "app.screenSource.genericWindow",
        # This page gets no storage event for its own write; the row must refresh.
        "events": ["app.screenSource.genericWindow"],
    }


@pytest.mark.frontend
def test_cross_window_label_record_replaces_this_pages_cached_title(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """async () => {
            function syncFromOtherWindow(key, value) {
                window.__storedValues.set(key, value);
                window.dispatchEvent(new StorageEvent('storage', { key, newValue: value }));
                return window.getSelectedScreenSourceLabel();
            }
            async function pickEditorHere() {
                document.querySelector('.screen-source-option[data-source-id="window:2"]').click();
                await new Promise((resolve) => setTimeout(resolve, 0));
                return window.getSelectedScreenSourceLabel();
            }
            const cached = await pickEditorHere();
            // Same id, newer title written by another window.
            const renamed = syncFromOtherWindow(
                'selectedScreenSourceLabel',
                JSON.stringify({ id: 'window:2', name: 'Browser' })
            );
            await pickEditorHere();
            // Another window moves away and back without a broadcast. Within a
            // session the same id is the same window; renames arrive by
            // broadcast or a record with a different title.
            syncFromOtherWindow('selectedScreenSourceId', 'screen:1');
            window.__storedValues.delete('selectedScreenSourceLabel');
            const back = syncFromOtherWindow('selectedScreenSourceId', 'window:2');
            return { cached, back, renamed };
        }"""
    )

    assert result == {
        "cached": "Editor",
        "back": "Editor",
        "renamed": "Browser",
    }


@pytest.mark.frontend
def test_overlong_window_title_is_not_saved_as_a_truncated_label(page: Page) -> None:
    _install_screen_source_harness(
        page, initial_storage={"screenSourceTitleMatchEnabled": "true"}
    )

    result = page.evaluate(
        """async () => {
            window.__metadataSources[1].name = 'x'.repeat(600);
            await window.renderFloatingScreenSourceList(
                document.getElementById('live2d-popup-screen')
            );
            document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            return {
                label: window.getSelectedScreenSourceLabel(),
                record: JSON.parse(
                    window.__storedValues.get('selectedScreenSourceLabel') || 'null'
                ),
                rememberedTitle: window.__storedValues.get('selectedScreenWindowTitle') || null,
            };
        }"""
    )

    # Same rule as the remembered title: never persisted (nor truncated),
    # but this session still shows the full title.
    assert result == {
        "label": "x" * 600,
        "record": {"id": "window:2"},
        "rememberedTitle": None,
    }


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("locale", "window_label", "screen_label"),
    [("en", "Window", "Screen"), ("pt", "Janela", "Tela"), ("es", "Ventana", "Pantalla")],
)
def test_unknown_source_name_uses_singular_label_not_group_header(
    page: Page, locale: str, window_label: str, screen_label: str,
) -> None:
    # After a restart without "remember window" the title is unknown. The
    # subtitle must not borrow the plural list header ("Windows" reads like
    # the operating system).
    strings = json.loads(
        (ROOT / "static" / "locales" / f"{locale}.json").read_text(encoding="utf-8")
    )["app"]["screenSource"]
    _install_screen_source_harness(
        page, initial_storage={"selectedScreenSourceId": "window:9"}
    )

    result = page.evaluate(
        """(strings) => {
            window.t = (key) => key.startsWith('app.screenSource.')
                ? strings[key.slice('app.screenSource.'.length)] : key;
            const windowLabel = window.getSelectedScreenSourceLabel();
            window.dispatchEvent(new StorageEvent('storage', {
                key: 'selectedScreenSourceId', newValue: 'screen:9',
            }));
            return { windowLabel, screenLabel: window.getSelectedScreenSourceLabel() };
        }""",
        strings,
    )

    assert result == {"windowLabel": window_label, "screenLabel": screen_label}
    assert strings["windows"] != window_label


@pytest.mark.frontend
def test_cross_window_record_removal_and_screen_index_refresh_cache(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """async () => {
            function syncLabelRecord(value) {
                const oldValue = window.__storedValues.get('selectedScreenSourceLabel') || null;
                if (value === null) {
                    window.__storedValues.delete('selectedScreenSourceLabel');
                } else {
                    window.__storedValues.set('selectedScreenSourceLabel', value);
                }
                window.dispatchEvent(new StorageEvent('storage', {
                    key: 'selectedScreenSourceLabel',
                    oldValue,
                    newValue: value,
                }));
                return window.getSelectedScreenSourceLabel();
            }
            async function pick(sourceId) {
                document.querySelector(
                    '.screen-source-option[data-source-id="' + sourceId + '"]'
                ).click();
                await new Promise((resolve) => setTimeout(resolve, 0));
                return window.getSelectedScreenSourceLabel();
            }
            const windowLabel = await pick('window:2');
            // Another window found window:2 gone and deleted its record.
            const afterRemoval = syncLabelRecord(null);
            const screenLabel = await pick('screen:1');
            // Another window saw the same screen id at a different position.
            const afterReindex = syncLabelRecord(
                JSON.stringify({ id: 'screen:1', screenIndex: 1 })
            );
            // Another window deletes the record of a source this page is not
            // using; this page's own cached name must survive.
            const keptScreen = await pick('screen:1');
            window.__storedValues.set(
                'selectedScreenSourceLabel',
                JSON.stringify({ id: 'window:2' })
            );
            const afterOtherRemoval = syncLabelRecord(null);
            return {
                windowLabel, afterRemoval, screenLabel, afterReindex,
                keptScreen, afterOtherRemoval,
            };
        }"""
    )

    assert result == {
        "windowLabel": "Editor",
        "afterRemoval": "app.screenSource.genericWindow",
        "screenLabel": "Screen 1",
        "afterReindex": "Screen 2",
        "keptScreen": "Screen 1",
        "afterOtherRemoval": "Screen 1",
    }


@pytest.mark.frontend
def test_window_title_reaches_other_windows_by_broadcast_not_storage(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """async () => {
            // Stands in for the Pet / Chat window on the same origin.
            const other = new BroadcastChannel('neko-screen-source-label');
            const received = [];
            other.onmessage = (event) => received.push(event.data);
            const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
            function storageFromOtherWindow(key, value) {
                window.__storedValues.set(key, value);
                window.dispatchEvent(new StorageEvent('storage', { key, newValue: value }));
            }

            document.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await settle();
            const sent = received.slice();
            const stored = window.__storedValues.get('selectedScreenSourceLabel');

            // The other window re-picks the same id, now titled differently. Its
            // storage writes are identical, so only the broadcast carries this.
            other.postMessage({ meta: { id: 'window:2', name: 'Browser', screenIndex: null } });
            await settle();
            const renamed = window.getSelectedScreenSourceLabel();
            // Its title-less record for the same id must not wipe the title.
            storageFromOtherWindow('selectedScreenSourceLabel', JSON.stringify({ id: 'window:2' }));
            const afterTitleLessRecord = window.getSelectedScreenSourceLabel();

            // A new pick whose broadcast arrives before the storage events.
            other.postMessage({ meta: { id: 'window:7', name: 'Terminal', screenIndex: null } });
            await settle();
            storageFromOtherWindow('selectedScreenSourceId', 'window:7');
            storageFromOtherWindow('selectedScreenSourceLabel', JSON.stringify({ id: 'window:7' }));
            const broadcastFirst = window.getSelectedScreenSourceLabel();
            other.close();
            return { sent, stored, renamed, afterTitleLessRecord, broadcastFirst };
        }"""
    )

    assert result == {
        "sent": [{"meta": {"id": "window:2", "screenIndex": None, "name": "Editor"}}],
        # "Remember window" is off: nothing with the title is written to disk.
        "stored": '{"id":"window:2"}',
        "renamed": "Browser",
        "afterTitleLessRecord": "Browser",
        "broadcastFirst": "Terminal",
    }


@pytest.mark.frontend
def test_late_broadcast_for_another_source_keeps_this_pages_pick(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """async () => {
            const other = new BroadcastChannel('neko-screen-source-label');
            const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
            document.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await settle();
            // Sent by another window before this pick, delivered after it.
            other.postMessage({ meta: { id: 'window:9', name: 'Old pick', screenIndex: null } });
            await settle();
            const afterLateBroadcast = window.getSelectedScreenSourceLabel();
            // If that window's selection then syncs here, its title is known.
            window.__storedValues.set('selectedScreenSourceId', 'window:9');
            window.dispatchEvent(new StorageEvent('storage', {
                key: 'selectedScreenSourceId', newValue: 'window:9',
            }));
            const afterItsSelection = window.getSelectedScreenSourceLabel();
            other.close();
            return { afterLateBroadcast, afterItsSelection };
        }"""
    )

    assert result == {"afterLateBroadcast": "Editor", "afterItsSelection": "Old pick"}


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("source_id", "fallback"),
    [("window:2", "app.screenSource.genericWindow"), ("screen:1", "app.screenSource.genericScreen")],
)
def test_source_missing_from_enumeration_drops_its_name(
    page: Page, source_id: str, fallback: str,
) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """async (sourceId) => {
            document.querySelector(
                '.screen-source-option[data-source-id="' + sourceId + '"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const before = window.getSelectedScreenSourceLabel();
            // The window closed / the monitor was unplugged.
            window.__metadataSources = window.__metadataSources.filter(
                (source) => source.id !== sourceId
            );
            await window.renderFloatingScreenSourceList(
                document.getElementById('live2d-popup-screen')
            );
            return {
                before,
                after: window.getSelectedScreenSourceLabel(),
                record: window.__storedValues.get('selectedScreenSourceLabel') || null,
            };
        }""",
        source_id,
    )

    assert result["before"] != fallback
    assert result == {"before": result["before"], "after": fallback, "record": None}


@pytest.mark.frontend
def test_missing_source_keeps_another_windows_label_record(page: Page) -> None:
    _install_screen_source_harness(page)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """async () => {
            document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            // Another window already selected screen:1 and wrote its record;
            // this page has not processed that storage event yet.
            const otherRecord = JSON.stringify({ id: 'screen:1', screenIndex: 0 });
            window.__storedValues.set('selectedScreenSourceLabel', otherRecord);
            window.__metadataSources = window.__metadataSources.filter(
                (source) => source.id !== 'window:2'
            );
            await window.renderFloatingScreenSourceList(
                document.getElementById('live2d-popup-screen')
            );
            return {
                kept: window.__storedValues.get('selectedScreenSourceLabel') === otherRecord,
                label: window.getSelectedScreenSourceLabel(),
            };
        }"""
    )

    assert result == {"kept": True, "label": "app.screenSource.genericWindow"}


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("source_id", "expected_label"),
    [("window:2", "Editor"), ("screen:1", "Screen 1")],
)
def test_enumeration_fills_label_for_selection_saved_before_labels(
    page: Page,
    source_id: str,
    expected_label: str,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={"selectedScreenSourceId": source_id},
    )

    result = page.evaluate(
        """async () => {
            const events = [];
            window.addEventListener('neko:screen-source-changed', (event) => {
                events.push(event.detail.sourceLabel);
            });
            const before = window.getSelectedScreenSourceLabel();
            await window.renderFloatingScreenSourceList(
                document.getElementById('live2d-popup-screen')
            );
            const after = window.getSelectedScreenSourceLabel();
            // A second enumeration with the same data does not re-announce.
            await window.renderFloatingScreenSourceList(
                document.getElementById('live2d-popup-screen')
            );
            return { before, after, events };
        }"""
    )

    assert result == {
        "before": (
            "app.screenSource.genericWindow"
            if source_id.startswith("window:")
            else "app.screenSource.genericScreen"
        ),
        "after": expected_label,
        "events": [expected_label],
    }


@pytest.mark.frontend
def test_screen_label_follows_locale_change(page: Page) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "selectedScreenSourceId": "screen:1",
            "selectedScreenSourceLabel": '{"id":"screen:1","screenIndex":0}',
        },
    )

    result = page.evaluate(
        """() => {
            const events = [];
            window.addEventListener('neko:screen-source-changed', (event) => {
                events.push(event.detail.sourceLabel);
            });
            const before = window.getSelectedScreenSourceLabel();
            const previousT = window.t;
            window.t = (key, options = {}) => (
                key === 'app.screenSource.screenLabel'
                    ? `画面 ${options.index}`
                    : previousT(key, options)
            );
            window.dispatchEvent(new CustomEvent('localechange'));
            return { before, events };
        }"""
    )

    assert result == {"before": "Screen 1", "events": ["画面 1"]}


@pytest.mark.frontend
def test_remember_toggle_uses_current_explicit_title_not_hidden_picker(
    page: Page,
) -> None:
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)
    assert page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    ) is True

    result = page.evaluate(
        """async () => {
            const hiddenPicker = document.createElement('div');
            hiddenPicker.style.display = 'none';
            hiddenPicker.innerHTML = `
                <button class="screen-source-option"
                    data-source-id="window:2"
                    data-source-name="Old Editor"></button>
            `;
            document.getElementById('live2d-popup-screen')
                .insertAdjacentElement('beforebegin', hiddenPicker);

            document.querySelector(
                '#live2d-popup-screen '
                + '.screen-source-option[data-source-id="window:2"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            window.setScreenSourceTitleMatchEnabled(true);
            const rememberedAfterEnable = window.__storedValues.get(
                'selectedScreenWindowTitle'
            );
            const resolution = window.appScreen.reconcileRememberedWindowSource([
                { id: 'window:2', name: 'Editor' },
                { id: 'window:3', name: 'Old Editor' },
            ]);
            return {
                rememberedAfterEnable,
                status: resolution.status,
                selectedId: window.appState.selectedScreenSourceId,
            };
        }"""
    )

    assert result == {
        "rememberedAfterEnable": "Editor",
        "status": "matched",
        "selectedId": "window:2",
    }


@pytest.mark.frontend
def test_screen_source_prompt_provider_skips_thumbnail_reenumeration(
    page: Page,
) -> None:
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)

    rendered = page.evaluate(
        """async () => window.renderFloatingScreenSourceList(
            document.getElementById('live2d-popup-screen')
        )"""
    )
    assert rendered is True

    state = page.evaluate(
        """() => ({
            calls: window.__captureCalls,
            metadataThumbnailReads: window.__metadataThumbnailReads,
            loadingCount: document.querySelectorAll(
                '.screen-source-thumbnail-loading'
            ).length,
            fallbackCount: document.querySelectorAll(
                '.screen-source-thumbnail-fallback'
            ).length,
        })"""
    )
    assert state == {
        "calls": [
            {
                "types": ["window", "screen"],
                "thumbnailSize": {"width": 0, "height": 0},
            }
        ],
        "metadataThumbnailReads": 0,
        "loadingCount": 0,
        "fallbackCount": 2,
    }


@pytest.mark.frontend
def test_deferred_enumeration_waits_for_the_load_button(page: Page) -> None:
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)

    result = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            let deferredRenders = [];
            const rendered = await window.renderFloatingScreenSourceList(popup, {
                deferEnumeration: true,
                onDeferredRender: (value) => deferredRenders.push(value),
            });
            const callsBeforeClick = window.__captureCalls.length;
            const load = popup.querySelector('[data-neko-screen-source-deferred-load]');
            const loadText = load.textContent;
            load.click();
            for (let i = 0; i < 20 && !deferredRenders.length; i += 1) {
                await new Promise((resolve) => setTimeout(resolve, 0));
            }
            return {
                rendered,
                callsBeforeClick,
                loadText,
                callsAfterClick: window.__captureCalls.length,
                deferredRenders,
                options: popup.querySelectorAll('.screen-source-option').length,
                loadButtons: popup.querySelectorAll(
                    '[data-neko-screen-source-deferred-load]'
                ).length,
            };
        }"""
    )

    assert result == {
        "rendered": True,
        "callsBeforeClick": 0,
        "loadText": "app.screenSource.clickToChoose",
        "callsAfterClick": 1,
        "deferredRenders": [True],
        "options": 2,
        # Prompting providers keep a "choose again" button after listing.
        "loadButtons": 1,
    }


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("prompting", "platform", "source_count", "adopted"),
    # None: a legacy desktop bridge that never declared the capability; the
    # list infers it from the platform like the bridge does today. An older
    # macOS/Windows build with one screen and no window list must not restart
    # sharing every time the list opens; an older Linux build is a portal.
    [
        (True, "Windows NT 10.0; Win64; x64", 1, True),
        (True, "Windows NT 10.0; Win64; x64", 2, False),
        (False, "X11; Linux x86_64", 1, False),
        (None, "Windows NT 10.0; Win64; x64", 1, False),
        (None, "Macintosh; Intel Mac OS X 14_0", 1, False),
        (None, "X11; Linux x86_64", 1, True),
    ],
)
def test_prompting_single_source_is_adopted_without_second_click(
    page: Page, prompting: bool | None, platform: str, source_count: int, adopted: bool,
) -> None:
    _install_screen_source_harness(page, source_enumeration_may_prompt=prompting)

    result = page.evaluate(
        """async ([sourceCount, platform]) => {
            Object.defineProperty(navigator, 'userAgent', {
                configurable: true,
                value: 'Mozilla/5.0 (' + platform + ') AppleWebKit/537.36 Chrome/130 Safari/537.36',
            });
            window.__metadataSources = window.__metadataSources.slice(1, 1 + sourceCount)
                .concat(window.__metadataSources.slice(0, Math.max(0, sourceCount - 1)));
            await window.renderFloatingScreenSourceList(
                document.getElementById('live2d-popup-screen')
            );
            await new Promise((resolve) => setTimeout(resolve, 0));
            return {
                selected: window.getSelectedScreenSourceId(),
                label: window.getSelectedScreenSourceLabel(),
                pushed: window.__selectedSourceCalls.filter(Boolean),
                highlighted: Array.from(
                    document.querySelectorAll('.screen-source-option.selected')
                ).map((option) => option.dataset.sourceId),
                // Only the name enumeration; no second (thumbnail) getSources
                // that could reopen the system picker.
                enumerations: window.__captureCalls.length,
            };
        }""",
        [source_count, platform],
    )

    if adopted:
        assert result == {
            "selected": "window:2",
            "label": "Editor",
            "pushed": ["window:2"],
            "highlighted": ["window:2"],
            "enumerations": 1,
        }
    else:
        assert result == {
            "selected": None,
            "label": "",
            "pushed": [],
            "highlighted": [],
            # Providers that do not prompt still fetch thumbnails in a second pass.
            "enumerations": 1 if prompting is True else 2,
        }


@pytest.mark.frontend
@pytest.mark.parametrize("superseded", [False, True])
def test_portal_pick_is_adopted_even_if_the_panel_closed_meanwhile(
    page: Page, superseded: bool,
) -> None:
    # The pointer returning to the left menu closes the screen panel while
    # the system dialog is open; the user's pick must not be dropped. Only a
    # newer render in the same container takes over.
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)

    result = page.evaluate(
        """async (superseded) => {
            const popup = document.getElementById('live2d-popup-screen');
            const pending = [];
            window.__desktopProvider.getSources = () => new Promise((resolve) => {
                pending.push(resolve);
            });
            const firstRender = window.renderFloatingScreenSourceList(popup);
            if (superseded) {
                window.renderFloatingScreenSourceList(popup);
            } else {
                popup.remove();
            }
            pending[0]([{ id: 'window:2', name: 'Editor', display_id: '' }]);
            const rendered = await firstRender;
            await new Promise((resolve) => setTimeout(resolve, 0));
            return {
                rendered,
                selected: window.getSelectedScreenSourceId(),
                label: window.getSelectedScreenSourceLabel(),
            };
        }""",
        superseded,
    )

    if superseded:
        assert result == {"rendered": False, "selected": None, "label": ""}
    else:
        assert result == {"rendered": False, "selected": "window:2", "label": "Editor"}


@pytest.mark.frontend
def test_portal_screen_pick_does_not_claim_a_screen_number(page: Page) -> None:
    # The portal returns only the picked monitor, so its position in the
    # result says nothing about which physical screen it is.
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)

    result = page.evaluate(
        """async () => {
            window.__metadataSources = [
                { id: 'screen:3', name: 'Entire Screen', display_id: '3' },
            ];
            const events = [];
            window.addEventListener('neko:screen-source-changed', (event) => {
                events.push(event.detail.sourceLabel);
            });
            await window.renderFloatingScreenSourceList(
                document.getElementById('live2d-popup-screen')
            );
            await new Promise((resolve) => setTimeout(resolve, 0));
            const firstLabel = window.getSelectedScreenSourceLabel();
            // Opening the list again with the same portal answer keeps it generic.
            await window.renderFloatingScreenSourceList(
                document.getElementById('live2d-popup-screen')
            );
            await new Promise((resolve) => setTimeout(resolve, 0));
            return {
                selected: window.getSelectedScreenSourceId(),
                firstLabel,
                label: window.getSelectedScreenSourceLabel(),
                record: JSON.parse(
                    window.__storedValues.get('selectedScreenSourceLabel') || 'null'
                ),
                numberedEvents: events.filter((label) => /^Screen \d/.test(label)),
                // The option in the list is not numbered either.
                optionText: (() => {
                    const text = document.querySelector(
                        '.screen-source-option[data-source-id="screen:3"]'
                    ).textContent;
                    return {
                        generic: text.includes('app.screenSource.genericScreen'),
                        numbered: /Screen \d/.test(text),
                    };
                })(),
                // Clicking the already-selected option does not number it either.
                afterClick: await (async () => {
                    document.querySelector(
                        '.screen-source-option[data-source-id="screen:3"]'
                    ).click();
                    await new Promise((resolve) => setTimeout(resolve, 0));
                    return window.getSelectedScreenSourceLabel();
                })(),
                // Hovering the row again shows which source is chosen.
                deferredSummaryShown: await (async () => {
                    const popup = document.getElementById('live2d-popup-screen');
                    await window.renderFloatingScreenSourceList(popup, { deferEnumeration: true });
                    const summary = popup.querySelector('.screen-source-current');
                    return !!summary && !summary.hidden;
                })(),
            };
        }"""
    )

    assert result == {
        "selected": "screen:3",
        "firstLabel": "app.screenSource.genericScreen",
        "label": "app.screenSource.genericScreen",
        "record": {"id": "screen:3"},
        # Not even briefly announced as a numbered screen.
        "numberedEvents": [],
        "optionText": {"generic": True, "numbered": False},
        "afterClick": "app.screenSource.genericScreen",
        "deferredSummaryShown": True,
    }


@pytest.mark.frontend
@pytest.mark.parametrize("stored_id", ["window:2", "window:7"])
def test_portal_result_already_selected_is_trusted_for_capture(
    page: Page, stored_id: str,
) -> None:
    # window:2 = persisted id already equals the portal result;
    # window:7 = "remember window" reconciles the portal result by title.
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=True,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": stored_id,
        },
    )

    result = page.evaluate(
        """async () => {
            window.__metadataSources = window.__metadataSources.slice(1);
            const before = await window.appScreen.prepareRememberedWindowCapture();
            await window.renderFloatingScreenSourceList(
                document.getElementById('live2d-popup-screen')
            );
            await new Promise((resolve) => setTimeout(resolve, 0));
            const after = await window.appScreen.prepareRememberedWindowCapture();
            return {
                before: before.status,
                after: { allowed: after.allowed, status: after.status },
                selected: window.getSelectedScreenSourceId(),
                label: window.getSelectedScreenSourceLabel(),
            };
        }"""
    )

    assert result == {
        "before": "untrusted-prompt-source",
        "after": {"allowed": True, "status": "prompt-required"},
        "selected": "window:2",
        "label": "Editor",
    }


def _install_share_session(page: Page) -> None:
    # A running voice session whose captures are real MediaStreams, so a start
    # really reaches "sharing" (Stop enabled, screen button active). Captures
    # of ids in __share.holds wait until released; ids in __share.rejects fail
    # as if the user denied the request.
    page.evaluate(
        """() => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            const share = {
                calls: [],
                toasts: [],
                holds: new Set(),
                rejects: new Set(),
                pending: [],
                releaseAll() {
                    share.pending.splice(0).forEach((entry) => entry.resolve());
                },
                rejectAll() {
                    share.pending.splice(0).forEach((entry) => entry.reject());
                },
                state() {
                    return {
                        active: document.getElementById('screenButton')
                            .classList.contains('active'),
                        stopEnabled: !document.getElementById('stopButton').disabled,
                    };
                },
                async waitFor(predicate, ms = 5000) {
                    const deadline = Date.now() + ms;
                    while (!predicate() && Date.now() < deadline) {
                        await new Promise((resolve) => setTimeout(resolve, 20));
                    }
                    return predicate();
                },
            };
            window.__share = share;
            window.showStatusToast = (message) => { share.toasts.push(String(message)); };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    getUserMedia(constraints) {
                        const id = constraints.video.mandatory.chromeMediaSourceId;
                        share.calls.push(id);
                        if (share.rejects.has(id)) {
                            return Promise.reject(new DOMException('denied', 'NotAllowedError'));
                        }
                        const stream = () => document.createElement('canvas').captureStream(1);
                        if (share.holds.has(id)) {
                            return new Promise((resolve, reject) => {
                                share.pending.push({
                                    resolve: () => resolve(stream()),
                                    reject: () => reject(
                                        new DOMException('denied', 'NotAllowedError')
                                    ),
                                });
                            });
                        }
                        return Promise.resolve(stream());
                    },
                },
            });
        }"""
    )


@pytest.mark.frontend
def test_share_start_waits_for_a_pending_source_click(page: Page) -> None:
    # Clicking a source and then the share toggle right away: the click is
    # still checking that the source exists. The start must not capture the
    # previous source (or a default monitor) first.
    _install_screen_source_harness(page)
    _install_share_session(page)
    result = page.evaluate(
        """async () => {
            const share = window.__share;
            const popup = document.getElementById('live2d-popup-screen');
            await window.renderFloatingScreenSourceList(popup);
            document.querySelector(
                '.screen-source-option[data-source-id="screen:1"]'
            ).click();
            await share.waitFor(() => window.appState.selectedScreenSourceId === 'screen:1');
            const original = window.__desktopProvider.getSources;
            let release = null;
            let held = false;
            window.__desktopProvider.getSources = (options) => {
                if (!held && options.thumbnailSize.width === 0) {
                    held = true;
                    return new Promise((resolve) => {
                        release = () => resolve(window.__metadataSources);
                    });
                }
                return original(options);
            };
            popup.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            const start = window.startScreenSharing();
            await new Promise((resolve) => setTimeout(resolve, 50));
            const callsWhilePending = share.calls.slice();
            release();
            await start;
            await share.waitFor(() => share.calls.length >= 1);
            await new Promise((resolve) => setTimeout(resolve, 400));
            window.__desktopProvider.getSources = original;
            return {
                callsWhilePending,
                calls: share.calls.slice(),
                selectedId: window.appState.selectedScreenSourceId,
            };
        }"""
    )
    assert result["callsWhilePending"] == []
    assert result["selectedId"] == "window:2"
    assert result["calls"] and set(result["calls"]) == {"window:2"}


@pytest.mark.frontend
def test_share_start_also_waits_for_a_click_made_while_it_waits(page: Page) -> None:
    _install_screen_source_harness(page)
    _install_share_session(page)
    result = page.evaluate(
        """async () => {
            const share = window.__share;
            const popup = document.getElementById('live2d-popup-screen');
            window.__metadataSources = window.__metadataSources.concat([
                { id: 'window:3', name: 'Mail', display_id: '' },
            ]);
            await window.renderFloatingScreenSourceList(popup);
            const original = window.__desktopProvider.getSources;
            const releases = [];
            window.__desktopProvider.getSources = (options) => {
                if (releases.length < 2 && options.thumbnailSize.width === 0) {
                    return new Promise((resolve) => {
                        releases.push(() => resolve(window.__metadataSources));
                    });
                }
                return original(options);
            };
            popup.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            const start = window.startScreenSharing();
            await new Promise((resolve) => setTimeout(resolve, 20));
            // A second click while the start is already waiting.
            popup.querySelector('.screen-source-option[data-source-id="window:3"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            releases[0]();
            await new Promise((resolve) => setTimeout(resolve, 50));
            const callsBeforeSecondCheck = share.calls.slice();
            releases[1]();
            await start;
            await share.waitFor(() => share.calls.length >= 1);
            await new Promise((resolve) => setTimeout(resolve, 400));
            window.__desktopProvider.getSources = original;
            return {
                callsBeforeSecondCheck,
                calls: share.calls.slice(),
                selectedId: window.appState.selectedScreenSourceId,
            };
        }"""
    )
    assert result["callsBeforeSecondCheck"] == []
    assert result["selectedId"] == "window:3"
    assert result["calls"] and set(result["calls"]) == {"window:3"}


@pytest.mark.frontend
@pytest.mark.parametrize("rejection", ["closed", "retitled"])
def test_share_start_stops_when_the_pending_click_is_rejected(
    page: Page, rejection: str
) -> None:
    # The user asked for a source that turns out closed (or retitled and
    # needing a second click). Starting right away must not fall back to the
    # previous source or a default monitor.
    _install_screen_source_harness(page)
    _install_share_session(page)
    result = page.evaluate(
        """async (rejection) => {
            const share = window.__share;
            const popup = document.getElementById('live2d-popup-screen');
            await window.renderFloatingScreenSourceList(popup);
            popup.querySelector('.screen-source-option[data-source-id="screen:1"]').click();
            await share.waitFor(() => window.appState.selectedScreenSourceId === 'screen:1');
            const original = window.__desktopProvider.getSources;
            let release = null;
            let held = false;
            window.__desktopProvider.getSources = (options) => {
                if (!held && options.thumbnailSize.width === 0) {
                    held = true;
                    return new Promise((resolve) => {
                        release = () => resolve(window.__metadataSources);
                    });
                }
                return original(options);
            };
            popup.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            window.__metadataSources = rejection === 'closed'
                ? window.__metadataSources.filter((source) => source.id !== 'window:2')
                : window.__metadataSources.map((source) => (
                    source.id === 'window:2' ? { ...source, name: 'Other' } : source
                ));
            const start = window.startScreenSharing();
            await new Promise((resolve) => setTimeout(resolve, 20));
            release();
            await start;
            await new Promise((resolve) => setTimeout(resolve, 200));
            window.__desktopProvider.getSources = original;
            return {
                calls: share.calls.slice(),
                selectedId: window.appState.selectedScreenSourceId,
                sharing: share.state().active,
            };
        }""",
        rejection,
    )
    assert result == {"calls": [], "selectedId": "screen:1", "sharing": False}


@pytest.mark.frontend
def test_share_start_follows_a_later_accepted_click_after_a_rejected_one(
    page: Page,
) -> None:
    _install_screen_source_harness(page)
    _install_share_session(page)
    result = page.evaluate(
        """async () => {
            const share = window.__share;
            const popup = document.getElementById('live2d-popup-screen');
            window.__metadataSources = window.__metadataSources.concat([
                { id: 'window:3', name: 'Mail', display_id: '' },
            ]);
            await window.renderFloatingScreenSourceList(popup);
            const original = window.__desktopProvider.getSources;
            const releases = [];
            window.__desktopProvider.getSources = (options) => {
                if (releases.length < 2 && options.thumbnailSize.width === 0) {
                    return new Promise((resolve) => {
                        releases.push((sources) => resolve(sources));
                    });
                }
                return original(options);
            };
            popup.querySelector('.screen-source-option[data-source-id="window:2"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            const start = window.startScreenSharing();
            await new Promise((resolve) => setTimeout(resolve, 20));
            // The user also picks window:3 while both checks are pending…
            popup.querySelector('.screen-source-option[data-source-id="window:3"]').click();
            await new Promise((resolve) => setTimeout(resolve, 20));
            // …window:2's check reports it closed, then window:3's passes.
            releases[0](window.__metadataSources.filter((source) => source.id !== 'window:2'));
            await new Promise((resolve) => setTimeout(resolve, 20));
            releases[1](window.__metadataSources);
            await start;
            await share.waitFor(() => share.calls.length >= 1);
            await new Promise((resolve) => setTimeout(resolve, 400));
            window.__desktopProvider.getSources = original;
            return {
                calls: share.calls.slice(),
                selectedId: window.appState.selectedScreenSourceId,
            };
        }"""
    )
    assert result["selectedId"] == "window:3"
    assert result["calls"] and set(result["calls"]) == {"window:3"}


@pytest.mark.frontend
def test_portal_pick_switches_an_active_share_even_when_remembering(
    page: Page,
) -> None:
    # "Remember window" holds the previous title. The portal answer is the
    # user's new choice: the running share must move to it. The render
    # resolves before the restart so the caller can position the panel;
    # "choose again" stays usable (a newer pick supersedes this restart) and
    # the controls keep showing "sharing" while it restarts.
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=True,
        initial_storage={"screenSourceTitleMatchEnabled": "true"},
    )
    _install_share_session(page)

    result = page.evaluate(
        """async () => {
            const share = window.__share;
            const popup = document.getElementById('live2d-popup-screen');
            window.__metadataSources = [{ id: 'window:2', name: 'Editor', display_id: '' }];
            await window.renderFloatingScreenSourceList(popup);
            await window.startScreenSharing();
            const firstShare = { calls: share.calls.slice(), ...share.state() };
            const rememberedBefore = window.__storedValues.get('selectedScreenWindowTitle');

            window.__metadataSources = [{ id: 'window:5', name: 'Browser', display_id: '' }];
            const rendered = await window.renderFloatingScreenSourceList(popup);
            const chooseAgain = popup.querySelector('[data-neko-screen-source-deferred-load]');
            // Read right when the render resolves: the restart is still running.
            const whenRendered = {
                rendered,
                calls: share.calls.slice(),
                chooseAgainDisabled: chooseAgain.disabled,
                selected: window.getSelectedScreenSourceId(),
                ...share.state(),
            };
            await share.waitFor(() => share.calls.length >= 2);
            await new Promise((resolve) => setTimeout(resolve, 50));
            return {
                firstShare,
                rememberedBefore,
                whenRendered,
                after: { calls: share.calls.slice(), ...share.state() },
                remembered: window.__storedValues.get('selectedScreenWindowTitle'),
            };
        }"""
    )

    assert result == {
        "firstShare": {"calls": ["window:2"], "active": True, "stopEnabled": True},
        "rememberedBefore": "Editor",
        "whenRendered": {
            "rendered": True,
            "calls": ["window:2"],
            "chooseAgainDisabled": False,
            "selected": "window:5",
            "active": True,
            "stopEnabled": True,
        },
        "after": {"calls": ["window:2", "window:5"], "active": True, "stopEnabled": True},
        "remembered": "Browser",
    }


@pytest.mark.frontend
@pytest.mark.parametrize("phase", ["capture", "wait"])
def test_second_pick_during_restart_still_shares_the_new_source(
    page: Page, phase: str,
) -> None:
    # A second pick while the first switch is still restarting supersedes it
    # and must end up sharing the newest source.
    # capture: the first capture never settles (e.g. an unanswered permission
    #   request); the second pick must not wait for it.
    # wait: the first restart has not reached its start yet; it must not start
    #   as well, so the new source is captured exactly once.
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)
    _install_share_session(page)

    result = page.evaluate(
        """async (phase) => {
            const share = window.__share;
            await window.selectScreenSource('window:2', 'Editor', 'Editor', null);
            await window.startScreenSharing();
            share.holds.add('window:5');

            const firstPick = window.selectScreenSource('window:5', 'Browser', 'Browser', null);
            if (phase === 'capture') {
                await share.waitFor(() => share.pending.length > 0);
            } else {
                // Midway through the first restart's 300 ms pause: had it not
                // stepped aside, it would start as well.
                await new Promise((resolve) => setTimeout(resolve, 150));
            }
            const secondPick = window.selectScreenSource('window:7', 'Terminal', 'Terminal', null);
            const secondSettled = await Promise.race([
                secondPick.then(() => true),
                new Promise((resolve) => setTimeout(() => resolve(false), 5000)),
            ]);
            const whenSecondSettled = { calls: share.calls.slice(), ...share.state() };
            share.releaseAll();
            await firstPick;
            await new Promise((resolve) => setTimeout(resolve, 50));
            return { secondSettled, whenSecondSettled, after: { calls: share.calls, ...share.state() } };
        }""",
        phase,
    )

    calls = (
        ["window:2", "window:5", "window:7"] if phase == "capture"
        else ["window:2", "window:7"]
    )
    assert result == {
        "secondSettled": True,
        "whenSecondSettled": {"calls": calls, "active": True, "stopEnabled": True},
        "after": {"calls": calls, "active": True, "stopEnabled": True},
    }


@pytest.mark.frontend
@pytest.mark.parametrize("then", ["wait", "toggle"])
def test_pick_while_a_start_is_pending_shares_the_new_source(
    page: Page, then: str,
) -> None:
    # Not sharing yet: a start is waiting on its permission request when the
    # user picks another source. That pick supersedes the pending start, so it
    # has to start the new source itself instead of reading "not sharing".
    # It stays "starting" throughout (no pause), so a toggle right after the
    # pick still cancels, as it would have cancelled the original start.
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)
    _install_share_session(page)

    result = page.evaluate(
        """async (then) => {
            const share = window.__share;
            await window.selectScreenSource('window:2', 'Editor', 'Editor', null);
            share.holds.add('window:2');
            share.holds.add('window:7');
            const start = window.startScreenSharing();
            // What a caller like the voice auto-share reads once its start returns.
            const startResult = start.then(() => share.state().active);
            await share.waitFor(() => share.pending.length > 0);
            const pick = window.selectScreenSource('window:7', 'Terminal', 'Terminal', null);
            await new Promise((resolve) => setTimeout(resolve, 20));
            const pendingAfterPick = window.isScreenSharingStartPending();
            if (then === 'toggle') {
                // Bounded: a toggle misread as "start" would wait on a held capture.
                await Promise.race([
                    window.switchScreenSharing(),
                    new Promise((resolve) => setTimeout(resolve, 1000)),
                ]);
            }
            share.releaseAll();
            await start;
            const pickSettled = await Promise.race([
                pick.then(() => true),
                new Promise((resolve) => setTimeout(() => resolve(false), 2000)),
            ]);
            await new Promise((resolve) => setTimeout(resolve, 50));
            return {
                pendingAfterPick,
                pickSettled,
                activeWhenStartReturned: await startResult,
                calls: share.calls,
                ...share.state(),
            };
        }""",
        then,
    )

    sharing = then == "wait"
    assert result == {
        "pendingAfterPick": True,
        "pickSettled": True,
        "activeWhenStartReturned": sharing,
        "calls": ["window:2", "window:7"],
        "active": sharing,
        "stopEnabled": sharing,
    }


@pytest.mark.frontend
def test_choose_again_stays_usable_while_portal_restart_is_stuck(page: Page) -> None:
    # The restart after a portal pick hangs on a capture that never settles.
    # "Choose again" must stay usable: a newer pick supersedes that restart.
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)
    _install_share_session(page)

    result = page.evaluate(
        """async () => {
            const share = window.__share;
            const popup = document.getElementById('live2d-popup-screen');
            window.__metadataSources = [{ id: 'window:2', name: 'Editor', display_id: '' }];
            await window.renderFloatingScreenSourceList(popup);
            await window.startScreenSharing();
            share.holds.add('window:5');

            window.__metadataSources = [{ id: 'window:5', name: 'Browser', display_id: '' }];
            await window.renderFloatingScreenSourceList(popup);
            const chooseAgain = popup.querySelector('[data-neko-screen-source-deferred-load]');
            await share.waitFor(() => share.pending.length > 0);
            return { calls: share.calls, disabledWhileStuck: chooseAgain.disabled };
        }"""
    )

    assert result == {"calls": ["window:2", "window:5"], "disabledWhileStuck": False}


@pytest.mark.frontend
@pytest.mark.parametrize(
    "gesture",
    [
        "stop",
        "toggle",
        "teardown",
        "session_end",
        "session_flag",
        "sender_pause",
        "external_start_rejected",
        "external_start_rejected_late",
    ],
)
def test_gestures_during_source_switch_pause(page: Page, gesture: str) -> None:
    # The controls keep showing "sharing" through a source switch's pause.
    # stop / toggle: both read as "stop" and must stay stopped.
    # teardown: window.teardownScreenSharing (backend error, goodbye).
    # session_end: stopRecording tears down while isRecording is still on; the
    #   screen button must not be re-enabled nor proactive vision re-armed.
    # session_flag: the session ended (isRecording off) with nothing else
    #   telling the restart; it must not start or complain about the mic.
    # sender_pause: switching microphones only pauses the frame sender; the
    #   restart must still bring sharing back on the new source.
    # external_start_rejected: a programmatic start supersedes the restart;
    #   when the user denies it, the restart must not ask again.
    # external_start_rejected_late: the denial only comes after the restart
    #   has already stepped aside; the controls must still stop showing
    #   "sharing".
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)
    _install_share_session(page)

    result = page.evaluate(
        """async (gesture) => {
            const share = window.__share;
            await window.selectScreenSource('window:2', 'Editor', 'Editor', null);
            await window.startScreenSharing();
            if (gesture === 'external_start_rejected') share.rejects.add('window:5');
            if (gesture === 'external_start_rejected_late') share.holds.add('window:5');
            let proactiveResumes = 0;
            window.appState.proactiveVisionEnabled = true;
            window.startProactiveVisionDuringSpeech = () => { proactiveResumes += 1; };
            const screenDisabledBefore = document.getElementById('screenButton').disabled;

            const pick = window.selectScreenSource('window:5', 'Browser', 'Browser', null);
            await new Promise((resolve) => setTimeout(resolve, 150));
            const duringPause = {
                ...share.state(),
                pending: window.isScreenSharingStartPending(),
            };
            if (gesture === 'stop') {
                await window.stopScreenSharing();
            } else if (gesture === 'toggle') {
                await window.switchScreenSharing();
            } else if (gesture === 'teardown') {
                window.teardownScreenSharing();
            } else if (gesture === 'session_end') {
                // stopRecording order: tear down first, clear isRecording after.
                window.teardownScreenSharing();
                window.appState.isRecording = false;
            } else if (gesture === 'session_flag') {
                window.appState.isRecording = false;
            } else if (gesture === 'sender_pause') {
                window.stopScreening();
            } else if (gesture === 'external_start_rejected') {
                await window.startScreenSharing();
            } else if (gesture === 'external_start_rejected_late') {
                const start = window.startScreenSharing();
                await share.waitFor(() => share.pending.length > 0);
                await pick;
                await new Promise((resolve) => setTimeout(resolve, 50));
                share.rejectAll();
                await start;
            }
            await pick;
            await new Promise((resolve) => setTimeout(resolve, 50));
            return {
                duringPause,
                calls: share.calls,
                selected: window.getSelectedScreenSourceId(),
                active: share.state().active,
                micToasts: share.toasts.filter(
                    (m) => m === 'app.micRequired' || m === 'app.micNotOpen'
                ).length,
                screenDisabledBefore,
                screenDisabledAfter: document.getElementById('screenButton').disabled,
                proactiveResumes,
            };
        }""",
        gesture,
    )

    screen_disabled_after = result.pop("screenDisabledAfter")
    screen_disabled_before = result.pop("screenDisabledBefore")
    proactive_resumes = result.pop("proactiveResumes")
    if gesture == "session_end":
        # The session's own teardown owns the buttons; ours must not re-enable
        # the screen button.
        assert screen_disabled_after is screen_disabled_before
    # Proactive vision is re-armed once when a share really stops while the
    # session goes on, never twice (stop and the waking restart), and not at
    # all on a teardown or when sharing resumes.
    assert proactive_resumes == (
        1 if gesture in ("stop", "toggle", "external_start_rejected", "external_start_rejected_late")
        else 0
    )
    resumed = gesture == "sender_pause"
    assert result == {
        "duringPause": {"active": True, "stopEnabled": True, "pending": False},
        "calls": (
            ["window:2", "window:5"] if gesture in (
                "sender_pause", "external_start_rejected", "external_start_rejected_late"
            )
            else ["window:2"]
        ),
        "selected": "window:5",
        "active": resumed,
        "micToasts": 0,
    }


@pytest.mark.frontend
@pytest.mark.parametrize("gesture", ["teardown", "toggle", "stop"])
def test_gestures_while_source_switch_restart_awaits_capture(
    page: Page, gesture: str,
) -> None:
    # After the pause the restart waits on the new source's capture (e.g. an
    # open portal dialog). The controls still show "sharing", so toggling
    # stops; a teardown (session end, backend error) cancels that start. When
    # the capture finally returns, sharing must not come back.
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)
    _install_share_session(page)

    result = page.evaluate(
        """async (gesture) => {
            const share = window.__share;
            await window.selectScreenSource('window:2', 'Editor', 'Editor', null);
            await window.startScreenSharing();
            share.holds.add('window:5');

            const pick = window.selectScreenSource('window:5', 'Browser', 'Browser', null);
            await share.waitFor(() => share.pending.length > 0);
            const whileWaiting = { ...share.state(), pending: window.isScreenSharingStartPending() };
            if (gesture === 'teardown') {
                window.teardownScreenSharing();
                window.appState.isRecording = false;
            } else if (gesture === 'toggle') {
                await window.switchScreenSharing();
            } else {
                await window.stopScreenSharing();
            }
            const pickSettled = await Promise.race([
                pick.then(() => true),
                new Promise((resolve) => setTimeout(() => resolve(false), 2000)),
            ]);
            share.releaseAll();
            await new Promise((resolve) => setTimeout(resolve, 100));
            return {
                whileWaiting,
                pickSettled,
                calls: share.calls,
                ...share.state(),
                micToasts: share.toasts.filter(
                    (m) => m === 'app.micRequired' || m === 'app.micNotOpen'
                ).length,
            };
        }""",
        gesture,
    )

    if gesture == "teardown":
        # The session's own teardown owns the Stop button once isRecording is off.
        del result["stopEnabled"]
    expected = {
        "whileWaiting": {"active": True, "stopEnabled": True, "pending": True},
        "pickSettled": True,
        "calls": ["window:2", "window:5"],
        "active": False,
        "stopEnabled": False,
        "micToasts": 0,
    }
    if gesture == "teardown":
        expected.pop("stopEnabled")
    assert result == expected


@pytest.mark.frontend
def test_cancelled_native_start_does_not_pick_a_default_screen(page: Page) -> None:
    # A native-frame shell with nothing selected looks up its first monitor.
    # When that start is cancelled meanwhile, the late lookup must not write
    # a selection the user never made.
    _install_screen_source_harness(page)
    _install_share_session(page)

    result = page.evaluate(
        """async () => {
            const provider = window.__desktopProvider;
            provider.nativeFrameCapture = true;
            provider.captureSourceAsDataUrl = () => new Promise(() => {});
            let releaseSources;
            provider.getSources = () => new Promise((resolve) => { releaseSources = resolve; });
            const start = window.startScreenSharing();
            await window.__share.waitFor(() => typeof releaseSources === 'function');
            await window.stopScreenSharing();
            await start;
            releaseSources([{ id: 'screen:1', name: 'Entire Screen', display_id: '1' }]);
            await new Promise((resolve) => setTimeout(resolve, 50));
            return {
                selected: window.getSelectedScreenSourceId(),
                stored: window.__storedValues.get('selectedScreenSourceId') ?? null,
            };
        }"""
    )

    assert result == {"selected": None, "stored": None}


@pytest.mark.frontend
def test_cancelled_start_does_not_act_on_late_source_validation(page: Page) -> None:
    # Before capturing, a start checks that the selected window still exists.
    # When that start is cancelled meanwhile, the late answer (the window is
    # gone) must not clear or replace the user's selection.
    _install_screen_source_harness(
        page, initial_storage={"selectedScreenSourceId": "window:old"}
    )
    _install_share_session(page)

    result = page.evaluate(
        """async () => {
            let releaseSources;
            window.__desktopProvider.getSources = () => new Promise((resolve) => {
                releaseSources = resolve;
            });
            const start = window.startScreenSharing();
            await window.__share.waitFor(() => typeof releaseSources === 'function');
            await window.stopScreenSharing();
            await start;
            releaseSources([{ id: 'screen:1', name: 'Entire Screen', display_id: '1' }]);
            await new Promise((resolve) => setTimeout(resolve, 50));
            return {
                selected: window.getSelectedScreenSourceId(),
                stored: window.__storedValues.get('selectedScreenSourceId') ?? null,
                calls: window.__share.calls,
            };
        }"""
    )

    assert result == {"selected": "window:old", "stored": "window:old", "calls": []}


@pytest.mark.frontend
def test_privacy_releases_a_reused_stream_when_the_start_does_not_happen(
    page: Page,
) -> None:
    # Privacy mode leaves a manual start in flight alone, including the
    # proactive-vision stream it reuses. When that start is torn down before
    # it shares, nothing uses the stream any more: release it right away.
    _install_screen_source_harness(page)
    _install_share_session(page)

    result = page.evaluate(
        """async () => {
            const stream = document.createElement('canvas').captureStream(1);
            window.appState.screenCaptureStream = stream;
            window.appState.proactiveVisionEnabled = false;
            let releaseAudio;
            window.ensureAudioPlayerContext = () => new Promise((resolve) => {
                releaseAudio = resolve;
            });
            const start = window.startScreenSharing();
            await window.__share.waitFor(() => typeof releaseAudio === 'function');
            window.teardownScreenSharing();
            await start;
            releaseAudio();
            await new Promise((resolve) => setTimeout(resolve, 50));
            return {
                cached: window.appState.screenCaptureStream === stream,
                trackState: stream.getVideoTracks()[0].readyState,
            };
        }"""
    )

    assert result == {"cached": False, "trackState": "ended"}


@pytest.mark.frontend
def test_cancelled_mobile_camera_start_stays_quiet(page: Page) -> None:
    # A cancelled camera start (mobile) must not report its late failure.
    _install_screen_source_harness(page, mobile=True)
    _install_share_session(page)

    result = page.evaluate(
        """async () => {
            const share = window.__share;
            const rejects = [];
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    getUserMedia() {
                        share.calls.push('camera');
                        return new Promise((_, reject) => { rejects.push(reject); });
                    },
                },
            });
            const start = window.startScreenSharing();
            await share.waitFor(() => rejects.length > 0);
            await window.stopScreenSharing();
            await start;
            rejects.splice(0).forEach((reject) => reject(new Error('camera busy')));
            await new Promise((resolve) => setTimeout(resolve, 50));
            return {
                cameraAttempts: share.calls.length,
                errorToasts: share.toasts.filter((m) => m.includes('camera busy')).length,
            };
        }"""
    )

    # The first camera failed after the cancel: no other camera is tried and
    # nothing is reported.
    assert result == {"cameraAttempts": 1, "errorToasts": 0}


def _install_native_session(page: Page) -> None:
    # A native-frame shell: each first frame of the ids in __native.holds
    # waits until released.
    _install_share_session(page)
    page.evaluate(
        """() => {
            const native = { calls: [], holds: new Set(), pending: [], sent: 0 };
            native.releaseAll = () => native.pending.splice(0).forEach((release) => release());
            window.__native = native;
            const provider = window.__desktopProvider;
            provider.nativeFrameCapture = true;
            provider.getSources = async () => [
                { id: 'window:2', name: 'Editor', display_id: '' },
                { id: 'window:7', name: 'Terminal', display_id: '' },
            ];
            provider.captureSourceAsDataUrl = (sourceId) => {
                native.calls.push(sourceId);
                const frame = { success: true, dataUrl: 'data:image/jpeg;base64,AA==' };
                if (native.holds.has(sourceId)) {
                    native.holds.delete(sourceId);
                    return new Promise((resolve) => {
                        native.pending.push(() => resolve(frame));
                    });
                }
                return Promise.resolve(frame);
            };
            window.appState.socket = {
                readyState: WebSocket.OPEN,
                // Frames only: a manual pick also sends the invalidate notice.
                send(data) {
                    if (JSON.parse(data).action !== 'proactive_vision_invalidate') native.sent += 1;
                },
            };
        }"""
    )


@pytest.mark.frontend
@pytest.mark.parametrize("then", ["wait", "toggle", "stale_frame"])
def test_native_pick_while_first_frame_pending_restarts_without_pause(
    page: Page, then: str,
) -> None:
    # A native start that is still waiting for its first frame has already
    # claimed its source but is not sharing yet. Picking another source is a
    # pick during a pending start: it stays "starting" (a toggle cancels) and
    # otherwise ends up sharing the new source.
    # stale_frame: the old source's first frame lands right after the pick,
    #   before the replacement reaches native streaming; it must not be sent.
    _install_screen_source_harness(page)
    _install_native_session(page)

    result = page.evaluate(
        """async (then) => {
            const share = window.__share;
            const native = window.__native;
            await window.selectScreenSource('window:2', 'Editor', 'Editor', null);
            native.holds.add('window:2');
            native.holds.add('window:7');
            const start = window.startScreenSharing();
            await share.waitFor(() => native.pending.length > 0);
            const pick = window.selectScreenSource('window:7', 'Terminal', 'Terminal', null);
            let staleSent = 0;
            if (then === 'stale_frame') {
                native.releaseAll();  // only the old source's frame is pending yet
                await share.waitFor(() => native.calls.includes('window:7'), 1000);
                await new Promise((resolve) => setTimeout(resolve, 20));
                staleSent = native.sent;
            }
            await new Promise((resolve) => setTimeout(resolve, 20));
            const pendingAfterPick = window.isScreenSharingStartPending();
            if (then === 'toggle') {
                await Promise.race([
                    window.switchScreenSharing(),
                    new Promise((resolve) => setTimeout(resolve, 1000)),
                ]);
            }
            await share.waitFor(() => native.pending.length > 0 || then === 'toggle', 1000);
            native.releaseAll();
            await start;
            await Promise.race([pick, new Promise((resolve) => setTimeout(resolve, 2000))]);
            await new Promise((resolve) => setTimeout(resolve, 50));
            const state = {
                pendingAfterPick,
                staleSent,
                firstCalls: native.calls.slice(0, 2),
                ...share.state(),
            };
            await window.stopScreenSharing(true);
            return state;
        }""",
        then,
    )

    sharing = then != "toggle"
    assert result == {
        "pendingAfterPick": True,
        "staleSent": 0,
        # The replacement asks for the new source's first frame right away.
        "firstCalls": ["window:2", "window:7"],
        "active": sharing,
        "stopEnabled": sharing,
    }


@pytest.mark.frontend
def test_native_first_frame_survives_a_microphone_switch_pause(page: Page) -> None:
    # Switching microphones only pauses the frame sender (window.stopScreening)
    # and restores sharing only if a sender was running. A native start still
    # waiting for its first frame must survive that pause and start sharing.
    _install_screen_source_harness(page)
    _install_native_session(page)

    result = page.evaluate(
        """async () => {
            const share = window.__share;
            const native = window.__native;
            await window.selectScreenSource('window:2', 'Editor', 'Editor', null);
            native.holds.add('window:2');
            const start = window.startScreenSharing();
            await share.waitFor(() => native.pending.length > 0);
            window.stopScreening();
            native.releaseAll();
            await start;
            await share.waitFor(() => share.state().stopEnabled, 2000);
            const state = share.state();
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {"active": True, "stopEnabled": True}


@pytest.mark.frontend
def test_portal_result_with_reused_id_releases_cached_stream(page: Page) -> None:
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=True,
        initial_storage={"selectedScreenSourceId": "window:2"},
    )

    result = page.evaluate(
        """async () => {
            window.__metadataSources = window.__metadataSources.slice(1);
            window.__stoppedTracks = 0;
            window.appState.screenCaptureStream = {
                getTracks: () => [{ stop() { window.__stoppedTracks += 1; } }],
            };
            await window.renderFloatingScreenSourceList(
                document.getElementById('live2d-popup-screen')
            );
            await new Promise((resolve) => setTimeout(resolve, 0));
            return {
                stoppedTracks: window.__stoppedTracks,
                cachedStream: window.appState.screenCaptureStream,
                selected: window.getSelectedScreenSourceId(),
            };
        }"""
    )

    # The same snapshot id may now name another window, so the stream that was
    # captured for the previous choice must not be reused.
    assert result == {
        "stoppedTracks": 1,
        "cachedStream": None,
        "selected": "window:2",
    }


@pytest.mark.frontend
@pytest.mark.parametrize("retry_on_failure", [True, False])
def test_direct_enumeration_failure_offers_retry_when_requested(
    page: Page, retry_on_failure: bool,
) -> None:
    # Keyboard activation opens the panel without a preceding hover, so the
    # first enumeration is not deferred.
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)

    result = page.evaluate(
        """async (retryOnFailure) => {
            const popup = document.getElementById('live2d-popup-screen');
            const provider = window.__desktopProvider;
            const originalGetSources = provider.getSources.bind(provider);
            let failNext = true;
            provider.getSources = (options) => {
                if (failNext) {
                    failNext = false;
                    return Promise.reject(new Error('portal cancelled'));
                }
                return originalGetSources(options);
            };
            const rendered = await window.renderFloatingScreenSourceList(popup, {
                retryOnFailure,
            });
            const load = popup.querySelector('[data-neko-screen-source-deferred-load]');
            if (!load) return { rendered, retryButton: false };
            load.click();
            for (let i = 0; i < 20 && !popup.querySelector('.screen-source-option'); i += 1) {
                await new Promise((resolve) => setTimeout(resolve, 0));
            }
            return {
                rendered,
                retryButton: true,
                options: popup.querySelectorAll('.screen-source-option').length,
            };
        }""",
        retry_on_failure,
    )

    if retry_on_failure:
        assert result == {"rendered": False, "retryButton": True, "options": 2}
    else:
        assert result == {"rendered": False, "retryButton": False}


@pytest.mark.frontend
@pytest.mark.parametrize("prompting", [True, False])
def test_cancelled_portal_keeps_current_source_and_offers_retry(
    page: Page, prompting: bool,
) -> None:
    # Cancelling the system dialog makes the portal return an empty list. The
    # selection is unchanged, so the panel must not look like it vanished.
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=prompting,
        initial_storage={
            "selectedScreenSourceId": "window:2",
            "selectedScreenSourceLabel": '{"id":"window:2"}',
        },
    )

    result = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            window.__desktopProvider.getSources = async () => [];
            const rendered = await window.renderFloatingScreenSourceList(popup, {
                retryOnFailure: true,
            });
            const summary = popup.querySelector('.screen-source-current');
            return {
                rendered,
                noSourcesShown: popup.textContent.includes('app.screenSource.noSources'),
                summary: summary && !summary.hidden ? summary.textContent : null,
                retryButtons: popup.querySelectorAll(
                    '[data-neko-screen-source-deferred-load]'
                ).length,
                selected: window.getSelectedScreenSourceId(),
            };
        }"""
    )

    assert result == {
        "rendered": False,
        # Only a provider that does not prompt can really have no sources.
        "noSourcesShown": not prompting,
        "summary": "app.screenSource.current",
        "retryButtons": 1,
        "selected": "window:2",
    }


@pytest.mark.frontend
def test_portal_pick_does_not_blank_the_current_label_before_adopting(
    page: Page,
) -> None:
    # The portal result omits the current source by design; that must not be
    # read as "the current source disappeared" before the new one is adopted.
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)

    result = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            await window.renderFloatingScreenSourceList(popup);
            document.querySelector(
                '.screen-source-option[data-source-id="window:2"]'
            ).click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            const labels = [];
            window.addEventListener('neko:screen-source-changed', (event) => {
                labels.push(event.detail.sourceLabel);
            });
            window.__metadataSources = [
                { id: 'window:9', name: 'Browser', display_id: '' },
            ];
            await window.renderFloatingScreenSourceList(popup);
            await new Promise((resolve) => setTimeout(resolve, 0));
            return { labels, selected: window.getSelectedScreenSourceId() };
        }"""
    )

    assert result["selected"] == "window:9"
    assert "app.screenSource.genericWindow" not in result["labels"]
    assert result["labels"][-1] == "Browser"


@pytest.mark.frontend
def test_deferred_load_button_returns_after_failed_enumeration(page: Page) -> None:
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)

    result = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            const provider = window.__desktopProvider;
            const originalGetSources = provider.getSources.bind(provider);
            let failNext = true;
            provider.getSources = (options) => {
                if (failNext) {
                    failNext = false;
                    window.__captureCalls.push(options);
                    return Promise.reject(new Error('portal cancelled'));
                }
                return originalGetSources(options);
            };
            const renders = [];
            await window.renderFloatingScreenSourceList(popup, {
                deferEnumeration: true,
                onDeferredRender: (value) => renders.push(value),
            });
            async function clickLoad() {
                const before = renders.length;
                popup.querySelector('[data-neko-screen-source-deferred-load]').click();
                for (let i = 0; i < 20 && renders.length === before; i += 1) {
                    await new Promise((resolve) => setTimeout(resolve, 0));
                }
            }
            await clickLoad();
            const afterFailure = {
                text: popup.textContent,
                loadButtons: popup.querySelectorAll(
                    '[data-neko-screen-source-deferred-load]'
                ).length,
            };
            await clickLoad();
            return {
                afterFailure,
                renders,
                calls: window.__captureCalls.length,
                options: popup.querySelectorAll('.screen-source-option').length,
                loadButtons: popup.querySelectorAll(
                    '[data-neko-screen-source-deferred-load]'
                ).length,
            };
        }"""
    )

    assert result == {
        "afterFailure": {
            "text": "app.screenSource.loadFailedapp.screenSource.clickToChoose",
            "loadButtons": 1,
        },
        "renders": [False, True],
        "calls": 2,
        "options": 2,
        "loadButtons": 1,
    }


@pytest.mark.frontend
@pytest.mark.parametrize(("prompting", "choose_again"), [(True, True), (False, False)])
def test_listed_sources_keep_a_choose_again_button_for_prompting_providers(
    page: Page, prompting: bool, choose_again: bool,
) -> None:
    _install_screen_source_harness(page, source_enumeration_may_prompt=prompting)

    result = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            const renders = [];
            await window.renderFloatingScreenSourceList(popup, {
                onDeferredRender: (value) => renders.push(value),
            });
            const buttons = () => Array.from(
                popup.querySelectorAll('[data-neko-screen-source-deferred-load]')
            );
            const before = {
                texts: buttons().map((button) => button.textContent),
                calls: window.__captureCalls.length,
            };
            if (!buttons().length) return { before };
            buttons()[0].click();
            for (let i = 0; i < 20 && !renders.length; i += 1) {
                await new Promise((resolve) => setTimeout(resolve, 0));
            }
            return {
                before,
                renders,
                callsAfterClick: window.__captureCalls.length,
                options: popup.querySelectorAll('.screen-source-option').length,
                buttonsAfterClick: buttons().length,
            };
        }"""
    )

    if choose_again:
        assert result == {
            "before": {"texts": ["app.screenSource.chooseAgain"], "calls": 1},
            "renders": [True],
            "callsAfterClick": 2,
            "options": 2,
            "buttonsAfterClick": 1,
        }
    else:
        # Windows/macOS list everything and fetch thumbnails; no extra button.
        assert result["before"]["texts"] == []


@pytest.mark.frontend
def test_deferred_panel_shows_the_current_source_above_the_button(page: Page) -> None:
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)

    result = page.evaluate(
        """async () => {
            const previousT = window.t;
            window.t = (key, options = {}) => (
                key === 'app.screenSource.current'
                    ? `Current: ${options.source}`
                    : previousT(key, options)
            );
            const popup = document.getElementById('live2d-popup-screen');
            const snapshot = () => Array.from(popup.children).map((node) => ({
                cls: node.className,
                text: node.textContent,
                title: node.title || '',
                hidden: node.hidden,
            }));
            function syncFromOtherWindow(key, value) {
                if (value === null) window.__storedValues.delete(key);
                else window.__storedValues.set(key, value);
                window.dispatchEvent(new StorageEvent('storage', { key, newValue: value }));
                return snapshot()[0];
            }
            await window.renderFloatingScreenSourceList(popup, { deferEnumeration: true });
            const nothingSelected = snapshot();
            await window.renderFloatingScreenSourceList(popup);
            document.querySelector('.screen-source-option[data-source-id="screen:1"]').click();
            await new Promise((resolve) => setTimeout(resolve, 0));
            await window.renderFloatingScreenSourceList(popup, { deferEnumeration: true });
            const selected = snapshot();
            // The panel stays open while another window changes the selection.
            syncFromOtherWindow(
                'selectedScreenSourceLabel',
                JSON.stringify({ id: 'window:2', name: 'Editor' })
            );
            const otherWindowPicked = syncFromOtherWindow('selectedScreenSourceId', 'window:2');
            const otherWindowCleared = syncFromOtherWindow('selectedScreenSourceId', null);
            return { nothingSelected, selected, otherWindowPicked, otherWindowCleared };
        }"""
    )

    load_button = {
        "cls": "nk-btn nk-btn--secondary nk-btn--block screen-source-deferred-load",
        "text": "app.screenSource.clickToChoose",
        "title": "",
        "hidden": False,
    }
    empty_summary = {"cls": "screen-source-current", "text": "", "title": "", "hidden": True}
    assert result == {
        "nothingSelected": [empty_summary, load_button],
        "selected": [
            {
                "cls": "screen-source-current",
                "text": "Current: Screen 1",
                "title": "Screen 1",
                "hidden": False,
            },
            load_button,
        ],
        "otherWindowPicked": {
            "cls": "screen-source-current",
            "text": "Current: Editor",
            "title": "Editor",
            "hidden": False,
        },
        "otherWindowCleared": empty_summary,
    }


@pytest.mark.frontend
def test_reopening_deferred_panel_adds_no_window_listeners(page: Page) -> None:
    _install_screen_source_harness(page, source_enumeration_may_prompt=True)

    result = page.evaluate(
        """async () => {
            const popup = document.getElementById('live2d-popup-screen');
            const added = [];
            const originalAdd = window.addEventListener;
            window.addEventListener = function (type, ...rest) {
                added.push(type);
                return originalAdd.call(this, type, ...rest);
            };
            try {
                // Hover in and out of the row repeatedly without changing the source.
                for (let i = 0; i < 5; i += 1) {
                    await window.renderFloatingScreenSourceList(popup, { deferEnumeration: true });
                    popup.innerHTML = '';
                }
            } finally {
                window.addEventListener = originalAdd;
            }
            return added;
        }"""
    )

    assert result == []


@pytest.mark.frontend
def test_remembered_title_reconciles_reused_id_before_stream_capture(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:stale",
        },
    )

    result = page.evaluate(
        """async () => {
            window.__metadataSources = [
                { id: 'screen:1', name: 'Entire Screen', display_id: '1' },
                { id: 'window:stale', name: 'Unrelated Browser', display_id: '' },
                { id: 'window:new', name: 'Editor', display_id: '' },
            ];
            window.__desktopProvider.getSources = async () => window.__metadataSources;
            const capturedSourceIds = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const stream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        capturedSourceIds.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        return stream;
                    },
                },
            });

            const acquired = await window.appScreen.acquireOrReuseCachedStream({
                allowPrompt: false,
            });
            const state = {
                capturedSourceIds,
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId'),
                returnedExpectedStream: acquired === stream,
            };
            track.stop();
            window.appState.screenCaptureStream = null;
            return state;
        }"""
    )

    assert result == {
        "capturedSourceIds": ["window:new"],
        "selectedId": "window:new",
        "storedId": "window:new",
        "returnedExpectedStream": True,
    }


@pytest.mark.frontend
def test_missing_remembered_window_does_not_fall_back_to_entire_screen(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:stale",
        },
    )

    result = page.evaluate(
        """async () => {
            window.__metadataSources = [
                { id: 'screen:1', name: 'Entire Screen', display_id: '1' },
                { id: 'window:other', name: 'Unrelated Browser', display_id: '' },
            ];
            window.__desktopProvider.getSources = async () => window.__metadataSources;
            const capturedSourceIds = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const stream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        capturedSourceIds.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        return stream;
                    },
                },
            });

            const acquired = await window.appScreen.acquireOrReuseCachedStream({
                allowPrompt: false,
            });
            const state = {
                capturedSourceIds,
                selectedId: window.appState.selectedScreenSourceId,
                hasStoredId: window.__storedValues.has('selectedScreenSourceId'),
                rememberedTitle: window.__storedValues.get(
                    'selectedScreenWindowTitle'
                ),
                returnedNull: acquired === null,
            };
            if (acquired) acquired.getTracks().forEach((item) => item.stop());
            window.appState.screenCaptureStream = null;
            return state;
        }"""
    )

    assert result == {
        "capturedSourceIds": [],
        "selectedId": None,
        "hasStoredId": False,
        "rememberedTitle": "Editor",
        "returnedNull": True,
    }


@pytest.mark.frontend
def test_screenshot_preflight_remaps_reused_source_id_by_remembered_title(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:reused",
        },
    )

    result = page.evaluate(
        """async () => {
            window.__desktopProvider.getSources = async () => [
                { id: 'window:reused', name: 'Unrelated Browser', display_id: '' },
                { id: 'window:correct', name: 'Editor', display_id: '' },
            ];
            const prepared = await window.appScreen.prepareRememberedWindowCapture();
            return {
                required: prepared.required,
                allowed: prepared.allowed,
                sourceId: prepared.sourceId,
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId') ?? null,
            };
        }"""
    )

    assert result == {
        "required": True,
        "allowed": True,
        "sourceId": "window:correct",
        "selectedId": "window:correct",
        "storedId": "window:correct",
    }


@pytest.mark.frontend
def test_screenshot_preflight_blocks_missing_remembered_title(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:reused",
        },
    )

    result = page.evaluate(
        """async () => {
            window.__desktopProvider.getSources = async () => [
                { id: 'screen:1', name: 'Entire Screen', display_id: '1' },
                { id: 'window:reused', name: 'Unrelated Browser', display_id: '' },
            ];
            const prepared = await window.appScreen.prepareRememberedWindowCapture();
            return {
                required: prepared.required,
                allowed: prepared.allowed,
                sourceId: prepared.sourceId,
                selectedId: window.appState.selectedScreenSourceId,
                hasStoredId: window.__storedValues.has('selectedScreenSourceId'),
            };
        }"""
    )

    assert result == {
        "required": True,
        "allowed": False,
        "sourceId": None,
        "selectedId": None,
        "hasStoredId": False,
    }


@pytest.mark.frontend
def test_screenshot_preflight_keeps_selected_window_bounded_when_title_store_fails(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenSourceId": "window:2",
        },
    )

    result = page.evaluate(
        """async () => {
            const originalSetItem = window.localStorage.setItem.bind(window.localStorage);
            window.localStorage.setItem = (key, value) => {
                if (key === 'selectedScreenWindowTitle') {
                    throw new Error('simulated title storage failure');
                }
                originalSetItem(key, value);
            };
            await window.selectScreenSource('window:2', 'Editor', 'Editor');
            window.__desktopProvider.getSources = async () => [
                { id: 'screen:1', name: 'Entire Screen', display_id: '1' },
                { id: 'window:2', name: 'Editor', display_id: '' },
            ];
            const prepared = await window.appScreen.prepareRememberedWindowCapture();
            return {
                required: prepared.required,
                allowed: prepared.allowed,
                status: prepared.status ?? null,
                sourceId: prepared.sourceId,
                rememberedTitle:
                    window.__storedValues.get('selectedScreenWindowTitle') ?? null,
            };
        }"""
    )

    assert result == {
        "required": True,
        "allowed": True,
        "status": "adopted-current-window",
        "sourceId": "window:2",
        "rememberedTitle": None,
    }


@pytest.mark.frontend
def test_restored_window_id_without_trusted_title_is_not_adopted(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenSourceId": "window:reused",
        },
    )

    result = page.evaluate(
        """async () => {
            window.__desktopProvider.getSources = async () => [
                { id: 'window:reused', name: 'Unrelated Browser', display_id: '' },
            ];
            const captureCalls = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const unrelatedStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        captureCalls.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        return unrelatedStream;
                    },
                },
            });

            const prepared = await window.appScreen.prepareRememberedWindowCapture();
            let acquired = null;
            if (prepared.allowed) {
                acquired = await window.appScreen.acquireOrReuseCachedStream({
                    allowPrompt: false,
                });
            }
            const state = {
                required: prepared.required,
                allowed: prepared.allowed,
                status: prepared.status ?? null,
                captureCalls,
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId') ?? null,
                rememberedTitle:
                    window.__storedValues.get('selectedScreenWindowTitle') ?? null,
                unrelatedStreamInstalled:
                    window.appState.screenCaptureStream === unrelatedStream,
                trackStoppedBeforeCleanup: track.stopped,
            };
            if (acquired) acquired.getTracks().forEach((item) => item.stop());
            window.appState.screenCaptureStream = null;
            return state;
        }"""
    )

    assert result == {
        "required": True,
        "allowed": False,
        "status": "untrusted-restored-window",
        "captureCalls": [],
        "selectedId": None,
        "storedId": None,
        "rememberedTitle": None,
        "unrelatedStreamInstalled": False,
        "trackStoppedBeforeCleanup": False,
    }


@pytest.mark.frontend
def test_screenshot_preflight_bounds_a_stalled_source_enumeration(page: Page) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:2",
        },
    )

    result = page.evaluate(
        """async () => {
            window.__desktopProvider.getSources = () => new Promise(() => {});
            return Promise.race([
                window.appScreen.prepareRememberedWindowCapture().then((prepared) => ({
                    hung: false,
                    required: prepared.required,
                    allowed: prepared.allowed,
                })),
                new Promise((resolve) => setTimeout(() => resolve({ hung: true }), 3500)),
            ]);
        }"""
    )

    assert result == {
        "hung": False,
        "required": True,
        "allowed": False,
    }


@pytest.mark.frontend
def test_late_stream_for_old_selection_is_discarded_after_source_change(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )

    result = page.evaluate(
        """async () => {
            window.__metadataSources = [
                { id: 'window:old', name: 'Editor', display_id: '' },
                { id: 'window:new', name: 'Browser', display_id: '' },
            ];
            window.__desktopProvider.getSources = async () => window.__metadataSources;
            let resolveGetUserMedia;
            let getUserMediaStarted = false;
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const oldStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    getUserMedia() {
                        getUserMediaStarted = true;
                        return new Promise((resolve) => {
                            resolveGetUserMedia = resolve;
                        });
                    },
                },
            });

            const acquisition = window.appScreen.acquireOrReuseCachedStream({
                allowPrompt: false,
            });
            const getUserMediaDeadline = performance.now() + 5000;
            while (!getUserMediaStarted && performance.now() < getUserMediaDeadline) {
                await new Promise((resolve) => setTimeout(resolve, 0));
            }
            if (!getUserMediaStarted) throw new Error('getUserMedia did not start');
            await window.selectScreenSource('window:new', 'Browser', 'Browser');
            resolveGetUserMedia(oldStream);
            const acquired = await acquisition;
            const state = {
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId'),
                returnedNull: acquired === null,
                oldStreamStopped: track.stopped,
                oldStreamInstalled: window.appState.screenCaptureStream === oldStream,
            };
            if (acquired) acquired.getTracks().forEach((item) => item.stop());
            window.appState.screenCaptureStream = null;
            return state;
        }"""
    )

    assert result == {
        "selectedId": "window:new",
        "storedId": "window:new",
        "returnedNull": True,
        "oldStreamStopped": True,
        "oldStreamInstalled": False,
    }


@pytest.mark.frontend
def test_stale_title_enumeration_does_not_clear_a_newer_selection(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )

    result = page.evaluate(
        """async () => {
            let resolveSources;
            let enumerationStarted = false;
            window.__desktopProvider.getSources = () => {
                enumerationStarted = true;
                return new Promise((resolve) => { resolveSources = resolve; });
            };
            let getUserMediaCalls = 0;
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia() {
                        getUserMediaCalls += 1;
                        throw new Error('stale acquisition must not continue');
                    },
                },
            });

            const acquisition = window.appScreen.acquireOrReuseCachedStream({
                allowPrompt: false,
            });
            const enumerationDeadline = performance.now() + 5000;
            while (!enumerationStarted && performance.now() < enumerationDeadline) {
                await new Promise((resolve) => setTimeout(resolve, 0));
            }
            if (!enumerationStarted) throw new Error('source enumeration did not start');
            await window.selectScreenSource('window:new', 'Browser', 'Browser');
            resolveSources([
                { id: 'window:old', name: 'Editor', display_id: '' },
            ]);
            const acquired = await acquisition;
            return {
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId'),
                rememberedTitle: window.__storedValues.get(
                    'selectedScreenWindowTitle'
                ),
                returnedNull: acquired === null,
                getUserMediaCalls,
            };
        }"""
    )

    assert result == {
        "selectedId": "window:new",
        "storedId": "window:new",
        "rememberedTitle": "Browser",
        "returnedNull": True,
        "getUserMediaCalls": 0,
    }


@pytest.mark.frontend
def test_manual_share_stale_metadata_does_not_clear_a_newer_selection(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )
    page.evaluate(
        """() => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.__manualEnumerationStarted = false;
            window.__manualGetUserMediaCalls = 0;
            window.__desktopProvider.getSources = () => {
                window.__manualEnumerationStarted = true;
                return new Promise((resolve) => { window.__resolveManualSources = resolve; });
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia() {
                        window.__manualGetUserMediaCalls += 1;
                        throw new Error('stale manual start must not continue');
                    },
                },
            });
            window.__manualStartPromise = window.startScreenSharing();
        }"""
    )
    page.wait_for_function("window.__manualEnumerationStarted === true")

    result = page.evaluate(
        """async () => {
            await window.selectScreenSource('window:new', 'Browser', 'Browser');
            window.__resolveManualSources([
                { id: 'window:old', name: 'Editor', display_id: '' },
            ]);
            await window.__manualStartPromise;
            return {
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId') ?? null,
                rememberedTitle: window.__storedValues.get('selectedScreenWindowTitle') ?? null,
                getUserMediaCalls: window.__manualGetUserMediaCalls,
            };
        }"""
    )

    assert result == {
        "selectedId": "window:new",
        "storedId": "window:new",
        "rememberedTitle": "Browser",
        "getUserMediaCalls": 0,
    }


@pytest.mark.frontend
def test_manual_share_discards_late_stream_after_source_change(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )
    page.evaluate(
        """() => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.__desktopProvider.getSources = async () => [
                { id: 'window:old', name: 'Editor', display_id: '' },
                { id: 'window:new', name: 'Browser', display_id: '' },
            ];
            window.__manualGetUserMediaStarted = false;
            window.__manualCaptureCalls = [];
            window.__oldTrack = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            window.__oldStream = {
                active: true,
                getVideoTracks() { return [window.__oldTrack]; },
                getTracks() { return [window.__oldTrack]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    getUserMedia(constraints) {
                        window.__manualCaptureCalls.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        if (window.__manualGetUserMediaStarted) {
                            // The restart for the newly picked source.
                            return Promise.resolve(
                                document.createElement('canvas').captureStream(1)
                            );
                        }
                        window.__manualGetUserMediaStarted = true;
                        return new Promise((resolve) => {
                            window.__resolveManualGetUserMedia = resolve;
                        });
                    },
                },
            });
            window.__manualStartPromise = window.startScreenSharing();
        }"""
    )
    page.wait_for_function("window.__manualGetUserMediaStarted === true")

    result = page.evaluate(
        """async () => {
            // Picking a source while the start is pending supersedes it and
            // restarts on the new source; the old capture arrives late.
            const pick = window.selectScreenSource('window:new', 'Browser', 'Browser');
            window.__resolveManualGetUserMedia(window.__oldStream);
            await window.__manualStartPromise;
            await pick;
            const state = {
                captureCalls: window.__manualCaptureCalls,
                sharing: document.getElementById('screenButton').classList.contains('active'),
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId') ?? null,
                rememberedTitle:
                    window.__storedValues.get('selectedScreenWindowTitle') ?? null,
                oldStreamInstalled:
                    window.appState.screenCaptureStream === window.__oldStream,
                oldTrackStoppedBeforeCleanup: window.__oldTrack.stopped,
            };
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {
        "captureCalls": ["window:old", "window:new"],
        "sharing": True,
        "selectedId": "window:new",
        "storedId": "window:new",
        "rememberedTitle": "Browser",
        "oldStreamInstalled": False,
        "oldTrackStoppedBeforeCleanup": True,
    }


@pytest.mark.frontend
def test_portal_pick_with_reused_id_discards_pending_manual_capture(
    page: Page,
) -> None:
    # "Remember window" is off (the default); the portal hands back a newly
    # chosen window under the id of the capture that is still starting.
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=True,
        initial_storage={"selectedScreenSourceId": "window:old"},
    )
    page.evaluate(
        """() => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.__desktopProvider.getSources = async () => [
                { id: 'window:old', name: 'Browser', display_id: '' },
            ];
            window.__manualGetUserMediaStarted = false;
            window.__oldTrack = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            window.__oldStream = {
                active: true,
                getVideoTracks() { return [window.__oldTrack]; },
                getTracks() { return [window.__oldTrack]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    getUserMedia() {
                        if (window.__manualGetUserMediaStarted) {
                            // The re-pick restarts capture for the newly chosen window.
                            window.__newCaptures = (window.__newCaptures || 0) + 1;
                            return Promise.resolve(
                                document.createElement('canvas').captureStream(1)
                            );
                        }
                        window.__manualGetUserMediaStarted = true;
                        return new Promise((resolve) => {
                            window.__resolveManualGetUserMedia = resolve;
                        });
                    },
                },
            });
            window.__manualStartPromise = window.startScreenSharing();
        }"""
    )
    page.wait_for_function("window.__manualGetUserMediaStarted === true")

    result = page.evaluate(
        """async () => {
            await window.renderFloatingScreenSourceList(
                document.getElementById('live2d-popup-screen')
            );
            window.__resolveManualGetUserMedia(window.__oldStream);
            await window.__manualStartPromise;
            await new Promise((resolve) => setTimeout(resolve, 50));
            const state = {
                newCaptures: window.__newCaptures || 0,
                selectedId: window.appState.selectedScreenSourceId,
                oldStreamInstalled:
                    window.appState.screenCaptureStream === window.__oldStream,
                oldTrackStopped: window.__oldTrack.stopped,
            };
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {
        "newCaptures": 1,
        "selectedId": "window:old",
        "oldStreamInstalled": False,
        "oldTrackStopped": True,
    }


@pytest.mark.frontend
def test_manual_share_rejected_stale_metadata_does_not_capture_old_selection(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )
    page.evaluate(
        """() => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.__manualEnumerationStarted = false;
            window.__manualCaptureCalls = [];
            window.__oldTrack = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            window.__oldStream = {
                active: true,
                getVideoTracks() { return [window.__oldTrack]; },
                getTracks() { return [window.__oldTrack]; },
            };
            window.__desktopProvider.getSources = () => {
                window.__manualEnumerationStarted = true;
                return new Promise((_resolve, reject) => {
                    window.__rejectManualSources = reject;
                });
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        window.__manualCaptureCalls.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        return window.__oldStream;
                    },
                },
            });
            window.__manualStartPromise = window.startScreenSharing();
        }"""
    )
    page.wait_for_function("window.__manualEnumerationStarted === true")

    result = page.evaluate(
        """async () => {
            await window.selectScreenSource('window:new', 'Browser', 'Browser');
            window.__rejectManualSources(new Error('metadata unavailable'));
            await window.__manualStartPromise;
            const state = {
                captureCalls: window.__manualCaptureCalls,
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId') ?? null,
                rememberedTitle: window.__storedValues.get('selectedScreenWindowTitle') ?? null,
                oldStreamInstalled: window.appState.screenCaptureStream === window.__oldStream,
            };
            await window.stopScreenSharing(true);
            state.oldTrackStopped = window.__oldTrack.stopped;
            return state;
        }"""
    )

    assert result == {
        "captureCalls": [],
        "selectedId": "window:new",
        "storedId": "window:new",
        "rememberedTitle": "Browser",
        "oldStreamInstalled": False,
        "oldTrackStopped": False,
    }


@pytest.mark.frontend
def test_manual_share_rejected_remembered_validation_does_not_capture_reused_id(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:stale",
        },
    )

    result = page.evaluate(
        """async () => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.__desktopProvider.getSources = async () => {
                throw new Error('metadata unavailable');
            };
            const captureCalls = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const unrelatedStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        captureCalls.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        return unrelatedStream;
                    },
                },
            });
            await window.startScreenSharing();
            const state = {
                captureCalls,
                selectedId: window.appState.selectedScreenSourceId,
                unrelatedStreamInstalled:
                    window.appState.screenCaptureStream === unrelatedStream,
            };
            await window.stopScreenSharing(true);
            state.trackStopped = track.stopped;
            return state;
        }"""
    )

    assert result == {
        "captureCalls": [],
        "selectedId": "window:stale",
        "unrelatedStreamInstalled": False,
        "trackStopped": False,
    }


@pytest.mark.frontend
def test_adopted_remembered_window_capture_failure_does_not_fallback_to_screen(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenSourceId": "window:old",
        },
    )

    result = page.evaluate(
        """async () => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            const calls = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const screenStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            window.__desktopProvider.getSources = async (options) => {
                if (options.types.length === 1 && options.types[0] === 'screen') {
                    return [{ id: 'screen:1', name: 'Entire Screen', display_id: '1' }];
                }
                return [
                    { id: 'screen:1', name: 'Entire Screen', display_id: '1' },
                    { id: 'window:old', name: 'Editor', display_id: '' },
                ];
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        const sourceId = constraints.video.mandatory.chromeMediaSourceId;
                        calls.push(sourceId);
                        if (sourceId === 'window:old') {
                            throw new Error('window acquisition failed');
                        }
                        return screenStream;
                    },
                    async getDisplayMedia() {
                        calls.push('getDisplayMedia');
                        return screenStream;
                    },
                },
            });
            await window.selectScreenSource('window:old', 'Editor', 'Editor');
            await window.startScreenSharing();
            const state = {
                calls,
                rememberedTitle:
                    window.__storedValues.get('selectedScreenWindowTitle') ?? null,
                screenStreamInstalled: window.appState.screenCaptureStream === screenStream,
            };
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {
        "calls": ["window:old"],
        "rememberedTitle": "Editor",
        "screenStreamInstalled": False,
    }


@pytest.mark.frontend
def test_failed_adopted_title_storage_does_not_widen_capture_to_screen(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenSourceId": "window:old",
        },
    )

    result = page.evaluate(
        """async () => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            const originalSetItem = window.localStorage.setItem.bind(window.localStorage);
            window.localStorage.setItem = (key, value) => {
                if (key === 'selectedScreenWindowTitle') {
                    throw new Error('simulated title storage failure');
                }
                originalSetItem(key, value);
            };
            await window.selectScreenSource('window:old', 'Editor', 'Editor');
            const calls = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const screenStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            window.__desktopProvider.getSources = async (options) => {
                if (options.types.length === 1 && options.types[0] === 'screen') {
                    return [{ id: 'screen:1', name: 'Entire Screen', display_id: '1' }];
                }
                return [
                    { id: 'screen:1', name: 'Entire Screen', display_id: '1' },
                    { id: 'window:old', name: 'Editor', display_id: '' },
                ];
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        const sourceId = constraints.video.mandatory.chromeMediaSourceId;
                        calls.push(sourceId);
                        if (sourceId === 'window:old') {
                            throw new Error('window acquisition failed');
                        }
                        return screenStream;
                    },
                    async getDisplayMedia() {
                        calls.push('getDisplayMedia');
                        return screenStream;
                    },
                },
            });
            await window.startScreenSharing();
            const state = {
                calls,
                rememberedTitle:
                    window.__storedValues.get('selectedScreenWindowTitle') ?? null,
                screenStreamInstalled: window.appState.screenCaptureStream === screenStream,
            };
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {
        "calls": ["window:old"],
        "rememberedTitle": None,
        "screenStreamInstalled": False,
    }


@pytest.mark.frontend
def test_canonical_unicode_title_keeps_the_explicit_window_selection(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Café",
            "selectedScreenSourceId": "window:old",
        },
    )

    result = page.evaluate(
        """() => {
            const resolution = window.appScreen.reconcileRememberedWindowSource([
                { id: 'window:old', name: 'Cafe\\u0301', display_id: '' },
            ]);
            return {
                status: resolution.status,
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId') ?? null,
                rememberedTitle:
                    window.__storedValues.get('selectedScreenWindowTitle') ?? null,
            };
        }"""
    )

    assert result == {
        "status": "matched",
        "selectedId": "window:old",
        "storedId": "window:old",
        "rememberedTitle": "Café",
    }


@pytest.mark.frontend
def test_remembered_window_capture_failure_does_not_fallback_to_a_screen(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )

    result = page.evaluate(
        """async () => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            const calls = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
                getSettings() { return { displaySurface: 'monitor' }; },
            };
            const fallbackStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            window.__desktopProvider.getSources = async (options) => {
                if (options.types.length === 1 && options.types[0] === 'screen') {
                    return [{ id: 'screen:1', name: 'Entire Screen', display_id: '1' }];
                }
                return [
                    { id: 'screen:1', name: 'Entire Screen', display_id: '1' },
                    { id: 'window:old', name: 'Editor', display_id: '' },
                ];
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        const sourceId = constraints.video.mandatory.chromeMediaSourceId;
                        calls.push(sourceId);
                        if (sourceId === 'window:old') {
                            const error = new Error('window acquisition failed');
                            error.name = 'NotReadableError';
                            throw error;
                        }
                        return fallbackStream;
                    },
                    async getDisplayMedia() {
                        calls.push('getDisplayMedia');
                        return fallbackStream;
                    },
                },
            });
            await window.startScreenSharing();
            const state = {
                calls,
                selectedId: window.appState.selectedScreenSourceId,
                fallbackInstalled: window.appState.screenCaptureStream === fallbackStream,
            };
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {
        "calls": ["window:old"],
        "selectedId": "window:old",
        "fallbackInstalled": False,
    }


@pytest.mark.frontend
def test_non_remembered_stale_source_can_fallback_to_the_first_screen(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={"selectedScreenSourceId": "window:stale"},
    )

    result = page.evaluate(
        """async () => {
            window.__metadataSources = [
                { id: 'screen:1', name: 'Entire Screen', display_id: '1' },
            ];
            window.__desktopProvider.getSources = async () => window.__metadataSources;
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const stream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            const calls = [];
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        calls.push(constraints.video.mandatory.chromeMediaSourceId);
                        return stream;
                    },
                },
            });

            const acquired = await window.appScreen.acquireOrReuseCachedStream({
                allowPrompt: false,
            });
            const state = {
                calls,
                returnedStream: acquired === stream,
                trackStopped: track.stopped,
            };
            if (acquired) acquired.getTracks().forEach((item) => item.stop());
            window.appState.screenCaptureStream = null;
            return state;
        }"""
    )

    assert result == {
        "calls": ["screen:1"],
        "returnedStream": True,
        "trackStopped": False,
    }


@pytest.mark.frontend
def test_remembered_cached_acquisition_failure_does_not_open_display_picker(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )

    result = page.evaluate(
        """async () => {
            window.__desktopProvider.getSources = async () => [
                { id: 'window:old', name: 'Editor', display_id: '' },
            ];
            const calls = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const pickerStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        calls.push(constraints.video.mandatory.chromeMediaSourceId);
                        throw new Error('bound window acquisition failed');
                    },
                    async getDisplayMedia() {
                        calls.push('getDisplayMedia');
                        return pickerStream;
                    },
                },
            });

            const acquired = await window.appScreen.acquireOrReuseCachedStream({
                allowPrompt: true,
            });
            const state = {
                calls,
                returnedPickerStream: acquired === pickerStream,
                pickerStreamInstalled:
                    window.appState.screenCaptureStream === pickerStream,
                pickerTrackStopped: track.stopped,
            };
            if (acquired) acquired.getTracks().forEach((item) => item.stop());
            window.appState.screenCaptureStream = null;
            return state;
        }"""
    )

    assert result == {
        "calls": ["window:old"],
        "returnedPickerStream": False,
        "pickerStreamInstalled": False,
        "pickerTrackStopped": False,
    }


@pytest.mark.frontend
def test_prompting_provider_rejects_unowned_restored_window_id(page: Page) -> None:
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=True,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:reused",
        },
    )

    result = page.evaluate(
        """async () => {
            const prepared = await window.appScreen.prepareRememberedWindowCapture();
            return {
                required: prepared.required,
                allowed: prepared.allowed,
                status: prepared.status,
                selectedId: window.appState.selectedScreenSourceId,
            };
        }"""
    )

    assert result == {
        "required": True,
        "allowed": False,
        "status": "untrusted-prompt-source",
        "selectedId": "window:reused",
    }


@pytest.mark.frontend
def test_prompting_provider_keeps_current_renderer_explicit_window(page: Page) -> None:
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=True,
        initial_storage={"screenSourceTitleMatchEnabled": "true"},
    )

    result = page.evaluate(
        """async () => {
            await window.selectScreenSource('window:2', 'Editor', 'Editor');
            const prepared = await window.appScreen.prepareRememberedWindowCapture();
            return {
                required: prepared.required,
                allowed: prepared.allowed,
                status: prepared.status,
                selectedId: window.appState.selectedScreenSourceId,
            };
        }"""
    )

    assert result == {
        "required": True,
        "allowed": True,
        "status": "prompt-required",
        "selectedId": "window:2",
    }


@pytest.mark.frontend
def test_manual_share_rejects_unowned_restored_window_on_prompting_provider(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=True,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:reused",
        },
    )

    result = page.evaluate(
        """async () => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            const captureCalls = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const unrelatedStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        captureCalls.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        return unrelatedStream;
                    },
                },
            });

            await window.startScreenSharing();
            const state = {
                captureCalls,
                selectedId: window.appState.selectedScreenSourceId,
                unrelatedStreamInstalled:
                    window.appState.screenCaptureStream === unrelatedStream,
                trackStoppedBeforeCleanup: track.stopped,
            };
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {
        "captureCalls": [],
        "selectedId": "window:reused",
        "unrelatedStreamInstalled": False,
        "trackStoppedBeforeCleanup": False,
    }


@pytest.mark.frontend
def test_manual_share_rejects_unowned_titleless_window_when_enumeration_fails(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenSourceId": "window:reused",
        },
    )

    result = page.evaluate(
        """async () => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.__desktopProvider.getSources = async () => {
                throw new Error('enumeration failed');
            };
            const captureCalls = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const unrelatedStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        captureCalls.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        return unrelatedStream;
                    },
                    async getDisplayMedia() {
                        captureCalls.push('getDisplayMedia');
                        return unrelatedStream;
                    },
                },
            });

            await window.startScreenSharing();
            const state = {
                captureCalls,
                selectedId: window.appState.selectedScreenSourceId,
                unrelatedStreamInstalled:
                    window.appState.screenCaptureStream === unrelatedStream,
                trackStoppedBeforeCleanup: track.stopped,
            };
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {
        "captureCalls": [],
        "selectedId": "window:reused",
        "unrelatedStreamInstalled": False,
        "trackStoppedBeforeCleanup": False,
    }


@pytest.mark.frontend
def test_manual_share_fails_closed_when_owned_window_enumeration_fails(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
        },
    )

    result = page.evaluate(
        """async () => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            await window.selectScreenSource('window:reused', 'Editor', 'Editor');
            window.__desktopProvider.getSources = async () => {
                throw new Error('enumeration failed after source-id reuse');
            };
            const captureCalls = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const unrelatedStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        captureCalls.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        return unrelatedStream;
                    },
                },
            });

            await window.startScreenSharing();
            const state = {
                captureCalls,
                selectedId: window.appState.selectedScreenSourceId,
                unrelatedStreamInstalled:
                    window.appState.screenCaptureStream === unrelatedStream,
                trackStoppedBeforeCleanup: track.stopped,
            };
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {
        "captureCalls": [],
        "selectedId": "window:reused",
        "unrelatedStreamInstalled": False,
        "trackStoppedBeforeCleanup": False,
    }


@pytest.mark.frontend
def test_remembered_source_rejection_releases_proactive_cached_stream(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:stale",
        },
    )

    result = page.evaluate(
        """async () => {
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const proactiveStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            window.appState.proactiveVisionEnabled = true;
            window.appState.isRecording = true;
            window.appState.screenCaptureStream = proactiveStream;
            window.appState.screenCaptureStreamLastUsed = Date.now();
            window.__metadataSources = [
                {
                    id: 'screen:1',
                    name: 'Entire Screen',
                    display_id: '1',
                    thumbnail: null,
                },
            ];

            await window.renderFloatingScreenSourceList(
                document.getElementById('live2d-popup-screen')
            );
            return {
                selectedId: window.appState.selectedScreenSourceId,
                streamRetained:
                    window.appState.screenCaptureStream === proactiveStream,
                trackStopped: track.stopped,
                lastUsed: window.appState.screenCaptureStreamLastUsed,
            };
        }"""
    )

    assert result == {
        "selectedId": None,
        "streamRetained": False,
        "trackStopped": True,
        "lastUsed": None,
    }


@pytest.mark.frontend
def test_remembered_cached_reenumeration_is_bounded(page: Page) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )

    result = page.evaluate(
        """async () => {
            window.__desktopProvider.getSources = () => new Promise(() => {});
            return Promise.race([
                window.appScreen.acquireOrReuseCachedStream({ allowPrompt: false })
                    .then((stream) => ({ hung: false, returnedStream: !!stream })),
                new Promise((resolve) => {
                    setTimeout(() => resolve({ hung: true }), 3500);
                }),
            ]);
        }"""
    )

    assert result == {
        "hung": False,
        "returnedStream": False,
    }


@pytest.mark.frontend
def test_manual_screen_fallback_discards_late_stream_after_source_change(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={"selectedScreenSourceId": "window:old"},
    )
    page.evaluate(
        """() => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.__desktopProvider.getSources = async (options) => {
                if (options.types.length === 1 && options.types[0] === 'screen') {
                    return [{ id: 'screen:1', name: 'Entire Screen', display_id: '1' }];
                }
                return [
                    { id: 'window:old', name: 'Editor', display_id: '' },
                    { id: 'window:new', name: 'Browser', display_id: '' },
                    { id: 'screen:1', name: 'Entire Screen', display_id: '1' },
                ];
            };
            window.__fallbackStarted = false;
            window.__captureCalls = [];
            window.__fallbackTrack = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            window.__fallbackStream = {
                active: true,
                getVideoTracks() { return [window.__fallbackTrack]; },
                getTracks() { return [window.__fallbackTrack]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        const sourceId =
                            constraints.video.mandatory.chromeMediaSourceId;
                        window.__captureCalls.push(sourceId);
                        if (sourceId === 'window:old') {
                            throw new Error('selected source failed');
                        }
                        // Picking a source while this start is pending supersedes
                        // it; the restart captures the newly picked source.
                        if (sourceId === 'window:new') {
                            return document.createElement('canvas').captureStream(1);
                        }
                        window.__fallbackStarted = true;
                        return new Promise((resolve) => {
                            window.__resolveFallback = resolve;
                        });
                    },
                },
            });
            window.__manualStartPromise = window.startScreenSharing();
        }"""
    )
    page.wait_for_function("window.__fallbackStarted === true")

    result = page.evaluate(
        """async () => {
            await window.selectScreenSource('window:new', 'Browser', 'Browser');
            window.__resolveFallback(window.__fallbackStream);
            await window.__manualStartPromise;
            // The cancelled start returns at once; its late stream is released
            // when that capture settles a few ticks later.
            await new Promise((resolve) => setTimeout(resolve, 20));
            const state = {
                captureCalls: window.__captureCalls,
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId') ?? null,
                fallbackInstalled:
                    window.appState.screenCaptureStream === window.__fallbackStream,
                fallbackTrackStoppedBeforeCleanup: window.__fallbackTrack.stopped,
            };
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {
        "captureCalls": ["window:old", "screen:1", "window:new"],
        "selectedId": "window:new",
        "storedId": "window:new",
        "fallbackInstalled": False,
        "fallbackTrackStoppedBeforeCleanup": True,
    }


@pytest.mark.frontend
def test_manual_picker_fallback_discards_late_stream_after_source_change(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=True,
        initial_storage={"selectedScreenSourceId": "window:old"},
    )
    page.evaluate(
        """() => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.__pickerStarted = false;
            window.__captureCalls = [];
            window.__pickerTrack = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            window.__pickerStream = {
                active: true,
                getVideoTracks() { return [window.__pickerTrack]; },
                getTracks() { return [window.__pickerTrack]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        const sourceId = constraints.video.mandatory.chromeMediaSourceId;
                        window.__captureCalls.push(sourceId);
                        // Picking a source while this start is pending supersedes
                        // it; the restart captures the newly picked source.
                        if (sourceId === 'window:new') {
                            return document.createElement('canvas').captureStream(1);
                        }
                        throw new Error('selected source failed');
                    },
                    getDisplayMedia() {
                        window.__captureCalls.push('getDisplayMedia');
                        window.__pickerStarted = true;
                        return new Promise((resolve) => {
                            window.__resolvePicker = resolve;
                        });
                    },
                },
            });
            window.__manualStartPromise = window.startScreenSharing();
        }"""
    )
    page.wait_for_function("window.__pickerStarted === true")

    result = page.evaluate(
        """async () => {
            await window.selectScreenSource('window:new', 'Browser', 'Browser');
            window.__resolvePicker(window.__pickerStream);
            await window.__manualStartPromise;
            // The cancelled start returns at once; its late stream is released
            // when that capture settles a few ticks later.
            await new Promise((resolve) => setTimeout(resolve, 20));
            const state = {
                captureCalls: window.__captureCalls,
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId') ?? null,
                pickerInstalled:
                    window.appState.screenCaptureStream === window.__pickerStream,
                pickerTrackStoppedBeforeCleanup: window.__pickerTrack.stopped,
            };
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {
        "captureCalls": ["window:old", "getDisplayMedia", "window:new"],
        "selectedId": "window:new",
        "storedId": "window:new",
        "pickerInstalled": False,
        "pickerTrackStoppedBeforeCleanup": True,
    }


@pytest.mark.frontend
@pytest.mark.parametrize("capture_path", ["selected-source", "display-picker"])
@pytest.mark.parametrize(
    "invalidation",
    ["current", "cancel", "source-change", "confirmation-error"],
)
def test_wgc_restart_approval_requires_current_attempt(
    page: Page,
    capture_path: str,
    invalidation: str,
) -> None:
    _install_screen_source_harness(
        page,
        source_enumeration_may_prompt=True,
        initial_storage=(
            {"selectedScreenSourceId": "window:old"}
            if capture_path == "selected-source"
            else None
        ),
    )
    page.evaluate(
        """() => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.__wgcRequests = [];
            window.__wgcRestartCalls = [];
            window.__statusToasts = [];
            window.showStatusToast = (message) => {
                window.__statusToasts.push(String(message));
            };
            window.__wgcRequestStarted = false;
            window.__desktopProvider.requestWindowsGraphicsCaptureFallback = (payload) => {
                window.__wgcRequests.push(payload);
                window.__wgcRequestStarted = true;
                return new Promise((resolve) => {
                    window.__resolveWgcRequest = resolve;
                });
            };
            window.__desktopProvider.restartWindowsGraphicsCaptureFallback = (token) => {
                window.__wgcRestartCalls.push(token);
                if (window.__rejectWgcRestart) {
                    return Promise.reject(new Error('restart IPC unavailable'));
                }
                return Promise.resolve({ restarting: true, reason: 'restarting' });
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        // Picking a source while this start is pending supersedes
                        // it; the restart captures the newly picked source.
                        if (constraints.video.mandatory.chromeMediaSourceId === 'window:new') {
                            return document.createElement('canvas').captureStream(1);
                        }
                        const error = new Error('Could not start video source');
                        error.name = 'NotReadableError';
                        throw error;
                    },
                    async getDisplayMedia() {
                        throw new Error('fallback picker failed');
                    },
                },
            });
            window.__manualStartPromise = window.startScreenSharing();
        }"""
    )
    page.wait_for_function("window.__wgcRequestStarted === true")

    result = page.evaluate(
        """async (invalidation) => {
            if (invalidation === 'cancel') {
                window.appScreen.cancelPendingScreenSharingStart();
            } else if (invalidation === 'source-change') {
                await window.selectScreenSource('window:new', 'Browser', 'Browser');
            }
            window.__rejectWgcRestart = invalidation === 'confirmation-error';
            window.__resolveWgcRequest({
                prompted: true,
                restarting: false,
                restartApproved: true,
                restartToken: 'approval-1',
                reason: 'restart-approved',
            });
            await window.__manualStartPromise;
            return {
                pending: window.isScreenSharingStartPending(),
                restartCalls: window.__wgcRestartCalls,
                requestCount: window.__wgcRequests.length,
                deferred: window.__wgcRequests[0].deferRestartUntilConfirmed,
                selectedId: window.appState.selectedScreenSourceId,
                captureFailureToasts: window.__statusToasts.filter(
                    (message) => message.startsWith('NotReadableError:')
                ).length,
            };
        }""",
        invalidation,
    )

    expected_selected_id = None
    if capture_path == "selected-source":
        expected_selected_id = "window:old"
    if invalidation == "source-change":
        expected_selected_id = "window:new"
    assert result == {
        "pending": False,
        "restartCalls": (
            ["approval-1"]
            if invalidation in {"current", "confirmation-error"}
            else []
        ),
        "requestCount": 1,
        "deferred": True,
        "selectedId": expected_selected_id,
        "captureFailureToasts": 1 if invalidation == "confirmation-error" else 0,
    }


@pytest.mark.frontend
def test_cached_acquisition_without_trusted_title_does_not_widen_to_screen(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenSourceId": "window:stale",
        },
    )

    result = page.evaluate(
        """async () => {
            window.__desktopProvider.getSources = async () => [
                { id: 'screen:1', name: 'Entire Screen', display_id: '1' },
            ];
            const captureCalls = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const screenStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        captureCalls.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        return screenStream;
                    },
                },
            });

            const acquired = await window.appScreen.acquireOrReuseCachedStream({
                allowPrompt: false,
            });
            const state = {
                captureCalls,
                selectedId: window.appState.selectedScreenSourceId,
                returnedNull: acquired === null,
                screenStreamInstalled:
                    window.appState.screenCaptureStream === screenStream,
                trackStoppedBeforeCleanup: track.stopped,
            };
            if (acquired) acquired.getTracks().forEach((item) => item.stop());
            window.appState.screenCaptureStream = null;
            return state;
        }"""
    )

    assert result == {
        "captureCalls": [],
        "selectedId": None,
        "returnedNull": True,
        "screenStreamInstalled": False,
        "trackStoppedBeforeCleanup": False,
    }


@pytest.mark.frontend
def test_manual_remembered_source_enumeration_is_bounded(page: Page) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )

    result = page.evaluate(
        """async () => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            let resolveSources;
            window.__desktopProvider.getSources = () => new Promise((resolve) => {
                resolveSources = resolve;
            });

            const startPromise = window.startScreenSharing();
            const outcome = await Promise.race([
                startPromise.then(() => ({
                    hung: false,
                    pending: window.isScreenSharingStartPending(),
                })),
                new Promise((resolve) => {
                    setTimeout(() => resolve({
                        hung: true,
                        pending: window.isScreenSharingStartPending(),
                    }), 3500);
                }),
            ]);
            if (outcome.hung) {
                window.appScreen.cancelPendingScreenSharingStart();
                if (typeof resolveSources === 'function') {
                    resolveSources([
                        { id: 'window:old', name: 'Editor', display_id: '' },
                    ]);
                }
                await startPromise;
            }
            return outcome;
        }"""
    )

    assert result == {
        "hung": False,
        "pending": False,
    }


@pytest.mark.frontend
def test_manual_share_revalidates_cached_stream_before_transmission(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )

    result = page.evaluate(
        """async () => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            const oldTrack = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const oldStream = {
                active: true,
                getVideoTracks() { return [oldTrack]; },
                getTracks() { return [oldTrack]; },
            };
            const replacementTrack = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const replacementStream = {
                active: true,
                getVideoTracks() { return [replacementTrack]; },
                getTracks() { return [replacementTrack]; },
            };
            window.appState.screenCaptureStream = oldStream;
            let enumerationCalls = 0;
            const captureCalls = [];
            window.__desktopProvider.getSources = async () => {
                enumerationCalls += 1;
                return [
                    { id: 'window:old', name: 'Unrelated Browser', display_id: '' },
                    { id: 'window:new', name: 'Editor', display_id: '' },
                ];
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        captureCalls.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        return replacementStream;
                    },
                },
            });

            await window.startScreenSharing();
            const state = {
                enumerated: enumerationCalls > 0,
                captureCalls,
                selectedId: window.appState.selectedScreenSourceId,
                oldStreamInstalled:
                    window.appState.screenCaptureStream === oldStream,
                oldTrackStoppedBeforeCleanup: oldTrack.stopped,
            };
            await window.stopScreenSharing(true);
            if (!oldTrack.stopped) oldTrack.stop();
            if (!replacementTrack.stopped) replacementTrack.stop();
            return state;
        }"""
    )

    assert result == {
        "enumerated": True,
        "captureCalls": ["window:new"],
        "selectedId": "window:new",
        "oldStreamInstalled": False,
        "oldTrackStoppedBeforeCleanup": True,
    }


@pytest.mark.frontend
def test_manual_share_does_not_widen_after_rejecting_untrusted_restored_window(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenSourceId": "window:reused",
        },
    )

    result = page.evaluate(
        """async () => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.__desktopProvider.getSources = async () => [
                { id: 'window:reused', name: 'Unrelated Browser', display_id: '' },
                { id: 'screen:1', name: 'Entire Screen', display_id: '1' },
            ];
            const captureCalls = [];
            const track = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const screenStream = {
                active: true,
                getVideoTracks() { return [track]; },
                getTracks() { return [track]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        captureCalls.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        return screenStream;
                    },
                },
            });

            await window.startScreenSharing();
            const state = {
                captureCalls,
                selectedId: window.appState.selectedScreenSourceId,
                screenStreamInstalled:
                    window.appState.screenCaptureStream === screenStream,
                trackStoppedBeforeCleanup: track.stopped,
            };
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {
        "captureCalls": [],
        "selectedId": None,
        "screenStreamInstalled": False,
        "trackStoppedBeforeCleanup": False,
    }


@pytest.mark.frontend
def test_manual_timeout_cleanup_does_not_mask_pre_enumeration_hang(page: Page) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )

    result = page.evaluate(
        """async () => {
            document.body.innerHTML = `
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `;
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.showCurrentModel = () => new Promise(() => {});
            let resolveSources;
            let enumerationStarted = false;
            window.__desktopProvider.getSources = () => {
                enumerationStarted = true;
                return new Promise((resolve) => { resolveSources = resolve; });
            };

            window.startScreenSharing();
            await new Promise((resolve) => setTimeout(resolve, 20));
            const outcome = {
                enumerationStarted,
                pendingBeforeCancel: window.isScreenSharingStartPending(),
            };
            window.appScreen.cancelPendingScreenSharingStart();
            if (typeof resolveSources === 'function') {
                resolveSources([
                    { id: 'window:old', name: 'Editor', display_id: '' },
                ]);
            }
            outcome.pendingAfterCancel = window.isScreenSharingStartPending();
            return outcome;
        }"""
    )

    assert result == {
        "enumerationStarted": False,
        "pendingBeforeCancel": True,
        "pendingAfterCancel": False,
    }


@pytest.mark.frontend
def test_shared_picker_discards_stream_after_source_change(page: Page) -> None:
    _install_screen_source_harness(page)

    result = page.evaluate(
        """async () => {
            window.__desktopProvider.getSources = async () => [];
            let resolvePicker;
            let pickerStarted = false;
            const pickerTrack = {
                readyState: 'live',
                stopped: false,
                stop() { this.stopped = true; this.readyState = 'ended'; },
                addEventListener() {},
            };
            const pickerStream = {
                active: true,
                getVideoTracks() { return [pickerTrack]; },
                getTracks() { return [pickerTrack]; },
            };
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    getDisplayMedia() {
                        pickerStarted = true;
                        return new Promise((resolve) => { resolvePicker = resolve; });
                    },
                },
            });

            const acquisition = window.appScreen.acquireOrReuseCachedStream({
                allowPrompt: true,
            });
            const pickerDeadline = performance.now() + 5000;
            while (!pickerStarted && performance.now() < pickerDeadline) {
                await new Promise((resolve) => setTimeout(resolve, 0));
            }
            if (!pickerStarted) throw new Error('getDisplayMedia did not start');
            await window.selectScreenSource('window:new', 'Browser', 'Browser');
            resolvePicker(pickerStream);
            const acquired = await acquisition;
            const state = {
                selectedId: window.appState.selectedScreenSourceId,
                storedId: window.__storedValues.get('selectedScreenSourceId') ?? null,
                returnedNull: acquired === null,
                pickerInstalled: window.appState.screenCaptureStream === pickerStream,
                pickerTrackStopped: pickerTrack.stopped,
            };
            if (acquired) acquired.getTracks().forEach((track) => track.stop());
            window.appState.screenCaptureStream = null;
            return state;
        }"""
    )

    assert result == {
        "selectedId": "window:new",
        "storedId": "window:new",
        "returnedNull": True,
        "pickerInstalled": False,
        "pickerTrackStopped": True,
    }


@pytest.mark.frontend
def test_manual_preflight_adopts_newer_owned_replacement_stream(page: Page) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )
    page.evaluate(
        """() => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            // The replacement stream is proactive vision's: it still holds it.
            window.appState.proactiveVisionEnabled = true;
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            function makeTrack() {
                return {
                    readyState: 'live',
                    stopped: false,
                    stop() { this.stopped = true; this.readyState = 'ended'; },
                    addEventListener() {},
                };
            }
            function makeStream(track) {
                return {
                    active: true,
                    getVideoTracks() { return [track]; },
                    getTracks() { return [track]; },
                };
            }
            window.__oldTrack = makeTrack();
            window.__oldStream = makeStream(window.__oldTrack);
            window.__replacementTrack = makeTrack();
            window.__replacementStream = makeStream(window.__replacementTrack);
            window.__freshTrack = makeTrack();
            window.__freshStream = makeStream(window.__freshTrack);
            window.appState.screenCaptureStream = window.__oldStream;
            window.__enumerationCalls = 0;
            window.__firstEnumerationStarted = false;
            window.__desktopProvider.getSources = () => {
                window.__enumerationCalls += 1;
                if (window.__enumerationCalls === 1) {
                    window.__firstEnumerationStarted = true;
                    return new Promise((resolve) => {
                        window.__resolveFirstEnumeration = resolve;
                    });
                }
                return Promise.resolve([
                    { id: 'window:old', name: 'Editor', display_id: '' },
                ]);
            };
            window.__captureCalls = [];
            Object.defineProperty(navigator, 'mediaDevices', {
                configurable: true,
                value: {
                    async getUserMedia(constraints) {
                        window.__captureCalls.push(
                            constraints.video.mandatory.chromeMediaSourceId
                        );
                        return window.__freshStream;
                    },
                },
            });
            window.__manualStartPromise = window.startScreenSharing();
        }"""
    )
    page.wait_for_function("window.__firstEnumerationStarted === true")

    result = page.evaluate(
        """async () => {
            window.appState.screenCaptureStream = window.__replacementStream;
            window.__resolveFirstEnumeration([
                { id: 'window:old', name: 'Editor', display_id: '' },
            ]);
            await window.__manualStartPromise;
            const state = {
                captureCalls: window.__captureCalls,
                oldTrackStopped: window.__oldTrack.stopped,
                replacementInstalled:
                    window.appState.screenCaptureStream === window.__replacementStream,
                replacementTrackStopped: window.__replacementTrack.stopped,
                freshInstalled: window.appState.screenCaptureStream === window.__freshStream,
            };
            await window.stopScreenSharing(true);
            if (!window.__oldTrack.stopped) window.__oldTrack.stop();
            if (!window.__replacementTrack.stopped) window.__replacementTrack.stop();
            if (!window.__freshTrack.stopped) window.__freshTrack.stop();
            return state;
        }"""
    )

    assert result == {
        "captureCalls": [],
        "oldTrackStopped": True,
        "replacementInstalled": True,
        "replacementTrackStopped": False,
        "freshInstalled": False,
    }


@pytest.mark.frontend
def test_native_remap_during_first_frame_keeps_manual_controls_owned(page: Page) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
            "selectedScreenSourceId": "window:old",
        },
    )
    page.evaluate(
        """() => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.__nativeSources = [
                { id: 'window:old', name: 'Editor', display_id: '' },
            ];
            window.__nativeCaptureCalls = [];
            window.__oldNativeCaptureStarted = false;
            window.__desktopProvider.nativeFrameCapture = true;
            window.__desktopProvider.getSources = async () => window.__nativeSources;
            window.__desktopProvider.captureSourceAsDataUrl = (sourceId) => {
                window.__nativeCaptureCalls.push(sourceId);
                if (sourceId === 'window:old') {
                    window.__oldNativeCaptureStarted = true;
                    return new Promise((resolve) => {
                        window.__resolveOldNativeCapture = resolve;
                    });
                }
                return Promise.resolve({
                    success: true,
                    dataUrl: 'data:image/jpeg;base64,AA==',
                });
            };
            window.__nativeSent = [];
            window.appState.socket = {
                readyState: WebSocket.OPEN,
                send(payload) { window.__nativeSent.push(JSON.parse(payload)); },
            };
            window.__nativeStartPromise = window.startScreenSharing();
        }"""
    )
    page.wait_for_function("window.__oldNativeCaptureStarted === true")

    result = page.evaluate(
        """async () => {
            window.__nativeSources = [
                { id: 'window:old', name: 'Unrelated Browser', display_id: '' },
                { id: 'window:new', name: 'Editor', display_id: '' },
            ];
            window.appScreen.reconcileRememberedWindowSource(window.__nativeSources);
            window.__resolveOldNativeCapture({
                success: true,
                dataUrl: 'data:image/jpeg;base64,AA==',
            });
            await window.__nativeStartPromise;
            const controlDeadline = performance.now() + 2000;
            while (document.getElementById('stopButton').disabled
                && performance.now() < controlDeadline) {
                await new Promise((resolve) => setTimeout(resolve, 0));
            }
            const state = {
                firstCaptureId: window.__nativeCaptureCalls[0] ?? null,
                newCaptureCount: window.__nativeCaptureCalls.filter(
                    (sourceId) => sourceId === 'window:new'
                ).length,
                selectedId: window.appState.selectedScreenSourceId,
                sentCount: window.__nativeSent.length,
                senderScheduled: window.appState.videoSenderInterval != null,
                stopDisabled: document.getElementById('stopButton').disabled,
                screenActive: document.getElementById('screenButton').classList.contains(
                    'active'
                ),
            };
            await window.stopScreenSharing(true);
            return state;
        }"""
    )

    assert result == {
        "firstCaptureId": "window:old",
        "newCaptureCount": 1,
        "selectedId": "window:new",
        "sentCount": 1,
        "senderScheduled": True,
        "stopDisabled": False,
        "screenActive": True,
    }


@pytest.mark.frontend
def test_native_manual_share_bounds_default_lookup_for_remembered_title(
    page: Page,
) -> None:
    _install_screen_source_harness(
        page,
        initial_storage={
            "screenSourceTitleMatchEnabled": "true",
            "selectedScreenWindowTitle": "Editor",
        },
    )

    result = page.evaluate(
        """async () => {
            document.body.insertAdjacentHTML('beforeend', `
                <div id="live2d-container"></div>
                <button id="micButton"></button><button id="muteButton"></button>
                <button id="screenButton"></button><button id="stopButton" disabled></button>
                <button id="resetSessionButton"></button>
            `);
            window.appState.isRecording = true;
            window.appState.voiceChatActive = true;
            window.appState.audioPlayerContext = { state: 'running' };
            window.__desktopProvider.nativeFrameCapture = true;
            window.__desktopProvider.captureSourceAsDataUrl = async () => ({
                success: true,
                dataUrl: 'data:image/jpeg;base64,AA==',
            });
            let defaultLookupStarted = false;
            window.__desktopProvider.getSources = () => {
                defaultLookupStarted = true;
                return new Promise(() => {});
            };
            let boundedValidationCalls = 0;
            window.invokeDesktopCaptureWithTimeout = async () => {
                boundedValidationCalls += 1;
                return [];
            };
            let settled = false;
            window.startScreenSharing().finally(() => { settled = true; });
            await new Promise((resolve) => setTimeout(resolve, 30));
            const state = {
                defaultLookupStarted,
                boundedValidationCalls,
                settled,
                pending: window.isScreenSharingStartPending(),
            };
            if (!settled) window.appScreen.cancelPendingScreenSharingStart();
            return state;
        }"""
    )

    assert result == {
        "defaultLookupStarted": False,
        "boundedValidationCalls": 1,
        "settled": True,
        "pending": False,
    }


@pytest.mark.frontend
@pytest.mark.parametrize('matching', [True, False])
def test_inspection_preflight_checks_without_remapping_or_stopping_stream(page: Page, matching) -> None:
    _install_screen_source_harness(page, initial_storage={
        'screenSourceTitleMatchEnabled': 'true',
        'selectedScreenWindowTitle': 'Editor',
        'selectedScreenSourceId': 'window:reused',
    })
    result = page.evaluate('''async (matching) => {
        let stopped = false;
        const stream = {getTracks: () => [{stop: () => {stopped = true;}}]};
        window.appState.screenCaptureStream = stream;
        window.__desktopProvider.getSources = async () => matching
            ? [{id: 'window:reused', name: 'Editor'}]
            : [{id: 'window:reused', name: 'Unrelated'}, {id: 'window:correct', name: 'Editor'}];
        const prepared = await window.appScreen.prepareRememberedWindowCapture({readOnly: true});
        return {allowed: prepared.allowed, selected: window.appState.selectedScreenSourceId,
            stored: window.__storedValues.get('selectedScreenSourceId'), stopped,
            sameStream: window.appState.screenCaptureStream === stream};
    }''', matching)
    assert result == {'allowed': matching, 'selected': 'window:reused',
                      'stored': 'window:reused', 'stopped': False, 'sameStream': True}
