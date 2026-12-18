import { ensureAppShellRegistry } from '../runtime-registry';
import { registerPromptSharedDomain } from '../features';

registerPromptSharedDomain(ensureAppShellRegistry());
