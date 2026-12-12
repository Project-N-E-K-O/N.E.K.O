import { afterEach, expect, it, vi } from 'vitest';
import { waitFor } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const source = readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), '../../../../static/app/app-canvas-host.js'), 'utf8');

afterEach(() => {
  window.dispatchEvent(new Event('pagehide'));
  delete window.nekoCanvasHost;
  delete window.NekoChatWindow;
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

it('reports resident host errors without invoking the retired activation entry', async () => {
  document.body.innerHTML = '';
  const toast = vi.fn();
  vi.stubGlobal('showStatusToast', toast);
  vi.stubGlobal('t', key => key === 'canvas.hostFailed' ? '画布状态未能切换。' : key);
  window.NekoChatWindow = { mountCanvasSurface: vi.fn(), unmountCanvasSurface: vi.fn() };
  const setActive = vi.fn();
  window.nekoCanvasHost = { getState: async () => ({ context: 'pet', active: false, error: 'native_transition_failed' }), subscribe: () => () => {}, setActive };
  new Function(source)();
  if (document.readyState === 'loading') document.dispatchEvent(new Event('DOMContentLoaded'));
  window.dispatchEvent(new Event('neko:canvas-enter'));
  await waitFor(() => expect(toast).toHaveBeenCalledWith('画布状态未能切换。', 4000));
  expect(window.NekoChatWindow.mountCanvasSurface).not.toHaveBeenCalled();
  expect(setActive).not.toHaveBeenCalled();
});

it('a thrown host operation error does not hide a later viewport load failure', async () => {
  document.body.innerHTML = '<div id="neko-canvas-root"></div>';
  const toast = vi.fn();
  vi.stubGlobal('showStatusToast', toast);
  vi.stubGlobal('changeLanguage', vi.fn(async () => { throw Error('locale failed'); }));
  let mounted;
  const ready = vi.fn(async () => {});
  window.NekoChatWindow = { mountCanvasSurface: (_root, _state, callback) => { mounted = callback; }, unmountCanvasSurface: vi.fn() };
  window.nekoCanvasHost = { getState: async () => ({ context: 'viewport', active: true, documentEpoch: 7, language: document.documentElement.lang === 'ja' ? 'ko' : 'ja' }),
    subscribe: () => () => {}, setActive: vi.fn(), ready };
  new Function(source)();
  if (document.readyState === 'loading') document.dispatchEvent(new Event('DOMContentLoaded'));
  await waitFor(() => expect(toast).toHaveBeenCalledTimes(1));
  mounted(Error('workdesk_read_failed'));
  await waitFor(() => expect(toast).toHaveBeenCalledTimes(2));
  expect(ready).toHaveBeenCalledExactlyOnceWith({ ready: false, error: 'viewport_load_failed', documentEpoch: 7 });
});

it('acknowledges an inactive viewport only after its shared React mount is ready and keeps it mounted while hidden', async () => {
  document.body.innerHTML = '<div id="neko-canvas-root"></div>';
  let update;
  let onReady;
  const ready = vi.fn(async () => {});
  const mount = vi.fn((_root, _state, callback) => { onReady = callback; });
  const unmount = vi.fn();
  window.NekoChatWindow = { mountCanvasSurface: mount, unmountCanvasSurface: unmount };
  window.nekoCanvasHost = { getState: async () => ({ context: 'viewport', active: false, documentEpoch: 5 }),
    subscribe: callback => { update = callback; return () => {}; }, setActive: async () => ({ active: true }), ready };
  new Function(source)();
  if (document.readyState === 'loading') document.dispatchEvent(new Event('DOMContentLoaded'));
  await waitFor(() => expect(mount).toHaveBeenCalledTimes(1));
  expect(ready).not.toHaveBeenCalled();
  onReady(); onReady();
  await waitFor(() => expect(ready).toHaveBeenCalledExactlyOnceWith({ ready: true, documentEpoch: 5 }));
  update({ context: 'viewport', active: true });
  update({ context: 'viewport', active: false });
  expect(mount).toHaveBeenCalledTimes(3);
  expect(unmount).not.toHaveBeenCalled();
  window.dispatchEvent(new Event('pagehide'));
  expect(unmount).toHaveBeenCalledTimes(1);
});

it('forwards a workdesk initialization error as ready:false and can acknowledge a successful retry', async () => {
  document.body.innerHTML = '<div id="neko-canvas-root"></div>';
  let mounted;
  const ready = vi.fn(async () => {});
  window.NekoChatWindow = { mountCanvasSurface: (_root, _state, callback) => { mounted = callback; }, unmountCanvasSurface: vi.fn() };
  window.nekoCanvasHost = { getState: async () => ({ context: 'viewport', active: true, documentEpoch: 6 }), subscribe: () => () => {}, setActive: vi.fn(), ready };
  new Function(source)();
  if (document.readyState === 'loading') document.dispatchEvent(new Event('DOMContentLoaded'));
  await waitFor(() => expect(mounted).toBeTypeOf('function'));
  mounted(Error('workdesk_read_failed'));
  await waitFor(() => expect(ready).toHaveBeenCalledExactlyOnceWith({ ready: false, error: 'viewport_load_failed', documentEpoch: 6 }));
  mounted();
  await waitFor(() => expect(ready).toHaveBeenLastCalledWith({ ready: true, documentEpoch: 6 }));
});
