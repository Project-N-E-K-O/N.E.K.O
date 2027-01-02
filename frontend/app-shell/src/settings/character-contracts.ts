import type { AvatarKind } from '@neko/shared-contracts';

// Only the parts of the host, scene and per-renderer APIs involved in a switch.
// The entry is also used by chat followers, where there need not be a renderer.
export type { AvatarKind };
export type LoadToken = symbol | number | string;
type MaybePromise<T> = T | Promise<T>;

export interface SwitchOptions {
    switchRevision?: number;
    rename?: { character_uid: string };
    forceReload?: boolean;
    recoveryRetry?: boolean;
    retryId?: string;
    refreshFollowerModel?: boolean;
    queuedReason?: string;
}
export interface Rename { name: string; uid: string }
export interface PendingSwitch extends Omit<SwitchOptions, 'rename'> {
    newCatgirl: string;
    oldCatgirl: string;
    switchRevision: number;
    rename?: Rename;
}
export interface Socket extends WebSocket {
    _nekoDroppedTurnTerminal?: boolean;
    _nekoDroppedClosedGameSessionIds?: Record<string, boolean> | null;
}

export interface TurnLifecycle {
    assistantTurnId: string | null;
    assistantPendingTurnServerId: string | null;
    assistantTurnAwaitingBubble: boolean;
    assistantTurnRequestId: string | null;
}
export interface TurnSnapshot extends Partial<TurnLifecycle> {
    turnId?: string | null;
    endSealed?: boolean;
    compactCaption?: { isTurnEnded: boolean };
}
export interface ChatMessage {
    id?: string | number;
    role?: string;
    status?: string;
}
interface CharacterState extends TurnLifecycle {
    isSwitchingCatgirl: boolean;
    _switchAttemptCounter?: number;
    _currentSwitchAttemptId?: number | null;
    _latestCatgirlSwitchRevision?: number;
    _committedChatScopeRevision?: number;
    _committedChatScopeAttempt?: number;
    _pendingCatgirlSwitch?: PendingSwitch | null;
    _pendingGreetingSwitch: boolean;
    assistantSpeechActiveTurnId: string | null;
    assistantTurnCompletedId: string | null;
    assistantTurnSettledId: string | null;
    pendingTextTurnSubmitAt: number;
    socket: Socket | null;
    heartbeatInterval: ReturnType<typeof setInterval> | number | null;
    autoReconnectTimeoutId: ReturnType<typeof setTimeout> | number | null;
    isRecording: boolean;
    isTextSessionActive: boolean;
    incomingAudioEpoch: number;
    incomingAudioBlobQueue: unknown[];
    pendingAudioChunkMetaQueue: unknown[];
    lastVoiceUserMessage: string | null;
    lastVoiceUserMessageTime: number;
}

interface Lighting {
    ambient: number;
    main: number;
    fill: number;
    rim: number;
    top: number;
    bottom: number;
    outlineWidthScale?: number;
}
interface PngTuberConfig { idle_image?: string; talking_image?: string }
interface AvatarPaths {
    vrm?: { model_path?: string };
    mmd?: { model_path?: string; idle_animation?: string };
    live3d_sub_type?: string;
    pngtuber?: PngTuberConfig;
    mmd_idle_animation?: string;
}
interface CharacterConfig extends Omit<AvatarPaths, 'vrm' | 'mmd'> {
    vrm?: string;
    mmd?: string;
    model_type?: string;
    lighting?: Partial<Lighting>;
    pngtuber_idle_image?: string;
    pngtuber_talking_image?: string;
    _reserved?: { character_uid?: string; avatar?: AvatarPaths };
}
export interface CharactersResponse { '猫娘'?: Record<string, CharacterConfig> }
export interface PageConfig {
    lanlan_name: string;
    model_type: string;
    live3d_sub_type?: string;
    switch_revision?: number;
    pngtuber?: PngTuberConfig;
}
export interface MmdSettings { physics?: { enabled?: boolean } }
export interface Live2dConfig { url?: string }
export interface ModelInfo { success: boolean; error?: string; model_info?: { path?: string } }
export interface PngTuberResult { stale?: boolean; aborted?: boolean; mounted?: boolean; reason?: string }
export interface SwitchFailure { isStaleSwitchAttempt?: boolean; message?: string }

