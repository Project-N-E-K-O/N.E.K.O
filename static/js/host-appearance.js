/* Apply typed appearance data to host-owned styles. */
(() => {
  'use strict';
  const root = document.documentElement;
  const colors = ['accent', 'surface', 'text', 'assistant_bubble', 'user_bubble', 'tint'];
  const colorPattern = /^#[0-9a-f]{6}([0-9a-f]{2})?$/i;
  const imagePattern = /^[0-9a-f]{64}$/;
  const prefix = '--neko-appearance-';
  const activePollMs = 3000;
  const idlePollMs = 15000;
  const snapshotRetentionMs = 10000;
  let current = null;
  let acceptedAt = 0;
  let applied = new Map();
  let timer = null;
  let expiryTimer = null;
  let fetching = false;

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
    const imageId = palette.background_image_id;
    if (typeof imageId === 'string' && imagePattern.test(imageId)) {
      values.set('background_image_id', 'url("/media/' + imageId + '")');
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
  }

  function applySnapshot(snapshot) {
    current = snapshot;
    if (snapshot) acceptedAt = performance.now();
    render();
  }

  function scheduleExpiry() {
    clearTimeout(expiryTimer);
    if (!current || document.hidden) return;

    const remaining = snapshotRetentionMs - (performance.now() - acceptedAt);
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
    let delay = current ? activePollMs : idlePollMs;
    try {
      const response = await fetch('/api/appearance/theme.json', {
        signal: AbortSignal.timeout(1500),
      });
      if (response.status === 204) {
        applySnapshot(null);
        delay = idlePollMs;
      } else if (response.status < 500) {
        const candidate = response.status === 200 && response.headers.get('X-Neko-Appearance-Version') === '1'
          ? await response.json()
          : null;
        applySnapshot(candidate?.version === 1 ? candidate : null);
        if (current) delay = activePollMs;
      }
    } catch {
      // Keep the last accepted snapshot until it expires, and retry sooner.
    } finally {
      scheduleExpiry();
      fetching = false;
      if (!document.hidden) timer = setTimeout(refresh, delay);
    }
  }

  function handleVisibilityChange() {
    if (document.hidden) {
      clearTimeout(timer);
      clearTimeout(expiryTimer);
    } else {
      // Keep the previous render on screen until the fresh request settles.
      void refresh();
    }
  }

  new MutationObserver(render).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
  document.addEventListener('visibilitychange', handleVisibilityChange);
  void refresh();
})();
