import { ensureAppShellRegistry } from '../runtime-registry';

// Standalone chat window (`templates/chat.html`: `/chat` and `/chat_full`) shell entry.
// Top-level evaluation MUST stay strictly side-effect-free.
ensureAppShellRegistry();
