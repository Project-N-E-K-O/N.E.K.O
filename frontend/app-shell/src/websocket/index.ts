import type { AppShellRegistry } from '@neko/shared-contracts';
import type { WebSocketHost } from './types';
import { initConnectionLifecycle } from './connection-lifecycle';
import { createWebSocketServices } from './services';

export const WEBSOCKET_DOMAIN = 'websocket' as const;
export const WEBSOCKET_REQUIRED_GLOBALS = Object.freeze(['appState', 'appConst']);

export function initWebSocketDomain(host: WebSocketHost = window as unknown as WebSocketHost): void {
    const services = createWebSocketServices({
        window: host, S: host.appState, C: host.appConst, mod: {},
    });
    initConnectionLifecycle(services);
    host.appWebSocket = services.mod;
}

export function registerWebSocketDomain(registry: AppShellRegistry): void {
    registry.registerDomain(WEBSOCKET_DOMAIN, {
        requiresGlobals: WEBSOCKET_REQUIRED_GLOBALS,
        init: () => initWebSocketDomain(),
    });
}
