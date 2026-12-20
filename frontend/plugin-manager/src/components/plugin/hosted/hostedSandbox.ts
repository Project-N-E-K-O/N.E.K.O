/**
 * What the frame of a Hosted TSX panel may do. The browser test of the runtime builds its own frame,
 * so it takes these from here as well (e2e/hosted-runtime.spec.ts), and
 * tests/unit/test_frontend_web_security_contracts.py reads the sandbox values from this file.
 *
 * allow-forms: without it the browser drops a submit before it dispatches the event, and `onSubmit`
 * never runs. The panel gains its own handlers and nothing else: form-action 'none' keeps its forms,
 * also those of a srcdoc, blob or data frame inside it, from reaching an address, and ui-kit/runtime.js
 * keeps the browser's own submission from reloading the panel, which form-action does not cover.
 *
 * A page from the network does not inherit the policy: one the panel embeds or moves to can submit its
 * own forms. It could always send the same with fetch, which the sandbox never stopped.
 */
export const HOSTED_TSX_SANDBOX = 'allow-scripts allow-forms'
export const HOSTED_TSX_POLICY = `<meta http-equiv="Content-Security-Policy" content="form-action 'none'" />`
/** A Markdown page has no handlers for a form to run. */
export const HOSTED_MARKDOWN_SANDBOX = 'allow-scripts'
