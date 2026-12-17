/*!
 * mirror.js — the theater curtain's furball chat box inside the character's window during a show
 *
 * On desktop the theater runs in the separate chat window, which the shell keeps
 * under the character's window; the curtain had to cut a hole for it and repaint the
 * backdrop beneath it, so dragging the box left a trail and its edge showed a seam.
 * During a show this script shows the same furball box (the main program's own
 * React chat component, already loaded in this page) right here, on the same layer
 * as her and the curtain, and asks the theater to hide the chat window. The theater
 * keeps running in the chat window: its presentation is mirrored here over
 * BroadcastChannel 'neko-gal-mirror', and input / choices / end go back the same way.
 * Pet window only; nothing happens outside a show.
 */
(function (global) {
  'use strict';
  if (global.nekoGalMirror) return;
  if (global.__LANLAN_IS_ELECTRON_PET__ !== true) return;   // desktop pet window only

  var THEATER_MIRROR_BUS_TOPIC = 'theater-mirror';
  var bus = global.nekoCrossWindowBus
    && typeof global.nekoCrossWindowBus.publish === 'function'
    && typeof global.nekoCrossWindowBus.subscribe === 'function'
    ? global.nekoCrossWindowBus
    : null;
  var busUnsubscribe = null;
  var chan = null;
  if (!bus) {
    try { chan = new BroadcastChannel('neko-gal-mirror'); } catch (e) { return; }
  }
  var on = false, lastProps = null, shownAt = 0, sessionId = '';

  function host() { return global.reactChatWindowHost || null; }
  function overlay() { return document.getElementById('react-chat-window-overlay'); }
  function send(m) {
    if (bus) {
      try { bus.publish(THEATER_MIRROR_BUS_TOPIC, m, { targetScope: 'chat' }); } catch (e) { }
      return;
    }
    if (!chan) return;
    try { chan.postMessage(m); } catch (e) { }
  }
  // The show on this window's curtain owns the box: with two theater windows running, only its
  // props, its stop and its heartbeat count ('' while the curtain has no show yet).
  function owner() {
    var c = global.nekoGalCurtain, st = null;
    try { st = c && typeof c.state === 'function' ? c.state() : null; } catch (e) { st = null; }
    return st && st.active && st.sessionId ? String(st.sessionId) : '';
  }
  function otherSession(id) { var own = owner() || (on ? sessionId : ''); return !!(id && own && String(id) !== own); }
  // Inputs carry the session of the box shown here, so only that theater acts on them.
  function sendInput(m) { m.sessionId = sessionId; send(m); }

  function bind(h) {
    if (h.setOnTheaterSubmit) h.setOnTheaterSubmit(function (text) { sendInput({ t: 'submit', text: String(text || '') }); });
    if (h.setOnTheaterSuggestedInputSelect) h.setOnTheaterSuggestedInputSelect(function (text) { sendInput({ t: 'choice', text: String(text || '') }); });
    // "End performance" in the box: confirm here (the chat window is hidden), same path as the ✕.
    if (h.setOnTheaterEnd) h.setOnTheaterEnd(function () {
      var c = global.nekoGalCurtain;
      if (c && typeof c.requestEnd === 'function') c.requestEnd(); else sendInput({ t: 'end' });
    });
  }
  function show(props) {
    var h = host(), o = overlay();
    if (!h || !o) return;
    if (!on) {
      on = true;
      shownAt = Date.now();
      document.body.classList.add('neko-gal-mirror-on');
      o.style.display = '';            // the shell hides it in the pet window at startup
      bind(h);
      try { h.setViewProps(props); } catch (e) { }   // theater projection first: compact is then not saved as a preference
      try { h.openWindow({ source: 'theater' }); } catch (e) { }
    }
    lastProps = props;
    try { h.setViewProps(props); } catch (e) { }
  }
  function hide() {
    if (!on) return;
    on = false;
    document.body.classList.remove('neko-gal-mirror-on');
    var h = host(), o = overlay();
    try {
      if (h) {
        h.setViewProps({ theaterPresentation: { active: false, phase: 'inactive', history: [], suggestedInputs: [] } });
        if (h.setOnTheaterSubmit) h.setOnTheaterSubmit(null);
        if (h.setOnTheaterSuggestedInputSelect) h.setOnTheaterSuggestedInputSelect(null);
        if (h.setOnTheaterEnd) h.setOnTheaterEnd(null);
        h.closeWindow();
      }
    } catch (e) { }
    if (o) o.style.display = 'none';
    // This window's curtain let go of the show (closed here, or replaced): tell its theater
    // window at once, so it shows its own chat window again instead of waiting for the
    // heartbeat to expire (heartbeats now name only a show this curtain holds).
    if (sessionId && owner() !== sessionId) send({ t: 'dropped', sessionId: sessionId });
  }

  function handleMirrorMessage(m) {
    m = m || {};
    if (m.t === 'props') {
      var curtain = global.nekoGalCurtain;
      if (curtain && typeof curtain.enabled === 'function' && !curtain.enabled()) return;
      if (otherSession(m.sessionId)) return;   // another theater window's show
      // No show on this window's curtain (curtain off, or a pinned page that turned another
      // character's show away): this window shows no box.
      var live = !!(m.props && m.props.theaterPresentation && m.props.theaterPresentation.active);
      if (!live) { hide(); return; }
      if (!owner()) return;
      if (m.sessionId) sessionId = String(m.sessionId);
      show(m.props);
    } else if (m.t === 'stop') {
      if (!otherSession(m.sessionId)) hide();
    }
  }

  if (bus) {
    busUnsubscribe = bus.subscribe(THEATER_MIRROR_BUS_TOPIC, function (envelope) {
      handleMirrorMessage(envelope && envelope.payload);
    });
  } else if (chan) {
    chan.onmessage = function (ev) {
      handleMirrorMessage(ev && ev.data);
    };
  }
  if (typeof global.addEventListener === 'function') {
    global.addEventListener('pagehide', function (event) {
      if (event && event.persisted) return;
      if (typeof busUnsubscribe === 'function') {
        try { busUnsubscribe(); } catch (e) { }
        busUnsubscribe = null;
      }
      if (chan && typeof chan.close === 'function') {
        try { chan.close(); } catch (e) { }
        chan = null;
      }
    });
  }

  // Heartbeat: while alive, the theater mirrors its box here and hides the chat window.
  // Safety: the box only lives here while the curtain is up; otherwise put things back.
  // The heartbeat names the show it belongs to, so only that theater window hides itself.
  var beatOwner = '';
  function beat() {
    var own = owner();
    send({ t: 'alive', on: on, sessionId: own || (on ? sessionId : '') });
    // The curtain moved to another show (a replaced session): props that show sent before the
    // curtain switched were dropped here, so ask for them again.
    if (own && beatOwner && own !== beatOwner) send({ t: 'sync' });
    if (own) beatOwner = own;
  }
  setInterval(function () {
    var c = global.nekoGalCurtain;
    // A few seconds of grace: the box may come up just before the curtain does.
    if (on && Date.now() - shownAt > 5000 && !(c && c.state && c.state().active)) hide();
    beat();
  }, 1000);
  beat();
  send({ t: 'sync' });

  // In-page box styling for the show: no light edge / outer shadow (no seam).
  var st = document.createElement('style');
  st.textContent = 'body.neko-gal-mirror-on .compact-chat-surface-frame{border-color:transparent!important;box-shadow:none!important;}';
  document.head.appendChild(st);

  // beat: curtain.js calls it as a show starts, so the theater window hides its chat window
  // right away instead of at the next tick.
  global.nekoGalMirror = { active: function () { return on; }, hide: hide, beat: beat };
})(window);
