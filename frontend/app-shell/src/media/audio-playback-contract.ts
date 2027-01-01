import type { AvatarKind } from '@neko/shared-contracts';

export type InputId = string | number | null | undefined;
export type TurnId = string | null;

export interface PlayerContext extends AudioContext {
    readonly sinkId?: string | { type: 'none' };
    setSinkId?(id: string): Promise<void>;
}
type ContextConstructor = { new(): PlayerContext; prototype: PlayerContext };

export interface ScheduledSource extends AudioBufferSourceNode {
    _nekoPlaybackGainNode?: GainNode | null;
    _nekoPlaybackLimiterNode?: DynamicsCompressorNode | null;
    _nekoAssistantTurnId?: TurnId;
    _nekoSpeechId?: TurnId;
    _nekoScheduledEndAudioTime?: number;
    _nekoLipSyncOwner?: object | null;
    _nekoAudioEpoch?: number;
}

export interface StreamHeader {
    speechId: string;
    epoch: number;
    sequence: number;
    audioDoneTimeoutMs?: number;
}

interface AudioPacket {
    speechId: TurnId;
    turnId: TurnId;
    shouldSkip?: boolean;
    playbackGain?: number;
}

interface AudioMeta extends AudioPacket {
    epoch: number;
    receivedAt: number;
}

export type IncomingAudio = AudioPacket & { epoch: number } & (
    | { kind?: 'audio'; blob: Blob }
    | { kind: 'audio_done'; turnId: string; force: boolean; receiveSequence: number | null }
);

interface QueuedAudio extends AudioPacket {
    seq: number;
    buffer: AudioBuffer;
}

export interface DecodedAudio {
    float32Data: Float32Array<ArrayBuffer>;
    sampleRate: number;
    playbackGain?: number;
}

export interface DecoderIdentity {
    epoch: number;
    speechId?: InputId;
    playbackGain?: number;
}

export interface PlaybackState {
    selectedSpeakerId: string;
    effectiveSpeakerId: string;
    selectedSpeakerAvailable: boolean | null;
    audioPlayerContext: PlayerContext | null;
    globalAnalyser: AnalyserNode | null;
    spatialPannerNode: StereoPannerNode | null;
    spatialDistanceGainNode: GainNode | null;
    speakerGainNode: GainNode | null;
    speakerVolume: number;
    speakerMuted: boolean;
    sfxVolume: number;
    sfxMuted: boolean;
    isPlaying: boolean;
    isRecording: boolean;
    lipSyncActive: boolean;
    proactiveChatEnabled: boolean;
    socket: WebSocket | null;
    lanlan_name?: string;
    isSwitchingCatgirl?: boolean;
    animationFrameId: number | null;
    scheduleAudioChunksTimer: ReturnType<typeof setTimeout> | null;
    scheduleAudioChunksRunning: boolean;
    seqCounter: number;
    audioStartTime: number;
    nextChunkTime: number;
    scheduledSources: ScheduledSource[];
    pendingAudioChunkMetaQueue: AudioMeta[];
    incomingAudioBlobQueue: IncomingAudio[];
    audioBufferQueue: QueuedAudio[];
    pendingDecoderReset: boolean;
    decoderResetPromise: Promise<unknown> | null;
    isProcessingIncomingAudioBlob: boolean;
    skipNextAudioBlob: boolean;
    incomingAudioEpoch: number;
    currentPlayingSpeechId: TurnId;
    currentPlayingSpeechCorrelationId: string;
    interruptedSpeechId: TurnId;
    activeAudioSpeechGenerationId: TurnId;
    processingAudioBlobTurnId: TurnId;
    assistantTurnId: TurnId;
    assistantSpeechActiveTurnId: TurnId;
    assistantPendingTurnServerId: TurnId;
    assistantSpeechPlaybackTurnId: TurnId;
    assistantSpeechPlaybackStartAudioTime: number;
    assistantSpeechPlaybackEndAudioTime: number;
    assistantTurnCompletedId: TurnId;
    assistantTurnCompletionSource: string | null;
    assistantSpeechStartedTurnId: TurnId;
    assistantAudioStreamClosedTurnId: TurnId;
    assistantAudioStreamClosedEpoch: number;
    assistantAudioTurnBySpeechId: Record<string, string>;
    assistantTurnSettledId: TurnId;
    assistantTurnStartedAt: number;
}

