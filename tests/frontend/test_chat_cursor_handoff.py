"""Exercise desktop tutorial cursor handoffs through the real interpage relay."""

import pytest
from playwright.sync_api import Page

from tests.frontend.test_home_prompt_flow import _bootstrap_page, _YUI_DIRECTOR_SCRIPTS
from tests.static_app_parts import add_migrated_domain_bundle

pytestmark = pytest.mark.frontend


@pytest.fixture
def chat(mock_page: Page) -> Page:
    _bootstrap_page(
        mock_page,
        setup_js="""
        window.history.pushState({}, '', '/chat');
        window.__NEKO_MULTI_WINDOW__ = true;
        window.lanlan_config = { lanlan_name: 'first' };
        window.localStorage.setItem('yuiGuidePcOverlayRunId', 'run-1');
        window.cursorPatches = [];
        window.nekoTutorialOverlay = {
            getWindowMetricsSync: () => ({
                bounds: { x: 100, y: 50, width: 1200, height: 800 },
                contentBounds: { x: 100, y: 50, width: 1200, height: 800 },
                zoomFactor: 1,
            }),
            update: async ({ payload }) => {
                if (payload.cursor) window.cursorPatches.push(payload.cursor);
                return { ok: true };
            },
            begin: async () => ({ ok: true }),
            clear: async () => ({ ok: true }),
        };
        document.body.innerHTML = '<div id="react-chat-window-shell" ' +
            'style="position:fixed;left:600px;top:400px;width:240px;height:160px"></div>';
        window.handoff = (fields = {}) => localStorage.setItem(
            'neko_yui_guide_external_chat_cursor_screen_point_v1',
            JSON.stringify({
                x: -680, y: 530, at: Date.now(), source: 'home-director-handoff',
                tutorialRunId: 'run-1', lanlan_name: 'first', terminal_pid: 'pet',
                ...fields
            })
        );
        window.relayCursor = (command = {}) => new Promise(resolve => {
            const start = window.cursorPatches.length;
            const payload = {
                action: 'yui_guide_set_chat_cursor', kind: 'window', effect: 'move',
                tutorialRunId: 'run-1', timestamp: Date.now(), ...command
            };
            window.addEventListener('message', function received(event) {
                if (event.data?.payload?.timestamp !== payload.timestamp) return;
                window.removeEventListener('message', received);
                requestAnimationFrame(() => resolve(window.cursorPatches.slice(start).at(-1)));
            });
            window.postMessage({ __nekoTutorialOverlayRelay: true, payload }, '*');
        });
        """,
        script_names=("app/app-interpage",),
    )
    add_migrated_domain_bundle(mock_page, "app-terminal-control")
    return mock_page


def test_screen_distance_controls_one_handoff_only(chat: Page):
    moves = chat.evaluate("""async () => {
        handoff();
        const first = await relayCursor();
        const repeat = await relayCursor();
        await relayCursor({ kind: '' });
        const afterHide = await relayCursor();
        await relayCursor({ kind: '' });
        handoff({ x: -2000 });
        const far = await relayCursor();
        return [first, repeat, afterHide, far];
    }""")
    assert (moves[0]["x"], moves[0]["y"]) == (820, 530)
    assert [move["durationMs"] for move in moves] == [1290, 0, 0, 1600]


