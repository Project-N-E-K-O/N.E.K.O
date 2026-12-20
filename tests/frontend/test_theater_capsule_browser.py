"""Verify Numeric v2 performance actually enters the existing React capsule and history panel."""  # noqa: DOCSTRING_CJK

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Page, Route, expect


@pytest.mark.frontend
def test_targeted_launch_only_claims_one_web_runtime(mock_page: Page, running_server: str):
    peer = mock_page.context.new_page()
    reads = []

    def handler(route: Route):
        path = route.request.url.split('?')[0]
        if path.endswith('/session/targeted-session'):
            reads.append(route.request.url)
            route.fulfill(status=200, content_type='application/json', body=json.dumps(
                _snapshot(revision=0, story_id='targeted-story', session_id='targeted-session')))
        elif path.endswith('/session/speak-block') or path.endswith('/session/release'):
            route.fulfill(status=200, content_type='application/json', body='{"ok":true,"audio_queued":false}')
        else:
            route.continue_()

    try:
        for page in (mock_page, peer):
            page.route('**/api/theater-numeric/**', handler)
            page.goto(f'{running_server}/chat', wait_until='domcontentloaded')
            page.wait_for_function('() => window.nekoTheaterRuntime && window.reactChatWindowHost')
        mock_page.evaluate("""() => {
            window.__hosts = [];
            window.__probeChannel = new BroadcastChannel('neko_page_channel');
            window.__probeChannel.onmessage = event => {
                if (event.data.action === 'theater:host-candidate' && event.data.probe_id === 'test-probe')
                    window.__hosts.push(event.data.runtime_host_id);
            };
            window.__probeChannel.postMessage({schema:'neko.theater.interpage.v1',
                action:'theater:host-probe',probe_id:'test-probe'});
        }""")
        mock_page.wait_for_function('() => window.__hosts.length === 2')
        mock_page.evaluate("""() => window.__probeChannel.postMessage({schema:'neko.theater.interpage.v1',
            action:'theater:launch-request',launch_id:'targeted-launch',runtime_host_id:window.__hosts.sort()[0],
            story_id:'targeted-story',session_id:'targeted-session',revision:0})""")
        for _ in range(100):
            states = [page.evaluate('window.nekoTheaterRuntime.getState()') for page in (mock_page, peer)]
            if any(state['phase'] == 'awaiting_player' for state in states):
                break
            mock_page.wait_for_timeout(20)
        assert sum(state['active'] for state in states) == 1
        assert len(reads) == 2  # One preflight and one claim, both by the selected owner.
    finally:
        peer.close()


@pytest.mark.frontend
@pytest.mark.parametrize('page_path', ['/', '/chat'])
def test_recovery_is_not_injected_and_generated_suggestions_submit_normally(mock_page: Page, running_server: str, page_path):
    calls = []
    snapshot = _snapshot(revision=1)
    snapshot.update(suggested_inputs=['先看看周围。'], invitation_recovery_available=True)

    def handler(route: Route):
        path = route.request.url.split('?')[0]
        payload = snapshot
        if path.endswith('/session/input'):
            calls.append(json.loads(route.request.post_data or '{}'))
            record = {'revision': 2, 'input_text': '先看看周围。',
                      'performance': '周围保持安静。', 'suggested_inputs': ['我再观察一下。']}
            payload = _snapshot(revision=2, performance_history=[record])
            payload.update(performance=record, suggested_inputs=record['suggested_inputs'])
        elif path.endswith('/session/speak-block') or path.endswith('/session/release'):
            payload = {'ok': True, 'audio_queued': False}
        route.fulfill(status=200, content_type='application/json', body=json.dumps(payload, ensure_ascii=False))

    mock_page.route('**/api/theater-numeric/**', handler)
    mock_page.route('**/api/seven-day-tutorial/state', lambda route: route.fulfill(
        status=200, content_type='application/json', body=json.dumps({
            'success': True, 'initialized': True, 'revision': 1,
            'state': {'completedRounds': list(range(1, 8))}})))
    mock_page.route('**/api/characters/persona-onboarding-state', lambda route: route.fulfill(
        status=200, content_type='application/json', body=json.dumps({
            'success': True, 'state': {'status': 'completed'}})))
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    # This test exercises the capsule's own suggestion buttons. With the curtain
    # enabled the choices move to the stage as soon as its scripts finish loading.
    mock_page.add_init_script("window.localStorage.setItem('neko.galCurtain.enabled', 'off')")
    mock_page.goto(f'{running_server}{page_path}', wait_until='domcontentloaded')
    mock_page.wait_for_function('() => window.nekoTheaterRuntime && window.reactChatWindowHost')
    mock_page.evaluate("""() => {
        window.isMainUIHiddenByModelManager = () => false;
        document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
        window.postMessage({schema:'neko.theater.interpage.v1', action:'theater:launch-request',
            launch_id:'reinvite-launch', story_id:'capsule-browser-story',
            session_id:'capsule-browser-session', revision:1}, window.location.origin);
    }""")
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'")
    label = mock_page.evaluate("() => { const value = window.i18next && window.i18next.t('theater.reinvite'); return value && value !== 'theater.reinvite' ? value : '重新邀请'; }")
    expect(mock_page.get_by_role('button', name=label, exact=True)).to_have_count(0)
    mock_page.get_by_role('button', name='先看看周围。', exact=True).click()
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().revision === 2")
    assert len(calls) == 1 and calls[0]['input_source'] == 'suggestion'
    assert calls[0]['message'] == '先看看周围。'


def _snapshot(
    *,
    revision: int,
    lifecycle_revision: int = 0,
    performance_history: list[dict] | None = None,
    story_id: str = "capsule-browser-story",
    session_id: str = "capsule-browser-session",
) -> dict:
    return {
        "ok": True,
        "story_title": "雨巷来信",
        "participants": {
            "player_name": "老谢",
            "catgirl_name": "小葵",
        },
        "story_intro": {
            "background": "雨夜的旧花店。",
            "player_identity": "你是归乡故人。",
            "catgirl_identity": "小葵是花店主人。",
        },
        "scene": {
            "id": "mainline_01",
            "chapter": "第一章",
            "summary": "旧信仍在桌上。",
            "terminal": False,
            "ending": None,
            "node_turn_count": revision,
            "min_turns": 1,
        },
        "suggested_inputs": ["把旧信递给她", "问她这些年过得好吗"],
        "session": {
            "session_id": session_id,
            "story_package_id": story_id,
            "revision": revision,
            "lifecycle_revision": lifecycle_revision,
            "status": "active",
            "opening_performance": {
                "scene_narration": "雨落在花店檐角。",
                "performance": "你终于回来了。",
                "suggested_inputs": [],
            },
            "performance_history": performance_history or [],
        },
    }


@pytest.mark.frontend
@pytest.mark.parametrize('page_path', ['/', '/chat'])
def test_playback_has_no_expand_button_and_still_yields_to_player_input(mock_page: Page, running_server: str, page_path):
    calls = []
    records = []
    text = '这段已经提交的对白可以立即完整显示。' * 12

    def handler(route: Route):
        path = route.request.url.split('?')[0]
        if path.endswith('/session/speak-block'):
            body = json.loads(route.request.post_data or '{}')
            payload = {'ok': True, 'audio_queued': True, 'speech_id': body['playback_request_id']}
        elif path.endswith('/session/release'):
            payload = {'ok': True}
        elif path.endswith('/session/input'):
            body = json.loads(route.request.post_data or '{}')
            calls.append(body)
            record = {'revision': len(calls) + 1, 'input_text': body['message'], 'performance': text,
                      'suggested_inputs': ['继续。']}
            records.append(record)
            payload = _snapshot(revision=len(calls) + 1, performance_history=records)
            payload['performance'] = record
        else:
            payload = _snapshot(revision=1)
        route.fulfill(status=200, content_type='application/json', body=json.dumps(payload, ensure_ascii=False))

    mock_page.route('**/api/theater-numeric/**', handler)
    mock_page.route('**/api/seven-day-tutorial/state', lambda route: route.fulfill(
        status=200, content_type='application/json', body=json.dumps({
            'success': True, 'initialized': True, 'revision': 1,
            'state': {'completedRounds': list(range(1, 8))}})))
    mock_page.route('**/api/characters/persona-onboarding-state', lambda route: route.fulfill(
        status=200, content_type='application/json', body='{"success":true,"state":{"status":"completed"}}'))
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f'{running_server}{page_path}', wait_until='domcontentloaded')
    mock_page.wait_for_function('() => window.nekoTheaterRuntime && window.reactChatWindowHost')
    mock_page.evaluate("""() => {
        window.isMainUIHiddenByModelManager = () => false;
        document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
        window.postMessage({schema:'neko.theater.interpage.v1', action:'theater:launch-request',
            launch_id:'playback-controls', story_id:'capsule-browser-story',
            session_id:'capsule-browser-session', revision:1}, window.location.origin);
    }""")
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'")
    composer = mock_page.locator('.composer-input:visible')
    composer.fill('开始这一轮。')
    composer.press('Enter')
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'performing'")
    expect(composer).to_be_editable()
    composer.fill('边听边写的草稿。')
    skip = mock_page.locator('[data-compact-hit-region-id="history:theater-skip-playback"]')
    expect(skip).to_have_count(0)
    expect(composer).to_have_value('边听边写的草稿。')
    assert len(calls) == 1

    composer.press('Enter')
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'performing' && window.nekoTheaterRuntime.getState().revision === 3")
    composer.fill('打断播放后再继续。')
    composer.press('Enter')
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().revision === 4")
    assert [body['base_revision'] for body in calls] == [1, 2, 3]
    assert calls[-1]['message'] == '打断播放后再继续。'
    assert mock_page.evaluate('(text) => window.nekoTheaterRuntime.getState().history.filter(row => row.text === text).length', text) == 2
    mock_page.evaluate("window.nekoTheaterRuntime.clear('test-cleanup')")


@pytest.mark.frontend
def test_theater_capsule_drops_ordinary_reply_preview_on_takeover(
    mock_page: Page,
    running_server: str,
):
    """When theater owns the capsule, do not continue displaying the neko's previous normal-chat reply."""  # noqa: DOCSTRING_CJK

    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function("() => !!window.reactChatWindowHost")
    mock_page.evaluate(
        """() => {
            window.isMainUIHiddenByModelManager = () => false;
            document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
            window.reactChatWindowHost.openWindow();
        }"""
    )
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost.isMounted && window.reactChatWindowHost.isMounted()"
    )
    mock_page.evaluate(
        """() => {
            window.reactChatWindowHost.setChatSurfaceMode('compact');
            window.reactChatWindowHost.setCompactChatState('default');
            window.reactChatWindowHost.setMessages([{
                id: 'ordinary-assistant-before-theater',
                role: 'assistant',
                author: 'Neko',
                blocks: [{ type: 'text', text: '进入小剧场前的旧回复' }],
                status: 'streaming'
            }]);
        }"""
    )
    mock_page.wait_for_function(
        """() => {
            const text = document.querySelector('.compact-chat-capsule-text')?.textContent || '';
            return text.length >= 2 && '进入小剧场前的旧回复'.startsWith(text);
        }"""
    )
    ordinary_preview = mock_page.locator(".compact-chat-capsule-text").text_content() or ""

    mock_page.evaluate(
        """() => window.reactChatWindowHost.setViewProps({
            chatSurfaceMode: 'compact',
            compactChatState: 'default',
            composerDisabled: true,
            theaterPresentation: {
                active: true,
                phase: 'loading',
                history: [],
                suggestedInputs: []
            }
        })"""
    )

    expect(mock_page.locator(".compact-chat-capsule-button")).to_be_visible()
    expect(mock_page.locator(".compact-chat-capsule-text")).not_to_contain_text(
        ordinary_preview
    )
    # Takeover changes only current presentation duties; ordinary chat remains in host history for restoration after theater exit.
    assert mock_page.evaluate(
        """() => window.reactChatWindowHost.getState().messages.some(
            (message) => message.id === 'ordinary-assistant-before-theater'
        )"""
    ) is True


