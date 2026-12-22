/** Types shared by the visit controller, invitation delivery and chat rendering.
 * Optional fields describe the portions consumed by each page, including older
 * hosts that only publish part of a snapshot. Keep runtime checks at the edge.
 */
import type { NekoIconsApi } from '../foundation/neko-icons-types';

export type VisitSide = 'host' | 'guest';
export type VisitMode = 'model' | 'cat';
export type Recipient = 'own_cat' | 'guest_cat';
export type AudioVerdict = 'empty' | 'refused' | 'sent';

export interface VisitStatusDetails {
    visit_id?: string;
    request_id?: string;
    reason?: string;
}
export interface VisitError {
    code?: string;
    error?: string;
    reason?: string;
    details?: VisitStatusDetails;
}
export interface VisitResponse<T extends object = object> {
    status: number;
    body: (T & VisitError) | null;
}

export interface VisitParticipant {
    side?: VisitSide;
    kind?: 'cat' | 'human';
    name?: string;
    self?: boolean;
}

export interface VisitLineFrame {
    type: 'visit_line' | 'visit_line_delta' | 'visit_line_abort';
    visit_id: string;
    line_id: string;
    speaker?: VisitParticipant;
    addressee?: VisitParticipant;
    request_id?: string;
    lp?: number;
    i?: number;
    i_done?: number;
    text?: string;
    truncated?: boolean;
    reason?: string;
}

export interface VisitTypingFrame {
    type: 'visit_typing';
    visit_id: string;
    speaker?: VisitParticipant;
    on: boolean;
}
export interface VisitTyping {
    name: string;
    side: string;
    kind: string;
    until: number;
}

interface PeerIdentity {
    peer_name?: string;
    peer_short_id?: string;
    peer_human_label?: string;
    cross_region?: boolean;
}
export interface VisitInviteFrame extends PeerIdentity {
    type: 'visit_invite';
    visit_id: string;
    expires_at?: number;
}
export interface HostRoom {
    visit_id?: string;
    phase?: string;
    visit_mode?: VisitMode;
    target_user_id?: string;
    invite_code?: string;
    invite_expires_at?: number;
}
export interface VisitStateFrame extends HostRoom, PeerIdentity {
    type: 'visit_state_change';
    action: string;
    visit_id: string;
    side?: VisitSide | '';
    reason?: string;
    ends_at?: number;
    peer_crop?: 'upper' | 'full';
    cat_scene?: number;
    self_cat_asset?: string;
    peer_cat_asset?: string;
}
export interface EndedFrame {
    visit_id: string;
    side?: string | null;
    reason?: string;
}

export interface CatPose {
    motion_id: number;
    sample_seq: number;
    x_q16: number;
    y_q16: number;
    mode: string;
    facing: string;
    tier: string;
    slot: string;
}
export interface CatPointer {
    visit_id: string;
    intent_id: number;
    x_q16: number;
    y_q16: number;
}
export interface CatIntent extends CatPointer {
    kind: 'yarn_spawn' | 'yarn_grab' | 'yarn_release' | 'question_tap';
}
export interface CatWorld {
    visit_id: string;
    phase: 'frame' | 'commit';
    world_seq: number;
    yarn_active: boolean;
    yarn_x_q16: number;
    yarn_y_q16: number;
    yarn_vx_q12: number;
    yarn_vy_q12: number;
    yarn_holder: 'none' | VisitSide;
    question_active: boolean;
    question_x_q16: number;
    question_y_q16: number;
    collision_seq: number;
}
interface SnapshotFields extends HostRoom {
    enabled?: boolean;
    side?: VisitSide;
    role?: VisitSide;
    room?: { peer_crop?: string } | null;
    peer?: {
        cat_name?: string;
        short_id?: string;
        human_label?: string;
        hidden?: boolean;
        crop?: string;
    } | null;
    transcript?: VisitLineFrame[];
    reconnecting?: boolean;
    cross_region?: boolean;
    cat_started?: boolean;
    cat_scene?: number;
    self_cat_asset?: string;
    peer_cat_asset?: string;
    cat_poses?: Partial<Record<'self' | 'peer', CatPose>>;
    cat_world?: Partial<CatWorld>;
}
export type VisitSnapshot = SnapshotFields & (
    | { active: true; visit_id: string; phase: string }
    | { active?: false }
);
export interface BoundDetail {
    socket: WebSocket;
    visit_id?: string;
    active?: boolean;
}