export interface MountedObject { destroyed?: boolean }
export interface SceneNode extends MountedObject {
    isLight?: boolean;
    isCamera?: boolean;
    isSkinnedMesh?: boolean;
    isMesh?: boolean;
    visible: boolean;
    type: string;
    traverse(visit: (node: SceneNode) => void): void;
}
interface Scene {
    children: SceneNode[];
    remove(child: SceneNode): void;
}
interface Model extends MountedObject {
    vrm?: MountedObject & { scene?: SceneNode };
    mesh?: SceneNode;
    internalModel?: { coreModel?: object };
    url?: string;
    destroy(options: { children: boolean }): void;
}
interface PixiApp {
    ticker: { started: boolean; start(): void; stop(): void; update(): void };
    stage: { removeChildren(): void };
    renderer?: object;
}
interface LockControl { setLocked(locked: boolean, options?: { updateFloatingButtons: boolean }): void }
interface RenderControl {
    pauseRendering?(): void;
    resumeRendering?(): void;
}
interface Light { intensity: number }
interface Renderer {
    domElement: HTMLCanvasElement;
    clear(): void;
    render(scene: Scene, camera: object): void;
}
interface Live2dPreference { model_path: string }
interface ManagerBase extends RenderControl, Partial<LockControl> {
    isLocked: boolean;
    _isDisposed?: boolean;
    _goodbyeClicked: boolean;
    _isInReturnState?: boolean;
    _returnButtonContainer?: HTMLElement | null;
    _lastLoadedModelPath?: string;
    _activeLoadToken?: LoadToken | null;
    _animationFrameId?: number | null;
    currentModel?: Model | null;
    pixi_app?: PixiApp | null;
    setupFloatingButtons?(): void;
}
export interface Live2dManager extends ManagerBase {
    getCurrentModel(): Model | null;
    initPIXI(canvasId: string, containerId: string): MaybePromise<void>;
    removeModel?(options: { skipCloseWindows: boolean }): MaybePromise<void>;
    loadUserPreferences(): MaybePromise<Live2dPreference[] | null>;
    loadModel(config: Live2dConfig, options: {
        preferences?: Live2dPreference | null;
        isMobile: boolean;
    }): MaybePromise<unknown>;
    setupHTMLLockIcon?(model: Model): void;
}
interface ThreeManager extends ManagerBase {
    scene?: Scene | null;
    renderer?: Renderer | null;
    interaction?: LockControl;
    core?: LockControl;
}
export interface VrmManager extends ThreeManager {
    _idleTickMode?: boolean;
    _isLoadingModel?: boolean;
    _isInitialized?: boolean;
    initThreeJS(canvasId: string, containerId: string, lighting: Partial<Lighting> | null): MaybePromise<void>;
    startAnimation?(): void;
    cleanupUI?(): void;
    retireAfterNonVrmCommit?(): void;
    animation?: { reset?(): void; stopVRMAAnimation(): void };
    animationMixer?: { stopAllAction(): void } | null;
    loadModel(url: string): MaybePromise<unknown>;
    camera?: object;
    ambientLight?: Light;
    mainLight?: Light;
    fillLight?: Light;
    rimLight?: Light;
    topLight?: Light;
    bottomLight?: Light;
}
export interface MmdAnimation { dispose(): void }
export interface MmdManager extends ThreeManager {
    core?: LockControl & { _clearModel(): void };
    enablePhysics: boolean;
    animationModule?: MmdAnimation;
    loadModel(url: string, options: { loadingSessionId: string; ownsLoad(): boolean }): MaybePromise<unknown>;
    loadAnimation(url: string): MaybePromise<unknown>;
    playAnimation(): void;
    applySettings(settings: MmdSettings): void;
    dispose(): void;
}
interface PngTuberManager extends ManagerBase {
    image?: HTMLImageElement;
    hide(): void;
}

export interface Managers {
    vrm: VrmManager;
    mmd: MmdManager;
    live2d: Live2dManager;
    pngtuber: PngTuberManager;
}
export type AvatarManager = Managers[AvatarKind];
interface AvatarAdapter<K extends AvatarKind = AvatarKind> extends RenderControl, Partial<LockControl> {
    kind: K;
    getManager?(): Managers[K] | null;
}
export type ManagerVisitor = (kind: AvatarKind | '', manager: AvatarManager | null, adapter: AvatarAdapter | null) => void;
export interface AvatarHost {
    normalizeAvatarKind?(type: unknown, subtype?: unknown): AvatarKind | null;
    getAdapter?<K extends AvatarKind>(kind: K): AvatarAdapter<K> | null;
    hasAdapter?(kind: AvatarKind): boolean;
    forEachAdapter?(visit: (adapter: AvatarAdapter, manager: AvatarManager | null) => void): void;
    getActiveKind?(): AvatarKind | null;
    getLatestRequestedKind?(): AvatarKind | null;
    getSwitchToken?(): LoadToken | null;
    markActive?(kind: string, metadata: { source: string; catgirl?: string; modelPath?: string }): void;
    unmountOthers?(kind: string, reason: string, options: { forceAllOthers: boolean; isStale(): boolean }): MaybePromise<void>;
}

