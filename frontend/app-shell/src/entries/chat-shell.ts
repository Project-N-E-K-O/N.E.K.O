import { registerChatFeatures } from '../features';
import { ensureAppShellRegistry } from '../runtime-registry';
import { registerFoundationDomains } from '../foundation';
import { registerMediaDomains } from '../media';
import { registerCatResourceRegistryDomain } from '../avatar/cat-resource-registry';
import { registerChatDomains } from '../chat';
import { registerChatHostCoreDomain } from '../chat-host';
import { registerChatHostSurfaceDomain } from '../chat-host/surface';
import { registerChatHostInteractionDomains } from '../chat-host/interactions';
import { registerInterpageDomain } from '../interpage/listeners-and-api';
import { registerWebSocketDomain } from '../websocket';
import { registerUiDomain } from '../ui/wrapup-final-guards';
import {
  registerSettingsStoreDomain,
  registerCharacterDomain,
  registerSettingsDomain,
} from '../settings/register-domains';
import { registerCharacterProfileSyncDomain } from '../settings/character-profile-sync';

// Standalone chat window (`templates/chat.html`: `/chat` and `/chat_full`) shell entry.
// Top-level evaluation MUST stay strictly side-effect-free.
const registry = ensureAppShellRegistry();
registerFoundationDomains(registry);
registerCatResourceRegistryDomain(registry);
registerChatDomains(registry);
registerChatHostCoreDomain(registry);
registerChatHostSurfaceDomain(registry);
registerChatHostInteractionDomains(registry);
registerInterpageDomain(registry);
registerUiDomain(registry);
registerWebSocketDomain(registry);
registerChatFeatures(registry);
registerMediaDomains(registry);
registerSettingsStoreDomain(registry);
registerCharacterProfileSyncDomain(registry);
registerCharacterDomain(registry);
registerSettingsDomain(registry);
