import { createChatStore } from './chat-store';
import { afterChat } from './composer/AfterChatIdeas';
import { openPractice, setPracticeCue, closePractice, dropPracticeTool, beginPracticeExport } from './practice';
import {
  mount,
  mountAvatarToolEditor,
  mountChatWindow,
  mountWithStore,
  unmount,
  unmountChatWindow,
} from './mount';
import { mountPluginContent, unmountPluginContent } from './mount-plugin-content';

const createStore = createChatStore;

export const practice = {
  open: openPractice, setCue: setPracticeCue, close: closePractice,
  drop: dropPracticeTool, export: beginPracticeExport,
};

const api = {
  afterChat,
  practice,
  mount,
  unmount,
  mountChatWindow,
  unmountChatWindow,
  createStore,
  mountWithStore,
  mountAvatarToolEditor,
  mountPluginContent,
  unmountPluginContent,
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
  afterChat,
  createStore,
  createChatStore,
  mount,
  unmount,
  mountWithStore,
  mountAvatarToolEditor,
  mountChatWindow,
  unmountChatWindow,
  mountPluginContent,
  unmountPluginContent,
};
export type {
  AvatarToolRequestSlice,
  ChatCaptionSlice,
  ChatChromeLabelsSlice,
  ChatComposerSlice,
  ChatExtensionsPatch,
  ChatExtensionsSlice,
  ChatStore,
  ChatStoreSlices,
  ChatSurfaceSlice,
  ChatWindowHandlers,
  DeepReadonly,
  ReadonlyChatMessage,
} from './chat-store';
export type { PluginContentBlock } from './mount-plugin-content';