export interface SpeechPlaybackState {
    type: string;
    active: boolean;
    // Only meaningful while inactive: true once no more audio of the turn is to
    // be played, false in a gap between two bursts of it.
    ended: boolean;
    speechId: TurnId;
    correlationId: string;
    turnId: TurnId;
    playbackTurnId: TurnId;
    playbackStartAudioTime: number;
    playbackEndAudioTime: number;
    scheduledEndAudioTime: number;
    audioContextTime: number;
    audioContextState: string;
    remainingSeconds: number;
    updatedAt: number;
    reason: string;
    source: string;
    mouthFrame?: { bins: number[]; sampleRate: number; rms: number } | null;
    chunkStartAudioTime?: number;
    chunkDurationSec?: number;
}

export interface VolumeSpec {
    name: 'voice' | 'sfx';
    volumeField: 'speakerVolume' | 'sfxVolume';
    mutedField: 'speakerMuted' | 'sfxMuted';
    volumeKey: string;
    mutedKey: string;
    max: number;
    base: number;
    knee: number;
    fallback: number;
    apply(): void;
    onSettled?(): void;
}
export interface VolumeChannel extends Pick<VolumeSpec, 'name' | 'max' | 'base' | 'knee' | 'volumeKey' | 'mutedKey'> {
    gain(): number;
    save(): void;
    load(): void;
    notify(settled?: boolean): void;
    get(): number;
    isSilent(): boolean;
    preview(volume: number): void;
    commit(volume: number): void;
    setVolume(volume: number, persist?: boolean): boolean;
    isMuted(): boolean;
    setMuted(muted: boolean): void;
    subscribe(listener: (settled: boolean) => void): () => void;
}

export interface MuteSync {
    isSilent(): boolean;
    request(method: 'GET' | 'POST', body?: { muted: boolean }): Promise<{ muted: boolean } | null>;
    getOwned(): boolean;
    setOwned(owned: boolean): void;
}

export interface MouthModel {
    internalModel?: { coreModel?: { setParameterValueById(name: string, value: number): void } };
}
interface MouthBridge {
    live2dModel?: MouthModel;
    beginLipSync?(owner: object): boolean;
    endLipSync(owner: object): void;
    setMouth?(value: number, owner?: object): boolean | void;
}
export interface LipSyncSession {
    owner: object;
    bridge?: MouthBridge;
    model: MouthModel;
    usesOwnership: boolean;
    turnId: TurnId;
    epoch: number;
}
interface Animator {
    startLipSync?(analyser: AnalyserNode): void;
    stopLipSync?(): void;
}
interface AvatarManager extends Animator {
    currentModel?: object;
    animation?: Animator;
    animationModule?: Animator;
}
interface AvatarAdapter {
    kind: AvatarKind;
    getManager?(): AvatarManager | null;
}
export type LegacyManagers = Record<`${AvatarKind}Manager`, AvatarManager | undefined>;