@pytest.mark.frontend
@pytest.mark.parametrize('cancel_opening', [False, True])
def test_runtime_enters_theater_loading_before_start_model_response(
    mock_page: Page,
    running_server: str,
    cancel_opening: bool,
):
    """The main app first shows preparation and owns the request, keeping the script-selection window from waiting for model responses."""  # noqa: DOCSTRING_CJK

    pending: dict[str, Route] = {}

    def handler(route: Route) -> None:
        if route.request.url.split("?", 1)[0].endswith("/api/theater-numeric/session/start"):
            pending["start"] = route
            return
        if route.request.url.split('?')[0].endswith('/session/end'):
            pending['end'] = route
            payload = _snapshot(revision=0)
            payload['session']['status'] = 'ended'
            route.fulfill(status=200, content_type='application/json', body=json.dumps(payload))
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f"{running_server}/chat", wait_until="domcontentloaded")
    mock_page.wait_for_function("() => window.nekoTheaterRuntime && window.reactChatWindowHost")
    mock_page.evaluate(
        """() => {
            window.__startReady = [];
            window.__startReadyChannel = new BroadcastChannel('neko_page_channel');
            window.__startReadyChannel.onmessage = event => {
                if (event.data.action === 'theater:start-ready') window.__startReady.push(event.data);
            };
            window.postMessage({
                schema: 'neko.theater.interpage.v1',
                action: 'theater:start-request',
                launch_id: 'fast-start-launch',
                story_id: 'capsule-browser-story',
                story_title: '雨巷来信',
                session_id: 'capsule-browser-session',
                character_id: 'character:test',
                replace_existing: false
            }, window.location.origin);
        }"""
    )

    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'loading'")
    mock_page.wait_for_function("() => window.__startReady.length === 1")
    state = mock_page.evaluate("window.nekoTheaterRuntime.getState()")
    assert state["active"] is True
    expect(mock_page.locator(".focus-thinking-history-row .focus-thinking-dot")).to_have_count(3)
    assert state["storyTitle"] == "雨巷来信"
    assert state["history"][0]["id"] == "opening-loading-capsule-browser-session"
    for _ in range(50):
        if 'start' in pending:
            break
        mock_page.wait_for_timeout(20)
    assert "start" in pending
    assert mock_page.evaluate(
        "window.sessionStorage.getItem('neko.theater.numeric.v2.capsule-pointer.v1')"
    ) is None

    payload = json.loads(pending["start"].request.post_data or "{}")
    assert payload == {
        "story_id": "capsule-browser-story",
        "session_id": "capsule-browser-session",
        "character_id": "character:test",
        "replace_existing": False,
    }
    if cancel_opening:
        mock_page.evaluate("() => window.nekoTheaterRuntime.clear('cancel-opening')")
    pending["start"].fulfill(
        status=200,
        content_type="application/json",
        body=json.dumps(_snapshot(revision=0), ensure_ascii=False),
    )
    if cancel_opening:
        for _ in range(50):
            if 'end' in pending:
                break
            mock_page.wait_for_timeout(20)
        assert 'end' in pending
        assert json.loads(pending['end'].request.post_data)['session_id'] == 'capsule-browser-session'
        assert mock_page.evaluate('window.nekoTheaterRuntime.getState().active') is False
        expect(mock_page.locator('.focus-thinking-history-row')).to_have_count(0)
        return
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'",
        timeout=10000,
    )
    assert mock_page.evaluate(
        "window.nekoTheaterRuntime.getState().history.some(entry => entry.id.startsWith('opening-loading-'))"
    ) is False


@pytest.mark.frontend
@pytest.mark.parametrize('page_path', ['/', '/chat'])
@pytest.mark.parametrize('fails', [False, True])
def test_waiting_bubble_and_free_input_hint_follow_the_real_turn(
    mock_page: Page, running_server: str, page_path, fails,
):
    pending = {}

    def handler(route: Route):
        path = route.request.url.split('?')[0]
        if path.endswith('/session/input'):
            pending['input'] = route
            return
        payload = (_snapshot(revision=1) if path.endswith('/session/capsule-browser-session')
                   else {'ok': True, 'audio_queued': False})
        route.fulfill(status=200, content_type='application/json', body=json.dumps(payload))

    mock_page.route('**/api/theater-numeric/**', handler)
    mock_page.route('**/api/seven-day-tutorial/state', lambda route: route.fulfill(
        status=200, content_type='application/json', body=json.dumps({
            'success': True, 'initialized': True, 'revision': 1,
            'state': {'completedRounds': list(range(1, 8))}})))
    mock_page.route('**/api/characters/persona-onboarding-state', lambda route: route.fulfill(
        status=200, content_type='application/json', body=json.dumps({
            'success': True, 'state': {'status': 'completed'}})))
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f'{running_server}{page_path}', wait_until='domcontentloaded')
    mock_page.wait_for_function('() => window.nekoTheaterRuntime && window.reactChatWindowHost')
    mock_page.evaluate("""() => {
        window.isMainUIHiddenByModelManager = () => false;
        document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
        window.postMessage({schema:'neko.theater.interpage.v1', action:'theater:launch-request',
            launch_id:'waiting-launch', story_id:'capsule-browser-story',
            session_id:'capsule-browser-session', revision:1}, window.location.origin);
    }""")
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'")
    if mock_page.locator('.composer-input:visible').count() == 0:
        mock_page.locator('.compact-chat-capsule-button').click()
    text_input = mock_page.locator('.composer-input:visible')
    text_input.fill('我想知道旧信的来历。')
    text_input.press('Enter')
    dots = mock_page.locator('.focus-thinking-history-row .focus-thinking-dot')
    expect(dots).to_have_count(3)
    expect(dots.first).to_be_visible()
    assert dots.evaluate_all('(nodes) => nodes.map(n => getComputedStyle(n).animationDelay)') == ['0s', '0.18s', '0.36s']
    assert dots.first.evaluate('(n) => getComputedStyle(n).animationName') == 'focus-thinking-dot-pulse'
    expect(mock_page.locator('.compact-chat-capsule-button')).to_be_disabled()
    mock_page.wait_for_function('() => window.nekoTheaterRuntime.getState().phase === "evaluating"')
    assert 'input' in pending
    if fails:
        payload = {'ok': False, 'reason': 'numeric_v2_actor_timeout'}
    else:
        record = {'revision': 2, 'input_text': '我想知道旧信的来历。',
                  'performance': '是你母亲留下的。', 'suggested_inputs': []}
        payload = _snapshot(revision=2, performance_history=[record])
        payload.update(performance=record, suggested_inputs=[])
    pending['input'].fulfill(status=200, content_type='application/json', body=json.dumps(payload))
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'")
    expect(dots).to_have_count(0)
    hint = mock_page.evaluate("() => window.i18next.t('theater.freeInputHint')")
    if mock_page.locator('.composer-input:visible').count() == 0:
        if not fails:
            # 字幕态的字在玻璃里那一行（.compact-chat-capsule-text），整条透明按钮只带读屏名字
            expect(mock_page.locator('.compact-chat-capsule-text')).to_have_text(hint)
        mock_page.locator('.compact-chat-capsule-button').click()
    if fails:
        expect(text_input).not_to_have_attribute('placeholder', hint)
        expect(text_input).to_have_value('我想知道旧信的来历。')
    else:
        expect(text_input).to_have_attribute('placeholder', hint)
        expect(text_input).to_have_value('')
        expect(mock_page.locator('.composer-galgame-option')).to_have_count(0)
        text_input.fill('我愿意听。')
        expect(text_input).to_have_value('我愿意听。')
    mock_page.evaluate("() => window.nekoTheaterRuntime.clear('test-complete')")
    expect(dots).to_have_count(0)
    expect(mock_page.get_by_placeholder(hint, exact=True)).to_have_count(0)


@pytest.mark.frontend
@pytest.mark.parametrize('same_id', [True, False])
def test_start_replaces_retired_session_in_real_capsule(mock_page: Page, running_server: str, same_id: bool):
    requests = []

    def handler(route: Route):
        if not route.request.url.split('?')[0].endswith('/session/start'):
            route.continue_()
            return
        payload = json.loads(route.request.post_data)
        requests.append(payload)
        result = _snapshot(revision=0)
        if len(requests) == 1:
            result['resumed'] = True
            result['session']['status'] = 'ended'
            result['session']['ended_reason'] = 'cancelled_start'
        else:
            result['session']['session_id'] = payload['session_id']
        route.fulfill(json=result)

    mock_page.route('**/api/theater-numeric/**', handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f'{running_server}/chat', wait_until='domcontentloaded')
    mock_page.wait_for_function('() => window.nekoTheaterRuntime && window.reactChatWindowHost')
    requested_id = 'capsule-browser-session' if same_id else 'new-capsule-session'
    mock_page.evaluate("""sessionId => window.postMessage({schema:'neko.theater.interpage.v1',
        action:'theater:start-request', launch_id:'retired-start', story_id:'capsule-browser-story',
        story_title:'雨巷来信', session_id:sessionId, character_id:'character:test', replace_existing:false},
        window.location.origin)""", requested_id)
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'", timeout=15000)
    assert len(requests) == 2
    assert requests[1]['replace_existing'] is True
    assert requests[1]['session_id'] != 'capsule-browser-session'
    assert mock_page.evaluate('window.nekoTheaterRuntime.getState().sessionStatus') == 'active'
    assert mock_page.evaluate('window.nekoTheaterRuntime.getState().sessionId') == requests[1]['session_id']


@pytest.mark.frontend
@pytest.mark.parametrize('setting', ['花店柜台旁的旧信', '轨道站舷窗外的星图'])
def test_opening_prefix_does_not_delay_first_dialogue(mock_page: Page, running_server: str, setting):
    """Preserve the full long opening prefix without typewriter output blocking the first dialogue sentence and TTS request."""  # noqa: DOCSTRING_CJK

    snapshot = _snapshot(revision=0)
    narration = f'{setting}映着微光。' * 8
    action = '（整理手边的物件，抬头看向你）'
    snapshot['session']['opening_performance'] = {
        'scene_narration': narration,
        'performance': action + '欢迎回来。',
        'suggested_inputs': [],
    }
    speech = []

    def handler(route: Route):
        if route.request.url.split('?')[0].endswith('/session/start'):
            route.fulfill(json=snapshot)
        elif route.request.url.split('?')[0].endswith('/session/speak-block'):
            speech.append(json.loads(route.request.post_data))
            route.fulfill(json={'ok': False})
        else:
            route.continue_()

    mock_page.route('**/api/theater-numeric/**', handler)
    mock_page.add_init_script("localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f'{running_server}/chat', wait_until='domcontentloaded')
    mock_page.wait_for_function('() => window.nekoTheaterRuntime && window.reactChatWindowHost?.isMounted()')
    with mock_page.expect_response('**/session/start'):
        mock_page.evaluate("""() => window.postMessage({
            schema: 'neko.theater.interpage.v1', action: 'theater:start-request',
            launch_id: 'opening-prefix', story_id: 'capsule-browser-story',
            session_id: 'capsule-browser-session', character_id: 'character:test',
            replace_existing: false
        }, location.origin)""")
    dialogue = mock_page.locator(
        '[data-compact-export-history-message-id^="theater:opening-performance-"] .compact-export-history-content'
    ).filter(has_text='欢迎')
    expect(dialogue).to_be_visible(timeout=1500)
    expect(dialogue).to_contain_text(action)
    expect(mock_page.locator(
        '[data-compact-export-history-message-id^="theater:opening-performance-"] .compact-export-history-content'
    ).filter(has_text=setting)).to_contain_text(narration)
    assert len(speech) == 1
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'")


@pytest.mark.frontend
def test_theater_capsule_reasserts_composer_visibility_on_active_render(
    mock_page: Page,
    running_server: str,
):
    """After an external goodbye state hides input, the next theater render must immediately show it again."""  # noqa: DOCSTRING_CJK

    def handler(route: Route) -> None:
        path = route.request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/capsule-browser-session"):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(_snapshot(revision=0), ensure_ascii=False),
            )
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime"
    )
    mock_page.evaluate(
        """() => {
            window.isMainUIHiddenByModelManager = () => false;
            document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
            window.reactChatWindowHost.openWindow();
            window.postMessage({
                schema: 'neko.theater.interpage.v1',
                action: 'theater:launch-request',
                launch_id: 'composer-visibility-launch',
                launch_action: 'continue',
                story_id: 'capsule-browser-story',
                session_id: 'capsule-browser-session',
                revision: 0
            }, window.location.origin);
        }"""
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'"
    )

    mock_page.evaluate(
        """() => {
            window.reactChatWindowHost.setGoodbyeComposerHidden(true, 'review-regression');
            window.reactChatWindowHost.setHomeTutorialInteractionLocked(false, 'review-fixture');
            window.reactChatWindowHost.setHomeTutorialInputLocked(false, 'review-fixture');
            window.dispatchEvent(new Event('localechange'));
        }"""
    )
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost.getState().goodbyeComposerHidden === false"
    )
    expect(mock_page.locator(".composer-input")).to_be_visible()


