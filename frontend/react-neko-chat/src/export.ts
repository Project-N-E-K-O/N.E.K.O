import {
  mount,
  mountAvatarToolEditor,
  mountChatWindow,
  unmount,
  unmountChatWindow,
} from './mount';
import { mountPluginContent, unmountPluginContent } from './mount-plugin-content';
import { mountCanvasSurface, unmountCanvasSurface } from './canvas/mount-canvas';

const api = {
  mount,
  unmount,
  mountChatWindow,
  mountAvatarToolEditor,
  unmountChatWindow,
  mountPluginContent,
  unmountPluginContent,
  mountCanvasSurface,
  unmountCanvasSurface,
};

declare global {
  interface Window {
    NekoChatWindow?: typeof api;
  }
}

if (typeof window !== 'undefined') {
  window.NekoChatWindow = api;
  window.dispatchEvent(new Event('neko-plugin-content-ready'));
}

export {
  mountAvatarToolEditor,
  mountChatWindow,
  unmountChatWindow,
  mountPluginContent,
  unmountPluginContent,
  mountCanvasSurface,
  unmountCanvasSurface,
};
export type { PluginContentBlock } from './mount-plugin-content';
