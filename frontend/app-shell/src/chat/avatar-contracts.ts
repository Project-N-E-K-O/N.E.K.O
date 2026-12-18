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