export interface IncomingInvitation {
    id?: string;
    notification_id?: string;
    actor_id?: string;
    actorId?: string;
    visit_id?: string;
    visitId?: string;
    visit_mode?: VisitMode;
    visitMode?: VisitMode;
    expires_at?: number;
    expiresAt?: number;
}

export interface InvitationPayload {
    invitation_id?: string;
    notification_id?: string;
    actor_id?: string;
    visit_id?: string;
    visit_mode?: VisitMode;
    expires_at?: number;
    account_key?: string;
    catgirl?: string;
    generation?: number;
    decision?: string;
}
export interface PendingInvitation {
    messageId: string;
    payload: InvitationPayload;
    busy: boolean;
    questionDelivered?: boolean | null;
    deliveryInFlight?: boolean;
    questionAttempted?: boolean;
    legacyDelivery?: {
        confirmed: boolean;
        token?: string;
        generation?: number;
        attempts?: number;
        nextAt?: number;
        timer?: ReturnType<typeof setTimeout>;
    } | null;
}

export interface RealtimeInvitation {
    id: string;
    notification_id?: string;
    sender_id: string;
    visit_id: string;
    visit_mode?: VisitMode;
    expires_at: string;
    actionable: boolean;
    promptEligible: boolean;
}
export interface InvitationSnapshot {
    generation: number;
    accountKey: string;
    realtimeEnabled: boolean;
    items: RealtimeInvitation[];
}
export interface InvitationReceipt {
    ok: boolean;
    error?: string;
}
type ClaimStep = (id: string, token: string, generation: number) => Promise<InvitationReceipt>;
export interface InvitationBridge {
    getInvitations(): Promise<InvitationSnapshot>;
    onInvitationsChanged(listener: (snapshot: InvitationSnapshot) => void): void;
    onNotifyIncoming?(listener: (event: { kind?: string; payload?: { type?: string } }) => void): void;
    claimInvitation(id: string, generation: number): Promise<{ ok: true; token: string } | { ok: false }>;
    beginInvitationDelivery: ClaimStep;
    completeInvitationDelivery: ClaimStep;
    releaseInvitation: ClaimStep;
    markInvitationInvalid(id: string, generation: number): Promise<InvitationReceipt>;
    reportInvitationDecision(id: string, accepted: boolean, generation: number): Promise<InvitationReceipt>;
}

export interface DebriefWrites {
    facts?: boolean;
    cache?: boolean;
}
export interface DebriefChoice {
    visit_id?: string;
    choice?: string;
    written?: DebriefWrites;
    unconfirmed?: DebriefWrites;
}
export interface DebriefFrame extends DebriefChoice {
    visit_id: string;
    phase: string;
    request_id?: string;
    seq?: number;
}
export type VisitFrame = VisitStateFrame | VisitInviteFrame | VisitLineFrame | VisitTypingFrame
    | (DebriefFrame & { type: 'visit_debrief' });

export interface ChatAction {
    id?: string;
    action?: string;
    label?: string;
    disabled?: boolean;
    variant?: string;
    payload?: DebriefChoice & InvitationPayload;
}
export interface StickerBlock {
    type: 'sticker';
    stickerId: string;
    url: string;
    label: string;
    description: string;
    animated: boolean;
}
export type VisitBlock =
    | StickerBlock
    | { type: 'text'; text: string; plain_text?: boolean }
    | { type: 'status'; tone: string; text: string }
    | { type: 'buttons'; buttons: ChatAction[] };

export interface ChatMessage {
    id: string;
    sortKey?: number;
    blocks?: VisitBlock[];
}
export interface ChatBlocksFrame {
    type?: 'chat_blocks';
    request_id?: string;
    blocks?: VisitBlock[];
}
export interface DebriefAck {
    action: 'visit_debrief_chip_ack';
    visit_id: string;
    request_id: string;
}
export interface ChatHost {
    getState?(): { messages?: ChatMessage[] };
    appendMessage?(message: ChatMessage & {
        role: 'user' | 'system';
        time: string;
        author: string;
        avatarLabel?: string;
        createdAt: number;
        status: string;
    }): void;
    removeMessage?(id: string): void;
    updateMessage?(id: string, patch: { blocks: VisitBlock[]; status?: string }): void;
}

