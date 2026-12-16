import { useCallback, useLayoutEffect, useRef, useSyncExternalStore } from 'react';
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
  const selectorRef = useRef(selector);
  const isEqualRef = useRef(isEqual);
  selectorRef.current = selector;
  isEqualRef.current = isEqual;

  const cacheRef = useRef<{
    store: ChatStore;
    hasValue: boolean;
    selection: T;
  }>({
    store,
    hasValue: false,
    selection: undefined as T,
  });

  const committedRef = useRef<{
    store: ChatStore;
    hasValue: boolean;
    value: T;
  }>({
    store,
    hasValue: false,
    value: undefined as T,
  });

  if (cacheRef.current.store !== store) {
    cacheRef.current = {
      store,
      hasValue: false,
      selection: undefined as T,
    };
    committedRef.current = {
      store,
      hasValue: false,
      value: undefined as T,
    };
  }

  const getSelection = useCallback((): T => {
    const nextSelection = selectorRef.current(store.getSnapshot());
    const cache = cacheRef.current;
    if (cache.store === store && cache.hasValue && isEqualRef.current(cache.selection, nextSelection)) {
      return cache.selection;
    }
    cache.store = store;
    cache.hasValue = true;
    cache.selection = nextSelection;
    return nextSelection;
  }, [store]);

  const subscribe = useCallback(
    (onStoreChange: () => void) =>
      store.subscribeSlice(
        (slices) => selectorRef.current(slices),
        onStoreChange,
        (_prevEntryValue, next) => {
          const committed = committedRef.current;
          return committed.store === store
            && committed.hasValue
            && isEqualRef.current(committed.value, next);
        },
      ),
    [store],
  );

  const selection = useSyncExternalStore(subscribe, getSelection, getSelection);

  useLayoutEffect(() => {
    committedRef.current = {
      store,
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
