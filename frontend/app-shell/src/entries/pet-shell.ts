import { ensureAppShellRegistry } from '../runtime-registry';
import { registerInterpageDomain } from '../interpage/listeners-and-api';
import { registerUiDomain } from '../ui/wrapup-final-guards';

// Main desktop/web pet window (`templates/index.html`) shell entry.
// Top-level evaluation MUST stay strictly side-effect-free: only register pure
// domain factories onto `window.__NEKO_APP_SHELL__` without reading DOM,
// network, timers, or upstream classic-script globals.
const registry = ensureAppShellRegistry();
registerInterpageDomain(registry);
registerUiDomain(registry);
