"""With several pages open, only the page holding input runs the visit transport.

A read-only page (another tab, or a page that handed control over before the
visit) must not open the transport iframe: its socket would replace the
controller's with 4409, which does not reconnect. Runs the real bridge.
"""

from tests.unit.test_visit_peer_crop_node import _BRIDGE_JS
from tests.visit_js_harness import BRIDGE_FILES, run_visit_js

_READONLY_JS = _BRIDGE_JS + r"""
function terminal(h, readonly) {
  h.ctx.nekoTerminalControl = { isReadonly: () => readonly.value };
}
function activeVisit(h) {
  h.ctx.fetch = async () => ({ ok: true, json: async () => ({
    active: true, enabled: true, side: 'host', phase: 'active', visit_id: VISIT_ID }) });
}
"""


def _run(body: str) -> dict:
    return run_visit_js(_READONLY_JS + body, files=BRIDGE_FILES)


def test_read_only_page_does_not_recover_the_visit_transport():
    out = _run(
        """
        const runs = {};
        for (const readonly of [false, true]) {
          const h = makeBridge();
          terminal(h, { value: readonly });
          activeVisit(h);
          const applied = await h.bridge.recoverAfterReload('咪咪');
          runs[readonly ? 'readonly' : 'controller'] = {
            applied, frame: !!h.ctx.document.getElementById('visit-frame'), visitId: h.bridge.getVisitId() };
        }
        return runs;
        """
    )
    assert out["controller"] == {"applied": True, "frame": True, "visitId": "AbCdEfGhIjKlMnOpQrStUv"}
    # true: nothing to recover here, so the display relay stops checking.
    assert out["readonly"] == {"applied": True, "frame": False, "visitId": ""}


def test_page_told_it_is_read_only_before_the_frame_is_ready_hands_over_no_token():
    # Recovery may build the frame before the role frame arrives on the chat
    # socket; the token is what lets the transport replace the controller's.
    out = _run(
        """
        const h = makeBridge();
        const readonly = { value: false };
        terminal(h, readonly);
        activeVisit(h);
        await h.bridge.recoverAfterReload('咪咪');
        const frame = h.ctx.document.getElementById('visit-frame');
        const built = !!frame;
        frame.contentWindow = h.child;
        readonly.value = true;
        h.bridge._onFrameMessage({ source: h.child, origin: h.ctx.location.origin,
          data: { t: 'ready', v: 1, side: 'host', visit_id: VISIT_ID } });
        await settle();
        return { built, token: h.child.token, frame: !!h.ctx.document.getElementById('visit-frame'),
          visitId: h.bridge.getVisitId() };
        """
    )
    assert out == {"built": True, "token": None, "frame": False, "visitId": ""}


def test_read_only_page_still_bound_to_visits_opens_no_transport_for_a_new_one():
    # A page that handed control over keeps its visit binding, so the visit
    # frames of the controller's next visit still reach it.
    out = _run(
        """
        const h = makeBridge();
        terminal(h, { value: true });
        h.side = 'host';
        change(h, 'pending');
        change(h, 'started');
        return { frame: !!h.ctx.document.getElementById('visit-frame'), visitId: h.bridge.getVisitId() };
        """
    )
    assert out == {"frame": False, "visitId": ""}


_CONFIRM_JS = r"""
// The page's role arrives on the chat socket on its own schedule: each
// confirmRole stays pending until the test settles it (the latest one).
function pendingRole(h, readonly) {
  const pending = { asked: 0, settle: null };
  h.ctx.nekoTerminalControl = {
    isReadonly: () => readonly.value,
    confirmRole: () => { pending.asked += 1; return new Promise((resolve) => { pending.settle = resolve; }); },
  };
  return pending;
}
async function untilAsked(pending, count) {
  for (let i = 0; i < 50 && pending.asked < count; i += 1) await settle();
}
// Recovery's own wait runs out (the chat socket is not up yet), so the frame
// is built and asks for the token while the role is still unknown.
async function frameAsksForToken(h, pending) {
  activeVisit(h);
  const recovered = h.bridge.recoverAfterReload('咪咪');
  await untilAsked(pending, 1);
  pending.settle(false);
  await recovered;
  const frame = h.ctx.document.getElementById('visit-frame');
  frame.contentWindow = h.child;
  h.bridge._onFrameMessage({ source: h.child, origin: h.ctx.location.origin,
    data: { t: 'ready', v: 1, side: 'host', visit_id: VISIT_ID } });
  await settle();
}
"""


