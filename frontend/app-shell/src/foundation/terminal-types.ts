/** Control messages exchanged with main_routers/terminal_control.py. */
export type TerminalRole = 'controller' | 'readonly';
export type QueueState = 'queued' | 'confirming';
export type CheckPhase = 'request' | 'final';
export type CheckAnswer = 'busy' | 'declined' | 'confirming' | 'ok';
export type Denial = 'busy' | 'declined' | 'theater' | 'game' | 'visit' | 'another_request';
export interface CheckFrame { event: 'check'; check_id: number; phase: CheckPhase }
export interface RoleFrame { event: 'role'; role: TerminalRole; tid?: string }
export interface CancelFrame { event: 'check_cancel'; check_id: number }
export type TerminalFrame = { type?: 'terminal_control' } & (
    | RoleFrame | CheckFrame | CancelFrame
    | { event: 'action_scope'; action_scope: string }
    | { event: 'handover_pending' | 'handover_cleared' }
    | { event: 'queue'; state: QueueState | 'cancelled' }
    | { event: 'denied'; reason: Denial }
);
export interface CommandFields {
    request: never;
    take_now: never;
    cancel: never;
    sync: { initial: true };
    check_reply: { check_id: number; answer: CheckAnswer };
}
export interface ControlCommand {
    action: 'terminal_control';
    op: keyof CommandFields;
    [field: string]: string | number | boolean;
}
type SessionAction = 'startVoice' | 'stopVoice' | 'startScreenShare' | 'stopScreenShare' | 'resetSession' | 'returnSession';
export interface ActionOptions { silent?: boolean; requestControlOnReadonly?: boolean }
export type SessionPatch = Partial<Record<'mic' | 'mute' | 'screen' | 'reset' | 'returnSession' | 'stop', {
    active?: boolean;
    recording?: boolean;
    disabled?: boolean;
}>>;
export type InputEvent = Event & Partial<Pick<KeyboardEvent, 'key' | 'ctrlKey' | 'metaKey' | 'shiftKey'
    | 'altKey' | 'isComposing'> & Pick<TouchEvent, 'touches'>>;
export interface PageStamp { terminal_pid?: string }
interface TerminalControl {
    urlQuery(): string;
    actionScope(): string;
    stampPage<T extends object>(message: T & PageStamp): T & PageStamp;
    fromOtherTerminal(message: PageStamp): boolean;
    receive(frame: TerminalFrame): void;
    isReadonly(): boolean;
    isHandoverPending(): boolean;
    canExecuteSessionAction(name: SessionAction, options?: ActionOptions): boolean;
    confirmRole(timeoutMs?: number): Promise<boolean>;
    blocksProactive(): boolean;
    requestControl(): void;
    showLockedPrompt(type: string, event?: InputEvent): boolean | void;
}

type ModelSnapshot = Record<string, string>;
export interface PageConfig {
    success?: boolean;
    model_type?: string;
    live3d_sub_type?: string;
    model_path?: string;
    lighting?: object;
    pngtuber?: object;
}
export type FilteredBeacon = Navigator['sendBeacon'] & { __nekoShutdownFilter?: boolean };
export type WindowTable = Record<string, SettingsWindow>;
export interface SettingsWindow extends Pick<Window, 'closed' | 'close' | 'focus' | 'location' | 'navigator' | 'document'> {
    _memoryHasUnsavedChanges?: boolean;
    _memoryImportInProgress?: boolean;
    _modelManagerParameterEditedSinceSave?: boolean;
    _openSettingsWindows?: WindowTable;
    _openedWindows?: WindowTable;
    _savedModelSnapshot?: ModelSnapshot;
    captureSettingsSnapshot?(): ModelSnapshot;
    snapshotsEqual?(a: ModelSnapshot, b: ModelSnapshot): boolean;
    closeMemoryBrowser?(): void;
    isModelManagerSettingsWaiting?(): boolean;
    hasUnsavedChanges?: boolean;
    showConfirm?(message: string, title: string, options: { okText: string; cancelText: string }): Promise<boolean>;
}

// Wrapper functions forward their original argument lists and native receivers.
export type ForwardedArgs<F> = F extends (...args: infer A) => unknown ? IArguments & A : never;
export interface GuardedRequest extends XMLHttpRequest {
    __nekoReadonlyRequest?: { method: string; url: string | URL | Request };
}
export interface WriteOriginals {
    fetch: Window['fetch'];
    xhrOpen?: XMLHttpRequest['open'];
    xhrSend?: XMLHttpRequest['send'];
    sendBeacon: Navigator['sendBeacon'];
}
export type CaptureName = 'getUserMedia' | 'getDisplayMedia';
type Saved<F> = { fn: F; own: boolean };
export type CaptureOriginals = Partial<Record<CaptureName, Saved<MediaDevices[CaptureName]>>>;
type Alert = (message: string, title?: string | null) => Promise<boolean>;
interface PromptModal { overlay: HTMLElement; close(value: unknown): void }
type DecisionPrompt = (config?: {
    message?: string;
    title?: string;
    skin?: string;
    dismissValue?: unknown;
    closeOnClickOutside?: boolean;
    closeOnEscape?: boolean;
    buttons?: readonly { text: string; variant?: string; value?: unknown }[];
    onShown?(modal: PromptModal): void;
    onResolve?(value: unknown, modal: PromptModal): void;
}) => Promise<unknown>;
export interface DialogOriginals {
    showAlert?: Saved<Alert>;
    showDecisionPrompt?: Saved<DecisionPrompt>;
    dialog?: Pick<HTMLDialogElement, 'showModal' | 'close'> & { proto: HTMLDialogElement };
}
export interface TerminalGlobals {
    __NEKO_MULTI_WINDOW__?: boolean;
    _openSettingsWindows?: WindowTable;
    _openedWindows?: WindowTable;
    HTMLDialogElement: typeof HTMLDialogElement;
    XMLHttpRequest: typeof XMLHttpRequest;
    showAlert?: Alert;
    showDecisionPrompt?: DecisionPrompt;
    nekoTerminalControl?: TerminalControl;
    nekoSessionControl?: { patch(patch: SessionPatch, reason: string): void };
    nekoReadonlyLock?: { lock(): void; unlock(): void; isLocked(): boolean };
    appProactive?: { onTerminalControlChanged?(): void };
    appCrop?: { cancel(): void };
    invalidatePendingMicStart?(): void;
    stopRecording?(options: { notifyServer: boolean }): void;
    teardownScreenSharing?(): void;
    clearAudioQueue?(): Promise<void>;
    syncVoiceChatComposerHidden?(hidden: boolean): void;
    syncFloatingMicButtonState?(active: boolean): void;
    syncFloatingScreenButtonState?(active: boolean): void;
    handleModelReload(name: string, options?: { throwOnError: boolean }): Promise<boolean | void>;
    nekoResendConnectHandshake?(): void;
}
