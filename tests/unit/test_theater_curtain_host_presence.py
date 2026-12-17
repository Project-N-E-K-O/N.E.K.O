"""Run the real theater runtime: the curtain takes over the suggestion buttons only while a window really shows it."""

import shutil

import pytest

from tests.node_harness import run_node_stdin
from tests.unit.test_theater_submit_recovery import HARNESS, ROOT


PRELUDE = r"""
async function launchWith(ctx, extra) {
  ctx.listeners.message({ origin: 'https://local.test', data: {
    schema: ctx.window.nekoTheaterTransport.MESSAGE_SCHEMA, action: 'theater:launch-request',
    launch_id: 'launch_a', story_id: 'story_session_a', session_id: 'session_a', revision: 4,
    launch_action: 'continue',
  } });
  await respond(ctx.requests.shift(), { ...snapshot(), ...extra });
  await respond(ctx.requests.shift(), { ...snapshot(), ...extra });
  assert.equal(ctx.runtime.getState().phase, 'awaiting_player');
}
"""

SCENARIOS = (
    ("chat_page_alone_keeps_buttons_and_invitation", r"""
      // Web /chat_full open by itself: the curtain script runs there as the theater side and
      // turns active on the snapshot, but no window answers its heartbeat (host: false).
      const ctx = createContext();
      ctx.window.nekoGalCurtain = { state: () => ({ active: true, host: false }) };
      await launchWith(ctx, { invitation_acceptance_available: true });
      const buttons = ctx.views.at(-1).theaterPresentation.suggestedInputs;
      assert.equal(buttons.length, 3, 'ordinary suggestion buttons stay');
      ctx.callbacks.suggestion(buttons[0]); await tick();
      const request = ctx.requests.shift();
      assert.equal(request.url, '/api/theater-numeric/session/input');
      assert.equal(JSON.parse(request.options.body).input_source, 'accept_invitation');
    """),
    ("a_window_showing_the_curtain_takes_the_buttons_over", r"""
      const ctx = createContext();
      let host = false;
      ctx.window.nekoGalCurtain = { state: () => ({ active: true, host }) };
      await launchWith(ctx, {});
      assert.ok(ctx.views.at(-1).theaterPresentation.suggestedInputs.length > 0);
      host = true;   // the pet window answered a heartbeat
      ctx.runtime.refresh();
      assert.deepEqual(ctx.views.at(-1).theaterPresentation.suggestedInputs, []);
      host = false;  // and went away again
      ctx.runtime.refresh();
      assert.ok(ctx.views.at(-1).theaterPresentation.suggestedInputs.length > 0);
    """),
    ("stage_input_of_another_session_is_ignored", r"""
      const ctx = createContext();
      ctx.window.nekoGalCurtain = { state: () => ({ active: true, host: true }) };
      await launchWith(ctx, { invitation_acceptance_available: true });
      const label = 'translated:theater.acceptInvitation';
      const input = ctx.listeners['neko:gal-stage-input'];
      input({ detail: { kind: 'choose', text: label, sessionId: 'session_b' } }); await tick();
      assert.equal(ctx.requests.length, 0, 'a choice made in another show is dropped');
      input({ detail: { kind: 'choose', text: label, sessionId: 'session_a' } }); await tick();
      const request = ctx.requests.shift();
      assert.equal(request.url, '/api/theater-numeric/session/input');
    """),
)


@pytest.mark.parametrize(("_name", "scenario"), SCENARIOS, ids=[name for name, _ in SCENARIOS])
def test_theater_curtain_host_presence(_name, scenario):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    script = HARNESS + PRELUDE + "\nasync function run() {\n" + scenario + "\n}\n"
    script += "run().then(() => process.stdout.write('ok')).catch(error => { console.error(error); process.exitCode = 1; });"
    result = run_node_stdin(node, script, cwd=str(ROOT), capture_output=True, check=False, timeout=10)
    assert result.returncode == 0, f"runtime scenario failed:\n{result.stdout}\n{result.stderr}"
    assert result.stdout == "ok", "the async scenario did not finish"