export interface StickerItem {
    id?: unknown;
    url?: unknown;
    label?: unknown;
    description?: unknown;
    animated?: unknown;
}
export interface StickerSubmission {
    items?: StickerItem[];
    messageId?: string;
    requestId?: string;
}
export interface TextSubmission {
    text?: unknown;
    requestId?: string;
    submitMethod?: string;
}
export interface AudioSubmission {
    text?: unknown;
    requestId?: unknown;
    expectedCharacterName?: unknown;
}
export interface SendOptions {
    source: `neko_visit:${Recipient}`;
    visitId: string;
    requestId: string;
    submitMethod?: string;
    expectedCharacterName?: string;
    ignoreComposerAttachments: true;
    visitLine: true;
    skipAvatarInteractionDeferral: true;
}
export type SendVisitLine = (text: string, options: SendOptions) => boolean | void | Promise<boolean | void>;
export interface ConfirmOptions {
    title?: string;
    ariaLabel?: string;
    danger?: boolean;
    okLabel?: string;
}
export interface VisitChatContext {
    renderWindow?(): void;
    rollbackLastDraft?(requestId: string): void;
    clearPendingRollbackDraft?(requestId: string): void;
    isVisitChatActive(): boolean;
    handleVisitBarAction(action: string): void;
    getVisitChatView(): {
        bar: {
            badge?: string;
            tone: string;
            detail?: string;
            actions: { id: string; label: string; variant: string; disabled?: boolean; pressed?: boolean }[];
        } | null;
        composerDisabled: boolean;
        inputPlaceholder: string;
    } | null;
    upsertVisitStickerBubble(detail: StickerSubmission): boolean;
    discardVisitStickerBubble(messageId: string): void;
    submitVisitStickers(detail: StickerSubmission): false | Promise<boolean>;
    submitVisitChatText(detail: TextSubmission): false | Promise<boolean>;
    submitVisitAudioTranscript(detail: AudioSubmission): Promise<AudioVerdict>;
}

/** The browser and Electron pages install these independently. Only consume the
 * ports this feature actually uses, without inheriting loosely typed globals. */
export interface VisitWindow extends Pick<Window, 'location' | 'addEventListener' | 'dispatchEvent'> {
    NekoIcons?: NekoIconsApi;
    reactChatWindowHost?: ChatHost;
    __nekoForceInteractive?: boolean;
    __nekoForceInteractiveLeaseState?: { count: number; restore: boolean };
    __nekoAcquireForceInteractiveLease?(): () => void;
    __NEKO_MULTI_WINDOW__?: boolean;
    lanlan_config?: { lanlan_name?: string; master_display_name?: string; master_nickname?: string };
    master_display_name?: string;
    visitEnabled?: boolean;
    appState?: { socket?: WebSocket | null; visitEnabled?: boolean; isTextSessionActive?: boolean };
    appButtons?: { sendTextPayload?: SendVisitLine; markTextSubmissionRefused?(requestId: string): void };
    sendTextPayload?: SendVisitLine;
    appChat?: { renderVisitLine?(line: {
        messageId: string; sortKey?: number; speaker: VisitParticipant;
        author: string; avatarUrl: string; text: string; blocks?: StickerBlock[];
        notice: string; replace: boolean;
    }): void };
    appendReactChatBlocks?(response: ChatBlocksFrame): boolean;
    getCurrentTimeString?(): string;
    t?(key: string, params?: Record<string, unknown>): string;
    showStatusToast?(message: string, duration: number): void;
    nekoLocalMutationSecurity?: {
        getMutationHeaders(): Promise<Record<string, string>>;
        refreshToken?(): Promise<unknown>;
    };
    openVisitPersonaPreview?(catgirl: string, options: { requireConfirm: true }): Promise<boolean>;
    closeVisitPersonaPreview?(): void;
    nekoVisitSettings?: { getCrop?(): 'upper' | 'full' };
    NekoCatResourceRegistry?: { selectedAppearanceGroupId?: string };
    nekoSocial?: InvitationBridge;
    nekoVisitParentBridge?: { onStateChange?(frame: VisitStateFrame): void };
    nekoRelayVisitStateToDisplay?(frame: VisitStateFrame): void;
    nekoRestoreVisitStateToDisplay?(frame: VisitStateFrame): void;
    nekoRelayVisitCatPoseToDisplay?(frame: CatPose & { type: string; actor: string; phase: string; visit_id: string }): void;
    nekoRelayVisitCatWorldToDisplay?(frame: Partial<CatWorld> & { type: string; visit_id: string }): void;
    nekoRelayVisitIdleToDisplay?(): void;
}
