export type DetailEvent<T> = Event & { detail?: T };
export type InteractionPhase = 'idle' | 'waiting' | 'reply' | 'settling' | 'speaking';
export type InteractionKind = 'user-start' | 'turn-start' | 'turn-end'
    | 'speech-start' | 'speech-end' | 'speech-cancel' | 'cancel';
interface RequestIds { requestId?: string; request_id?: string }
export interface InteractionDetail extends RequestIds {
    meta?: RequestIds & { interactionId?: string; interaction_id?: string };
    leaseId?: string;
    turnId?: string;
    turn_id?: string;
    source?: string;
    reason?: string;
}
export interface InteractionMessage { id: string; type: InteractionKind; detail: InteractionDetail }
interface InteractionSnapshot {
    active: boolean;
    phase: InteractionPhase;
    leaseId: string;
    requestId: string;
    turnId: string;
    source: string;
    reason: string;
    timestamp: number;
}
export interface WidgetState { enabled: boolean; stealthEnabled: boolean }
export interface WidgetReply { success?: boolean; state?: WidgetState }
export interface ToggleOptions { silent?: boolean }
export interface WidgetGlobals {
    NekoWidgetInteraction?: {
        isActive(): boolean;
        getState(): InteractionSnapshot;
        cancel(reason: string): void;
    };
    nekoElectronWidgetInteraction?: { send(message: InteractionMessage): void };
    nekoWidgetMode?: {
        refreshState(): Promise<WidgetState | null>;
        setEnabled(enabled: boolean, options?: ToggleOptions): Promise<boolean>;
        setStealthEnabled(enabled: boolean, options?: ToggleOptions): Promise<boolean>;
        isEnabled(): boolean;
        isStealthEnabled(): boolean;
        getState(): WidgetState & { backendState: WidgetState | null };
    };
}

export type Dimensions = Record<string, string | number | boolean | null>;
export type Surface = 'index_mobile' | 'index_wide' | 'chat_window';
type WithSurface = Dimensions & { surface: Surface };
export type TelemetryFrame = { action: 'telemetry'; name: string } & (
    | { kind: 'counter' | 'histogram'; value: number; dims: WithSurface }
    | { kind: 'event'; fields: WithSurface }
);
export interface Telemetry {
    counter(name: string, value?: number, dims?: Dimensions): boolean;
    histogram(name: string, value: number, dims?: Dimensions): boolean;
    event(name: string, fields?: Dimensions): boolean;
    surface(): Surface;
}
