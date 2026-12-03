/* Apply typed appearance data to host-owned styles. */
(() => {
  'use strict';
  const root = document.documentElement;
  const colors = ['accent', 'surface', 'text', 'assistant_bubble', 'user_bubble', 'tint'];
  const colorPattern = /^#[0-9a-f]{6}([0-9a-f]{2})?$/i;
  const imagePattern = /^[0-9a-f]{64}$/;
  // Gradient slots the snapshot may fill; the compiled value is written as
  // --neko-appearance-<slot>_gradient and announced as a data attribute token.
  const gradientSlots = ['surface', 'panel', 'assistant_bubble', 'user_bubble'];
  // Chrome slots: the theme's own radii, elevation, outlines, control fills,
  // scrollbar and font. Written as --neko-appearance-<slot> keys and announced
  // through the same feature token list.
  const chromeRadiusSlots = ['window', 'panel', 'bubble', 'control'];
  const chromeBorderSlots = ['panel', 'assistant_bubble', 'user_bubble'];
  const chromeSurfaceSlots = ['composer', 'button', 'send', 'topbar'];
  const chromeSurfaceFields = ['bg', 'border', 'text'];
  const fontFamilyPattern = /^[A-Za-z0-9 ,"'-]{1,120}$/;
  const materialNamePattern = /^--neko-material-[a-z0-9-]{1,48}$/;
  const materialPresets = new Set(['clear', 'frosted', 'liquid', 'smoke', 'soft', 'prism']);
  const materialQualities = new Set(['saver', 'balanced', 'high', 'ultra']);
  // Mirrors the plugin host validator: a value that could close its declaration
  // must never reach the style sheet.
  const materialForbidden = /[;{}<>]|\/\*|@import|expression\(/i;
  const prefix = '--neko-appearance-';
  const activePollMs = 3000;
  const idlePollMs = 15000;
  const snapshotRetentionMs = 10000;
  // A page nobody is touching does not need a three second theme poll: after
  // ninety seconds without input the poller slows to the idle cadence, and the
  // retention window stretches with it so a slow poll cannot expire the theme
  // it is still serving. Any input restores the active cadence immediately.
  const idleSlowAfterMs = 90000;
  const idleRetentionMs = 20000;
  let current = null;
  let acceptedAt = 0;
  let applied = new Map();
  let appliedMaterial = new Map();
  let timer = null;
  let expiryTimer = null;
  let fetching = false;
  let lastEtag = '';
  let lastActivityAt = performance.now();
  let idleSlowed = false;

  function setAttributeWhenChanged(name, value) {
    if (value) {
      if (root.getAttribute(name) !== value) root.setAttribute(name, value);
    } else if (root.hasAttribute(name)) {
      root.removeAttribute(name);
    }
  }

  function materialValues(material) {
    const values = new Map();
    if (!material || typeof material !== 'object') return values;
    const mode = root.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    const vars = material[mode];
    if (!vars || typeof vars !== 'object') return values;
    for (const name of Object.keys(vars)) {
      const value = vars[name];
      if (!materialNamePattern.test(name)) continue;
      if (typeof value !== 'string' || !value || value.length > 400) continue;
      if (materialForbidden.test(value)) continue;
      values.set(name, value);
    }
    return values;
  }

  function renderMaterial(material) {
    const valid = material && typeof material === 'object';
    const preset = valid && materialPresets.has(material.preset) ? material.preset : '';
    const quality = valid && materialQualities.has(material.quality) ? material.quality : '';
    const values = preset ? materialValues(material) : new Map();
    for (const name of appliedMaterial.keys()) {
      if (!values.has(name)) root.style.removeProperty(name);
    }
    for (const [name, value] of values) {
      if (appliedMaterial.get(name) !== value) root.style.setProperty(name, value);
    }
    appliedMaterial = values;
    // Attribute writes restyle every material rule, so they are compared against
    // the live DOM: unchanged snaps stay free, and a stale attribute (removed by
    // a debug toggle, restored after a theme switch) heals on the next render.
    setAttributeWhenChanged('data-neko-material', preset);
    setAttributeWhenChanged('data-neko-material-preset', preset);
    setAttributeWhenChanged('data-neko-material-quality', quality);
  }

  // Compiles one palette's structured gradients into CSS. Mirrors the host
  // validator: an out-of-range angle, a bad colour or an unordered stop drops
  // that slot instead of painting something the packager never asked for.
  function gradientValues(palette) {
    const values = new Map();
    const gradients = palette?.gradients;
    if (!gradients || typeof gradients !== 'object') return values;
    for (const slot of gradientSlots) {
      const gradient = gradients[slot];
      if (!gradient || typeof gradient !== 'object') continue;
      const angle = gradient.angle;
      if (!Number.isInteger(angle) || angle < 0 || angle > 360) continue;
      const stops = gradient.stops;
      if (!Array.isArray(stops) || stops.length < 2 || stops.length > 6) continue;
      const parts = [];
      let previous = -1;
      let valid = true;
      for (const stop of stops) {
        if (!Array.isArray(stop) || stop.length !== 2) { valid = false; break; }
        const color = stop[0];
        const offset = stop[1];
        if (typeof color !== 'string' || !colorPattern.test(color)) { valid = false; break; }
        if (typeof offset !== 'number' || !Number.isFinite(offset) || offset < 0 || offset > 1 || offset < previous) {
          valid = false;
          break;
        }
        previous = offset;
        parts.push(color + ' ' + (offset * 100).toFixed(2) + '%');
      }
      if (!valid) continue;
      values.set(slot + '_gradient', 'linear-gradient(' + angle + 'deg, ' + parts.join(', ') + ')');
    }
    return values;
  }

  // Compiles one palette's chrome section into CSS values. The bounds mirror
  // the host validator, so a value the importer accepted always paints and a
  // hand-edited snapshot can never widen a radius or inject a declaration.
  function chromeValues(palette) {
    const values = new Map();
    const chrome = palette?.chrome;
    if (!chrome || typeof chrome !== 'object') return values;
    const bounded = (value, low, high) =>
      typeof value === 'number' && Number.isFinite(value) && value >= low && value <= high;
    const color = (value) => typeof value === 'string' && colorPattern.test(value);

    if (chrome.radii && typeof chrome.radii === 'object') {
      for (const slot of chromeRadiusSlots) {
        const radius = chrome.radii[slot];
        if (!bounded(radius, 0, 40)) continue;
        values.set('radius_' + slot, radius + 'px');
      }
    }

    const shadow = chrome.shadow;
    if (shadow && typeof shadow === 'object'
      && bounded(shadow.x, -40, 40) && bounded(shadow.y, -40, 40)
      && bounded(shadow.blur, 0, 80) && bounded(shadow.spread, -40, 40)
      && color(shadow.color)) {
      values.set('shadow', shadow.x + 'px ' + shadow.y + 'px ' + shadow.blur + 'px ' + shadow.spread + 'px ' + shadow.color);
    }

    if (chrome.borders && typeof chrome.borders === 'object') {
      for (const slot of chromeBorderSlots) {
        const border = chrome.borders[slot];
        if (!border || typeof border !== 'object' || !color(border.color)) continue;
        if (!bounded(border.width, 0, 4) || border.width === 0) continue;
        values.set('border_' + slot, border.color);
        values.set('border_' + slot + '_w', border.width + 'px');
      }
    }

    if (chrome.surfaces && typeof chrome.surfaces === 'object') {
      for (const slot of chromeSurfaceSlots) {
        const surface = chrome.surfaces[slot];
        if (!surface || typeof surface !== 'object') continue;
        for (const field of chromeSurfaceFields) {
          if (color(surface[field])) values.set(slot + '_' + field, surface[field]);
        }
      }
    }

    const bubbleText = chrome.bubble_text;
    if (bubbleText && typeof bubbleText === 'object') {
      for (const slot of ['user', 'assistant']) {
        if (color(bubbleText[slot])) values.set('bubble_text_' + slot, bubbleText[slot]);
      }
    }

    const scrollbar = chrome.scrollbar;
    if (scrollbar && typeof scrollbar === 'object') {
      if (color(scrollbar.track)) values.set('scrollbar_track', scrollbar.track);
      if (color(scrollbar.thumb)) values.set('scrollbar_thumb', scrollbar.thumb);
    }

    const font = chrome.font;
    if (font && typeof font === 'object') {
      if (bounded(font.size, 11, 20)) values.set('font_size', font.size + 'px');
      if (typeof font.family === 'string' && fontFamilyPattern.test(font.family)) {
        values.set('font_family', font.family);
      }
    }
    return values;
  }

  function render() {
    const mode = root.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    const palette = current?.[mode] ?? {};
    const values = new Map();
    for (const key of colors) {
      if (typeof palette[key] === 'string' && colorPattern.test(palette[key])) values.set(key, palette[key]);
    }
    for (const key of ['panel_opacity', 'bubble_opacity']) {
      const value = palette[key];
      if (Number.isFinite(value) && value >= 0 && value <= 1) values.set(key, value * 100 + '%');
    }
    if (Number.isInteger(palette.blur_px) && palette.blur_px >= 0 && palette.blur_px <= 24) {
      values.set('blur_px', palette.blur_px + 'px');
    }
    for (const [key, value] of gradientValues(palette)) values.set(key, value);
    for (const [key, value] of chromeValues(palette)) values.set(key, value);
    const imageId = palette.background_image_id;
    if (typeof imageId === 'string' && imagePattern.test(imageId)) {
      values.set('background_image_id', 'url("/api/appearance/bg/' + imageId + '")');
    }
    for (const key of applied.keys()) {
      if (!values.has(key)) root.style.removeProperty(prefix + key);
    }
    for (const [key, value] of values) {
      if (applied.get(key) !== value) root.style.setProperty(prefix + key, value);
    }
    const features = [...values.keys()].join(' ');
    if (root.getAttribute('data-neko-appearance') !== features) {
      if (features) root.setAttribute('data-neko-appearance', features);
      else root.removeAttribute('data-neko-appearance');
    }
    applied = values;
    renderMaterial(current?.material ?? null);
  }

  function applySnapshot(snapshot) {
    current = snapshot;
    if (snapshot) acceptedAt = performance.now();
    render();
  }

  function scheduleExpiry() {
    clearTimeout(expiryTimer);
    if (!current || document.hidden) return;

    const retention = idleSlowed ? idleRetentionMs : snapshotRetentionMs;
    const remaining = retention - (performance.now() - acceptedAt);
    if (remaining <= 0) {
      applySnapshot(null);
      return;
    }
    expiryTimer = setTimeout(() => {
      if (!document.hidden) applySnapshot(null);
    }, remaining);
  }

  async function refresh() {
    if (document.hidden || fetching) return;
    clearTimeout(timer);
    fetching = true;
    let delay = activePollMs;
    try {
      const response = await fetch('/api/appearance/theme.json', {
        signal: AbortSignal.timeout(1500),
        // Conditional revalidation: an unchanged theme answers 304, which skips
        // JSON parsing and the material-variable validation below entirely.
        headers: lastEtag ? { 'If-None-Match': lastEtag } : {},
      });
      if (response.status === 304 && !current) {
        // Rare path: the local copy expired away while the server kept the same
        // theme. A 304 cannot rebuild it, so drop the validator and pull the
        // full body once -- identical to the pre-ETag behavior.
        lastEtag = '';
        const full = await fetch('/api/appearance/theme.json', {
          signal: AbortSignal.timeout(1500),
        });
        if (full.status === 204) {
          applySnapshot(null);
          delay = idlePollMs;
        } else if (full.status < 500) {
          const accepted = full.status === 200 && full.headers.get('X-Neko-Appearance-Version') === '1'
            ? await full.json()
            : null;
          applySnapshot(accepted?.version === 1 ? accepted : null);
          lastEtag = accepted?.version === 1 ? (full.headers.get('ETag') || '') : '';
        }
      } else if (response.status === 304) {
        // Server confirmed the snapshot is unchanged: keep the rendered state,
        // just renew the retention window so it does not expire away.
        acceptedAt = performance.now();
      } else if (response.status === 204) {
        lastEtag = '';
        applySnapshot(null);
        delay = idlePollMs;
      } else if (response.status < 500) {
        const accepted = response.status === 200 && response.headers.get('X-Neko-Appearance-Version') === '1'
          ? await response.json()
          : null;
        applySnapshot(accepted?.version === 1 ? accepted : null);
        lastEtag = accepted?.version === 1 ? (response.headers.get('ETag') || '') : '';
      }
    } catch {
      // Keep the last accepted snapshot until it expires, and retry sooner.
    } finally {
      idleSlowed = performance.now() - lastActivityAt >= idleSlowAfterMs;
      scheduleExpiry();
      fetching = false;
      if (!document.hidden) timer = setTimeout(refresh, idleSlowed ? idlePollMs : delay);
    }
  }

  function handleVisibilityChange() {
    if (document.hidden) {
      clearTimeout(timer);
      clearTimeout(expiryTimer);
    } else {
      // Keep the previous render on screen until the fresh request settles.
      noteActivity();
      void refresh();
    }
  }

  // Only the user coming back makes the slow cadence wrong, so the listener is
  // passive and never cancels the gesture.
  function noteActivity() {
    lastActivityAt = performance.now();
    if (!idleSlowed) return;
    idleSlowed = false;
    if (document.hidden || fetching) return;
    clearTimeout(timer);
    timer = setTimeout(refresh, 0);
  }

  for (const eventName of ['pointerdown', 'keydown', 'wheel', 'touchstart']) {
    window.addEventListener(eventName, noteActivity, { capture: true, passive: true });
  }

  new MutationObserver(render).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
  document.addEventListener('visibilitychange', handleVisibilityChange);
  void refresh();
})();
