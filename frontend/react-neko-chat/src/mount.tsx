import React from 'react';
import { PracticeRoot } from './practice';
import ReactDOM from 'react-dom/client';
import { StoreChatWindowRoot, type ChatWindowProps } from './App';
import AvatarToolStandaloneEditor from './avatar-tools/manager/AvatarToolStandaloneEditor';
import ChatErrorBoundary from './ui/ChatErrorBoundary';
import { createChatStore, type ChatStore } from './chat-store';
import { useChatStoreErrorResetSeq } from './useChatStore';
import '@xyflow/react/dist/style.css';
import './styles.css';

type MountedEntry = {
  root: ReactDOM.Root;
  store: ChatStore | null;
  ownsStore: boolean;
};

const mountedContainers = new WeakMap<HTMLElement, MountedEntry>();
const storeBoundaryKeys = new WeakMap<ChatStore, number>();
let nextStoreBoundaryKey = 0;

function getStoreBoundaryKey(store: ChatStore): number {
  let key = storeBoundaryKeys.get(store);
  if (key === undefined) {
    nextStoreBoundaryKey += 1;
    key = nextStoreBoundaryKey;
    storeBoundaryKeys.set(store, key);
  }
  return key;
}

export function StoreErrorBoundaryHost({
  store,
  children,
}: {
  store: ChatStore;
  children?: React.ReactNode;
}) {
  const resetKey = useChatStoreErrorResetSeq(store);
  const storeKey = getStoreBoundaryKey(store);
  return (
    <ChatErrorBoundary key={storeKey} resetKey={resetKey}>
      {children}
    </ChatErrorBoundary>
  );
}

function renderStoreTree(
  container: HTMLElement,
  store: ChatStore,
  ownsStore: boolean,
): ReactDOM.Root {
  const existing = mountedContainers.get(container);
  if (existing && existing.store === store) {
    return existing.root;
  }

  if (existing && existing.store && existing.ownsStore) {
    existing.store.dispose();
  }

  const root = existing ? existing.root : ReactDOM.createRoot(container);
  const tree = (
    <React.StrictMode>
      <StoreErrorBoundaryHost store={store}>
        <PracticeRoot.Provider value={container}>
          <StoreChatWindowRoot store={store} legacyWindowCaptionFallback={ownsStore} />
        </PracticeRoot.Provider>
      </StoreErrorBoundaryHost>
    </React.StrictMode>
  );
  root.render(tree);
  mountedContainers.set(container, { root, store, ownsStore });
  return root;
}

export function mountWithStore(container: HTMLElement, store: ChatStore) {
  return renderStoreTree(container, store, false);
}

export function mount(container: HTMLElement, props: ChatWindowProps = {}) {
  const existing = mountedContainers.get(container);
  if (existing && existing.ownsStore && existing.store) {
    existing.store.ingestLegacyProps(props as Record<string, unknown>);
    return existing.root;
  }

  // Validate and ingest initial props before creating a React root so invalid
  // non-message props throw without leaving a half-mounted root behind.
  const store = createChatStore();
  store.ingestLegacyProps(props as Record<string, unknown>);
  return renderStoreTree(container, store, true);
}

export function unmount(container: HTMLElement) {
  const entry = mountedContainers.get(container);
  if (!entry) return;
  mountedContainers.delete(container);
  entry.root.unmount();
  if (entry.ownsStore) {
    entry.store?.dispose();
  }
}

export function mountAvatarToolEditor(container: HTMLElement) {
  const existing = mountedContainers.get(container);
  if (existing?.store && existing.ownsStore) {
    existing.store.dispose();
  }
  const editor = (
    <React.StrictMode>
      <AvatarToolStandaloneEditor />
    </React.StrictMode>
  );
  if (existing) {
    existing.root.render(editor);
    mountedContainers.set(container, { root: existing.root, store: null, ownsStore: false });
    return existing.root;
  }
  const root = ReactDOM.createRoot(container);
  root.render(editor);
  mountedContainers.set(container, { root, store: null, ownsStore: false });
  return root;
}

export const mountChatWindow = mount;
export const unmountChatWindow = unmount;
