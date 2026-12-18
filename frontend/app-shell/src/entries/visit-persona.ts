import { ensureAppShellRegistry } from '../runtime-registry';
import { initVisitPersonaPanel } from '../foundation/visit-persona-panel';

const registry = ensureAppShellRegistry();
registry.registerDomain('visit-persona-panel', { init: initVisitPersonaPanel });
