/**
 * What the frame of a Hosted TSX panel may do. The browser test of the runtime builds its own frame,
 * so it takes these two from here as well (e2e/hosted-runtime.spec.ts).
 *
 * allow-forms: without it the browser drops a submit before it dispatches the event, and `onSubmit`
 * never runs. The panel gains its own handlers and nothing else: form-action 'none' keeps every form,
 * also one in a frame inside the panel, from reaching an address, and ui-kit/runtime.js keeps the
 * browser's own submission from reloading the panel, which form-action does not cover.
 */
export const HOSTED_TSX_SANDBOX = 'allow-scripts allow-forms'
export const HOSTED_TSX_POLICY = `<meta http-equiv="Content-Security-Policy" content="form-action 'none'" />`