@pytest.mark.frontend
def test_theater_capsule_stops_ordinary_voice_before_launch(
    mock_page: Page,
    running_server: str,
):
    """Before theater takeover, stop pending normal voice preparation and reject microphone restarts while active."""  # noqa: DOCSTRING_CJK

    def handler(route: Route) -> None:
        path = route.request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/capsule-browser-session"):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(_snapshot(revision=0), ensure_ascii=False),
            )
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f"{running_server}/chat", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime"
        " && window.appAudioCapture && window.appWebSocket && window.appState"
    )
    mock_page.evaluate(
        """() => {
            window.__theaterVoiceStopEvents = [];
            window.appState.voiceStartPending = true;
            window.appState.voiceSessionStartEpoch = 7;
            window.isMicStarting = true;
            const originalCancelPendingSessionStart = window.cancelPendingSessionStart;
            window.cancelPendingSessionStart = (reason) => {
                window.__theaterVoiceStopEvents.push('cancel-pending');
                originalCancelPendingSessionStart(reason);
            };
            window.appAudioCapture.stopMicCapture = async () => {
                window.__theaterVoiceStopEvents.push('stop-capture');
            };
            const originalSend = window.appWebSocket.send.bind(window.appWebSocket);
            window.appWebSocket.send = (payload) => {
                if (payload && payload.action === 'pause_session') {
                    window.__theaterVoiceStopEvents.push('pause-session');
                    return;
                }
                return originalSend(payload);
            };
            window.postMessage({
                schema: 'neko.theater.interpage.v1',
                action: 'theater:launch-request',
                launch_id: 'voice-stop-launch',
                launch_action: 'continue',
                story_id: 'capsule-browser-story',
                session_id: 'capsule-browser-session',
                revision: 0
            }, window.location.origin);
        }"""
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'"
    )

    assert mock_page.evaluate("() => window.__theaterVoiceStopEvents") == [
        "cancel-pending",
        "stop-capture",
        "pause-session",
    ]
    assert mock_page.evaluate("() => window.appState.voiceSessionStartEpoch") == 8
    assert mock_page.evaluate("() => window.appState.voiceStartPending") is False
    assert mock_page.evaluate("() => window.isMicStarting") is False
    assert mock_page.evaluate("() => window.startMicCapture()") is False


@pytest.mark.frontend
@pytest.mark.parametrize("language", ["zh-CN", "en"])
@pytest.mark.parametrize("disconnected", [False, True], ids=["rejected", "disconnected"])
def test_theater_capsule_restores_committed_turn_after_end_failure(
    mock_page: Page,
    running_server: str,
    language: str,
    disconnected: bool,
):
    """If ending fails during typewriter playback, restore the complete body and recommended input."""  # noqa: DOCSTRING_CJK

    performance = "（她把旧信压在桌角）这封信我一直没有拆开，因为我想等你回来亲手确认最后一页。"
    turn = {
        "revision": 1,
        "input_text": "把旧信递给她",
        "performance": performance,
        "suggested_inputs": ["请她一起拆开", "先问这些年发生了什么"],
    }

    def fulfill(route: Route, payload: dict) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )

    def handler(route: Route) -> None:
        path = route.request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/capsule-browser-session"):
            fulfill(route, _snapshot(revision=0))
            return
        if path.endswith("/api/theater-numeric/session/input"):
            payload = _snapshot(revision=1, performance_history=[turn])
            payload["suggested_inputs"] = turn["suggested_inputs"]
            payload["performance"] = turn
            fulfill(route, payload)
            return
        if path.endswith("/api/theater-numeric/session/end"):
            if disconnected:
                route.abort("connectionrefused")
            else:
                fulfill(route, {"ok": False, "reason": "numeric_end_failed"})
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    # This case checks the capsule's suggestions. An active curtain owns the choices instead.
    mock_page.add_init_script("window.localStorage.setItem('neko.galCurtain.enabled', 'off')")
    mock_page.route(
        "**/api/config/steam_language",
        lambda route: route.fulfill(json={"success": True, "uiLanguage": language}),
    )
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime && window.i18n?.isInitialized"
    )
    assert mock_page.evaluate("() => window.i18n.language") == language
    mock_page.evaluate(
        """() => {
            window.isMainUIHiddenByModelManager = () => false;
            document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
            window.reactChatWindowHost.openWindow();
            window.openOrFocusWindow = () => null;
            window.showConfirm = (_message, _title, options) => {
                if (typeof options.onResolve === 'function') options.onResolve(true);
                return Promise.resolve(true);
            };
            window.postMessage({
                schema: 'neko.theater.interpage.v1',
                action: 'theater:launch-request',
                launch_id: 'end-failure-restore-launch',
                launch_action: 'continue',
                story_id: 'capsule-browser-story',
                session_id: 'capsule-browser-session',
                revision: 0
            }, window.location.origin);
        }"""
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'"
    )
    mock_page.evaluate(
        "() => window.nekoTheaterRuntime.handleComposerSubmit('把旧信递给她')"
    )
    mock_page.wait_for_function(
        """() => window.nekoTheaterRuntime.getState().history.some((entry) =>
            entry.status === 'streaming' && entry.text.length > 0
        )"""
    )
    mock_page.evaluate(
        "() => { window.__failedEndResult = null; window.nekoTheaterRuntime.requestEnd().then((value) => { window.__failedEndResult = value; }); }"
    )
    mock_page.wait_for_function(
        "() => window.__failedEndResult === false"
        " && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'"
    )

    state = mock_page.evaluate("() => window.nekoTheaterRuntime.getState()")
    assert all(entry.get("status") != "streaming" for entry in state["history"])
    assert state["history"][-1]["text"] == performance
    assert state["suggestedInputs"] == turn["suggested_inputs"]
    expect(mock_page.locator(".composer-galgame-option")).to_have_count(2)
    # A rejected end must not be reported as a lost connection, or vice versa.
    error_key = "theater.endConnectionFailed" if disconnected else "theater.endStateFailed"
    expected_error = mock_page.evaluate("key => window.t(key)", error_key)
    assert expected_error and expected_error != error_key
    assert state["errorMessage"] == expected_error
    expect(mock_page.locator(".compact-theater-history-error")).to_have_text(expected_error)


@pytest.mark.frontend
@pytest.mark.parametrize('turn_before_preview', [False, True])
def test_theater_capsule_ignores_late_turn_after_launching_another_session(
    mock_page: Page,
    running_server: str,
    turn_before_preview: bool,
):
    """After switching from pending turn A to B, late responses for A may remain only on the server."""  # noqa: DOCSTRING_CJK

    pending_input: dict[str, Route] = {}
    pending_preview: dict[str, Route] = {}

    def fulfill(route: Route, payload: dict) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )

    def handler(route: Route) -> None:
        request = route.request
        path = request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/session-a"):
            fulfill(route, _snapshot(revision=0, story_id="story-a", session_id="session-a"))
            return
        if path.endswith("/api/theater-numeric/session/session-b"):
            if turn_before_preview and not pending_preview.get('released'):
                pending_preview['route'] = route
                return
            fulfill(route, _snapshot(revision=0, story_id="story-b", session_id="session-b"))
            return
        if path.endswith("/api/theater-numeric/session/input"):
            pending_input["route"] = route
            return
        if path.endswith("/api/theater-numeric/session/speak-block"):
            fulfill(route, {"ok": True, "audio_queued": False})
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime"
    )
    mock_page.evaluate(
        """() => {
            window.isMainUIHiddenByModelManager = () => false;
            document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
            window.reactChatWindowHost.openWindow();
            window.postMessage({
                schema: 'neko.theater.interpage.v1', action: 'theater:launch-request',
                launch_id: 'launch-a', launch_action: 'continue',
                story_id: 'story-a', session_id: 'session-a', revision: 0
            }, window.location.origin);
        }"""
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().sessionId === 'session-a'"
        " && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'"
    )
    mock_page.evaluate(
        "() => window.nekoTheaterRuntime.handleComposerSubmit('A 的待处理输入')"
    )
    for _ in range(50):
        if "route" in pending_input:
            break
        mock_page.wait_for_timeout(20)
    assert "route" in pending_input

    mock_page.evaluate(
        """() => window.postMessage({
            schema: 'neko.theater.interpage.v1', action: 'theater:launch-request',
            launch_id: 'launch-b', launch_action: 'continue',
            story_id: 'story-b', session_id: 'session-b', revision: 0
        }, window.location.origin)"""
    )
    if not turn_before_preview:
        mock_page.wait_for_function(
            "() => window.nekoTheaterRuntime.getState().sessionId === 'session-b'"
            " && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'"
        )
    late_turn = {
        "revision": 1,
        "input_text": "A 的待处理输入",
        "performance": "这是不应显示在 B 中的 A 回复。",
        "suggested_inputs": [],
    }
    late_payload = _snapshot(
        revision=1,
        performance_history=[late_turn],
        story_id="story-a",
        session_id="session-a",
    )
    late_payload["performance"] = late_turn
    fulfill(pending_input["route"], late_payload)
    if turn_before_preview:
        for _ in range(50):
            if 'route' in pending_preview:
                break
            mock_page.wait_for_timeout(20)
        assert 'route' in pending_preview
        mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().revision === 1")
        pending_preview['released'] = True
        fulfill(pending_preview['route'], _snapshot(revision=0, story_id='story-b', session_id='session-b'))
        mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().sessionId === 'session-b'"
                                    " && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'")
    mock_page.wait_for_timeout(200)

    state = mock_page.evaluate("() => window.nekoTheaterRuntime.getState()")
    assert state["storyId"] == "story-b"
    assert state["sessionId"] == "session-b"
    assert state["revision"] == 0
    assert all("不应显示" not in item.get("text", "") for item in state["history"])