@pytest.mark.parametrize("scenario", [
    "explicit-zero", "freeze", "click", "still", "reduced-motion",
    "expired", "invalid", "same-point", "other-source", "other-character",
    "other-browser-terminal", "readonly",
])
def test_ineligible_handoffs_do_not_introduce_motion(chat: Page, scenario: str):
    if scenario == "reduced-motion":
        chat.emulate_media(reduced_motion="reduce")
    move = chat.evaluate("""async scenario => {
        const options = {};
        const anchor = {};
        switch (scenario) {
            case 'explicit-zero': options.durationMs = 0; break;
            case 'freeze': options.freezePoint = true; break;
            case 'click': options.effect = 'click'; options.effectDurationMs = 420; break;
            case 'still': options.effect = ''; break;
            case 'expired': anchor.at = Date.now() - 30001; break;
            case 'invalid': anchor.x = null; break;
            case 'same-point': anchor.x = 821; break;
            case 'other-source': anchor.source = 'external-chat'; break;
            case 'other-character': anchor.lanlan_name = 'second'; break;
            case 'other-browser-terminal': window.__NEKO_MULTI_WINDOW__ = false; break;
            case 'readonly': window.nekoTerminalControl.isReadonly = () => true; break;
        }
        handoff(anchor);
        return relayCursor(options);
    }""", scenario)
    assert move["durationMs"] == 0
    if scenario == "click":
        assert move["effect"] == "click" and move["effectDurationMs"] == 420


@pytest.mark.parametrize("first_placement", [{}, {"durationMs": 0}])
def test_distinct_handoffs_within_one_clock_tick(chat: Page, first_placement: dict):
    durations = chat.evaluate("""async firstPlacement => {
        const realNow = Date.now;
        const tick = realNow();
        Date.now = () => tick;
        try {
            const moves = [];
            handoff();
            moves.push((await relayCursor(firstPlacement)).durationMs);
            await relayCursor({ kind: '' });
            moves.push((await relayCursor()).durationMs);
            await relayCursor({ kind: '' });
            handoff({ x: -2000 });
            moves.push((await relayCursor()).durationMs);
            await relayCursor({ kind: '' });
            moves.push((await relayCursor()).durationMs);
            return moves;
        } finally {
            Date.now = realNow;
        }
    }""", first_placement)
    assert durations == [first_placement.get("durationMs", 1290), 0, 1600, 0]


def test_handoff_consumed_on_previous_tick_cannot_replay_after_hide(chat: Page):
    durations = chat.evaluate("""async () => {
        const realNow = Date.now;
        let tick = realNow();
        Date.now = () => tick;
        try {
            handoff();
            const first = await relayCursor();
            await relayCursor({ kind: '' });
            tick += 1;
            const stale = await relayCursor();
            return [first.durationMs, stale.durationMs];
        } finally {
            Date.now = realNow;
        }
    }""")
    assert durations == [1290, 0]


def test_replacing_a_run_ignores_its_predecessors_unused_anchor(chat: Page):
    durations = chat.evaluate("""async () => {
        await relayCursor({ action: 'yui_guide_tutorial_lifecycle_started' });
        handoff();
        const next = { tutorialRunId: 'run-2' };
        await relayCursor({ ...next, action: 'yui_guide_tutorial_lifecycle_started' });
        const stale = await relayCursor(next);
        await relayCursor({ ...next, kind: '' });
        handoff(next);
        const fresh = await relayCursor(next);
        return [stale.durationMs, fresh.durationMs];
    }""")
    assert durations == [0, 1290]


def test_director_stamps_the_same_scope_as_its_cursor_command(mock_page: Page):
    _bootstrap_page(
        mock_page,
        setup_js="""
        window.__NEKO_MULTI_WINDOW__ = true;
        window.lanlan_config = { lanlan_name: 'first' };
        window.localStorage.setItem('yuiGuidePcOverlayRunId', 'run-1');
        """,
        script_names=("tutorial/yui-guide/overlay.js", *_YUI_DIRECTOR_SCRIPTS),
    )
    add_migrated_domain_bundle(mock_page, "app-terminal-control")
    result = mock_page.evaluate("""() => {
        const director = window.createYuiGuideDirector({ page: 'home' });
        director.cursor.showAt(720, 520);
        director.rememberExternalizedChatCursorHandoffPoint('window', 'move');
        return JSON.parse(localStorage.getItem('neko_yui_guide_external_chat_cursor_screen_point_v1'));
    }""")
    assert result["source"] == "home-director-handoff"
    assert result["tutorialRunId"] == "run-1"
    assert result["lanlan_name"] == "first"
    assert result["terminal_pid"]