def test_token_waits_until_the_chat_socket_says_the_page_is_read_only():
    # The second page's recovery can reach the token before its chat socket
    # is admitted, while it still counts as the controller by default.
    out = _run(
        _CONFIRM_JS
        + """
        const h = makeBridge();
        const readonly = { value: false };
        const pending = pendingRole(h, readonly);
        await frameAsksForToken(h, pending);
        const whileWaiting = { asked: pending.asked, token: h.child.token };
        readonly.value = true;  // the role frame arrives
        pending.settle(true);
        await settle();
        return { whileWaiting, token: h.child.token, frame: !!h.ctx.document.getElementById('visit-frame') };
        """
    )
    assert out == {"whileWaiting": {"asked": 2, "token": None}, "token": None, "frame": False}


def test_token_goes_to_a_page_confirmed_as_controller_or_with_no_chat_socket():
    # Confirmed controller: hand over. No answer in time (the chat socket
    # never connects): hand over as before, or the visit would be lost.
    out = _run(
        _CONFIRM_JS
        + """
        const runs = {};
        for (const known of [true, false]) {
          const h = makeBridge();
          const pending = pendingRole(h, { value: false });
          await frameAsksForToken(h, pending);
          const before = h.child.token;
          pending.settle(known);
          await settle();
          runs[known ? 'confirmed' : 'timedOut'] = { before, handed: !!h.child.token };
        }
        return runs;
        """
    )
    assert out == {"confirmed": {"before": None, "handed": True}, "timedOut": {"before": None, "handed": True}}


def test_recovery_waits_for_the_role_before_setting_the_visit_up():
    # The snapshot can come before the chat socket says the page is read-only:
    # a read-only page then sets nothing up, a controller recovers as before.
    out = _run(
        _CONFIRM_JS
        + """
        const runs = {};
        for (const readonly of [true, false]) {
          const h = makeBridge();
          const role = { value: false };
          const pending = pendingRole(h, role);
          activeVisit(h);
          const recovered = h.bridge.recoverAfterReload('咪咪');
          await untilAsked(pending, 1);
          const whileWaiting = !!h.ctx.document.getElementById('visit-frame');
          role.value = readonly;  // the role frame arrives
          pending.settle(true);
          const applied = await recovered;
          runs[readonly ? 'readonly' : 'controller'] = { whileWaiting, applied,
            frame: !!h.ctx.document.getElementById('visit-frame'), visitId: h.bridge.getVisitId() };
        }
        return runs;
        """
    )
    assert out["readonly"] == {"whileWaiting": False, "applied": True, "frame": False, "visitId": ""}
    assert out["controller"] == {"whileWaiting": False, "applied": True, "frame": True,
                                 "visitId": "AbCdEfGhIjKlMnOpQrStUv"}


def test_recovery_with_no_visit_does_not_ask_for_the_role():
    # Most page loads: nothing to recover, so nothing more goes to the backend.
    out = _run(
        _CONFIRM_JS
        + """
        const h = makeBridge();
        const pending = pendingRole(h, { value: false });
        h.ctx.fetch = async () => ({ ok: true, json: async () => ({ active: false, enabled: true }) });
        const applied = await h.bridge.recoverAfterReload('咪咪');
        return { applied, asked: pending.asked };
        """
    )
    assert out == {"applied": True, "asked": 0}