@pytest.mark.frontend
def test_theater_capsule_ignores_late_launch_snapshot(
    mock_page: Page,
    running_server: str,
):
    """A late snapshot from an earlier start must not overwrite a subsequently started Session."""  # noqa: DOCSTRING_CJK

    pending_launch: dict[str, Route] = {}

    def fulfill(route: Route, payload: dict) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )

    def handler(route: Route) -> None:
        path = route.request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/session-a"):
            pending_launch["route"] = route
            return
        if path.endswith("/api/theater-numeric/session/session-b"):
            fulfill(route, _snapshot(revision=0, story_id="story-b", session_id="session-b"))
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime"
    )
    mock_page.evaluate(
        """() => {
            window.isMainUIHiddenByModelManager = () => false;
            document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
            window.reactChatWindowHost.openWindow();
            window.postMessage({
                schema: 'neko.theater.interpage.v1', action: 'theater:launch-request',
                launch_id: 'late-launch-a', launch_action: 'continue',
                story_id: 'story-a', session_id: 'session-a', revision: 0
            }, window.location.origin);
        }"""
    )
    for _ in range(50):
        if "route" in pending_launch:
            break
        mock_page.wait_for_timeout(20)
    assert "route" in pending_launch

    mock_page.evaluate(
        """() => window.postMessage({
            schema: 'neko.theater.interpage.v1', action: 'theater:launch-request',
            launch_id: 'latest-launch-b', launch_action: 'continue',
            story_id: 'story-b', session_id: 'session-b', revision: 0
        }, window.location.origin)"""
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().sessionId === 'session-b'"
        " && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'"
    )

    fulfill(
        pending_launch["route"],
        _snapshot(revision=0, story_id="story-a", session_id="session-a"),
    )
    mock_page.wait_for_timeout(200)

    state = mock_page.evaluate("() => window.nekoTheaterRuntime.getState()")
    assert state["active"] is True
    assert state["storyId"] == "story-b"
    assert state["sessionId"] == "session-b"
    assert state["phase"] == "awaiting_player"


@pytest.mark.frontend
def test_theater_capsule_rejects_stale_launch_without_replacing_active_runtime(
    mock_page: Page,
    running_server: str,
):
    """Starting the same Session at an older revision must not clear healthy performance or interrupt current audio."""  # noqa: DOCSTRING_CJK

    turn = {
        "revision": 1,
        "input_text": "把旧信递给她",
        "performance": "（她接过旧信）这一页，我们一起看。",
        "suggested_inputs": ["请她拆开信封"],
    }
    session_requests = []

    def handler(route: Route) -> None:
        path = route.request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/session-a"):
            session_requests.append(path)
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    _snapshot(
                        revision=1,
                        performance_history=[turn],
                        story_id="story-a",
                        session_id="session-a",
                    ),
                    ensure_ascii=False,
                ),
            )
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime"
    )
    mock_page.evaluate(
        """() => {
            window.isMainUIHiddenByModelManager = () => false;
            document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
            window.reactChatWindowHost.openWindow();
            window.postMessage({
                schema: 'neko.theater.interpage.v1', action: 'theater:launch-request',
                launch_id: 'healthy-launch', launch_action: 'continue',
                story_id: 'story-a', session_id: 'session-a', revision: 1
            }, window.location.origin);
        }"""
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().revision === 1"
        " && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'"
    )
    before = mock_page.evaluate("() => window.nekoTheaterRuntime.getState()")

    mock_page.evaluate(
        """() => {
            window.__theaterAudioClears = 0;
            window.appAudioPlayback = {
                clearAudioQueueWithoutDecoderReset: () => { window.__theaterAudioClears += 1; }
            };
            window.postMessage({
                schema: 'neko.theater.interpage.v1', action: 'theater:launch-request',
                launch_id: 'stale-launch', launch_action: 'continue',
                story_id: 'story-a', session_id: 'session-a', revision: 0
            }, window.location.origin);
        }"""
    )
    mock_page.wait_for_timeout(200)

    after = mock_page.evaluate("() => window.nekoTheaterRuntime.getState()")
    assert after["active"] is True
    assert after["storyId"] == "story-a"
    assert after["sessionId"] == "session-a"
    assert after["revision"] == 1
    assert after["phase"] == "awaiting_player"
    assert after["history"] == before["history"]
    assert len(session_requests) == 3  # Initial preflight + claim, then the rejected stale preflight.
    assert mock_page.evaluate("() => window.__theaterAudioClears") == 0


@pytest.mark.frontend
def test_theater_capsule_ignores_pointer_restore_superseded_by_launch(
    mock_page: Page,
    running_server: str,
):
    """A late startup-pointer snapshot must not overwrite a new Session subsequently started from script selection."""  # noqa: DOCSTRING_CJK

    pending_pointer: dict[str, Route] = {}

    def fulfill(route: Route, payload: dict) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )

    def handler(route: Route) -> None:
        path = route.request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/session-a"):
            pending_pointer["route"] = route
            return
        if path.endswith("/api/theater-numeric/session/session-b"):
            fulfill(
                route,
                _snapshot(revision=0, story_id="story-b", session_id="session-b"),
            )
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script(
        """window.sessionStorage.setItem(
            'neko.theater.numeric.v2.capsule-pointer.v1',
            JSON.stringify({story_id: 'story-a', session_id: 'session-a'})
        );
        window.localStorage.setItem('neko_tutorial_settings', 'seen');"""
    )
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime"
    )
    for _ in range(50):
        if "route" in pending_pointer:
            break
        mock_page.wait_for_timeout(20)
    assert "route" in pending_pointer

    mock_page.evaluate(
        """() => window.postMessage({
            schema: 'neko.theater.interpage.v1', action: 'theater:launch-request',
            launch_id: 'pointer-superseding-launch', launch_action: 'continue',
            story_id: 'story-b', session_id: 'session-b', revision: 0
        }, window.location.origin)"""
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().sessionId === 'session-b'"
        " && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'"
    )
    fulfill(
        pending_pointer["route"],
        _snapshot(revision=0, story_id="story-a", session_id="session-a"),
    )
    mock_page.wait_for_timeout(200)

    state = mock_page.evaluate("() => window.nekoTheaterRuntime.getState()")
    pointer = mock_page.evaluate(
        "() => JSON.parse(window.sessionStorage.getItem('neko.theater.numeric.v2.capsule-pointer.v1'))"
    )
    assert state["storyId"] == "story-b"
    assert state["sessionId"] == "session-b"
    assert state["phase"] == "awaiting_player"
    assert {key: pointer[key] for key in ('story_id', 'session_id')} == {"story_id": "story-b", "session_id": "session-b"}
    assert pointer['chat_surface_mode'] == 'full'


@pytest.mark.frontend
def test_theater_capsule_does_not_restore_persisted_pointer_after_app_restart(
    mock_page: Page,
    running_server: str,
):
    """Legacy persistent pointers must not automatically enter theater on a new app run after complete exit."""  # noqa: DOCSTRING_CJK

    session_requests: list[str] = []

    def handler(route: Route) -> None:
        path = route.request.url.split("?", 1)[0]
        if "/api/theater-numeric/session/" in path:
            session_requests.append(path)
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script(
        """window.localStorage.setItem(
            'neko.theater.numeric.v2.capsule-pointer.v1',
            JSON.stringify({story_id: 'old-story', session_id: 'old-session'})
        );
        window.localStorage.setItem('neko_tutorial_settings', 'seen');"""
    )
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime"
    )
    mock_page.wait_for_timeout(200)

    state = mock_page.evaluate("() => window.nekoTheaterRuntime.getState()")
    assert state["active"] is False
    assert state["phase"] == "inactive"
    assert session_requests == []


@pytest.mark.frontend
def test_desktop_pet_relays_restart_to_the_visible_compact_chat_runtime(
    mock_page: Page,
    running_server: str,
):
    """When the desktop main app receives restart, the separate capsule window alone must play/display the opening."""  # noqa: DOCSTRING_CJK

    speak_blocks: list[int] = []

    def fulfill(route: Route, payload: dict) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )

    def handler(route: Route) -> None:
        request = route.request
        path = request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/capsule-browser-session"):
            fulfill(route, _snapshot(revision=0))
            return
        if path.endswith("/api/theater-numeric/session/speak-block"):
            body = json.loads(request.post_data or "{}")
            speak_blocks.append(body["block_index"])
            fulfill(route, {"ok": True, "audio_queued": False})
            return
        route.continue_()

    context = mock_page.context
    context.route("**/api/theater-numeric/**", handler)
    context.add_init_script(
        """(() => {
            if (location.protocol === 'about:') return;
            window.__NEKO_MULTI_WINDOW__ = true;
            const originalUserAgent = window.navigator.userAgent;
            Object.defineProperty(window.navigator, 'userAgent', {
                configurable: true,
                get: () => originalUserAgent + ' Electron'
            });
            window.localStorage.setItem('neko_tutorial_settings', 'seen');
        })();"""
    )
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    chat_page = context.new_page()
    try:
        # The desktop shell forwards the pet socket to the chat renderer. Keep
        # this browser fixture from opening a second, read-only terminal.
        chat_page.route_web_socket("**/ws/**", lambda _socket: None)
        chat_page.goto(f"{running_server}/chat", wait_until="domcontentloaded")
        mock_page.wait_for_function("() => window.nekoTheaterRuntime")
        chat_page.wait_for_function(
            "() => window.nekoTheaterRuntime && window.reactChatWindowHost"
        )
        chat_page.evaluate("() => window.reactChatWindowHost.openWindow()")

        mock_page.evaluate(
            """() => window.postMessage({
                schema: 'neko.theater.interpage.v1',
                action: 'theater:launch-request',
                launch_id: 'desktop-restart-relay',
                launch_action: 'restart',
                story_id: 'capsule-browser-story',
                session_id: 'capsule-browser-session',
                revision: 0
            }, window.location.origin)"""
        )

        chat_page.wait_for_function(
            "() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'",
            timeout=10000,
        )
        history = chat_page.locator(".compact-export-history-anchor")
        expect(history).to_contain_text("雨落在花店檐角。")
        expect(history).to_contain_text("你终于回来了。")
        assert mock_page.evaluate(
            "() => window.nekoTheaterRuntime.getState().active"
        ) is False
        assert speak_blocks == [1]
    finally:
        chat_page.close()


@pytest.mark.frontend
def test_theater_capsule_ignores_end_confirmation_after_session_switch(
    mock_page: Page,
    running_server: str,
):
    """Late confirmation for an old Session must not end a new Session entered while confirmation was pending."""  # noqa: DOCSTRING_CJK

    end_requests: list[dict] = []

    def fulfill(route: Route, payload: dict) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )

    def handler(route: Route) -> None:
        request = route.request
        path = request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/session-a"):
            fulfill(route, _snapshot(revision=0, story_id="story-a", session_id="session-a"))
            return
        if path.endswith("/api/theater-numeric/session/session-b"):
            fulfill(route, _snapshot(revision=0, story_id="story-b", session_id="session-b"))
            return
        if path.endswith("/api/theater-numeric/session/end"):
            end_requests.append(json.loads(request.post_data or "{}"))
            fulfill(route, {"ok": False, "reason": "unexpected_end_request"})
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime"
    )
    mock_page.evaluate(
        """() => {
            window.isMainUIHiddenByModelManager = () => false;
            document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
            window.reactChatWindowHost.openWindow();
            window.postMessage({
                schema: 'neko.theater.interpage.v1', action: 'theater:launch-request',
                launch_id: 'end-confirm-a', launch_action: 'continue',
                story_id: 'story-a', session_id: 'session-a', revision: 0
            }, window.location.origin);
        }"""
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().sessionId === 'session-a'"
        " && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'"
    )
    mock_page.evaluate(
        """() => {
            window.__endSelectorOpenCalls = 0;
            window.openOrFocusWindow = () => {
                window.__endSelectorOpenCalls += 1;
                return null;
            };
            window.showConfirm = (_message, _title, options) => new Promise((resolve) => {
                window.__resolveOldEnd = () => {
                    if (typeof options.onResolve === 'function') options.onResolve(true);
                    resolve(true);
                };
            });
            window.__oldEndResult = null;
            window.nekoTheaterRuntime.requestEnd().then((value) => {
                window.__oldEndResult = value;
            });
        }"""
    )
    mock_page.wait_for_function("() => typeof window.__resolveOldEnd === 'function'")

    mock_page.evaluate(
        """() => window.postMessage({
            schema: 'neko.theater.interpage.v1', action: 'theater:launch-request',
            launch_id: 'end-confirm-b', launch_action: 'continue',
            story_id: 'story-b', session_id: 'session-b', revision: 0
        }, window.location.origin)"""
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().sessionId === 'session-b'"
        " && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'"
    )
    mock_page.evaluate("() => window.__resolveOldEnd()")
    mock_page.wait_for_function("() => window.__oldEndResult === false")

    state = mock_page.evaluate("() => window.nekoTheaterRuntime.getState()")
    assert state["storyId"] == "story-b"
    assert state["sessionId"] == "session-b"
    assert state["phase"] == "awaiting_player"
    assert end_requests == []
    assert mock_page.evaluate("() => window.__endSelectorOpenCalls") == 0


