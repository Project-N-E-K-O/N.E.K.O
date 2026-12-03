import React from 'react';
import ReactDOM from 'react-dom/client';
import App, { type ChatWindowProps } from './App';
import AvatarToolStandaloneEditor from './AvatarToolStandaloneEditor';
import ChatErrorBoundary from './ChatErrorBoundary';
import { safeParseChatWindowProps } from './message-schema';
import '@xyflow/react/dist/style.css';
import './styles.css';

const roots = new WeakMap<HTMLElement, ReactDOM.Root>();
let chatRenderSeq = 0;

export function mount(container: HTMLElement, props: ChatWindowProps = {}) {
  const normalizedProps = safeParseChatWindowProps(props);
  const existingRoot = roots.get(container);
  chatRenderSeq += 1;
  const tree = (
    <React.StrictMode>
      <ChatErrorBoundary resetKey={chatRenderSeq}>
        <App {...normalizedProps} />
      </ChatErrorBoundary>
    </React.StrictMode>
  );

  if (existingRoot) {
    existingRoot.render(tree);
    return existingRoot;
  }

  const root = ReactDOM.createRoot(container);
  root.render(tree);
  roots.set(container, root);
  return root;
}

export function unmount(container: HTMLElement) {
  const root = roots.get(container);
  if (!root) return;
  root.unmount();
  roots.delete(container);
}

export function mountAvatarToolEditor(container: HTMLElement) {
  const existingRoot = roots.get(container);
  const editor = (
    <React.StrictMode>
      <AvatarToolStandaloneEditor />
    </React.StrictMode>
  );
  if (existingRoot) {
    existingRoot.render(editor);
    return existingRoot;
  }
  const root = ReactDOM.createRoot(container);
  root.render(editor);
  roots.set(container, root);
  return root;
}

export const mountChatWindow = mount;
export const unmountChatWindow = unmount;
