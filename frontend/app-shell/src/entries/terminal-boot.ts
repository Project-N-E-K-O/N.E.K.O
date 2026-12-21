import { ensureAppShellRegistry } from '../runtime-registry';
import { initAppReadonlyLock } from '../foundation/app-readonly-lock';
import { initAppTerminalControl } from '../foundation/app-terminal-control';
import { initSessionControlStore } from '../foundation/session-control-store';

// Both main windows install the read-only capture listeners before loading
// the larger page shell. Activation still happens in the original init.js slots.
const registry = ensureAppShellRegistry();
registry.registerDomain('app-readonly-lock', { init: initAppReadonlyLock });
registry.registerDomain('app-terminal-control', { init: initAppTerminalControl });
registry.registerDomain('session-control-store', { init: initSessionControlStore });