@pytest.mark.frontend
def test_theater_capsule_rebuilds_committed_history_after_idempotent_retry(
    mock_page: Page,
    running_server: str,
):
    """If commit succeeds but the response is lost, retry snapshots must restore the committed neko reply."""  # noqa: DOCSTRING_CJK

    input_ids: list[str] = []
    first_response_lost = {"value": False}
    turn = {
        "revision": 1,
        "input_text": "检查那封旧信",
        "performance": "（按住信角）纸张没有受潮，封口也还完整。",
        "suggested_inputs": ["问她信是谁留下的"],
    }

    def fulfill(route: Route, payload: dict) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )

    def handler(route: Route) -> None:
        request = route.request
        path = request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/capsule-browser-session"):
            fulfill(route, _snapshot(revision=0))
            return
        if path.endswith("/api/theater-numeric/session/speak-block"):
            fulfill(route, {"ok": True, "audio_queued": False})
            return
        if path.endswith("/api/theater-numeric/session/input"):
            body = json.loads(request.post_data or "{}")
            input_ids.append(body["client_turn_id"])
            if not first_response_lost["value"]:
                first_response_lost["value"] = True
                route.abort("connectionreset")
                return
            payload = _snapshot(revision=1, performance_history=[turn])
            payload["idempotent_replay"] = True
            fulfill(route, payload)
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime"
        " && typeof window.sendTextPayload === 'function'"
    )
    mock_page.evaluate(
        """() => {
            window.isMainUIHiddenByModelManager = () => false;
            document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
            window.reactChatWindowHost.openWindow();
            window.postMessage({
                schema: 'neko.theater.interpage.v1',
                action: 'theater:launch-request',
                launch_id: 'capsule-idempotent-launch',
                launch_action: 'continue',
                story_id: 'capsule-browser-story',
                session_id: 'capsule-browser-session',
                revision: 0
            }, window.location.origin);
        }"""
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'",
        timeout=10000,
    )

    # Startup translation hydration can briefly return an object; errors still
    # have to cross the React presentation contract as a string.
    mock_page.evaluate("""() => {
        const translate = window.t;
        window.t = (key, ...args) => key === 'theater.inputFailed' ? {} : translate(key, ...args);
    }""")
    mock_page.evaluate(
        "() => window.nekoTheaterRuntime.handleComposerSubmit('检查那封旧信')"
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'",
        timeout=10000,
    )
    mock_page.evaluate(
        "() => window.nekoTheaterRuntime.handleComposerSubmit('检查那封旧信')"
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().revision === 1"
        " && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'",
        timeout=10000,
    )

    history = mock_page.locator(".compact-export-history-anchor")
    expect(history.get_by_text("检查那封旧信", exact=True)).to_have_count(1)
    expect(history).to_contain_text("纸张没有受潮，封口也还完整。")
    assert len(input_ids) == 2
    assert input_ids[0] == input_ids[1]


@pytest.mark.frontend
@pytest.mark.parametrize("page_path", ["/", "/chat"])
def test_theater_capsule_keeps_chat_draft_and_speaks_dialogue_only(
    mock_page: Page,
    running_server: str,
    page_path: str,
):
    speak_blocks: list[int] = []
    speak_groups: list[list[int]] = []
    input_messages: list[str] = []
    end_messages: list[dict] = []
    end_fails = {"value": False}

    # Begin in normal chat and complete onboarding so tutorials/personality selection do not obstruct theater interaction.
    mock_page.route("**/api/seven-day-tutorial/state", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({
            "success": True, "initialized": True, "revision": 1,
            "state": {"completedRounds": list(range(1, 8))},
        }),
    ))
    mock_page.route("**/api/characters/persona-onboarding-state", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({
            "success": True, "state": {"status": "completed"},
        }),
    ))

    def fulfill(route: Route, payload: dict) -> None:
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))

    def handler(route: Route) -> None:
        request = route.request
        path = request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/capsule-browser-session"):
            fulfill(route, _snapshot(revision=0))
            return
        if path.endswith("/api/theater-numeric/session/speak-block"):
            body = json.loads(request.post_data or "{}")
            speak_blocks.append(body["block_index"])
            speak_groups.append(body["dialogue_block_indexes"])
            fulfill(route, {"ok": True, "audio_queued": False, "block_index": body["block_index"]})
            return
        if path.endswith("/api/theater-numeric/session/input"):
            body = json.loads(request.post_data or "{}")
            input_messages.append(body["message"])
            turn = {
                "revision": 1,
                "input_text": body["message"],
                "performance": (
                    "（她接过信，指尖停了一瞬）我一直替你收着。"
                    "这封信，我一次也没有拆开过。"
                    "（轻轻压住信角）还有一件事，我也想亲口告诉你。"
                ),
                "suggested_inputs": ["在窗边坐下"],
            }
            payload = _snapshot(revision=1, performance_history=[turn])
            payload["performance"] = turn
            fulfill(route, payload)
            return
        if path.endswith("/api/theater-numeric/session/end"):
            body = json.loads(request.post_data or "{}")
            end_messages.append(body)
            if end_fails["value"]:
                fulfill(route, {"ok": False, "reason": "numeric_end_failed"})
                return
            payload = _snapshot(revision=2)
            payload["session"]["status"] = "ended"
            payload["session"]["ended_reason"] = "user_exit"
            payload["end_receipt_id"] = "theater_end_capsule_browser"
            payload["archive_status"] = "pending"
            fulfill(route, payload)
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    # This test exercises the capsule's own suggestion buttons. With the curtain
    # enabled the choices move to the stage as soon as its scripts finish loading.
    mock_page.add_init_script("window.localStorage.setItem('neko.galCurtain.enabled', 'off')")
    mock_page.goto(f"{running_server}{page_path}", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime"
        " && window.appButtons && window.appChat && window.appState"
        " && typeof window.sendTextPayload === 'function'"
    )
    # External-resource probes in the shared frontend fixture may return 502 and leave an unrelated model-manager startup gate;
    # release that gate before opening the real React capsule host to verify theater bridging.
    mock_page.evaluate(
        """() => {
            window.isMainUIHiddenByModelManager = () => false;
            document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
        }"""
    )
    mock_page.evaluate("() => window.reactChatWindowHost.openWindow()")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost.isMounted && window.reactChatWindowHost.isMounted()"
        " && !!document.querySelector('#react-chat-window-root .app-shell')"
    )
    if mock_page.locator(".composer-input").count() == 0:
        mock_page.locator(".compact-chat-capsule-button").click()
    expect(mock_page.locator(".composer-input")).to_be_visible()
    mock_page.locator(".composer-input").fill("普通聊天草稿")
    mock_page.evaluate(
        """() => window.reactChatWindowHost.setComposerAttachments([{
            id: 'ordinary-chat-image',
            url: 'data:image/gif;base64,R0lGODlhAQABAAAAACw=',
            alt: '普通聊天图片'
        }])"""
    )
    expect(mock_page.locator(".composer-attachment-card")).to_have_count(1)

    mock_page.evaluate(
        """() => window.postMessage({
            schema: 'neko.theater.interpage.v1',
            action: 'theater:launch-request',
            launch_id: 'capsule-browser-launch',
            launch_action: 'start',
            story_id: 'capsule-browser-story',
            session_id: 'capsule-browser-session',
            revision: 0
        }, window.location.origin)"""
    )

    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'",
        timeout=10000,
    )
    assert mock_page.evaluate(
        "() => window.nekoTheaterRuntime.getState().ordinaryDraftRestore.text"
    ) == "普通聊天草稿"
    expect(mock_page.locator(".app-shell")).to_have_attribute("data-theater-active", "true")
    expect(mock_page.locator(".compact-export-history-anchor")).to_have_class(
        re.compile(r"\bis-theater-history\b")
    )
    history = mock_page.locator(".compact-export-history-anchor")
    assistant_messages = history.locator(".compact-export-history-message.is-assistant")
    system_messages = history.locator(".compact-export-history-message.is-system")
    expect(assistant_messages).to_have_count(1)
    expect(system_messages).to_have_count(1)
    expect(history).to_contain_text("雨落在花店檐角")
    expect(system_messages.first).to_contain_text("雨落在花店檐角。")
    expect(assistant_messages.first).to_contain_text("你终于回来了。")
    expect(assistant_messages.first.locator(".compact-export-history-author")).to_have_text("小葵")
    expect(system_messages.first).not_to_contain_text("（雨落在花店檐角。）")
    expect(history).not_to_contain_text("普通聊天草稿")
    expect(mock_page.locator(".composer-galgame-option")).to_have_count(2)
    expect(mock_page.locator(".composer-attachment-card")).to_have_count(0)
    expect(mock_page.locator(".composer-input")).to_have_value("")

    mock_page.evaluate(
        """() => {
            const host = window.reactChatWindowHost;
            const original = host.setViewProps.bind(host);
            window.__theaterHistoryStreamingSamples = [];
            host.setViewProps = (props) => {
                const history = props && props.theaterPresentation && props.theaterPresentation.history;
                const entry = Array.isArray(history) ? history[history.length - 1] : null;
                if (entry && entry.status === 'streaming' && entry.type === 'dialogue') {
                    window.__theaterHistoryStreamingSamples.push(entry.text);
                }
                return original(props);
            };
        }"""
    )
    # Dispatch clicks directly so Playwright actionability waits do not hide brief typewriter-output intermediate states.
    mock_page.locator(".composer-galgame-option").first.dispatch_event("click")
    expect(mock_page.locator(".composer-input")).to_have_value("")
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().revision === 1"
        " && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'",
        timeout=10000,
    )

    expect(history).to_contain_text("把旧信递给她")
    expect(history.get_by_text("把旧信递给她", exact=True)).to_have_count(1)
    expect(
        history.locator(".compact-export-history-message.is-user .compact-export-history-author").last
    ).to_have_text("老谢")
    expect(assistant_messages).to_have_count(2)
    expect(assistant_messages.nth(1).locator(".compact-export-history-author")).to_have_text("小葵")
    expect(assistant_messages.nth(1)).to_contain_text("（她接过信，指尖停了一瞬）")
    expect(assistant_messages.nth(1)).to_contain_text("我一直替你收着。")
    expect(assistant_messages.nth(1)).to_contain_text("这封信，我一次也没有拆开过。")
    expect(assistant_messages.nth(1)).to_contain_text("（轻轻压住信角）")
    expect(assistant_messages.nth(1)).to_contain_text("还有一件事，我也想亲口告诉你。")
    expect(system_messages).to_have_count(1)
    streaming_samples = mock_page.evaluate("() => window.__theaterHistoryStreamingSamples")
    visible_samples = [sample for sample in streaming_samples if sample]
    assert len(visible_samples) > 2
    assert len(visible_samples[0]) < len(visible_samples[-1])
    assert all(current.startswith(previous) for previous, current in zip(visible_samples, visible_samples[1:]))
    completed_state = mock_page.evaluate("() => window.nekoTheaterRuntime.getState()")
    assert completed_state["history"][-1]["status"] == "sent"
    assert input_messages == ["把旧信递给她"]
    assert speak_blocks == [1, 1]
    assert speak_groups == [[1], [1, 3]]

    mock_page.evaluate(
        """() => {
            window.__theaterEndConfirmCalls = [];
            window.__theaterSelectorOpenCalls = [];
            window.__theaterSelectorFocusCalls = 0;
            window.__theaterSelectorRestoreCalls = 0;
            window.__theaterSelectorOpenShouldFail = true;
            window.showConfirm = (message, title, options) => {
                window.__theaterEndConfirmCalls.push({ message, title, options });
                return Promise.resolve(false);
            };
            window.openOrFocusWindow = (url, name) => {
                window.__theaterOpenedSelector = { url, name };
                window.__theaterSelectorOpenCalls.push({ url, name });
                return window.__theaterSelectorOpenShouldFail ? null : {
                    closed: false,
                    focus: () => { window.__theaterSelectorFocusCalls += 1; },
                    postMessage: () => {}
                };
            };
            window.requestOpenedWindowRestore = () => {
                window.__theaterSelectorRestoreCalls += 1;
            };
        }"""
    )
    end_button = mock_page.locator(".compact-theater-history-header button")
    expect(end_button).to_have_attribute("data-compact-hit-region-id", "history:theater-end")
    expect(end_button).to_have_css("pointer-events", "auto")
    button_box = end_button.bounding_box()
    viewport = mock_page.viewport_size
    assert button_box is not None and viewport is not None
    assert 0 <= button_box["x"] < viewport["width"], (button_box, viewport)
    assert 0 <= button_box["y"] < viewport["height"], (button_box, viewport)

    # Cancelling confirmation must preserve the current Session without clearing history or calling the end endpoint.
    end_button.click()
    mock_page.wait_for_function("() => window.__theaterEndConfirmCalls.length === 1")
    assert mock_page.evaluate("() => window.nekoTheaterRuntime.getState().active") is True
    assert end_messages == []
    expect(mock_page.locator(".app-shell")).to_have_attribute("data-theater-active", "true")

    end_fails["value"] = True
    mock_page.evaluate(
        """() => {
            window.showConfirm = (message, title, options) => {
                window.__theaterEndConfirmCalls.push({ message, title, options });
                if (typeof options.onResolve === 'function') options.onResolve(true);
                return Promise.resolve(true);
            };
        }"""
    )
    end_button.click()
    expect(history.locator(".compact-theater-history-error")).to_contain_text(
        "当前演绎状态无法结束"
    )
    assert mock_page.evaluate("() => window.nekoTheaterRuntime.getState().active") is True
    expect(mock_page.locator(".app-shell")).to_have_attribute("data-theater-active", "true")
    assert len(mock_page.evaluate("() => window.__theaterSelectorOpenCalls")) == 1

    # Click again after the end request recovers; if the script page is blocked, retain read-only history and a 'Back to scripts' retry entry.
    end_fails["value"] = False
    end_button.click()
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'ended'")
    expect(history.locator(".compact-theater-history-error")).to_contain_text("剧本页面打开失败")
    expect(end_button).to_contain_text("返回剧本页")
    assert mock_page.evaluate("() => window.nekoTheaterRuntime.getState().active") is True

    mock_page.evaluate("() => { window.__theaterSelectorOpenShouldFail = false; }")
    end_button.click()
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().active === false")
    # Restoring the full host on the main page may remove the temporary attribute, while standalone chat retains false;
    # both DOM forms need only ensure theater styling is no longer true.
    assert mock_page.locator(".app-shell").get_attribute("data-theater-active") != "true"
    expect(mock_page.locator(".composer-input")).to_have_value("普通聊天草稿")
    expect(mock_page.locator(".composer-attachment-card")).to_have_count(1)
    assert end_messages == [{
        "story_id": "capsule-browser-story",
        "session_id": "capsule-browser-session",
        "base_revision": 1,
        "base_lifecycle_revision": 0,
    }, {
        "story_id": "capsule-browser-story",
        "session_id": "capsule-browser-session",
        "base_revision": 1,
        "base_lifecycle_revision": 0,
    }]
    confirm_calls = mock_page.evaluate("() => window.__theaterEndConfirmCalls")
    assert len(confirm_calls) == 3
    assert confirm_calls[0]["title"] == "结束演绎"
    assert confirm_calls[0]["options"]["cancelText"] == "取消"
    assert confirm_calls[1]["options"]["danger"] is True
    assert confirm_calls[2]["options"]["danger"] is True
    assert mock_page.evaluate("() => window.__theaterOpenedSelector") == {
        "url": "/theater?story_id=capsule-browser-story",
        "name": "neko_theater",
    }
    assert mock_page.evaluate("() => window.__theaterSelectorRestoreCalls") == 1
    assert mock_page.evaluate("() => window.__theaterSelectorFocusCalls") == 1


