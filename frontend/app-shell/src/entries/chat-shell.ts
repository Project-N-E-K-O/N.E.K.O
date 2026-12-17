import { ensureAppShellRegistry } from '../runtime-registry';
import { registerCatResourceRegistryDomain } from '../avatar/cat-resource-registry';
import { registerChatHostCoreDomain } from '../chat-host';
import { registerInterpageDomain } from '../interpage/listeners-and-api';
import { registerUiDomain } from '../ui/wrapup-final-guards';

// Standalone chat window (`templates/chat.html`: `/chat` and `/chat_full`) shell entry.
// Top-level evaluation MUST stay strictly side-effect-free.
const registry = ensureAppShellRegistry();
registerCatResourceRegistryDomain(registry);
registerChatHostCoreDomain(registry);
registerInterpageDomain(registry);
registerUiDomain(registry);
