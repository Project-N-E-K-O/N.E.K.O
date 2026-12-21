import { ensureAppShellRegistry } from '../runtime-registry';
import { registerAgentHudDomains } from '../features';

registerAgentHudDomains(ensureAppShellRegistry());
