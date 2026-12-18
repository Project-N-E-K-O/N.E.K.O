// Runtime-only host services are injected independently on web and Electron.
export interface DecisionPromptOptions {
    title: string;
    message: string;
    skin?: string;
    dismissValue: string | null;
    closeOnClickOutside: boolean;
    closeOnEscape: boolean;
    buttons: Array<{ value: string; text: string; variant: string }>;
    onShown?(modal: PromptModal): void | Promise<unknown>;
    onResolve?(value: string | null, modal: PromptModal): void;
}
interface PromptModal {
    overlay: HTMLElement;
    close?(value: string | null): void;
}

export interface TutorialGate {
    isNekoClickGuideActive?: boolean;
    isNekoHomeTutorialInteractionLocked?: () => boolean;
    NekoHomeTutorialFeatureController?: { isActive(): boolean };
    isNekoHomeTutorialPending?: boolean;
    waitForStorageLocationStartupBarrier?: () => Promise<unknown>;
    __nekoStorageLocationStartupBarrier?: Promise<unknown>;
}

export interface PromptWindow extends TutorialGate {
    showDecisionPrompt(options: DecisionPromptOptions): Promise<string | null>;
}

export interface PromptRequest {
    key?: string;
    priority?: number;
    shouldDisplay?(): boolean | Promise<boolean>;
    display(): unknown;
}
export interface PromptToolOptions {
    flowPrefix?: string;
    loggerName?: string;
}
export interface PromptFetchOptions {
    method?: string;
    headers?: Record<string, string>;
    json?: unknown;
    body?: BodyInit;
    cache?: RequestCache;
    keepalive?: boolean;
}
export interface ForegroundTrackerState {
    foregroundStartedAt: number | null;
    pendingForegroundMs: number;
}
export interface FastHeartbeatState {
    initialized: boolean;
    fastHeartbeatTimer: ReturnType<typeof setTimeout> | null;
}

export interface PromptTools {
    shortToken(value: unknown, length?: number): string;
    describeTarget(target: unknown): string;
    logFlow(step: string, details?: Record<string, unknown>): void;
    translate(key: string, fallback?: string): string;
    normalizeMs(value: unknown): number;
    requestJson<T = unknown>(url: string, options?: PromptFetchOptions): Promise<T>;
    fireAndForgetJson(url: string, payload: unknown): Promise<unknown>;
    attachForegroundTracker(state: ForegroundTrackerState): {
        syncForegroundWindow(): void;
        consumeForegroundDelta(): number;
    };
    createFastHeartbeatScheduler(state: FastHeartbeatState, sendHeartbeat: () => void, delayMs: number): () => void;
    requestPromptDisplay(options: PromptRequest): Promise<unknown>;
    isWeakHomePointerTarget(target: unknown): boolean;
    isWeakHomeFocusTarget(target: unknown): boolean;
    isWeakHomeChangeTarget(target: unknown): boolean;
}

export interface PromptShared {
    createPromptTools(options?: PromptToolOptions): PromptTools;
}
