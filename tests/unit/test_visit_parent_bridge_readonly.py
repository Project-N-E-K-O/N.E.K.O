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