interface PlaybackGlobals {
    clearAudioQueue(): Promise<void>;
    clearAudioQueueWithoutDecoderReset(icebreakerRequestId?: string): void;
    initializeGlobalAnalyser(): void;
    startLipSync(model: MouthModel, analyser: AnalyserNode | null, turnId?: InputId): object | null;
    stopLipSync(model?: MouthModel, owner?: object): boolean;
    scheduleAudioChunks(): void;
    handleAudioBlob(blob: Blob, expectedEpoch?: number, speechId?: InputId, turnId?: InputId, playbackGain?: number): Promise<void>;
    enqueueIncomingAudioBlob(blob: Blob): void;
    processIncomingAudioBlobQueue(): Promise<void>;
    schedulePendingAudioMetaStallCheck(): void;
    ensureAudioPlayerContext(): Promise<PlayerContext>;
    selectSpeakerDevice(deviceId: string): Promise<boolean>;
    loadSelectedSpeaker(): Promise<string>;
    reconcileSelectedSpeakerDevices(devices: MediaDeviceInfo[]): Promise<boolean>;
    saveSpeakerVolumeSetting(): void;
    loadSpeakerVolumeSetting(): void;
    saveSfxVolumeSetting(): void;
    loadSfxVolumeSetting(): void;
}
export interface AudioPlayback extends PlaybackGlobals {
    createTtsMuteSync(deps: MuteSync): () => Promise<void | null>;
    interruptCurrentAssistantSpeech(): boolean;
    isAssistantSpeechInterrupted(speechId: string): boolean;
    clearLocalAssistantSpeechInterruptions(socket: WebSocket | null): void;
    openAssistantVoiceTap(): Promise<{ stream: MediaStream; close(): void } | null>;
    playExternalVoiceTrack(track: MediaStreamTrack): Promise<{ stop(): void } | null>;
    normalizeAssistantPlaybackGain(value: unknown): number;
    expectIcebreakerSpeech(signal: AbortSignal, requestId?: string): (speechId: string | null) => void;
    rememberAssistantAudioSpeechTurn(speechId: InputId, turnId: InputId, audioDoneTimeoutMs?: number): void;
    noteAssistantAudioStreamClosed(speechId: InputId): boolean;
    pendingAudioCountForSpeech(speechId: InputId): number;
    getActiveAvatarModelType(): AvatarKind;
    applySpeakerDeviceToContext(context: PlayerContext, deviceId: string): Promise<boolean>;
}

export interface PlaybackHost extends PlaybackGlobals, LegacyManagers {
    appAudioPlayback: AudioPlayback;
    appState: PlaybackState;
    appConst: {
        DEFAULT_SPEAKER_DEVICE_ID: string;
        MAX_SPEAKER_VOLUME: number;
        DEFAULT_SPEAKER_VOLUME: number;
        SPEAKER_VOLUME_KNEE_RATIO: number;
        MAX_SFX_VOLUME: number;
        DEFAULT_SFX_VOLUME: number;
    };
    AudioContext: ContextConstructor;
    webkitAudioContext: ContextConstructor;
    MediaStream: typeof MediaStream;
    syncAudioGlobals(): void;
    DEBUG_AUDIO?: boolean;
    NEKO_DEBUG_BUBBLE_LIFECYCLE?: boolean;
    NekoSpeechPlaybackState?: SpeechPlaybackState;
    AvatarRuntimeHost?: {
        getAdapter?(kind: string): AvatarAdapter | null;
        getActiveKind?(): AvatarKind | null;
        forActive?(visit: (adapter: AvatarAdapter, manager: AvatarManager | null) => AvatarManager | null): AvatarManager | null;
    };
    lanlan_config?: { model_type?: string; live3d_sub_type?: string };
    LanLan1?: MouthBridge;
    scheduleProactiveChat?(): void;
    appSpatialAudio?: { attach(): void };
    nekoFramePacing?: { requestPacedFrame(fn: () => void): () => void; currentTimerTickFps(): number | null };
    nekoLocalMutationSecurity?: { getMutationHeaders(): Promise<Record<string, string>> };
    setSpeakerVolume(volume: number): void;
    getSpeakerVolume(): number;
    setSfxVolume(volume: number): void;
    getSfxVolume(): number;
    getSfxGain(): number;
    appVolume: { voice: VolumeChannel; sfx: VolumeChannel };
}
