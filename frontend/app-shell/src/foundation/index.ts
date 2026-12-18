import type { AppShellRegistry } from '@neko/shared-contracts';
import { initAppState } from './app-state';
import { initApp } from './app';
import { initCrossWindowBus } from './cross-window-bus';
import { initCrossWindowChatMirror } from './cross-window-chat-mirror';
import { initGameRouteSync } from './game-route-sync';
import { initVisitPersonaPanel } from './visit-persona-panel';
import { initAppWidgetInteraction } from './app-widget-interaction';
import { initAppTelemetry } from './app-telemetry';

// Registration is inert. Each page activates these in its original script slots.
export function registerFoundationDomains(registry: AppShellRegistry): void {
    registry.registerDomain('app-state', { init: initAppState });
    registry.registerDomain('app', { init: initApp });
    registry.registerDomain('cross-window-bus', { init: initCrossWindowBus });
    registry.registerDomain('cross-window-chat-mirror', { init: initCrossWindowChatMirror });
    registry.registerDomain('game-route-sync', { init: initGameRouteSync });
    registry.registerDomain('visit-persona-panel', { init: initVisitPersonaPanel });
    registry.registerDomain('app-widget-interaction', { init: initAppWidgetInteraction });
    registry.registerDomain('app-telemetry', { init: initAppTelemetry });
}
