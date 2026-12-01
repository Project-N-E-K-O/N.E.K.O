/* Apply typed appearance data to host-owned styles. */
(() => {
  'use strict';
  const root = document.documentElement;
  const colors = ['accent', 'surface', 'text', 'assistant_bubble', 'user_bubble', 'tint'];
  const colorPattern = /^#[0-9a-f]{6}([0-9a-f]{2})?$/i;
  const imagePattern = /^[0-9a-f]{64}$/;
  const prefix = '--neko-appearance-';
  let current = null;
  let applied = new Map();
  let timer = null;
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

  async function refresh() {
    if (document.hidden || fetching) return;
    clearTimeout(timer);
    fetching = true;
    let snapshot = null;
    try {
      const response = await fetch('/api/appearance/theme.json', {
        signal: AbortSignal.timeout(1500),
      });
      if (response.status === 200 && response.headers.get('X-Neko-Appearance-Version') === '1') {
        const candidate = await response.json();
        if (candidate?.version === 1) snapshot = candidate;
      }
    } catch {
      // Unavailable state restores native styling.
    } finally {
      current = snapshot;
      render();
      fetching = false;
      timer = setTimeout(refresh, current ? 3000 : 15000);
    }
  }

  new MutationObserver(render).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
  document.addEventListener('visibilitychange', refresh);
  void refresh();
})();
