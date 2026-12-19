/**
 * One host per browsing context. All chat domains in a shell share this
 * module instance, including during the gap between React and visit startup.
 * Never publish incomplete host state on the page or across windows.
 */
export type ChatHostContext = Record<string, any>;

const contexts = new WeakMap<object, ChatHostContext>();

export function getChatHostContext(target: object, initial?: ChatHostContext): ChatHostContext {
    let context = contexts.get(target);
    if (!context) {
        context = initial ?? {};
        contexts.set(target, context);
    }
    return context;
}

/** Explicit factory dependencies stay local to the caller's instance. */
export function resolveChatHostContext(target: object, injected?: ChatHostContext): ChatHostContext {
    if (injected && typeof injected === 'object') return injected;
    return target && typeof target === 'object' ? getChatHostContext(target) : {};
}
