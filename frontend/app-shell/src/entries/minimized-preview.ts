import { ensureAppShellRegistry } from '../runtime-registry';
import { registerMinimizedMessageViewDomain } from '../chat-host/minimized-message-view';

// Ultra-light preview bundle for `static/minimized-chat-message-preview.html`
// (which enforces strict `script-src 'self'` CSP and must not load chat-shell).
// Top-level evaluation MUST stay strictly side-effect-free.
registerMinimizedMessageViewDomain(ensureAppShellRegistry());