export interface RendererSet {
    has(model: MountedObject | null | undefined): boolean;
    add(model: MountedObject): void;
}
export interface RollbackRenderer { name: string; original: RendererSet }
export interface CommittedRenderer { name: string; revision: number; attemptId: number; type: string; objects: RendererSet }
export interface ColdLoad { manager: VrmManager; token?: LoadToken | null }
export interface RendererRefresh {
    attempt: number;
    manager: AvatarManager;
    token: LoadToken;
    previous: MountedObject;
    mounted: MountedObject;
}
export interface FailedRecovery { name: string; renderer: string; switchRevision: number }
interface BootMarker {
    name: string;
    revision?: number;
    pinned?: boolean;
    failed?: boolean;
    receipt?: { oldCatgirl: string; switchRevision: number };
    retire?(): void;
}

export interface CharacterApi {
    handleCatgirlSwitch(next: string, previous: string, options?: SwitchOptions): Promise<boolean>;
    needsCurrentCharacterRecovery(name: string, options?: { fromSnapshot?: boolean; switchRevision?: number }): boolean;
    rolledBackRendererNeedsRecovery(name: string): boolean | null;
    waitForSwitchSettlement(): Promise<boolean>;
    confirmRestoredRenderer(name: string, type: string, mounted: MountedObject): void;
    needsRolledBackPageModelRecovery(name: string): boolean;
    isRetiredColdVrmLoad(manager: VrmManager, token: LoadToken | null): boolean;
    hasCommittedPageModel(name: string, revision: number, options?: {
        olderThan?: boolean; pinnedPreview?: boolean; allowPositivePreviewOwner?: boolean;
    }): boolean;
    recordCommittedRendererRefresh(name: string, type: AvatarKind, refresh: RendererRefresh): void;
    committedPageModelAttempt(): number | null;
    hasOtherCommittedPageModel(name: string): boolean;
    needsModelRecovery(name: string): boolean;
    getModelRecoverySourceId(): string;
    publishCurrentModelRecoveryState(): void;
    getActiveAvatarKind(): AvatarKind;
}

// Keep the character entry scoped to the APIs it actually consumes. Other shell
// domains extend the ambient Window with looser legacy definitions.
export interface CharacterWindow extends Pick<Window,
    'addEventListener' | 'removeEventListener' | 'dispatchEvent' | 'getComputedStyle' | 'location' | 'innerWidth'