@pytest.mark.frontend
def test_theater_end_confirm_is_transparent_and_clickable(
    mock_page: Page,
    running_server: str,
):
    """The end-confirmation dialog must enter the transparent desktop window's native hit region."""  # noqa: DOCSTRING_CJK

    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && typeof window.showConfirm === 'function'"
    )
    mock_page.evaluate(
        """() => {
            window.isMainUIHiddenByModelManager = () => false;
            document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
            window.reactChatWindowHost.openWindow();
        }"""
    )
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost.isMounted && window.reactChatWindowHost.isMounted()"
        " && !!document.querySelector('#react-chat-window-root .app-shell')"
    )

    mock_page.evaluate(
        """() => {
            window.__theaterConfirmResult = 'pending';
            window.showConfirm('确定结束当前演绎吗？', '结束演绎', {
                okText: '确认',
                cancelText: '取消',
                danger: true,
                skin: 'theater'
            }).then((value) => {
                window.__theaterConfirmResult = value;
            });
        }"""
    )

    overlay = mock_page.locator(".modal-overlay-theater")
    dialog = mock_page.locator(".modal-dialog-theater")
    expect(overlay).to_be_visible()
    expect(dialog).to_be_visible()
    expect(overlay).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    expect(dialog).to_have_css("min-width", "320px")
    expect(dialog).to_be_focused()
    # The skin no longer paints its own colours: card and buttons follow the shared dialog rules
    # (static/css/neko-ui.css) in both themes, so the expected values are read from the design variables.
    read_tokens = """() => {
        const probe = document.createElement('div');
        document.body.appendChild(probe);
        const read = (name) => { probe.style.color = `var(${name})`; return getComputedStyle(probe).color; };
        const out = {
            surface: read('--nk-surface-solid'), ink: read('--nk-ink'), ink2: read('--nk-ink-2'),
            line: read('--nk-line-strong'), danger: read('--nk-danger'),
        };
        probe.remove();
        return out;
    }"""
    cancel = overlay.locator(".modal-btn-secondary")
    danger = overlay.locator(".modal-btn-danger")
    expect(cancel).to_have_class(re.compile(r"\bmodal-btn-ghost\b"))
    for theme in ("light", "dark"):
        mock_page.evaluate(
            "(theme) => { if (theme === 'dark') document.documentElement.dataset.theme = 'dark';"
            " else delete document.documentElement.dataset.theme; }",
            theme,
        )
        tokens = mock_page.evaluate(read_tokens)
        expect(dialog).to_have_css("background-color", tokens["surface"])
        expect(dialog).to_have_css("border-top-color", tokens["line"])
        expect(dialog).to_have_css("color", tokens["ink"])
        expect(cancel).to_have_css("background-color", "rgba(0, 0, 0, 0)")
        expect(cancel).to_have_css("color", tokens["ink2"])
        expect(danger).to_have_css("color", tokens["danger"])
        expect(danger).to_have_css("background-image", "none")
    assert tokens["surface"] != "rgb(255, 255, 255)"

    overlay.locator(".modal-btn-secondary").click()
    mock_page.wait_for_function("() => window.__theaterConfirmResult === false")
    expect(overlay).to_have_count(0)


@pytest.mark.frontend
@pytest.mark.parametrize('legacy_actions', [False, True])
def test_theater_capsule_restores_action_and_scene_narration_without_mixing(
    mock_page: Page,
    running_server: str,
    legacy_actions: bool,
):
    """History restoration must also distinguish parenthesized actions from standalone scene narration by transition phase."""  # noqa: DOCSTRING_CJK

    transition = {
        "revision": 1,
        "input_text": "和她一起去车站",
        "segments": [
            {
                "phase": "source_response",
                "content": [
                    {"type": "narration", "text": "（她收好旧信。）"},
                    {"type": "dialogue", "speaker_id": "active_catgirl", "text": "那就走吧。"},
                ],
            },
            {
                "phase": "transition_bridge",
                "content": [
                    {"type": "narration", "text": "雨停后，两人来到车站。"},
                ],
            },
            {
                "phase": "target_opening",
                "content": [
                    {"type": "narration", "text": "末班车的灯照亮空荡站台。"},
                    {"type": "dialogue", "speaker_id": "active_catgirl", "text": "车票上的日期不对。"},
                ],
            },
        ],
        "suggested_inputs": [],
        "transition_delivered": True,
        "visible_node_id": "mainline_02",
    }
    if legacy_actions:
        transition['segments'][0]['content'][0]['type'] = 'action'
        # A legacy action-only bridge remains an action bubble, even though
        # scene narration in the same phase normally uses a system bubble.
        transition['segments'][1]['content'] = [{'type': 'action', 'text': '她跨过站台的积水。'}]

    def handler(route: Route) -> None:
        path = route.request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/capsule-browser-session"):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    _snapshot(revision=1, performance_history=[transition]),
                    ensure_ascii=False,
                ),
            )
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime"
        " && window.appButtons && window.appChat && window.appState"
        " && typeof window.sendTextPayload === 'function'"
    )
    mock_page.evaluate(
        """() => {
            window.isMainUIHiddenByModelManager = () => false;
            document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
            window.reactChatWindowHost.openWindow();
        }"""
    )
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost.isMounted && window.reactChatWindowHost.isMounted()"
        " && !!document.querySelector('#react-chat-window-root .app-shell')"
    )
    mock_page.evaluate(
        """() => window.postMessage({
            schema: 'neko.theater.interpage.v1',
            action: 'theater:launch-request',
            launch_id: 'capsule-browser-transition-launch',
            launch_action: 'continue',
            story_id: 'capsule-browser-story',
            session_id: 'capsule-browser-session',
            revision: 1
        }, window.location.origin)"""
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'",
        timeout=10000,
    )

    expect(mock_page.locator(".app-shell")).to_have_attribute("data-theater-active", "true")
    history = mock_page.locator(".compact-export-history-anchor")
    expect(history).to_have_class(re.compile(r"\bis-theater-history\b"))
    assistant_messages = history.locator(".compact-export-history-message.is-assistant")
    system_messages = history.locator(".compact-export-history-message.is-system")
    expect(assistant_messages).to_have_count(3)
    expect(system_messages).to_have_count(2 if legacy_actions else 3)
    # Do not double-wrap existing parentheses or misdisplay transition bridges/target openings as micro-actions.
    source_response_message = assistant_messages.nth(1)
    expect(source_response_message).to_contain_text("（她收好旧信。）")
    expect(source_response_message).not_to_contain_text("（（她收好旧信。））")
    if legacy_actions:
        expect(source_response_message).to_contain_text('（她跨过站台的积水。）')
    else:
        expect(system_messages.nth(1)).to_contain_text("雨停后，两人来到车站。")
        expect(system_messages.nth(1)).not_to_contain_text("（雨停后，两人来到车站。）")
    expect(system_messages.last).to_contain_text("末班车的灯照亮空荡站台。")
    expect(system_messages.last).not_to_contain_text("（末班车的灯照亮空荡站台。）")


