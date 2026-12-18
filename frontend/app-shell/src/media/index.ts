import type { AppShellRegistry } from '@neko/shared-contracts';
import { init as initDesktopCaptureProvider } from './desktop-capture-provider';
import { init as initAudioPlayback } from './app-audio-playback.js';
import { init as initSpatialAudio } from './app-spatial-audio';
import { init as initVoiceReadiness } from './app-voice-readiness';
import { init as initAudioCapture } from './app-audio-capture.js';
import { init as initCaptureMask } from './app-capture-mask';
import { init as initScreen } from './app-screen.js';
import { init as initCrop } from './app-crop.js';
import { init as initButtons } from './app-buttons.js';
import { init as initMutedLipsync } from './app-muted-lipsync';
import { init as initDesktopWindowSensing } from './app-desktop-window-sensing';
import { init as initActivitySignal } from './app-activity-signal';
import { init as initGameVoiceControl } from './app-game-voice-control';

// Registration is pure. Each template activates these factories in its original script slots.
export function registerMediaDomains(registry: AppShellRegistry): void {
  registry.registerDomain('desktop-capture-provider', { init: initDesktopCaptureProvider });
  registry.registerDomain('app-audio-playback', { requiresGlobals: ['appState'], init: initAudioPlayback });
  registry.registerDomain('app-spatial-audio', { init: initSpatialAudio });
  registry.registerDomain('app-voice-readiness', { init: initVoiceReadiness });
  registry.registerDomain('app-audio-capture', { requiresGlobals: ['appState'], init: initAudioCapture });
  registry.registerDomain('app-capture-mask', { init: initCaptureMask });
  registry.registerDomain('app-screen', { requiresGlobals: ['appState'], init: initScreen });
  registry.registerDomain('app-crop', { init: initCrop });
  registry.registerDomain('app-buttons', { requiresGlobals: ['appState'], init: initButtons });
}

export function registerPetMediaDomains(registry: AppShellRegistry): void {
  registry.registerDomain('app-muted-lipsync', { requiresGlobals: ['appState'], init: initMutedLipsync });
  registry.registerDomain('app-desktop-window-sensing', { init: initDesktopWindowSensing });
  registry.registerDomain('app-activity-signal', { init: initActivitySignal });
  registry.registerDomain('app-game-voice-control', { init: initGameVoiceControl });
}
