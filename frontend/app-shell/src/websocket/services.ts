import type { WebSocketEnvironment } from './types';
import { createAgentTaskSync } from './agent-task-sync';
import { createCaptureBridgeCodec } from './capture-bridge-codec';
import { createComputerUseCaptureBridge } from './computer-use-capture-bridge';
import { createGameRouteGuard } from './game-route-guard';
import { createSessionControls } from './session-controls';
import { createMusicPlayback } from './music-playback';
import { createAssistantTurn } from './assistant-turn';
import { createVoiceRoute } from './voice-route';
import { createConversationSettings } from './conversation-settings';
import { createVisitBridge } from './visit-bridge';
import { createStartupGreeting } from './startup-greeting';
import { createLifeSurface } from './life-surface';

// All mutable state belongs to this renderer, surviving reconnects but never
// shared between unrelated pet and chat windows. The language hydration
// callback runs after the greeting gate has been assembled.
export function createWebSocketServices(env: WebSocketEnvironment) {
    const agentTasks = createAgentTaskSync(env);
    const captureCodec = createCaptureBridgeCodec(env);
    const computerUse = createComputerUseCaptureBridge(env, captureCodec);
    const gameRoutes = createGameRouteGuard(env);
    const controls = createSessionControls(env);
    const music = createMusicPlayback(env);
    const assistant = createAssistantTurn(env);
    const voice = createVoiceRoute(env);
    const settings = createConversationSettings(env, (): void => greeting._sendGreetingCheckIfReady());
    const visit = createVisitBridge(env, settings);
    const life = createLifeSurface(env, settings.getWebSocketCharacterName);
    const greeting = createStartupGreeting(env, settings);
    return {
        ...env, agentTasks, captureCodec, computerUse, gameRoutes, controls, music, assistant, voice,
        settings, visit, greeting, life,
    };
}

export type WebSocketServices = ReturnType<typeof createWebSocketServices>;
