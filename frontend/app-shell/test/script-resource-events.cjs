'use strict';

// JSDOM leaves external scripts inert in the synchronous template checks.
// Keep real DOM propagation, capture, once, cleanup and errors. Only events
// explicitly issued by the test driver represent a browser fetch completion.
// Ordinary dispatchEvent() reaches the scheduler unchanged.
function scriptResourceEvents(document) {
  const completions = new WeakSet();
  const wrapped = new WeakMap();
  function listener(type, callback) {
    if (type !== 'load' && type !== 'error') return callback;
    if (!wrapped.has(callback)) {
      wrapped.set(callback, event => callback(completions.has(event)
        ? { type: event.type, target: event.target, isTrusted: true }
        : event));
    }
    return wrapped.get(callback);
  }
  return {
    document: new Proxy(document, {
      get(target, key) {
        if (key === 'addEventListener' || key === 'removeEventListener') {
          return (type, callback, ...options) => target[key](type, listener(type, callback), ...options);
        }
        const value = Reflect.get(target, key);
        return typeof value === 'function' ? value.bind(target) : value;
      },
    }),
    complete(script, type = 'load') {
      const event = new document.defaultView.Event(type);
      completions.add(event);
      script.dispatchEvent(event);
    },
  };
}

module.exports = { scriptResourceEvents };
