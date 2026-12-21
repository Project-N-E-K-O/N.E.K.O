from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest


playwright_sync_api = pytest.importorskip("playwright.sync_api")
Page = playwright_sync_api.Page
expect = playwright_sync_api.expect

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def new_url_pathname(raw_url: str) -> str:
    return urlparse(str(raw_url)).path


def _bootstrap_page(mock_page: Page) -> None:
    mock_page.route(
        "**/persona-onboarding-harness",
        lambda route: route.fulfill(
            status=200,
            content_type="text/html",
            body="<!doctype html><html><body><div id='app'></div></body></html>",
        ),
    )
    mock_page.goto("http://neko.test/persona-onboarding-harness")
    mock_page.evaluate(
        """
        () => {
            window.t = function(key, fallbackOrOptions) {
                if (typeof fallbackOrOptions === 'string') {
                    return fallbackOrOptions;
                }
                if (fallbackOrOptions && typeof fallbackOrOptions.defaultValue === 'string') {
                    return fallbackOrOptions.defaultValue;
                }
                return key;
            };
            window.waitForStorageLocationStartupBarrier = async function() {};
            window.universalTutorialManager = {
                isTutorialRunning: true,
                currentPage: 'home',
            };
            window.__day1Settled = true;
            window.NekoSevenDayTutorialState = {
                ready: async function() {},
                loadState: function() {
                    return {
                        completedRounds: window.__day1Settled ? [1] : [],
                        skippedRounds: [],
                    };
                },
                isRoundSettled: function(state, round) {
                    return Number(round) === 1 && window.__day1Settled === true;
                },
                getNextAutoRound: function() {
                    return window.__day1Settled ? null : 1;
                },
            };
            window.__personaOnboardingState = {
                status: 'pending',
                manual_reselect_character_name: '',
                manual_reselect_requested_at: '',
            };
            window.__requestLog = [];
            window.fetch = async function(url, options) {
                const requestUrl = String(url);
                const method = String((options && options.method) || 'GET').toUpperCase();
                let body = null;
                if (options && typeof options.body === 'string' && options.body) {
                    body = JSON.parse(options.body);
                }
                window.__requestLog.push({ url: requestUrl, method, body });

                if (requestUrl === '/api/characters/persona-onboarding-state') {
                    if (method === 'POST') {
                        const nextStatus = (body && typeof body.status === 'string')
                            ? body.status
                            : window.__personaOnboardingState.status;
                        window.__personaOnboardingState = {
                            ...window.__personaOnboardingState,
                            status: nextStatus,
                        };
                        return new Response(JSON.stringify({
                            success: true,
                            state: window.__personaOnboardingState,
                        }), {
                            status: 200,
                            headers: { 'Content-Type': 'application/json' },
                        });
                    }
                    return new Response(JSON.stringify({
                        success: true,
                        state: window.__personaOnboardingState,
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    });
                }

                if (requestUrl === '/api/characters/current_catgirl') {
                    return new Response(JSON.stringify({
                        current_catgirl: '小天',
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    });
                }

                if (new URL(requestUrl, window.location.origin).pathname === '/api/characters/persona-presets') {
                    return new Response(JSON.stringify({
                        success: true,
                        presets: [{
                            preset_id: 'frail_younger_sister',
                            display_name: '病弱妹妹',
                            summary_fallback: '会主动请你留下，又怕自己的依赖成为负担',
                            preview_line: '你先别走嘛……再陪我待一会儿，好不好？我会很安静的。',
                            profile: {
                                '性格原型': '病弱妹妹',
                                '口癖': '短句轻声 / 偶尔停顿',
                                '爱好': '热饮 / 毛毯',
                                '雷点': '大声催促 / 逼迫逞强',
                            },
                        }],
                    }), {
                        status: 200,
                            headers: { 'Content-Type': 'application/json' },
                        });
                    }

                if (requestUrl === '/api/characters/persona-reselect-current') {
                    if (method === 'DELETE') {
                        window.__personaOnboardingState.manual_reselect_character_name = '';
                        window.__personaOnboardingState.manual_reselect_requested_at = '';
                    }
                    return new Response(JSON.stringify({
                        success: true,
                        state: window.__personaOnboardingState,
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    });
                }

                if (requestUrl === '/api/characters/character/%E5%B0%8F%E5%A4%A9/persona-selection' && method === 'PUT') {
                    if (body && body.source === 'onboarding') {
                        window.__personaOnboardingState = {
                            ...window.__personaOnboardingState,
                            status: 'completed',
                        };
                    } else if (body && body.source === 'manual_reselect') {
                        window.__personaOnboardingState = {
                            ...window.__personaOnboardingState,
                            manual_reselect_character_name: '',
                            manual_reselect_requested_at: '',
                        };
                    }
                    return new Response(JSON.stringify({
                        success: true,
                        selection: {
                            mode: 'override',
                            preset_id: body.preset_id,
                        },
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    });
                }

                throw new Error('Unexpected request: ' + method + ' ' + requestUrl);
            };
        }
        """
    )
def _has_playwright_browser() -> bool:
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return False

    try:
        with sync_playwright() as playwright:
            return Path(playwright.chromium.executable_path).exists()
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _has_playwright_browser(),
    reason="requires Playwright browser binaries",
)


@pytest.fixture(scope="session", autouse=True)
def mock_memory_server():
    """This browser-only test does not need the repo-level mock memory server."""
    yield


@pytest.mark.frontend
def test_onboarding_waits_for_tutorial_completion_before_showing(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_have_count(0)

    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.dispatchEvent(new CustomEvent('neko:tutorial-completed', {
                detail: { page: 'home' }
            }));
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()


@pytest.mark.frontend
def test_wait_for_tutorial_completion_removes_sibling_listener_after_completion(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            const originalAdd = window.addEventListener.bind(window);
            const originalRemove = window.removeEventListener.bind(window);
            const trackedTypes = new Set([
                'neko:tutorial-completed',
                'neko:tutorial-skipped',
                'neko:tutorial-ended-without-completion',
            ]);
            const tracked = [];

            const sameCapture = (left, right) => Boolean(left) === Boolean(right);
            const activeCount = (type) => tracked.filter((entry) => entry.type === type && entry.active).length;

            window.addEventListener = function(type, listener, options) {
                if (!trackedTypes.has(type) || typeof listener !== 'function') {
                    return originalAdd(type, listener, options);
                }
                const once = !!(options && typeof options === 'object' && options.once);
                const capture = !!(options && typeof options === 'object' && options.capture);
                const entry = {
                    type,
                    listener,
                    capture,
                    active: true,
                    wrapped: null,
                };
                const wrapped = function(event) {
                    if (once) {
                        entry.active = false;
                    }
                    return listener.call(this, event);
                };
                entry.wrapped = wrapped;
                tracked.push(entry);
                return originalAdd(type, wrapped, options);
            };

            window.removeEventListener = function(type, listener, options) {
                if (!trackedTypes.has(type) || typeof listener !== 'function') {
                    return originalRemove(type, listener, options);
                }
                const capture = !!(options && typeof options === 'object' && options.capture);
                const entry = tracked.find((item) => (
                    item.active &&
                    item.type === type &&
                    item.listener === listener &&
                    sameCapture(item.capture, capture)
                ));
                if (entry) {
                    entry.active = false;
                    return originalRemove(type, entry.wrapped, options);
                }
                return originalRemove(type, listener, options);
            };

            window.__tutorialListenerCounts = () => ({
                completed: activeCount('neko:tutorial-completed'),
                skipped: activeCount('neko:tutorial-skipped'),
                endedWithoutCompletion: activeCount('neko:tutorial-ended-without-completion'),
            });
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.__tutorialWaitDone = false;
            const countsBefore = window.__tutorialListenerCounts();
            window.__tutorialCountsBeforeWait = countsBefore;
            window.CharacterPersonalityOnboarding.waitForTutorialCompletion().then(() => {
                window.__tutorialWaitDone = true;
            });
        }
        """
    )

    counts_before_wait = mock_page.evaluate("() => window.__tutorialCountsBeforeWait")
    mock_page.wait_for_function(
        """
        () => {
            const counts = window.__tutorialListenerCounts();
            const before = window.__tutorialCountsBeforeWait;
            return counts.completed === before.completed + 1 &&
                counts.skipped === before.skipped + 1 &&
                counts.endedWithoutCompletion === before.endedWithoutCompletion + 1;
        }
        """
    )
    counts_during_wait = mock_page.evaluate("() => window.__tutorialListenerCounts()")
    assert counts_during_wait["completed"] == counts_before_wait["completed"] + 1
    assert counts_during_wait["skipped"] == counts_before_wait["skipped"] + 1
    assert counts_during_wait["endedWithoutCompletion"] == counts_before_wait["endedWithoutCompletion"] + 1

    mock_page.evaluate(
        """
        () => {
            window.dispatchEvent(new CustomEvent('neko:tutorial-completed', {
                detail: { page: 'home' }
            }));
        }
        """
    )
    mock_page.wait_for_function("() => window.__tutorialWaitDone === true")

    counts_after = mock_page.evaluate("() => window.__tutorialListenerCounts()")
    assert counts_after == counts_before_wait


@pytest.mark.frontend
def test_onboarding_wait_for_tutorial_completion_resolves_on_destroy_terminal_event(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.__tutorialWaitDone = false;
            window.CharacterPersonalityOnboarding.waitForTutorialCompletion().then(() => {
                window.__tutorialWaitDone = true;
            });
        }
        """
    )

    mock_page.evaluate(
        """
        () => {
            window.dispatchEvent(new CustomEvent('neko:tutorial-ended-without-completion', {
                detail: { page: 'home', reason: 'page-changed' }
            }));
        }
        """
    )

    mock_page.wait_for_function("() => window.__tutorialWaitDone === true")


