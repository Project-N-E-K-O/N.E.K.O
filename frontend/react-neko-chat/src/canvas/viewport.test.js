import { afterEach, expect, it, vi } from 'vitest';
import { waitFor } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const source = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), '../../../../static/canvas/viewport.js'), 'utf8');
afterEach(() => {
  delete window.nekoCanvasHost;
  delete window.__NEKO_REACT_CHAT_ASSET_VERSION__;
  document.head.querySelectorAll('[data-viewport-test]').forEach(element => element.remove());
  document.body.replaceChildren();
  history.replaceState(null, '', '/');
  vi.restoreAllMocks();
});
function setup() {
  document.body.innerHTML = '<div id="neko-canvas-status"></div>';
  history.replaceState(null, '', '/static/canvas/viewport.html?version=test%20asset&displayId=2');
  window.nekoCanvasHost = { getState: vi.fn(async () => ({ documentEpoch: 9 })), ready: vi.fn(async () => {}) };
  const assets = [];
  const append = document.head.append.bind(document.head);
  vi.spyOn(document.head, 'append').mockImplementation(element => {
    element.dataset.viewportTest = '';
    assets.push(element); append(element);
  });
  new Function(source)();
  return assets;
}
it('loads the shared renderer and theme/i18n only, then starts its host bridge after both stylesheets load', async () => {
  const assets = setup();
  expect(window.__NEKO_REACT_CHAT_ASSET_VERSION__).toBe('test asset');
  expect(assets).toHaveLength(5);
  expect(assets.every(element => (element.src || element.href).endsWith('?v=test%20asset'))).toBe(true);
  expect(assets.map(element => element.src || element.href).join('\n')).not.toContain('/app.js');
  const scripts = assets.filter(element => element.tagName === 'SCRIPT');
  const styles = assets.filter(element => element.tagName === 'LINK');
  scripts.forEach(element => element.dispatchEvent(new Event('load')));
  styles[0].dispatchEvent(new Event('load'));
  await Promise.resolve();
  expect(assets).toHaveLength(5);
  styles[1].dispatchEvent(new Event('load'));
  await waitFor(() => expect(assets).toHaveLength(6));
  expect(assets[5].src).toContain('/static/app/app-canvas-host.js?v=test%20asset');
  assets[5].dispatchEvent(new Event('load'));
  expect(window.nekoCanvasHost.ready).not.toHaveBeenCalled(); // React, not asset loading, acknowledges readiness.
});
it('reports a failed viewport asset to the native readiness gate', async () => {
  const assets = setup();
  assets[0].dispatchEvent(new Event('error'));
  await waitFor(() => expect(window.nekoCanvasHost.ready).toHaveBeenCalledWith({ ready: false, documentEpoch: 9, error: 'viewport_load_failed' }));
  expect(document.getElementById('neko-canvas-status').textContent).toBe('Canvas could not change state.');
});
