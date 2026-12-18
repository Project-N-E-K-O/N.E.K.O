import { ensureAppShellRegistry } from '../runtime-registry';
import { registerCatResourceRegistryDomain } from '../avatar/cat-resource-registry';
import { registerAvatarUiButtonsBaseDomain } from '../avatar/floating-controls';
import { registerAvatarUiButtonsDesktopWindowDomain } from '../avatar/desktop-window';
import { registerAvatarUiButtonsHomeExtrasDomain } from '../avatar/home-extras';
import { registerChatHostCoreDomain } from '../chat-host';
import { registerChatHostSurfaceDomain } from '../chat-host/surface';
import { registerInterpageDomain } from '../interpage/listeners-and-api';
import { registerUiDomain } from '../ui/wrapup-final-guards';
import {
  registerSettingsStoreDomain,
  registerDesktopKeysDomain,
  registerCharacterDomain,
  registerSettingsDomain,
  registerStorageLocationDomain,
} from '../settings/register-domains';
import { registerCharacterProfileSyncDomain } from '../settings/character-profile-sync';

// Main desktop/web pet window (`templates/index.html`) shell entry.
// Top-level evaluation MUST stay strictly side-effect-free: only register pure
// domain factories onto `window.__NEKO_APP_SHELL__` without reading DOM,
// network, timers, or upstream classic-script globals.
const registry = ensureAppShellRegistry();
registerCatResourceRegistryDomain(registry);
registerAvatarUiButtonsBaseDomain(registry);
registerAvatarUiButtonsHomeExtrasDomain(registry);
registerAvatarUiButtonsDesktopWindowDomain(registry);
registerChatHostCoreDomain(registry);
registerChatHostSurfaceDomain(registry);
registerInterpageDomain(registry);
registerUiDomain(registry);
registerSettingsStoreDomain(registry);
registerDesktopKeysDomain(registry);
registerCharacterProfileSyncDomain(registry);
registerCharacterDomain(registry);
registerSettingsDomain(registry);
registerStorageLocationDomain(registry);