@pytest.mark.frontend
def test_onboarding_waits_for_day1_settlement_before_showing(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.__day1Settled = false;
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    mock_page.wait_for_timeout(200)
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_have_count(0)

    mock_page.evaluate(
        """
        () => {
            window.__day1Settled = false;
            window.universalTutorialManager.isTutorialRunning = true;
            window.dispatchEvent(new CustomEvent('neko:tutorial-started', {
                detail: { page: 'home', source: 'auto' }
            }));
        }
        """
    )

    mock_page.wait_for_timeout(100)
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_have_count(0)

    mock_page.evaluate(
        """
        () => {
            window.__day1Settled = true;
            window.universalTutorialManager.isTutorialRunning = false;
            window.dispatchEvent(new CustomEvent('neko:tutorial-completed', {
                detail: { page: 'home', source: 'auto' }
            }));
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()


@pytest.mark.frontend
def test_onboarding_clears_session_completion_marker_on_home_tutorial_reset(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    result = mock_page.evaluate(
        """
        () => {
            window.dispatchEvent(new CustomEvent('neko:tutorial-skipped', {
                detail: { page: 'home', source: 'auto' }
            }));
            const markedCompleted = window.CharacterPersonalityOnboarding.homeTutorialCompletedInSession;
            window.dispatchEvent(new CustomEvent('neko:home-tutorial-reset', {
                detail: { page: 'home', source: 'manual_home_tutorial_reset' }
            }));
            return {
                markedCompleted,
                afterReset: window.CharacterPersonalityOnboarding.homeTutorialCompletedInSession,
            };
        }
        """
    )

    assert result["markedCompleted"] is True
    assert result["afterReset"] is False


@pytest.mark.frontend
def test_onboarding_clears_session_completion_marker_on_cross_window_home_tutorial_reset(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    result = mock_page.evaluate(
        """
        () => {
            window.dispatchEvent(new CustomEvent('neko:tutorial-skipped', {
                detail: { page: 'home', source: 'auto' }
            }));
            const markedCompleted = window.CharacterPersonalityOnboarding.homeTutorialCompletedInSession;
            window.dispatchEvent(new StorageEvent('storage', {
                key: 'neko_home_tutorial_reset_event',
                newValue: JSON.stringify({
                    page: 'home',
                    source: 'manual_home_tutorial_reset',
                    nonce: 'from-memory-browser-window',
                }),
            }));
            return {
                markedCompleted,
                afterReset: window.CharacterPersonalityOnboarding.homeTutorialCompletedInSession,
            };
        }
        """
    )

    assert result["markedCompleted"] is True
    assert result["afterReset"] is False


@pytest.mark.frontend
def test_onboarding_reset_broadcast_channel_is_closed_on_unload(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.__resetBroadcastChannels = [];
            window.BroadcastChannel = class {
                constructor(name) {
                    this.name = name;
                    this.closed = false;
                    this.listeners = {};
                    window.__resetBroadcastChannels.push(this);
                }
                addEventListener(type, listener) {
                    this.listeners[type] = listener;
                }
                close() {
                    this.closed = true;
                }
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    result = mock_page.evaluate(
        """
        () => {
            window.dispatchEvent(new Event('beforeunload'));
            return {
                count: window.__resetBroadcastChannels.length,
                closed: window.__resetBroadcastChannels[0] && window.__resetBroadcastChannels[0].closed,
                managerCleared: window.CharacterPersonalityOnboarding.resetBroadcastChannel === null,
            };
        }
        """
    )

    assert result == {
        "count": 1,
        "closed": True,
        "managerCleared": True,
    }


@pytest.mark.frontend
def test_onboarding_does_not_timeout_while_home_tutorial_is_running(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            const realSetTimeout = window.setTimeout.bind(window);
            window.setTimeout = (callback, delay, ...args) => {
                if (delay === 15000) {
                    return realSetTimeout(callback, 20, ...args);
                }
                return realSetTimeout(callback, delay, ...args);
            };
            window.universalTutorialManager.isTutorialRunning = true;
            window.__day1Settled = false;
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    mock_page.wait_for_timeout(120)
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_have_count(0)

    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.__day1Settled = true;
            window.dispatchEvent(new CustomEvent('neko:tutorial-skipped', {
                detail: { page: 'home', source: 'auto' }
            }));
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()


@pytest.mark.frontend
def test_onboarding_does_not_open_while_home_tutorial_start_is_locked(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            const realSetTimeout = window.setTimeout.bind(window);
            window.setTimeout = (callback, delay, ...args) => {
                if (delay === 15000) {
                    return realSetTimeout(callback, 20, ...args);
                }
                return realSetTimeout(callback, delay, ...args);
            };
            window.universalTutorialManager.isTutorialRunning = false;
            window.__homeTutorialLocked = true;
            window.isNekoHomeTutorialInteractionLocked = () => window.__homeTutorialLocked;
            window.__day1Settled = false;
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    mock_page.wait_for_timeout(120)
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_have_count(0)

    mock_page.evaluate(
        """
        () => {
            window.__homeTutorialLocked = false;
            window.__day1Settled = true;
            window.dispatchEvent(new CustomEvent('neko:tutorial-skipped', {
                detail: { page: 'home', source: 'auto' }
            }));
        }
        """
    )
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()


@pytest.mark.frontend
def test_onboarding_does_not_open_while_home_tutorial_is_pending(mock_page: Page):
    """The pre-lock pending window (cold-start model / first-line intro load) must also
    hold back persona onboarding so it cannot race ahead of the home tutorial; persona
    keeps waiting even when the 15s settle timeout fires first."""
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            const realSetTimeout = window.setTimeout.bind(window);
            window.setTimeout = (callback, delay, ...args) => {
                if (delay === 15000) {
                    return realSetTimeout(callback, 20, ...args);
                }
                return realSetTimeout(callback, delay, ...args);
            };
            window.universalTutorialManager.isTutorialRunning = false;
            window.isNekoHomeTutorialPending = true;
            window.__day1Settled = false;
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    mock_page.wait_for_timeout(120)
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_have_count(0)

    mock_page.evaluate(
        """
        () => {
            window.isNekoHomeTutorialPending = false;
            window.__day1Settled = true;
            window.dispatchEvent(new CustomEvent('neko:tutorial-skipped', {
                detail: { page: 'home', source: 'auto' }
            }));
        }
        """
    )
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()


@pytest.mark.frontend
def test_onboarding_opens_when_pending_home_tutorial_aborts_via_startup_release(mock_page: Page):
    """Deadlock safety: when a pending home tutorial aborts (never starts, so there is no
    tutorial-completed/skipped event and the backend stays new-user 'observing' which never
    settles), persona onboarding is released by the tutorial's startup-greeting-release
    (released:true) event instead of being blocked forever."""
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            const realSetTimeout = window.setTimeout.bind(window);
            window.setTimeout = (callback, delay, ...args) => {
                if (delay === 15000) {
                    return realSetTimeout(callback, 20, ...args);
                }
                return realSetTimeout(callback, delay, ...args);
            };
            window.universalTutorialManager.isTutorialRunning = false;
            window.isNekoHomeTutorialPending = true;
            window.__day1Settled = false;
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    mock_page.wait_for_timeout(120)
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_have_count(0)

    mock_page.evaluate(
        """
        () => {
            window.isNekoHomeTutorialPending = false;
            window.dispatchEvent(new CustomEvent('neko:startup-greeting-release', {
                detail: { released: true, page: 'home', reason: 'floating-buttons-not-found' }
            }));
        }
        """
    )
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()


@pytest.mark.frontend
def test_settings_reselect_does_not_hang_after_tutorial_release_when_unlocked(mock_page: Page):
    """Greptile P1 / deadlock safety: openFromSettings must NOT reset the persistent
    _tutorialFlowAborted flag when no tutorial is locked. After a startup-greeting-release
    (released:true) latched the abort with the backend stuck at new-user 'observing' (which never
    settles and yields no further release), a reset would make waitForTutorialFlowToSettle poll
    forever and the settings reselect would hang. Keeping the abort lets it open immediately."""
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.__day1Settled = false;
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            // 教程在选人格 settle 之前夭折：abort 标志被监听置位，且当前无任何教程锁。
            window.dispatchEvent(new CustomEvent('neko:startup-greeting-release', {
                detail: { released: true, page: 'home', reason: 'floating-buttons-not-found' }
            }));
            window.CharacterPersonalityOnboarding.openFromSettings('小天');
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()


@pytest.mark.frontend
def test_settings_reselect_waits_for_running_home_tutorial(mock_page: Page):
    """Codex P2 counterpart: when a tutorial IS locked/running at settings-reselect time, the stale
    abort flag must be cleared so the reselect waits instead of appearing over the running tutorial."""
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = true;
            window.__day1Settled = false;
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            // 先前教程曾结束并置位过 abort，但现在又有教程在运行。
            window.CharacterPersonalityOnboarding._tutorialFlowAborted = true;
            window.CharacterPersonalityOnboarding.openFromSettings('小天');
        }
        """
    )

    mock_page.wait_for_timeout(150)
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_have_count(0)

    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.__day1Settled = true;
            window.dispatchEvent(new CustomEvent('neko:tutorial-completed', {
                detail: { page: 'home', source: 'auto' }
            }));
        }
        """
    )
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()


@pytest.mark.frontend
def test_onboarding_hides_overlay_when_real_auto_tutorial_starts_after_overlay(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.localStorage.setItem('neko_tutorial_home_yui_v1', 'true');
            window.__day1Settled = true;
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()

    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = true;
            window.dispatchEvent(new CustomEvent('neko:tutorial-started', {
                detail: { page: 'home', source: 'auto' }
            }));
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_hidden()

    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.__day1Settled = true;
            window.dispatchEvent(new CustomEvent('neko:tutorial-completed', {
                detail: { page: 'home', source: 'auto' }
            }));
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()


@pytest.mark.frontend
def test_onboarding_restores_pointer_events_for_clickable_overlay(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.add_style_tag(path=str(PROJECT_ROOT / "static" / "css" / "character_personality_onboarding.css"))
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.__day1Settled = true;
            document.body.style.pointerEvents = 'none';
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()
    mock_page.locator("[data-testid='character-personality-preset-frail_younger_sister']").click()
    expect(mock_page.locator("[data-testid='character-personality-confirm']")).to_be_visible()

    mock_page.locator("[data-testid='character-personality-back']").click()
    mock_page.locator("[data-testid='character-personality-skip']").click()
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_hidden()
    assert mock_page.evaluate("() => document.body.style.pointerEvents") == 'none'


@pytest.mark.frontend
def test_onboarding_marks_overlay_controls_as_no_drag_for_desktop_clicks(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.add_style_tag(path=str(PROJECT_ROOT / "static" / "css" / "character_personality_onboarding.css"))
    mock_page.evaluate("() => { window.universalTutorialManager.isTutorialRunning = false; }")
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    mock_page.locator("[data-testid='character-personality-preset-frail_younger_sister']").click()
    expect(mock_page.locator("[data-testid='character-personality-confirm']")).to_be_visible()

    app_regions = mock_page.evaluate(
        """
        () => {
            const read = (selector) => {
                const node = document.querySelector(selector);
                return node ? getComputedStyle(node).getPropertyValue('-webkit-app-region').trim() : null;
            };
            return {
                overlay: read("[data-testid='character-personality-overlay']"),
                shell: read('.character-personality-shell'),
                skip: read("[data-testid='character-personality-skip']"),
                confirm: read("[data-testid='character-personality-confirm']"),
                card: read("[data-testid='character-personality-preset-frail_younger_sister']"),
            };
        }
        """
    )

    assert app_regions == {
        "overlay": "no-drag",
        "shell": "no-drag",
        "skip": "no-drag",
        "confirm": "no-drag",
        "card": "no-drag",
    }


@pytest.mark.frontend
def test_manual_character_personality_reselect_opens_directly_on_home_refresh(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.__day1Settled = true;
            window.__personaOnboardingState = {
                status: 'completed',
                handled_at: '2026-04-29T12:00:00Z',
                manual_reselect_character_name: '小天',
                manual_reselect_requested_at: '2026-04-29T12:10:00Z',
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()


@pytest.mark.frontend
def test_manual_character_personality_reselect_waits_for_home_tutorial_completion(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.__day1Settled = false;
            window.__personaOnboardingState = {
                status: 'completed',
                handled_at: '2026-04-29T12:00:00Z',
                manual_reselect_character_name: '\u5c0f\u5929',
                manual_reselect_requested_at: '2026-04-29T12:10:00Z',
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_have_count(0, timeout=1000)

    mock_page.evaluate(
        """
        () => {
            window.__day1Settled = true;
            window.dispatchEvent(new CustomEvent('neko:tutorial-completed', {
                detail: { page: 'home', source: 'auto' }
            }));
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()


@pytest.mark.frontend
def test_manual_character_personality_reselect_resumes_after_home_tutorial_early_end(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.__day1Settled = true;
            window.__personaOnboardingState = {
                status: 'completed',
                handled_at: '2026-04-29T12:00:00Z',
                manual_reselect_character_name: '小天',
                manual_reselect_requested_at: '2026-04-29T12:10:00Z',
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()

    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = true;
            window.dispatchEvent(new CustomEvent('neko:tutorial-started', {
                detail: { page: 'home', source: 'auto' }
            }));
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_hidden()

    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.dispatchEvent(new CustomEvent('neko:tutorial-ended-without-completion', {
                detail: { page: 'home', reason: 'page-changed' }
            }));
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()


@pytest.mark.frontend
def test_manual_character_personality_reselect_skip_clears_manual_pending_state(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.__day1Settled = true;
            window.__personaOnboardingState = {
                status: 'completed',
                handled_at: '2026-04-29T12:00:00Z',
                manual_reselect_character_name: '小天',
                manual_reselect_requested_at: '2026-04-29T12:10:00Z',
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()
    mock_page.locator("[data-testid='character-personality-skip']").click()
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_hidden()

    request_log = mock_page.evaluate("() => window.__requestLog")
    assert any(
        entry["url"] == "/api/characters/persona-reselect-current"
        and entry["method"] == "DELETE"
        for entry in request_log
    )


@pytest.mark.frontend
def test_onboarding_skip_persists_state_and_closes_overlay(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate("() => { window.universalTutorialManager.isTutorialRunning = false; }")
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()
    mock_page.locator("[data-testid='character-personality-skip']").click()
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_hidden()

    request_log = mock_page.evaluate("() => window.__requestLog")
    assert any(
        entry["url"] == "/api/characters/persona-onboarding-state"
        and entry["method"] == "POST"
        and entry["body"] == {"status": "skipped"}
        for entry in request_log
    )


@pytest.mark.frontend
def test_onboarding_confirm_dispatches_character_update_event(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.i18next = { language: 'zh-CN' };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.__personalityEventDetail = null;
            window.addEventListener('neko:character-personality-updated', (event) => {
                window.__personalityEventDetail = event.detail;
            });
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    mock_page.locator("[data-testid='character-personality-preset-frail_younger_sister']").click()
    mock_page.locator("[data-testid='character-personality-confirm']").click()
    mock_page.wait_for_function("() => window.__personalityEventDetail !== null")

    event_detail = mock_page.evaluate("() => window.__personalityEventDetail")
    assert event_detail == {
        "characterName": "小天",
        "presetId": "frail_younger_sister",
    }

    request_log = mock_page.evaluate("() => window.__requestLog")
    preset_entries = [
        entry
        for entry in request_log
        if new_url_pathname(entry["url"]) == "/api/characters/persona-presets"
    ]
    assert preset_entries
    preset_language = parse_qs(urlparse(preset_entries[-1]["url"]).query).get("language", [""])[0]
    assert preset_language == "zh-CN"

    put_entries = [
        entry
        for entry in request_log
        if entry["url"] == "/api/characters/character/%E5%B0%8F%E5%A4%A9/persona-selection"
        and entry["method"] == "PUT"
    ]
    assert len(put_entries) == 1
    assert put_entries[0]["body"]["i18n_language"] == preset_language
    assert not any(
        entry["url"] == "/api/characters/persona-onboarding-state"
        and entry["method"] == "POST"
        and entry["body"] == {"status": "completed"}
        for entry in request_log
    )


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("explicit_language", "generic_language", "expected_language"),
    [
        ("", "ja", "zh-CN"),
        ("ja", "ko", "ja"),
    ],
    ids=["untrusted-cache-is-ignored", "trusted-explicit-wins"],
)
def test_personality_selection_persists_only_trusted_explicit_or_live_ui_language(
    mock_page: Page,
    explicit_language: str,
    generic_language: str,
    expected_language: str,
):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        ([explicitLanguage, genericLanguage]) => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.i18next = { language: 'zh-CN' };
            window.__genericLanguageCalls = 0;
            window.getExplicitConversationLanguagePreference = (name) => {
                if (name !== '小天') throw new Error('wrong character scope: ' + name);
                return explicitLanguage;
            };
            window.getConversationLanguagePreference = () => {
                window.__genericLanguageCalls += 1;
                return genericLanguage;
            };
        }
        """,
        [explicit_language, generic_language],
    )
    mock_page.add_script_tag(
        path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js")
    )

    mock_page.evaluate("() => window.CharacterPersonalityOnboarding.bootstrap()")
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()
    mock_page.locator(
        "[data-testid='character-personality-preset-frail_younger_sister']"
    ).click()
    mock_page.locator("[data-testid='character-personality-confirm']").click()
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_hidden()

    request_log = mock_page.evaluate("() => window.__requestLog")
    preset_entries = [
        entry
        for entry in request_log
        if new_url_pathname(entry["url"]) == "/api/characters/persona-presets"
    ]
    assert preset_entries
    preset_language = parse_qs(urlparse(preset_entries[-1]["url"]).query).get(
        "language", [""]
    )[0]
    put_entries = [
        entry
        for entry in request_log
        if entry["url"] == "/api/characters/character/%E5%B0%8F%E5%A4%A9/persona-selection"
        and entry["method"] == "PUT"
    ]
    assert len(put_entries) == 1
    assert preset_language == expected_language
    assert put_entries[0]["body"]["i18n_language"] == expected_language
    assert mock_page.evaluate("() => window.__genericLanguageCalls") == 0


@pytest.mark.frontend
@pytest.mark.parametrize(
    "response_payload,inflight_action,expected_language,expected_cache_events",
    [
        ({"success": True, "language": "ja"}, "", "ja", ["set:ja:server:false"]),
        ({"success": False, "language": "ja"}, "", "zh-CN", []),
        ({"success": True, "language": ""}, "", "zh-CN", []),
        ({"success": True, "language": "ja"}, "set", "ko", ["set:ko:sibling:true"]),
        ({"success": True, "language": "ja"}, "clear", "zh-CN", ["clear:sibling:true"]),
    ],
    ids=["durable", "rejected", "confirmed-empty", "inflight-set", "inflight-clear"],
)
def test_personality_selection_waits_for_durable_character_language_hydration(
    mock_page: Page,
    response_payload: dict,
    inflight_action: str,
    expected_language: str,
    expected_cache_events: list[str],
):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        (responsePayload) => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.i18next = { language: 'zh-CN' };
            window.__hydratedCharacterLanguage = '';
            window.__characterLanguageRevision = 0;
            window.__languagePreferenceCacheEvents = [];
            window.getExplicitConversationLanguagePreference = (name) => {
                if (name !== '小天') throw new Error('wrong character scope: ' + name);
                return window.__hydratedCharacterLanguage;
            };
            window.getConversationLanguagePreferenceRevision = (name) => {
                if (name !== '小天') throw new Error('wrong character scope: ' + name);
                return window.__characterLanguageRevision;
            };
            window.setConversationLanguagePreference = (language, name, options) => {
                if (name !== '小天') throw new Error('wrong character scope: ' + name);
                window.__hydratedCharacterLanguage = language;
                window.__characterLanguageRevision += 1;
                window.__languagePreferenceCacheEvents.push(`set:${language}:${options.source}:${options.dispatch !== false}`);
                return true;
            };
            window.clearConversationLanguagePreference = (name, options) => {
                if (name !== '小天') throw new Error('wrong character scope: ' + name);
                window.__hydratedCharacterLanguage = '';
                window.__characterLanguageRevision += 1;
                window.__languagePreferenceCacheEvents.push(`clear:${options.source}:${options.dispatch !== false}`);
                return true;
            };

            const originalFetch = window.fetch.bind(window);
            window.__presetRequestedBeforeLanguageHydration = null;
            window.fetch = function(url, options) {
                const requestUrl = String(url);
                const pathname = new URL(requestUrl, window.location.origin).pathname;
                if (pathname === '/api/characters/character/%E5%B0%8F%E5%A4%A9/language-preference') {
                    window.__requestLog.push({ url: requestUrl, method: 'GET', body: null });
                    return new Promise((resolve) => {
                        window.__releaseLanguageHydration = () => {
                            window.__presetRequestedBeforeLanguageHydration = window.__requestLog.some(
                                (entry) => new URL(entry.url, window.location.origin).pathname
                                    === '/api/characters/persona-presets'
                            );
                            resolve(new Response(JSON.stringify(responsePayload), {
                                status: 200,
                                headers: { 'Content-Type': 'application/json' },
                            }));
                        };
                    });
                }
                return originalFetch(url, options);
            };
        }
        """,
        response_payload,
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate("() => { void window.CharacterPersonalityOnboarding.bootstrap(); }")
    mock_page.wait_for_function("() => typeof window.__releaseLanguageHydration === 'function'")
    if inflight_action == "set":
        mock_page.evaluate(
            "() => window.setConversationLanguagePreference('ko', '小天', { source: 'sibling' })"
        )
    elif inflight_action == "clear":
        mock_page.evaluate(
            "() => window.clearConversationLanguagePreference('小天', { source: 'sibling' })"
        )
    mock_page.evaluate("() => window.__releaseLanguageHydration()")
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_visible()
    assert mock_page.evaluate("() => window.__presetRequestedBeforeLanguageHydration") is False
    mock_page.locator(
        "[data-testid='character-personality-preset-frail_younger_sister']"
    ).click()
    mock_page.locator("[data-testid='character-personality-confirm']").click()
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_hidden()

    request_log = mock_page.evaluate("() => window.__requestLog")
    preset_entries = [
        entry
        for entry in request_log
        if new_url_pathname(entry["url"]) == "/api/characters/persona-presets"
    ]
    assert len(preset_entries) == 1
    assert parse_qs(urlparse(preset_entries[0]["url"]).query)["language"] == [
        expected_language
    ]
    put_entries = [
        entry
        for entry in request_log
        if entry["url"] == "/api/characters/character/%E5%B0%8F%E5%A4%A9/persona-selection"
        and entry["method"] == "PUT"
    ]
    assert len(put_entries) == 1
    assert put_entries[0]["body"]["i18n_language"] == expected_language
    assert mock_page.evaluate("() => window.__languagePreferenceCacheEvents") == expected_cache_events


@pytest.mark.frontend
def test_onboarding_confirm_preserves_event_detail_during_pending_back_navigation(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate("() => { window.universalTutorialManager.isTutorialRunning = false; }")
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.__personalityEventDetail = null;
            window.__releaseDelayedPersonaSelection = null;
            const originalFetch = window.fetch.bind(window);
            window.fetch = function(url, options) {
                const requestUrl = String(url);
                const method = String((options && options.method) || 'GET').toUpperCase();
                const pathname = new URL(requestUrl, window.location.origin).pathname;
                if (
                    method === 'PUT' &&
                    /^\\/api\\/characters\\/character\\/[^/]+\\/persona-selection$/.test(pathname)
                ) {
                    return new Promise((resolve) => {
                        window.__releaseDelayedPersonaSelection = () => resolve(originalFetch(url, options));
                    });
                }
                return originalFetch(url, options);
            };
            window.addEventListener('neko:character-personality-updated', (event) => {
                window.__personalityEventDetail = event.detail;
            });
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    mock_page.locator("[data-testid='character-personality-preset-frail_younger_sister']").click()
    mock_page.locator("[data-testid='character-personality-confirm']").click()
    mock_page.wait_for_function("() => typeof window.__releaseDelayedPersonaSelection === 'function'")
    mock_page.locator("[data-testid='character-personality-back']").click()
    mock_page.evaluate("() => window.__releaseDelayedPersonaSelection()")
    mock_page.wait_for_function("() => window.__personalityEventDetail !== null")

    event_detail = mock_page.evaluate("() => window.__personalityEventDetail")
    assert event_detail == {
        "characterName": "小天",
        "presetId": "frail_younger_sister",
    }


@pytest.mark.frontend
def test_manual_reselect_confirm_does_not_send_followup_delete(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.__day1Settled = true;
            window.__personaOnboardingState = {
                status: 'completed',
                handled_at: '2026-04-29T12:00:00Z',
                manual_reselect_character_name: '小天',
                manual_reselect_requested_at: '2026-04-29T12:10:00Z',
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    mock_page.locator("[data-testid='character-personality-preset-frail_younger_sister']").click()
    mock_page.locator("[data-testid='character-personality-confirm']").click()
    expect(mock_page.locator("[data-testid='character-personality-overlay']")).to_be_hidden()

    request_log = mock_page.evaluate("() => window.__requestLog")
    assert sum(
        1
        for entry in request_log
        if entry["url"] == "/api/characters/character/%E5%B0%8F%E5%A4%A9/persona-selection"
        and entry["method"] == "PUT"
    ) == 1
    assert not any(
        entry["url"] == "/api/characters/persona-reselect-current"
        and entry["method"] == "DELETE"
        for entry in request_log
    )


@pytest.mark.frontend
def test_onboarding_hides_context_warning_for_first_time_flow(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate("() => { window.universalTutorialManager.isTutorialRunning = false; }")
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-warning']")).to_have_count(0)


@pytest.mark.frontend
def test_manual_reselect_shows_context_warning_in_both_steps(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.__day1Settled = true;
            window.__personaOnboardingState = {
                status: 'completed',
                handled_at: '2026-04-29T12:00:00Z',
                manual_reselect_character_name: '小天',
                manual_reselect_requested_at: '2026-04-29T12:10:00Z',
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    warning = mock_page.locator("[data-testid='character-personality-warning']:visible")
    expect(warning).to_have_count(1)
    expect(warning).to_contain_text("当前角色")

    mock_page.locator("[data-testid='character-personality-preset-frail_younger_sister']").click()
    expect(mock_page.locator("[data-testid='character-personality-warning']:visible")).to_have_count(1)
    expect(mock_page.locator("[data-testid='character-personality-warning']:visible")).to_contain_text("当前角色")


@pytest.mark.frontend
def test_onboarding_preview_streams_selected_personality_copy(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate("() => { window.universalTutorialManager.isTutorialRunning = false; }")
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    mock_page.locator("[data-testid='character-personality-preset-frail_younger_sister']").click()
    expect(mock_page.locator("[data-testid='character-personality-preview-stream']")).to_be_visible()
    expect(mock_page.locator("[data-testid='character-personality-preview-stream']")).to_contain_text("再陪我待一会儿", timeout=5000)


@pytest.mark.frontend
def test_onboarding_translate_falls_back_when_window_t_returns_raw_key(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.t = function(key) {
                return key;
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    expect(mock_page.locator("[data-role='title']")).to_have_text("你想让我变成哪种陪着你的样子喵？")
    expect(mock_page.locator("[data-testid='character-personality-skip']")).to_have_text("先跳过喵")
    expect(mock_page.locator("[data-role='current-character']")).to_have_text("小天")


@pytest.mark.frontend
def test_onboarding_translate_falls_back_when_window_t_returns_object(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.t = function() {
                return { bad: 'object' };
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    def assert_visible_fallback_text(selector: str) -> str:
        locator = mock_page.locator(selector)
        expect(locator).to_be_visible()
        text = locator.inner_text()
        assert text.strip()
        assert "[object Object]" not in text
        return text

    assert_visible_fallback_text("[data-role='title']")
    expect(mock_page.locator("[data-role='hint']")).to_have_count(0)
    expect(mock_page.locator(".character-personality-intro")).to_have_count(0)
    preset_name = mock_page.evaluate(
        "() => window.CharacterPersonalityOnboarding.presets[0].display_name"
    )
    expect(mock_page.locator(".character-personality-card-name")).to_have_text(preset_name)

    mock_page.locator("[data-testid='character-personality-preset-frail_younger_sister']").click()
    assert_visible_fallback_text(".stage-two-title")
    assert_visible_fallback_text(".character-personality-preview-label")
    assert_visible_fallback_text(".stage-two-subtitle")
    expect(mock_page.locator("[data-testid='character-personality-preview-stream']")).to_contain_text(
        preset_name,
        timeout=5000,
    )
    assert "[object Object]" not in mock_page.locator(
        "[data-testid='character-personality-preview-stream']"
    ).inner_text()


@pytest.mark.frontend
def test_onboarding_state_post_mock_persists_updated_status(mock_page: Page):
    _bootstrap_page(mock_page)

    persisted_status = mock_page.evaluate(
        """
        async () => {
            await window.fetch('/api/characters/persona-onboarding-state', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ status: 'completed' }),
            });
            const response = await window.fetch('/api/characters/persona-onboarding-state');
            const payload = await response.json();
            return payload.state.status;
        }
        """
    )

    assert persisted_status == "completed"


@pytest.mark.frontend
def test_onboarding_uses_i18n_copy_for_user_visible_text(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.t = function(key, fallbackOrOptions) {
                const translations = {
                    'memory.characterSelection.onboardingEyebrow': 'Starter personality',
                    'memory.characterSelection.chooseTitle': 'How should I show up for you?',
                    'memory.characterSelection.chooseHint': 'You can revisit this from settings later.',
                    'memory.characterSelection.currentCharacter': 'Current character: {{name}}',
                    'memory.characterSelection.stageOneIntro': 'Pick the vibe first, then preview how I will sound.',
                    'memory.characterSelection.frail_younger_sister.name': 'Frail Little Sister',
                    'memory.characterSelection.frail_younger_sister.desc': 'Asks you to stay, then worries she was too clingy.',
                    'memory.characterSelection.frail_younger_sister.previewLine': 'Stay with me a little longer. I will be quiet.',
                    'memory.characterSelection.frail_younger_sister.tag1': 'Asks you to stay',
                    'memory.characterSelection.frail_younger_sister.tag2': 'Hesitant closeness',
                    'memory.characterSelection.frail_younger_sister.tag3': 'Accepts no',
                    'memory.characterSelection.previewLabel': 'Voice preview',
                    'memory.characterSelection.previewLead': 'If you pick {{name}} for me, this is how I will sound.',
                    'memory.characterSelection.frail_younger_sister.profileSummary': 'A gentle adult younger-sister figure who finds the courage to ask you to stay.',
                    'memory.characterSelection.frail_younger_sister.hiddenRule': 'She accepts refusal immediately and never uses health or guilt as leverage.',
                    'memory.characterSelection.detailSpeechHabits': 'Speaking habits',
                    'memory.characterSelection.detailHobbies': 'Favorite moods',
                    'memory.characterSelection.detailBoundaries': 'Hard boundaries',
                    'memory.characterSelection.frail_younger_sister.speechHabits': 'soft hesitant requests / asks once / accepts refusal',
                    'memory.characterSelection.frail_younger_sister.hobbies': 'warm drinks / blankets / resting together',
                    'memory.characterSelection.frail_younger_sister.boundaries': 'repeated pleading / illness leverage / emotional coercion',
                };
                const options = (
                    fallbackOrOptions && typeof fallbackOrOptions === 'object' && !Array.isArray(fallbackOrOptions)
                ) ? fallbackOrOptions : null;
                const fallback = typeof fallbackOrOptions === 'string'
                    ? fallbackOrOptions
                    : (options && typeof options.defaultValue === 'string' ? options.defaultValue : key);
                const template = Object.prototype.hasOwnProperty.call(translations, key)
                    ? translations[key]
                    : fallback;
                return String(template).replace(/{{\\s*(\\w+)\\s*}}/g, (_, name) => {
                    if (options && Object.prototype.hasOwnProperty.call(options, name)) {
                        return String(options[name]);
                    }
                    return '';
                });
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    expect(mock_page.locator("[data-role='eyebrow']")).to_have_text("Starter personality")
    expect(mock_page.locator("[data-role='title']")).to_have_text("How should I show up for you?")
    expect(mock_page.locator("[data-role='current-character']")).to_have_text("小天")
    expect(mock_page.locator("[data-role='hint']")).to_have_count(0)
    expect(mock_page.locator(".character-personality-intro")).to_have_count(0)
    expect(mock_page.locator(".character-personality-card-name")).to_have_text("Frail Little Sister")

    mock_page.locator("[data-testid='character-personality-preset-frail_younger_sister']").click()
    expect(mock_page.locator(".stage-two-title")).to_have_text("Voice preview")
    expect(mock_page.locator(".character-personality-preview-label")).to_have_text("Voice preview")
    expect(mock_page.locator("[data-testid='character-personality-preview-stream']")).to_contain_text(
        "If you pick Frail Little Sister for me",
        timeout=5000,
    )
    expect(mock_page.locator(".detail-group-title").first).to_have_text("Speaking habits")
    expect(mock_page.locator("#detailSpeechHabits .detail-pill").nth(0)).to_have_text("soft hesitant requests")
    expect(mock_page.locator("#detailSpeechHabits .detail-pill").nth(1)).to_have_text("asks once")
    expect(mock_page.locator("#detailSpeechHabits .detail-pill").nth(2)).to_have_text("accepts refusal")


@pytest.mark.frontend
def test_open_persona_preview_refreshes_and_keeps_selection_on_localechange(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.i18next = { language: 'en' };
            window.t = function(key, fallbackOrOptions) {
                const translations = {
                    en: {
                        'memory.characterSelection.frail_younger_sister.name': 'Frail Little Sister',
                        'memory.characterSelection.previewLabel': 'Voice preview',
                    },
                    ja: {
                        'memory.characterSelection.frail_younger_sister.name': '病弱な妹',
                        'memory.characterSelection.previewLabel': '声のプレビュー',
                    },
                };
                const options = (
                    fallbackOrOptions && typeof fallbackOrOptions === 'object' && !Array.isArray(fallbackOrOptions)
                ) ? fallbackOrOptions : null;
                const fallback = typeof fallbackOrOptions === 'string'
                    ? fallbackOrOptions
                    : (options && typeof options.defaultValue === 'string' ? options.defaultValue : key);
                return (translations[window.i18next.language] || {})[key] || fallback;
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))
    mock_page.evaluate("() => { window.CharacterPersonalityOnboarding.bootstrap(); }")

    expect(mock_page.locator(".character-personality-card-name")).to_have_text("Frail Little Sister")
    mock_page.locator("[data-testid='character-personality-preset-frail_younger_sister']").click()
    expect(mock_page.locator(".stage-two-subtitle")).to_have_text("Frail Little Sister")

    mock_page.evaluate(
        """
        () => {
            window.i18next.language = 'ja';
            window.dispatchEvent(new CustomEvent('localechange'));
        }
        """
    )

    expect(mock_page.locator(".stage-two-subtitle")).to_have_text("病弱な妹")
    expect(mock_page.locator(".stage-two-title")).to_have_text("声のプレビュー")
    expect(mock_page.locator(".character-personality-stage-one")).to_be_hidden()
    expect(mock_page.locator(".character-personality-stage-two")).to_be_visible()
    mock_page.wait_for_function(
        """
        () => window.__requestLog.some((entry) => {
            const url = new URL(entry.url, window.location.origin);
            return url.pathname === '/api/characters/persona-presets'
                && url.searchParams.get('language') === 'ja';
        })
        """
    )


@pytest.mark.frontend
def test_onboarding_resolves_i18n_names_for_all_four_active_personas(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.i18next = { language: 'en' };
            const baseFetch = window.fetch;
            const ids = [
                'frail_younger_sister',
                'empathetic_older_sister',
                'sharp_tongued_junior',
                'chaotic_online_friend',
            ];
            window.fetch = async function(url, options) {
                const requestUrl = String(url);
                if (new URL(requestUrl, window.location.origin).pathname === '/api/characters/persona-presets') {
                    window.__requestLog.push({ url: requestUrl, method: 'GET', body: null });
                    return new Response(JSON.stringify({
                        success: true,
                        presets: ids.map((id) => ({
                            preset_id: id,
                            display_name: id,
                            summary_fallback: id,
                            preview_line: id,
                            profile: {},
                        })),
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    });
                }
                return baseFetch(url, options);
            };
            const names = {
                'memory.characterSelection.frail_younger_sister.name': 'Frail Little Sister',
                'memory.characterSelection.empathetic_older_sister.name': 'Understanding Older Sister',
                'memory.characterSelection.sharp_tongued_junior.name': 'Sharp-Tongued Junior',
                'memory.characterSelection.chaotic_online_friend.name': 'Chaotic Online Friend',
            };
            window.t = function(key, fallbackOrOptions) {
                const fallback = typeof fallbackOrOptions === 'string'
                    ? fallbackOrOptions
                    : (fallbackOrOptions && fallbackOrOptions.defaultValue) || key;
                return names[key] || fallback;
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))
    mock_page.evaluate("() => { window.CharacterPersonalityOnboarding.bootstrap(); }")

    expect(mock_page.locator(".character-personality-card-name")).to_have_text([
        "Frail Little Sister",
        "Understanding Older Sister",
        "Sharp-Tongued Junior",
        "Chaotic Online Friend",
    ])


@pytest.mark.frontend
def test_settings_uses_i18n_copy_for_warning_and_user_visible_text(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            window.t = function(key, fallbackOrOptions) {
                const translations = {
                    'memory.characterSelection.settingsEyebrow': 'Persona retune',
                    'memory.characterSelection.settingsTitle': 'Let me switch into a new little vibe for you.',
                    'memory.characterSelection.settingsHint': 'I will only override this character\\'s active personality, promise.',
                    'memory.characterSelection.currentCharacter': 'Current character: {{name}}',
                    'memory.characterSelection.stageOneIntro': 'Pick the mood first, then listen to how I sound, nya.',
                    'memory.characterSelection.contextWarning': 'Heads up, nya: switching my personality clears this character\\'s recent chat context.',
                    'memory.characterSelection.frail_younger_sister.name': 'Frail Little Sister',
                    'memory.characterSelection.frail_younger_sister.desc': 'Asks you to stay, then worries she was too clingy.',
                    'memory.characterSelection.frail_younger_sister.previewLine': 'Stay with me a little longer. I will be quiet.',
                    'memory.characterSelection.previewLabel': 'Voice preview',
                    'memory.characterSelection.previewLead': 'If you pick {{name}} for me, this is how I will sound.',
                    'memory.characterSelection.frail_younger_sister.profileSummary': 'A gentle adult younger-sister figure who finds the courage to ask you to stay.',
                    'memory.characterSelection.frail_younger_sister.hiddenRule': 'She accepts refusal immediately and never uses health or guilt as leverage.',
                    'memory.characterSelection.detailSpeechHabits': 'Speaking habits',
                    'memory.characterSelection.detailHobbies': 'Favorite moods',
                    'memory.characterSelection.detailBoundaries': 'Hard boundaries',
                    'memory.characterSelection.frail_younger_sister.speechHabits': 'soft hesitant requests / asks once / accepts refusal',
                    'memory.characterSelection.frail_younger_sister.hobbies': 'warm drinks / blankets / resting together',
                    'memory.characterSelection.frail_younger_sister.boundaries': 'repeated pleading / illness leverage / emotional coercion',
                    'memory.characterSelection.back': 'Pick again',
                    'memory.characterSelection.confirmGreeting': 'Use this vibe',
                    'memory.characterSelection.skip': 'Maybe later',
                };
                const options = (
                    fallbackOrOptions && typeof fallbackOrOptions === 'object' && !Array.isArray(fallbackOrOptions)
                ) ? fallbackOrOptions : null;
                const fallback = typeof fallbackOrOptions === 'string'
                    ? fallbackOrOptions
                    : (options && typeof options.defaultValue === 'string' ? options.defaultValue : key);
                const template = Object.prototype.hasOwnProperty.call(translations, key)
                    ? translations[key]
                    : fallback;
                return String(template).replace(/{{\\s*(\\w+)\\s*}}/g, (_, name) => {
                    if (options && Object.prototype.hasOwnProperty.call(options, name)) {
                        return String(options[name]);
                    }
                    return '';
                });
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        async () => {
            await window.CharacterPersonalityOnboarding.openFromSettings('小天');
        }
        """
    )

    settings_preset_url = mock_page.evaluate(
        """
        () => window.__requestLog.find((entry) => (
            new URL(entry.url, window.location.origin).pathname === '/api/characters/persona-presets'
        )).url
        """
    )
    assert parse_qs(urlparse(settings_preset_url).query).get("include_legacy") == ["true"]

    expect(mock_page.locator("[data-role='eyebrow']")).to_have_text("Persona retune")
    expect(mock_page.locator("[data-role='title']")).to_have_text("Let me switch into a new little vibe for you.")
    expect(mock_page.locator("[data-role='hint']")).to_have_count(0)
    expect(mock_page.locator(".character-personality-intro")).to_have_count(0)
    expect(mock_page.locator("[data-testid='character-personality-warning']:visible")).to_have_text(
        "Heads up, nya: switching my personality clears this character's recent chat context."
    )
    expect(mock_page.locator("[data-testid='character-personality-skip']")).to_have_text("Maybe later")

    mock_page.locator("[data-testid='character-personality-preset-frail_younger_sister']").click()
    expect(mock_page.locator("[data-testid='character-personality-warning']:visible")).to_have_text(
        "Heads up, nya: switching my personality clears this character's recent chat context."
    )
    expect(mock_page.locator("[data-testid='character-personality-back']")).to_have_text("Pick again")
    expect(mock_page.locator("[data-testid='character-personality-confirm']")).to_have_text("Use this vibe")


@pytest.mark.frontend
def test_onboarding_uses_dynamic_character_name_and_split_detail_pills(mock_page: Page):
    _bootstrap_page(mock_page)
    mock_page.evaluate("() => { window.universalTutorialManager.isTutorialRunning = false; }")
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))

    mock_page.evaluate(
        """
        () => {
            window.CharacterPersonalityOnboarding.bootstrap();
        }
        """
    )

    expect(mock_page.locator(".cph-badge")).to_have_text("小天")

    mock_page.locator("[data-testid='character-personality-preset-frail_younger_sister']").click()

    expect(mock_page.locator("#previewTitleBadge")).to_have_text("病弱妹妹")
    expect(mock_page.locator(".preview-avatar")).to_have_text("小天")

    speech_pills = mock_page.locator("#detailSpeechHabits .detail-pill")
    expect(speech_pills).to_have_count(2)
    expect(speech_pills.nth(0)).to_have_text("短句轻声")
    expect(speech_pills.nth(1)).to_have_text("偶尔停顿")

    hobby_pills = mock_page.locator("#detailAtmosphere .detail-pill")
    expect(hobby_pills).to_have_count(2)
    expect(hobby_pills.nth(0)).to_have_text("热饮")
    expect(hobby_pills.nth(1)).to_have_text("毛毯")


@pytest.mark.frontend
def test_onboarding_persona_grid_is_two_columns_on_desktop_and_one_on_mobile(mock_page: Page):
    mock_page.set_viewport_size({"width": 1280, "height": 768})
    _bootstrap_page(mock_page)
    mock_page.evaluate(
        """
        () => {
            window.universalTutorialManager.isTutorialRunning = false;
            const originalFetch = window.fetch;
            window.fetch = async function(url, options) {
                if (new URL(String(url), window.location.origin).pathname === '/api/characters/persona-presets') {
                    const ids = [
                        'frail_younger_sister',
                        'empathetic_older_sister',
                        'sharp_tongued_junior',
                        'chaotic_online_friend',
                    ];
                    return new Response(JSON.stringify({
                        success: true,
                        presets: ids.map((presetId, index) => ({
                            preset_id: presetId,
                            display_name: `人格${index + 1}`,
                            summary_fallback: '简短的人格介绍文字',
                            preview_line: '这是一句用于检查紧凑布局的开口预览。',
                            profile: {'性格原型': `人格${index + 1}`},
                        })),
                    }), {status: 200, headers: {'Content-Type': 'application/json'}});
                }
                return originalFetch(url, options);
            };
        }
        """
    )
    mock_page.add_style_tag(path=str(PROJECT_ROOT / "static" / "css" / "character_personality_onboarding.css"))
    mock_page.add_script_tag(path=str(PROJECT_ROOT / "static" / "js" / "character_personality_onboarding.js"))
    mock_page.evaluate("() => { window.CharacterPersonalityOnboarding.bootstrap(); }")

    expect(mock_page.locator(".character-personality-card")).to_have_count(4)
    desktop_columns = mock_page.locator(".character-personality-grid").evaluate(
        "element => getComputedStyle(element).gridTemplateColumns.split(' ').length"
    )
    assert desktop_columns == 2
    desktop_fit = mock_page.evaluate(
        """
        () => {
            const shell = document.querySelector('.character-personality-shell');
            const body = document.querySelector('.character-personality-body');
            const actions = document.querySelector('.character-personality-actions');
            return {
                actionsBottom: actions.getBoundingClientRect().bottom,
                viewportHeight: window.innerHeight,
                shellClientHeight: shell.clientHeight,
                shellScrollHeight: shell.scrollHeight,
                shellOverflow: getComputedStyle(shell).overflow,
                bodyOverflowY: getComputedStyle(body).overflowY,
            };
        }
        """
    )
    layout_tolerance_px = 4
    assert desktop_fit["actionsBottom"] <= desktop_fit["viewportHeight"] + layout_tolerance_px
    assert desktop_fit["shellScrollHeight"] <= desktop_fit["shellClientHeight"] + layout_tolerance_px
    assert desktop_fit["shellOverflow"] == "hidden"
    assert desktop_fit["bodyOverflowY"] == "auto"

    def assert_scroll_stays_inside_shell() -> None:
        scroll_metrics = mock_page.evaluate(
            """
            () => {
                const shell = document.querySelector('.character-personality-shell');
                const body = document.querySelector('.character-personality-body');
                const shellRect = shell.getBoundingClientRect();
                const bodyRect = body.getBoundingClientRect();
                body.scrollTop = body.scrollHeight;

                return {
                    viewportHeight: window.innerHeight,
                    shellTop: shellRect.top,
                    shellBottom: shellRect.bottom,
                    bodyTop: bodyRect.top,
                    bodyBottom: bodyRect.bottom,
                    shellClientHeight: shell.clientHeight,
                    shellScrollHeight: shell.scrollHeight,
                    bodyClientHeight: body.clientHeight,
                    bodyScrollHeight: body.scrollHeight,
                    bodyScrollTop: body.scrollTop,
                };
            }
            """
        )
        assert scroll_metrics["bodyScrollHeight"] > scroll_metrics["bodyClientHeight"]
        assert scroll_metrics["bodyScrollTop"] > 0
        assert scroll_metrics["shellScrollHeight"] <= (
            scroll_metrics["shellClientHeight"] + layout_tolerance_px
        )
        assert scroll_metrics["shellTop"] >= -layout_tolerance_px
        assert scroll_metrics["shellBottom"] <= (
            scroll_metrics["viewportHeight"] + layout_tolerance_px
        )
        assert scroll_metrics["bodyTop"] >= (
            scroll_metrics["shellTop"] - layout_tolerance_px
        )
        assert scroll_metrics["bodyBottom"] <= (
            scroll_metrics["shellBottom"] + layout_tolerance_px
        )

    mock_page.set_viewport_size({"width": 1280, "height": 520})
    assert_scroll_stays_inside_shell()

    mock_page.set_viewport_size({"width": 820, "height": 900})
    tablet_columns = mock_page.locator(".character-personality-grid").evaluate(
        "element => getComputedStyle(element).gridTemplateColumns.split(' ').length"
    )
    assert tablet_columns == 2

    mock_page.set_viewport_size({"width": 680, "height": 900})
    mobile_columns = mock_page.locator(".character-personality-grid").evaluate(
        "element => getComputedStyle(element).gridTemplateColumns.split(' ').length"
    )
    assert mobile_columns == 1
    assert_scroll_stays_inside_shell()


@pytest.mark.frontend
def test_character_panel_exposes_personality_actions(mock_page: Page, running_server: str):
    mock_page.goto(f"{running_server}/character_card_manager")
    mock_page.wait_for_load_state("networkidle")
    mock_page.wait_for_selector("body")

    mock_page.evaluate(
        """
        () => {
            const host = document.createElement('div');
            host.id = 'personality-panel-host';
            document.body.appendChild(host);

            buildCatgirlDetailForm('测试角色', {
                '档案名': '测试角色',
                '昵称': '测试',
                '_reserved': {
                    'persona_override': {
                        'preset_id': 'frail_younger_sister',
                        'profile': {
                            '性格原型': '病弱妹妹'
                        }
                    }
                }
            }, false, host);
        }
        """
    )

    expect(mock_page.locator("[data-testid='character-personality-select']")).to_be_visible()
    expect(mock_page.locator("[data-testid='character-personality-clear']")).to_be_visible()


@pytest.mark.frontend
def test_character_panel_personality_select_opens_onboarding(mock_page: Page, running_server: str):
    mock_page.goto(f"{running_server}/character_card_manager")
    mock_page.wait_for_load_state("networkidle")
    mock_page.wait_for_selector("body")

    mock_page.evaluate(
        """
        () => {
            window.__openedPersonalityFor = '';
            window.CharacterPersonalityOnboarding = {
                openFromSettings(characterName) {
                    window.__openedPersonalityFor = characterName;
                }
            };

            const host = document.createElement('div');
            host.id = 'personality-panel-host-open';
            document.body.appendChild(host);

            buildCatgirlDetailForm('测试角色', {
                '档案名': '测试角色',
                '昵称': '测试',
            }, false, host);
        }
        """
    )

    mock_page.locator("[data-testid='character-personality-select']").click()
    # It opens once the card's queued saves have settled.
    mock_page.wait_for_function("() => window.__openedPersonalityFor === '测试角色'")


@pytest.mark.frontend
def test_new_character_panel_disables_personality_select_until_saved(mock_page: Page, running_server: str):
    mock_page.goto(f"{running_server}/character_card_manager")
    mock_page.wait_for_load_state("networkidle")
    mock_page.wait_for_selector("body")

    mock_page.evaluate(
        """
        () => {
            window.__openedPersonalityFor = '';
            window.CharacterPersonalityOnboarding = {
                openFromSettings(characterName) {
                    window.__openedPersonalityFor = characterName;
                }
            };

            const host = document.createElement('div');
            host.id = 'personality-panel-host-new';
            document.body.appendChild(host);

            buildCatgirlDetailForm(null, {
                '档案名': '',
                '昵称': '',
            }, true, host);
        }
        """
    )

    select_button = mock_page.locator("[data-testid='character-personality-select']")
    expect(select_button).to_be_visible()
    expect(select_button).to_be_disabled()

    select_button.click(force=True)
    assert mock_page.evaluate("() => window.__openedPersonalityFor") == ""


@pytest.mark.frontend
def test_character_panel_close_removes_personality_update_listener(mock_page: Page, running_server: str):
    mock_page.goto(f"{running_server}/character_card_manager")
    mock_page.wait_for_load_state("networkidle")
    mock_page.wait_for_selector("body")

    fetch_count = mock_page.evaluate(
        """
        async () => {
            window.cancelWorkshopPreviewLoads = () => {};
            window.disposeWorkshopVrm = async () => {};
            window.disposeWorkshopMmd = async () => {};
            window.destroyLive2DPreviewContext = async () => {};

            let personaSelectionFetches = 0;
            const originalFetch = window.fetch.bind(window);
            window.fetch = async function(url, options) {
                const requestUrl = String(url);
                if (requestUrl.includes('/api/characters/character/') && requestUrl.endsWith('/persona-selection')) {
                    personaSelectionFetches += 1;
                    return new Response(JSON.stringify({
                        success: true,
                        selection: { mode: 'default', preset_id: '', profile: {} }
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    });
                }
                return originalFetch(url, options);
            };

            const overlay = document.createElement('div');
            overlay.className = 'catgirl-panel-overlay active';
            const wrapper = document.createElement('div');
            wrapper.className = 'catgirl-panel-wrapper';
            const host = document.createElement('div');
            host.id = 'personality-panel-host-close';
            wrapper.appendChild(host);
            overlay.appendChild(wrapper);
            document.body.appendChild(overlay);

            buildCatgirlDetailForm('测试角色', {
                '档案名': '测试角色',
                '昵称': '测试',
            }, false, host);

            await closeCatgirlPanel();

            window.dispatchEvent(new CustomEvent('neko:character-personality-updated', {
                detail: { characterName: '测试角色', presetId: 'frail_younger_sister' }
            }));

            await new Promise(resolve => setTimeout(resolve, 50));
            return personaSelectionFetches;
        }
        """
    )

    assert fetch_count == 0


@pytest.mark.frontend
def test_character_panel_close_drops_late_personality_refresh_callback(mock_page: Page, running_server: str):
    mock_page.goto(f"{running_server}/character_card_manager")
    mock_page.wait_for_load_state("networkidle")
    mock_page.wait_for_selector("body")

    result = mock_page.evaluate(
        """
        async () => {
            window.cancelWorkshopPreviewLoads = () => {};
            window.disposeWorkshopVrm = async () => {};
            window.disposeWorkshopMmd = async () => {};
            window.destroyLive2DPreviewContext = async () => {};

            let resolveFetch;
            let personaSelectionFetches = 0;
            const originalFetch = window.fetch.bind(window);
            window.fetch = function(url, options) {
                const requestUrl = String(url);
                if (requestUrl.includes('/api/characters/character/') && requestUrl.endsWith('/persona-selection')) {
                    personaSelectionFetches += 1;
                    return new Promise((resolve) => {
                        resolveFetch = () => resolve(new Response(JSON.stringify({
                            success: true,
                            selection: { mode: 'default', preset_id: '', profile: {} }
                        }), {
                            status: 200,
                            headers: { 'Content-Type': 'application/json' },
                        }));
                    });
                }
                return originalFetch(url, options);
            };

            const overlay = document.createElement('div');
            overlay.className = 'catgirl-panel-overlay active';
            const wrapper = document.createElement('div');
            wrapper.className = 'catgirl-panel-wrapper';
            const host = document.createElement('div');
            host.id = 'personality-panel-host-race';
            wrapper.appendChild(host);
            overlay.appendChild(wrapper);
            document.body.appendChild(overlay);

            buildCatgirlDetailForm('测试角色', {
                '档案名': '测试角色',
                '昵称': '测试',
            }, false, host);

            window.dispatchEvent(new CustomEvent('neko:character-personality-updated', {
                detail: { characterName: '测试角色', presetId: 'frail_younger_sister' }
            }));

            await new Promise(resolve => setTimeout(resolve, 20));
            await closeCatgirlPanel();
            resolveFetch();
            await new Promise(resolve => setTimeout(resolve, 80));

            window.dispatchEvent(new CustomEvent('neko:character-personality-updated', {
                detail: { characterName: '测试角色', presetId: 'frail_younger_sister' }
            }));
            await new Promise(resolve => setTimeout(resolve, 50));

            return {
                personaSelectionFetches,
                hostConnected: host.isConnected,
            };
        }
        """
    )

    assert result["personaSelectionFetches"] == 1
    assert result["hostConnected"] is False