@pytest.mark.frontend
@pytest.mark.parametrize(
    "bridge_narration",
    ["", "时间向前流转，现场随之转换。"],
    ids=["empty", "legacy-placeholder"],
)
def test_theater_capsule_skips_empty_deduplicated_transition_bridge(
    mock_page: Page,
    running_server: str,
    bridge_narration: str,
):
    """Empty bridges and legacy placeholder records go directly to target openings without extra system bubbles."""  # noqa: DOCSTRING_CJK

    transition = {
        "revision": 1,
        "input_text": "“喜欢的话，以后经常做给你吃。”",
        "segments": [
            {
                "phase": "source_response",
                "performance": "（放下餐盘）真的吗……不许骗人家哦。",
            },
            {
                "phase": "transition_bridge",
                "scene_narration": bridge_narration,
            },
            {
                "phase": "target_opening",
                "scene_narration": "周末的客厅里，纸箱占据了大半空间。",
                "performance": "（从纸箱里探头）老谢，这些都是给人家的吗？",
            },
        ],
        "suggested_inputs": [],
        "transition_delivered": True,
        "visible_node_id": "mainline_02",
    }

    def handler(route: Route) -> None:
        path = route.request.url.split("?", 1)[0]
        if path.endswith("/api/theater-numeric/session/capsule-browser-session"):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    _snapshot(revision=1, performance_history=[transition]),
                    ensure_ascii=False,
                ),
            )
            return
        route.continue_()

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    mock_page.wait_for_function(
        "() => window.reactChatWindowHost && window.nekoTheaterRuntime"
        " && typeof window.sendTextPayload === 'function'"
    )
    mock_page.evaluate(
        """() => {
            window.isMainUIHiddenByModelManager = () => false;
            document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
            window.reactChatWindowHost.openWindow();
            window.postMessage({
                schema: 'neko.theater.interpage.v1',
                action: 'theater:launch-request',
                launch_id: 'capsule-empty-bridge-launch',
                launch_action: 'continue',
                story_id: 'capsule-browser-story',
                session_id: 'capsule-browser-session',
                revision: 1
            }, window.location.origin);
        }"""
    )
    mock_page.wait_for_function(
        "() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'",
        timeout=10000,
    )

    history = mock_page.locator(".compact-export-history-anchor")
    system_messages = history.locator(".compact-export-history-message.is-system")
    expect(system_messages).to_have_count(2)
    expect(history).to_contain_text("周末的客厅里，纸箱占据了大半空间。")
    expect(history).not_to_contain_text("时间向前流转")
    expect(history).not_to_contain_text("现场随之转换")


@pytest.mark.frontend
@pytest.mark.parametrize('clear_instead', [False, True])
def test_valid_replacement_launch_retires_previous_end_receipt(mock_page: Page, running_server: str, clear_instead):
    previous = _snapshot(revision=4, story_id="story-a", session_id="session-a")
    previous["session"].update(status="ended", ended_reason="user_exit")
    previous["end_receipt_id"] = "old-receipt"

    def handler(route: Route):
        path = route.request.url.split("?", 1)[0]
        if path.endswith("/session/session-a"):
            payload = previous
        elif path.endswith("/session/session-b"):
            payload = _snapshot(revision=0, story_id="story-b", session_id="session-b")
        elif path.endswith("/session/missing"):
            route.fulfill(status=404, content_type="application/json", body=json.dumps(
                {"ok": False, "reason": "numeric_session_not_found"},
            ))
            return
        else:
            route.continue_()
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.sessionStorage.setItem('neko.theater.numeric.v2.capsule-pointer.v1', JSON.stringify({story_id:'story-a',session_id:'session-a'}))")
    mock_page.goto(f"{running_server}/chat", wait_until="domcontentloaded")
    mock_page.wait_for_function("() => window.nekoTheaterRuntime?.getState().phase === 'ended'")
    assert mock_page.evaluate("window.nekoTheaterRuntime.getState().pendingEnd.end_receipt_id") == "old-receipt"
    with mock_page.expect_response("**/session/missing?*") as missing_response:
        mock_page.evaluate("""() => window.postMessage({schema:'neko.theater.interpage.v1', action:'theater:launch-request',
            launch_id:'missing-launch', story_id:'missing', session_id:'missing', revision:0}, location.origin)""")
    assert missing_response.value.status == 404
    assert mock_page.evaluate("window.nekoTheaterRuntime.getState().pendingEnd.end_receipt_id") == "old-receipt"
    if clear_instead:
        mock_page.evaluate("() => window.nekoTheaterRuntime.clear('skip-memory')")
    else:
        mock_page.evaluate("""() => window.postMessage({schema:'neko.theater.interpage.v1', action:'theater:launch-request',
            launch_id:'new-launch', launch_action:'continue', story_id:'story-b', session_id:'session-b', revision:0}, location.origin)""")
        mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().sessionId === 'session-b' && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'")
    assert mock_page.evaluate("window.nekoTheaterRuntime.getState().pendingEnd") is None
    mock_page.evaluate("""() => {
        window.__staleReceipts = [];
        window.addEventListener('message', event => { if(event.data?.action === 'theater:post-end') window.__staleReceipts.push(event.data); });
        window.postMessage({schema:'neko.theater.interpage.v1',action:'theater:selector-ready'},location.origin);
    }""")
    assert mock_page.evaluate("window.__staleReceipts") == []


@pytest.mark.frontend
@pytest.mark.parametrize("completion", ["end", "unavailable", "cancel", "timeout"])
def test_long_dialogue_waits_for_speech_completion(mock_page: Page, running_server: str, completion):
    snapshot = _snapshot(revision=0)
    snapshot["session"]["opening_performance"]["performance"] = "我还有一段很长的话要告诉你。" * 12

    def handler(route: Route):
        path = route.request.url.split("?", 1)[0]
        if path.endswith("/session/capsule-browser-session"):
            payload = snapshot
        elif path.endswith("/session/speak-block"):
            payload = {"ok": True, "speech_id": "long-speech", "audio_queued": True}
        else:
            route.continue_()
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

    mock_page.route("**/api/theater-numeric/**", handler)
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.route('**/api/seven-day-tutorial/state', lambda route: route.fulfill(
        json={'success': True, 'initialized': True, 'revision': 1, 'state': {'completedRounds': [1, 2, 3, 4, 5, 6, 7]}}))
    mock_page.route('**/api/characters/persona-onboarding-state', lambda route: route.fulfill(
        json={'success': True, 'state': {'status': 'completed'}}))
    mock_page.goto(f"{running_server}/chat", wait_until="domcontentloaded")
    mock_page.wait_for_function("() => window.nekoTheaterRuntime && window.reactChatWindowHost")
    mock_page.clock.install()
    with mock_page.expect_response("**/session/speak-block"):
        mock_page.evaluate("""() => window.postMessage({
            schema:'neko.theater.interpage.v1', action:'theater:launch-request',
            launch_id:'long-speech-launch', launch_action:'start',
            story_id:'capsule-browser-story', session_id:'capsule-browser-session', revision:0
        }, location.origin)""")
    mock_page.clock.run_for(16000)
    assert mock_page.evaluate("window.nekoTheaterRuntime.getState().phase") == "performing"
    assert mock_page.evaluate("window.nekoTheaterRuntime.getState().suggestedInputs") == snapshot["suggested_inputs"]
    expect(mock_page.locator('.composer-galgame-option').first).to_be_visible()
    mock_page.evaluate("""() => window.dispatchEvent(new CustomEvent(
        'neko-assistant-speech-end', {detail:{turnId:'unrelated-speech'}}))""")
    assert mock_page.evaluate("window.nekoTheaterRuntime.getState().phase") == "performing"
    for kind in ('end', 'cancel', 'unavailable'):
        mock_page.evaluate("""kind => window.dispatchEvent(new CustomEvent(
            'neko-assistant-speech-' + kind, {detail:{reason:'ordinary-session-stop'}}))""", kind)
        mock_page.clock.run_for(100)
        assert mock_page.evaluate("window.nekoTheaterRuntime.getState().phase") == "performing"
    if completion == "timeout":
        # A bounded fallback still handles missing completion events without permanently locking player input.
        mock_page.clock.run_for(100000)
    else:
        mock_page.evaluate("""kind => window.dispatchEvent(new CustomEvent(
            'neko-assistant-speech-' + kind, {detail:{turnId:'long-speech'}}))""", completion)
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'")
    assert mock_page.evaluate("window.nekoTheaterRuntime.getState().suggestedInputs") == snapshot["suggested_inputs"]


@pytest.mark.frontend
@pytest.mark.parametrize('end_ok', [True, False])
def test_end_response_cannot_close_resumed_same_revision(mock_page: Page, running_server: str, end_ok):
    snapshot = _snapshot(revision=0)
    snapshot['session']['lifecycle_revision'] = 0
    pending = {}

    def handler(route: Route):
        if '/session/end' in route.request.url:
            pending['end'] = route
        elif '/session/capsule-browser-session' in route.request.url:
            route.fulfill(status=200, content_type='application/json', body=json.dumps(snapshot))
        else:
            route.continue_()

    mock_page.route('**/api/theater-numeric/**', handler)
    mock_page.add_init_script("window.sessionStorage.setItem('neko.theater.numeric.v2.capsule-pointer.v1', JSON.stringify({story_id:'capsule-browser-story',session_id:'capsule-browser-session'}))")
    mock_page.goto(f'{running_server}/chat', wait_until='domcontentloaded')
    mock_page.wait_for_function("() => window.nekoTheaterRuntime?.getState().phase === 'awaiting_player'")
    with mock_page.expect_request('**/session/end'):
        mock_page.evaluate("""() => {
            window.openOrFocusWindow = () => null;
            window.showConfirm = () => Promise.resolve(true);
            window.__endResult = null;
            window.nekoTheaterRuntime.requestEnd().then(value => window.__endResult = value);
        }""")
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'ending'")
    snapshot['session']['lifecycle_revision'] = 2
    mock_page.evaluate("""() => window.postMessage({schema:'neko.theater.interpage.v1',action:'theater:launch-request',
        launch_id:'resumed-same-session',launch_action:'continue', story_id:'capsule-browser-story',
        session_id:'capsule-browser-session',revision:0},location.origin)""")
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player' && window.nekoTheaterRuntime.getState().lifecycleRevision === 2")
    pending['end'].fulfill(status=200, content_type='application/json', body=json.dumps({
        'ok': end_ok, 'session': {**snapshot['session'], 'status': 'ended', 'lifecycle_revision': 1},
        'end_receipt_id': 'stale-receipt', 'archive_status': 'pending'}))
    mock_page.wait_for_function('() => window.__endResult === false')
    state = mock_page.evaluate('window.nekoTheaterRuntime.getState()')
    assert state['active'] and state['phase'] == 'awaiting_player'
    assert state['lifecycleRevision'] == 2 and state['pendingEnd'] is None


