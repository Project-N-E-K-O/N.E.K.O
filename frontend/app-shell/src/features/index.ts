import type { AppShellRegistry } from '@neko/shared-contracts';
import { initActionControl } from '../foundation/action-control';
import { init as initAgent } from './app-agent';
import { init as initAutoGoodbye } from './app-auto-goodbye';
import { init as initAutostartPrompt } from './app-autostart-prompt';
import { init as initAutostartProvider } from './app-autostart-provider';
import { init as initCatMindDebug } from './app-cat-mind-debug';
import { init as initCatMind } from './app-cat-mind';
import { init as initContextPrompt } from './app-context-prompt';
import { init as initMusicDispatch } from './app-music-dispatch';
import { init as initNekopowerAsk } from './app-nekopower-ask';
import { init as initPluginViews } from './app-plugin-views';
import { init as initProactive } from './app-proactive';
import { init as initPromptShared } from './app-prompt-shared';
import { init as initRecommendations } from './app-recommendations';
import { init as initTheaterRuntime } from './app-theater-runtime';

// The script slot, not the order below, decides when a browser API becomes live.
// Keeping the subpage groups independent lets Vite drop the unused host modules.
export function registerPromptSharedDomain(registry: AppShellRegistry): void {
    registry.registerDomain('app-prompt-shared', { init: initPromptShared });
}

export function registerAgentHudDomains(registry: AppShellRegistry): void {
    registerPromptSharedDomain(registry);
    registry.registerDomain('app-nekopower-ask', { init: initNekopowerAsk });
    registry.registerDomain('app-plugin-views', { init: initPluginViews });
}

export function registerChatFeatures(registry: AppShellRegistry): void {
    registerAgentHudDomains(registry);
    registry.registerDomain('app-recommendations', { init: initRecommendations });
    registry.registerDomain('app-cat-mind', { init: initCatMind });
    registry.registerDomain('app-cat-mind-debug', { init: initCatMindDebug });
    registry.registerDomain('app-music-dispatch', { init: initMusicDispatch });
    registry.registerDomain('app-proactive', { init() {
        initProactive();
        initActionControl();
    } });
    registry.registerDomain('app-agent', { init: initAgent });
    registry.registerDomain('app-theater-runtime', { init: initTheaterRuntime });
}

export function registerPetFeatures(registry: AppShellRegistry): void {
    registerChatFeatures(registry);
    registry.registerDomain('app-autostart-provider', { init: initAutostartProvider });
    registry.registerDomain('app-context-prompt', { init: initContextPrompt });
    registry.registerDomain('app-autostart-prompt', { init: initAutostartPrompt });
    registry.registerDomain('app-auto-goodbye', { init: initAutoGoodbye });
}
