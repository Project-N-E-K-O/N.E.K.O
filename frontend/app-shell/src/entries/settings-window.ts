import { ensureAppShellRegistry } from '../runtime-registry';
import {
  registerSettingsStoreDomain,
  registerDesktopKeysDomain,
  registerShellProviderDomain,
  registerSettingsWindowDomain,
} from '../settings/register-domains';

const registry = ensureAppShellRegistry();
registerSettingsStoreDomain(registry);
registerDesktopKeysDomain(registry);
registerShellProviderDomain(registry);
registerSettingsWindowDomain(registry);

// Apply a provisional system theme before stylesheets, until the shell snapshot arrives.
registry.registerDomain('settings-window-theme', {
  init() {
    try {
      const dark = window.matchMedia?.('(prefers-color-scheme: dark)').matches;
      document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
    } catch { /* Defaults to light if the media query is unavailable. */ }
  },
});