@pytest.mark.frontend
@pytest.mark.parametrize('event_kind', ['external-end', 'story-deleted', 'unrelated'])
def test_launch_is_invalidated_while_stopping_ordinary_voice(mock_page: Page, running_server: str, event_kind):
    mock_page.route('**/session/capsule-browser-session?**', lambda route: route.fulfill(json=_snapshot(revision=0)))
    mock_page.goto(f'{running_server}/chat', wait_until='domcontentloaded')
    mock_page.wait_for_function('() => window.nekoTheaterRuntime && window.reactChatWindowHost && window.appState')
    mock_page.evaluate('''() => {
        window.__launchReady = [];
        const channel = new BroadcastChannel('neko_page_channel');
        channel.onmessage = event => {
            if (event.data.action === 'theater:launch-ready') window.__launchReady.push(event.data);
        };
        window.__launchObserver = channel;
        window.appState.isRecording = true;
        window.appAudioCapture.stopMicCapture = () => new Promise(resolve => { window.__finishVoiceStop = resolve; });
        window.postMessage({schema:'neko.theater.interpage.v1', action:'theater:launch-request',
            launch_id:'voice-stop-launch', launch_action:'continue', story_id:'capsule-browser-story',
            session_id:'capsule-browser-session', revision:0}, location.origin);
    }''')
    mock_page.wait_for_function("() => typeof window.__finishVoiceStop === 'function'")
    mock_page.evaluate('''kind => {
        window.dispatchEvent(new MessageEvent('message', {origin:location.origin, data:{
            schema:'neko.theater.interpage.v1', action:'theater:' + (kind === 'unrelated' ? 'external-end' : kind),
            story_id:kind === 'unrelated' ? 'other-story' : 'capsule-browser-story', session_id:'capsule-browser-session'
        }}));
        window.appState.isRecording = false;
        window.__finishVoiceStop();
    }''', event_kind)
    if event_kind == 'unrelated':
        mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'")
        mock_page.wait_for_function('() => window.__launchReady.length === 1')
    else:
        # The stop promise has been released; drain its continuation and UI work.
        mock_page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
        assert mock_page.evaluate('window.nekoTheaterRuntime.getState().active') is False
        assert mock_page.evaluate('window.__launchReady') == []
        assert mock_page.evaluate("sessionStorage.getItem('neko.theater.numeric.v2.capsule-pointer.v1')") is None


@pytest.mark.frontend
def test_bridge_hides_theater_options_without_a_registered_callback(mock_page: Page, running_server: str):
    # This exercises the React bridge without an inactive runtime overwriting
    # the deliberately injected presentation on a late localechange event.
    # Keep chat-all and every real script in place. Once init.js has armed
    # the startup plan, suppress just this one activation in the test page.
    mock_page.add_init_script("""(() => {
        document.addEventListener('load', event => {
            if (event.target?.dataset?.initDomain !== 'chat-all') return;
            const registry = window.__NEKO_APP_SHELL__;
            window.__omittedTheaterCalls = 0;
            window.__NEKO_APP_SHELL__ = Object.freeze({
                ...registry,
                initDomain(name) {
                    if (name !== 'app-theater-runtime') return registry.initDomain(name);
                    window.__omittedTheaterCalls++;
                    return false;
                }
            });
        }, true);
    })()""")
    mock_page.goto(f'{running_server}/chat', wait_until='domcontentloaded')
    assert mock_page.evaluate("window.__omittedTheaterCalls") == 1
    mock_page.wait_for_function('() => window.reactChatWindowHost')
    mock_page.evaluate('''() => {
        window.reactChatWindowHost.openWindow();
        window.reactChatWindowHost.setHomeTutorialInteractionLocked(false, 'review-fixture');
        window.reactChatWindowHost.setHomeTutorialInputLocked(false, 'review-fixture');
        window.reactChatWindowHost.setComposerHidden(false, 'review-fixture');
        window.reactChatWindowHost.setGoodbyeComposerHidden(false, 'review-fixture');
        window.reactChatWindowHost.setOnTheaterSuggestedInputSelect(null);
        window.reactChatWindowHost.setViewProps({theaterPresentation:{
            active:true, phase:'awaiting_player', history:[], suggestedInputs:['把信交给她']
        }});
        window.dispatchEvent(new Event('localechange'));
    }''')
    expect(mock_page.locator('.app-shell')).to_have_attribute('data-theater-active', 'true')
    expect(mock_page.locator('.composer-galgame-option')).to_have_count(0)
    mock_page.evaluate('''() => {
        window.__suggestionSelected = [];
        window.reactChatWindowHost.setOnTheaterSuggestedInputSelect(text => window.__suggestionSelected.push(text));
    }''')
    expect(mock_page.locator('.composer-galgame-option')).to_have_count(1)
    mock_page.locator('.composer-galgame-option').click()
    assert mock_page.evaluate('window.__suggestionSelected') == ['把信交给她']
    mock_page.evaluate('window.reactChatWindowHost.setOnTheaterSuggestedInputSelect(null)')
    expect(mock_page.locator('.composer-galgame-option')).to_have_count(0)


@pytest.mark.frontend
def test_bridge_preserves_theater_draft_until_submit_callback_is_ready(mock_page: Page, running_server: str):
    mock_page.goto(f'{running_server}/chat', wait_until='domcontentloaded')
    mock_page.wait_for_function('() => window.nekoTheaterRuntime && window.reactChatWindowHost?.isMounted()')
    mock_page.evaluate('''() => {
        window.reactChatWindowHost.setOnTheaterSubmit(null);
        window.reactChatWindowHost.setViewProps({theaterPresentation:{
            active:true, phase:'awaiting_player', history:[], suggestedInputs:[]
        }});
    }''')
    expect(mock_page.locator('.app-shell')).to_have_attribute('data-theater-active', 'true')
    if mock_page.locator('.composer-input').count() == 0:
        mock_page.locator('.compact-chat-capsule-button').click()
    composer = mock_page.locator('.composer-input')
    composer.fill('先把信收好')
    composer.press('Enter')
    expect(composer).to_have_value('先把信收好')
    mock_page.evaluate('''() => {
        window.__theaterSubmissions = [];
        window.reactChatWindowHost.setOnTheaterSubmit(text => window.__theaterSubmissions.push(text));
    }''')
    mock_page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
    composer.press('Enter')
    assert mock_page.evaluate('window.__theaterSubmissions') == ['先把信收好']
    expect(composer).to_have_value('')
    mock_page.evaluate('window.reactChatWindowHost.setOnTheaterSubmit(null)')
    mock_page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
    composer.fill('等她回应')
    composer.press('Enter')
    expect(composer).to_have_value('等她回应')
    assert mock_page.evaluate('window.__theaterSubmissions') == ['先把信收好']


@pytest.mark.frontend
@pytest.mark.parametrize('action', ['theater:external-end', 'theater:story-deleted', 'unrelated'])
def test_pointer_restore_obeys_lifecycle_notifications(mock_page: Page, running_server: str, action):
    pending = {}
    def handler(route: Route):
        if '/api/theater-numeric/session/session-review' in route.request.url:
            pending['route'] = route
            return
        route.continue_()
    mock_page.route('**/api/theater-numeric/**', handler)
    mock_page.add_init_script("sessionStorage.setItem('neko.theater.numeric.v2.capsule-pointer.v1', JSON.stringify({story_id:'story-review',session_id:'session-review'})); localStorage.setItem('neko_tutorial_settings','seen');")
    mock_page.goto(running_server + '/', wait_until='domcontentloaded')
    mock_page.wait_for_function('() => window.reactChatWindowHost && window.nekoTheaterRuntime')
    for _ in range(100):
        if 'route' in pending:
            break
        mock_page.wait_for_timeout(20)
    assert 'route' in pending
    assert mock_page.evaluate('window.nekoTheaterRuntime.isActive()') is False
    mock_page.evaluate('''action => window.dispatchEvent(new MessageEvent('message', {origin:location.origin, data:{
        schema:'neko.theater.interpage.v1', action:action === 'unrelated' ? 'theater:external-end' : action,
        story_id:action === 'unrelated' ? 'other-story' : 'story-review', session_id:'session-review'
    }}))''', action)
    with mock_page.expect_response('**/session/session-review?*'):
        pending['route'].fulfill(status=200, content_type='application/json',
            body=json.dumps(_snapshot(revision=0, story_id='story-review', session_id='session-review')))
    mock_page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
    state = mock_page.evaluate('window.nekoTheaterRuntime.getState().active')
    assert state is (action == 'unrelated')
    if action != 'unrelated':
        assert mock_page.evaluate("sessionStorage.getItem('neko.theater.numeric.v2.capsule-pointer.v1')") is None


@pytest.mark.frontend
@pytest.mark.parametrize('restored', [False, True])
@pytest.mark.parametrize('next_story', ['story-a', 'story-b'])
def test_replacement_launch_clears_only_another_sessions_draft(mock_page: Page, running_server: str, restored, next_story):
    def handler(route: Route):
        path = route.request.url.split('?', 1)[0]
        if path.endswith('/session/input'):
            route.fulfill(status=503, content_type='application/json', body=json.dumps(
                {'ok': False, 'reason': 'numeric_input_request_failed'}))
        elif '/session/session-' in path:
            session_id = path.rsplit('/', 1)[-1]
            story_id = 'story-a' if session_id == 'session-a' else next_story
            route.fulfill(status=200, content_type='application/json', body=json.dumps(
                _snapshot(revision=0, story_id=story_id, session_id=session_id)))
        else:
            route.continue_()
    mock_page.route('**/api/theater-numeric/**', handler)
    mock_page.add_init_script("sessionStorage.setItem('neko.theater.numeric.v2.capsule-pointer.v1', JSON.stringify({story_id:'story-a',session_id:'session-a'}))")
    mock_page.goto(running_server + '/chat', wait_until='domcontentloaded')
    mock_page.wait_for_function("() => window.reactChatWindowHost?.isMounted() && window.nekoTheaterRuntime?.getState().phase === 'awaiting_player'")
    if mock_page.locator('.composer-input').count() == 0:
        mock_page.locator('.compact-chat-capsule-button').click()
    composer = mock_page.locator('.composer-input')
    composer.fill('旧剧本里还没有寄出的信')
    if restored:
        composer.press('Enter')
        mock_page.wait_for_function('() => !!window.nekoTheaterRuntime.getState().draftRestore')
        expect(composer).to_have_value('旧剧本里还没有寄出的信')
    mock_page.evaluate('''() => {
        window.__draftLaunches = [];
        window.__draftChannel = new BroadcastChannel('neko_page_channel');
        window.__draftChannel.addEventListener('message', e => {
            if (e.data?.action === 'theater:launch-ready') window.__draftLaunches.push(e.data.launch_id);
        });
    }''')
    for launch_id, story_id, session_id, revision in [
        ('same-session', 'story-a', 'session-a', 0),
        ('rejected-session', next_story, 'session-b', 1),
        ('new-session', next_story, 'session-b', 0),
    ]:
        with mock_page.expect_response(f'**/session/{session_id}?*'):
            mock_page.evaluate('''m => window.postMessage({schema:'neko.theater.interpage.v1',
                action:'theater:launch-request', launch_action:'continue', ...m}, location.origin)''',
                {'launch_id': launch_id, 'story_id': story_id, 'session_id': session_id, 'revision': revision})
        if launch_id != 'rejected-session':
            mock_page.wait_for_function('id => window.__draftLaunches.includes(id)', arg=launch_id)
        mock_page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
        if launch_id == 'rejected-session':
            assert mock_page.evaluate('window.nekoTheaterRuntime.getState().sessionId') == 'session-a'
            assert launch_id not in mock_page.evaluate('window.__draftLaunches')
        expect(composer).to_have_value('' if launch_id == 'new-session' else '旧剧本里还没有寄出的信')
    state = mock_page.evaluate('window.nekoTheaterRuntime.getState()')
    assert state['sessionId'] == 'session-b'
    assert state['draftRestore']['text'] == ''
