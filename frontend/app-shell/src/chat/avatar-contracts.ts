/** Shared display-avatar contracts. Model portraits are owned by the separate runtime. */
export interface AvatarLimits {
    source_max_bytes: number;
    source_max_pixels: number;
    normalized_size: number;
    normalized_max_bytes: number;
}

export interface DecodedAvatar {
    url: string;
    width: number;
    height: number;
    release(): void;
}

export interface ChatAvatarImage {
    decodeFile(file: Blob, limits: AvatarLimits | null): Promise<DecodedAvatar>;
    pngBlob(dataUrl: string, maximumBytes: number): Blob;
}

export interface AvatarIdentity {
    uid: string;
    name: string;
}

export interface AvatarBinding {
    uid: string;
    identityEpoch: number;
}

export interface AvatarEdit extends AvatarBinding {
    baseRevision: string;
    operationId: string;
}

export interface AvatarRecord {
    character_uid: string;
    revision: string;
    data_url: string | null;
    last_operation_id?: string;
    limits?: AvatarLimits;
}

export type AvatarError = Error & { code?: string; status?: number };

export interface AvatarSnapshot {
    identity: AvatarIdentity | null;
    record: AvatarRecord | null;
    limits: AvatarLimits | null;
    error: AvatarError | null;
}

export interface AvatarSwitch {
    attemptId: number | string;
    previous: AvatarSnapshot;
}

export interface ChatAvatarState {
    getIdentity(): (AvatarIdentity & AvatarBinding) | null;
    getRecord(): AvatarRecord | null;
    getLimits(): AvatarLimits | null;
    getError(): AvatarError | null;
    getDataUrl(): string;
    isCustomDataUrl(url: string): boolean;
    captureEdit(): AvatarEdit;
    isCurrent(binding: AvatarBinding): boolean;
    cancelEdit(binding?: AvatarBinding | null): void;
    refresh(reason?: string): Promise<AvatarRecord | null | void>;
    setIdentity(next: AvatarIdentity | null): Promise<AvatarRecord | null | void>;
    beginCharacterSwitch(attemptId: AvatarSwitch['attemptId']): AvatarSwitch;
    commitCharacterSwitch(owner: AvatarSwitch | AvatarSwitch['attemptId'], next: AvatarIdentity | null): Promise<AvatarRecord | null | void>;
    rollbackCharacterSwitch(owner: AvatarSwitch | AvatarSwitch['attemptId']): void;
    onBackendChanged(detail?: Pick<AvatarRecord, 'character_uid' | 'revision'>): void;
    onChanged(detail?: Pick<AvatarRecord, 'character_uid' | 'revision'>): void;
    save(blob: Blob, binding: AvatarEdit): Promise<AvatarRecord>;
    restore(binding?: AvatarEdit): Promise<AvatarRecord>;
    initialize(): void;
}

export interface ChatAvatarEditor {
    update(): void;
    getCandidateDataUrl(): string;
    getState(): { editing: boolean; ready: boolean; busy: boolean; status: string; operationId: string | null };
    cancel(): void;
    chooseFile(file?: File | null): Promise<void>;
    save(): Promise<void>;
    restore(): Promise<void>;
    initialize(): void;
}

/** A portrait belongs to a model and a particular character switch. */
export interface AvatarScope {
    name: string;
    revision: number;
    modelKey: string;
}

export type AvatarSummary = {
    cacheKey: string;
    dataUrl: string;
    modelType: string;
    capturedAt: number;
};

export type AvatarCrop = { x: number; y: number; size: number };
export type AvatarCropResult = {
    cropRect: AvatarCrop;
    sourceDataUrl: string;
    modelType: string;
    cacheKey: string;
    modelRevision: number;
};

export interface AvatarPopupOptions {
    reason?: string;
    forceRefresh?: boolean;
    showCard?: boolean;
    silent?: boolean;
    trigger?: HTMLElement | null;
    manualCrop?: boolean;
}

export type FollowerRecovery = (revision: number) => void | Promise<void>;

export interface ChatAvatar {
    init(): void;
    showPopup(trigger?: HTMLElement | null, options?: AvatarPopupOptions): Promise<void>;
    hidePopup(): void;
    registerTrigger(button: HTMLElement): void;
    getCachedPreview(): AvatarSummary | null;
    getCurrentAvatarDataUrl(): string;
    getModelAvatarDataUrl(): string;
    getCurrentAvatarModelType(): string;
    hasCurrentModelAvatar(): boolean;
    onCharacterScopeCommitted(
        name: string, revision: number, refreshFollowerModel?: boolean, signal?: AbortSignal,
        onFollowerModelTypeChanged?: FollowerRecovery, refreshFollowerTypeOnly?: boolean,
    ): void | Promise<void>;
    resumeRestoredFollowerAvatar(): void | Promise<void>;
    resumeRestoredOwnerAvatar(): void;
    getScopedOwnerPreview(scope: AvatarScope): AvatarSummary | null;
    setScopedExternalAvatar(dataUrl: string, modelType: string, scope: AvatarScope): void;
    setExternalAvatar(dataUrl: string, modelType: string, options?: {
        displayOnly?: boolean;
        isCurrentIdentity?: () => boolean;
    }): void;
    getExternalAvatar(): { dataUrl: string; modelType: string } | null;
    setTutorialAvatarOverride(dataUrl?: string, modelType?: string): void;
    clearTutorialAvatarOverride(): void;
    refreshDisplayedAvatar(): void;
    cancelModelPreviewCapture(): void;
    openUploadCropper(source: DecodedAvatar): Promise<AvatarCropResult | null>;
    closeUploadCropper(): void;
    normalizeUploadCrop(url: string, crop: AvatarCrop, size: number): Promise<string>;
    chooseAvatarFile: ChatAvatarEditor['chooseFile'];
    saveCustomAvatar: ChatAvatarEditor['save'];
    cancelCustomEdit: ChatAvatarEditor['cancel'];
    restoreModelAvatar: ChatAvatarEditor['restore'];
    getCustomEditState: ChatAvatarEditor['getState'];
}