> {
    appState: CharacterState;
    appCharacter?: CharacterApi;
    handleCatgirlSwitch?: CharacterApi['handleCatgirlSwitch'];
    lanlan_config: PageConfig;
    getPageSwitchRevision?(): number;
    nekoWindowRole?: {
        pinnedName?: string;
        pinnedUid?: string;
        prepareRename?(oldName: string, newName: string, uid: string, previous: Rename | null): (() => void) | null;
        accepts(name: string): boolean;
    };
    AvatarRuntimeHost?: AvatarHost;
    live2dManager?: Live2dManager | null;
    mmdManager?: MmdManager | null;
    vrmManager?: VrmManager | null;
    pngtuberManager?: PngTuberManager | null;
    Live2DManager?: new () => Live2dManager;
    VRMManager: new () => VrmManager;
    VRMCore?: object;
    PNGTuberManager?: object;
    LanLan1?: { currentModel: Model | null; live2dModel: Model | null };
    VRM_DEFAULT_LIGHTING?: Lighting;
    vrmModel?: string;
    mmdModel?: string;
    _currentCatgirlSwitchId?: symbol;
    _nekoPendingHotSwitchVrm?: {
        prevVrmConfig: { modelType?: string; live3dSubType?: string; vrmModel?: string };
        manager: VrmManager;
        model: Model;
        expectedVrmToken: LoadToken | null;
        expectedHostToken: LoadToken | null;
        provisionalShown?: boolean;
    } | null;
    __nekoPageModelConfigPending?: BootMarker | null;
    __nekoPageModelConfigFailed?: BootMarker | null;
    __nekoTemporaryAvatarOverrideToken?: number;
    __nekoTemporaryAvatarOverrideActive?: boolean;
    _restorePausedVrmIdleRotation?(manager: VrmManager): void;
    _createMMDLoadingSessionId?(prefix: string): string;
    _waitForMMDRenderFrame?(manager: MmdManager): Promise<void>;
    MMDLoadingOverlay?: {
        begin(id: string, options: {stage: 'engine'}): void;
        update(id: string, options: {stage: 'settings' | 'model' | 'idle' | 'done'}): void;
        fail(id: string, options: {detail: string}): void;
        end(id: string): void;
    };
    initMMDModel?(): MaybePromise<MmdManager | null>;
    cleanupPNGTuberOverlayUI?(): void;
    loadPNGTuberAvatar?(config: PngTuberConfig, options: {
        isCurrent(): boolean;
        skipMarkActive: boolean;
        resultTarget: PngTuberResult;
    }): Promise<void>;
    nekoRefreshLive2DTouchSet?(options: {
        forceRefetch: boolean;
        allowLive2DReload: boolean;
        lanlanName: string;
    }): Promise<unknown>;
    NekoAvatarFloatingBoot?: { shouldSkipUserModelBoot?(): boolean };
    isVRMStartupFor?(name: string): boolean;
    isMobileWidth?(): boolean;
    isMainUIHiddenByModelManager?(): boolean;
    __NEKO_MAIN_UI_HIDDEN_BY_MODEL_MANAGER?: boolean;
    handleHideMainUI?(options: { preserveHiddenState: boolean; reason: string }): void;
    __nekoGoodbyeSilentState?: { active: boolean; reason: string; pending: boolean; updatedAt: number };
    __nekoGoodbyeChatComposerHidden?: { hidden: boolean; reason: string; timestamp: number };
    postGoodbyeChatComposerHiddenState?(hidden: boolean, reason: string): void;
    appInterpage?: {
        nekoBroadcastChannel?: BroadcastChannel;
        postGoodbyeChatComposerHiddenState?(hidden: boolean, reason: string): void;
    };
    nekoYuiGuideSuppressFloatingToolbar?: boolean;
    _removeNekoFloatingButtonsElement?(node: Element): void;
    hideAllNekoReturnBallContainers?(reason: string): void;
    hideNekoReturnBallContainer?(element: HTMLElement, reason: string): void;
    syncVoiceChatComposerHidden?(hidden: boolean): void;
    syncFloatingMicButtonState?(isActive: boolean): void;
    syncFloatingScreenButtonState?(isActive: boolean): void;
    clearAudioQueue?(): MaybePromise<void>;
    connectWebSocket?(): void;
    appWebSocket?: { syncLifeSurface?(): void };
    stopRecording?(): void;
    showLive2d?(): void;
    showStatusToast?(message: string, duration?: number): void;
    t?(key: string, values?: Record<string, string>): string;
    unlockAchievement?(id: string): MaybePromise<unknown>;
    resetAgentUiForCharacterSwitch?(name: string): MaybePromise<unknown>;
    invalidatePendingMusicSearch(): void;
    _resetReactChatSwitchState?(): void;
    assistantReplyCurrentTurnId: string | null;
    appChatAvatarState?: {
        beginCharacterSwitch(id: number): void;
        commitCharacterSwitch(id: number, identity: { uid: string; name: string }): void;
        rollbackCharacterSwitch(id: number): void;
    };
    appChatAvatar?: {
        onCharacterScopeCommitted?(
            name: string, revision: number, refresh: boolean, uid?: string,
            reloadOnTypeChange?: (revision: number) => Promise<boolean> | undefined,
            followerOnly?: boolean,
        ): void;
        resumeRestoredFollowerAvatar?(): void;
        resumeRestoredOwnerAvatar?(): void;
    };
    reactChatWindowHost?: {
        setGoodbyeComposerHidden?(hidden: boolean, reason: string): void;
        captureSwitchSnapshot?(): object | null;
        restoreSwitchSnapshot?(snapshot: object, options: { rescheduleGalgame: boolean; restoreTurnLifecycle: boolean }): void;
        getState?(): { messages?: ChatMessage[] } | null;
        appendMessage?(message: ChatMessage): void;
        setMessages?(messages: ChatMessage[]): void;
        clearMessages?(): void;
    };
    AssistantTurnPipeline?: {
        reset?(reason: string): void;
        getSnapshot?(): TurnSnapshot | null;
        captureSwitchSnapshot?(): TurnSnapshot | null;
        restoreSwitchSnapshot?(snapshot: TurnSnapshot, options?: { captionOnly: boolean }): void;
        hasActiveTurnState?(): boolean;
        markClosedGameSession?(id: string): void;
    };
    reconcilePendingIpcAvatar?(name: string, revision: number): void;
}
