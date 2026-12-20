"""Verify source narration order, TTS indices and refresh recovery in the real capsule."""

import json
from time import monotonic

import pytest
from playwright.sync_api import Page, Route, expect

from tests.frontend.test_theater_capsule_browser import _snapshot


@pytest.mark.frontend
@pytest.mark.parametrize('bridge_narration', ['两人来到门边。', ''])
@pytest.mark.parametrize('with_fixed_narration', [False, True])
def test_source_npc_reply_is_visible_before_catgirl_and_never_spoken_as_catgirl(
    mock_page: Page, running_server: str, bridge_narration: str, with_fixed_narration: bool,
):
    reply = '值班员回答：“编号是丙七。”'
    transition = {
        'revision': 1, 'input_text': '编号是多少？', 'suggested_inputs': [],
        'transition_delivered': True, 'visible_node_id': 'mainline_02',
        'segments': [
            {'phase': 'source_response', 'scene_narration': reply, 'performance': '记住了。'},
            {'phase': 'transition_bridge', 'scene_narration': bridge_narration},
            {'phase': 'target_opening', 'scene_narration': '门外吹来微风。', 'performance': '这里安静些。'},
        ],
    }
    log = '[0042]\n损坏率：87.4%\n“保留（原文）”\n[EOF]'
    report = '[REPORT]\n00-Aoi'
    if with_fixed_narration:
        transition['segments'][0]['fixed_narrations'] = [
            {'id': 'log', 'node_id': 'mainline_01', 'text': log, 'position': 'after'}]
        transition['segments'][2]['fixed_narrations'] = [
            {'id': 'report', 'node_id': 'mainline_02', 'text': report, 'position': 'before'}]
    current = _snapshot(revision=0)
    speech_indexes = []

    def handler(route: Route):
        nonlocal current
        path = route.request.url.split('?', 1)[0]
        if path.endswith('/session/capsule-browser-session'):
            response = current
        elif path.endswith('/session/input'):
            current = _snapshot(revision=1, performance_history=[transition])
            response = {**current, 'performance': transition}
        elif path.endswith('/session/speak-block'):
            body = route.request.post_data_json
            if body['revision'] == 1:
                speech_indexes.append(body['dialogue_block_indexes'])
            response = {'ok': True, 'skipped': 'test_no_audio'}
        else:
            route.continue_()
            return
        route.fulfill(status=200, content_type='application/json', body=json.dumps(response, ensure_ascii=False))

    mock_page.route('**/api/theater-numeric/**', handler)
    # Keep a fresh profile's home tutorial from taking over the curtain clicks.
    mock_page.route('**/api/seven-day-tutorial/state', lambda route: route.fulfill(json={
        'success': True, 'initialized': True, 'revision': 1, 'state': {'completedRounds': list(range(1, 8))}}))
    mock_page.route('**/api/characters/persona-onboarding-state', lambda route: route.fulfill(json={
        'success': True, 'state': {'status': 'completed'}}))
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'seen')")
    mock_page.goto(f'{running_server}/', wait_until='domcontentloaded')
    mock_page.wait_for_function('() => window.reactChatWindowHost && window.nekoTheaterRuntime')
    mock_page.evaluate('''() => {
        window.isMainUIHiddenByModelManager = () => false;
        document.body.classList.remove('neko-main-ui-hidden-by-model-manager');
        window.reactChatWindowHost.openWindow();
        window.postMessage({schema:'neko.theater.interpage.v1', action:'theater:launch-request',
            launch_id:'source-narration-launch', launch_action:'continue', story_id:'capsule-browser-story',
            session_id:'capsule-browser-session', revision:0}, window.location.origin);
    }''')
    mock_page.wait_for_function("() => window.nekoTheaterRuntime.getState().phase === 'awaiting_player'")
    mock_page.evaluate("() => window.nekoTheaterRuntime.handleComposerSubmit('编号是多少？')")
    # Each completed line can await a curtain click. Advance only at that
    # boundary so every dialogue still reaches the real speech request path.
    deadline = monotonic() + 20
    while True:
        remaining = (deadline - monotonic()) * 1000
        assert remaining > 0, "Theater failed to yield to the player"
        state = mock_page.wait_for_function("""() => {
            const s = window.nekoTheaterRuntime.getState();
            if (s.revision !== 1) return false;
            if (s.phase === 'awaiting_player') return 'ready';
            return s.phase === 'performing' && document.body.classList.contains('neko-gal-waiting');
        }""", timeout=remaining)
        if state.json_value() == 'ready':
            break
        # The avatar at center handles touch gestures, so click the scene edge.
        mock_page.locator('#neko-gal-advance').click(position={'x': 64, 'y': 180}, timeout=remaining)

    history = mock_page.locator('.compact-export-history-anchor')
    expect(history).to_contain_text(reply)
    expect(history.locator('.is-system').filter(has_text=reply)).to_have_count(1)
    text = history.inner_text()
    assert text.index(reply) < text.index('记住了。') < text.index('门外吹来微风。')
    if bridge_narration:
        assert text.index('记住了。') < text.index(bridge_narration) < text.index('门外吹来微风。')
    else:
        assert '两人来到门边。' not in text
    # Empty segments produce no playback blocks; subsequent TTS indices must match the server-filtered content.
    expected_indexes = [[1], [4 if bridge_narration else 3]]
    if with_fixed_narration:
        expected_indexes[1][0] += 2
        assert text.index('记住了。') < text.index('[0042]') < text.index('门外吹来微风。')
        assert text.index('门外吹来微风。') < text.index('[REPORT]') < text.index('这里安静些。')
        expect(history.locator('.is-system').filter(has_text='[0042]')).to_contain_text(log)
        expect(history.locator('.is-system').filter(has_text='[REPORT]')).to_have_count(1)
    assert speech_indexes == expected_indexes

    # A cold refresh rebuilds narration from the actual snapshot without replaying saved dialogue.
    mock_page.reload(wait_until='domcontentloaded')
    mock_page.wait_for_function("""() => window.nekoTheaterRuntime
        && window.nekoTheaterRuntime.getState().revision === 1
        && window.nekoTheaterRuntime.getState().phase === 'awaiting_player'""")
    expect(mock_page.locator('.compact-export-history-anchor')).to_contain_text(reply)
    if with_fixed_narration:
        expect(mock_page.locator('.compact-export-history-anchor .is-system').filter(has_text='[0042]')).to_have_count(1)
    assert speech_indexes == expected_indexes
