import { useCallback, useLayoutEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import type { ChatStore, ChatStoreSlices } from './chat-store';

export function shallowEqualObject<T extends Record<string, unknown>>(a: T, b: T): boolean {
  if (Object.is(a, b)) return true;
  const keysA = Object.keys(a);
  const keysB = Object.keys(b);
  if (keysA.length !== keysB.length) return false;
  for (let i = 0; i < keysA.length; i += 1) {
    const key = keysA[i];
    if (!Object.prototype.hasOwnProperty.call(b, key) || !Object.is(a[key], b[key])) {
      return false;
    }
  }
  return true;
}

export function useChatStoreSelector<T>(
  store: ChatStore,
  selector: (slices: ChatStoreSlices) => T,
  isEqual: (a: T, b: T) => boolean = Object.is,
): T {
  // Only updated inside useLayoutEffect (post-commit) so speculative / suspended
  // concurrent renders never hijack the active committed subscription.
  const committedRef = useRef<{
    store: ChatStore;
    selector: (slices: ChatStoreSlices) => T;
    isEqual: (a: T, b: T) => boolean;
    hasValue: boolean;
    value: T;
  }>({
    store,
    selector,
    isEqual,
    hasValue: false,
    value: undefined as T,
  });

  const getSelection = useMemo(() => {
    let hasMemo = false;
    let memoizedSnapshot: ChatStoreSlices | null = null;
    let memoizedSelection: T;

    return (): T => {
      const nextSnapshot = store.getSnapshot();
      if (hasMemo && Object.is(memoizedSnapshot, nextSnapshot)) {
        return memoizedSelection;
      }

      const nextSelection = selector(nextSnapshot);
      const committed = committedRef.current;

      if (hasMemo && isEqual(memoizedSelection, nextSelection)) {
        memoizedSnapshot = nextSnapshot;
        return memoizedSelection;
      }

      if (committed.hasValue && committed.store === store && isEqual(committed.value, nextSelection)) {
        hasMemo = true;
        memoizedSnapshot = nextSnapshot;
        memoizedSelection = committed.value;
        return committed.value;
      }

      hasMemo = true;
      memoizedSnapshot = nextSnapshot;
      memoizedSelection = nextSelection;
      return nextSelection;
    };
  }, [store, selector, isEqual]);

  const subscribe = useCallback(
    (onStoreChange: () => void) =>
      store.subscribeSlice(
        (slices) => {
          const committed = committedRef.current;
          return committed.store === store ? committed.selector(slices) : undefined;
        },
        onStoreChange,
        (_prevEntryValue, next) => {
          const committed = committedRef.current;
          return committed.store === store
            && committed.hasValue
            && committed.isEqual(committed.value, next as T);
        },
      ),
    [store],
  );

  const selection = useSyncExternalStore(subscribe, getSelection, getSelection);

  useLayoutEffect(() => {
    committedRef.current = {
      store,
      selector,
      isEqual,
      hasValue: true,
      value: selection,
    };
  });

  return selection;
}

export function useChatStoreErrorResetSeq(store: ChatStore): number {
  const subscribe = useCallback(
    (onStoreChange: () => void) => store.subscribeErrorReset(onStoreChange),
    [store],
  );
  const getSnapshot = useCallback(() => store.getErrorResetSeq(), [store]);
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}
