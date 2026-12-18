import { ensureAppShellRegistry } from '../runtime-registry';
import { registerFoundationDomains } from '../foundation';
import { registerCatResourceRegistryDomain } from '../avatar/cat-resource-registry';
import { registerChatHostCoreDomain } from '../chat-host';
import { registerChatHostSurfaceDomain } from '../chat-host/surface';
import { registerInterpageDomain } from '../interpage/listeners-and-api';
import { registerUiDomain } from '../ui/wrapup-final-guards';

// Standalone chat window (`templates/chat.html`: `/chat` and `/chat_full`) shell entry.
// Top-level evaluation MUST stay strictly side-effect-free.
const registry = ensureAppShellRegistry();
registerFoundationDomains(registry);
registerCatResourceRegistryDomain(registry);
registerChatHostCoreDomain(registry);
registerChatHostSurfaceDomain(registry);
registerInterpageDomain(registry);
registerUiDomain(registry);
