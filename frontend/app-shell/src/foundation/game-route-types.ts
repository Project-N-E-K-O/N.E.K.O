import type { ChatSurfaceCommand, ChatSurfaceCommandResult, ChatSurfaceProtocolApi } from '@neko/shared-contracts';
import type { FoundationWindow } from './window';

/** HTTP bootstrap snapshot (wire names) and the corresponding DOM event. */
export interface RouteSnapshot {
    active: boolean;
    lanlan_name?: string;
    game_type?: string;
    session_id?: string;
    sdk_route_instance_id?: string;
}
export interface RouteDetail {
    action: 'opened' | 'closed';
    gameType?: string;
    lanlanName?: string;
    sessionId?: string;
    routeInstanceId?: string;
    __fromGameRouteSyncBootstrap?: boolean;
    __fromWsReconnectQueryGen?: number;
}
export interface RouteKeys {
    routeInstanceId?: string;
    sdk_route_instance_id?: string;
    roundKey?: string;
    sessionId?: string;
    session_id?: string;
}
export interface ReconcileInput extends RouteKeys { active: boolean; gameType?: string }
export interface ReconcileCommand extends ChatSurfaceCommand {
    kind: 'reconcile-game-state';
    active: boolean;
    gameType?: string;
    roundKey?: string;
}
export type ReconcileReply = ChatSurfaceCommandResult & { skipped?: boolean };
export interface LastReconciliation { active: boolean; gameType: string; roundKey: string; at: number }
export interface ReconciledRoute {
    active: boolean;
    reason: string;
    reply?: ReconcileReply;
    detail?: RouteDetail;
}

interface SnapshotSupport {
    supportsSurfaceSnapshot?: boolean;
    capabilities?: { supportsSurfaceSnapshot?: boolean };
}
interface DesktopSurface extends SnapshotSupport {
    getLatestSnapshot?(): unknown;
    dispatchCommand?(command: ReconcileCommand): Promise<ReconcileReply>;
}
export interface RouteOptions {
    window?: FoundationWindow;
    document?: Document;
    fetch?: Window['fetch'];
    now?(): number;
    initWaitTimeoutMs?: number;
    getDesktopChatSurface?(): DesktopSurface | null;
    supportsSurfaceSnapshot?(): boolean;
}
type RouteRole = 'pet' | 'electron-chat' | 'web';
interface GameRouteSync {
    INIT_WAIT_TIMEOUT_MS: number;
    start(): boolean;
    destroy(): void;
    reconcileNow(reason: string): Promise<ReconciledRoute | { skipped: true; reason: string } | null>;
    dispatchReconcileGameState(payload: ReconcileInput): Promise<ReconcileReply>;
    getRole(): RouteRole;
    isAuthoritativeUploader(): boolean;
    shouldRunBootstrapFetch(): boolean;
    getActiveRouteDetail(): RouteDetail | null;
    getState(): {
        role: RouteRole;
        authoritativeUploader: boolean;
        started: boolean;
        destroyed: boolean;
        waitingForCharacter: boolean;
        bootstrapCompleted: boolean;
        upstreamSendCount: number;
        lastReconciled: LastReconciliation | null;
    };
}
export interface GameGlobals {
    __NEKO_IS_ELECTRON_PET__?: boolean;
    nekoChatSurfaceProtocol?: Pick<ChatSurfaceProtocolApi, 'getDesktopChatSurface' | 'dispatchCommand' | 'isSnapshotDriven'>;
    nekoChatWindow?: SnapshotSupport & { chatSurface?: DesktopSurface };
    nekoDesktopHost?: { chatSurface?: DesktopSurface };
    nekoRepairGameRouteAppStateFromSnapshot?(snapshot: RouteSnapshot, characterName: string,
        options: { skipRevisionAdvance: boolean }): void;
    createNekoGameRouteSync?(options?: RouteOptions): GameRouteSync;
    nekoGameRouteSync?: GameRouteSync;
}
