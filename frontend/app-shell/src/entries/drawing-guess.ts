import { ensureAppShellRegistry } from '../runtime-registry';
import { initAppState } from '../foundation/app-state';
import { init as initAudioPlayback } from '../media/app-audio-playback.js';

// This mini-game plays host audio but never owns the microphone or desktop capture.
const registry = ensureAppShellRegistry();
registry.registerDomain('app-state', { init: initAppState });
registry.registerDomain('app-audio-playback', { requiresGlobals: ['appState'], init: initAudioPlayback });
