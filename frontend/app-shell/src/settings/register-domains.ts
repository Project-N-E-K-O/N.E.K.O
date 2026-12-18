import type { AppShellRegistry } from '@neko/shared-contracts';
import { init as initSettingsStore } from './app-settings-store.js';
import { init as initDesktopKeys } from './app-settings-desktop-keys';
import { init as initShellProvider } from './app-settings-shell-provider';
import { init as initSettingsWindow } from './app-settings-window';
import { init as initCharacter } from './app-character.js';
import { init as initSettings } from './app-settings.js';
import { init as initStorageLocation } from './app-storage-location.js';

export function registerSettingsStoreDomain(registry: AppShellRegistry): void {
  registry.registerDomain('app-settings-store', { init: initSettingsStore });
}

export function registerDesktopKeysDomain(registry: AppShellRegistry): void {
  registry.registerDomain('app-settings-desktop-keys', { init: initDesktopKeys });
}

export function registerShellProviderDomain(registry: AppShellRegistry): void {
  registry.registerDomain('app-settings-shell-provider', { init: initShellProvider });
}

export function registerSettingsWindowDomain(registry: AppShellRegistry): void {
  registry.registerDomain('app-settings-window', { init: initSettingsWindow });
}

export function registerCharacterDomain(registry: AppShellRegistry): void {
  registry.registerDomain('app-character', { requiresGlobals: ['appState'], init: initCharacter });
}

export function registerSettingsDomain(registry: AppShellRegistry): void {
  registry.registerDomain('app-settings', { requiresGlobals: ['appState', 'appConst', 'appUtils'], init: initSettings });
}

export function registerStorageLocationDomain(registry: AppShellRegistry): void {
  registry.registerDomain('app-storage-location', { init: initStorageLocation });
}
